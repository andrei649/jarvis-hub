"""
e2e_sync.py — H12.13 + H040 Opt-in end-to-end encrypted device sync (config & skills).

The home GPU ↔ laptop ↔ phone (and any other device the owner controls) can sync
declared configuration and skills, while the transport/relay only ever sees
**ciphertext**: records are encrypted on the source device with authenticated
Fernet (AES-128-CBC + HMAC-SHA256) and decrypted only on a destination device
holding the shared secret.

Security invariants (Nerva > Hermes/OpenClaw):
  - **Honest crypto, fail-closed**: PBKDF2-HMAC-SHA256 (390k iterations) or raw
    32-byte Fernet key; off unless ``JARVIS_E2E_SYNC`` is enabled and a key is set.
  - **Incoming containment**: authenticated config/skill candidates are retained
    encrypted in a private inbox, never automatically applied or installed. Secrets,
    credentials, environment references, and ROUTE_ONLY settings are excluded.
    Importing a configuration candidate remains separate, unfinished UX.
    Inbox decryption requires its original shared key; key rotation does not migrate it.
  - **Skills are offers (H345)**: an installed skill the owner opted in travels as a
    content-addressed package (:mod:`agents.core.skills.transfer`); the receiving owner
    reads it whole and approves that exact address, or refuses it for good.
  - **The organisation is another channel**: its mirror has its own key and carries only
    skills shared with it. Nothing else of this hub is sent there, and nothing but a skill
    is taken from it.
  - **Per-skill sync controls & injection quarantine**: per-skill enable/disable
    policy plus ``detect_injection_normalized`` scan on ``pull`` before any synced
    ``SKILL.md`` reaches disk.
  - **Real cross-device transports**: shared spool directory
    (:class:`DirectorySyncTransport`) and hub-to-hub ciphertext mailbox
    (:class:`HttpPeerSyncTransport` over ``PluginHTTPClient`` / injected client).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional, Protocol
from urllib.parse import urlsplit

from agents.core.env_config import env_str
from agents.core.paths import data_path
from agents.core.security.store_seal import open_text, seal_text
from agents.core.skills import transfer

logger = logging.getLogger("jarvis.e2e_sync")

# Fixed app salt: cross-device key derivation must be deterministic so two
# devices with the same passphrase land on the same key. Security comes from the
# passphrase, not the salt.
_SALT = b"jarvis-e2e-sync-v1"
_ENV_FLAG = "JARVIS_E2E_SYNC"
_ENV_KEY = "JARVIS_E2E_SYNC_KEY"
_ENV_SPOOL = "JARVIS_E2E_SYNC_DIR"
_SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_DEVICE_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SKILL_MD_BYTES = 256 * 1024
_MAX_MAILBOX_ITEMS = 32
_MAX_MAILBOX_JSON_BYTES = 4 * 1024 * 1024
_MAX_MAILBOX_TOTAL_BYTES = 32 * 1024 * 1024
#: What the skills of one push may take of a manifest, as ciphertext.
_MAX_SKILL_ENTRY_BYTES = 3 * 1024 * 1024
_DEFAULT_DEVICE_ID = "device"
_ORG_KEY = "e2e_sync.org.key"
_ORG_TOKEN = "e2e_sync.org.token"  # nosec B105 - a secret-store name, not a secret
_PEER_TOKEN = "e2e_sync.peer."  # nosec B105 - a secret-store name prefix, not a secret
_MIN_ORG_KEY_CHARS = 16
_MAX_PENDING_CANDIDATES = 256
_MAX_PENDING_BYTES = 16 * 1024 * 1024
_MAX_PENDING_RECORD_BYTES = 512 * 1024
_INBOX_APPLICATION_ID = 0x4E535931


#: Why a skill goes with a push or stays (:meth:`E2ESync.skill_decisions`), as every surface says it.
_WHY_SENT = {
    "you_chose": "you switched it on",
    "you_refused": "you switched it off",
    "not_chosen": "you did not switch it on",
    "used": "it was used on this hub",
    "only_read": "it was read on this hub, never used",
    "never_used": "it was never used on this hub",
    "retired": "it is stale or archived on this hub",
    "shipped": "it comes with Nerva",
    "awaiting_review": "it still waits for your review on this hub",
    "sandbox_only": "it runs only in this hub's sandbox and is not shared",
}
#: The files that keep a skill home whatever was decided (:func:`transfer.pack` refuses it).
_HELD_BACK = {"PENDING_REVIEW": "awaiting_review", "ACQUIRED_SANDBOX_ONLY": "sandbox_only"}


class E2ESyncError(Exception):
    """Raised when a record cannot be decrypted or a sync invariant is violated."""


def _crypto():
    """Return the Fernet class, or None if cryptography is unavailable."""
    try:
        from cryptography.fernet import Fernet

        return Fernet
    except Exception:  # pragma: no cover - exercised only without cryptography
        return None


def _looks_like_fernet_key(s: str) -> bool:
    try:
        return len(base64.urlsafe_b64decode(s.encode())) == 32
    except Exception:
        return False


def _derive_key(passphrase: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=_SALT, iterations=390_000)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _fernet_of(secret: str):
    """The cipher of a shared secret: a raw Fernet key, or a passphrase."""
    Fernet = _crypto()
    if Fernet is None or not secret:
        return None
    return Fernet(secret.encode() if _looks_like_fernet_key(secret) else _derive_key(secret))


def _hub_url(url: str, *, with_token: bool) -> str:
    """A hub's base URL, or a refusal. A token in clear text crosses only the owner's own
    network (``localhost``, a loopback or a private address)."""
    from agents.core.a2a import is_lan_host

    clean = (url or "").strip().rstrip("/")
    try:
        parts = urlsplit(clean)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        parts, port_ok = None, False
    if (parts is None or not port_ok or parts.scheme not in ("http", "https") or not parts.hostname
            or parts.query or parts.fragment or parts.username or parts.password):
        raise E2ESyncError("valid peer_id and http(s) url required")
    if with_token and parts.scheme == "http" and not is_lan_host(parts.hostname):
        raise E2ESyncError("a hub that needs a token must be https, or an address of your own network")
    return clean


def sync_enabled() -> bool:
    from agents.core.env_config import env_flag

    return env_flag(_ENV_FLAG)


def _write_private_json(path: Path, payload: dict[str, Any], *, sealed: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    raw = (seal_text(text) if sealed else text).encode("utf-8")      # H495
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".sync_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class SyncTransport(Protocol):
    """Transport moving encrypted E2E manifests between owner devices."""

    name: str

    def send_manifest(self, manifest: dict[str, Any]) -> dict[str, Any]: ...

    def fetch_manifests(self, *, exclude_device: str = "") -> list[dict[str, Any]]: ...


class DirectorySyncTransport:
    """Shared-folder / Syncthing / iCloud / Tailscale-drive ciphertext spool transport."""

    name = "directory"

    def __init__(self, spool_dir: str | Path, *, owner: str = "") -> None:
        """``owner`` names whose folder it is when it is not this hub's to make: one that is
        missing is then out of reach, not empty."""
        self.spool_dir = Path(spool_dir)
        self.owner = owner
        self.unreached: list[str] = []

    def send_manifest(self, manifest: dict[str, Any]) -> dict[str, Any]:
        if self.owner and not os.path.isdir(self.spool_dir):        # False too for a mount that fails
            return {"ok": False, "transport": self.name, "errors": [f"the shared folder of {self.owner} is not there"]}
        safe_dev = _DEVICE_ID_SAFE_RE.sub("_", str(manifest.get("device") or "device"))[:64] or "device"
        target = self.spool_dir / f"manifest_{safe_dev}.json"
        try:
            _write_private_json(target, manifest)
        except OSError as exc:
            return {"ok": False, "transport": self.name, "errors": [f"the shared folder: {type(exc).__name__}"]}
        return {"ok": True, "transport": self.name, "path": str(target)}

    def fetch_manifests(self, *, exclude_device: str = "") -> list[dict[str, Any]]:
        self.unreached = []
        try:
            names = os.listdir(self.spool_dir)
        except OSError as exc:
            if self.owner or not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                self.unreached.append(self.owner or "the shared folder")
            return []
        out: list[dict[str, Any]] = []
        for name in sorted(names):
            if not (name.startswith("manifest_") and name.endswith(".json")):
                continue
            candidate = self.spool_dir / name
            try:
                if candidate.stat().st_size > _MAX_MAILBOX_JSON_BYTES:
                    logger.warning("E2E sync: a manifest in the shared folder is too large and was not read")
                    continue
                raw = candidate.read_bytes()
                doc = json.loads(raw.decode("utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            if exclude_device and doc.get("device") == exclude_device:
                continue
            out.append(doc)
        return out


class HttpPeerSyncTransport:
    """Ciphertext-only peer hub transport over ``/api/sync/peer/mailbox``."""

    name = "peer-http"
    plugin = "e2e-sync"

    def __init__(
        self,
        *,
        peers_provider: Callable[[], list[dict[str, Any]]],
        requester: Optional[Callable[[str, str, Optional[dict[str, Any]]], dict[str, Any]]] = None,
        token_of: Optional[Callable[[str], str]] = None,
    ) -> None:
        self._peers_provider = peers_provider
        self._requester = requester
        self._token_of = token_of or (lambda _peer_id: "")

    def _default_request(  # nosec B107 - empty means that hub asks for no token
        self, method: str, url: str, body: Optional[dict[str, Any]] = None, token: str = ""
    ) -> dict[str, Any]:
        import asyncio

        from agents.core.http_client import PluginHTTPClient
        from agents.core.plugin_gate import register_dynamic_domain

        register_dynamic_domain(self.plugin, url)
        headers = {"X-User-Token": token} if token else {}

        async def _call() -> dict[str, Any]:
            # Its own client: each call runs in an event loop of its own, which a pooled
            # connection does not outlive.
            async with PluginHTTPClient(self.plugin) as client:
                if method == "POST":
                    resp = await client.post(url, json=body or {}, headers=headers)
                else:
                    resp = await client.get(url, headers=headers)
                if resp.status_code >= 400:
                    return {"ok": False, "status": resp.status_code}
                return resp.json()

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_call())
        # When invoked inside a running event loop, run in a worker thread cleanly.
        result_holder: dict[str, Any] = {}
        err_holder: list[BaseException] = []

        def _worker() -> None:
            try:
                result_holder["data"] = asyncio.run(_call())
            except BaseException as exc:  # pragma: no cover
                err_holder.append(exc)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=15.0)
        if err_holder:
            raise err_holder[0]
        return result_holder.get("data", {"ok": False})

    def _call(self, method: str, url: str, body: Optional[dict[str, Any]] = None, peer_id: str = "") -> dict[str, Any]:
        if self._requester is not None:
            return self._requester(method, url, body)
        return self._default_request(method, url, body, self._token_of(peer_id))

    def send_manifest(self, manifest: dict[str, Any]) -> dict[str, Any]:
        peers = self._peers_provider()
        delivered = 0
        errors: list[str] = []
        for peer in peers:
            base = str(peer.get("url") or "").rstrip("/")
            if not base:
                continue
            try:
                res = self._call("POST", f"{base}/api/sync/peer/mailbox", {"manifest": manifest},
                                 str(peer.get("peer_id") or ""))
                if res.get("ok"):
                    delivered += 1
                elif res.get("status") in (401, 403):
                    errors.append(f"{peer.get('peer_id', base)}: refused, it wants its user token (HTTP {res['status']})")
                else:
                    errors.append(f"{peer.get('peer_id', base)}: refused"
                                  + (f" (HTTP {res['status']})" if res.get("status") else ""))
            except Exception as exc:
                errors.append(f"{peer.get('peer_id', base)}: {type(exc).__name__}")
        return {"ok": not errors, "transport": self.name, "delivered_peers": delivered, "errors": errors}

    def fetch_manifests(self, *, exclude_device: str = "") -> list[dict[str, Any]]:
        peers = self._peers_provider()
        manifests: list[dict[str, Any]] = []
        self.unreached = []
        for peer in peers:
            base = str(peer.get("url") or "").rstrip("/")
            if not base:
                continue
            try:
                res = self._call("GET", f"{base}/api/sync/peer/mailbox", None, str(peer.get("peer_id") or ""))
                if res.get("ok") is False:
                    self.unreached.append(str(peer.get("peer_id") or base))
                for item in res.get("manifests") or []:
                    if isinstance(item, dict) and item.get("device") != exclude_device:
                        manifests.append(item)
            except Exception:
                self.unreached.append(str(peer.get("peer_id") or base))
                logger.debug("peer sync fetch failed for %s", base, exc_info=True)
        return manifests


class E2ESync:
    """End-to-end encrypted cross-device sync envelope, artefact collector, and transport coordinator."""

    def __init__(
        self,
        key: Optional[str] = None,
        passphrase: Optional[str] = None,
        device_id: str = "",
        *,
        device_label: str = "",
        state_path: Optional[str | Path] = None,
        skills_dir: Optional[str | Path] = None,
        transport: Optional[SyncTransport] = None,
        peer_requester: Optional[Callable[[str, str, Optional[dict[str, Any]]], dict[str, Any]]] = None,
        installed_dir: Optional[str | Path] = None,
        secret_store: Any = None,
        usage: Callable[[], Any] | None = None,
    ) -> None:
        #: H349: the hub's skill counts, read when a push decides about a skill nobody named.
        self._usage = usage
        self._share_used = False
        #: H619: skills whose approval was taken back here, when, and the address each had: the next
        #: pushes say so. And every skill a push sent, because the policy can change after it.
        self._withdrawn: dict[str, dict[str, Any]] = {}
        self._sent_skills: set[str] = set()
        self.device_id = device_id or env_str("JARVIS_DEVICE_ID") or _DEFAULT_DEVICE_ID
        self._installed_dir = Path(installed_dir) if installed_dir is not None else None
        self._secret_store = secret_store
        self._org: dict[str, Any] = {}
        self._org_skills: set[str] = set()
        self._org_cipher: tuple[str, Any] = ("", None)
        self._former_device_id = ""
        self._lock = threading.Lock()
        #: Held while the organisation's mirror is used, so that leaving waits for a push under
        #: way and then takes back what it wrote. Taken before ``_lock``, never inside it.
        self._org_use = threading.RLock()
        self._state_path = Path(state_path) if state_path is not None else None
        self._skills_dir = Path(skills_dir) if skills_dir is not None else None
        self._device_label = (device_label or env_str("JARVIS_DEVICE_LABEL")).strip()[:80]
        self._skill_policies: dict[str, bool] = {}
        self._peers: dict[str, dict[str, Any]] = {}
        self._mailbox: dict[str, dict[str, Any]] = {}
        self._last_push_at: Optional[float] = None
        self._last_pull_at: Optional[float] = None
        self._custom_transport = transport
        self._peer_requester = peer_requester
        self._peer_transport = HttpPeerSyncTransport(
            peers_provider=self.list_peers, requester=peer_requester,
            token_of=lambda peer_id: self._secret(_PEER_TOKEN + peer_id),
        )
        # Loading and saving must use the same default data-root path, too.
        self._load_state()
        self._load_mailbox()

        self._fernet = None
        Fernet = _crypto()
        if Fernet is None:
            return
        secret = key or env_str(_ENV_KEY)
        try:
            if secret and _looks_like_fernet_key(secret):
                self._fernet = Fernet(secret.encode())
            elif passphrase:
                self._fernet = Fernet(_derive_key(passphrase))
            elif secret:  # treat any other configured secret as a passphrase
                self._fernet = Fernet(_derive_key(secret))
        except Exception:
            logger.warning("E2E sync key setup failed — sync disabled", exc_info=True)
            self._fernet = None

    # ── local metadata persistence ───────────────────────────────────────────

    def _resolved_state_path(self) -> Path:
        return self._state_path if self._state_path is not None else data_path("e2e_sync_state.json")

    def _resolved_skills_dir(self) -> Path:
        return self._skills_dir if self._skills_dir is not None else data_path("synced_skills")

    def _load_state(self) -> None:
        path = self._resolved_state_path()
        if not path.is_file():
            return
        try:
            doc = json.loads(open_text(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return
        if not isinstance(doc, dict):
            return
        if doc.get("device_label") and not self._device_label:
            self._device_label = str(doc["device_label"])[:80]
        if isinstance(doc.get("skill_policies"), dict):
            self._skill_policies = {
                str(k).strip().lower(): bool(v)
                for k, v in doc["skill_policies"].items()
                if str(k).strip()
            }
        self._share_used = doc.get("share_used") is True
        if isinstance(doc.get("withdrawn_skills"), dict):
            self._withdrawn = {slug: {"at": float(row["at"]), "address": str(row.get("address") or "")}
                               for slug, row in doc["withdrawn_skills"].items()
                               if transfer.FOLDER.match(str(slug)) and isinstance(row, dict)
                               and isinstance(row.get("at"), (int, float))}
        if isinstance(doc.get("sent_skills"), list):
            self._sent_skills = {slug for slug in doc["sent_skills"] if transfer.FOLDER.match(str(slug))}
        if isinstance(doc.get("peers"), dict):
            self._peers = {
                str(k): dict(v)
                for k, v in doc["peers"].items()
                if isinstance(v, dict)
            }
        stored_id = doc.get("device_id")
        if self.device_id == _DEFAULT_DEVICE_ID and isinstance(stored_id, str) and stored_id.startswith("hub-"):
            self.device_id = stored_id
        self._former_device_id = str(doc.get("former_device_id") or "")
        org = doc.get("org")
        if isinstance(org, dict) and isinstance(org.get("name"), str) and isinstance(org.get("member"), str):
            self._org = {key: str(org.get(key) or "") for key in ("name", "author", "member", "folder", "url", "proposed")}
            self._org_skills = {str(slug) for slug in doc.get("org_skills") or []
                                if transfer.FOLDER.match(str(slug))}
        if isinstance(doc.get("last_push_at"), (int, float)):
            self._last_push_at = float(doc["last_push_at"])
        if isinstance(doc.get("last_pull_at"), (int, float)):
            self._last_pull_at = float(doc["last_pull_at"])

    def _save_state(self) -> None:
        path = self._resolved_state_path()
        payload = {
            "device_id": self.device_id,
            "device_label": self._device_label,
            "skill_policies": dict(self._skill_policies),
            "share_used": self._share_used,
            "withdrawn_skills": dict(self._withdrawn),
            "sent_skills": sorted(self._sent_skills),
            "peers": dict(self._peers),
            "last_push_at": self._last_push_at,
            "last_pull_at": self._last_pull_at,
        }
        if self._former_device_id:
            payload["former_device_id"] = self._former_device_id
        if self._org:
            payload["org"] = dict(self._org)
            payload["org_skills"] = sorted(self._org_skills)
        try:
            _write_private_json(path, payload, sealed=True)
        except OSError:
            logger.debug("could not persist e2e_sync_state.json", exc_info=True)

    def _ensure_device_id(self) -> None:
        """Two hubs that both kept the default name would each take the other's changes for
        their own and drop them, so a hub that was given no name makes one up, once."""
        if self.device_id != _DEFAULT_DEVICE_ID or env_str("JARVIS_DEVICE_ID"):
            return
        with self._lock:
            if self._last_push_at:
                self._former_device_id = self.device_id     # what it sent under the old name is its own
            self.device_id = f"hub-{uuid.uuid4().hex[:12]}"
            self._save_state()

    def _store(self):
        if self._secret_store is None:
            from agents.core.secrets import SecretStore

            self._secret_store = SecretStore(data_path("security", "secrets.enc"))
        return self._secret_store

    def _secret(self, name: str) -> str:
        try:
            return str(self._store().get(name) or "")
        except Exception:
            logger.warning("E2E sync: a stored value could not be read", exc_info=True)
            return ""

    def installed_dir(self) -> Path:
        """Where this hub's own installed skills live: what is shared, and where an approved offer goes."""
        from agents.core.skills.loader import _writable_skills_dir

        return self._installed_dir if self._installed_dir is not None else _writable_skills_dir()

    @property
    def inbox(self) -> transfer.SkillInbox:
        state = self._resolved_state_path()
        return transfer.SkillInbox(state.with_name(state.name + ".skills.sqlite3"))

    def _active_transports(self) -> list[SyncTransport]:
        transports: list[SyncTransport] = []
        if self._custom_transport is not None:
            transports.append(self._custom_transport)
        spool_env = env_str(_ENV_SPOOL).strip()
        if spool_env:
            transports.append(DirectorySyncTransport(spool_env))
        if self._peers:
            transports.append(self._peer_transport)
        return transports

    # ── status & owner controls ──────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """Crypto present AND a shared secret configured."""
        return self._fernet is not None

    @property
    def backend(self) -> str:
        if _crypto() is None:
            return "unavailable"
        return "fernet" if self._fernet is not None else "no-key"

    @property
    def device_label(self) -> str:
        return self._device_label or self.device_id

    def enabled(self) -> bool:
        return sync_enabled() and self.available

    def status(self) -> dict[str, Any]:
        transports = [getattr(t, "name", "custom") for t in self._active_transports()]
        return {
            "enabled": self.enabled(),
            "inbound_mode": "stage_only",
            "available": self.available,
            "backend": self.backend,
            "device_id": self.device_id,
            "device_label": self.device_label,
            "skill_policies": dict(self._skill_policies),
            "share_used": self._share_used,
            "skill_decisions": self.skill_decisions(),
            "peers": [{**peer, "has_token": bool(self._secret(_PEER_TOKEN + peer["peer_id"]))}
                      for peer in self.list_peers()],
            "org": self.org_status(),
            "offers_waiting": self.inbox.pending_count(),
            "transports": transports,
            "mailbox_count": len(self._mailbox),
            "last_push_at": self._last_push_at,
            "last_pull_at": self._last_pull_at,
        }

    def set_device_label(self, label: str) -> dict[str, Any]:
        cleaned = (label or "").strip()[:80]
        if not cleaned:
            raise E2ESyncError("device label must not be empty")
        with self._lock:
            self._device_label = cleaned
            self._save_state()
        return {"ok": True, "device_id": self.device_id, "device_label": self._device_label}

    def set_skill_sync(self, skill_name: str, enabled: bool) -> dict[str, Any]:
        slug = (skill_name or "").strip().lower()
        if not _SKILL_SLUG_RE.fullmatch(slug):
            raise E2ESyncError(f"invalid skill name {skill_name!r}")
        with self._lock:
            self._skill_policies[slug] = bool(enabled)
            self._save_state()
        return {"ok": True, "skill": slug, "sync_enabled": bool(enabled), **self._sharing_check(slug, enabled)}

    def set_share_used(self, enabled: bool) -> dict[str, Any]:
        """Whether a skill the owner did not name goes along once it was used on this hub (H349)."""
        with self._lock:
            self._share_used = enabled is True
            self._save_state()
        return {"ok": True, "share_used": self._share_used,
                "sends": [row["skill"] for row in self.skill_decisions() if row["send"]]}

    def note_withdrawn(self, folder: str, *, again: bool = True) -> bool:
        """The owner took a skill's approval back (H619): the next push tells the owner's other hubs.
        ``again``: it was in use until now, so this is a new withdrawal and not the noted one once more.
        Returns whether there is something to tell: a skill that was never to be shared stays unnamed."""
        slug = (folder or "").strip().lower()
        with self._lock:
            if not transfer.FOLDER.match(slug) or not (
                    slug in self._skill_policies or self._share_used or slug in self._sent_skills):
                return False
            if again or slug not in self._withdrawn:
                held = self._installed_folder(slug)
                address = transfer.installed_address(held.parent, held.name) if held is not None else None
                self._withdrawn[slug] = {"at": time.time(), "address": address or ""}
                self._save_state()
        return True

    def _still_withdrawn(self) -> dict[str, float]:
        """The withdrawals to pass on. One whose skill is approved again here is over; another version
        in its place is not that skill, and the hubs that hold the withdrawn one still have to hear."""
        for slug, row in list(self._withdrawn.items()):
            folder = self._installed_folder(slug)
            if (folder is not None and not (folder / "PENDING_REVIEW").exists()
                    and transfer.installed_address(folder.parent, folder.name) == row["address"]):
                self._withdrawn.pop(slug, None)
        return {slug: row["at"] for slug, row in self._withdrawn.items()}

    def _take_withdrawals(self, records: list[dict], sent_again: set) -> list[dict]:
        out = []
        for record in records:
            source, folder, at = record.get("device_id"), record.get("folder"), record.get("at")
            if (not isinstance(source, str) or not 1 <= len(source) <= 80 or not isinstance(folder, str)
                    or not transfer.FOLDER.match(folder) or isinstance(at, bool) or not isinstance(at, (int, float))
                    or not math.isfinite(at)):
                out.append({"skill": transfer.label(folder), "ok": False, "reason": "malformed"})
                continue
            try:
                held = transfer.withdraw_received(
                    self.inbox, self.installed_dir(), source=source, folder=folder, at=float(at),
                    source_label=transfer.label(record.get("device_label"), 80), sent_again=(source, folder) in sent_again)
            except (OSError, sqlite3.Error, transfer.TransferRefused):
                logger.warning("E2E sync: a skill another hub withdrew could not be taken out of use", exc_info=True)
                out.append({"skill": folder, "ok": False, "reason": "not_withdrawn"})
                continue
            if held:
                self.note_withdrawn(folder)       # hubs that got it from this one hear of it in turn
                out.append({"skill": folder, "ok": True})
        return out

    def skill_decisions(self) -> list[dict[str, Any]]:
        """Each installed skill: whether the next push to the owner's devices takes it, and why (H349).

        The owner's word about one skill comes first. The rest stay, unless the owner asked for
        the ones they use (:meth:`set_share_used`): then the counts decide. A skill that was used
        here goes; one that was only read, never touched, retired or that ships with Nerva stays,
        and so does every one when the counts cannot be read. One that waits for review or runs
        only in the sandbox stays whatever was decided. The counts are never sent."""
        from agents.core.skills.loader import loader_name
        from agents.core.skills.usage import ORIGIN_BUNDLED, STATE_ACTIVE, usage_summary

        store = self._usage() if self._usage is not None else None
        try:
            folders = sorted(self.installed_dir().iterdir())
        except OSError:
            return []
        rows = []
        for folder in folders:
            slug = folder.name.lower()
            if not _SKILL_SLUG_RE.fullmatch(slug) or not (folder / "SKILL.md").is_file():
                continue
            counts = usage_summary(store, loader_name(folder) or folder.name)
            used, read = counts["use_count"], counts["view_count"]
            if slug in self._skill_policies:
                send = self._skill_policies[slug]
                reason = "you_chose" if send else "you_refused"
            else:
                reason = ("not_chosen" if not self._share_used else "shipped" if counts["origin"] == ORIGIN_BUNDLED
                          else "retired" if counts["state"] != STATE_ACTIVE else "used" if used
                          else "only_read" if read else "never_used")
                send = reason == "used"
            held = next((why for marker, why in _HELD_BACK.items() if (folder / marker).exists()), "")
            if send and held:
                send, reason = False, held
            rows.append({"skill": slug, "send": send, "reason": reason, "why": _WHY_SENT[reason],
                         "use_count": used, "view_count": read, "last_used_at": counts["last_used_at"]})
        return rows

    def _sharing_check(self, slug: str, wanted: bool) -> dict[str, Any]:
        """Whether an installed skill can really be sent, said when it is switched on."""
        if not wanted or (self._resolved_skills_dir() / slug).is_dir():
            return {}
        folder = self._installed_folder(slug)
        if folder is None:
            return {"warning": f"no installed skill has the folder name {slug}; nothing is sent until one does"}
        try:
            return {"address": transfer.pack(folder).address}
        except transfer.TransferRefused as exc:
            return {"warning": f"{slug} is not sent as it is now: {exc.detail}"}

    def _installed_folder(self, slug: str) -> Path | None:
        try:
            return next((entry for entry in sorted(self.installed_dir().iterdir())
                         if entry.name.lower() == slug and (entry / "SKILL.md").is_file()), None)
        except OSError:
            return None

    def is_skill_sync_enabled(self, skill_name: str) -> bool:
        slug = (skill_name or "").strip().lower()
        return self._skill_policies.get(slug, True)

    def add_peer(  # nosec B107 - empty means that hub asks for no token
            self, peer_id: str, url: str, label: str = "", token: str = "") -> dict[str, Any]:
        """``token`` is the other hub's user token, kept in the secret store. Without one, the
        token given earlier stays only while the address does."""
        pid = (peer_id or "").strip()[:64]
        clean_url = _hub_url(url, with_token=bool(token))
        if not pid:
            raise E2ESyncError("valid peer_id and http(s) url required")
        known = self._peers.get(pid)
        if token:
            self._store().set(_PEER_TOKEN + pid, token)
        elif known is None or known.get("url") != clean_url:
            self._forget(_PEER_TOKEN + pid)
        entry = {"peer_id": pid, "url": clean_url, "label": (label or pid).strip()[:80]}
        with self._lock:
            self._peers[pid] = entry
            self._save_state()
        self._refresh_reach()
        return {"ok": True, "peer": dict(entry)}

    def remove_peer(self, peer_id: str) -> bool:
        pid = (peer_id or "").strip()
        with self._lock:
            removed = self._peers.pop(pid, None) is not None
            if removed:
                self._save_state()
        if removed:
            self._forget(_PEER_TOKEN + pid)
            self._refresh_reach()
        return removed

    def _forget(self, name: str) -> None:
        try:
            if name in self._store():
                self._store().delete(name)
        except Exception as exc:
            raise E2ESyncError("a stored value could not be removed") from exc

    def _refresh_reach(self) -> None:
        """Only the hubs that are configured now can be reached."""
        from agents.core.plugin_gate import set_dynamic_domains

        set_dynamic_domains(HttpPeerSyncTransport.plugin,
                            [*(peer["url"] for peer in self.list_peers()), self._org.get("url", "")])

    def list_peers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._peers.values()]

    # ── the organisation's mirror ────────────────────────────────────────────

    def org_status(self) -> dict[str, Any] | None:
        if not self._org:
            return None
        return {"name": self._org["name"], "author": self._org["author"], "folder": self._org["folder"],
                "url": self._org["url"], "skills": sorted(self._org_skills),
                "has_key": bool(self._secret(_ORG_KEY)), "has_token": bool(self._secret(_ORG_TOKEN))}

    def join_org(self, name: str, author: str, key: str, *, folder: str = "", url: str = "",
                 token: str = "") -> dict[str, Any]:
        """Use an organisation's mirror: a shared folder, or a hub that holds it. ``key`` is
        the organisation's own, never this owner's device key."""
        clean_name, clean_author = transfer.label(name), transfer.label(author)
        if not clean_name or not clean_author:
            raise E2ESyncError("give the organisation a name, and the name your skills carry there")
        if bool(folder) == bool(url):
            raise E2ESyncError("give the mirror's shared folder or its hub's address, one of the two")
        if len(key or "") < _MIN_ORG_KEY_CHARS:
            raise E2ESyncError(f"the organisation's key needs at least {_MIN_ORG_KEY_CHARS} characters")
        if key == env_str(_ENV_KEY):
            raise E2ESyncError("that is your own device key; the organisation needs one of its own")
        if _crypto() is None:
            raise E2ESyncError("encryption is not available on this hub")
        if url:
            url = _hub_url(url, with_token=bool(token))
        else:
            if not Path(folder).is_absolute() or not os.path.isdir(folder):
                raise E2ESyncError("the mirror's folder must be the full path of a folder that exists")
            spool = env_str(_ENV_SPOOL).strip()
            if spool and Path(spool).resolve() == Path(folder).resolve():
                raise E2ESyncError("that folder already carries your own devices' sync; use another one")
        with self._org_use:
            return self._use_org(clean_name, clean_author, key, folder, url, token)

    def _use_org(self, clean_name: str, clean_author: str, key: str, folder: str, url: str, token: str) -> dict[str, Any]:
        same = self._org.get("name") == clean_name
        moved = bool(self._org) and not (same and (self._org["folder"], self._org["url"]) == (folder, url))
        warning = self._take_back() if moved else ""      # at the address it was sent to
        self._store().set(_ORG_KEY, key)
        if token:
            self._store().set(_ORG_TOKEN, token)
        else:
            self._forget(_ORG_TOKEN)
        with self._lock:
            self._org = {"name": clean_name, "author": clean_author, "folder": folder, "url": url,
                         "member": self._org["member"] if same else uuid.uuid4().hex[:16],
                         "proposed": self._org["proposed"] if same and not moved else ""}
            if not same:
                self._org_skills = set()     # what was named for one organisation is not for the next
            self._save_state()
        self._refresh_reach()
        return {"ok": True, "org": self.org_status(), **({"warning": warning} if warning else {})}

    def _take_back(self) -> str:
        """Withdraw everything this member has in the mirror; "" or why it is still there."""
        if not self._org.get("proposed"):
            return ""
        why = "encrypted sync is switched off"
        if sync_enabled():
            if self._push_org(withdraw=True)["ok"]:
                return ""
            why = "it could not be reached, or did not take the change"
        logger.warning("what this hub proposed to an organisation could not be taken back from its mirror")
        return f"what you proposed to {self._org['name']} may still be in its mirror: {why}"

    def leave_org(self) -> dict[str, Any]:
        with self._org_use:
            return self._leave_org()

    def _leave_org(self) -> dict[str, Any]:
        if not self._org:
            return {"ok": False}
        warning = self._take_back()
        out: dict[str, Any] = {"ok": True, **({"warning": f"left the organisation; {warning}"} if warning else {})}
        self._forget(_ORG_KEY)
        self._forget(_ORG_TOKEN)
        with self._lock:
            self._org, self._org_skills = {}, set()
            self._save_state()
        self._refresh_reach()
        return out

    def share_with_org(self, skill_name: str, shared: bool) -> dict[str, Any]:
        slug = (skill_name or "").strip().lower()
        if not transfer.FOLDER.match(slug):
            raise E2ESyncError(f"invalid skill name {skill_name!r}")
        if not self._org:
            raise E2ESyncError("this hub has joined no organisation")
        with self._lock:
            (self._org_skills.add if shared else self._org_skills.discard)(slug)
            self._save_state()
        out: dict[str, Any] = {"ok": True, "skill": slug, "shared_with_org": bool(shared)}
        if shared:
            folder = self._installed_folder(slug)
            try:
                if folder is None:
                    out["warning"] = f"no installed skill has the folder name {slug}; nothing is sent until one does"
                else:
                    out["address"] = transfer.pack(folder).address
            except transfer.TransferRefused as exc:
                out["warning"] = f"{slug} is not sent as it is now: {exc.detail}"
        return out

    def _org_fernet(self):
        secret = self._secret(_ORG_KEY)
        if self._org_cipher[0] != secret or self._org_cipher[1] is None:
            self._org_cipher = (secret, _fernet_of(secret))
        return self._org_cipher[1]

    def _org_transport(self) -> SyncTransport:
        if self._org["folder"]:
            return DirectorySyncTransport(self._org["folder"], owner=self._org["name"])
        return HttpPeerSyncTransport(
            peers_provider=lambda: [{"peer_id": self._org["name"], "url": self._org["url"]}],
            requester=self._peer_requester, token_of=lambda _peer_id: self._secret(_ORG_TOKEN))

    def _push_org(self, *, withdraw: bool = False) -> dict[str, Any]:
        cipher = self._org_fernet()
        if cipher is None and not withdraw:       # an empty list needs no key
            return {"ok": False, "reason": "org_key_missing", "skills": [], "left_out": []}
        # An author the skill already has stays its author; the rest carry this member's name.
        entries, sent, left_out = self._skill_entries(
            [] if withdraw else sorted(self._org_skills), cipher,
            {"device_id": self._org["member"], "device_label": self._org["author"]},
            author=self._org["author"], outer=f"org-{self._org['member']}")
        manifest = {"enabled": True, "device": f"org-{self._org['member']}", "kind": "org_skills",
                    "count": len(entries), "entries": entries,
                    "digest": hashlib.sha256("".join(e["ct"] for e in entries).encode("ascii")).hexdigest()}
        if entries:
            self._note_proposed("yes")            # before it is sent: a reply that gets lost is no proof it was not
        delivery = self._org_transport().send_manifest(manifest)
        if not entries and delivery.get("ok"):
            self._note_proposed("")
        return {"ok": bool(delivery.get("ok")), "skills": sent, "left_out": left_out, "delivery": delivery}

    def _note_proposed(self, state: str) -> None:
        """Whether the mirror may hold something of this member's: leaving takes it back."""
        with self._lock:
            if self._org and self._org.get("proposed") != state:
                self._org["proposed"] = state
                self._save_state()

    def _pull_org(self) -> dict[str, Any]:
        cipher = self._org_fernet()
        if cipher is None:
            return {"ok": False, "reason": "org_key_missing"}
        source = self._org_transport()
        received: list[dict] = []
        for manifest in source.fetch_manifests(exclude_device=f"org-{self._org['member']}"):
            if manifest.get("kind") != "org_skills":
                continue                      # a hub that holds the mirror may hold other mail too
            for record in self._open_entries(manifest, cipher):
                if record.get("device_id") != self._org["member"]:
                    received.append(record)
        out = self._offer_packages(received, tier="org")
        unreached = list(getattr(source, "unreached", []))
        return {"ok": not out["refused"] and not unreached, "unreached": unreached, **out}

    # ── installed skills as content-addressed packages ───────────────────────

    def _open_entries(self, manifest: dict[str, Any], cipher) -> list[dict]:
        out = []
        for envelope in manifest.get("entries") or [] if isinstance(manifest, dict) else []:
            try:
                record = json.loads(cipher.decrypt(envelope["ct"].encode("ascii")).decode("utf-8"))
            except Exception:
                logger.warning("E2E sync: dropping an entry that this key does not open")
                continue
            if isinstance(record, dict):
                out.append(record)
        return out

    def _skill_entries(self, slugs, cipher, identity: dict[str, str], *, author: str = "", outer: str = ""):
        """The encrypted entries of these installed skills; which went in, which did not and why."""
        entries: list[dict] = []
        sent, left_out, room = [], [], _MAX_SKILL_ENTRY_BYTES
        carried: set[str] = set()
        for slug in slugs:
            folder = self._installed_folder(slug)
            if folder is None:
                left_out.append({"skill": slug, "reason": "not_installed", "detail": "no installed skill has this folder name"})
                continue
            try:
                package = transfer.pack(folder)
            except transfer.TransferRefused as exc:
                left_out.append({"skill": slug, "reason": exc.code, "detail": exc.detail})
                continue
            tried = set(carried)
            rows = [cipher.encrypt(json.dumps({**record, **identity}, sort_keys=True).encode("utf-8")).decode("ascii")
                    for record in transfer.records(package, author=author, sent=tried)]
            weight = sum(len(row) + 200 for row in rows)
            if weight > room:
                left_out.append({"skill": slug, "reason": "no_room", "detail": "the skills shared before it fill one push"})
                continue
            room, carried = room - weight, tried
            entries.extend({"v": 1, "device": outer or self.device_id, "ct": row, "ts": time.time()} for row in rows)
            sent.append({"skill": slug, "address": package.address})
        return entries, sent, left_out

    def _offer_packages(self, received: list[dict], *, tier: str) -> dict[str, list]:
        """Turn what arrived into offers for the owner; nothing is installed here."""
        from agents.core.security.quarantine import detect_injection_normalized

        out: dict[str, list] = {"offers": [], "refused": []}
        blobs = transfer.blobs_of(received)
        for record in received:
            if record.get("artefact_type") != transfer.PACKAGE:
                continue
            named = transfer.label(record.get("folder"))
            source = record.get("device_id")
            try:
                if not isinstance(source, str) or not 1 <= len(source) <= 80:
                    raise transfer.TransferRefused("invalid_source_identity", "it does not say which hub sent it")
                package = transfer.unpack(record, blobs)
                if tier == "devices" and self._skill_policies.get(package.folder) is False:
                    out["offers"].append({"skill": package.folder, "status": "switched_off_here"})
                    continue
                if (detect_injection_normalized(package.files["SKILL.md"].decode("utf-8"))
                        or detect_injection_normalized(package.author)):      # both reach the model's prompt
                    raise transfer.TransferRefused("injection", "its SKILL.md or author tries to give the model orders")
                status = self.inbox.receive(
                    package, tier=tier, source=source, source_label=transfer.label(record.get("device_label"), 80),
                    installed=transfer.installed_address(self.installed_dir(), package.folder),
                    came_as=transfer.shared_by(self.installed_dir() / package.folder).get("address", ""))
                out["offers"].append({"skill": package.folder, "address": package.address, "status": status})
            except transfer.TransferRefused as exc:
                out["refused"].append({"skill": named, "reason": exc.code, "detail": exc.detail})
            except (OSError, sqlite3.Error):
                logger.warning("E2E sync: an offered skill could not be kept", exc_info=True)
                out["refused"].append({"skill": named, "reason": "inbox_unavailable",
                                       "detail": "this hub could not write it down; pull again"})
        return out

    # ── ciphertext-only peer mailbox ─────────────────────────────────────────

    def _mailbox_file(self, device: str) -> Path:
        state = self._resolved_state_path()
        return state.with_name(state.name + ".mailbox") / f"{hashlib.sha256(device.encode()).hexdigest()[:32]}.json"

    def _load_mailbox(self) -> None:
        """What other hubs left here outlives a restart: a mirror that forgot it would be empty."""
        folder = self._mailbox_file("").parent
        try:
            found = sorted((p for p in folder.glob("*.json") if p.is_file()), key=lambda p: p.stat().st_mtime)
        except OSError:
            return
        for path in found[-_MAX_MAILBOX_ITEMS:]:
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
                if self._mailbox_file(manifest["device"]) == path:
                    self._mailbox[manifest["device"]] = manifest
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                logger.warning("E2E sync: a stored manifest could not be read", exc_info=True)

    def _drop_mailbox(self, device: str) -> None:
        self._mailbox.pop(device, None)
        self._mailbox_file(device).unlink(missing_ok=True)

    def accept_peer_manifest(self, manifest: dict[str, Any]) -> dict[str, Any]:
        """Store an inbound encrypted manifest from another device (ciphertext only)."""
        if not isinstance(manifest, dict):
            raise E2ESyncError("manifest must be a JSON object")
        device = str(manifest.get("device") or "").strip()[:80]
        entries = manifest.get("entries")
        if not device or not isinstance(entries, list):
            raise E2ESyncError("manifest requires device and entries list")
        raw_len = len(json.dumps(manifest))
        if raw_len > _MAX_MAILBOX_JSON_BYTES:
            raise E2ESyncError("manifest exceeds size bound")
        for env in entries:
            if not isinstance(env, dict) or not isinstance(env.get("ct"), str):
                raise E2ESyncError("manifest entries must contain ciphertext envelopes only")
            if set(env) - {"v", "device", "ct", "ts"}:
                raise E2ESyncError("plaintext fields are forbidden in ciphertext envelopes")
        manifest = {**manifest, "device": device}
        with self._lock:
            try:
                self._mailbox.pop(device, None)      # its file stays until the new one replaces it
                while self._mailbox and (
                        len(self._mailbox) >= _MAX_MAILBOX_ITEMS
                        or raw_len + sum(len(json.dumps(m)) for m in self._mailbox.values()) > _MAX_MAILBOX_TOTAL_BYTES):
                    self._drop_mailbox(next(iter(self._mailbox)))
                _write_private_json(self._mailbox_file(device), manifest)
            except OSError as exc:
                raise E2ESyncError("this hub could not store the manifest") from exc
            self._mailbox[device] = manifest
        return {"ok": True, "device": device, "count": len(entries)}

    def list_peer_manifests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(m) for m in self._mailbox.values()]

    # ── envelope ─────────────────────────────────────────────────────────────

    def encrypt_record(self, record: dict) -> dict:
        if self._fernet is None:
            raise E2ESyncError("E2E sync unavailable (no crypto / no shared secret)")
        plaintext = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
        token = self._fernet.encrypt(plaintext).decode("ascii")
        return {"v": 1, "device": self.device_id, "ct": token, "ts": time.time()}

    def decrypt_record(self, envelope: dict) -> dict:
        if self._fernet is None:
            raise E2ESyncError("E2E sync unavailable (no crypto / no shared secret)")
        ct = (envelope or {}).get("ct")
        if not ct:
            raise E2ESyncError("envelope has no ciphertext")
        try:
            plaintext = self._fernet.decrypt(ct.encode("ascii"))
        except Exception as e:
            raise E2ESyncError("decryption failed (tamper / wrong key)") from e
        try:
            return json.loads(plaintext.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            raise E2ESyncError("invalid encrypted record") from None

    # ── manifest ─────────────────────────────────────────────────────────────

    def build_push(self, records: "list[dict]", kind: str = "memory") -> dict:
        if not self.enabled():
            return {"enabled": False, "kind": kind, "count": 0, "entries": []}
        entries = [self.encrypt_record(r) for r in (records or [])]
        digest = hashlib.sha256("".join(e["ct"] for e in entries).encode("ascii")).hexdigest()
        return {
            "enabled": True,
            "device": self.device_id,
            "kind": kind,
            "count": len(entries),
            "entries": entries,
            "digest": digest,
        }

    def apply_pull(self, manifest: dict) -> "list[dict]":
        """Decrypt a manifest from another device. Skips own-device and any
        entry that fails authentication (never silently trusts bad ciphertext)."""
        if not self.enabled() or not manifest or not manifest.get("entries"):
            return []
        out: list[dict] = []
        for env in manifest["entries"]:
            if not isinstance(env, dict):
                continue
            try:
                record = self.decrypt_record(env)
                # Device-state identity comes from authenticated plaintext, never
                # the mutable outer transport label. Keep legacy memory behavior.
                identity = record.get("device_id") if isinstance(record, dict) else None
                if (identity == self.device_id or identity is None and env.get("device") == self.device_id
                        or identity and identity == self._former_device_id):
                    continue
                out.append(record)
            except E2ESyncError:
                logger.warning("E2E sync: dropping unverifiable entry", exc_info=True)
        return out

    # ── H040 config + skills artefact collection & application ───────────────

    def collect_sync_artefacts(
        self,
        *,
        include_config: bool = True,
        include_skills: bool = True,
    ) -> list[dict[str, Any]]:
        """Collect secret-free declared settings and enabled user skills for sync."""
        artefacts: list[dict[str, Any]] = []
        if include_config:
            from agents.core import settings_db

            exported = settings_db.export_settings()
            artefacts.append(
                {
                    "artefact_type": "config",
                    "device_id": self.device_id,
                    "device_label": self.device_label,
                    "document": {
                        "format": exported["format"],
                        "exported_at": exported["exported_at"],
                        "settings": exported["settings"],
                    },
                }
            )
        if include_skills:
            sdir = self._resolved_skills_dir()
            if sdir.is_dir():
                for child in sorted(sdir.iterdir()):
                    if not child.is_dir():
                        continue
                    slug = child.name.strip().lower()
                    if not _SKILL_SLUG_RE.fullmatch(slug):
                        continue
                    if not self.is_skill_sync_enabled(slug):
                        continue
                    skill_md_path = child / "SKILL.md"
                    if not skill_md_path.is_file():
                        continue
                    try:
                        raw_md = skill_md_path.read_bytes()
                        if len(raw_md) > _MAX_SKILL_MD_BYTES:
                            continue
                        md_text = raw_md.decode("utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    manifest_meta: dict[str, Any] = {}
                    sidecar = child / "manifest.json"
                    if sidecar.is_file():
                        try:
                            parsed = json.loads(sidecar.read_text(encoding="utf-8"))
                            if isinstance(parsed, dict):
                                manifest_meta = parsed
                        except (OSError, ValueError):
                            pass
                    artefacts.append(
                        {
                            "artefact_type": "skill",
                            "slug": slug,
                            "skill_md": md_text,
                            "manifest": manifest_meta,
                            "sha256": hashlib.sha256(raw_md).hexdigest(),
                            "device_id": self.device_id,
                            "device_label": self.device_label,
                        }
                    )
        return artefacts

    def _incoming_path(self) -> Path:
        state = self._resolved_state_path()
        return state.with_name(state.name + ".incoming.sqlite3")

    def _stage_candidate(self, candidate: dict[str, Any]) -> dict[str, str]:
        """Atomically retain an encrypted immutable candidate, never an apply receipt."""
        canonical = json.dumps(candidate, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False).encode("ascii")
        if len(canonical) > _MAX_PENDING_RECORD_BYTES:
            raise E2ESyncError("stage_capacity_exhausted")
        fingerprint = hashlib.sha256(b"nerva-sync-stage-v1\0" + canonical).hexdigest()
        payload = json.dumps(self.encrypt_record(candidate), separators=(",", ":"))
        path = self._incoming_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode)
                or os.name != "nt" and (stat.S_IMODE(info.st_mode) & 0o077
                                        or info.st_uid != os.getuid())):
            raise E2ESyncError("stage_unavailable")
        conn = sqlite3.connect(path, timeout=5, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            application = conn.execute("PRAGMA application_id").fetchone()[0]
            if application == 0:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise E2ESyncError("stage_unavailable")
                conn.execute(f"PRAGMA application_id={_INBOX_APPLICATION_ID}")
            elif application != _INBOX_APPLICATION_ID:
                raise E2ESyncError("stage_unavailable")
            conn.execute("CREATE TABLE IF NOT EXISTS incoming_candidates ("
                         "fingerprint TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            previous = conn.execute("SELECT payload FROM incoming_candidates WHERE fingerprint=?",
                                    (fingerprint,)).fetchone()
            if previous is not None:
                restored = self.decrypt_record(json.loads(previous[0]))
                if restored != candidate:
                    raise E2ESyncError("stage_unavailable")
                status = "already_staged"
            else:
                count, size = conn.execute(
                    "SELECT count(*), COALESCE(sum(length(payload)),0) FROM incoming_candidates"
                ).fetchone()
                if count >= _MAX_PENDING_CANDIDATES or size + len(payload) > _MAX_PENDING_BYTES:
                    raise E2ESyncError("stage_capacity_exhausted")
                conn.execute("INSERT INTO incoming_candidates(fingerprint,payload) VALUES (?,?)",
                             (fingerprint, payload))
                status = "staged"
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {"fingerprint": fingerprint, "status": status}

    def apply_synced_artefacts(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Stage incoming candidates for owner review; automatic application is disabled.

        This containment does not install skills, write settings, resolve competing
        changes, or acknowledge successful application. Staging receipts are separate
        from the still-unimplemented atomic application/reconciliation protocol.
        """
        from agents.core import settings_db
        from agents.core.security.quarantine import detect_injection_normalized
        from agents.core.settings_interpolation import has_refs

        result: dict[str, Any] = {
            "inbound_mode": "stage_only", "config_applied": 0, "config_errors": [],
            "skills_applied": [], "skills_skipped_disabled": [], "skills_quarantined": [],
            "source_devices": [], "config_pending_import": [], "skills_pending_install": [],
            "staging_errors": [], "config_excluded": [],
        }
        specs = {(row["category"], row["key"]) for row in settings_db.DEFAULTS}
        seen = set()
        packages = [rec for rec in records if isinstance(rec, dict)
                    and rec.get("artefact_type") in (transfer.PACKAGE, transfer.BLOB)]
        if packages:
            result["skill_offers"] = self._offer_packages(packages, tier="devices")
            result["packages_refused"] = len(result["skill_offers"]["refused"])
        withdrawals = [rec for rec in records if isinstance(rec, dict) and rec.get("artefact_type") == transfer.WITHDRAWN]
        if withdrawals:
            result["skills_withdrawn"] = self._take_withdrawals(
                withdrawals, {(rec.get("device_id"), rec.get("folder")) for rec in packages
                              if isinstance(rec.get("device_id"), str) and isinstance(rec.get("folder"), str)})
            result["packages_refused"] = result.get("packages_refused", 0) + sum(
                not row["ok"] for row in result["skills_withdrawn"])
        for rec in records:
            kind = rec.get("artefact_type") if isinstance(rec, dict) else None
            if kind in (transfer.PACKAGE, transfer.BLOB, transfer.WITHDRAWN):
                continue
            if not isinstance(kind, str) or kind not in {"config", "skill"}:
                result["staging_errors"].append({"reason": "invalid_candidate"})
                continue
            source = rec.get("device_id")
            if not isinstance(source, str) or not 1 <= len(source) <= 80:
                result["staging_errors"].append({"artefact_type": kind, "reason": "invalid_source_identity"})
                continue
            candidate: dict[str, Any] = {"artefact_type": kind, "device_id": source}
            extra: dict[str, Any] = {}
            try:
                if kind == "config":
                    doc = rec.get("document")
                    if (not isinstance(doc, dict) or doc.get("format", settings_db.EXPORT_FORMAT) != settings_db.EXPORT_FORMAT
                            or not isinstance(doc.get("settings"), dict)):
                        raise ValueError("invalid_config")
                    wanted = {}
                    total = 0
                    for category, values in doc["settings"].items():
                        if not isinstance(category, str) or not isinstance(values, dict):
                            raise ValueError("invalid_config")
                        total += len(values)
                        if total > settings_db.MAX_IMPORT_KEYS:
                            raise ValueError("invalid_config")
                        for key, value in values.items():
                            if not isinstance(key, str):
                                raise ValueError("invalid_config")
                            if ((category, key) in settings_db.EXPORT_EXCLUDED
                                    or (category, key) in settings_db.ROUTE_ONLY
                                    or settings_db.is_secret_setting(category, key)
                                    or settings_db._looks_like_credential(value) or has_refs(value)):
                                name = f"{category}.{key}" if (category, key) in specs else "undeclared_credential"
                                result["config_excluded"].append(name)
                                continue
                            if (category, key) not in specs:
                                raise ValueError("invalid_config")
                            wanted.setdefault(category, {})[key] = value
                        if settings_db.validate_category(category, wanted.get(category, {})):
                            raise ValueError("invalid_config")
                    if not wanted:
                        continue
                    candidate["document"] = {"format": settings_db.EXPORT_FORMAT, "settings": wanted}
                else:
                    slug = rec.get("slug")
                    if not isinstance(slug, str) or not _SKILL_SLUG_RE.fullmatch(slug):
                        raise ValueError("invalid_skill")
                    if not self.is_skill_sync_enabled(slug):
                        result["skills_skipped_disabled"].append(slug)
                        continue
                    text = rec.get("skill_md")
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("invalid_skill")
                    raw = text.encode("utf-8")
                    digest = hashlib.sha256(raw).hexdigest()
                    if len(raw) > _MAX_SKILL_MD_BYTES or rec.get("sha256") not in (None, "", digest):
                        raise ValueError("invalid_skill")
                    findings = detect_injection_normalized(text)
                    if findings:
                        result["skills_quarantined"].append({"slug": slug, "findings": findings[:5]})
                        continue
                    candidate.update(slug=slug, skill_md=text, sha256=digest)
                    extra = {"slug": slug, "sha256": digest}
                json.dumps(candidate, allow_nan=False)  # finite, serializable before private staging
            except (ValueError, TypeError, RecursionError, UnicodeError):
                result["staging_errors"].append({"artefact_type": kind, "reason": "invalid_candidate"})
                continue
            try:
                receipt = self._stage_candidate(candidate)
            except (OSError, sqlite3.Error, E2ESyncError, ValueError, TypeError, RecursionError, UnicodeError) as exc:
                reason = "stage_capacity_exhausted" if str(exc) == "stage_capacity_exhausted" else "stage_unavailable"
                result["staging_errors"].append({"artefact_type": kind, "reason": reason})
                continue
            if receipt["fingerprint"] in seen:
                continue
            seen.add(receipt["fingerprint"])
            pending = {**receipt, **extra, "required_action": "owner_import" if kind == "config" else "owner_install",
                       "conflict": "automatic_apply_disabled"}
            result["config_pending_import" if kind == "config" else "skills_pending_install"].append(pending)
            if source not in result["source_devices"]:
                result["source_devices"].append(source)
            if kind == "skill":
                # One SKILL.md from the synced folder: offered like any other skill. It is staged
                # either way, so one that cannot be offered is named but does not fail the pull.
                files = {"SKILL.md": raw}
                offered = self._offer_packages(
                    [{**row, "device_id": source, "device_label": rec.get("device_label")}
                     for row in transfer.records(transfer.Package(slug, files, transfer.address_of(files)))],
                    tier="devices")
                known = result.setdefault("skill_offers", {"offers": [], "refused": []})
                known["offers"].extend(offered["offers"])
                known["refused"].extend(offered["refused"])
        return result

    def push_state(
        self,
        *,
        include_config: bool = True,
        include_skills: bool = True,
    ) -> dict[str, Any]:
        """Send config and opted-in skills to the owner's devices, and shared skills to the
        organisation's mirror. Each has its own key and either works without the other."""
        self._ensure_device_id()
        pushed = self._push_devices(include_config=include_config, include_skills=include_skills)
        org = None
        with self._org_use:
            if include_skills and self._org and sync_enabled():
                org = self._push_org()
        if org is not None:
            pushed["org"] = org
            if pushed["enabled"]:
                pushed["ok"] = pushed["ok"] and org["ok"]
            else:
                pushed.update(ok=org["ok"], enabled=True, reason="no_device_key", artefact_count=len(org["skills"]))
        return pushed

    def _push_devices(self, *, include_config: bool, include_skills: bool) -> dict[str, Any]:
        if not self.enabled():
            return {
                "ok": False,
                "enabled": False,
                "reason": "sync_disabled",
                "manifest": {"enabled": False, "kind": "device_state", "count": 0, "entries": []},
            }
        artefacts = self.collect_sync_artefacts(
            include_config=include_config, include_skills=include_skills
        )
        # Opted in by name, or used here when the owner asked for those (H349); the rest stay.
        chosen = {slug for slug, on in self._skill_policies.items() if on and include_skills
                  and (self._installed_folder(slug) or not (self._resolved_skills_dir() / slug).is_dir())}
        if include_skills:
            chosen |= {row["skill"] for row in self.skill_decisions() if row["send"]}
        chosen = sorted(chosen)
        # One that is installed travels whole, not also as the lone SKILL.md of the synced folder.
        artefacts = [row for row in artefacts if row.get("artefact_type") != "skill" or row.get("slug") not in chosen]
        manifest = self.build_push(artefacts, kind="device_state")
        sent: list[dict] = []
        left_out: list[dict] = []
        withdrawn: dict[str, float] = {}
        if include_skills:
            entries, sent, left_out = self._skill_entries(
                chosen, self._fernet, {"device_id": self.device_id, "device_label": self.device_label})
            withdrawn = self._still_withdrawn()
            entries.extend(self.encrypt_record({
                "artefact_type": transfer.WITHDRAWN, "folder": slug, "at": at, "device_id": self.device_id,
                "device_label": self.device_label}) for slug, at in sorted(withdrawn.items()))
            manifest["entries"].extend(entries)
            manifest["count"] = len(manifest["entries"])
            manifest["digest"] = hashlib.sha256("".join(e["ct"] for e in manifest["entries"]).encode("ascii")).hexdigest()
        with self._lock:
            self._sent_skills.update(row["skill"] for row in sent)
        deliveries = [t.send_manifest(manifest) for t in self._active_transports()]
        with self._lock:
            self._last_push_at = time.time()
            self._save_state()
        return {
            "ok": all(d.get("ok") for d in deliveries),
            "enabled": True,
            "device_id": self.device_id,
            "device_label": self.device_label,
            "artefact_count": len(artefacts) + len(sent),
            "skills_sent": sent,
            "skills_left_out": left_out,
            "skills_withdrawn": sorted(withdrawn),
            "deliveries": deliveries,
            "manifest": manifest,
        }

    def pull_state(self, *, manifest: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Fetch what the owner's devices and the organisation sent, and keep it for review."""
        self._ensure_device_id()
        pulled = self._pull_devices(manifest=manifest)
        org = None
        with self._org_use:
            if self._org and sync_enabled():
                org = self._pull_org()
        if org is not None:
            pulled["org"] = org
            if pulled["enabled"]:
                pulled["ok"] = pulled["ok"] and org["ok"]
            else:
                pulled.update(ok=org["ok"], enabled=True, reason="no_device_key")
        pulled["offers_waiting"] = self.inbox.pending_count()
        return pulled

    def _pull_devices(self, *, manifest: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self.enabled():
            return {"ok": False, "enabled": False, "reason": "sync_disabled", "records_decrypted": 0,
                    "inbound_mode": "stage_only", "config_pending_import": [], "skills_pending_install": [], "staging_errors": []}

        manifests: list[dict[str, Any]] = []
        if isinstance(manifest, dict) and manifest.get("entries"):
            manifests.append(manifest)
        for mb in self.list_peer_manifests():
            if mb.get("device") != self.device_id:
                manifests.append(mb)
        unreached: list[str] = []
        for t in self._active_transports():
            manifests.extend(t.fetch_manifests(exclude_device=self.device_id))
            unreached.extend(getattr(t, "unreached", []))

        decrypted: list[dict[str, Any]] = []
        for incoming in manifests:
            if incoming.get("kind") == "org_skills":
                continue                      # the organisation's, read under its own key
            # The peer's outer digest is not authentication or replay authority.
            decrypted.extend(self.apply_pull(incoming))

        applied = self.apply_synced_artefacts(decrypted)
        with self._lock:
            self._last_pull_at = time.time()
            self._save_state()
        return {
            "ok": (not applied["staging_errors"] and not unreached
                   and not applied.get("packages_refused")),
            "unreached": unreached,
            "enabled": True,
            "device_id": self.device_id,
            "device_label": self.device_label,
            "manifests_processed": len(manifests),
            "records_decrypted": len(decrypted),
            **applied,
        }

    def sync_now(self) -> dict[str, Any]:
        """Stage incoming candidates, then export local state; never reconcile/apply incoming state."""
        if not self.enabled() and not (self._org and sync_enabled()):
            return {"ok": False, "enabled": False, "inbound_mode": "stage_only", "reason": "sync_disabled"}
        pulled = self.pull_state()
        pushed = self.push_state()
        return {
            "ok": bool(pulled.get("ok") and pushed.get("ok")),
            "enabled": True,
            "device_id": self.device_id,
            "device_label": self.device_label,
            "inbound_mode": "stage_only",
            "pull": pulled,
            "push": {k: v for k, v in pushed.items() if k != "manifest"},
        }
