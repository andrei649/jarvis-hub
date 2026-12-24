"""``nerva profile export NAME --share`` and ``nerva profile import FILE`` for such a file
(H641): one file out, one new profile in. The import shows what it would do and stops; it
writes only for the digest it showed. Without ``--share`` the same verbs move an encrypted
archive of the whole profile (``agents.core.profile_lifecycle``)."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from agents.core.archive_safe import ArchiveRejected, ZipMemberReader
from agents.core.env_config import other_spelling
from agents.core.local_profiles import ProfileError
from agents.core.paths import PROFILE_ENV, profile_retired
from agents.core.profile_bundle import LIMITS, MAX_BUNDLE_BYTES, SUFFIX, BundleError, digest_mark
from agents.core.profile_lifecycle import ProfileFailed


def wanted(ns: argparse.Namespace) -> bool:
    """Whether this export or import is about a shared profile file, not an archive."""
    if ns.action == "export":
        return bool(ns.share)
    if ns.digest is not None or ns.archive.name.endswith(SUFFIX):
        return True
    try:
        with ZipMemberReader(ns.archive, limits=LIMITS) as archive:
            return archive.has("manifest.json") and archive.has("profile.json")
    except (OSError, ArchiveRejected):
        return False


def _read(path: Path) -> bytes:
    with path.open("rb") as source:
        return source.read(MAX_BUNDLE_BYTES + 1)


def _plain(value: Any, limit: int = 300) -> str:
    """One line of printable text: what a bundle says cannot move the terminal."""
    text = " ".join(str(value).split())
    return "".join(ch if ch.isprintable() else "?" for ch in text)[:limit]


def _rows(ctx: Any, title: str, rows: list[str]) -> None:
    if rows:
        ctx.say(f"{title}:")
        for row in rows:
            ctx.say(f"  {_plain(row)}")


def _holds(ctx: Any, holds: dict[str, Any]) -> None:
    for key in ("settings", "preferences", "committees", "agents", "personas", "skills", "jobs", "projects", "boards", "denials"):
        if holds[key]:
            ctx.say(f"  {key}: {_plain(', '.join(holds[key]))}")


def _reasons(rows: list[dict[str, Any]]) -> list[str]:
    return [f"{row['item']}: {row['reason']}" + (f" (was {row['value']})" if "value" in row else "") for row in rows]


def _export(ns: argparse.Namespace, ctx: Any) -> int:
    from agents.core.profile_bundle_export import export_profile
    from agents.core.profile_lifecycle import _existing, _record

    if ns.name != "default":
        retired = profile_retired(_existing(ctx.environ, ns.name))
        if retired:
            raise ProfileFailed(retired)
    if not ns.to.is_dir():
        raise BundleError("no_folder", f"{ns.to} is not an existing folder")
    other = other_spelling(PROFILE_ENV)
    done = export_profile({**{key: value for key, value in ctx.environ.items() if key != other}, PROFILE_ENV: ns.name})
    data, target = done.pop("data"), ns.to / done["filename"]
    with target.open("xb") as out:                       # never over a file that is there
        out.write(data)
    try:
        _record(ctx.environ, "profile_shared",
                f"profile {done['name']}: written to a file to share ({digest_mark(done['digest'])})")
    except ProfileFailed:                                # no file leaves without its row in the audit log
        target.unlink()
        raise
    if ns.json:
        ctx.dump({**done, "file": str(target)})
        return 0
    ctx.say(f"profile {done['name']} written to {target}  ({done['digest']})")
    _holds(ctx, done["holds"])
    _rows(ctx, "stayed here", _reasons(done["left_out"]))
    return 0


def _preview(ns: argparse.Namespace, ctx: Any, data: bytes) -> int:
    from agents.core.profile_bundle_import import preview

    shown = preview(ctx.environ, data, ns.name)
    if ns.json:
        ctx.dump(shown)
        return 0
    ctx.say(f"new profile: {shown['name']}  ({shown['digest']})")
    _holds(ctx, shown["holds"])
    _rows(ctx, "settings that change from the shipped values",
          [f"{row['setting']} = {row['to']}" for row in shown["settings"]])
    for persona in shown["personas"]:
        ctx.say(f"persona {_plain(persona['agent'])}:")
        for line in persona["text"].splitlines()[:400]:
            ctx.say(f"  | {_plain(line, 500)}")
    _rows(ctx, "warnings", shown["warnings"])
    _rows(ctx, "not applied", _reasons(shown["not_applied"]))
    _rows(ctx, "stayed in the profile it came from (set up yourself what you need of it)", _reasons(shown["left_out"]))
    _rows(ctx, f"profile {shown['name']} exists already. In both",
          [f"{row['kind']} {row['item']}: {row['detail']}" for row in shown["conflicts"]])
    _rows(ctx, "refused", shown["problems"])
    ctx.say("in the new profile, new agents stay retired, skills wait for your review and jobs stay paused")
    if shown["can_import"]:
        source = f'"{ns.archive}"' if " " in str(ns.archive) else str(ns.archive)
        ctx.say(f"nothing is written yet. To import: nerva profile import {source} {shown['name']} "
                f"--digest {shown['digest']}")
    elif shown["free_name"]:
        ctx.say(f"nothing is written. Import only makes a new profile; {shown['free_name']} is free")
    else:
        ctx.say("this file cannot be imported")
    return 0


def _import(ns: argparse.Namespace, ctx: Any) -> int:
    from agents.core.profile_bundle_import import apply, offline_authorizer
    from agents.core.profile_lifecycle import _record

    data = _read(ns.archive)
    if ns.digest is None:
        return _preview(ns, ctx, data)
    if not ns.name:
        raise BundleError("bad_name", "name the new profile: nerva profile import FILE NAME --digest SHA256")
    done = apply(ctx.environ, data, name=ns.name, digest=ns.digest, authorize=offline_authorizer(),
                 record=lambda: _record(ctx.environ, "profile_imported",
                                        f"profile {ns.name}: made from a shared file ({digest_mark(ns.digest)})"))
    if ns.json:
        ctx.dump(done)
        return 0
    ctx.say(f"made profile {done['name']}")
    _holds(ctx, done["holds"])
    _rows(ctx, "not applied", _reasons(done["not_applied"]))
    _rows(ctx, "stayed in the profile it came from (set up yourself what you need of it)", _reasons(done["left_out"]))
    ctx.say(f"start it with: nerva profile start {done['name']} --port PORT")
    return 0


def run(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_USAGE

    try:
        return _export(ns, ctx) if ns.action == "export" else _import(ns, ctx)
    except BundleError as exc:
        ctx.err.write(f"{_plain(exc.detail)}\n")
        for problem in exc.problems:
            ctx.err.write(f"  {_plain(problem)}\n")
    except FileExistsError as exc:
        ctx.err.write(f"{exc.filename} exists and is not replaced; choose another folder with --to\n")
    except (OSError, ProfileFailed) as exc:
        ctx.err.write(f"profile {ns.action} failed: {exc}\n")
    except ProfileError as exc:                          # a name that is not a profile here
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    return 1
