"""H623 — how this copy of Nerva was installed, and the commands that update and repair it that way.

The doctor, the update page and every refusal of the updater ask here, so they give one answer:

=============  ==========================================================================
``container``  a container image: updated from outside, by building or pulling a new image
``packaged``   the executable of ``scripts/build_exe.py``: its folder is replaced whole
``homebrew``   the folder Homebrew unpacked (``Caskroom``) — Homebrew replaces it whole
``winget``     the folder winget unpacked — winget replaces it whole
``git``        a checkout: ``scripts/update_repair.py`` / ``UPDATE.bat`` moves it forward
``archive``    a release archive that was unpacked: the next one is unpacked over it
``unknown``    none of these: no command would be certain to be right, so none is guessed
=============  ==========================================================================

The first that fits counts. An image often carries the ``.git`` of the folder it was built from, so
a container comes before git; an LXC or nspawn container is run like a computer of its own and has no
image to pull, so there the folder decides.

``scope`` says who the program folder belongs to: ``user`` (a login user, or a folder in its owner's
home), ``system`` (another account, as in ``/opt`` with a service user) or ``container``. ``services``
are the systemd units and launch agents that start this folder. Both change the commands: another
owner's folder is worked on as that owner, and a service is stopped before and started after.

Reads only, starts nothing, and uses the standard library alone: the doctor loads this file by its
path when the package around it is damaged.
"""

from __future__ import annotations

import html
import importlib
import importlib.util
import os
import re
import shlex
import shutil
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

METHODS = ("container", "packaged", "homebrew", "winget", "git", "archive", "unknown")
WORDS = {
    "container": "it runs in a container", "packaged": "it is the packaged app",
    "homebrew": "Homebrew installed it", "winget": "winget installed it", "git": "it is a git checkout",
    "archive": "it was unpacked from a release archive", "unknown": "how it was installed is not known",
}
#: Containers that are run like a computer: there is no image to pull, so the folder decides.
MACHINE_CONTAINERS = frozenset({"lxc", "nspawn"})
#: A package manager deletes the old folder on an upgrade, with everything in it.
REPLACED_WHOLE = ("homebrew", "winget")
COMPOSE = "docker compose -f docker-compose.quickstart.yml"
UNIT_DIRS = ("/etc/systemd/system", "~/.config/systemd/user", "~/Library/LaunchAgents", "/Library/LaunchDaemons")


@dataclass(frozen=True)
class Install:
    method: str
    evidence: str                       # what showed it
    root: str
    scope: str = "user"
    services: list = field(default_factory=list)
    data_at_risk: list = field(default_factory=list)  # what an upgrade by the package manager would delete
    before_update: list = field(default_factory=list)
    start: list = field(default_factory=list)
    update: list = field(default_factory=list)
    repair: list = field(default_factory=list)
    install: list = field(default_factory=list)       # what makes the environment again
    note: str = ""

    def to_dict(self) -> dict:
        return {**asdict(self), "words": WORDS[self.method]}

    def why_not(self) -> str:
        return f"Nerva updates only a git checkout by itself, and this is none: {WORDS[self.method]}"

    def refusal(self) -> str:
        """Why Nerva does not update this copy by itself, and what does."""
        steps = " ; then ".join([*self.before_update, *self.update])
        where = f" ({self.note})" if self.method == "container" else ""      # not in here, where this is read
        return self.why_not() + (f". Update it with: {steps}{where}" if steps else ". docs/INSTALL.md lists the ways to install it again")


# ── what it is ─────────────────────────────────────────────────────────────────

def _sibling(name: str):
    """Another module of this folder, also while the package cannot be imported."""
    try:
        return importlib.import_module(f"agents.core.{name}")
    except Exception:  # noqa: BLE001 — a damaged install is what this is asked about
        spec = importlib.util.spec_from_file_location(f"_nerva_{name}", Path(__file__).with_name(f"{name}.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def container_kind(env: Mapping[str, str]) -> tuple[str, str]:
    """``(kind, what showed it)`` of the container this runs in, or two empty strings."""
    try:
        return _sibling("host_identity").detect_container(env)
    except Exception:  # noqa: BLE001 — that module or one it needs is damaged: the marker files are plain
        marker = next((path for path in ("/.dockerenv", "/run/.containerenv") if os.path.exists(path)), "")
        return ("container" if marker else ""), marker


def _by_folder(root: Path) -> tuple[str, str]:
    parts = [part.lower() for part in root.parts]
    if "caskroom" in parts:
        return "homebrew", "the folder is in Homebrew's Caskroom"
    if any(a == "winget" and b == "packages" for a, b in zip(parts, parts[1:], strict=False)):
        return "winget", "the folder is in winget's Packages"
    dot_git = root / ".git"
    if dot_git.exists():
        return "git", f"{dot_git} " + ("exists" if dot_git.is_dir() else "points to a git checkout (a worktree)")
    if (root / "scripts" / "bootstrap.py").is_file() and (root / "agents" / "__init__.py").is_file():
        return "archive", f"the program is in {root} and there is no .git"
    return "unknown", f"{root} holds neither a .git nor the installer"


def _owner(root: Path, windows: bool) -> tuple[str, bool]:
    """``(the account to work as, "" for this one; whether the folder is a login user's own)``."""
    if windows:
        return "", not {"program files", "program files (x86)", "programdata"} & {part.lower() for part in root.parts}
    try:
        import pwd

        uid = root.stat().st_uid
        account = pwd.getpwuid(uid)
    except (ImportError, OSError, KeyError):
        return "", True                          # an owner with no name here
    first_login = 500 if sys.platform == "darwin" else 1000
    home = Path(account.pw_dir or "/")
    at_home = home != home.parent and root.is_relative_to(home)
    return ("" if uid == os.geteuid() else account.pw_name), at_home or uid >= first_login


def _services(root: Path, folders=UNIT_DIRS) -> list[dict]:
    """The systemd units and launch agents that start the hub from this folder. The timer for scheduled
    jobs (``jobs.wake``) and other one-off units name it too, and none of them is a hub to stop or start."""
    found = []
    names = {str(root), str(root).replace("%", "%%"), html.escape(str(root), quote=False)}  # as it is, for systemd, in a plist
    named = re.compile(f"(?:{'|'.join(map(re.escape, sorted(names)))})" + r"(?![^/\"'<\s])")
    for folder in (Path(os.path.expanduser(item)) for item in folders):
        try:
            files = sorted(path for path in folder.iterdir() if path.suffix in (".service", ".plist"))
        except OSError:
            continue
        for path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            one_off = ".nerva-wake-" in path.name or re.search(r"(?m)^\s*Type\s*=\s*oneshot\s*$", text)
            if named.search(text) and not one_off:
                user = "user" in folder.parts or folder.name == "LaunchAgents"
                found.append({"name": path.name if path.suffix == ".service" else path.stem,
                              "file": str(path), "scope": "user" if user else "system"})
    return found


# ── what to run ────────────────────────────────────────────────────────────────

def _python() -> str:
    """A Python that is there when ``.venv`` is not, as short as the PATH allows."""
    path = sys.executable if sys.prefix == sys.base_prefix else getattr(sys, "_base_executable", "") or ""
    if sys.version_info < (3, 12) or not path or not os.path.isfile(path):
        return "python3"
    name = os.path.basename(path)
    return name if (found := shutil.which(name)) and os.path.samefile(found, path) else shlex.quote(path)


def _bat(root: Path, name: str, *words: str) -> str:
    path = f"{str(root).rstrip(chr(92))}\\{name}"
    return " ".join([f'"{path}"' if " " in path else path, *words])


def _service_steps(services: list[dict], verb: str) -> list[str]:
    steps = []
    for unit in services:
        if unit["name"].endswith(".service"):
            steps.append(("systemctl --user" if unit["scope"] == "user" else "sudo systemctl") + f" {verb} {unit['name']}")
        else:
            steps.append(f"launchctl {'bootout' if verb == 'stop' else 'bootstrap'} "
                         + ("gui/$(id -u)" if unit["scope"] == "user" else "system")
                         + (f"/{unit['name']}" if verb == "stop" else f" {shlex.quote(unit['file'])}"))
    return steps


def _source_steps(method: str, root: Path, windows: bool, account: str, services: list[dict]) -> dict:
    """A folder with the program's source: a checkout, an unpacked archive, or a package manager's."""
    as_owner = f"sudo -u {shlex.quote(account)} " if account else ""

    def here(command: str) -> str:
        return f"cd {shlex.quote(str(root))} && {as_owner}{command}"

    install = _bat(root, "INSTALL.bat", "--no-start") if windows else here("./install.sh --no-start")
    repair = _bat(root, "UPDATE.bat", "repair") if windows else here(f"{_python()} scripts/update_repair.py --files")
    archive = "jarvis-<version>." + ("zip" if windows else "tar.gz")
    if method == "git":
        update = [_bat(root, "UPDATE.bat") if windows else here(f"{_python()} scripts/update_repair.py --update")]
    elif method == "homebrew":
        update = ["brew upgrade --cask nerva", 'cd "$(brew --prefix)"/Caskroom/nerva/*/ && ./install.sh --no-start']
    elif method == "winget":
        update = ["winget upgrade --id Nerva.Nerva", "run INSTALL.bat in the folder winget made"]
    else:
        update = [f"download {archive} and SHA256SUMS from {_sibling('repository_address').REPOSITORY_URL}/releases "
                  "and compare them (docs/RELEASE.md)",
                  f'tar -xf {archive} --strip-components=1 -C "{root}"' if windows else
                  f"{as_owner}tar -xzf {archive} --strip-components=1 -C {shlex.quote(str(root))}", install]
    stop, start = _service_steps(services, "stop"), _service_steps(services, "start")
    return {"install": [install], "repair": [*stop, repair, *start], "update": [*stop, *update, *start],
            "start": start or [_bat(root, "START.bat") if windows else here("./start.sh")]}


def _data_out(data: Path, root: Path, windows: bool) -> tuple[list[str], list[str]]:
    """What of the owner's an upgrade by a package manager deletes, and the steps that save it. They fill
    in only what is missing there: run again later, they put no old data over the data in use."""
    lost = [str(path) for path in (data, root / ".env") if path.is_relative_to(root) and path.exists()]
    if not lost:
        return [], []
    home = "%USERPROFILE%\\nerva-data" if windows else '"$HOME/nerva-data"'
    steps = ["stop Nerva"]
    if str(data) in lost:
        steps.append(f'robocopy "{data}" "{home}\\memory" /E /XC /XN /XO' if windows else
                     f"mkdir -p {home}/memory && cp -Rpn {shlex.quote(str(data))}/. {home}/memory/")
    if str(root / ".env") in lost:
        steps.append(f'if not exist "{home}\\.env" copy "{root}\\.env" "{home}\\.env"' if windows else
                     f"mkdir -p {home} && cp -pn {shlex.quote(str(root / '.env'))} {home}/.env")
    steps.append("from then on start Nerva with NERVA_USER_HOME set to that folder")
    return lost, steps


def method_of(root: Path, *, env: Mapping[str, str] | None = None, container: tuple[str, str] | None = None,
              frozen: bool | None = None) -> tuple[str, str]:
    """``(one of METHODS, what showed it)``. *container* saves a second look when the caller knows."""
    kind, seen = container if container is not None else container_kind(env if env is not None else {})
    if kind and kind not in MACHINE_CONTAINERS:
        return "container", f"{seen} says {kind}"
    if getattr(sys, "frozen", False) if frozen is None else frozen:
        return "packaged", f"Nerva runs as the executable {sys.executable}"
    return _by_folder(Path(os.path.abspath(root)))


def detect(root: Path, *, env: Mapping[str, str] | None = None, container: tuple[str, str] | None = None,
           frozen: bool | None = None, data: Path | None = None, windows: bool | None = None,
           unit_dirs=UNIT_DIRS) -> Install:
    """How the copy in *root* was installed and what fits it. *data* is the data folder: a package
    manager replaces the program folder, so data inside it has to come out first."""
    root = Path(os.path.abspath(root))
    windows = os.name == "nt" if windows is None else windows
    method, evidence = method_of(root, env=env, container=container, frozen=frozen)
    if method == "container":
        return Install(method, evidence, str(root), "container",
                       start=[f"{COMPOSE} up -d"], update=["git pull --ff-only", f"{COMPOSE} up --build -d"],
                       repair=[f"{COMPOSE} up --build --force-recreate -d"],
                       note="run these on the computer that runs the container, in the folder with the compose file, and "
                            "name the file you started it with. Started from a published image: pull the new image and "
                            "start it again with the same data volume. The data is in the volume and stays")
    if method == "packaged":
        app = Path(sys.executable).parent
        build = "python scripts\\build_exe.py" if windows else "python3 scripts/build_exe.py"
        put = ("powershell -ExecutionPolicy Bypass -File packaging\\windows\\install.ps1 -Launch" if windows else
               f"replace {app} with dist/nerva")
        return Install(method, evidence, str(app), start=[str(sys.executable)],
                       update=["git pull --ff-only", build, put], repair=[build, put],
                       note="run these in the source folder the app was built from, with the app closed. Only the app's "
                            "folder is replaced: your data folder stays (docs/PACKAGING.md)")
    if method == "unknown":
        return Install(method, evidence, str(root), note="docs/INSTALL.md lists the ways to install Nerva")
    account, own = _owner(root, windows)
    services = [] if windows else _services(root, unit_dirs)
    lost, save = _data_out(Path(data), root, windows) if data is not None and method in REPLACED_WHOLE else ([], [])
    note = ("the program's files are replaced, those you changed too; your data, .env and .venv are not in the archive "
            "and stay. " if method == "archive" else "")
    return Install(method, evidence, str(root), "user" if own else "system", services, lost, save,
                   note=note + ("" if services else "stop Nerva before you update or repair it"),
                   **_source_steps(method, root, windows, account, services))
