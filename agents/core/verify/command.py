"""``/verify`` — the owner's project-verification command (Hermes ``hermes verify``).

    /verify [status] [path]        the project, its verify commands, recipe and evidence
    /verify detect [path]          static detection only (Hermes --detect-only)
    /verify save [path]            write the recipe to <project>/.hermes/environment.json (Hermes --save)
    /verify run [phases] [path]    build and test (or: bootstrap, build, test, all) through terminal_run
    /verify start [path]           start the app in the background and wait until its port answers
    /verify stop [path]            end the app this project has running, with all it started
    /verify ledger                 recent evidence and the ledger's hash-chain check
    /verify on-stop failed|on|off  hold an answer over a check that failed (default), or also
                                   when none passed since the edit (on), or never (off)
    /verify coding auto|on|off     the coding posture (brief + workspace snapshot)

The project is the one *path* is in, else the conversation's working folder (the default
project folder ``llm.project_dir`` or the first file root). Only paths inside the owner's
file roots. Owner only. ``save``, ``run`` and ``start`` change or execute something, so they are
refused in plan mode and under the e-stop; ``run`` and ``start`` queue approval cards like any command.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from agents.core import owner_clock
from agents.core.commands import note_outside_words

logger = logging.getLogger("jarvis.verify.command")

USAGE = ("Usage: /verify [status|detect|save|run [bootstrap|build|test|all]|start|stop|ledger] [path] · "
         "/verify on-stop failed|on|off · /verify coding auto|on|off")
_PHASE_WORDS = {"bootstrap": ("bootstrap",), "build": ("build",), "test": ("test",),
                "all": ("bootstrap", "build", "test")}


def _who(ctx: Any) -> str:
    return f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"


def _workdir(ctx: Any, scope) -> Path:
    from agents.core import project_context

    getter = getattr(ctx.orch, "get_setting", None)
    configured = getter("llm.project_dir", "") if callable(getter) else ""
    return project_context.start_dir(scope, configured)


def _project(ctx: Any, path: str | None):
    from .project import detect_facts, file_scope, workspace_root

    scope = file_scope()
    start = path if path else str(_workdir(ctx, scope))
    found = workspace_root(start, scope)
    if found is None:
        return None, None
    root, git = found
    return root, detect_facts(root, git=git)


def _shown(text: object, cap: int = 120) -> str:
    """A project string (a committed manifest is the project's text) as one plain line."""
    from .workspace import safe_text

    note_outside_words()               # H443: someone else may have written it
    return safe_text(text, cap) or "(withheld: not a plain one-line string)"


def _recipe_lines(recipe, source: str) -> list[str]:
    if recipe is None:
        return ["Recipe: none detected"]
    lines = [f"Recipe ({source}): {_shown(recipe.name, 60)} [{_shown(recipe.kind, 30)}]"]
    for phase in ("bootstrap", "build", "test"):
        commands = getattr(recipe, phase) or []
        if commands:
            lines.append(f"- {phase}: " + "; ".join(repr(_shown(c)) for c in commands))
    if recipe.start:
        port = f" (port {recipe.port})" if recipe.port else ""
        lines.append(f"- start: {_shown(recipe.start)!r}{port} — /verify start asks to run it in the background")
    return lines


def _status_text(root: Path, facts, recipe, source: str) -> str:
    from . import config, evidence
    from .stop import ended

    lines = [f"Project: {root}" + (" (git)" if facts.git else "")]
    if facts.manifests:
        lines.append("Manifests: " + ", ".join(facts.manifests))
    if facts.verify_commands:
        note_outside_words()           # H443: named by the project's files
    lines.append("Verify commands: " + ("; ".join(f"`{c}`" for c in facts.verify_commands) or "none detected"))
    lines.extend(_recipe_lines(recipe, source))
    state = evidence.status(str(root))
    last = state.get("evidence") or {}
    summary = state["status"]
    if last:
        note_outside_words()           # H443: a command that ran there, whoever wrote it
        when = owner_clock.shown(last["created_at"])
        summary += f" — last `{last['canonical']}` {last['status']} ({ended(last)}, {when})"
    lines.append(f"Evidence: {summary}")
    settings = config.load()
    lines.append(f"Verify-on-stop: {settings['verify_on_stop']} · coding posture: {settings['coding_context']}")
    return "\n".join(lines)


def _ledger_text(ctx: Any) -> str:
    from . import evidence

    audit = getattr(ctx.orch, "intent_log", None)
    rows = evidence.recent(limit=10)
    check = evidence.verify_chain(audit)
    lines = [f"Evidence ledger: {check['n']} row(s); chain {'intact' if check['ok'] else 'BROKEN at row ' + str(check['bad_id']) + ' (' + check['reason'] + ')'}"]
    if rows:
        note_outside_words()           # H443: commands and folders of the projects
    for row in rows:
        when = owner_clock.shown(row["created_at"])
        anchored = "anchored" if row["audit_hash"] else "not anchored"
        lines.append(f"- #{row['id']} {when} {row['status']} {row['kind']}/{row['scope']} `{row['canonical']}` "
                     f"in {row['root']} ({anchored})")
    return "\n".join(lines)


def _asked_place(ctx: Any, path: str | None) -> Path | None:
    """Where *path* points, or the working folder, inside the file roots; it need not exist any more."""
    from agents.core.file_tools import FileScopeError

    from .project import file_scope

    scope = file_scope()
    try:
        return scope.resolve(path) if path else _workdir(ctx, scope)
    except (FileScopeError, OSError):
        return None


async def _background(ctx: Any) -> list[dict]:
    held = getattr(ctx.orch, "processes", None)
    return await asyncio.to_thread(held.list, running=True) if held is not None else []


async def _running(ctx: Any, root: Path | None, place: Path | None) -> list[dict]:
    """The app of this project as it runs in the background now, newest first. It is known by the project it
    was started for: the files that named its command, or made its folder a project, may have changed since."""
    def its(project: Path) -> bool:
        if root is None or root in project.parents:
            return place is not None and (place == project or project in place.parents)
        return project == root

    return [row for row in await _background(ctx) if row["project"] and its(Path(row["project"]))]


async def _waiting(ctx: Any, root: Path) -> tuple[int, dict, str] | None:
    """The start of this project's app that was asked for and did not run yet: its task, what it asks for, and how it is."""
    from agents.core.autonomy.queue import TERMINAL, TaskStatus

    held, queue = getattr(ctx.orch, "processes", None), getattr(ctx.orch, "autonomy_queue", None)
    if held is None or queue is None:
        return None

    def look() -> tuple[int, dict, str] | None:
        for row in held.asked():
            task = queue.get(row["task_id"]) if row["project"] == str(root) else None
            if task is not None and task.kind == "toolrpc.terminal_run" and TaskStatus(task.status) not in TERMINAL:
                how = "is approved and about to start" if task.status in ("approved", "running") else "waits for your approval"
                return task.id, dict(task.payload.get("args") or {}), f"{how} (task {task.id})"
        return None

    return await asyncio.to_thread(look)


def _lines(rows: list[dict]) -> list[str]:
    from agents.core.process_commands import line

    return [line(row) for row in rows]


def _runs(rows: list[dict]) -> str:
    return "\n".join([*_lines(rows), "/verify stop ends it; /processes show <id> reads its output."])


def _changed(args: dict, recipe) -> str:
    """What the recipe says now that the start which waits, with *args*, does not do. ``""``: nothing."""
    if recipe is None or not recipe.start:
        return "The start command of the project is not known now"
    if recipe.start != args.get("command"):
        return f"The start command of the project is {_shown(recipe.start)!r} now"
    asked = args.get("ready_port"), args.get("ready_path") or "/"
    if asked[0] == recipe.port and (not recipe.port or asked[1] == (recipe.readiness_path or "/")):
        return ""
    before = f"on port {asked[0]} at {_shown(asked[1])}" if asked[0] else "on no port"
    now = f"names port {recipe.port} and {_shown(recipe.readiness_path or '/')}" if recipe.port else "names no port"
    return f"That start is asked {before} whether it is ready, and the recipe {now}"


async def _start(ctx: Any, root: Path, recipe, session: str | None, place: Path | None) -> str:
    from .runner import boot

    held = getattr(ctx.orch, "processes", None)
    if held is None:
        return "Background programs are not available on this hub."
    async with held.asking:                      # two /verify start at once ask for one card
        if running := await _running(ctx, root, place):
            return _runs(running)
        if waits := await _waiting(ctx, root):
            task, args, how = waits
            said = f"/verify start in {root}: waiting. {_shown(args.get('command'))!r} {how}; it was asked for before."
            changed = _changed(args, recipe) if how.startswith("waits") else ""
            return said + (f"\n{changed}: to ask for that, reject task {task} and use /verify start again." if changed else "")
        answer = await boot(getattr(ctx.orch, "tool_rpc", None), root=root, recipe=recipe, session=session)
    if recipe is not None and recipe.start:
        note_outside_words()                     # H443: the reason quotes the project's command
    said = f"/verify start in {root}: {answer['status']}. {answer['reason'][:1].upper()}{answer['reason'][1:]}."
    if answer["status"] == "waiting":
        said += (f" The ledger gets a row when port {recipe.port} answers, or when the app ends before it does."
                 if recipe.port else " The recipe names no port, so nothing tells when it is ready: write `port` in "
                                     ".hermes/environment.json (/verify save creates it) before you start it.")
    return said


async def _stop(ctx: Any, root: Path, place: Path | None) -> str:
    running = await _running(ctx, root, place)
    if running:
        ended = [await ctx.orch.processes.stop(row["id"], by="owner") for row in running]
        return "\n".join(f"{row['id']}: {row['said']}" for row in ended)
    said = [f"No app of {root} runs in the background."]
    if waits := await _waiting(ctx, root):
        said.append(f"A start of it {waits[2]}, so it can still start.")
    others = [row for row in await _background(ctx) if root in (cwd := Path(row["cwd"]), *cwd.parents)]
    if others:
        said += ["These run in its folder and were not started as its app; /processes stop <id> ends one:", *_lines(others)]
    return "\n".join(said)


def _blocked(session: str | None) -> str:
    from .runner import preflight

    return preflight(session)


async def verify_command(ctx: Any) -> str:
    from . import config
    from .project import detect_recipe, load_recipe, save_recipe

    if not ctx.principal.admin:
        return "Only the owner can use /verify; nothing changed."
    words = (ctx.args or "").split()
    action = words[0].lower() if words else "status"
    rest = words[1:] if words else []
    session = getattr(ctx.orch, "session_id", None)
    audit = getattr(ctx.orch, "intent_log", None)

    if action in {"on-stop", "onstop", "coding"}:
        key = "verify_on_stop" if action != "coding" else "coding_context"
        if len(rest) != 1 or config.normalize(key, rest[0]) is None:
            return USAGE
        value = config.normalize(key, rest[0])
        from agents.core.managed_scope import ManagedRefused

        try:
            await asyncio.to_thread(config.save, key, value, by=_who(ctx), audit=audit)
        except ManagedRefused as exc:
            return f"Nothing changed: {exc}."
        label = "Verify-on-stop" if key == "verify_on_stop" else "Coding posture"
        return f"{label} is now {value}."
    if action == "ledger":
        return await asyncio.to_thread(_ledger_text, ctx)
    if action not in {"status", "detect", "save", "run", "start", "stop"}:
        # "/verify <path>" reads as status of that path.
        rest, action = words, "status"

    phases: tuple[str, ...] = ()
    paths: list[str] = []
    for word in rest:
        if action == "run" and word.lower() in _PHASE_WORDS:
            phases += _PHASE_WORDS[word.lower()]
        else:
            paths.append(word)
    if len(paths) > 1:
        return USAGE
    root, facts = await asyncio.to_thread(_project, ctx, paths[0] if paths else None)
    place, running = None, []
    if action in {"status", "start", "stop"}:
        place = await asyncio.to_thread(_asked_place, ctx, paths[0] if paths else None)
        running = await _running(ctx, root, place)
    if root is None and running:                 # its files are gone, and it still runs
        if action == "stop":
            return await _stop(ctx, Path(running[0]["project"]), place)
        return _runs(running) if action == "start" else "\n".join(f"Running: {line}" for line in _lines(running))
    if root is None:
        return ("No project found there: a project is a git repository or a folder with a manifest "
                "(package.json, pyproject.toml, go.mod …) inside your file roots.")

    if action == "status":
        recipe, source = await asyncio.to_thread(load_recipe, root)
        text = await asyncio.to_thread(_status_text, root, facts, recipe, source)
        waits = None if running else await _waiting(ctx, root)
        return "\n".join([text, *(f"Running: {line}" for line in _lines(running)),
                          *([f"Waiting: {_shown(waits[1].get('command'))!r} {waits[2]}"] if waits else [])])
    if action == "start":
        recipe, _source = await asyncio.to_thread(load_recipe, root)
        return await _start(ctx, root, recipe, session, place)
    if action == "stop":
        return await _stop(ctx, root, place)
    if action == "detect":
        recipe = await asyncio.to_thread(detect_recipe, root)
        note_outside_words()           # H443: what the project's files say of themselves
        payload = {"root": str(root), "facts": facts.to_dict(), "recipe": recipe.to_dict() if recipe else None}
        return "\n".join([*_recipe_lines(recipe, "detected"), "", json.dumps(payload, indent=2)])
    if action == "save":
        blocked = _blocked(session)
        if blocked:
            return f"Nothing saved: {blocked}."
        recipe, source = await asyncio.to_thread(load_recipe, root)
        if recipe is None:
            return "Nothing saved: no recipe was detected for this project."
        try:
            written = await asyncio.to_thread(save_recipe, root, recipe)
        except (OSError, PermissionError) as exc:
            return f"Nothing saved: {type(exc).__name__}."
        if audit is not None:
            try:
                audit.record(actor=_who(ctx)[:120], action="verify.manifest_saved",
                             why=f"{root}", metadata={"root": str(root), "path": str(written), "from": source})
            except Exception:  # noqa: BLE001
                logger.debug("verify manifest audit failed", exc_info=True)
        return f"Saved the recipe to {written}. Edit it to change what /verify runs; it wins over detection."

    # run
    from .runner import DEFAULT_PHASES, run

    recipe, source = await asyncio.to_thread(load_recipe, root)
    report = await run(getattr(ctx.orch, "tool_rpc", None), root=root, recipe=recipe, session=session,
                       phases=phases or DEFAULT_PHASES)
    lines = [f"/verify run in {root} ({source} recipe): {report.status}"]
    if report.steps:
        note_outside_words()           # H443: the project's commands, and how they ended
    for step in report.steps:
        extra = f" exit {step['exit_code']}" if "exit_code" in step else ""
        task = f" (task {step['task_id']})" if step.get("task_id") else ""
        lines.append(f"- {step['phase']}: `{step['command']}` {step.get('result', '')}{extra}{task}")
    if report.reason:
        lines.append(report.reason)
    if report.status == "passed":
        lines.append("Each passing command is in the evidence ledger (/verify ledger).")
    return "\n".join(lines)


__all__ = ["USAGE", "verify_command"]
