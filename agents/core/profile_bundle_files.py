"""What a bundle does with the files of a profile outside ``settings.db`` (H641).

Two kinds travel: the plain choices the owner made with ``/personality global``, ``/verify``,
``/reasoning --global``, ``nerva skin`` and ``nerva profile describe``, and the model
committees of ``nerva moa``. For everything else the disk is the list, not this module:
:func:`name_the_rest` walks the folder and names what nobody read, so a store that is added
later shows up under what stayed. Only :data:`_RUN_TIME`, what a hub writes by itself while it
runs, is named by kind instead of file by file, and only :data:`_OWNER_ROWS`, what the owner
made inside a database, by its number. What the owner set in one of the hub's own files
(a pin, a stop) is named by :func:`name_owner_marks`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from agents.core import profile_bundle as bundle
from agents.core.profile_bundle import Contents

RECORDS = "stays with the profile it came from"
UNKNOWN = "stays in the profile it came from: the export does not know what it holds"
STAYS = "stays in the profile it came from: copy it by hand if it is yours and the other one needs it"
AGAIN = "stays in the profile it came from: make again what the other one needs"
ITS_CONVERSATION = "stays with the conversation it was made for"

def _tables(store: str, names: str) -> tuple[str, ...]:
    return tuple(f"{store}#{name}" for name in names.split())


#: What a hub writes by itself, by kind. A pattern names a file, a whole folder or, after ``#``, a
#: table of a database. A database that also holds what the owner made (:data:`_OWNER_ROWS`) is
#: listed table by table, never as a file.
_RUN_TIME: dict[str, tuple[str, ...]] = {
    "its conversations and memory": (
        "checkpoints", "session_index.db", "sessions/session_meta.json", "sessions/plan_mode.json", "security/earlier_text.json",
        "compaction_archive", "bitemporal_kg.json", "entities.json", "decay.json", "memory/prompt_tiers.db",
        "vector_memory", "cognition/core_memory.json*", "cognition/user_core.json*", "cognition/living_tiers.json",
        "cognition/memory_undo.json", "composer_vision", "a2a_hermes", "a2a_sent.json", "channel_inbox.json",
        "channel_routes.sqlite", "reply-attachments", "reply-attachments.db", "passive_capture.json", "autonomy_journal.jsonl", "reflection/daily_reflector.json",
        "learning/memory_proposals.json*", "learning/*.jsonl",
        *_tables("openai_api.db", "conversations responses")),
    "its keys and sign-ins": (
        "security/secrets.enc", "security/secrets.enc.key", "security/tokens.db", "security/mcp_tokens.json",
        "security/browser_sessions.db", "security/nous-auth.sqlite3", "security/chatgpt-plan.sqlite3",
        "security/skill-credentials", "outside_agents", "tokens", "room_peers_keys.json", "vault/vault.keys*",
        *_tables("openai_api.db", "keys")),
    "its logs, backups, history and other records": (
        "logs", "backups", "exports", "update", "analytics.db", "ambient/attention.db", "channel_reliability.db",
        "egress_ledger.db", "provider_quota.db", "lifecycle", "git_actions.json",
        "run_history.json", "trace_history", "cost_usage.json", "tool_stats.json", "token_calibration.json", "reply_pace.json", "cloud_requests.db", "problems.jsonl", "diagnostics.md", "support_reports", "trajectories",
        "security/audit.db", "security/intent_log.json", "security/transparency_log.json",
        "security/kernel_evidence.db", "security/h487_consent_head.json", "security/command_scanner_failure.json",
        "ca-bundle.pem", "token_vocabulary.tiktoken",
        "verify/evidence.db", "subagents/spawns.jsonl", "environments/target-audit.jsonl", "hooks/run",
        "autonomy/tech_scout.json", "profile_import.json", "activation.json",
        "soul_versions.json", "learning/skill_usage.json", "plugins/permissions.json",
        *_tables("settings.db", "settings_migrations settings_resets settings_meta provider_choice_epoch "
                                "skill_switch_revision skill_switch_requests skill_switch_receipts skill_switch_events"),
        *_tables("missions.db", "mission_events"), *_tables("outbound_webhooks.db", "deliveries"),
        *_tables("marketplace.db", "marketplace_acquired_skills marketplace_skill_versions"),
        *_tables("work_runs.db", "steps verdicts run_events run_procs approval_wait_epochs"),
        *_tables("autonomy.db",
                 "approval_judgement_revisions approval_judgements capability_outcomes chat_approval_origins "
                 "chat_approval_retention chat_approval_tasks chat_guardian_denial_tallies file_mutation_outcomes "
                 "h487_consent_decisions h487_consent_state owner_card_events preferences subagent_delegations task_answer_responders "
                 "task_approval_expiry_effects task_approval_expiry_state task_approval_group_state "
                 "task_approval_groups task_approval_promotion_effects task_ask_context task_consent_proofs "
                 "task_consent_sources task_mediation_events task_mediation_state task_owner_once "
                 "task_restart_intents task_restart_sources task_rooms task_smart_approvals "
                 "task_tool_authority"),
        *_tables("permissions.db", "audit grant_task_receipts"),
        *_tables("kanban/projects.db", "project_meta discovered_repos"),
        *_tables("autonomy/jobs.db",
                 "job_blueprint_drafts job_catch_ups job_change_receipts job_create_keys job_deliveries job_direct_attempts job_held "
                 "job_incidents job_latest_outputs job_media_bindings job_media_receipts job_monitor_baselines "
                 "job_monitor_generations job_monitor_seen job_proposals job_request_keys job_requests job_run_inbox "
                 "job_runs job_script_attempts job_suggestions job_ticks scheduler_results")),
    "its caches and marks of a running hub": (
        "cache", "embedding_cache", "mcp_cache", "audio", "skills_prompt_index.json", "vault_os_index.sqlite",
        "verified_vault_fts.sqlite", "local_model_fitness.json", "idempotency.db", "mcp_sampling_budget.json", "resource_pressure.json",
        "mcp_children.json", "mcp_discovery.lock", "boot-refusal.json", "hub.lock", "hub.endpoint.json",
        "runtime.pid", "install_id", "install_id.lock", "kill_switch.json", "ESTOP", "subagents/SPAWN_PAUSED",
        "autonomy/jobs.db.scheduler-owner*", "kanban/kanban/current", "vault/vault.lock", "processes", "jobs/wake.json"),
}
#: What the owner made or decided that lives in a database of its own: one, several, and why it stays.
_OWNER_ROWS = {
    "missions.db#missions": ("mission", "missions", AGAIN),
    "autonomy.db#tasks": ("task", "tasks", AGAIN),
    "autonomy.db#h487_consent_grants": ("remembered approval", "remembered approvals", bundle.NEEDS_CONSENT),
    "work_runs.db#runs": ("company run", "company runs", AGAIN),
    "outbound_webhooks.db#subscribers": ("outbound webhook", "outbound webhooks", AGAIN),
    "feedback.db#feedback": ("feedback note", "feedback notes", RECORDS),
    "marketplace.db#marketplace_skills": ("published skill package", "published skill packages", AGAIN),
    "settings.db#settings_retired": ("setting of an older version", "settings of an older version",
                                     "stays in the profile it came from: `nerva config retired` lists them there"),
}
_BY_TABLE = frozenset(name.split("#")[0] for patterns in (*_RUN_TIME.values(), _OWNER_ROWS)
                      for name in patterns if "#" in name)
#: Folders whose files are named by a number: they are counted, not listed.
_COUNTED = frozenset({"vault"})
#: The tables whose rows the export goes through itself, by the file's own name (each board has
#: a ``kanban.db``): each row travels or is named there.
_READ_TABLES = frozenset().union(
    _tables("settings.db", "settings custom_endpoints custom_endpoint_aliases custom_endpoint_options "
                           "custom_endpoint_choice signed_provider_selection"),
    _tables("permissions.db", "grants"), _tables("jobs.db", "jobs job_notepad_kv"),
    _tables("projects.db", "projects project_folders"),
    _tables("kanban.db", "tasks task_links task_comments task_events task_runs task_attachments "
                         "kanban_notify_subs"))
_SIDE_FILES = ("-wal", "-shm", "-journal")
_SESSION_STEM = re.compile(r"^session_[0-9a-f]{32}$")
_MAX_COUNTED = 1000


# ── the choices and the committees, read ─────────────────────────────────────

def _json_file(path: Path) -> dict[str, Any] | None:
    """The object in *path*, or None: then nobody read it, and :func:`name_the_rest` names it."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _word(value: Any) -> str:
    return value if isinstance(value, str) else ""


def name_fields(out: Contents, of: str, record: Mapping[str, Any], known: Iterable[str]) -> None:
    """Name each field of *record* that is set and that the reader does not know, so that a
    field added later is not dropped without a word."""
    for key in sorted(set(record) - set(known)):
        if record[key] not in (None, "", 0, [], {}):
            out.leave(f"{_label(str(key))} of {of}", UNKNOWN)


def read_preferences(root: Path, without_homes: Callable[[str], str], out: Contents, read: set[Path]) -> None:
    from agents.core import skins
    from agents.core.cognition import personality_presets as presets
    from agents.core.llm.reasoning_effort import LADDER
    from agents.core.local_profiles import DESCRIPTION_FILE, description
    from agents.core.verify import config as verify

    def held(*parts: str) -> dict[str, Any]:
        path = root.joinpath(*parts)
        value = _json_file(path)
        if value is not None:
            read.add(path)
        return value or {}

    def looked_at(file: str, record: Mapping[str, Any], *known: str) -> Mapping[str, Any]:
        name_fields(out, file, record, known)
        return record

    if looked_at(DESCRIPTION_FILE, held(DESCRIPTION_FILE), "description"):
        text = without_homes(description(root))
        blocked = bundle.unportable_text(text, prose=True)
        if blocked:
            out.leave("description of the profile", blocked)
        elif text:
            out.preferences["description"] = text
    overlays = looked_at("personality_overlays.json", held("personality_overlays.json"), "global", "sessions")
    name = _word(overlays.get("global"))
    if name in presets.BUILTIN_PRESETS and not (root / "personalities" / f"{name}.md").exists():
        out.preferences["personality"] = name
    elif name:
        out.leave(f"personality {name[:40]} for every conversation", "is the owner's own file, which " + STAYS)
    choices = looked_at("verify/config.json", held("verify", "config.json"), *verify.DEFAULTS)
    for key, default in verify.DEFAULTS.items():
        value = choices.get(key, default)
        if value != default:
            if isinstance(value, str) and verify.normalize(key, value) == value:
                out.preferences[key] = value
            else:
                out.leave(key, "holds a value this version does not know")
    name = _word(looked_at("skins/active.json", held("skins", "active.json"), "skin").get("skin"))
    if name in skins.BUILTIN_SKINS:
        if name != skins.DEFAULT_SKIN_NAME:
            out.preferences["skin"] = name
    elif name:
        out.leave(f"CLI skin {name[:40]}", "is the owner's own file, which " + STAYS)
    runtime = looked_at("runtime_choices.json", held("runtime_choices.json"), "global", "sessions", "once")
    if overlays.get("sessions") or runtime.get("sessions") or runtime.get("once"):
        out.leave("choices made for one conversation only", ITS_CONVERSATION)
    hub_wide = runtime.get("global")
    if isinstance(hub_wide, dict):
        name_fields(out, "runtime_choices.json", hub_wide, ("reasoning", "model"))
        if hub_wide.get("reasoning") in LADDER:
            out.preferences["reasoning"] = hub_wide["reasoning"]
        if hub_wide.get("model"):
            out.leave("the model chosen for every conversation", bundle.MACHINE)


def _committee(name: str, row: Any) -> tuple[Any, str]:
    """``(preset, "")`` checked like one made by hand, or ``(None, why not)``."""
    from agents.core.llm import moa

    if not isinstance(row, dict) or set(row) - _COMMITTEE_KEYS:
        return None, "is not a committee this version knows"
    try:
        preset = moa.validate_preset(name, proposers=row.get("proposers"), aggregator=row.get("aggregator"),
                                     **{**dict.fromkeys(_COMMITTEE_BUDGET, 0),      # not named: it has none
                                        **{key: row[key] for key in _COMMITTEE_KEYS - {"proposers", "aggregator"}
                                           if key in row}})
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        return None, str(exc) if isinstance(exc, moa.MoAConfigError) else "holds a value of the wrong kind"
    if preset.name != name:
        return None, "has a name with spaces around it"
    blocked = (bundle.unportable_text([*preset.proposers, preset.aggregator])
               or bundle.unportable_text(preset.description, prose=True))
    return (None, blocked) if blocked else (preset, "")


_COMMITTEE_BUDGET = ("max_seconds", "max_output_tokens", "max_cost_usd")
_COMMITTEE_KEYS = frozenset({"description", "proposers", "aggregator", "min_quorum", "timeout_s", "temperature",
                             "local_only", "proposer_max_tokens", "redact_proposals", *_COMMITTEE_BUDGET})


def _committee_row(preset: Any) -> dict[str, Any]:
    row = {key: getattr(preset, key) for key in _COMMITTEE_KEYS}
    for key in ("local_only", "proposer_max_tokens", "redact_proposals", *_COMMITTEE_BUDGET):    # an older hub knows no such key
        if not row[key]:
            del row[key]
    return {**row, "proposers": list(preset.proposers)}


def read_committees(root: Path, without_homes: Callable[[str], str], out: Contents, read: set[Path]) -> None:
    path = root / "moa_presets.json"
    held = _json_file(path)
    if held is None:
        return
    read.add(path)
    name_fields(out, "moa_presets.json", held, ("presets", "active"))
    presets = held.get("presets")
    for name, row in sorted(presets.items()) if isinstance(presets, dict) else ():
        if isinstance(row, dict) and isinstance(row.get("description"), str):
            row = {**row, "description": without_homes(row["description"])}
        preset, problem = _committee(name, row)
        if preset is None:
            out.leave(f"committee {name[:80]}", problem)
        else:
            out.committees[name] = _committee_row(preset)
    if held.get("active"):
        out.leave(f"committee {str(held['active'])[:80]} as the model in use",
                  "chooses where messages go, so it is turned on by the owner of the hub it runs on")


# ── and built in the new profile ─────────────────────────────────────────────

def build_preferences(contents: Contents, root: Path, report: Any) -> None:
    """Each choice through the check its own command makes."""
    from agents.core.managed_scope import ManagedRefused

    for key, value in sorted(contents.preferences.items()):
        label, at = str(key)[:80], ("preference", key)
        choose = _CHOOSE.get(key)
        if choose is None:
            report.skip(label, "this version of Nerva does not have this choice", at)
            continue
        try:
            choose(root, value)
        except ManagedRefused as exc:
            report.managed = True
            report.problems.append(str(exc))
        except (ValueError, KeyError):
            report.refuse(label, f"{value[:40]!r} is not a choice of this hub", at)


def _choose_description(root: Path, value: str) -> None:
    from agents.core.local_profiles import DESCRIPTION_FILE, DESCRIPTION_MAX
    from agents.core.persistence.json_store import atomic_write_json

    if not value.strip() or len(value) > DESCRIPTION_MAX or not value.isprintable() \
            or bundle.unportable_text(value, prose=True):
        raise ValueError("not a description")
    atomic_write_json(root / DESCRIPTION_FILE, {"description": value.strip()})


def _choose_personality(root: Path, value: str) -> None:
    from agents.core.cognition import personality_presets as presets

    if value not in presets.BUILTIN_PRESETS:
        raise ValueError("not a personality Nerva ships")
    presets.PersonalityOverlayStore(root / "personality_overlays.json").set_global(value)


def _choose_skin(root: Path, value: str) -> None:
    from agents.core import skins

    if value not in skins.BUILTIN_SKINS:
        raise ValueError("not a skin Nerva ships")
    skins.set_active_skin(value, directory=root / "skins")


def _choose_reasoning(root: Path, value: str) -> None:
    from agents.core.session_runtime import default_store

    default_store().update("global", None, reasoning=value)


def _choose_verify(key: str) -> Callable[[Path, str], None]:
    def choose(root: Path, value: str) -> None:
        from agents.core.verify import config

        config.save(key, value)
    return choose


_CHOOSE: dict[str, Callable[[Path, str], None]] = {
    "description": _choose_description, "personality": _choose_personality, "skin": _choose_skin,
    "reasoning": _choose_reasoning, "verify_on_stop": _choose_verify("verify_on_stop"),
    "coding_context": _choose_verify("coding_context")}


def build_committees(contents: Contents, report: Any) -> None:
    from agents.core.llm import moa
    from agents.core.managed_scope import ManagedRefused

    for name, row in sorted(contents.committees.items()):
        label, at = f"committee {name[:80]}", ("committee", name)
        preset, problem = _committee(name, row)
        if preset is None:
            report.refuse(label, problem, at)
            continue
        try:
            moa.save_preset(preset)
        except moa.MoAConfigError as exc:
            report.refuse(label, str(exc), at)
        except ManagedRefused as exc:
            report.managed = True
            report.problems.append(str(exc))
            return


# ── everything else on the disk ──────────────────────────────────────────────

def _kind(relative: str) -> str | None:
    return next((kind for kind, patterns in _RUN_TIME.items()
                 if any(fnmatchcase(relative, pattern) for pattern in patterns)), None)


def _transcript(path: Path) -> bool:
    """Whether *path*, at the top of the profile, is a conversation: by what it holds, since a
    conversation may have any name."""
    from agents.core.session_files import is_session_stem, looks_like_session_snapshot

    stem = path.name.removesuffix(".lock").removesuffix(".jsonl").removesuffix(".json").removesuffix(".earlier")
    if stem == path.name or not is_session_stem(stem):
        return False
    return bool(_SESSION_STEM.match(stem)) or looks_like_session_snapshot(path.with_name(stem + ".json"))


def _label(relative: str) -> str:
    """The name as it may stand in a file that is given away and in a terminal."""
    if bundle.unportable_text(relative):
        return f"{relative.split('/')[0]}/… (its name holds an address or a key)" if "/" in relative else \
            "(its name holds an address or a key)"
    shown = "".join(ch if ch.isprintable() else "?" for ch in relative)
    return shown if len(shown) <= 160 else shown[:80] + "…" + shown[-79:]


def _count(root: Path, folder: Path, kinds: set[str]) -> str:
    """How many files *folder* holds. In one of :data:`_COUNTED` what a hub is known to write
    goes to *kinds* instead."""
    found = 0
    for at, _folders, files in os.walk(folder, onerror=_raise):
        for name in files:
            kind = _kind(Path(at, name).relative_to(root).as_posix()) if folder.name in _COUNTED else None
            if kind is None:
                found += 1
            else:
                kinds.add(kind)
        if found > _MAX_COUNTED:
            return f"more than {_MAX_COUNTED} files"
    return f"{found} file{'' if found == 1 else 's'}" if found else ""


def _raise(problem: OSError) -> None:
    raise problem


def _filled_tables(path: Path) -> dict[str, int] | None:
    """The tables of the database *path* that hold something, with their rows. None when it is
    no database."""
    with path.open("rb") as start:
        if start.read(16) != b"SQLite format 3\0":
            return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name")]
        rows = {}
        for name in names:
            quoted = name.replace('"', '""')
            rows[name] = conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]  # nosec B608 - a quoted name
    # H495: how far the hub has encrypted a file's earlier rows is a mark of its own.
    return {name: count for name, count in rows.items() if count and name != "sealed_so_far"}


def _empty_database(path: Path) -> bool:
    try:
        return _filled_tables(path) == {}
    except (OSError, sqlite3.Error):
        return False


def _name_tables(relative: str, tables: Mapping[str, int], kinds: set[str], out: Contents) -> None:
    for table, rows in tables.items():
        name = f"{relative}#{table}"
        if (kind := _kind(name)) is not None:
            kinds.add(kind)
        elif name in _OWNER_ROWS:
            one, several, why = _OWNER_ROWS[name]
            out.leave(f"{rows} {one if rows == 1 else several}", why)
        elif f"{relative.split('/')[-1]}#{table}" not in _READ_TABLES:
            out.leave(f"table {_label(table)} of {relative} ({rows} row{'' if rows == 1 else 's'})", UNKNOWN)


def name_owner_marks(root: Path, out: Contents) -> None:
    """Name what the owner set in a file that is otherwise the hub's own record or mark."""
    def set_in(*parts: str, under: str = "") -> Mapping[str, Any]:
        value: Any = _json_file(root.joinpath(*parts)) or {}
        value = value.get(under) if under else value
        return value if isinstance(value, dict) else {}

    for skill, row in sorted(set_in("learning", "skill_usage.json", under="skills").items()):
        if isinstance(row, dict) and row.get("pinned"):
            out.leave(f"pin of skill {_label(skill)}", "pin it again there")
    if captured := sorted(name for name, on in set_in("passive_capture.json", under="surfaces").items() if on):
        out.leave(f"passive capture of {_label(', '.join(captured))}", bundle.NEEDS_CONSENT)
    if set_in("kill_switch.json") or (root / "ESTOP").exists() or (root / "subagents" / "SPAWN_PAUSED").exists():
        out.leave("a stop or pause in force here", "holds only where it was set")


def name_the_rest(root: Path, read: set[Path], out: Contents) -> None:
    """Name each file and folder under *root* that is not in *read*, and each table that the
    export does not go through in the databases it reads and in those of :data:`_BY_TABLE`: what
    a hub is known to write by itself by its kind, what the owner made there by its number,
    every other one by its own name. An empty folder, table or database holds nothing."""
    from agents.core.local_profiles import _linked

    kinds: set[str] = set()
    deeper = {root / "personalities", root / "skins"}      # each file there has a name the owner gave it
    deeper |= {parent for path in read for parent in path.parents}
    deeper |= {root / parent for patterns in _RUN_TIME.values() for pattern in patterns
               for parent in Path(pattern).parents if parent.name not in _COUNTED}

    def visit(folder: Path) -> None:
        for path in sorted(folder.iterdir(), key=lambda entry: entry.name):
            relative = path.relative_to(root).as_posix()
            if path in read:
                _name_tables(relative, path.is_file() and _filled_tables(path) or {}, kinds, out)
                continue
            if _linked(path):
                out.leave(f"link {_label(relative)}", STAYS)
                continue
            if relative in _BY_TABLE and path.is_file():
                try:
                    tables = _filled_tables(path)
                except sqlite3.Error:                     # it stays anyway: no reason to stop the export
                    tables = None
                if tables is not None:
                    _name_tables(relative, tables, kinds, out)
                    continue
            kind = _kind(relative)
            if kind is None and folder == root and _transcript(path):
                kind = "its conversations and memory"
            if kind is not None:
                kinds.add(kind)
            elif path.is_dir():
                if path in deeper:
                    visit(path)
                elif count := _count(root, path, kinds):
                    out.leave(f"folder {_label(relative)} ({count})", STAYS)
            elif not _side_file(path) and not _empty_database(path):
                out.leave(f"file {_label(relative)}", STAYS)

    if root.is_dir():
        visit(root)
    for kind in _RUN_TIME:
        if kind in kinds:
            out.leave(kind, RECORDS)


def _side_file(path: Path) -> bool:
    """A database's own second file, or a lock that holds nothing: they say what the file they
    belong to says."""
    for ending in _SIDE_FILES:
        if path.name.endswith(ending) and path.with_name(path.name.removesuffix(ending)).exists():
            return True
    return path.name.endswith(".lock") and path.stat().st_size <= 1


def preference_rows(preferences: Mapping[str, Any]) -> list[str]:
    return [f"{key}: {str(value)[:80]}" for key, value in sorted(preferences.items())]


def committee_rows(committees: Mapping[str, Any]) -> list[str]:
    """Each committee with the models it asks: who imports it sees them first."""
    rows = []
    for name, row in sorted(committees.items()):
        row = row if isinstance(row, dict) else {}
        members = row.get("proposers") if isinstance(row.get("proposers"), list) else []
        rows.append(f"{name[:48]}: {', '.join(str(member)[:80] for member in members[:6])}"
                    f" → {str(row.get('aggregator'))[:80]}")
    return rows
