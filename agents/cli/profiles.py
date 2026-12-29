"""CLI profile commands share the hub inventory and validate the launch port."""

import argparse
from pathlib import Path

from agents.core.local_profiles import ProfileError, create, list_profiles, status

#: The verbs :func:`manage` runs. `nerva.cmd_profile` keeps list, status, create and start.
MANAGEMENT = ("describe", "rename", "delete", "export", "import")

__all__ = ["MANAGEMENT", "ProfileError", "create", "list_profiles", "manage", "overview",
           "register_management", "status", "valid_port"]


def valid_port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("port must be a number from 1 to 65535")
    return int(value)


def overview(environ) -> dict:
    from agents.core import profile_lifecycle  # the archive code is not needed to parse a command

    return profile_lifecycle.overview(environ)


def register_management(verbs, name_type) -> None:
    describe = verbs.add_parser("describe", help="show or set a named profile's one-line note")
    describe.add_argument("name", type=name_type)
    describe.add_argument("text", nargs="?", help='the new note ("" clears it); leave it out to read the note')
    rename = verbs.add_parser("rename", help="give a stopped named profile another name")
    rename.add_argument("name", type=name_type)
    rename.add_argument("new_name", type=name_type)
    delete = verbs.add_parser(
        "delete", help="delete a stopped named profile and everything in it",
        description="Deletes the profile's settings, chats, keys, .env, audit log and the backups kept inside "
                    "it. This cannot be undone. `nerva profile export NAME` makes a copy first.")
    delete.add_argument("name", type=name_type)
    delete.add_argument("--confirm", metavar="NAME", help="the profile's name again, when no terminal can ask for it")
    delete.add_argument("--dry-run", action="store_true", help="show what would be deleted and change nothing")
    export = verbs.add_parser(
        "export", help="write a named profile to one encrypted archive, or with --share to a file for someone else",
        description="Without --share: one encrypted archive of the whole profile, keys included. With --share: "
                    "one readable file without keys, addresses, folders, ids or memory, to give away or to start "
                    "a new profile from.")
    export.add_argument("name", type=name_type)
    export.add_argument("--share", action="store_true",
                        help="write NAME.nerva-profile.zip, which holds nothing that belongs to this computer")
    export.add_argument("--to", type=Path, default=Path("."), metavar="FOLDER",
                        help="an existing folder outside the profile (default: the current one)")
    take = verbs.add_parser(
        "import", help="make a new named profile from an encrypted archive or from a shared profile file",
        description="An encrypted archive is unpacked at once. A shared profile file is previewed first: the "
                    "preview writes nothing and shows the command that imports it.")
    take.add_argument("archive", type=Path)
    take.add_argument("name", type=name_type, nargs="?", help="the new profile's name (a shared file suggests one)")
    take.add_argument("--digest", metavar="SHA256", help="import the shared file with exactly this digest, which its "
                                                         "preview shows")
    for parser in (describe, rename, delete, export, take):
        parser.add_argument("--json", action="store_true")


def _confirmed(ns: argparse.Namespace, ctx, plan: dict) -> bool:
    if ns.confirm is not None:
        return ns.confirm == ns.name
    if not (callable(getattr(ctx.inp, "isatty", None)) and ctx.inp.isatty()):
        return False
    ctx.err.write(f"This deletes {', '.join(plan['folders'])}: {_contents(plan)}. It cannot be undone.\n"
                  f"Type {ns.name} to continue: ")
    return (ctx.inp.readline() or "").strip() == ns.name


def _contents(plan: dict) -> str:
    text = f"{plan['files']} files, {plan['bytes']:,d} bytes"
    if plan["backups"]:
        text += f", including {plan['backups']} backup archive(s) kept in it"
    if plan["forget_archives"]:
        text += f", and the forget copies in {plan['forget_archives']}"
    return text


def _say_old_paths(ctx, result: dict) -> None:
    if result["old_paths_in"]:
        ctx.say("These files still name the old folder. Check the paths in them: "
                + ", ".join(result["old_paths_in"][:10])
                + (f" and {len(result['old_paths_in']) - 10} more" if len(result["old_paths_in"]) > 10 else ""))


def manage(ns: argparse.Namespace, ctx) -> int:
    from agents.core import profile_lifecycle as lifecycle

    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE

    if ns.action in ("export", "import"):
        from . import profile_bundles

        if profile_bundles.wanted(ns):
            return profile_bundles.run(ns, ctx)
    try:
        if ns.action == "describe":
            result = lifecycle.describe(ctx.environ, ns.name, ns.text)
        elif ns.action == "rename":
            result = lifecycle.rename(ctx.environ, ns.name, ns.new_name)
        elif ns.action == "export":
            result = lifecycle.export(ctx.environ, ns.name, ns.to)
        elif ns.action == "import":
            if ns.name is None:
                raise ProfileError("name the new profile: nerva profile import ARCHIVE NAME")
            result = lifecycle.import_archive(ctx.environ, ns.archive, ns.name)
        else:
            result = lifecycle.plan_delete(ctx.environ, ns.name)
            if not ns.dry_run:
                if not _confirmed(ns, ctx, result):
                    ctx.err.write(f"not deleted. Type the profile's name when asked, or run "
                                  f"`nerva profile delete {ns.name} --confirm {ns.name}`\n")
                    return EXIT_USAGE
                result = lifecycle.delete(ctx.environ, ns.name)
    except ProfileError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (OSError, RuntimeError) as exc:
        ctx.err.write(f"profile {ns.action} failed: {exc}\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(result)
        return EXIT_OK
    if ns.action == "describe":
        ctx.say(result["description"] or f"{ns.name} has no description")
    elif ns.action == "rename":
        ctx.say(f"renamed {ns.name} to {result['name']}: {result['data_root']}")
        ctx.say("Its browser address changed with its folder, so sign in to its HUD again.")
        _say_old_paths(ctx, result)
    elif ns.action == "export":
        ctx.say(f"exported {ns.name}: {result['archive']} ({result['files']} files)")
        ctx.say(f"It holds this profile's keys and opens only with {result['opens_with']}. "
                "Keep that key apart from the archive. Backups kept inside the profile are not in it.")
        if result["links_left_out"] or result["changed_while_reading"]:
            ctx.say(f"left out: {result['links_left_out']} link(s), "
                    f"{len(result['changed_while_reading'])} file(s) that changed while they were read")
    elif ns.action == "import":
        ctx.say(f"imported {result['name']}: {result['data_root']} ({result['files']} files)")
        ctx.say("Its jobs, channels and keys are copies of the original's and start with its hub. For a first look "
                f"without them: nerva profile start {result['name']} --port PORT --safe-mode")
        _say_old_paths(ctx, result)
    elif result["deleted"]:
        ctx.say(f"deleted {ns.name}: {_contents(result)}")
    else:
        ctx.say(f"would delete {', '.join(result['folders'])}: {_contents(result)}")
        if result["in_use"]:
            ctx.say(f"It is in use now, so a deletion would be refused: {result['in_use']}.")
    return EXIT_OK
