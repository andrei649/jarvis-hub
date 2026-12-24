#!/usr/bin/env python3
"""Rehearse the installation and the upgrade of the Nerva Workspace pilot from one commit.

::

    python scripts/pilot_rehearsal.py                          # the commit that is checked out
    python scripts/pilot_rehearsal.py <commit>                 # another one
    python scripts/pilot_rehearsal.py --from workspace-pilot-1 # and the upgrade from that version

Run it before the pilot tag is cut (docs/OWNER_TASKS.md, NWS-21). In a temporary folder it does what
docs/business/PILOT_GUIDE.md tells the installer of a server without GitHub access to do: tag the
commit, make a ``git bundle``, clone it (§2), run ``scripts/bootstrap.py``, run the Workspace check,
start the hub on a spare loopback port, create the first administrator with the setup code (§6),
sign in and store a document; then make a copy of the data, fetch and check out a second tag,
install again, check, restart (§15), and see that the account, the document and the audit trail
are still there.

Without ``--from`` the second tag is a stand-in for the next version: a commit made in the temporary
folder with the same files. With ``--from`` a second round installs that version and upgrades it to
the commit.

Your repository is only read: the tags, the bundles and the clone live in the temporary folder,
which is removed at the end (``--keep`` leaves it), and nothing is pushed anywhere. The installation
downloads the locked dependencies, as a real one does. The programs it starts get none of your
keys or Nerva settings, and the hub is given no model server.

It ends with the commit and "ready to tag" (exit 0), or with the reason it is not (exit 1). Not
rehearsed, because this machine cannot tell: systemd, Caddy, the model server and the company's
email.

Standard library only: it runs before anything is installed.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import http.cookies
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess  # nosec B404 - fixed argv, no shell: git and the interpreter of the rehearsed clone
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FIRST_TAG, SECOND_TAG = "pilot-rehearsal-1", "pilot-rehearsal-2"
PAGE = "agents/web/workspace/workspace.html"
#: What the pilot guide uses from the checkout. The built page comes first: a bundle without it
#: installs, starts and answers every employee "Nerva Workspace is not built".
REQUIRED = (
    PAGE,
    "agents/core/workspace/__main__.py",
    "scripts/bootstrap.py",
    "requirements-beta.lock",
    "serve.py",
    "install.sh",
    "deploy/systemd/jarvis-hub.service",
    "deploy/workspace/Caddyfile.example",
)
_ASSET = re.compile(r"""\b(?:src|href)=["']\./(assets/[^"'<>\s]+)["']""")
#: What a built script or style loads from beside it: a screen that opens later, a font.
_BESIDE = re.compile(r"""["'`(]\./([\w.-]+\.(?:js|css|woff2?|svg|png))["'`)]""")
_SERVED_ASSET = re.compile(r"""\b(?:src|href)=["'](/workspace/assets/[^"'<>\s]+)["']""")

INSTALL_SECONDS = 3600.0
START_SECONDS = 180.0
STOP_SECONDS = 60.0
COMMAND_SECONDS = 600.0
#: The guide's ``UMask=0077``, for the service and the operator commands (Windows has none: -1).
SERVICE_UMASK = -1 if os.name == "nt" else 0o077

#: The variables of this machine that the rehearsed programs get. Everything else stays out: the
#: owner's keys, and any JARVIS_/NERVA_ setting that would point the rehearsal at the real data.
_SYSTEM_ENV = frozenset({
    "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
})
#: And what pip needs to reach the package index from here. Only the installation gets these.
_DOWNLOAD_ENV = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "PIP_CERT", "PIP_CACHE_DIR", "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST", "PIP_DEFAULT_TIMEOUT",
})

ORG, NAME, EMAIL = "Pilot rehearsal", "First Administrator", "admin@pilot.invalid"
DOCUMENT = b"Rehearsal document: this sentence has to survive the upgrade.\n"


class NotReady(Exception):
    """The rehearsal stopped: *reason* is a stable name, *detail* says what to look at."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


def _tail(text: str, lines: int = 25) -> str:
    return "\n".join("    " + line for line in text.strip().splitlines()[-lines:])


def _say(step: str, detail: str = "") -> None:
    print(f"[ok  ] {step:<9} {detail}".rstrip(), flush=True)


def _run(argv: list[str], *, cwd: Path, env: Mapping[str, str], reason: str,
         seconds: float = COMMAND_SECONDS, umask: int = -1) -> str:
    """The standard output of *argv*; :class:`NotReady` with its last lines when it fails."""
    try:
        done = subprocess.run(argv, cwd=cwd, env=dict(env), stdin=subprocess.DEVNULL,  # nosec B603
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=seconds, check=False, umask=umask)
    except subprocess.TimeoutExpired:
        raise NotReady(reason, f"not finished after {seconds:.0f} s") from None
    except OSError as exc:
        raise NotReady(reason, f"{argv[0]} cannot be run ({exc.strerror or exc})") from None
    if done.returncode != 0:
        raise NotReady(reason, f"exit status {done.returncode}\n{_tail(done.stdout + done.stderr)}")
    return done.stdout


# ── the owner's repository: only read ─────────────────────────────────────────────────

def _owner_env() -> dict[str, str]:
    """This process's environment without what git sets for a hook (its folder, its index)."""
    return {**{key: value for key, value in os.environ.items()
               if not key.upper().startswith("GIT_") or key.upper().startswith("GIT_CONFIG")},
            "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def _ask(repo: Path, *args: str, reason: str) -> str:
    return _run(["git", *args], cwd=repo, env=_owner_env(), reason=reason).strip()


def resolve_commit(repo: Path, name: str) -> str:
    """The full number of the commit *name* means in *repo*."""
    if name.startswith("-"):
        raise NotReady("unknown_commit", f"{name!r} is not the name of a commit")
    try:
        return _ask(repo, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", reason="unknown_commit")
    except NotReady:
        raise NotReady("unknown_commit", f"{name!r} names no commit in {repo}") from None


def check_repository(repo: Path) -> None:
    """Refuse a clone no complete bundle can be made from; say what the commit leaves out."""
    if _ask(repo, "rev-parse", "--is-shallow-repository", reason="not_a_repository") == "true":
        raise NotReady("shallow_clone", "a bundle of a shallow clone cannot be cloned at the company; "
                                        "run `git fetch --unshallow` first")
    changed = _ask(repo, "status", "--porcelain", "--untracked-files=no", reason="not_a_repository")
    if changed:
        print(f"note: {len(changed.splitlines())} changed file(s) here are not committed, so they are "
              "not in what is rehearsed", flush=True)


# ── one round: install one version, upgrade it to another ─────────────────────────────

class Round:
    """One rehearsed server in *folder*: its checkout, data, keys and hub."""

    def __init__(self, folder: Path, repo: Path, first: str, second: str | None) -> None:
        self.folder, self.repo = folder, repo
        self.source, self.checkout = folder / "source.git", folder / "jarvis-hub"
        self.home = folder / "home"
        self.python = self.checkout / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        for part in (self.source, self.home, folder / "data", folder / "keys"):
            part.mkdir(parents=True, mode=0o700)
        self.login = {"email": EMAIL, "password": secrets.token_urlsafe(24)}
        self.keys = {
            "JARVIS_SECRET_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "JARVIS_BACKUP_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "JARVIS_AUDIT_KEY": secrets.token_hex(32),
            "JARVIS_ADMIN_TOKEN": secrets.token_urlsafe(32),
        }
        self.port = 0
        self.log = folder / "hub.log"
        self._hub: subprocess.Popen | None = None
        self._cookie = self._csrf = ""
        self._document = self._audit_rows = 0
        self.first, self.second = self._tag(first, second)

    # ── environments ──
    def _environment(self, extra: frozenset[str] = frozenset()) -> dict[str, str]:
        home = str(self.home)
        kept = {key: value for key, value in os.environ.items() if key.upper() in _SYSTEM_ENV | extra}
        return {**kept, "HOME": home, "USERPROFILE": home, "APPDATA": home, "LOCALAPPDATA": home,
                "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}

    def _service(self) -> dict[str, str]:
        """The guide's ``jarvis.env`` (§4), with folders of the rehearsal and a port nobody uses."""
        nobody = "http://127.0.0.1:9"   # the discard port: no model answers, and yours is not asked
        return {**self._environment(), **self.keys,
                "JARVIS_HOME": str(self.folder / "data"), "JARVIS_KEY_DIR": str(self.folder / "keys"),
                "JARVIS_HOST": "127.0.0.1", "JARVIS_PORT": str(self.port),
                "JARVIS_TRUSTED_PROXIES": "127.0.0.1", "JARVIS_ALLOWED_HOSTS": "pilot.invalid",
                "JARVIS_OLLAMA_URL": nobody, "JARVIS_LM_STUDIO_URL": nobody,
                "NERVA_WORKSPACE": "1", "NERVA_WORKSPACE_COOKIE_SECURE": "1"}

    # ── versions ──
    def _git(self, where: Path, *args: str, reason: str) -> str:
        env = {**self._environment(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        settings = ["-c", "user.name=pilot rehearsal", "-c", "user.email=rehearsal@pilot.invalid"]
        return _run(["git", *settings, *args], cwd=where, env=env, reason=reason).strip()

    def _tag(self, first: str, second: str | None) -> tuple[str, str]:
        """Take the commits into a repository of the rehearsal and tag them there."""
        self._git(self.source, "init", "-q", "--bare", reason="tag_failed")
        for commit in filter(None, (first, second)):
            # The owner's own git settings apply here: they may be what lets git read the folder.
            _ask(self.source, "-c", "protocol.version=2", "fetch", "-q", "--no-tags", str(self.repo),
                 f"{commit}:refs/rehearsal/{commit}", reason="tag_failed")
        if second is None:
            second = self._git(self.source, "commit-tree", f"{first}^{{tree}}", "-p", first,
                               "-m", "stand-in for the next version", reason="tag_failed")
        for tag, commit in ((FIRST_TAG, first), (SECOND_TAG, second)):
            self._git(self.source, "tag", "-a", tag, "-m", tag, commit, reason="tag_failed")
        return first, second

    def _bundle(self, tag: str) -> Path:
        bundle = self.folder / f"{tag}.bundle"
        self._git(self.source, "bundle", "create", str(bundle), tag, reason="bundle_failed")
        return bundle

    def _at(self, tag: str, commit: str) -> None:
        """The checkout is at *tag*, as ``describe`` tells the operator, and holds what is needed."""
        named = self._git(self.checkout, "describe", "--tags", reason="wrong_version")
        head = self._git(self.checkout, "rev-parse", "HEAD", reason="wrong_version")
        if (named, head) != (tag, commit):
            raise NotReady("wrong_version", f"expected {tag} at {commit}, got {named} at {head}")
        missing = [name for name in REQUIRED if not _filled(self.checkout / name)]
        if PAGE not in missing:
            loaded = _page_files(self.checkout)
            if not loaded:
                raise NotReady("page_not_built", f"{PAGE} of {commit[:12]} loads no script")
            missing += [name for name in loaded if not _filled(self.checkout / name)]
        if missing:
            raise NotReady("missing_in_bundle", f"{', '.join(missing)} (commit {commit[:12]})")

    # ── the installation ──
    def _install(self) -> None:
        started = time.monotonic()
        _run([sys.executable, "scripts/bootstrap.py"], cwd=self.checkout,
             env=self._environment(_DOWNLOAD_ENV), reason="install_failed", seconds=INSTALL_SECONDS)
        changed = self._git(self.checkout, "status", "--porcelain", "--untracked-files=no",
                            reason="install_failed")
        if changed:
            raise NotReady("install_changes_code", "the next checkout can be refused, because the "
                                                   f"installation changed\n{_tail(changed)}")
        _say("install", f"scripts/bootstrap.py, {time.monotonic() - started:.0f} s")

    def _operator(self, *args: str, reason: str) -> str:
        """One operator command with the service's environment (the guide's ``nerva-run``)."""
        return _run([str(self.python), "-m", *args], cwd=self.checkout,
                    env=self._service(), reason=reason, umask=SERVICE_UMASK)

    def _check(self) -> None:
        report = self._operator("agents.core.workspace", "check", reason="check_not_ready")
        if report.strip().splitlines()[-1:] != ["ready"]:
            raise NotReady("check_not_ready", f"it did not end with `ready`\n{_tail(report)}")
        _say("check", "agents.core.workspace check: ready")

    # ── the hub ──
    def _start(self) -> None:
        with socket.socket() as spare:
            spare.bind(("127.0.0.1", 0))
            self.port = int(spare.getsockname()[1])
        apart = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                 else {"start_new_session": True})
        with self.log.open("ab") as log:
            self._hub = subprocess.Popen([str(self.python), "serve.py"],  # nosec B603
                                         cwd=self.checkout, env=self._service(), stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=subprocess.STDOUT, umask=SERVICE_UMASK, **apart)
        started = time.monotonic()
        while not self._ready():
            ended = self._hub.poll()
            if ended is not None:
                raise NotReady("hub_did_not_start", f"it ended with status {ended}\n{self.last_lines()}")
            if time.monotonic() - started > START_SECONDS:
                raise NotReady("hub_did_not_start",
                               f"/readyz did not answer 200 in {START_SECONDS:.0f} s\n{self.last_lines()}")
            time.sleep(0.2)
        _say("start", f"ready on 127.0.0.1:{self.port}, {time.monotonic() - started:.0f} s")

    def _ready(self) -> bool:
        try:
            return self._request("GET", "/readyz", seconds=5)[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def stop(self) -> None:
        """Ask the hub to stop, as systemd does, and wait for it."""
        hub = self._hub
        if hub is None:
            return
        if hub.poll() is not None:
            raise NotReady("hub_ended", f"it ended by itself with status {hub.returncode}\n{self.last_lines()}")
        hub.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        try:
            hub.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            raise NotReady("hub_did_not_stop",
                           f"it still ran after {STOP_SECONDS:.0f} s\n{self.last_lines()}") from None
        finally:
            self.kill()

    def kill(self) -> None:
        """End the hub and what it started at once. Harmless when nothing runs."""
        hub, self._hub = self._hub, None
        if hub is None:
            return
        if os.name == "nt":
            hub.kill()
        else:
            with suppress(ProcessLookupError, PermissionError):   # nothing of it is left
                os.killpg(hub.pid, signal.SIGKILL)
        hub.wait(30)

    def last_lines(self) -> str:
        return _tail(self.log.read_text(encoding="utf-8", errors="replace")) if self.log.exists() else ""

    # ── what a person does in the browser ──
    def _request(self, method: str, path: str, body: bytes | None = None, *, kind: str = "application/json",
                 seconds: float = 60.0) -> tuple[int, bytes, str]:
        """(status, body, session cookie the answer sets)."""
        headers = {"Content-Type": kind, "Cookie": self._cookie, "X-CSRF-Token": self._csrf}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds)
        try:
            connection.request(method, path, body, {key: value for key, value in headers.items() if value})
            answer = connection.getresponse()
            cookies = http.cookies.SimpleCookie()
            for line in answer.headers.get_all("Set-Cookie") or []:
                cookies.load(line)
            pairs = "; ".join(f"{name}={one.value}" for name, one in cookies.items() if one.value)
            return answer.status, answer.read(), pairs
        finally:
            connection.close()

    def _call(self, method: str, path: str, body: object = None, *, expect: int = 200, reason: str,
              signs_in: bool = False) -> dict:
        """One JSON request to the Workspace API that has to answer *expect*."""
        try:
            status, raw, cookie = self._request(method, f"/api/workspace{path}",
                                                None if body is None else json.dumps(body).encode())
            answer = json.loads(raw) if status == expect else None
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise NotReady(reason, f"{method} {path}: {exc!r}\n{self.last_lines()}") from None
        if not isinstance(answer, dict):
            raise NotReady(reason, f"{method} {path} answered {status}, not {expect}: "
                                   f"{raw[:300].decode('utf-8', 'replace')}\n{self.last_lines()}")
        if signs_in:
            self._cookie, self._csrf = cookie, str(answer.get("csrf_token", ""))
        return answer

    def _page(self) -> None:
        """The page an employee opens, and every file it names, are served."""
        status, page, _ = self._request("GET", "/workspace/")
        names = dict.fromkeys(_SERVED_ASSET.findall(page.decode("utf-8", "replace")))
        if status != 200 or not names:
            raise NotReady("page_not_served", f"/workspace/ answered {status} with {len(names)} file(s) to load")
        for name in names:
            status = self._request("GET", name)[0]
            if status != 200:
                raise NotReady("page_not_served", f"{name} answered {status}")

    def _sign_in(self) -> None:
        self._cookie = self._csrf = ""
        self._call("POST", "/login", self.login, reason="sign_in_failed", signs_in=True)
        session = self._call("GET", "/session", reason="sign_in_failed")
        user = session.get("user") or {}
        if (session.get("authenticated"), user.get("email"), user.get("role")) != (True, EMAIL, "admin"):
            raise NotReady("sign_in_failed", "the session is not the first administrator's")
        self._page()
        _say("sign in", "the first administrator, /workspace/ and its files are served")

    def _set_up(self) -> None:
        code = self._operator("agents.core.workspace", "setup-code", reason="setup_failed").strip()
        self._call("POST", "/setup", {"setup_code": code, "org_name": ORG, "name": NAME, "locale": "ro",
                                      **self.login}, expect=201, reason="setup_failed", signs_in=True)
        _say("set up", "the organisation and its first administrator")

    def _store(self) -> None:
        try:
            status, raw, _ = self._request(
                "POST", "/api/workspace/documents?department_id=company&filename=rehearsal.txt", DOCUMENT,
                kind="text/plain")
            made = json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise NotReady("document_failed", f"{exc!r}\n{self.last_lines()}") from None
        if status != 201 or made.get("status") != "ready":
            raise NotReady("document_failed", f"the upload answered {status}: {made}")
        self._document = int(made["id"])
        self._audit_rows = int(self._call("GET", "/admin/audit/verify", reason="audit_failed").get("checked") or 0)
        _say("document", "stored and indexed")

    def _still_there(self) -> None:
        """Everything the first version wrote is what the second one reads."""
        lost = "data_lost"
        session = self._call("GET", "/session", reason=lost)
        if (session.get("org") or {}).get("name") != ORG:
            raise NotReady(lost, "the organisation is not the one that was set up")
        listed = self._call("GET", "/documents", reason=lost).get("documents") or []
        if [row.get("id") for row in listed] != [self._document]:
            raise NotReady(lost, f"the stored document is not listed: {listed}")
        status, raw, _ = self._request("GET", f"/api/workspace/documents/{self._document}/file")
        if (status, raw) != (200, DOCUMENT):
            raise NotReady(lost, f"the stored document answered {status} with {len(raw)} byte(s), "
                                 f"not the {len(DOCUMENT)} that were stored")
        trail = self._call("GET", "/admin/audit/verify", reason=lost)
        if trail.get("ok") is not True or not trail.get("checked"):
            raise NotReady(lost, f"the audit trail does not verify: {trail}")
        if trail["checked"] < self._audit_rows:
            raise NotReady(lost, f"the audit trail has {trail['checked']} row(s) that verify, "
                                 f"fewer than the {self._audit_rows} before the upgrade")
        _say("data", f"organisation, account, document and {trail['checked']} audit rows are still there")

    # ── the two halves of the guide ──
    def install(self) -> None:
        """§2 to §6: from a bundle to a signed-in administrator."""
        bundle = self._bundle(FIRST_TAG)
        self._git(self.folder, "clone", "-q", "--branch", FIRST_TAG, str(bundle), str(self.checkout),
                  reason="clone_failed")
        self._at(FIRST_TAG, self.first)
        _say("clone", f"{self.first[:12]} from a git bundle")
        self._install()
        self._check()
        self._start()
        self._set_up()
        self._sign_in()
        self._store()

    def upgrade(self) -> None:
        """§15: a copy, the next version, the restart; then the data."""
        made = json.loads(self._operator("agents.core.backup", "create", "--encrypt", reason="backup_failed"))
        _say("backup", Path(str(made.get("archive", ""))).name)
        self._git(self.checkout, "fetch", "-q", str(self._bundle(SECOND_TAG)), "tag", SECOND_TAG,
                  reason="fetch_failed")
        if os.name == "nt":   # Windows does not replace a library that a running hub has open
            self.stop()
        self._git(self.checkout, "checkout", "-q", SECOND_TAG, reason="checkout_failed")
        self._at(SECOND_TAG, self.second)
        _say("checkout", f"{self.second[:12]} from the next bundle")
        self._install()
        self._check()
        self.stop()
        self._start()
        self._sign_in()
        self._still_there()
        self.stop()


def _filled(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _page_files(checkout: Path) -> list[str]:
    """Every file the Workspace page loads: those it names, and those these scripts and styles name."""
    def text(name: str) -> str:
        path = checkout / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    folder = PAGE.rpartition("/")[0]
    files = list(dict.fromkeys(f"{folder}/{name}" for name in _ASSET.findall(text(PAGE))))
    for name in files:   # grows while it is read
        if name.endswith((".js", ".css")):
            beside = (f"{name.rpartition('/')[0]}/{other}" for other in _BESIDE.findall(text(name)))
            files += [other for other in dict.fromkeys(beside) if other not in files]
    return files


@contextmanager
def _workplace(parent: Path | None, keep: bool) -> Iterator[Path]:
    try:
        folder = Path(tempfile.mkdtemp(prefix="nerva-pilot-", dir=parent)).resolve()
    except OSError as exc:
        raise NotReady("no_temporary_folder", str(exc)) from None
    try:
        yield folder
    finally:
        if keep:
            print(f"kept: {folder}", flush=True)
        else:
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                print(f"note: {folder} could not be removed completely", file=sys.stderr)


def rehearse(repo: Path, commit: str, *, before: str | None = None, workdir: Path | None = None,
             keep: bool = False) -> str:
    """Rehearse *commit* and return its full number; :class:`NotReady` when a step fails."""
    check_repository(repo)
    commit = resolve_commit(repo, commit)
    rounds: list[tuple[str, str, str | None]] = [("the commit, then a stand-in for the next version", commit, None)]
    if before is not None:
        older = resolve_commit(repo, before)
        if older == commit:
            raise NotReady("same_commit", f"--from {before} is the very commit to rehearse")
        rounds.append((f"{before}, then the commit", older, commit))
    with _workplace(workdir, keep) as place:
        for number, (what, first, second) in enumerate(rounds, 1):
            print(f"-- round {number} of {len(rounds)}: {what}", flush=True)
            folder = place / str(number)
            folder.mkdir()
            server = Round(folder, repo, first, second)
            try:
                server.install()
                server.upgrade()
            except (OSError, http.client.HTTPException, ValueError) as exc:   # not one of the named refusals
                raise NotReady("rehearsal_failed", f"{exc!r}\n{server.last_lines()}") from exc
            finally:
                server.kill()
    return commit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/pilot_rehearsal.py",
        description="Rehearse the pilot guide's installation and upgrade from a commit, before it is tagged.",
        epilog="Your repository is only read and nothing is pushed.")
    parser.add_argument("commit", nargs="?", default="HEAD", help="what you intend to tag (default: HEAD)")
    parser.add_argument("--from", dest="before", metavar="VERSION",
                        help="also install this earlier tag or commit and upgrade it to the commit")
    parser.add_argument("--workdir", type=Path, help="where to make the temporary folder")
    parser.add_argument("--keep", action="store_true", help="leave the temporary folder (hub.log is in it)")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="the repository to read (default: this one)")
    args = parser.parse_args(argv)
    try:
        commit = rehearse(args.repo.resolve(), args.commit, before=args.before, workdir=args.workdir,
                          keep=args.keep)
    except NotReady as exc:
        print(f"NOT ready: {exc}", file=sys.stderr)
        return 1
    print(f"commit {commit}\nready to tag")
    print('Choose a name that does not start with "v" (that would start the public release):\n'
          f'  git tag -a workspace-pilot-<n> -m "Nerva Workspace pilot <n>" {commit}')
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # so that a stopped rehearsal stops its hub
    raise SystemExit(main())
