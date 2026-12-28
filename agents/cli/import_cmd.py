"""`nerva import` — H012 CLI tree verb for governed migration & post-migration cleanup."""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
from pathlib import Path
from typing import Any

from agents.core.env_alias import normalized
from agents.core.paths import data_root
from agents.core.skills.importer import (
    CODEX_MIGRATION_MAPPING,
    MIGRATION_SOURCES,
    DetectedSource,
    detect_sources,
    install_root,
    linked_reason,
    linked_sources,
    rescan_imported,
)

NOTHING_FOUND = "no Hermes / OpenClaw / Claude Code / Codex install detected"
_SECTIONS = ("skills", "persona", "memory", "tokens", "mcp", "schedules")
_DEFAULT_ONLY = "skills,persona,memory"          # the others are brought over only when --only names them
_ONLY_HELP = (f"comma list: {','.join(_SECTIONS)} (default {_DEFAULT_ONLY}: tokens, MCP servers and schedules are "
              "brought over only when named; the last two switched off and with the hub stopped, schedules only from "
              "Hermes)")


def _load_import_module():
    # This is the bundled migration command, never a discovered extension.
    from scripts import nerva_import

    return nerva_import


def _data_root_for(ctx) -> Path:
    """The selected profile's own folder, as the command's environment names it."""
    return data_root(normalized(ctx.environ))


def register_parser(verbs):
    imp = verbs.add_parser(
        "import",
        help="migrate skills, persona, memory and, when named, tokens, MCP servers and schedules from Hermes, "
             "OpenClaw, Claude Code or Codex (offline)",
    )
    ops = imp.add_subparsers(dest="operation", required=True)

    sources_p = ops.add_parser(
        "sources",
        help="detect local Hermes / OpenClaw / Claude Code / Codex installs and show mappings",
    )
    sources_p.add_argument("--home", default=None, help="home directory holding the installs (default ~)")
    sources_p.add_argument("--json", action="store_true")

    preview = ops.add_parser("preview-hermes", help="count items and skill conflicts in an offline Hermes copy")
    preview.add_argument("--source-root", required=True, type=Path, help="absolute Hermes profile directory")
    preview.add_argument("--destination-root", required=True, type=Path, help="absolute Nerva data directory")
    preview.add_argument("--json", action="store_true")

    transfer = ops.add_parser("transfer-hermes", help="review, import, recover receipts or undo selected text conversations from an offline Hermes copy")
    transfer.add_argument("action", choices=("review", "apply", "receipts", "repair-project", "undo"))
    transfer.add_argument("--source-root", type=Path, help="absolute offline Hermes profile directory")
    transfer.add_argument("--destination-root", required=True, type=Path, help="absolute selected Nerva profile data directory")
    transfer.add_argument("--session", action="append", default=[], help="Hermes ID to review/apply/repair, or imported Nerva ID to undo")
    transfer.add_argument("--page", type=int, default=1, help="recent-first review or receipt page (50 chats per page; default 1)")
    transfer.add_argument("--confirm", help="review SHA-256 for apply or repair; imported content SHA-256 for undo")
    transfer.add_argument("--with-projects", action="store_true",
                          help="include Workshop choices in review or flag missing boards in receipts")
    transfer.add_argument("--project", help="choose this reviewed destination Workshop project ID")
    transfer.add_argument("--detach", action="store_true", help="remove a missing board link during confirmed repair")
    transfer.add_argument("--json", action="store_true")

    plan_p = ops.add_parser("plan", help="dry-run migration plan (writes nothing)")
    plan_p.add_argument("--from", dest="source", default="all", choices=(*MIGRATION_SOURCES, "all"))
    plan_p.add_argument("--home", default=None, help="home directory holding the installs (default ~)")
    plan_p.add_argument("--only", default=_DEFAULT_ONLY, help=_ONLY_HELP)
    plan_p.add_argument("--skills-dir", default=None)
    plan_p.add_argument("--overwrite-tokens", action="store_true", help="plan an apply with the same option")
    plan_p.add_argument("--json", action="store_true")

    apply_p = ops.add_parser("apply", help="apply governed migration (quarantined skills, queued memory)")
    apply_p.add_argument("--from", dest="source", default="all", choices=(*MIGRATION_SOURCES, "all"))
    apply_p.add_argument("--home", default=None, help="home directory holding the installs (default ~)")
    apply_p.add_argument("--only", default=_DEFAULT_ONLY, help=_ONLY_HELP)
    apply_p.add_argument("--skills-dir", default=None)
    apply_p.add_argument("--overwrite-tokens", action="store_true")
    apply_p.add_argument("--update", action="store_true", help="re-import changed skills into quarantine")
    apply_p.add_argument("--json", action="store_true")

    cleanup_p = ops.add_parser(
        "cleanup",
        help="post-migration source cleanup (`claw cleanup` analogue, dry-run first by default)",
    )
    cleanup_p.add_argument("--from", dest="source", default="all", choices=(*MIGRATION_SOURCES, "all"))
    cleanup_p.add_argument("--home", default=None, help="home directory holding the installs (default ~)")
    cleanup_p.add_argument("--archive-dir", default=None, help="backup directory before removing source files")
    cleanup_p.add_argument("--apply", action="store_true", help="execute archive & removal (default: dry-run)")
    cleanup_p.add_argument(
        "--confirm", "--yes", dest="confirm", action="store_true",
        help="confirm source file removal after archiving",
    )
    cleanup_p.add_argument("--json", action="store_true")

    return imp


async def _run_migration(ns: argparse.Namespace, ctx, *, apply: bool) -> int:
    ni = _load_import_module()
    sections = tuple(s.strip() for s in ns.only.split(",") if s.strip())
    unknown = set(sections) - set(_SECTIONS)
    if unknown:
        ctx.err.write(f"unknown sections: {', '.join(sorted(unknown))}\n")
        return 2
    if getattr(ns, "overwrite_tokens", False) and (refused := ni.overwrite_needs_tokens(sections)):
        ctx.err.write(refused + "\n")
        return 2

    data_root = _data_root_for(ctx)
    try:
        with ni.import_inactive.exclusive(data_root, sections if apply else ()):
            return await _migrate(ns, ctx, ni, sections, data_root, apply=apply)
    except ni.import_inactive.Refused as exc:
        ctx.err.write(f"import refused: {exc}\n")
        return 1


def _say_linked(ctx, home: Path | None, source: str = "all") -> bool:
    """Name each install that is a link and so is not read, on stderr: ``--json`` stays data."""
    linked = linked_sources(home, None if source == "all" else source)
    for _source, root, target in linked:
        ctx.err.write(f"not read: {linked_reason(root, target, command=True)}\n")
    return bool(linked)


async def _migrate(ns: argparse.Namespace, ctx, ni, sections: tuple[str, ...], data_root: Path, *, apply: bool) -> int:
    home = Path(ns.home) if ns.home else None
    detected = detect_sources(home, None if ns.source == "all" else ns.source)
    skills_dir = Path(ns.skills_dir) if ns.skills_dir else (data_root / "skills")
    if "skills" in sections:
        in_scope = MIGRATION_SOURCES if ns.source == "all" else (ns.source,)
        present = {item.source for item in detected}
        for name in in_scope:
            if name not in present and rescan_imported(skills_dir, name, home=home):
                detected.append(DetectedSource(source=name, root=install_root(name, home)))
    linked = _say_linked(ctx, home, ns.source)
    if not detected:
        ctx.err.write(NOTHING_FOUND + (" that can be read\n" if linked else "\n"))
        return 2

    secret_store = None
    pending_store = None
    revoker = None
    if "memory" in sections:
        pending_store = (ni.PendingMemoryStore if apply else ni.ImportedMemoryView)(data_root / "imports" / "imports.db")
    if "tokens" in sections:
        from agents.core.secrets import SecretStore

        stored = data_root / "security" / "secrets.enc"     # the one the hub reads
        if apply or stored.exists():                        # a store that is opened is also made, and a plan makes nothing
            secret_store = SecretStore(path=stored)
    if apply and getattr(ns, "update", False) and "skills" in sections:
        revoker = ni._approval_revoker()

    reports: list[dict[str, Any]] = []
    for src in detected:
        runner = ni.ImportRunner(
            src,
            authorizer=ni.kernel_import_authorizer(kill_switch_path=data_root / "kill_switch.json"),
            secret_store=secret_store,
            skills_dir=skills_dir,
            pending_store=pending_store,
            preview_dir=(data_root / "imports") if apply else None,
            sections=sections,
            overwrite_tokens=bool(getattr(ns, "overwrite_tokens", False)),
            update_skills=bool(getattr(ns, "update", False)),
            skill_backup_dir=(data_root / "imports" / "skill_backups") if apply else None,
            approval_revoker=revoker,
            data_root=data_root,
        )
        reports.append(await (runner.apply() if apply else runner.plan()))

    code = 1 if ni.import_inactive.failed(reports) else 0
    if getattr(ns, "json", False):
        ctx.dump(reports)
        return code
    for report in reports:
        mode = "APPLIED" if apply else "DRY RUN"
        ctx.say(f"→ {report['source']['source']} at {report['source']['root']} [{mode}]")
        ctx.say(f"  into {report['destination']}")
        for section in sections:
            ctx.say(ni._summary_line(section, report["sections"].get(section)))
        updated = apply and bool(getattr(ns, "update", False))
        for line in ni._skill_notes(report["sections"].get("skills"), applied_update=updated,
                                    again="`nerva import apply --update`"):
            ctx.say(line)
    for line in (*ni.memory_lines(reports), *ni.import_inactive.report_lines(reports)):
        ctx.say(line)
    for line in filter(None, (ni.tokens_left_line(reports), ni.import_inactive.left_line(reports))):
        ctx.say(line)
    if not apply:
        ctx.say("  (nothing written — run `nerva import apply` to execute)")
    return code


def run(ns: argparse.Namespace, ctx) -> int:
    op = ns.operation

    if op == "transfer-hermes":
        from agents.core.paths import data_root
        from scripts import hermes_transfer

        try:
            from scripts.nerva_import import _preview_root

            destination = _preview_root(ns.destination_root)
            if destination != data_root(ctx.environ).absolute():
                raise ValueError("destination must be the selected Nerva profile data root")
            if ns.with_projects and ns.action not in {"review", "receipts"}:
                raise ValueError("--with-projects is only for review or receipts")
            if ns.project is not None and ns.action not in {"apply", "repair-project"}:
                raise ValueError("--project is only for apply or repair-project")
            if ns.detach and ns.action != "repair-project":
                raise ValueError("--detach is only for repair-project")
            if ns.action == "review":
                if ns.source_root is None or ns.confirm:
                    raise ValueError("review needs --source-root and --destination-root without --confirm")
                report = hermes_transfer.review(ns.source_root, destination, page=ns.page,
                                                external_ids=ns.session, with_projects=ns.with_projects)
            elif ns.action == "receipts":
                if ns.source_root is not None or ns.session or ns.confirm:
                    raise ValueError("receipts needs only the destination and an optional page")
                report = hermes_transfer.receipts(destination, page=ns.page, with_projects=ns.with_projects)
            elif ns.action == "repair-project":
                if ns.source_root is not None or len(ns.session) != 1 or ns.page != 1:
                    raise ValueError("repair-project needs one original Hermes --session and no source or page")
                report = hermes_transfer.repair_project(destination, ns.session[0], ns.confirm,
                                                        project_id=ns.project, detach=ns.detach)
            elif ns.action == "apply":
                if ns.source_root is None or not ns.session or not ns.confirm:
                    raise ValueError("apply needs --source-root, --session and the review --confirm value")
                report = hermes_transfer.apply(ns.source_root, destination, ns.session, ns.confirm,
                                               page=ns.page, project_id=ns.project)
            else:
                if ns.source_root is not None or len(ns.session) != 1 or not ns.confirm or ns.page != 1:
                    raise ValueError("undo needs one imported --session and its content SHA-256 as --confirm")
                report = hermes_transfer.undo(destination, ns.session[0], ns.confirm)
        except (ValueError, OSError) as exc:
            ctx.err.write(f"Hermes transfer refused: {exc}\n")
            return 2
        if ns.json:
            ctx.dump(report)
        elif ns.action == "review":
            ctx.say(f"Showing {report['shown']} of {report['total_sessions']} conversations"
                    + (f" (page {report['page']} of {report['total_pages']})" if report['page'] else " (selected IDs)"))
            ctx.say("  " + "  ".join(f"{name}={count}" for name, count in report["counts"].items()))
            ctx.say(f"Review SHA-256: {report['review_sha256']}")
            if "projects" in report:
                ctx.say("The hash above keeps chats outside a project. To file them, use one option below.")
                for project in report["projects"]:
                    ctx.say(f"  {project['title']}  --project={project['id']} --confirm {project['review_sha256']}")
            for item in report["sessions"]:
                ctx.say(f"{item.get('id', '?')}  {item['status']}  "
                        f"text={item.get('text_turns', 0)}  omitted={item.get('omitted_rows', 0)}"
                        f"  stripped_tool_rows={item.get('rows_with_tool_metadata_removed', 0)}"
                        + (f"  {item['parts']} separate chats ({item['imported_parts']} already imported)"
                           if item.get("parts", 0) > 1 else "")
                        + (f"  {item['conflict']}" if item.get("conflict") else "")
                        + (f"  existing project={item['existing_project_id'] or 'none'}"
                           if "existing_project_id" in item and item.get("conflict") != "project_conflict" else "")
                        + (f"  title={item['title']}" if item.get('title') else "")
                        + (f"  reason={item['reason']}" if item.get('reason') else ""))
            if report["truncated"]:
                ctx.say("Use --page N for older conversations, or --session ID to review exact choices.")
        elif ns.action == "receipts":
            ctx.say(f"Hermes receipts, page {report['page']}. Undo checks for edits separately.")
            for item in report["sessions"]:
                part = f" (part {item['part']}/{item['parts']})" if "part" in item else ""
                project = f"  project={item['project_id']}" if item.get("project_id") else ""
                if item.get("project_missing"):
                    project += " (missing, review with repair-project --session=" + item["external_id"] + ")"
                ctx.say(f"{item['external_id']}{part}  {item['session_id']}  {item['content_sha256']}{project}")
            if report["truncated"]:
                ctx.say("Use --page N for older receipts.")
        elif ns.action == "apply":
            for item in report["sessions"]:
                part = f" (part {item['part']}/{item['parts']})" if "part" in item else ""
                ctx.say(f"Imported {item['external_id']}{part} as {item['session_id']} "
                        f"(content SHA-256 {item['content_sha256']})"
                        + (f"  project={item['project_id']}" if item.get("project_id") else ""))
        elif ns.action == "repair-project":
            ctx.say(f"Hermes conversation {report['external_id']}")
            for sid in report["session_ids"] + report["continuation_ids"]:
                ctx.say(f"  {sid}")
            if report["mode"] == "repair_review":
                ctx.say(f"Missing project {report['missing_project_id']}. No changes made.")
                ctx.say("To update every session above, repeat the command with one choice:")
                ctx.say(f"  --detach --confirm {report['review_sha256']}")
                for project in report["projects"]:
                    ctx.say(f"  {project['title']}  --project={project['id']} --confirm {project['review_sha256']}")
            else:
                ctx.say("Updated project: " + (report["project_id"] or "none"))
        else:
            ctx.say("Removed untouched import." if report["undone"] else "Import already absent.")
        return 0

    if op == "preview-hermes":
        ni = _load_import_module()
        try:
            report = ni.preview_hermes(ns.source_root, ns.destination_root)
        except ValueError as exc:
            ctx.err.write(f"preview refused: {exc}\n")
            return 2
        if ns.json:
            ctx.dump(report)
        else:
            ctx.say(ni.format_hermes_preview(report))
        return 0

    if op == "sources":
        home = Path(ns.home) if ns.home else None
        detected = detect_sources(home)
        payload = {
            "supported_sources": list(MIGRATION_SOURCES),
            "codex_mapping": CODEX_MIGRATION_MAPPING,
            "detected": [d.as_dict() for d in detected],
            "not_read": [{"source": source, "root": str(root), "reason": linked_reason(root, target, command=True)}
                         for source, root, target in linked_sources(home)],
        }
        if getattr(ns, "json", False):
            ctx.dump(payload)
            return 0
        ctx.say(f"Supported migration sources: {', '.join(MIGRATION_SOURCES)}")
        _say_linked(ctx, home)
        if not detected:
            ctx.say("Detected installs: none" + (" that can be read" if payload["not_read"] else ""))
            return 0
        for item in detected:
            ctx.say(
                f"- {item.source} ({item.root}): "
                f"{len(item.skill_dirs)} skills, {len(item.persona_files)} persona, "
                f"{len(item.memory_files)} memory, {len(item.token_files)} token files"
            )
        return 0

    if op in ("plan", "apply"):
        coro = _run_migration(ns, ctx, apply=(op == "apply"))
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    if op == "cleanup":
        ni = _load_import_module()
        home = Path(ns.home) if ns.home else None
        detected = detect_sources(home, None if ns.source == "all" else ns.source)
        linked = _say_linked(ctx, home, ns.source)
        if not detected:
            ctx.err.write(NOTHING_FOUND + (" that can be read\n" if linked else "\n"))
            return 2
        dry = not bool(ns.apply)
        confirmed = bool(ns.confirm)
        data_root = _data_root_for(ctx)
        archive_dir = Path(ns.archive_dir) if ns.archive_dir else (data_root / "imports" / "cleanup_backups")
        reports = [
            ni.cleanup_source(src, dry_run=dry, confirm=confirmed, archive_dir=archive_dir)
            for src in detected
        ]
        if not dry and not confirmed:
            if getattr(ns, "json", False):
                ctx.dump(reports)
            else:
                ctx.err.write(
                    "cleanup with --apply requires --confirm / --yes (run without --apply first to preview)\n"
                )
            return 2
        if getattr(ns, "json", False):
            ctx.dump(reports)
            return 0 if all(rep["ok"] for rep in reports) else 1
        for rep in reports:
            mode = rep.get("reason") or ("DRY RUN" if rep["dry_run"] else "CLEANED UP")
            ctx.say(f"→ {rep['source']} at {rep['root']} [{mode}]")
            for item in rep["items"]:
                ctx.say(f"  {item['section']:8s} {item['status']}  {item['path']}")
            if rep.get("archive_dir"):
                ctx.say(f"  archived backup: {rep['archive_dir']}")
        if dry:
            if line := ni.cleanup_token_line(reports):
                ctx.say(line)
            ctx.say("  (dry-run only — re-run with `--apply --confirm` to archive & remove)")
        return 0 if all(rep["ok"] for rep in reports) else 1

    raise argparse.ArgumentTypeError("unknown import operation")
