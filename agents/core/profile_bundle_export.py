"""Read one profile's portable contents without writing to it (H641 / H203).

Every store is opened read-only by its path, so the same reader describes the profile this
hub runs, a stopped one and the one an import would collide with.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core import local_profiles
from agents.core import profile_bundle as bundle
from agents.core import profile_bundle_files as bundle_files
from agents.core.profile_bundle import Contents

_JOB_OPTIONS = ("repeat", "reasoning_effort", "continuity", "enabled_toolsets")
#: Options that make a job a machine's own: a file it runs, a folder or a page it watches.
_BOUND_OPTIONS = ("script", "monitor_script", "monitor_url", "workdir", "no_agent")
_ACTION_KEYS = {"remind": {"type", "message", "channel", "urgent"},
                "ask": {"type", "prompt", "agent", "deliver", "urgent", "snapshot"},
                "brief": {"type", "kind", "urgent"}}
_TEXT_FIELDS = ("slug", "name", "description", "icon", "color")
_AGENT_FIELDS = ("created", "name", "tier", "archetype", "status")
#: When and why an agent became what it is: history, like the runs of a job. An import writes its own.
_AGENT_HISTORY = ("template", "created_at", "retired_at", "reason", "revisions")
_JOB_FIELDS = ("id", "name", "schedule_text", "cron", "action", "enabled", "blueprint", "created_at", "updated_at",
               "last_run_at", "last_status", "last_summary", "last_delivery_status", "consecutive_failures",
               "attempts", "notepad", "paused_reason", "options", "origin")
_BOARD_FIELDS = (*_TEXT_FIELDS, "default_workdir", "project_id", "created_at", "archived", "db_path")
_PROJECT_FIELDS = (*_TEXT_FIELDS, "id", "board_slug", "primary_path", "folders", "created_at", "archived")
MAX_SKILL_BYTES = 8 * 1024 * 1024


@contextmanager
def _open(path: Path, read: set[Path] | None = None) -> Iterator[sqlite3.Connection | None]:
    """*path* opened read-only, or None when the profile never made that store. It goes in
    *read* then: what does not is named by ``profile_bundle_files.name_the_rest``."""
    if path.is_symlink() or not path.is_file():
        yield None
        return
    if read is not None:
        read.add(path)
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        conn.close()


def _homes(root: Path) -> list[str]:
    """This computer's own folders, longest first, in both slash directions."""
    found = {str(path) for path in (root, root.resolve(), Path.home()) if len(path.parts) > 1}
    found |= {text.replace("\\", "/") for text in found}
    return sorted(found, key=len, reverse=True)


def _without_homes(text: str, homes: list[str]) -> str:
    for home in homes:
        text = text.replace(home, "~")
    return text


def _settings(root: Path, out: Contents, read: set[Path]) -> dict[str, Any]:
    """The changed settings that travel; answers the switches that are denials."""
    from agents.core.settings_db import _SPEC, is_secret_setting

    changed: dict[str, dict[str, Any]] = {}
    switches: dict[str, Any] = {}
    with _open(root / "settings.db", read) as conn:
        rows = conn.execute("SELECT category, key, value FROM settings").fetchall() if conn else []
        held = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")} if conn else set()
        endpoints = ([row[0] for row in conn.execute("SELECT key FROM custom_endpoints ORDER BY key")]
                     if "custom_endpoints" in held else [])
        chosen = ("signed_provider_selection" in held and conn.execute(
            "SELECT 1 FROM signed_provider_selection WHERE record_json IS NOT NULL").fetchone())
    for endpoint in endpoints:
        out.leave(f"model server {str(endpoint)[:80]}", bundle.MACHINE)
    if chosen:
        out.leave("the signed provider in use", bundle.MACHINE)
    for row in rows:
        category, key = row["category"], row["key"]
        spec = _SPEC.get((category, key))
        if spec is None:                              # of another version of Nerva
            out.leave(f"{category}.{key}", bundle.NOT_REVIEWED)
            continue
        if is_secret_setting(category, key):          # encrypted at rest: never decoded here
            if row["value"] not in ('""', "null"):
                out.leave(f"{category}.{key}", bundle.HAS_KEY)
            continue
        value = json.loads(row["value"])
        if value == spec["value"]:
            continue
        name = f"{category}.{key}"
        if name in bundle.SWITCHES:
            problem = bundle.SWITCHES[name](value) or bundle.unportable_text(value)
            if problem:
                out.leave(name, problem)
            else:
                switches[name] = value
            continue
        if name == "mcp.servers":
            for server in value if isinstance(value, list) else []:
                label = server.get("id") or server.get("name") if isinstance(server, dict) else None
                out.leave(f"MCP server {str(label or 'without a name')[:80]}",
                          "holds commands and keys: add it again on the other hub")
            continue
        changed.setdefault(category, {})[key] = value
    out.settings, dropped = bundle.screen_settings(changed)
    out.left_out.extend(dropped)
    return switches


def _roster(root: Path, out: Contents, read: set[Path]) -> None:
    path = root / "agent_roster.json"
    if path.is_symlink() or not path.is_file():
        return
    read.add(path)
    roster = json.loads(path.read_text(encoding="utf-8"))
    bundle_files.name_fields(out, "agent_roster.json", roster, ("schema", "agents"))
    entries = roster.get("agents", {})
    for agent_id, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            continue
        row = {key: entry[key] for key in _AGENT_FIELDS if entry.get(key) not in (None, "")}
        bundle_files.name_fields(out, f"agent {agent_id}", entry, {*_AGENT_FIELDS, *_AGENT_HISTORY})
        if bundle.unportable_text(row):
            out.leave(f"agent {agent_id}", bundle.HAS_KEY)
        elif row:
            out.agents[agent_id] = row


def _personas(places: list[tuple[Path, Path]], homes: list[str], out: Contents,
              read: set[Path]) -> None:
    """*places*: ``(folder of agent folders, shared contract file)``, the live one first."""
    from agents.core.soul_edit import MAX_SOUL_BYTES, OVERLAY_NAME

    def text_of(path: Path, item: str) -> str | None:
        raw = path.read_bytes()
        try:
            text = _without_homes(raw.decode("utf-8"), homes)
        except UnicodeDecodeError:
            text = ""
        blocked = ("is not UTF-8 text or is too long" if not text or len(raw) > MAX_SOUL_BYTES
                   else bundle.unportable_text(text, prose=True))
        if blocked:
            out.leave(item, blocked)
            return None
        if text != raw.decode("utf-8"):
            out.leave(f"home folder in {item}", "written as ~")
        return text

    seen: set[str] = set()
    for folder, contract in places:
        if folder.is_dir() and not folder.is_symlink():
            for agent in sorted(folder.iterdir()):
                path = agent / OVERLAY_NAME
                if (agent.name in seen or not bundle.SLUG.match(agent.name) or agent.is_symlink()
                        or path.is_symlink() or not path.is_file()):
                    continue
                read.add(path)
                seen.add(agent.name)
                if bundle.unsafe_name(agent.name):
                    out.leave(f"persona {agent.name}", bundle.ODD_NAME)
                    continue
                text = text_of(path, f"persona {agent.name}")
                if text is not None:
                    out.personas[agent.name] = text
        if out.identity is None and contract.is_file() and not contract.is_symlink():
            read.add(contract)
            out.identity = text_of(contract, "shared behaviour contract")


def _skills(folders: list[Path], out: Contents, read: set[Path]) -> None:
    from agents.core.skills import signing
    from agents.core.skills.loader import _is_external_skill

    for folder in folders:
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.iterdir()):
            if path.name.startswith(".") or not (path / "SKILL.md").is_file():
                continue
            item = f"skill {path.name}"
            if not _is_external_skill(path, discovery_root=folder) or path.name in out.skills:
                continue
            read.add(path)
            if (path / "ACQUIRED_SANDBOX_ONLY").exists():
                out.leave(item, "runs only in the sandbox of the hub that acquired it")
                continue
            if (path / "PENDING_REVIEW").exists():
                out.leave(item, "waits for its review here")
                continue
            try:
                snapshot = signing.source_snapshot(path)
            except OSError:
                out.leave(item, "holds a link or a file that cannot be read")
                continue
            files = {f.relative_path: f.content for f in snapshot.files if not bundle.skill_record(f.relative_path)}
            reason = _skill_refusal(path.name, files)
            if reason:
                out.leave(item, reason)
            else:
                out.skills[path.name] = files


def _skill_refusal(slug: str, files: Mapping[str, bytes]) -> str | None:
    if not bundle.SLUG.match(slug):
        return "its folder name is not a plain lowercase name"
    if bundle.unsafe_name(slug):
        return bundle.ODD_NAME
    if sum(len(data) for data in files.values()) > MAX_SKILL_BYTES:
        return f"is larger than {MAX_SKILL_BYTES // 1024 // 1024} MB"
    odd = next((name for name in files if bundle.unsafe_name(name)), None)
    if odd is not None:
        return f"holds a file name that is not the same on every computer ({odd[:80]!r})"
    if len({name.casefold() for name in files}) != len(files):
        return "holds two files whose names differ only in capitals"
    home = str(Path.home())
    for relative, data in files.items():
        if any(part.startswith(".env") for part in relative.split("/")):
            return bundle.HAS_KEY
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        blocked = bundle.unportable_text(text, prose=True)
        if blocked:
            return f"{blocked} ({relative})"
        if len(Path(home).parts) > 1 and home in text:
            return f"{bundle.HAS_PATH} of this computer ({relative})"
    return None


def _schedule(row: Mapping[str, Any], options: Mapping[str, Any]) -> tuple[str, str]:
    """``(schedule, "")`` that means the same later and elsewhere, or ``("", why the job is
    over)``. A one-time job goes by its moment, never by its words: "in 2 hours" said again
    is another time."""
    from agents.core.autonomy import jobs

    cron, text, runs = row["cron"], row["schedule_text"], int(row.get("attempts") or 0)
    if jobs.is_one_shot(cron):
        at = jobs.run_at(cron)
        if runs or at is None or at <= datetime.now(UTC):
            return "", "ran its one time" if runs else "runs once, and its time has passed"
        return at.isoformat(timespec="seconds"), ""
    if options.get("repeat") and runs >= options["repeat"]:
        return "", "ran as often as it was asked to"
    try:
        same = jobs.resolve_schedule(text)[0] == cron
    except ValueError:
        same = False
    return text if same else cron, ""


def _jobs(root: Path, homes: list[str], out: Contents, read: set[Path]) -> None:
    with _open(root / "autonomy" / "jobs.db", read) as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM jobs ORDER BY created_at, id")] if conn else []
        noted = ({found[0] for found in conn.execute("SELECT DISTINCT job_id FROM job_notepad_kv")}
                 if conn and conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'job_notepad_kv'").fetchone()
                 else set())
    for row in rows:
        item = f"job {str(row['name'])[:80]}"
        action, options = json.loads(row["action"]), json.loads(row.get("options") or "{}")
        bound = [key for key in _BOUND_OPTIONS if options.get(key)]
        kind = action.get("type")
        if bound or kind not in _ACTION_KEYS or set(action) - _ACTION_KEYS[kind]:
            out.leave(item, "runs a file, a folder or an attachment of that computer")
            continue
        schedule, over = _schedule(row, options)
        if over:
            out.leave(item, over)
            continue
        dropped = sorted(set(options) - set(_JOB_OPTIONS))
        if dropped:
            out.leave(item, f"travels without: {', '.join(dropped)}")
        text = {key: _without_homes(value, homes) if isinstance(value, str) else value
                for key, value in action.items()}
        if bundle.unportable_text([row["name"], text], prose=True):
            out.leave(item, bundle.HAS_KEY)
            continue
        out.jobs.append({"name": row["name"], "schedule": schedule, "action": text,
                         "options": {key: options[key] for key in _JOB_OPTIONS if options.get(key) is not None}})
        if row.get("notepad") or row["id"] in noted:
            out.leave(f"notes of {item}", "what you noted for its next run, or its last run left there: write again "
                                          "what the other one needs")
        if row.get("paused_reason"):
            out.leave(f"pause of {item}", "it is paused here; each job arrives paused, so resume it there only if it "
                                          "should run")
        bundle_files.name_fields(out, item, row, _JOB_FIELDS)


def _boards(root: Path, homes: list[str], out: Contents, read: set[Path]) -> None:
    from agents.core.kanban.context import KanbanContext, kanban_scope
    from agents.core.kanban.upstream import kanban_db

    home = root / "kanban"
    if home.is_symlink() or not home.is_dir():
        return
    with kanban_scope(KanbanContext(home, "owner", can_mutate=False)):
        for meta in kanban_db.list_boards(include_archived=False):
            folder = kanban_db.board_dir(meta["slug"])
            if not local_profiles._linked(folder):     # its cards, and what belongs to them
                read.update(folder / name for name in ("board.json", "kanban.db", "workspaces", "attachments", "logs"))
            if meta["slug"] == kanban_db.DEFAULT_BOARD:
                read.add(kanban_db.kanban_db_path(meta["slug"]))
                if not kanban_db.board_metadata_path(None).exists():
                    if _cards(kanban_db.kanban_db_path(meta["slug"])):
                        out.leave(f"cards of board {meta['slug']}", _CARDS)
                    continue
            row = _plain_row(meta, homes)
            if row is None:
                out.leave(f"board {meta['slug']}", bundle.HAS_KEY)
            else:
                out.boards.append(row)
                out.leave(f"cards of board {meta['slug']}", _CARDS)
                if meta.get("default_workdir"):
                    out.leave(f"folder of board {meta['slug']}", bundle.HAS_PATH)
                if meta.get("project_id"):
                    out.leave(f"project of board {meta['slug']}", "set it again there: a new project gets a new id")
                bundle_files.name_fields(out, f"board {meta['slug']}", meta, _BOARD_FIELDS)
    with _open(home / "projects.db", read) as conn:
        projects = [dict(row) for row in conn.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM project_folders f WHERE f.project_id = p.id) AS folders "
            "FROM projects p ORDER BY p.created_at, p.slug")] if conn else []
    for project in projects:
        if project["archived"]:
            out.leave(f"project {project['slug']}", "is archived")
            continue
        row = _plain_row(project, homes)
        if row is None:
            out.leave(f"project {project['slug']}", bundle.HAS_KEY)
            continue
        board = project.get("board_slug")
        if board == kanban_db.DEFAULT_BOARD or board in {kept["slug"] for kept in out.boards}:
            row["board"] = board
        elif board:
            out.leave(f"board of project {project['slug']}", "the board stayed here")
        out.projects.append(row)
        if project["folders"] or project.get("primary_path"):
            out.leave(f"folders of project {project['slug']}", bundle.HAS_PATH)
        bundle_files.name_fields(out, f"project {project['slug']}", project, _PROJECT_FIELDS)


_CARDS = "work in progress: move them with a board export"


def _cards(path: Path) -> bool:
    with _open(path) as conn:
        return conn is not None and conn.execute("SELECT EXISTS (SELECT 1 FROM tasks)").fetchone()[0] == 1


def _plain_row(source: Mapping[str, Any], homes: list[str]) -> dict[str, Any] | None:
    row = {key: _without_homes(str(source[key]), homes) for key in _TEXT_FIELDS if source.get(key)}
    return None if bundle.unportable_text(row, prose=True) else row


def _denials(root: Path, out: Contents, read: set[Path]) -> list[dict[str, str]]:
    kept = []
    with _open(root / "permissions.db", read) as conn:
        rows = conn.execute("SELECT surface, key FROM grants WHERE scope = 'never' ORDER BY surface, key"
                            ).fetchall() if conn else []
        given = conn.execute("SELECT COUNT(*) FROM grants WHERE scope != 'never'").fetchone()[0] if conn else 0
    if given:
        out.leave(f"{given} permission{'' if given == 1 else 's'} the owner gave", bundle.NEEDS_CONSENT)
    for surface, key in rows:
        if surface in bundle.DENIAL_SURFACES and not bundle.unportable_text(key, prose=True):
            kept.append({"surface": surface, "key": key})
        else:
            out.leave(f"denied {str(surface).replace('_', ' ')}", bundle.MACHINE)
    return kept


def describe(root: Path, *, souls: list[tuple[Path, Path]] | None = None,
             skills: list[Path] | None = None) -> Contents:
    """The portable contents of the profile whose data root is *root*. ``left_out`` names
    everything else in that folder: each file and folder nobody read by its own name, what the
    owner made inside a database (missions, tasks) by its number, what the owner set in a file of
    the hub's own (a job's notes, a skill's pin, a stop) as what it is, and what a hub is known to
    write by itself by its kind. A store that cannot be read stops the
    export."""
    out = Contents()
    homes = _homes(root)
    read: set[Path] = set()
    own_souls = root / "souls"
    try:
        switches = _settings(root, out, read)
        bundle_files.read_preferences(root, lambda text: _without_homes(text, homes), out, read)
        bundle_files.read_committees(root, lambda text: _without_homes(text, homes), out, read)
        _roster(root, out, read)
        _personas(souls if souls is not None else [(own_souls, own_souls / "IDENTITY.local.md")], homes, out,
                  read)
        _skills(skills if skills is not None else [root / "skills"], out, read)
        _jobs(root, homes, out, read)
        _boards(root, homes, out, read)
        permissions = _denials(root, out, read)
        bundle_files.name_owner_marks(root, out)
        bundle_files.name_the_rest(root, read, out)
    except (OSError, sqlite3.Error, ValueError, AttributeError, KeyError) as exc:
        if isinstance(exc, bundle.BundleError):
            raise
        raise bundle.BundleError("profile_unreadable", "a store of this profile could not be read "
                                 f"({type(exc).__name__}); nothing was exported", status=503) from exc
    if permissions:
        out.denials["permissions"] = permissions
    if switches:
        out.denials["switches"] = switches
    # A created agent without its persona is no agent: it stays with the persona.
    for agent_id in [a for a, row in out.agents.items() if row.get("created") and a not in out.personas]:
        del out.agents[agent_id]
        out.leave(f"agent {agent_id}", "its persona does not travel")
    return out


def describe_active(environ: Mapping[str, str]) -> tuple[str, Contents]:
    """``(name, contents)`` of the profile *environ* selects, personas and skills included
    wherever this installation keeps them."""
    from agents.core import paths

    root = paths.data_root(environ)
    app = paths.app_root()
    user_souls, user_skills = paths.user_souls_dir(environ), paths.user_skills_dir(environ)
    souls = [(app / "agents", app / "agents" / "_identity" / "IDENTITY.local.md")]
    if user_souls is not None:
        souls.insert(0, (user_souls, user_souls / "IDENTITY.local.md"))
    skills = [app / "skills"]
    if user_skills is not None:
        skills.insert(0, user_skills)
    return paths.profile_name(environ) or "default", describe(root, souls=souls, skills=skills)


def _importable(name: str, contents: Contents) -> bytes:
    """The bundle of *contents* without what an import would refuse or not apply. The import's
    own trial build decides, so both ends agree by construction; each thing taken out is
    named with the import's reason."""
    from agents.core.profile_bundle_import import trial

    for _ in range(8):                                 # taking one thing out can orphan another
        data = bundle.pack(name, contents)
        report = trial(data)
        missing = report["missing"]
        # Everything after the settings was read against them: they are put right first.
        missing = [row for row in missing if row["kind"] == "setting"] or missing
        if not missing:
            # The administrator's pins on this computer say nothing about the bundle.
            if report["problems"] and not report["managed"]:
                break
            return data
        for row in reversed(missing):                  # from the end: a list keeps its places
            contents.drop(row["kind"], row["key"])
            contents.leave(row["item"], row["reason"])
    raise bundle.BundleError("not_exportable", "this profile holds something an import refuses; nothing was exported",
                             problems=report["problems"])


def export_profile(environ: Mapping[str, str]) -> dict[str, Any]:
    """The bundle of the selected profile, with what it holds and what stayed behind."""
    name, contents = describe_active(environ)
    data = _importable(name, contents)
    return {"name": name, "filename": f"{name}{bundle.SUFFIX}", "digest": bundle.digest(data),
            "size": len(data), "holds": bundle.summary(contents), "left_out": contents.left_out, "data": data}
