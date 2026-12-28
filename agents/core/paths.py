"""Central runtime-data location resolver (audit F-08 / SEC-4 + the packaged app).

All persistent runtime state (SQLite DBs, JSON stores, tokens, audio, eval
datasets, …) lives under a single root so it can be relocated out of the source
checkout. Resolution order for :func:`data_root`:

  1. $JARVIS_HOME        — explicit data root (recommended for deployments)
  2. $JARVIS_MEMORY_DIR  — legacy override (kept for back-compat)
  3. <user home>/memory  — when a *user data home* is active (packaged app /
                           $JARVIS_USER_HOME) — see below
  4. <repo>/memory_logs  — default (unchanged; existing installs keep working)

The default is the *same* location as the old hardcoded ``memory_logs/`` (just
resolved to an absolute path), so behavior is identical unless one of the env
vars is set — at which point every store relocates together.

User data home (the "Documents folder")
---------------------------------------
When Nerva runs as a packaged executable (PyInstaller sets ``sys.frozen``) or
``$JARVIS_USER_HOME`` is set, all sensitive/personal state of the local
instance lives in one owner-visible folder — by default
``~/Documents/Nerva`` — instead of inside the install directory:

    Documents/Nerva/
      README.md      what lives here + how to back it up
      .env           secrets/config (copied from .env.example on first run)
      memory/        every runtime store (settings.db, checkpoints, audit, …)
      skills/        user-installed/generated skills (discovered in addition
                     to the bundled ones; same name → the user's copy wins)
      souls/<id>/    SOUL.local.md / HEARTBEAT.local.md persona overlays
                     (win over both the repo-local overlay and the template)
      souls/IDENTITY.local.md  the shared behaviour contract's override (H670)

In a dev checkout with no env vars set, :func:`user_home` is ``None`` and all
of this is inert — behavior stays byte-identical to before.

App root (frozen-aware anchoring)
---------------------------------
:func:`app_root` is the directory that holds the *shipped, read-only* tree
(``agents/``, ``skills/``, ``.env.example``): the repo checkout in dev, the
PyInstaller bundle dir (``sys._MEIPASS``) when frozen. Code that used to build
CWD-relative paths (``Path("skills")``, ``Path("agents/<id>/SOUL.md")``)
anchors on it so the app works regardless of the working directory.
"""
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

# agents/core/paths.py → parents[2] is the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROOT = _REPO_ROOT / "memory_logs"

_USER_HOME_README = """\
# Nerva — your data

Everything personal about this Nerva instance lives in this folder — the
install directory holds only the application code and can be deleted or
upgraded at any time without losing anything.

| Item | What it is |
|------|------------|
| `.env` | Your configuration + API keys/secrets. Never share this file. |
| `memory/` | All runtime state: settings, conversation memory, checkpoints, the security audit log, autonomy queue, embeddings cache. |
| `skills/` | Skills you installed or Nerva generated (with your approval). These load in addition to the bundled skills; a same-named skill here wins. |
| `souls/<agent>/SOUL.local.md` | Your personalized agent personas (and `HEARTBEAT.local.md` schedules). These override the shipped templates. |
| `souls/IDENTITY.local.md` | Your version of the behaviour contract every agent follows (reply length, no filler, honesty). Overrides the shipped one for all agents. |

**Backup:** stop Nerva and copy this whole folder. The backup made inside Nerva
holds only `memory/`: not `.env`, `skills/` or `souls/`. **Full reset:** stop
Nerva and delete `memory/`. **Uninstall:** delete the app install directory; this folder is
yours and is never touched by an uninstall.
"""


def is_frozen() -> bool:
    """True when running as a packaged executable (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """The read-only application tree: repo checkout in dev, bundle dir frozen.

    $JARVIS_APP_ROOT overrides both (tests + unusual deployments).
    """
    env = os.environ.get("JARVIS_APP_ROOT", "").strip()
    if env:
        return Path(env).expanduser()
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return _REPO_ROOT


def user_home(environ: "Mapping[str, str] | None" = None) -> "Path | None":
    """The owner's data folder, or None when not active (plain dev checkout).

    $JARVIS_USER_HOME always wins; a frozen build defaults to
    ``~/Documents/Nerva``. Returning None keeps every overlay/scaffold path
    inert so dev + test behavior is unchanged. *environ* answers for another
    environment than this process's (the doctor's prediction).
    """
    env = str((os.environ if environ is None else environ).get("JARVIS_USER_HOME", "") or "").strip()
    if env:
        return Path(env).expanduser()
    if is_frozen():
        return Path.home() / "Documents" / "Nerva"
    return None


def user_skills_dir(environ: "Mapping[str, str] | None" = None) -> "Path | None":
    refused = profile_error(environ)
    if refused:
        raise RuntimeError(refused)
    if profile_name(environ):
        return data_root(environ) / "skills"
    home = user_home(environ)
    return home / "skills" if home else None


def user_souls_dir(environ: "Mapping[str, str] | None" = None) -> "Path | None":
    refused = profile_error(environ)
    if refused:
        raise RuntimeError(refused)
    if profile_name(environ):
        return data_root(environ) / "souls"
    home = user_home(environ)
    return home / "souls" if home else None


def ensure_user_home() -> "Path | None":
    """First-run scaffold of the user data home. Idempotent, never overwrites.

    Creates the folder layout, writes README.md once, and copies
    ``.env.example`` → ``.env`` once so the owner has a ready-to-edit config
    (only ``skills/`` and ``souls/`` where the home is the data root itself).
    Named profiles create their own ``skills/`` and ``souls/`` under
    :func:`data_root` without mutating the shared user home.
    Returns the home path (or None when no user home is active).
    """
    refused = profile_error()
    if refused:
        raise RuntimeError(refused)
    home = user_home()
    if profile_name():
        profile_root = data_root()
        for sub in ("skills", "souls"):
            (profile_root / sub).mkdir(parents=True, exist_ok=True)
        return home
    if home is None:
        return None
    if home.resolve() == data_root().resolve():
        # A container: one volume is the data home and the data root. Its settings come from the
        # compose file and the .env beside that, so no second .env is made up here, and the README
        # would name a memory/ folder that this layout does not have.
        for sub in ("skills", "souls"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        return home
    for sub in ("memory", "skills", "souls"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    readme = home / "README.md"
    if not readme.exists():
        readme.write_text(_USER_HOME_README, encoding="utf-8")
    env_file = home / ".env"
    if not env_file.exists():
        example = app_root() / ".env.example"
        if example.exists():
            env_file.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    return home


#: H689 — ``JARVIS_PROFILE=<name>`` runs an isolated hub: its own data root (settings,
#: memory, secret store and hub lock) at ``<root>-profiles/<name>``, beside the
#: default root and never inside it, so the default hub's forget, backup and restore never
#: reach another profile. H689b — its credentials too: its hub reads ``<profile root>/.env``
#: and neither shared ``.env`` (``env_provenance.load_hub_env``).
PROFILE_ENV = "JARVIS_PROFILE"
_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


#: The variables that move the default profile's data somewhere else.
ROOT_OVERRIDES = ("JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_USER_HOME")


def is_profile_name(name: str) -> bool:
    """True when *name* is spelled as a profile's name (it need not exist)."""
    return _PROFILE_RE.fullmatch(name) is not None


def _profile_raw(environ: "Mapping[str, str] | None" = None) -> str:
    if environ is not None:
        return str(environ.get(PROFILE_ENV, "") or "").strip()
    from agents.core.env_config import env_str

    return env_str(PROFILE_ENV).strip()


def profile_name(environ: "Mapping[str, str] | None" = None) -> "str | None":
    """The active profile, or None for the default one (unset, blank or ``default``)."""
    raw = _profile_raw(environ)
    if not raw or raw == "default":
        return None
    return raw if _PROFILE_RE.match(raw) else None


def profile_scope(env: "Mapping[str, str]") -> "tuple[str | None, str | None]":
    """Describe the selected data root without exposing its path."""
    if profile_error(env):
        return None, None
    name = profile_name(env)
    if name:
        return name, "named"
    return "default", "custom" if any(env.get(k, "").strip() for k in ROOT_OVERRIDES) else "default"


def profile_error(environ: "Mapping[str, str] | None" = None) -> "str | None":
    """Why ``JARVIS_PROFILE`` is refused (:func:`data_root` raises it), or None."""
    raw = _profile_raw(environ)
    if raw and not _PROFILE_RE.match(raw):   # "default" is a valid name
        return (f"{PROFILE_ENV}={raw!r} is not a profile name: use 1-32 lowercase letters, "
                "digits, '-' or '_', starting with a letter or digit")
    return None


def install_root(environ: "Mapping[str, str] | None" = None) -> Path:
    """Unprofiled root shared by one installation's profiles.

    Validate the selected profile even here: a bad name must not silently select
    the default installation's identity. An explicit environment can be inspected
    without changing the active process.
    """
    refused = profile_error(environ)
    if refused:
        raise RuntimeError(refused)
    source = os.environ if environ is None else environ
    env = str(source.get("JARVIS_HOME", "") or "").strip() or str(source.get("JARVIS_MEMORY_DIR", "") or "").strip()
    if env:
        return Path(env).expanduser()
    home = user_home(environ)
    return home / "memory" if home is not None else _DEFAULT_ROOT


def profiles_root(base: "Path | None" = None) -> Path:
    """The directory holding every profile's data root: ``<install root>-profiles``."""
    base = install_root() if base is None else base
    return base.parent / f"{base.name}-profiles"


#: The folder in a data root for the locks that have no place beside it (:func:`lock_beside`).
#: A forget keeps it, a backup leaves it out.
LOCKS_DIR = ".locks"


def lock_beside(root: Path, name: str) -> Path:
    """Where the lock *name* of the data root *root* lies: ``.<root>-<name>`` beside it, out of the
    reach of a forget and a restore.

    A root right under a folder of the system has no neighbour that the hub's account may make: the
    volume of a container (``/data``), or ``/var/lib/jarvis-hub`` of the shipped unit. The lock is in
    ``.locks`` of the root then, and stays there: a command in a terminal may be able to write where
    the sandbox of the service does not let the hub, and both have to come to the same file."""
    beside, inside = root.parent / f".{root.name}-{name}", root / LOCKS_DIR
    if os.access(inside / name, os.R_OK | os.W_OK):
        return inside / name
    parent = root.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if os.access(beside, os.R_OK | os.W_OK) or os.access(parent, os.W_OK):
        return beside
    inside.mkdir(mode=0o700, parents=True, exist_ok=True)
    return inside / name


def retired_marker(root: Path) -> Path:
    """The record beside a named profile's root that says its name was deleted or renamed.

    It is written before the root moves and outside it, so it closes the name for every
    process that selects it while the move runs, and afterwards keeps an autostart entry
    or a script from silently making a new, empty profile under the old name.
    """
    return root.parent / f".retired.{root.name}.json"


def _retired_record(root: Path) -> "dict | None":
    """What the record beside *root* says, {} when it cannot be read, None without one."""
    marker = retired_marker(root)
    if not os.path.lexists(marker):
        return None
    try:
        with marker.open("rb") as source:
            value = json.loads(source.read(4096))
    except (OSError, ValueError):      # unreadable: the name still stays closed
        return {}
    return value if isinstance(value, dict) else {}


def renamed_to(root: Path) -> "str | None":
    """The name the profile at *root* was, or is being, given; None when it is not renamed."""
    moved_to = (_retired_record(root) or {}).get("to")
    return moved_to if isinstance(moved_to, str) and _PROFILE_RE.match(moved_to) else None


def profile_retired(root: Path) -> "str | None":
    """Why the named profile at *root* can no longer be opened, or None."""
    record = _retired_record(root)
    if record is None:
        return None
    name, moved_to = root.name, renamed_to(root)
    if root.exists():
        what, again = ("rename", f"rename {name} {moved_to}") if moved_to else ("removal", f"delete {name}")
        return f"the {what} of profile {name!r} did not finish. Run `nerva profile {again}` again"
    if moved_to:
        return f"profile {name!r} was renamed to {moved_to!r}. Select that name instead"
    how = "deleted" if record.get("state") == "deleted" else "removed"
    return f"profile {name!r} was {how}. `nerva profile create {name}` makes a new, empty one"


def data_root(environ: "Mapping[str, str] | None" = None) -> Path:
    """Profile-local runtime root; the identity alone lives at :func:`install_root`."""
    base = install_root(environ)
    profile = profile_name(environ)
    if profile:
        parent = profiles_root(base)
        root = parent / profile
        if any(path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
               for path in (parent, root)):
            raise RuntimeError("selected profile path is linked. Remove the link or choose "
                               "an ordinary profile directory")
        retired = profile_retired(root)
        if retired:
            raise RuntimeError(retired)
        return root
    return base


def data_path(*parts) -> Path:
    """Join *parts under the runtime-data root (does not create the path)."""
    return data_root().joinpath(*[str(p) for p in parts])


def is_inside_repo() -> bool:
    """True when the resolved data root lives inside this git checkout.

    Used for a startup warning: colocating private runtime state with source
    risks accidental commit/zip/share. Set $JARVIS_HOME to relocate it.
    """
    try:
        data_root().resolve().relative_to(_REPO_ROOT)
        return (_REPO_ROOT / ".git").exists()
    except ValueError:
        return False
