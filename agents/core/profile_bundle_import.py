"""Preview a profile bundle and import it as a new profile (H641 / H203).

The preview is the import without its last step. Both build the whole profile in a hidden
folder beside the other profiles, in a separate process: the settings store is bound to one
data root for the life of a process, and this one belongs to the profile it runs. The
preview throws the folder away; the import gives it its name in one rename. So whatever
fails, the new profile is either complete or not there at all.

A bundle is an outside file. It is imported only into a new profile, only for the digest
the owner saw in the preview, only past the kernel's ``skill.install`` gate and not while
either emergency stop is engaged (``agents.core.estop`` and the kill switch). It lands
with nothing running by itself: new agents are retired, skills quarantined and jobs paused
until the owner turns each on, and permissions, keys and ids are not in the format
(``profile_bundle``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess  # nosec B404  # this module's own worker, fixed argv, no shell
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agents.core import local_profiles, paths
from agents.core import profile_bundle as bundle
from agents.core import profile_bundle_files as bundle_files
from agents.core.profile_bundle import BundleError, Contents

logger = logging.getLogger("jarvis.profile_bundle")

RECORD = "profile_import.json"
WORKER_SWITCH = "--nerva-profile-import-worker"
PAUSED = "Came with a profile bundle. Read it, then resume it."
SOURCE = "profile-bundle"
_STAGE = ".import-"
_STAGE_MAX_AGE_S = 3600
_TIMEOUT_S = 180
_REPO = Path(__file__).resolve().parents[2]
_MAX_TEXT = 64 * 1024
_MAX_CONFLICTS = 300

#: ``authorize(payload) -> (allowed, why not)`` for one ``skill.install``.
Authorize = Callable[[dict[str, Any]], tuple[bool, str]]


# ── the kernel ───────────────────────────────────────────────────────────────

def kernel_authorizer(kernel: Callable[[Any], Any] | None) -> Authorize:
    """Send the bundle and each skill through *kernel* as ``skill.install`` from outside.
    GRANT and QUEUE both write it, switched off; anything else, or no kernel, writes nothing."""
    def ask(payload: dict[str, Any]) -> tuple[bool, str]:
        from agents.core.automation_contracts import contract_denial
        from agents.core.kernel import Action, Verdict
        from agents.core.skills.marketplace import SKILL_INSTALL_CONTRACT

        if kernel is None:
            return False, "the action kernel is not available"
        try:
            refused = contract_denial(SKILL_INSTALL_CONTRACT.evaluate(payload, now=time.time()))
            if refused:
                return False, refused
            decision = kernel(Action(kind="skill.install", agent="operator",
                                     title=f"Import {payload['name']} from a profile bundle",
                                     payload=dict(payload), origin="external"))
            if decision.verdict in (Verdict.GRANT, Verdict.QUEUE):
                return True, ""
            return False, str(decision.reason or "refused")
        except Exception as exc:  # noqa: BLE001 (a gate that fails is a refusal)
            logger.warning("skill.install gate failed closed", exc_info=True)
            return False, type(exc).__name__
    return ask


def offline_authorizer() -> Authorize:
    """The same gate for the CLI, which has no running hub: the real kernel with the kill
    switch read from disk for every skill."""
    def kernel(action: Any) -> Any:
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.kernel import authorize
        from agents.core.security.capability import KillSwitch

        return authorize(action, kill_switch=KillSwitch(paths.data_path("kill_switch.json")),
                         policy=AutonomyPolicy())
    return kernel_authorizer(kernel)


def _refuse_while_stopped() -> None:
    """The stop every profile of this installation shares. The kill switch, which belongs to
    one profile, is the kernel's own check."""
    from agents.core import estop

    if estop.is_engaged():
        raise BundleError("estop_engaged", "the emergency stop is engaged, so nothing was imported; "
                          "`nerva estop resume` lifts it", status=409)


def _authorize_all(contents: Contents, name: str, digest: str, authorize: Authorize) -> None:
    """The bundle itself and each skill in it, one install each."""
    from agents.core.security import taint

    _refuse_while_stopped()
    items = [(f"profile {name}", digest.partition(":")[2])]
    for slug, files in sorted(contents.skills.items()):
        source = hashlib.sha256()
        for relative, data in sorted(files.items()):
            source.update(f"{relative}\0{len(data)}\0".encode() + data)
        items.append((f"skill {slug}", source.hexdigest()))
    for label, sha256 in items:
        allowed, why = authorize({
            "kind": "skill.install", "action": "install", "op": "import", "name": label.partition(" ")[2],
            "source": SOURCE, "content_sha256": sha256, "bundle_digest": digest, "quarantined": True,
            "requested_by": "owner", "approval_mode": "owner", "risk_tier": 3,
            taint.TAINT_KEY: True, "taint_source": f"import:{SOURCE}"})
        if not allowed:
            raise BundleError("install_refused", f"{label} was refused ({why}); nothing was imported", status=403)


# ── the target ───────────────────────────────────────────────────────────────

def _target(environ: Mapping[str, str], name: str) -> tuple[Path, str]:
    """``(folder, state)`` with state ``new``, ``empty`` or ``in_use``."""
    try:
        base = local_profiles._base(environ)
        root = base / local_profiles._name(name)
        if local_profiles._linked(root):
            raise local_profiles.ProfileError("profile path is linked")
        unfinished = local_profiles._unfinished(base, name, alone=not local_profiles._being_managed(base)).get(name)
        if unfinished:                                 # half deleted, or its forget copies are still here
            raise local_profiles.ProfileError(unfinished)
    except local_profiles.ProfileError as exc:
        raise BundleError("bad_name", str(exc)) from exc
    if not root.exists():
        return root, "new"
    if not root.is_dir():
        raise BundleError("bad_name", f"{name} is not a profile folder")
    return root, "in_use" if any(root.iterdir()) else "empty"


def _free_name(environ: Mapping[str, str], wanted: str) -> str:
    base = wanted[:28].rstrip("-_") or "imported"
    for number in range(2, 1000):
        candidate = f"{base}-{number}"
        try:
            if _target(environ, candidate)[1] == "new":
                return candidate
        except BundleError:                            # that name is not free either
            continue
    raise BundleError("bad_name", "choose a profile name")


def _chosen(name: str | None, suggested: str) -> str:
    if name:
        return name
    usable = suggested != "default" and suggested and paths.profile_error({paths.PROFILE_ENV: suggested}) is None
    return suggested if usable else "imported"


# ── conflicts ────────────────────────────────────────────────────────────────

def conflicts(incoming: Contents, existing: Contents) -> list[dict[str, str]]:
    """What both profiles have and hold differently, or cannot both hold."""
    found: list[dict[str, str]] = []

    def add(kind: str, item: str, detail: str) -> None:
        found.append({"kind": kind, "item": item, "detail": detail})

    for category, values in sorted(incoming.settings.items()):
        for key, value in sorted(values.items()):
            here = existing.settings.get(category, {})
            if key in here and here[key] != value:
                add("setting", f"{category}.{key}", f"there: {_short(here[key])}, in the bundle: {_short(value)}")
    for name in sorted(set(incoming.preferences) & set(existing.preferences)):
        there, here = existing.preferences[name], incoming.preferences[name]
        if there != here:
            add("preference", name, f"there: {_short(there)}, in the bundle: {_short(here)}")
    for name in sorted(set(incoming.committees) & set(existing.committees)):
        if incoming.committees[name] != existing.committees[name]:
            add("committee", name, "both profiles have their own")
    for agent_id in sorted(set(incoming.agents) & set(existing.agents)):
        if incoming.agents[agent_id] != existing.agents[agent_id]:
            add("agent", agent_id, "both profiles changed this agent")
    for agent_id in sorted(set(incoming.personas) & set(existing.personas)):
        if incoming.personas[agent_id] != existing.personas[agent_id]:
            add("persona", agent_id, "both profiles have their own text")
    if incoming.identity and existing.identity and incoming.identity != existing.identity:
        add("persona", "shared contract", "both profiles have their own text")
    for slug in sorted(set(incoming.skills) & set(existing.skills)):
        same = incoming.skills[slug] == existing.skills[slug]
        add("skill", slug, "installed there already" if same else "a different version is installed there")
    for kind, label in (("jobs", "job"), ("projects", "project"), ("boards", "board")):
        key = "name" if kind == "jobs" else "slug"
        there = {str(row.get(key)): row for row in getattr(existing, kind)}
        for row in getattr(incoming, kind):
            other = there.get(str(row.get(key)))
            if other is not None:
                add(label, str(row.get(key))[:200], "the same" if other == row else "exists there and differs")
    return found[:_MAX_CONFLICTS]


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else text[:79] + "…"


def _conflicts_with(root: Path, incoming: Contents) -> list[dict[str, str]]:
    from agents.core.profile_bundle_export import describe

    try:
        return conflicts(incoming, describe(root))
    except BundleError as exc:
        return [{"kind": "profile", "item": root.name, "detail": exc.detail}]


# ── building ─────────────────────────────────────────────────────────────────

_NOT_BUILT = "the profile could not be built, so nothing was written"


def _worker_command() -> list[str]:
    if paths.is_frozen():
        return [sys.executable, WORKER_SWITCH]
    return [sys.executable, "-s", "-m", "agents.core.profile_bundle_import"]


def _worker_env(stage: Path) -> dict[str, str]:
    """A clean environment: the new profile inherits no key and no setting of this hub. An
    administrator's managed layer still applies to it."""
    from agents.core.env_config import other_spelling
    from agents.core.managed_scope import DIR_ENV, MANAGED_ENV

    managed = {DIR_ENV, MANAGED_ENV}
    passed = (local_profiles.SYSTEM_ENV | {"JARVIS_APP_ROOT", "JARVIS_TESTING"} | managed
              | {str(other_spelling(name)) for name in managed})
    env = {key: value for key, value in os.environ.items() if key.upper() in passed}
    return {**env, "JARVIS_HOME": str(stage), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def _clear_stale(base: Path) -> None:
    """Remove what an import left when its process was killed."""
    for path in base.glob(f"{_STAGE}*"):
        try:
            if not path.is_symlink() and time.time() - path.stat().st_mtime > _STAGE_MAX_AGE_S:
                shutil.rmtree(path)
        except OSError:
            logger.warning("could not remove an abandoned profile import folder")


def _build(environ: Mapping[str, str], data: bytes) -> tuple[Path, dict[str, Any]]:
    """The profile built in a hidden folder, and the worker's report on it."""
    base = local_profiles._base(environ)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    _clear_stale(base)
    return _build_in(base, data)


def trial(data: bytes) -> dict[str, Any]:
    """The report of building *data* here, in the system's temporary folder: what the export
    asks before it hands the file out. Leaves nothing behind."""
    stage, report = _build_in(Path(tempfile.gettempdir()), data)
    shutil.rmtree(stage, ignore_errors=True)
    return report


def _build_in(base: Path, data: bytes) -> tuple[Path, dict[str, Any]]:
    stage = Path(tempfile.mkdtemp(prefix=_STAGE, dir=base)).resolve()
    try:
        done = subprocess.run(  # nosec B603  # this interpreter and this module
            _worker_command(), input=data, capture_output=True, timeout=_TIMEOUT_S,
            env=_worker_env(stage), cwd=_REPO, shell=False, check=False)
        report = json.loads(done.stdout.decode("utf-8")) if done.returncode == 0 else None
        if not isinstance(report, dict):
            logger.warning("the profile import worker stopped (exit %s)", done.returncode)
            raise BundleError("build_failed", _NOT_BUILT, status=500)
        return stage, report
    except BaseException as exc:
        shutil.rmtree(stage, ignore_errors=True)
        if isinstance(exc, (OSError, ValueError, subprocess.TimeoutExpired)) and not isinstance(exc, BundleError):
            raise BundleError("build_failed", _NOT_BUILT, status=500) from exc
        raise


def preview(environ: Mapping[str, str], data: bytes, name: str | None = None) -> dict[str, Any]:
    """What importing *data* as *name* would make, and what stands in the way. Leaves
    nothing behind."""
    suggested, contents, taken = bundle.unpack(data)
    chosen = _chosen(name, suggested)
    root, state = _target(environ, chosen)
    stage, report = _build(environ, data)
    shutil.rmtree(stage, ignore_errors=True)
    in_the_way = _conflicts_with(root, contents) if state == "in_use" else []
    return {
        "digest": bundle.digest(data), "name": chosen, "target": state,
        "free_name": _free_name(environ, chosen) if state == "in_use" else None,
        "can_import": state != "in_use" and not report["problems"],
        "conflicts": in_the_way, "holds": bundle.summary(contents),
        "personas": [{"agent": agent, "text": text} for agent, text in sorted(contents.personas.items())]
        + ([{"agent": "shared contract", "text": contents.identity}] if contents.identity else []),
        "jobs": contents.jobs, "projects": contents.projects, "boards": contents.boards,
        "settings": report["settings"], "warnings": report["warnings"], "problems": report["problems"],
        "not_applied": taken + report["not_applied"], "left_out": contents.left_out,
    }


def apply(environ: Mapping[str, str], data: bytes, *, name: str, digest: str,
          authorize: Authorize, record: Callable[[], None] | None = None) -> dict[str, Any]:
    """Import *data* as the new profile *name*. *digest* is the one the preview showed: the
    owner approved those bytes and no others. *record* writes the audit row, just before the
    profile gets its name: without the row there is no profile."""
    if digest != bundle.digest(data):
        raise BundleError("not_previewed", "this is not the file that was previewed; preview it again", status=409)
    _suggested, contents, taken = bundle.unpack(data)
    root, state = _target(environ, name)
    if state == "in_use":
        raise BundleError("profile_exists", f"profile {name} exists and is not empty; choose another name",
                          status=409)
    _authorize_all(contents, name, digest, authorize)
    stage, report = _build(environ, data)
    try:
        if report["problems"]:
            raise BundleError("invalid_profile", "the bundle holds something this hub refuses; nothing was imported",
                              problems=report["problems"])
        _refuse_while_stopped()                        # engaged while this was building
        _write_json(stage / RECORD, {
            "format": bundle.FORMAT, "digest": digest, "imported_at": int(time.time()),
            "left_out": contents.left_out, "not_applied": taken + report["not_applied"]})
        _publish(stage, root, record)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"ok": True, "name": name, "digest": digest, "holds": bundle.summary(contents),
            "warnings": report["warnings"], "not_applied": taken + report["not_applied"],
            "left_out": contents.left_out}


def _publish(stage: Path, root: Path, record: Callable[[], None] | None = None) -> None:
    """Give the finished folder its name, only if no profile has it. One command at a time
    makes, moves or deletes profiles, and this is one."""
    from agents.core.skills.importer import _publish_stage_no_replace

    try:
        with local_profiles.managing(root.parent):
            if root.is_dir() and not local_profiles._linked(root) and not any(root.iterdir()):
                root.rmdir()                           # ``profile create`` made it; only an empty one goes
            local_profiles.require_free(root.parent, root.name)
            if record is not None:
                record()
            _publish_stage_no_replace(stage, root)
            paths.retired_marker(root).unlink(missing_ok=True)     # asked for by name: it is open again
    except local_profiles.ProfileError as exc:
        raise BundleError("profile_exists", f"{exc}; nothing was imported", status=409) from exc
    except OSError as exc:
        if root.exists():
            raise BundleError("profile_exists", f"profile {root.name} was taken while this ran; choose another name",
                              status=409) from exc
        raise BundleError("build_failed", "the new profile could not be put in place; nothing was imported",
                          status=500) from exc


def _write_json(path: Path, value: Any) -> None:
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


# ── the worker: this process owns the staging folder ─────────────────────────

class _Report:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.warnings: list[str] = []
        self.not_applied: list[dict[str, str]] = []
        self.settings: list[dict[str, Any]] = []
        #: Each thing of the bundle that did not make it, as ``Contents.drop`` names it.
        self.missing: list[dict[str, Any]] = []
        #: The administrator's configuration refused the write, whatever the bundle holds.
        self.managed = False

    def skip(self, item: str, reason: str, at: tuple[str, Any] | None = None) -> None:
        self.not_applied.append({"item": item, "reason": reason})
        self._miss(item, reason, at)

    def refuse(self, item: str, reason: str, at: tuple[str, Any]) -> None:
        self.problems.append(f"{item}: {reason}")
        self._miss(item, reason, at)

    def _miss(self, item: str, reason: str, at: tuple[str, Any] | None) -> None:
        if at is not None:
            self.missing.append({"kind": at[0], "key": at[1], "item": item, "reason": reason})


def _text(row: Mapping[str, Any], key: str, *, required: bool = False) -> str | None:
    value = row.get(key)
    if value in (None, "") and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TEXT:
        raise ValueError(f"{key} must be text of at most {_MAX_TEXT} characters")
    return value


def _build_agents(contents: Contents, root: Path, report: _Report) -> None:
    from agents.core import agent_roster, soul_edit
    from agents.core.agent_templates import BLANK
    from agents.core.config import JarvisConfig

    config = JarvisConfig()
    hub = SimpleNamespace(config=config, agents={})
    entries: dict[str, Any] = {}
    now = time.time()
    for agent_id, row in sorted(contents.agents.items()):
        label, at = f"agent {agent_id[:64]}", ("agent", agent_id)
        try:
            if not isinstance(row, dict) or not soul_edit.AGENT_ID_RE.match(agent_id):
                raise ValueError("is not an agent")
            created = row.get("created") is True
            status = row.get("status", "active")
            if status not in agent_roster.STATUSES:
                raise ValueError("unknown status")
            shipped = config.agents.get(agent_id)
            if created:
                _new_agent(hub, agent_id)
                if agent_id not in contents.personas:
                    raise ValueError("has no persona")
                if row.get("tier", "foundation") not in agent_roster.TIERS:
                    raise ValueError("unknown tier")
            elif shipped is None:
                report.skip(label, "this version of Nerva does not ship it", at)
                continue
            if status == "retired" and agent_id in agent_roster.PROTECTED:
                raise ValueError("cannot be retired")
            # A new agent waits, retired, for the owner to bring it back.
            entry: dict[str, Any] = {"status": "retired" if created else status, "revisions": []}
            if created or row.get("name"):
                entry["name"] = agent_roster.clean_name(row.get("name"))
                agent_roster._refuse_taken_name(config.agents, entry["name"], agent_id)
            if created:
                entry |= {"created": True, "template": BLANK, "created_at": now,
                          "tier": row.get("tier", "foundation"),
                          "archetype": _text(row, "archetype") or "Custom agent",
                          "retired_at": now, "reason": "came with a profile bundle"}
            agent_roster._revise(entry, "import", name=entry.get("name", agent_id), now=now)
            entries[agent_id] = entry
        except soul_edit.SoulEditError as exc:
            report.refuse(label, str(exc.extra.get("detail") or exc.code), at)
        except ValueError as exc:
            report.refuse(label, str(exc), at)
    if sum(1 for e in entries.values() if e.get("created")) > agent_roster.MAX_CREATED:
        report.problems.append(f"agents: at most {agent_roster.MAX_CREATED} created agents")
    names = [e["name"].casefold() for e in entries.values() if e.get("name")]
    if len(names) != len(set(names)):
        report.problems.append("agents: two agents have the same name")
    if entries:
        _write_json(root / agent_roster.FILENAME, {"schema": agent_roster.SCHEMA, "agents": entries})
    known = set(config.agents) | set(config.bench) | set(entries)
    for agent_id, text in sorted(contents.personas.items()):
        if agent_id not in known:
            report.skip(f"persona {agent_id}", "this version of Nerva does not have the agent", ("persona", agent_id))
            continue
        _build_persona(root / "souls" / agent_id / soul_edit.OVERLAY_NAME, text, f"persona {agent_id}", report,
                       ("persona", agent_id))
    if contents.identity is not None:
        _build_persona(root / "souls" / "IDENTITY.local.md", contents.identity, "shared contract", report,
                       ("contract", None))


def _new_agent(hub: Any, agent_id: str) -> None:
    """The roster's own refusals for a new id. A folder that holds only an owner's overlay
    of this checkout (another profile's agent) is not a shipped one."""
    from agents.core import agent_roster, soul_edit

    try:
        agent_roster._check_new_id(hub, agent_id)
    except soul_edit.SoulEditError as exc:
        folder = paths.app_root() / "agents" / agent_id
        overlay_only = (exc.code == "agent_exists" and agent_id not in hub.config.agents
                        and agent_id not in hub.config.bench and folder.is_dir()
                        and all(path.name.endswith(".local.md") for path in folder.iterdir()))
        if not overlay_only:
            raise


def _build_persona(path: Path, text: str, item: str, report: _Report, at: tuple[str, Any]) -> None:
    from agents.core import soul_edit

    verdict = soul_edit.guard_verdict(text, path.name)
    if verdict["blocked"]:
        report.refuse(item, f"the persona guard refused it ({', '.join(map(str, verdict['flags']))})", at)
        return
    if verdict["flags"]:
        report.warnings.append(f"{item}: {', '.join(map(str, verdict['flags']))}")
    soul_edit._write_atomically(path, text)


def _build_skills(contents: Contents, root: Path, report: _Report) -> None:
    from agents.core.code_guidance import scan_tree
    from agents.core.security.quarantine import detect_injection
    from agents.core.skills.loader import SKILLS_DIR, SkillLoader
    from agents.core.skills.validate import validate_skill_md

    parse = SkillLoader._parse_manifest
    reader = object.__new__(SkillLoader)               # its manifest reader only: nothing is discovered
    shipped = {path.parent.name.casefold() for path in SKILLS_DIR.glob("*/SKILL.md")}
    for path in SKILLS_DIR.glob("*/SKILL.md"):
        shipped.add(str(parse(reader, path).get("name", "")).casefold())
    for slug, files in sorted(contents.skills.items()):
        label, at = f"skill {slug}", ("skill", slug)
        manual = files.get("SKILL.md")
        if manual is None:
            report.refuse(label, "has no SKILL.md", at)
            continue
        invalid = validate_skill_md(manual)
        if invalid:
            report.refuse(label, "; ".join(str(problem) for problem in invalid[:3]), at)
            continue
        folder = root / "skills" / slug
        name = str(parse(reader, folder / "SKILL.md", source_bytes=manual).get("name", ""))
        if slug.casefold() in shipped or name.casefold() in shipped:
            report.skip(label, "Nerva ships a skill with this name", at)
            continue
        folder.mkdir(parents=True)
        # The mark goes in first: the folder is never a readable skill without it.
        (folder / "PENDING_REVIEW").write_bytes(b"source=profile-bundle\n")
        _write_json(folder / "manifest.json", {"imported": True, "source": SOURCE, "source_install": SOURCE})
        for relative, data in files.items():
            target = folder.joinpath(*relative.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for finding in scan_tree(folder)[:20]:
            report.warnings.append(f"skill {slug}: {finding['path']}: {finding['message']}")
        for hit in detect_injection(manual.decode("utf-8", "replace"))[:5]:
            report.warnings.append(f"skill {slug}: SKILL.md reads like an instruction to the model ({hit})")


def _build_settings(contents: Contents, report: _Report) -> None:
    from agents.core import managed_scope, settings_db

    changes, errors = settings_db.plan_import({"settings": contents.settings})
    if errors:
        report.problems.extend(errors)
        for category, values in contents.settings.items():
            for key, value in values.items():
                name = f"{category}.{key}"
                refused = settings_db.plan_import({"settings": {category: {key: value}}})[1]
                if refused:
                    why = "; ".join(error.removeprefix(f"{name}: ") for error in refused)
                    report._miss(name, why, ("setting", name))
        return
    try:
        changes, pinned = managed_scope.strip_settings(changes)
        for name in pinned:
            report.skip(name, "your administrator set it")
        report.settings = settings_db.describe_changes(changes)
        settings_db.apply_import(changes)
        _build_switches(contents, report)
    except managed_scope.ManagedRefused as exc:
        report.managed = True
        report.problems.append(str(exc))


def _build_switches(contents: Contents, report: _Report) -> None:
    from agents.core import settings_db

    switches = contents.denials.get("switches", {})
    for name, value in sorted(switches.items()):
        check = bundle.SWITCHES.get(name)
        problem = "a bundle does not carry it" if check is None else check(value)
        if problem:
            report.skip(str(name)[:120], problem, ("switch", name))
            continue
        category, _, key = name.partition(".")
        report.settings.extend(settings_db.describe_changes({category: {key: value}}))
        settings_db.put_category(category, {key: value})


def _build_permissions(contents: Contents, report: _Report) -> None:
    from agents.core.permission_ledger import PermissionLedger, PermissionRequestError

    rows = contents.denials.get("permissions", [])
    if not rows:
        return
    ledger = PermissionLedger()
    try:
        for place, row in enumerate(rows):
            surface, key = (row.get("surface"), row.get("key")) if isinstance(row, dict) else (None, None)
            if surface not in bundle.DENIAL_SURFACES:
                report.skip(f"denied {str(surface)[:40]}", bundle.MACHINE, ("permission", place))
                continue
            try:
                ledger.deny(surface, key, by="owner", reason="came with a profile bundle")
            except PermissionRequestError as exc:
                report.refuse(f"denied {surface} {str(key)[:80]}", str(exc), ("permission", place))
    finally:
        ledger.close()


def _build_boards(contents: Contents, report: _Report) -> None:
    if not contents.boards and not contents.projects:
        return
    from agents.core.kanban.context import KanbanContext, kanban_scope
    from agents.core.kanban.upstream import kanban_db, projects_db

    fields = ("name", "description", "icon", "color")
    boards, slugs = {kanban_db.DEFAULT_BOARD}, set()
    home = paths.data_path("kanban")
    home.mkdir(parents=True, exist_ok=True)
    with kanban_scope(KanbanContext(home, "owner", can_mutate=True)):
        for row in contents.boards:
            label = f"board {str(row.get('slug'))[:64]}"
            try:
                slug = kanban_db._require_slug(_text(row, "slug", required=True))
                if bundle.unsafe_name(slug):           # a board is a folder too
                    raise ValueError(bundle.ODD_NAME)
                if slug in boards and (slug != kanban_db.DEFAULT_BOARD or kanban_db.board_metadata_path().exists()):
                    raise ValueError("is in the bundle twice")
                values = {key: _text(row, key) for key in fields}
                if slug == kanban_db.DEFAULT_BOARD:
                    kanban_db.write_board_metadata(slug, **values)
                else:
                    kanban_db.create_board(slug, **values)
                boards.add(slug)
            except ValueError as exc:
                report.refuse(label, str(exc), ("board", row.get("slug")))
        if not contents.projects:
            return
        with projects_db.connect_closing() as conn:
            for row in contents.projects:
                label = f"project {str(row.get('slug'))[:64]}"
                try:
                    slug = projects_db.normalize_slug(_text(row, "slug", required=True))
                    if slug in slugs:
                        raise ValueError("is in the bundle twice")
                    board = _text(row, "board")
                    if board is not None and board not in boards:
                        report.skip(f"board of {label}", "the bundle does not hold that board")
                        board = None
                    name = _text(row, "name", required=True)
                    projects_db.create_project(conn, slug=slug, name=str(name), board_slug=board,
                                               **{key: _text(row, key) for key in fields[1:]})
                    slugs.add(slug)
                except ValueError as exc:
                    report.refuse(label, str(exc), ("project", row.get("slug")))


def _build_jobs(contents: Contents, report: _Report) -> None:
    from agents.core import profile_bundle_export as export
    from agents.core.autonomy.jobs import JobStore
    from agents.core.autonomy.nl_schedule import PASSED

    if not contents.jobs:
        return
    store = JobStore()
    try:
        for place, row in enumerate(contents.jobs):
            label = f"job {str(row.get('name'))[:80]}"
            action, options = row.get("action"), row.get("options", {})
            try:
                if not isinstance(action, dict) or not isinstance(options, dict):
                    raise ValueError("needs an action")
                allowed = export._ACTION_KEYS.get(str(action.get("type")))
                if allowed is None or set(action) - allowed or set(options) - set(export._JOB_OPTIONS):
                    report.skip(label, "runs a file, a folder or an attachment of another computer",
                                ("job", place))
                    continue
                job = store.create(name=str(_text(row, "name", required=True)),
                                   schedule_text=str(_text(row, "schedule", required=True)),
                                   action=action, options=options)
                store.pause(job.id, PAUSED)
            except ValueError as exc:
                if str(exc).endswith(PASSED):          # a good job when the file was made
                    report.skip(label, f"runs once, and {exc}", ("job", place))
                else:
                    report.refuse(label, str(exc), ("job", place))
    finally:
        store.close()


def _build_profile(data: bytes, root: Path) -> dict[str, Any]:
    _name, contents, _taken = bundle.unpack(data)
    report = _Report()
    _build_agents(contents, root, report)
    _build_skills(contents, root, report)
    # The jobs' schedules are read in the profile's own time zone: settings come first.
    _build_settings(contents, report)
    bundle_files.build_preferences(contents, root, report)
    bundle_files.build_committees(contents, report)
    _build_permissions(contents, report)
    _build_boards(contents, report)
    _build_jobs(contents, report)
    return {"problems": report.problems[:200], "warnings": report.warnings[:200],
            "not_applied": report.not_applied, "settings": report.settings,
            "missing": report.missing, "managed": report.managed}


def worker_main() -> int:
    """Build the bundle on stdin into ``JARVIS_HOME`` and print the report. Only a folder
    this module made is written to."""
    root = paths.data_root()
    if not root.name.startswith(_STAGE) or not root.is_dir() or any(root.iterdir()):
        sys.stderr.write("not an import folder\n")
        return 2
    report = _build_profile(sys.stdin.buffer.read(bundle.MAX_BUNDLE_BYTES + 1), root)
    sys.stdout.write(json.dumps(report, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())
