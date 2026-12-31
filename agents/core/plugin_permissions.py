"""H610: what every plugin may do, in one list, and what an update of Nerva added to it.

Three kinds of plugin exist: the ones Nerva ships (``plugin_gate.BUILTIN_PLUGINS``), extensions
(``extensions/``) and UI plugins (``ui_plugins/``). :func:`inventory` gives all of them the same row.

An extension or a UI plugin that asks for more after an update waits for the owner. A shipped plugin
did not: its manifest came with the update and was in force at the next start. Now the hub keeps what
each shipped plugin asked for when the owner last had it (``plugins/permissions.json``), and at a start
compares. The first start records what is there. After that:

* what is new in a manifest (an address, a wider network, an agent, model calls, the answers in the
  chats) is not in force until the owner has reviewed it; the plugin goes on with what it had;
* where no smaller version exists (the plugin is new, or its data now goes further) all of it waits;
* a record that cannot be read counts as nothing reviewed, so everything waits.

Nothing here switches a plugin on that the owner switched off. Addresses that come from the owner's own
settings (``register_dynamic_domain``) are no part of a manifest; the list names them apart.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from .extensions.store_lock import StoreLockError, locked_store
from .plugin_gate import (
    BUILTIN_PLUGINS,
    DataScope,
    NetworkAccess,
    PermissionGate,
    PluginManifest,
    dynamic_domains,
    host_in_allowlist,
)

logger = logging.getLogger("jarvis.plugin_permissions")

FORMAT = "nerva-plugin-permissions/1"
MAX_BYTES = 1024 * 1024
_DATA = [DataScope.LOCAL_ONLY.value, DataScope.PROCESSED.value, DataScope.TRANSMITTED.value]
_ANSWERS = ["", "counts", "text"]
_KEYS = {"network": str, "hosts": list, "data": str, "agents": list, "model": bool, "answers": str}


class ReviewRefused(ValueError):
    """A reason code for a program and a sentence for a person."""

    def __init__(self, reason: str, detail: str):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


@dataclasses.dataclass(frozen=True, slots=True)
class Waiting:
    """What one shipped plugin asks for beyond what the owner reviewed. ``whole``: nothing of it is
    in force; otherwise it goes on with what it had."""

    added: tuple[dict, ...]
    whole: bool


# ── what a manifest asks for ────────────────────────────────────────────────────

def declaration(manifest: PluginManifest) -> dict:
    """The permissions of a manifest, without its name, version or words."""
    return {"network": manifest.network_access.value, "hosts": sorted({h.lower() for h in manifest.allowed_domains}),
            "data": manifest.data_scope.value, "agents": sorted(set(manifest.agents_served)),
            "model": bool(manifest.llm_access), "answers": manifest.stream_access}


def digest(manifest: PluginManifest) -> str:
    """Names exactly these permissions, so that a yes is a yes to what was on the screen."""
    text = json.dumps({"id": manifest.id, **declaration(manifest)}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _valid(row: Any) -> bool:
    return (isinstance(row, dict) and all(isinstance(row.get(key), kind) for key, kind in _KEYS.items())
            and all(isinstance(item, str) for key in ("hosts", "agents") for item in row[key])
            and row["network"] in {item.value for item in NetworkAccess} and row["data"] in _DATA
            and row["answers"] in _ANSWERS)


def _wider_network(before: str, now: str) -> bool:
    # ``full`` is any address on the internet; it does not reach into the home network.
    return now not in ("none", before) and not (before == "full" and now == "restricted")


def _rank(order: list[str], value: str) -> int:
    return order.index(value) if value in order else len(order)


def _new_hosts(before: dict, now: dict) -> list[str]:
    if before["network"] == "full":
        return []
    return [host for host in now["hosts"] if not host_in_allowlist(host, before["hosts"])]


def added(before: dict | None, now: dict) -> list[dict]:
    """What *now* asks for that *before* did not, as ``{"kind", "value"}``."""
    if before is None:
        return [{"kind": "plugin", "value": "new"},
                *([{"kind": "network", "value": now["network"]}] if now["network"] != "none" else []),
                *({"kind": "host", "value": host} for host in now["hosts"]), {"kind": "data", "value": now["data"]},
                *({"kind": "agent", "value": name} for name in now["agents"]),
                *([{"kind": "model", "value": "yes"}] if now["model"] else []),
                *([{"kind": "answers", "value": now["answers"]}] if now["answers"] else [])]
    out = [{"kind": "network", "value": now["network"]}] if _wider_network(before["network"], now["network"]) else []
    out += [{"kind": "host", "value": host} for host in _new_hosts(before, now)]
    if _rank(_DATA, now["data"]) > _rank(_DATA, before["data"]):
        out.append({"kind": "data", "value": now["data"]})
    if "all" not in before["agents"]:
        out += [{"kind": "agent", "value": name} for name in now["agents"] if name not in before["agents"]]
    if now["model"] and not before["model"]:
        out.append({"kind": "model", "value": "yes"})
    if _rank(_ANSWERS, now["answers"]) > _rank(_ANSWERS, before["answers"]):
        out.append({"kind": "answers", "value": now["answers"]})
    return out


def _narrowed(manifest: PluginManifest, before: dict | None) -> PluginManifest:
    """*manifest* with only what *before* already had of it; None leaves nothing."""
    if before is None:
        return dataclasses.replace(manifest, enabled=False, network_access=NetworkAccess.NONE, allowed_domains=[],
                                   agents_served=[], llm_access=False, stream_access="")
    now = declaration(manifest)
    network, hosts = manifest.network_access, list(manifest.allowed_domains)
    if _wider_network(before["network"], now["network"]):
        network, hosts = NetworkAccess(before["network"]), list(before["hosts"])
    elif before["network"] != "full":
        new = _new_hosts(before, now)
        # A name that got shorter (``api.x.y`` -> ``x.y``) keeps the old, narrower one.
        hosts = [h for h in hosts if h.lower() not in new] + [h for h in before["hosts"] if host_in_allowlist(h, new)]
    agents = [name for name in manifest.agents_served if name in before["agents"] or "all" in before["agents"]]
    if "all" in manifest.agents_served and "all" not in agents:
        agents = list(before["agents"])
    return dataclasses.replace(
        manifest, network_access=network, allowed_domains=hosts, agents_served=agents,
        llm_access=manifest.llm_access and before["model"],
        stream_access=min(manifest.stream_access, before["answers"], key=lambda item: _rank(_ANSWERS, item)))


def words(item: dict) -> str:
    """One added permission as a person reads it."""
    value = item["value"]
    if item["kind"] == "network":
        return {"lan": "devices on your own network", "full": "any address on the internet",
                "restricted": "the internet, at named addresses"}.get(value, value)
    if item["kind"] == "data":
        return {"local_only": "data stays on this machine", "processed": "results leave this machine",
                "transmitted": "your data is sent to another service"}.get(value, value)
    if item["kind"] == "answers":
        return {"counts": "to be told when an answer starts and ends"}.get(value, "to read the answers in the chats")
    return {"plugin": "it is new in this version", "host": f"the address {value}", "agent": "use by every agent" if value == "all" else f"use by {value}",
            "model": "to ask the local model"}.get(item["kind"], value)


# ── the record of what was reviewed ─────────────────────────────────────────────

def _path() -> Path:
    from .paths import data_path

    return Path(data_path("plugins", "permissions.json"))


def _read(path: Path) -> dict[str, dict] | None:
    """What was reviewed, by plugin; None when nothing was ever recorded. ``ValueError`` when there is a
    record that cannot be used."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        if path.is_symlink():
            raise ValueError("a link that leads nowhere") from None
        return None
    except OSError as exc:
        raise ValueError(type(exc).__name__) from None
    try:
        data = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("reviewed"), dict):
        raise ValueError("not a record of this version")
    # A damaged row is a plugin nobody reviewed.
    return {name: {key: row[key] for key in _KEYS} for name, row in data["reviewed"].items() if _valid(row)}


def _write(path: Path, reviewed: dict[str, dict]) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"format": FORMAT, "reviewed": reviewed}, handle, ensure_ascii=False, sort_keys=True, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def hold_unreviewed(gate: PermissionGate) -> None:
    """When a hub is made: put in force what the owner reviewed of each shipped plugin and let the rest
    wait. It writes nothing and never raises: a hub has to come up."""
    problem = ""
    try:
        reviewed = _read(_path())
    except (ValueError, OSError) as exc:
        reviewed, problem = {}, "unreadable"
        logger.error("the record of what you reviewed of the plugins cannot be used (%s); every plugin waits until "
                     "you review it: nerva plugins review --all", exc)
    if reviewed is None:                    # the first start; :func:`record_first_start` writes it down
        reviewed = {name: declaration(item) for name, item in gate.plugins.items()}
    gate.review_store = problem
    for name, manifest in list(gate.plugins.items()):
        before = reviewed.get(name)
        extra = added(before, declaration(manifest))
        if not extra:
            continue
        whole = before is None or any(item["kind"] == "data" for item in extra)
        gate.hold(name, Waiting(tuple(extra), whole), _narrowed(manifest, None if whole else before))
        logger.warning("plugin %s asks for more than you reviewed (%s): %s", name,
                       "all of it waits" if whole else "it goes on with what it had",
                       ", ".join(words(item) for item in extra))


def record_first_start(gate: PermissionGate | None) -> None:
    """When a hub starts its plugins for the first time: what they ask for now is what the owner has. A
    command that only looks at a hub does not come here, nor does safe mode."""
    if gate is None:
        return
    path = _path()
    if gate.review_store or path.exists():
        return
    try:
        with locked_store(path):
            if _read(path) is None:
                _write(path, {name: declaration(gate.declared(name)) for name in gate.plugins if name not in gate.waiting})
    except (ValueError, OSError) as exc:        # StoreLockError is a ValueError
        gate.review_store = "unwritable"
        logger.warning("what the plugins may do could not be recorded (type=%s); a later update cannot be compared "
                       "with it", type(exc).__name__)


def check_seen(gate: PermissionGate, name: str, seen: str) -> PluginManifest:
    """The manifest of *name* when it still asks for what the owner was shown (*seen*, its digest)."""
    manifest = gate.declared(name)
    if manifest is None:
        raise ReviewRefused("not_found", "that is no plugin that Nerva ships")
    if digest(manifest) != seen:
        raise ReviewRefused("permissions_moved", f"{name} asks for something else than you were shown; look again")
    return manifest


def keep_review(gate: PermissionGate, name: str, seen: str) -> None:
    """Record that the owner reviewed what *name* asks for now."""
    manifest = check_seen(gate, name, seen)
    path = _path()
    try:
        with locked_store(path):
            try:
                reviewed = _read(path)
            except ValueError:                      # it holds nothing that counts; the others go on waiting
                reviewed = {}
            if reviewed is None:                    # taken away while the hub runs: what is in force stays reviewed
                reviewed = {key: declaration(item) for key, item in gate.plugins.items() if key not in gate.waiting}
            _write(path, {**reviewed, name: declaration(manifest)})
    except (StoreLockError, OSError) as exc:
        logger.warning("a plugin review could not be kept (type=%s)", type(exc).__name__)
        raise ReviewRefused("not_kept", "the hub could not write down your review, so nothing changed; its log says why") from None


def chosen_for_videos(name: str) -> bool:
    """A video service is shipped switched off and is on while the owner has chosen it for videos."""
    from .creative import video_providers

    row = video_providers.PROVIDERS.get(video_providers.chosen())
    return row is not None and row.plugin == name


def _wanted(gate: PermissionGate, name: str) -> bool:
    return gate.wanted(name) or chosen_for_videos(name)


def waiting_for_owner(gate: Any) -> list[str]:
    """The plugins that are on for the owner and wait for his review."""
    waiting = getattr(gate, "waiting", None)
    return [name for name in sorted(waiting) if _wanted(gate, name)] if isinstance(waiting, dict) else []


# ── one list ────────────────────────────────────────────────────────────────────

def _row(kind: str, ident: str, **values: Any) -> dict:
    row = {"kind": kind, "id": ident, "name": ident, "version": "", "from": "", "state": "off", "why": "",
           "network": "none", "hosts": [], "configured_hosts": [], "data": "local_only", "agents": None,
           "may": [], "waits": [], "all_waits": False, "digest": "", "turn_off": "", "remove": ""}
    if unknown := set(values) - set(row):
        raise TypeError(f"no such column: {sorted(unknown)}")
    return {**row, **values}


def _shipped_state(orch: Any, gate: PermissionGate, name: str) -> tuple[str, str]:
    from . import safe_mode
    from .plugins.honesty import failure_of

    waiting = gate.waiting.get(name)
    if safe_mode.enabled():
        return "safe_mode", safe_mode.REASON
    if waiting is not None and waiting.whole and _wanted(gate, name):
        return "review", ""
    if not gate.plugins[name].enabled:
        if chosen_for_videos(name):
            return "on", "chosen_for_videos"
        return "off", "" if BUILTIN_PLUGINS.get(name, gate.plugins[name]).enabled else "shipped_off"
    if why := failure_of(orch, name):
        return "failed", why
    if name in getattr(getattr(orch, "plugin_manager", None), "left_out", ()):
        return "restart", ""                          # switched on now, but this start did not load it
    return "on", ""


def _agents(gate: PermissionGate, manifest: PluginManifest) -> list[str]:
    """Whom the gate lets use the plugin: the manifest's agents and the owner's grants. "all" stands alone,
    and is left out where the hub withholds it (``wildcard_restricted``)."""
    if gate.held(manifest.id):
        return []
    if "all" in manifest.agents_served and not gate.wildcard_restricted(manifest.id):
        return ["all"]
    return sorted({*manifest.agents_served, *gate.grants(manifest.id)} - {"all"})


def shipped_rows(orch: Any, gate: PermissionGate) -> list[dict]:
    rows = []
    for name, manifest in sorted(gate.plugins.items()):
        waiting, asks, in_force = gate.waiting.get(name), gate.declared(name), declaration(manifest)
        state, why = _shipped_state(orch, gate, name)
        may = [{"id": "model", "text": "ask the local model", "on": in_force["model"]}] if asks.llm_access else []
        if asks.stream_access:
            may.append({"id": "answers", "text": {"counts": "be told when an answer in a chat starts and ends"}.get(
                asks.stream_access, "read the answers in the chats"), "on": bool(in_force["answers"])})
        rows.append(_row(
            "shipped", name, name=manifest.name, version=manifest.version, state=state, why=why, may=may,
            network=in_force["network"], hosts=in_force["hosts"], configured_hosts=dynamic_domains(name),
            data=in_force["data"], agents=_agents(gate, manifest), waits=list(waiting.added) if waiting else [],
            all_waits=waiting is not None and waiting.whole, digest=digest(asks),
            turn_off="choose another video service under Connect, Integrations" if chosen_for_videos(name) else
            f"nerva plugins off {name}"))
    return rows


def _extension_row(found: dict) -> dict:
    declared, consent = found["declared"], (found["consent"] or {}).get("consent")
    granted = {item["id"] for item in (declared or {"capabilities": []})["capabilities"] if item["granted"]}
    may = []
    if declared:
        names = {"tools": declared["tools"], "commands": [f"/{name}" for name in declared["commands"]],
                 "events.observe": declared["events"], "channels": declared["channels"]}
        may = [{"id": item["id"], "text": f"{item['title']}: {', '.join(names.get(item['id'], ()))}",
                "on": item["granted"]} for item in declared["capabilities"]]
    hosts = [row["api_host"] for row in (found["descriptor"] or {}).get("channels") or [] if "channels" in granted]
    if found["status"] != "active":
        state, why = "off", "revoked"
    elif not found["signed"]:
        state, why = "failed", "its files are not what this hub signed"
    elif found["active"]:
        state, why = "on", ""
    else:
        state, why = {"changed": ("review", ""), "granted": ("off", "not_activated")}.get(
            consent, ("off", "not_agreed" if declared else "descriptor_not_kept"))
    return _row("extension", found["id"], version=found["version"], state=state, why=why, may=may,
                network="restricted" if hosts else "none", hosts=sorted(hosts), data="transmitted" if hosts else "local_only",
                waits=[{"kind": "declaration", "value": item} for item in (found["consent"] or {}).get("added_declarations") or ()],
                all_waits=consent == "changed", digest=(found["consent"] or {}).get("declared_digest", ""),
                turn_off=f"nerva extensions consent {found['id']} --revoke", remove=f"nerva extensions remove {found['id']}",
                **{"from": _source(found["provenance"])})


def _source(provenance: Any) -> str:
    kept = provenance if isinstance(provenance, dict) else {}
    return str(kept.get("url") or kept.get("distribution") or ("a folder" if kept.get("kind") == "directory" else ""))


def extension_rows(orch: Any) -> list[dict]:
    from .extensions import lifecycle

    acquisition = getattr(orch, "acquisition", None)
    return [_extension_row(lifecycle.show(acquisition, item["id"], orch))
            for item in lifecycle.listing(acquisition, orch)["packages"]]


def ui_rows(orch: Any) -> list[dict]:
    from .ui_plugins import store

    return [_row("ui", item["id"], name=item["name"] or item["id"], version=item["version"] or "",
                 state="on" if item["enabled"] else "off",
                 may=[{"id": row["id"], "text": row["what"], "on": row["on"]} for row in item["permissions"]],
                 turn_off="Build, UI plugins", remove="Build, UI plugins", **{"from": item["source_url"]})
            for item in store.listing(orch)["plugins"]]


def inventory(orch: Any) -> dict:
    """Every plugin with what it may do. A kind that cannot be read is named with its reason, so that a
    short list is never taken for a complete one."""
    from . import load_set
    from .extensions.lifecycle import LifecycleRefused
    from .ui_plugins.package import PluginRefused

    gate = orch.permission_gate
    rows, unread = shipped_rows(orch, gate), []
    for kind, read in (("extension", extension_rows), ("ui", ui_rows)):
        try:
            rows += read(orch)
        except LifecycleRefused as exc:
            unread.append({"kind": kind, "reason": exc.reason, "detail": exc.detail})
        except PluginRefused as exc:
            unread.append({"kind": kind, "reason": exc.code, "detail": "the UI plugins on this hub cannot be read"})
        except Exception as exc:  # noqa: BLE001 - one store; the other kinds are still worth reading
            logger.warning("the plugin list is missing a kind (%s, type=%s)", kind, type(exc).__name__, exc_info=True)
            unread.append({"kind": kind, "reason": "unavailable", "detail": "it could not be read; the hub's log says why"})
    # A name in the owner's lists whose plugin this version does not have. It switches nothing.
    gone = sorted(set(load_set.status("plugins")["disabled"]) - set(gate.plugins))
    return {"plugins": rows, "unread": unread, "gone": gone, "waiting": waiting_for_owner(gate),
            "review_store": gate.review_store}


__all__ = ["ReviewRefused", "Waiting", "added", "check_seen", "declaration", "digest", "hold_unreviewed", "inventory", "keep_review",
           "record_first_start", "waiting_for_owner", "words"]
