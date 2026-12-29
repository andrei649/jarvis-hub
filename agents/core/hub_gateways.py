"""The owner's named gateways: this hub, and the other Nerva hubs the desktop can switch to (H175).

A gateway is a hub address the owner typed in the desktop settings. The registry holds
exactly one built-in entry (``local``, this hub) that cannot be edited or removed, plus:

- ``local``   another hub on this computer, loopback only (a second profile, a test hub);
- ``remote``  a hub reached over https. Plain http to another machine is refused: every hop
  on the way would read the access key (the same rule as ``agents/cli/client.py``);
- ``ssh``     a hub that listens on its own loopback, reached through an SSH port forward.

Nothing here opens a connection: ``hub_gateway_link`` does, and only for a request the owner
made. A gateway becomes primary, or is opened, only after a passed test of its present address
and access key; changing either makes it untested again (and takes the primary role back to
this hub). A primary whose test fails keeps the role, but new windows open this hub until it
passes again.

Access keys and extra header values live in an encrypted ``SecretStore`` beside the registry.
What :func:`public` returns says that one is saved, never what it is.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agents.core.env_config import names_secret
from agents.core.environments.ssh_transport import _HOST_RE, _USER_RE
from agents.core.paths import PROFILE_ENV, data_path, profile_error
from agents.core.persistence.json_store import atomic_write_json
from agents.core.secret_refs import HOLDS_THE_VALUE
from agents.core.secrets import SecretStore, SecretStoreError
from agents.core.security.store_seal import MaskedEdit, open_text, restore_edit
from agents.core.web_base_path import normalize_root_path

logger = logging.getLogger("jarvis.gateways")

LOCAL_ID = "local"
LOCAL_LABEL = "This hub"
KINDS = ("local", "remote", "ssh")
LAUNCH_MODES = ("primary", "last_used")
MAX_GATEWAYS = 32
MAX_HEADERS = 8
QUARANTINE_CAP = 20
#: A passed test older than this no longer lets a gateway *become* primary.
TEST_VALID_SECONDS = 3600
DEFAULT_HUB_PORT = 8080

_ID_RE = re.compile(r"gw_[0-9a-f]{16}")
_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}")
_HOST_KEY_RE = re.compile(
    r"(?:^|\s)((?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)"
    r"|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)"
    r" [A-Za-z0-9+/]{40,8000}={0,3})(?:\s|$)")
#: Headers the link itself sets, or that would change who the request speaks for.
_RESERVED_HEADERS = frozenset({
    "host", "connection", "content-length", "content-type", "transfer-encoding", "te", "upgrade",
    "trailer", "keep-alive", "expect", "cookie", "origin", "referer", "accept", "accept-encoding",
    "x-admin-token", "x-user-token", "x-csrf-token", "x-forwarded-for", "x-forwarded-host",
    "x-forwarded-proto", "x-real-ip", "forwarded",
})


class GatewayError(Exception):
    """A refusal with a stable code and a sentence the owner can act on."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _text(value: Any, name: str, limit: int, *, empty: bool = True) -> str:
    if value is None and empty:
        return ""
    if not isinstance(value, str):
        raise GatewayError("invalid_gateway", f"{name} must be text.")
    text = value.strip()
    if len(text) > limit or any(unicodedata.category(c) in ("Cc", "Cf") for c in text) \
            or (not text and not empty):
        raise GatewayError("invalid_gateway", f"{name} must be 1 to {limit} readable characters."
                           if not empty else f"{name} must be at most {limit} readable characters.")
    return text


def _port(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise GatewayError("invalid_gateway", f"{name} must be a number from 1 to 65535.")
    return value


def label_key(label: str) -> str:
    return unicodedata.normalize("NFKC", label).casefold()


def _is_loopback(host: str) -> bool:
    if host.rstrip(".") == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or bool(mapped and mapped.is_loopback)


def normalize_url(value: Any, kind: str) -> str:
    """The canonical base address, or a refusal. Two spellings of one address compare equal."""
    text = _text(value, "The address", 2048, empty=False)
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        raise GatewayError("invalid_address", "That is not a hub address.") from None
    if parts.scheme not in ("http", "https") or not host or port == 0:
        raise GatewayError("invalid_address",
                           "Enter the hub's full address, for example https://nerva.example.net.")
    if "@" in parts.netloc or "?" in text or "#" in text:
        raise GatewayError("invalid_address",
                           "The address must not hold a user name, a query or a fragment.")
    if not re.fullmatch(r"[a-z0-9._-]+|[0-9a-f:.]+", host):
        raise GatewayError("invalid_address", "That is not a hub address.")
    try:
        path = normalize_root_path(parts.path)
    except ValueError:
        raise GatewayError("invalid_address", "That address path cannot be used.") from None
    if kind == "local" and not _is_loopback(host):
        raise GatewayError("not_this_computer",
                           "A gateway on this computer uses a 127.0.0.1 or localhost address.")
    if kind == "remote" and parts.scheme != "https":
        raise GatewayError("https_required",
                           "A remote gateway needs https. For a hub without https, use an SSH "
                           "gateway: plain http would show the access key to every hop.")
    shown = f"[{host}]" if ":" in host else host
    if port and port != (443 if parts.scheme == "https" else 80):
        shown += f":{port}"
    return f"{parts.scheme}://{shown}{path}"


def _hub_dir(value: Any) -> str:
    """The folder Nerva is installed in on the far machine. It becomes one quoted word of a
    remote command, so characters that some login shell reads inside quotes are refused."""
    folder = _text(value, "The Nerva folder", 1024)
    if folder and (not re.match(r"~?/[^/]", folder) or re.search(r"""['"\\`$!]""", folder)):
        raise GatewayError("invalid_folder", "The Nerva folder must be a full path on that machine, "
                                             "without quotes, $, ! or backslashes.")
    return folder.rstrip("/")


def _profile(value: Any) -> str:
    name = _text(value, "The profile", 64)
    if name in ("", "default"):
        return ""
    if profile_error({PROFILE_ENV: name}) is not None:
        raise GatewayError("invalid_gateway", "That profile name cannot be used.")
    return name


def normalize_ssh(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {
            "host", "user", "port", "hub_port", "identity_file", "host_key", "hub_dir", "profile"}:
        raise GatewayError("invalid_gateway", "The SSH details are incomplete.")
    host = _text(raw.get("host"), "The SSH host", 255, empty=False).lower()
    user = _text(raw.get("user"), "The SSH user", 32, empty=False)
    # The shapes the governed terminal accepts: neither can start with "-", so ssh never
    # reads one as an option.
    if not _HOST_RE.fullmatch(host):
        raise GatewayError("invalid_address", "The SSH host must be a name or an IPv4 address.")
    if not _USER_RE.fullmatch(user):
        raise GatewayError("invalid_gateway", "That SSH user name cannot be used.")
    identity = _text(raw.get("identity_file"), "The key file", 1024)
    if identity and not Path(identity).expanduser().is_absolute():
        raise GatewayError("invalid_gateway", "The key file must be a full path on this computer.")
    pasted = _text((raw.get("host_key") or "").replace("\t", " ")
                   if isinstance(raw.get("host_key"), str) else raw.get("host_key"),
                   "The host key", 9000)
    found = _HOST_KEY_RE.search(pasted) if pasted else None
    if pasted and not found:
        raise GatewayError("invalid_gateway",
                           "The host key must be a public key line, such as "
                           "“ssh-ed25519 AAAA…”.")
    return {"host": host, "user": user, "port": _port(raw.get("port", 22), "The SSH port"),
            "hub_port": _port(raw.get("hub_port", DEFAULT_HUB_PORT), "The hub port"),
            "identity_file": identity, "host_key": found.group(1) if found else "",
            "hub_dir": _hub_dir(raw.get("hub_dir")), "profile": _profile(raw.get("profile"))}


def _header_name(name: Any) -> str:
    text = _text(name, "A header name", 64, empty=False)
    lowered = text.lower()
    if not _HEADER_NAME_RE.fullmatch(text) or lowered in _RESERVED_HEADERS \
            or lowered.startswith(("sec-", "proxy-", "x-nerva-")):
        raise GatewayError("invalid_header", f"“{text}” cannot be sent as an extra header.")
    return text


def _secret_value(value: Any, name: str) -> str:
    """A header value as typed: visible ASCII only, so it can never split a request."""
    if not isinstance(value, str) or not re.fullmatch(r"[\x20-\x7e]{1,4096}", value.strip()):
        raise GatewayError("invalid_gateway", f"{name} must be plain text of 1 to 4096 characters.")
    if names_secret(value):                     # H272: the other hub would be sent the name
        raise GatewayError("invalid_gateway", f"{name}: {HOLDS_THE_VALUE}.")
    return value.strip()


def address(entry: dict[str, Any]) -> str:
    """Where a gateway points, as one comparable string (also what the owner is shown)."""
    if entry.get("url"):
        return entry["url"]
    ssh = entry["ssh"]
    port = "" if ssh["port"] == 22 else f":{ssh['port']}"
    return f"ssh://{ssh['user']}@{ssh['host']}{port} → 127.0.0.1:{ssh['hub_port']}"


def checkout(entry: dict[str, Any]) -> tuple | None:
    """Which installation a gateway's hub runs from, when the owner has said so. Hubs of one
    installation (its profiles) share their code, so an update of one is an update of all."""
    ssh = entry.get("ssh")
    return (ssh["user"], ssh["host"], ssh["port"], ssh["hub_dir"]) if ssh and ssh["hub_dir"] else None


def _entry(raw: Any) -> dict[str, Any]:
    """One stored entry, checked as strictly as a new one; anything else is quarantined."""
    if not isinstance(raw, dict):
        raise GatewayError("invalid_gateway", "It is not a gateway record.")
    gid, kind, revision = raw.get("id"), raw.get("kind"), raw.get("revision")
    if not isinstance(gid, str) or not _ID_RE.fullmatch(gid):
        raise GatewayError("invalid_gateway", "Its id cannot be used.")
    if kind not in KINDS:
        raise GatewayError("invalid_gateway", "Its kind is unknown.")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise GatewayError("invalid_gateway", "Its revision cannot be used.")
    names = raw.get("header_names", [])
    if not isinstance(names, list) or len(names) > MAX_HEADERS:
        raise GatewayError("invalid_header", "Its extra headers cannot be used.")
    entry = {"id": gid, "kind": kind, "label": _text(raw.get("label"), "The name", 60, empty=False),
             "revision": revision, "token_set": raw.get("token_set") is True,
             "header_names": [_header_name(name) for name in names], "test": None}
    if kind == "ssh":
        entry["ssh"] = normalize_ssh(raw.get("ssh"))
    else:
        entry["url"] = normalize_url(raw.get("url"), kind)
    test = raw.get("test")
    if isinstance(test, dict) and isinstance(test.get("at"), (int, float)) \
            and isinstance(test.get("legs"), list) and test.get("revision") == revision:
        entry["test"] = {"ok": test.get("ok") is True, "at": float(test["at"]),
                         "revision": revision, "legs": test["legs"][:4]}
    return entry


def passed(entry: dict[str, Any]) -> bool:
    """Whether the last test of this exact address and access key passed."""
    test = entry.get("test")
    return bool(test and test["ok"] and test["revision"] == entry["revision"])


def _recent(entry: dict[str, Any]) -> bool:
    return passed(entry) and 0 <= time.time() - entry["test"]["at"] <= TEST_VALID_SECONDS


class GatewayRegistry:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else data_path("gateways")
        self.path = self.root / "gateways.json"
        self._lock = threading.RLock()
        self._stamp: tuple | None = None
        self._state = self._empty()
        self._secrets: SecretStore | None = None

    # ── storage ──────────────────────────────────────────────────────
    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"primary": LOCAL_ID, "launch_mode": "primary", "last_used": LOCAL_ID,
                "entries": {}, "quarantined": [], "damaged": False}

    def _store(self) -> SecretStore:
        if self._secrets is None:
            self._secrets = SecretStore(self.root / "gateway-access.enc")
        return self._secrets

    def _read(self) -> dict[str, Any]:
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            stamp = ("absent",)
        if stamp == self._stamp:
            return self._state
        self._state, self._stamp = (self._empty() if stamp == ("absent",) else self._parse()), stamp
        return self._state

    def _parse(self) -> dict[str, Any]:
        state = self._empty()
        text = self.path.read_bytes()
        try:
            raw = json.loads(open_text(text.decode("utf-8")))
            if not isinstance(raw, dict) or not isinstance(raw.get("gateways", []), list):
                raise ValueError("not a gateway registry")
        except (ValueError, RecursionError):
            # Keep what was there: the next save writes over the unreadable file.
            from agents.core.persistence.private_file import atomic_private_write

            atomic_private_write(self.path.with_suffix(".json.corrupt"),
                                 lambda tmp: tmp.write_bytes(text))
            logger.warning("the gateway registry could not be read; a copy was kept beside it")
            return {**state, "damaged": True}
        kept = [item for item in raw.get("quarantined", [])
                if isinstance(item, dict) and "entry" in item] \
            if isinstance(raw.get("quarantined", []), list) else []
        entries: dict[str, dict] = {}
        for item in raw.get("gateways", []):
            try:
                entry = _entry(item)
                if len(entries) >= MAX_GATEWAYS:
                    raise GatewayError("too_many_gateways", "There are too many gateways.")
                self._refuse_duplicate(entries, entry)
                entries[entry["id"]] = entry
            except (GatewayError, TypeError, ValueError, KeyError, AttributeError) as exc:
                kept.append({"reason": getattr(exc, "message", "It could not be read."),
                             "entry": item})
        state.update(entries=entries, quarantined=kept[-QUARANTINE_CAP:])
        if raw.get("launch_mode") in LAUNCH_MODES:
            state["launch_mode"] = raw["launch_mode"]
        for role in ("primary", "last_used"):
            # A hand-edited or untested entry never holds a role: this hub does. One whose last
            # test failed keeps it (an outage is not the owner changing their mind); nothing
            # opens it until a test passes again.
            if entries.get(raw.get(role) if isinstance(raw.get(role), str) else "", {}).get("test"):
                state[role] = raw[role]
        return state

    def _write(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.path, {
            "version": 1, "primary": state["primary"], "launch_mode": state["launch_mode"],
            "last_used": state["last_used"], "gateways": list(state["entries"].values()),
            "quarantined": state["quarantined"]}, sealed=True)
        self._stamp = None

    @staticmethod
    def _refuse_duplicate(entries: dict[str, dict], entry: dict) -> None:
        if label_key(entry["label"]) in (label_key(LOCAL_LABEL), LOCAL_ID):
            raise GatewayError("duplicate_label", "That name belongs to this hub.", 409)
        for other in entries.values():
            if other["id"] == entry["id"]:
                raise GatewayError("duplicate_id", "Another gateway has that id.", 409)
            if label_key(other["label"]) == label_key(entry["label"]):
                raise GatewayError("duplicate_label",
                                   f"A gateway named “{other['label']}” already exists.", 409)
            if address(other) == address(entry):
                raise GatewayError("duplicate_address",
                                   f"“{other['label']}” already points there.", 409)

    # ── reads ────────────────────────────────────────────────────────
    def get(self, gid: str) -> dict[str, Any]:
        with self._lock:
            entry = self._read()["entries"].get(gid)
            if entry is None:
                raise GatewayError("gateway_not_found", "That gateway is no longer saved here.", 404)
            return json.loads(json.dumps(entry))

    def all(self) -> list[dict[str, Any]]:
        """Every saved gateway, by name."""
        with self._lock:
            return sorted(json.loads(json.dumps(list(self._read()["entries"].values()))),
                          key=lambda row: (label_key(row["label"]), row["id"]))

    def launch_target(self) -> dict[str, Any] | None:
        """The gateway a new desktop window opens on, or ``None`` for this hub."""
        with self._lock:
            state = self._read()
            gid = state["last_used" if state["launch_mode"] == "last_used" else "primary"]
            entry = state["entries"].get(gid)
            return {"id": gid, "label": entry["label"]} if entry and passed(entry) else None

    def listing(self) -> dict[str, Any]:
        with self._lock:
            state = self._read()
            rows = [{"id": LOCAL_ID, "kind": "local", "label": LOCAL_LABEL, "built_in": True,
                     "address": "", "tested": True, "can_be_primary": True}]
            rows += sorted((public(entry) for entry in state["entries"].values()),
                           key=lambda row: (label_key(row["label"]), row["id"]))
            return {"gateways": rows, "primary": state["primary"],
                    "launch_mode": state["launch_mode"], "last_used": state["last_used"],
                    "damaged": state["damaged"],
                    "quarantined": [{"reason": str(item.get("reason") or "")[:200],
                                     "label": _shown_label(item.get("entry"))}
                                    for item in state["quarantined"]]}

    def access(self, gid: str) -> tuple[str, dict[str, str]]:
        """The stored access key and extra headers, for the link only."""
        entry = self.get(gid)
        if not entry["token_set"] and not entry["header_names"]:
            return "", {}
        try:
            saved = json.loads(self._store().get(gid) or "null")
        except (SecretStoreError, ValueError):
            saved = None
        if not isinstance(saved, dict) or saved.get("address") != address(entry) \
                or (entry["token_set"] and not saved.get("access")) \
                or set(entry["header_names"]) - set(saved.get("headers") or {}):
            raise GatewayError("access_unreadable",
                               "The saved access key cannot be read. Edit the gateway and enter "
                               "it again.", 409)
        return str(saved.get("access") or ""), {
            name: str(saved["headers"][name]) for name in entry["header_names"]}

    # ── changes ──────────────────────────────────────────────────────
    def connection(self, gid: str) -> tuple[dict[str, Any], str, dict[str, str]]:
        """An entry and its access key, read together: never one edit's address with another's key."""
        with self._lock:
            return (self.get(gid), *self.access(gid))

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        entry = {"id": "gw_" + secrets.token_hex(8), "kind": body.get("kind"), "revision": 1,
                 "label": body.get("label"), "url": body.get("url"), "ssh": body.get("ssh")}
        entry = _entry(entry)
        with self._lock:
            state = self._read()
            if len(state["entries"]) >= MAX_GATEWAYS:
                raise GatewayError("too_many_gateways",
                                   f"At most {MAX_GATEWAYS} gateways can be saved.", 409)
            self._refuse_duplicate(state["entries"], entry)
            self._save_access(entry, *self._new_access("", {}, body))
            entries = {**state["entries"], entry["id"]: entry}
            self._write({**state, "entries": entries})
            return public(entry)

    def update(self, gid: str, body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Change an entry; returns it and whether the connection itself changed.

        A new address never inherits the old one's access key: that would send one hub's
        key to another. A changed connection is untested, and stops being primary."""
        with self._lock:
            state = self._read()
            current = state["entries"].get(gid)
            if current is None:
                raise GatewayError("gateway_not_found", "That gateway is no longer saved here.", 404)
            if body.get("expected_revision") != current["revision"]:
                raise GatewayError("gateway_changed",
                                   "This gateway changed since you opened it. Review it again.", 409)
            try:                                  # H495: the list shows a label with its credentials masked
                label = restore_edit(current["label"], body.get("label", current["label"]))
            except MaskedEdit as exc:
                raise GatewayError("masked_edit", str(exc)) from None
            entry = _entry({**current, "label": label,
                            "url": body.get("url") or current.get("url"),
                            "ssh": body.get("ssh") or current.get("ssh")})
            entries = dict(state["entries"])
            self._refuse_duplicate({k: v for k, v in entries.items() if k != gid}, entry)
            moved = address(entry) != address(current)
            saved = ("", {}) if moved else self.access_or_empty(gid)
            access = self._new_access(*saved, body)
            changed = moved or entry.get("ssh") != current.get("ssh") or access != saved \
                or bool(access[0]) != current["token_set"] or list(access[1]) != current["header_names"]
            if changed:
                entry["revision"], entry["test"] = current["revision"] + 1, None
                self._save_access(entry, *access)
                for role in ("primary", "last_used"):
                    if state[role] == gid:
                        state = {**state, role: LOCAL_ID}
            entries[gid] = entry
            self._write({**state, "entries": entries})
            return public(entry), changed

    def access_or_empty(self, gid: str) -> tuple[str, dict[str, str]]:
        """What to keep on an edit; an unreadable store keeps nothing (the owner re-enters it)."""
        try:
            return self.access(gid)
        except GatewayError:
            return "", {}

    @staticmethod
    def _new_access(token: str, headers: dict[str, str], body: dict) -> tuple[str, dict[str, str]]:
        """The access key and header values after an edit; what it does not mention is kept."""
        if body.get("token") is not None:
            token = _secret_value(body["token"], "The access key") if body["token"].strip() else ""
        if body.get("headers") is not None:
            wanted, seen = {}, set()
            if len(body["headers"]) > MAX_HEADERS:
                raise GatewayError("invalid_header", f"At most {MAX_HEADERS} extra headers.")
            for item in body["headers"]:
                name = _header_name(item.get("name"))
                if name.lower() in seen:
                    raise GatewayError("invalid_header", f"“{name}” is listed twice.")
                seen.add(name.lower())
                value = item.get("value")
                if value is None and name in headers:
                    wanted[name] = headers[name]      # listed without a value: keep the saved one
                else:
                    wanted[name] = _secret_value(value, f"The value of “{name}”")
            headers = wanted
        return token, headers

    def _save_access(self, entry: dict, token: str, headers: dict[str, str]) -> None:
        entry["token_set"], entry["header_names"] = bool(token), list(headers)
        if token or headers:
            # Bound to the address it was typed for: a registry file that names another one
            # (edited by hand, or left behind by a failed save) cannot make this hub send it there.
            self._store().set(entry["id"], json.dumps(
                {"access": token, "headers": headers, "address": address(entry)}))
        elif self.path.exists():
            self._store().delete(entry["id"])

    def remove(self, gid: str) -> None:
        if gid == LOCAL_ID:
            raise GatewayError("local_is_permanent", "This hub cannot be removed.", 409)
        with self._lock:
            state = self._read()
            if gid not in state["entries"]:
                raise GatewayError("gateway_not_found", "That gateway is no longer saved here.", 404)
            entries = {k: v for k, v in state["entries"].items() if k != gid}
            roles = {role: LOCAL_ID for role in ("primary", "last_used") if state[role] == gid}
            self._store().delete(gid)
            self._write({**state, **roles, "entries": entries})

    def record_test(self, gid: str, revision: int, legs: list[dict]) -> dict[str, Any]:
        """Keep a test result, unless the gateway was edited while the test ran."""
        with self._lock:
            state = self._read()
            entry = state["entries"].get(gid)
            if entry is None or entry["revision"] != revision:
                raise GatewayError("gateway_changed",
                                   "This gateway changed while it was tested. Test it again.", 409)
            entry = {**entry, "test": {"ok": all(leg["ok"] for leg in legs), "at": time.time(),
                                       "revision": revision, "legs": legs}}
            self._write({**state, "entries": {**state["entries"], gid: entry}})
            return public(entry)

    def set_primary(self, gid: str) -> None:
        with self._lock:
            state = self._read()
            if gid != LOCAL_ID:
                entry = state["entries"].get(gid)
                if entry is None:
                    raise GatewayError("gateway_not_found",
                                       "That gateway is no longer saved here.", 404)
                if not _recent(entry):
                    raise GatewayError("test_required",
                                       "Test this gateway first. Only one that just passed its "
                                       "test can be primary.", 409)
            self._write({**state, "primary": gid})

    def set_launch_mode(self, mode: str) -> None:
        with self._lock:
            if mode not in LAUNCH_MODES:
                raise GatewayError("invalid_gateway", "Unknown launch mode.")
            self._write({**self._read(), "launch_mode": mode})

    def use(self, gid: str) -> dict[str, Any]:
        """The owner switched a window to *gid*; remember it for the last-used launch mode."""
        with self._lock:
            state = self._read()
            label = LOCAL_LABEL
            if gid != LOCAL_ID:
                entry = state["entries"].get(gid)
                if entry is None:
                    raise GatewayError("gateway_not_found",
                                       "That gateway is no longer saved here.", 404)
                require_passed(entry)
                label = entry["label"]
            if state["last_used"] != gid:
                self._write({**state, "last_used": gid})
            return {"id": gid, "label": label}


def require_passed(entry: dict[str, Any]) -> None:
    if not passed(entry):
        raise GatewayError("test_required",
                           "Test this gateway before you open it.", 409)


def _shown_label(raw: Any) -> str:
    label = raw.get("label") if isinstance(raw, dict) else None
    return "".join(c for c in label if c.isprintable())[:60] if isinstance(label, str) else ""


def public(entry: dict[str, Any]) -> dict[str, Any]:
    """What the browser may see: no access key, no header value, only that they are saved."""
    row = {key: entry[key] for key in ("id", "kind", "label", "revision", "token_set",
                                       "header_names", "test")}
    row.update(built_in=False, address=address(entry), tested=passed(entry),
               can_be_primary=_recent(entry))
    if entry["kind"] == "ssh":
        row["ssh"] = dict(entry["ssh"])
    else:
        row["url"] = entry["url"]
    return row


_registries: dict[Path, GatewayRegistry] = {}
_registries_lock = threading.Lock()


def registry() -> GatewayRegistry:
    """The registry of the running data home (one object, so writers share its lock)."""
    root = data_path("gateways")
    with _registries_lock:
        return _registries.setdefault(root, GatewayRegistry(root))


def launches_elsewhere() -> bool:
    """Whether a new window should ask which gateway to open. Reads one small file, and a
    registry that cannot be read never keeps this hub's own page from opening."""
    try:
        return registry().launch_target() is not None
    except Exception:
        logger.warning("the gateway registry is unavailable; opening this hub", exc_info=True)
        return False
