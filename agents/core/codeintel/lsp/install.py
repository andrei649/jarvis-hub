"""install.py — installing a language server: an approval card, then a pinned install.

A language server is third-party code that will run on the owner's machine, so an
install is never a click away:

* :func:`request_install` validates the request against the registry (a known
  server, an installable recipe, its toolchain present) and queues an ``lsp.install``
  card at the approval queue's irreversible tier
  (:mod:`agents.core.autonomy.irreversible`). The card shows the exact packages and
  versions, the registry, the target directory and the command line. Nothing is
  fetched yet.
* :func:`apply_approved` runs only on a person's accept of that card
  (``irreversible.execute`` refuses machine deciders), only while the recipe still
  says what the card said, and only once per card.

The install itself. A server from npm is fetched by Nerva: every archive is pinned with
its SHA-512, and no installer and no package script runs (:mod:`.npm_fetch`), so it works
the same on Linux, macOS and Windows. For the others, a fixed argv (never a shell, never
``curl | sh``), one package registry named explicitly (``--index-url`` / ``GOPROXY``), pip
with ``--only-binary :all:`` (no source builds), Go with the checksum database on and
``GOTOOLCHAIN=local``. That program runs in the platform's sandbox (:mod:`.confine`), where
it writes into Nerva's own tools directory and nowhere else and the owner's home and data
root are hidden; the environment is scrubbed and ``HOME`` points into the tools directory.
Both are bounded in time (:data:`INSTALL_TIMEOUT_SECONDS`) and their output is kept as a
short tail. What pip and go are not held to is the registry's host alone: that needs an
egress proxy this module does not run.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from agents.core.env_config import env_str
from agents.core.host_programs import ProgramRefused, which

from . import confine, npm_fetch
from .registry import REGISTRIES, ServerSpec, spec

logger = logging.getLogger("jarvis.codeintel.lsp.install")

APPROVAL_KIND = "lsp.install"
INSTALL_TIMEOUT_SECONDS = 600
OUTPUT_TAIL_CHARS = 2000
_LOCK = threading.Lock()


class InstallRefused(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _tools() -> Path:
    from .manager import get_manager

    return get_manager().tools


def _state_path(base: Path) -> Path:
    return base / "installs.json"


#: An "installing" row older than this was interrupted (the hub stopped mid-install):
#: every plan step is bounded by INSTALL_TIMEOUT_SECONDS, and no plan has more than two.
STALE_INSTALL_SECONDS = 2 * INSTALL_TIMEOUT_SECONDS + 60


def install_state(base: Path) -> dict[str, dict]:
    """The install records; an interrupted ``installing`` row reads as ``failed``."""
    try:
        data = json.loads(_state_path(base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("servers") if isinstance(data, dict) else None
    rows = {k: v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}
    now = time.time()
    for row in rows.values():
        started = row.get("started_at")
        if row.get("status") == "installing" and (not isinstance(started, (int, float))
                                                  or now - started > STALE_INSTALL_SECONDS):
            row.update({"status": "failed", "error": "interrupted"})
    return rows


def clear_install(server_id: str) -> dict:
    """Forget a failed install (or a card that is no longer waiting): the owner's reset."""
    row = spec(server_id)
    if row is None:
        raise InstallRefused("unknown_server")
    base = _tools()
    with _LOCK:
        rows = install_state(base)
        current = rows.get(row.id)
        if current is None:
            raise InstallRefused("not_found")
        if current.get("status") in ("installing", "installed"):
            raise InstallRefused("not_clearable", str(current.get("status")))
        rows.pop(row.id)
        _write_state(base, rows)
    return {"server": row.id, "cleared": True}


def _write_state(base: Path, rows: dict[str, dict]) -> None:
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _state_path(base)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": "nerva-lsp-installs/1", "servers": rows}, indent=1, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, path)


def toolchain(kind: str) -> str | None:
    if kind == "npm":
        return which("node")          # what the server runs on; npm itself is not needed
    if kind == "go":
        return which("go")
    if kind == "pip":
        # The real interpreter, not a venv's link to it: the new venv must not depend on a
        # path (the hub's own venv) the sandbox does not mount.
        return str(Path(sys.executable).resolve())
    return None


def plan(row: ServerSpec, base: Path) -> list[list[str]]:
    """The exact argv list(s) an approved install runs for *row* (program first); none for a
    server from npm, whose archives Nerva fetches itself."""
    recipe = row.recipe
    program = toolchain(recipe.kind) or recipe.kind
    if recipe.kind == "pip":
        venv = base / "venv" / row.id
        venv_py = venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
        return [[program, "-m", "venv", "--clear", str(venv)],
                [str(venv_py), "-m", "pip", "install", "--disable-pip-version-check",
                 "--no-input", "--only-binary", ":all:", "--index-url", REGISTRIES["pip"], *recipe.packages]]
    if recipe.kind == "go":
        return [[program, "install", *recipe.packages]]
    return []


def _payload(row: ServerSpec, base: Path) -> dict:
    return {"operation": APPROVAL_KIND, "server": row.id, "kind": row.recipe.kind,
            "packages": list(row.recipe.packages), "registry": REGISTRIES.get(row.recipe.kind, ""),
            "target": str(base), "commands": [" ".join(argv) for argv in plan(row, base)],
            **({"downloads": npm_fetch.described(row)} if row.recipe.kind == "npm" else {})}


def request_install(orch: Any, server_id: str, *, requested_by: str = "owner") -> dict:
    """Queue the card: ``{"pending": task id, "server": …}`` or raise :class:`InstallRefused`."""
    from agents.core.autonomy import irreversible

    row = spec(server_id)
    if row is None:
        raise InstallRefused("unknown_server")
    if not row.recipe.installable:
        raise InstallRefused("manual_only", row.recipe.hint)
    if toolchain(row.recipe.kind) is None:
        raise InstallRefused("toolchain_missing", "node" if row.recipe.kind == "npm" else row.recipe.kind)
    if row.recipe.kind != "npm" and (refusal := confine.installer_refusal()) is not None:
        raise InstallRefused(refusal, f"{row.recipe.kind} runs only in a sandbox, and none on this computer can hold it")
    base = _tools()
    with _LOCK:
        rows = install_state(base)
        current = rows.get(row.id) or {}
        if current.get("status") in ("pending", "installing"):
            queue = getattr(getattr(orch, "autonomy", None), "queue", None)
            can_ask = callable(getattr(queue, "pending_decisions", None))
            waiting = {getattr(t, "id", None) for t in irreversible.pending(orch, APPROVAL_KIND)}
            if (current.get("status") == "installing" or not can_ask
                    or current.get("task_id") in waiting):
                raise InstallRefused("already_pending", str(current.get("task_id") or ""))
            # The card was declined or expired: a new request replaces it.
        payload = _payload(row, base)
        preview = {
            "action": f"Install the {row.name} language server",
            "packages": ", ".join(row.recipe.packages), "registry": payload["registry"],
            "target": str(base), "commands": payload["commands"],
            **({"downloads": payload["downloads"]} if "downloads" in payload else {}),
            "effect": ("downloads these exact versions from this registry into Nerva's tools "
                       "directory" + (", and only archives with exactly these hashes; none of their "
                                      "install scripts runs" if "downloads" in payload else "")
                       + "; afterwards the server runs as third-party code, sandboxed, "
                         "whenever the agent edits a matching file"),
        }
        queued = irreversible.enqueue(orch, APPROVAL_KIND,
                                      title=f"Install language server {row.id} ({row.recipe.version})",
                                      payload=payload, preview=preview)
        if "pending" not in queued:
            raise InstallRefused(str(queued.get("refused") or "approval_queue_unavailable"),
                                 str(queued.get("detail") or ""))
        rows[row.id] = {"status": "pending", "task_id": queued["pending"], "version": row.recipe.version,
                        "requested_by": requested_by, "requested_at": time.time(),
                        "payload_sha256": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()}
        _write_state(base, rows)
    return {"pending": queued["pending"], "server": row.id, "packages": list(row.recipe.packages)}


def _install_env(row: ServerSpec, base: Path) -> dict[str, str]:
    env = confine.child_env(base / "home-install", offline=False)
    env.update({"PIP_INDEX_URL": REGISTRIES["pip"], "PIP_NO_CACHE_DIR": "1",
                "GOPROXY": REGISTRIES["go"], "GOSUMDB": "sum.golang.org", "GONOSUMDB": "", "GOFLAGS": "-mod=mod",
                "GOBIN": str(base / "go" / "bin"), "GOPATH": str(base / "go" / "path"),
                "GOMODCACHE": str(base / "go" / "mod"), "GOCACHE": str(base / "cache" / "go")})
    # The hub's own egress settings, so an install works behind the owner's proxy.
    for name in PROXY_ENV:
        value = env_str(name, "")
        if value:
            env[name] = value
    ca = ca_files()
    if ca:
        env.setdefault("SSL_CERT_FILE", str(ca[0]))
        env.setdefault("NODE_EXTRA_CA_CERTS", str(ca[0]))
        env.setdefault("PIP_CERT", str(ca[0]))
    return env


PROXY_ENV = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")
CA_ENV = ("JARVIS_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT")


def ca_files() -> tuple[Path, ...]:
    """Extra CA bundles the hub trusts (``JARVIS_CA_BUNDLE`` first), bound into the install."""
    found: list[Path] = []
    for name in CA_ENV:
        raw = env_str(name, "").strip()
        if raw and os.path.isfile(raw):
            found.append(Path(raw).resolve())
    return tuple(dict.fromkeys(found))


async def _run(argv: list[str], env: dict[str, str], base: Path) -> tuple[int, str]:
    wrapped, _ = confine.wrap(argv, root=base, state_dir=base, network=True, read_only=ca_files())
    kwargs: dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
    from agents.core.security import child_network

    try:
        proc, _network = await child_network.start(  # nosec B603 — fixed argv from the registry, no shell
            "lsp", wrapped, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, cwd=str(base), env=env, **kwargs)
    except (child_network.ChildNetworkRefused, ProgramRefused) as refusal:
        return -1, refusal.detail
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), INSTALL_TIMEOUT_SECONDS)
    except TimeoutError:
        from .client import kill_group

        kill_group(proc.pid)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        return -1, "timed out"
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace")[-OUTPUT_TAIL_CHARS:]


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card: run the install it describes, once."""
    decision = str(getattr(task, "decision", "") or "").strip().lower()
    if decision not in ("accept", "approve"):
        return {"status": "refused", "reason": "edit_not_supported"}
    payload = dict(getattr(task, "payload", {}) or {})
    row = spec(payload.get("server"))
    if row is None:
        return {"status": "refused", "reason": "unknown_server"}
    base = _tools()
    task_id = getattr(task, "id", None)
    with _LOCK:
        rows = install_state(base)
        current = rows.get(row.id) or {}
        if current.get("task_id") != task_id:
            return {"status": "refused", "reason": "not_requested"}
        if current.get("status") != "pending":
            return {"status": "refused", "reason": "already_applied"}
        expected = _payload(row, base)
        if any(payload.get(k) != v for k, v in expected.items()):
            return {"status": "refused", "reason": "payload_changed"}
        current["status"] = "installing"
        current["started_at"] = time.time()
        current["approved_by"] = str(getattr(task, "decided_by", "") or "owner")
        _write_state(base, rows)
    code, tail, error = -1, "", "internal_error"
    binary: str | None = None
    ok = False
    try:
        code = 0
        if row.recipe.kind == "npm":
            tail = await asyncio.to_thread(npm_fetch.install, row, base, seconds=INSTALL_TIMEOUT_SECONDS)
        else:
            env = _install_env(row, base)
            for argv in plan(row, base):
                code, tail = await _run(argv, env, base)
                if code != 0:
                    break
        from .manager import get_manager

        binary, source = get_manager().locate(row)
        ok = code == 0 and source == "nerva"
        error = "" if ok else (f"exit {code}" if code else "binary_missing")
    except npm_fetch.FetchFailed as exc:
        error, tail = exc.reason, exc.detail[-OUTPUT_TAIL_CHARS:]
    except confine.ConfinementRefused as exc:
        error = exc.reason
    except OSError as exc:
        error = f"spawn_failed:{type(exc).__name__}"
    finally:
        # Whatever happened (a refusal, an exception, a cancelled task), the row ends in a
        # terminal state, so a later request is never refused as already pending.
        with _LOCK:
            rows = install_state(base)
            entry = rows.get(row.id) or {}
            entry.update({"status": "installed" if ok else "failed", "finished_at": time.time(),
                          "binary": binary if ok else None, "error": "" if ok else error,
                          "output_tail": tail})
            rows[row.id] = entry
            _write_state(base, rows)
    _audit(orch, entry.get("approved_by", "owner"), "lsp.install",
           f"language server {row.id} {row.recipe.version}: {entry['status']} (task {task_id})",
           {"server": row.id, "packages": list(row.recipe.packages), "status": entry["status"]})
    return {"status": "ok" if ok else "failed", "server": row.id, "reason": entry["error"] or None}


def _audit(orch: Any, actor: str, action: str, why: str, metadata: dict) -> None:
    audit = getattr(orch, "intent_log", None)
    if callable(getattr(audit, "record", None)):
        try:
            audit.record(actor=actor, action=action, why=why, cause="codeintel.lsp", metadata=metadata)
        except Exception:  # noqa: BLE001 — a projection
            logger.warning("language-server install audit failed", exc_info=True)


__all__ = ["APPROVAL_KIND", "InstallRefused", "apply_approved", "ca_files", "clear_install", "install_state", "plan",
           "request_install", "toolchain"]
