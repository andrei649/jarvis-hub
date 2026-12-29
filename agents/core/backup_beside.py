"""What the owner made that lies beside the data folder, where no backup looks.

A backup holds the data folder. In the default profile the owner's skills, their own texts for the
agents and the ``.env`` lie next to it. They stay out: a restore writes into the data folder only, so
an archive that carried them would put them where Nerva never reads them, and the ``.env`` holds
keys. The answer of a backup names them instead, so that nobody finds out after a move.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

SKILLS, TEXTS, ENV = "skills you added", "your own texts for the agents", "the .env file, which holds keys"
#: For an archive made before the list was kept in it.
NOT_RECORDED = ("A backup holds the data folder only. Skills you added, your own texts for the agents and a .env "
                "that lie beside that folder are not in it: copy them yourself.")


def _within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _own_skills(folder: Path) -> bool:
    from agents.core.skills.loader import _is_external_skill

    return any(not entry.name.startswith(".") and (entry / "SKILL.md").is_file()
               and _is_external_skill(entry, discovery_root=folder) for entry in folder.iterdir())


def beside(root: Path, environ: Mapping[str, str] | None = None) -> list[dict[str, str]]:
    """``[{"what", "path"}]`` of what the owner has outside *root*, for the profile of *environ*.

    A named profile keeps all of it inside its folder, so there is nothing to name."""
    from agents.core import paths

    if paths.profile_name(environ) or not _within(paths.data_root(environ), root):
        return []                       # another profile's folder is archived from here: not this one's files
    app, home = paths.app_root(), paths.user_home(environ)
    skills = [folder for folder in (paths.user_skills_dir(environ), app / "skills") if folder]
    texts = [folder for folder in (paths.user_souls_dir(environ), app / "agents") if folder]
    found: list[dict[str, str]] = []

    def name(what: str, path: Path) -> None:
        if not _within(path, root) and all(row["path"] != str(path) for row in found):
            found.append({"what": what, "path": str(path)})

    for what, folders, holds in ((SKILLS, skills, _own_skills),
                                 (TEXTS, texts, lambda folder: any(folder.glob("*/*.local.md"))
                                  or (folder / "IDENTITY.local.md").is_file())):
        for folder in folders:
            try:
                if folder.is_dir() and holds(folder):
                    name(what, folder)
            except OSError:            # it cannot be looked into: say where it is
                name(what, folder)
    for folder in (home, app):
        if folder and (folder / ".env").is_file():
            name(ENV, folder / ".env")
    return found


def _shown(text: str) -> str:
    """Plain text for a terminal: an uploaded archive's manifest was written elsewhere."""
    return "".join(c if c.isprintable() else "?" for c in text)[:300]


def note(manifest: Mapping | None, subject: str = "this backup") -> str:
    """One sentence on what the archive with *manifest* does not hold, or ""."""
    manifest = manifest if isinstance(manifest, Mapping) else {}
    rows = manifest.get("beside")
    if not isinstance(rows, list):
        return NOT_RECORDED
    named = [f"{_shown(str(row.get('what')))} ({_shown(str(row.get('path')))})"
             for row in rows[:8] if isinstance(row, Mapping)]
    said = ""
    if manifest.get("mode") == "quick":
        said = "This quick snapshot holds only the databases: no keys, no hooks and no other file of the data folder."
    if named:
        said = (said + " " if said else "") + f"Not in {subject}: " + "; ".join(named) + ". Copy these yourself."
    return said
