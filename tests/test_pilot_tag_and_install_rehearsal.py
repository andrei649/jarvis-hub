"""One command proves that a commit installs and upgrades as the pilot guide says (NWS-21).

``scripts/pilot_rehearsal.py`` is run through its ``main()``. Most tests hand it a small repository
whose hub is a few lines of standard library: they are about what the command refuses. The one
with the real hub hands it this checkout, so the Workspace check, the first-run setup, the
sign-in, the copy and the restart are the product's.
"""

from __future__ import annotations

import importlib.util
import os
import re
import site
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PAGE = "agents/web/workspace/workspace.html"
SCRIPT = REPO / "scripts" / "pilot_rehearsal.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("pilot_rehearsal", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── a small candidate ─────────────────────────────────────────────────────────────────

#: Makes the interpreter the guide's commands use, without downloading anything.
QUICK_BOOTSTRAP = """
import os, sys, venv
from pathlib import Path
if not Path(".venv").exists():
    venv.EnvBuilder(symlinks=os.name != "nt", with_pip=False).create(".venv")
    for folder in Path(".venv").rglob("site-packages"):
        (folder / "packages.pth").write_text(PACKAGES, encoding="utf-8")
"""

#: The Workspace API the command uses, over one JSON file in the data folder.
SMALL_HUB = '''
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

for name in ("OWNER_KEY_API_KEY", "JARVIS_PROFILE", "NERVA_PROFILE"):
    assert name not in os.environ, name + " of the owner reached the hub"
root = Path(os.environ["JARVIS_HOME"])
assert "owner-data" not in str(root)
STATE = root / STATE_NAME
state = json.loads(STATE.read_text()) if STATE.exists() else {"rows": 0}

class Hub(BaseHTTPRequestHandler):
    def answer(self, status, body, cookie=""):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        if cookie:
            self.send_header("Set-Cookie", "session=" + cookie + "; Path=/api/workspace; HttpOnly; Secure")
        self.end_headers()
        self.wfile.write(raw)

    def signed_in(self):
        return "session=ok" in self.headers.get("Cookie", "")

    def do_GET(self):
        path = self.path
        if path == "/readyz":
            self.answer(200, {})
        elif path == "/workspace/":
            self.answer(200, b'<script src="/workspace/assets/app.js"></script>')
        elif path == "/workspace/assets/app.js":
            self.answer(200, b"app")
        elif path == "/api/workspace/session":
            user = {"email": state.get("email"), "role": "admin"} if self.signed_in() else None
            self.answer(200, {"authenticated": self.signed_in(), "user": user, "org": {"name": state.get("org")}})
        elif not self.signed_in():
            self.answer(401, {})
        elif path == "/api/workspace/documents":
            self.answer(200, {"documents": [{"id": 1}] if "document" in state else []})
        elif path == "/api/workspace/documents/1/file":
            self.answer(200, state["document"].encode())
        elif path == "/api/workspace/admin/audit/verify":
            self.answer(200, {"ok": True, "checked": state["rows"]})
        else:
            self.answer(404, {})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        state["rows"] += 1
        if self.path.startswith("/api/workspace/documents?"):
            assert self.signed_in() and self.headers["X-CSRF-Token"] == "csrf"
            state["document"] = raw.decode()
            reply = (201, {"id": 1, "status": "ready"})
        else:
            body = json.loads(raw)
            if self.path.endswith("/setup") and body["setup_code"] == "the-code":
                state.update(email=body["email"], password=body["password"], org=body["org_name"])
                reply = (201, {"csrf_token": "csrf"}, "ok")
            elif state.get("password") == body.get("password") and self.path.endswith("/login"):
                reply = (200, {"csrf_token": "csrf"}, "ok")
            else:
                reply = (401, {"error": "invalid_credentials"})
        STATE.write_text(json.dumps(state))
        self.answer(*reply)

HTTPServer(("127.0.0.1", int(os.environ["JARVIS_PORT"])), Hub).serve_forever()
'''

SMALL = {
    PAGE: '<html><head><script src="./assets/app.js"></script></head></html>',
    "agents/web/workspace/assets/app.js": 'import("./admin.js")',   # loaded when the screen is opened
    "agents/web/workspace/assets/admin.js": 'import "./app.js"; import "./look.css"',
    "agents/web/workspace/assets/look.css": "@font-face { src: url(./letters.woff2) }",
    "agents/web/workspace/assets/letters.woff2": "letters",
    "agents/__init__.py": "",
    "agents/core/__init__.py": "",
    "agents/core/workspace/__init__.py": "",
    "agents/core/workspace/__main__.py": "import sys\nprint({'check': 'ready', 'setup-code': 'the-code'}[sys.argv[1]])\n",
    "agents/core/backup.py": "print('{\"archive\": \"copy.tar.gz.enc\"}')\n",
    "scripts/bootstrap.py": "PACKAGES = ''\n" + QUICK_BOOTSTRAP,
    "requirements-beta.lock": "# nothing to install\n",
    "serve.py": "STATE_NAME = 'state.json'\n" + SMALL_HUB,
    "install.sh": "#!/bin/sh\n",
    "deploy/systemd/jarvis-hub.service": "[Service]\n",
    "deploy/workspace/Caddyfile.example": "example\n",
    ".gitignore": ".venv/\n__pycache__/\n",
}


def git(where: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "safe.directory=*", *args],
        cwd=where, env=env, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


class Candidate:
    """A repository of the owner, and a remote it could push to."""

    def __init__(self, folder: Path) -> None:
        self.path, self.remote = folder / "owner", folder / "remote.git"
        self.path.mkdir()
        git(self.path, "init", "-q")
        git(folder, "init", "-q", "--bare", str(self.remote))
        git(self.path, "remote", "add", "origin", str(self.remote))

    def commit(self, files: dict[str, str | None] | None = None) -> str:
        """Commit the small candidate with *files* on top (``None`` leaves the file out)."""
        for name, text in {**SMALL, **(files or {})}.items():
            target = self.path / name
            target.unlink(missing_ok=True)
            if text is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "--allow-empty", "-m", "a version")
        return git(self.path, "rev-parse", "HEAD")

    def state(self) -> tuple[str, ...]:
        """What a rehearsal must leave as it is, here and at the remote."""
        return (git(self.path, "for-each-ref"), git(self.path, "rev-parse", "HEAD"),
                git(self.path, "status", "--porcelain"), git(self.path, "config", "--local", "--list"),
                git(self.remote, "for-each-ref"))


@pytest.fixture
def owner(tmp_path):
    return Candidate(tmp_path)


@pytest.fixture
def rehearse(tool, owner, tmp_path, capsys, monkeypatch):
    """Run the command on the owner's repository → (exit status, output, errors). Every run has to
    leave the repository, its remote and the temporary folder as they were."""
    monkeypatch.setenv("OWNER_KEY_API_KEY", "x")
    monkeypatch.setenv("JARVIS_PROFILE", "owner")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "owner-data"))
    work = tmp_path / "work"
    work.mkdir()

    def run(*args: str):
        before = owner.state()
        status = tool.main([*args, "--repo", str(owner.path), "--workdir", str(work)])
        assert owner.state() == before, "the rehearsal changed the owner's repository or its remote"
        assert list(work.iterdir()) == [] and not (tmp_path / "owner-data").exists()
        said = capsys.readouterr()
        return status, said.out, said.err

    return run


def test_a_bundle_without_the_workspace_page_is_refused_by_name(owner, rehearse):
    commit = owner.commit(files={PAGE: None})
    status, out, err = rehearse()
    assert status == 1
    assert f"NOT ready: missing_in_bundle: {PAGE} (commit {commit[:12]})" in err
    assert "ready to tag" not in out + err


@pytest.mark.parametrize("name", [
    "agents/web/workspace/assets/app.js", "agents/web/workspace/assets/admin.js",
    "agents/web/workspace/assets/letters.woff2", "requirements-beta.lock"])
def test_a_bundle_without_a_file_the_installation_needs_is_refused_by_name(owner, rehearse, name):
    owner.commit(files={name: None})
    status, _, err = rehearse()
    assert status == 1 and f"missing_in_bundle: {name} (" in err


def test_a_full_bundle_prints_the_commit_and_ready_to_tag(owner, rehearse):
    """The rehearsed commit is the one that is checked out, not the files beside it."""
    commit = owner.commit()
    (owner.path / "serve.py").write_text("raise SystemExit('not committed')\n", encoding="utf-8")
    status, out, err = rehearse()
    assert (status, err) == (0, "")
    assert f"commit {commit}\nready to tag\n" in out
    assert "note: 1 changed file(s) here are not committed" in out


def test_the_upgrade_from_an_installed_version_is_rehearsed_too(owner, rehearse):
    older = owner.commit()
    commit = owner.commit(files={"serve.py": SMALL["serve.py"] + "# the next version\n"})
    status, out, _ = rehearse("--from", older)
    assert status == 0 and f"commit {commit}\nready to tag\n" in out
    second = out.split("-- round 2 of 2: ")[1]
    assert second.index(f"clone     {older[:12]}") < second.index(f"checkout  {commit[:12]}")


def test_an_upgrade_that_loses_the_data_is_refused(owner, rehearse):
    older = owner.commit()
    owner.commit(files={"serve.py": SMALL["serve.py"].replace("state.json", "moved.json")})
    status, out, err = rehearse("--from", older)
    assert status == 1 and "ready to tag" not in out
    assert "NOT ready: sign_in_failed: POST /login answered 401" in err   # the account is gone


@pytest.mark.parametrize(("at_start", "reason"), [
    ("state.pop('document', None)", "the stored document is not listed"),
    ("state.update({'document': 'other'} if 'document' in state else {})", "the stored document answered 200 with 5"),
    ("state.update(org='other')", "the organisation is not the one that was set up"),
    ("state.update(rows=0)", "the audit trail has 1 row(s) that verify, fewer than the 3 before the upgrade"),
])
def test_an_upgrade_that_loses_a_part_of_the_data_is_refused(owner, rehearse, at_start, reason):
    older = owner.commit()
    owner.commit(files={"serve.py": SMALL["serve.py"].replace("\nclass Hub", f"\n{at_start}\n\nclass Hub")})
    status, _, err = rehearse("--from", older)
    assert status == 1 and f"NOT ready: data_lost: {reason}" in err


def test_a_hub_that_does_not_start_is_refused_with_its_own_words(owner, rehearse):
    owner.commit(files={"serve.py": "raise SystemExit('no such module: broken')\n"})
    status, _, err = rehearse()
    assert status == 1 and "NOT ready: hub_did_not_start: it ended with status 1" in err
    assert "no such module: broken" in err


def test_a_workspace_check_that_is_not_ready_is_refused(owner, rehearse):
    owner.commit(files={"agents/core/workspace/__main__.py": "print('NOT ready — fix the lines above')\n"})
    status, _, err = rehearse()
    assert status == 1 and "NOT ready: check_not_ready:" in err and "fix the lines above" in err


def test_an_installation_that_changes_tracked_files_is_refused(owner, rehearse):
    """`git checkout` of the next version would refuse to overwrite them (guide §15)."""
    owner.commit(files={"scripts/bootstrap.py": SMALL["scripts/bootstrap.py"]
                        + "Path('install.sh').write_text('changed')\n"})
    status, _, err = rehearse()
    assert status == 1 and "NOT ready: install_changes_code:" in err and "install.sh" in err


def test_a_shallow_clone_and_an_unknown_name_are_refused_before_anything_is_made(owner, rehearse, tool, tmp_path,
                                                                                capsys):
    owner.commit()
    assert "NOT ready: unknown_commit: 'no-such-tag' names no commit" in rehearse("no-such-tag")[2]
    assert "NOT ready: same_commit:" in rehearse("--from", "HEAD")[2]
    owner.commit()
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", owner.path.as_uri(), str(shallow))
    assert tool.main(["--repo", str(shallow)]) == 1
    assert "NOT ready: shallow_clone:" in capsys.readouterr().err


def test_a_place_that_cannot_be_used_is_refused_without_a_traceback(owner, tool, tmp_path, capsys):
    owner.commit()
    assert tool.main(["--repo", str(owner.path), "--workdir", str(tmp_path / "missing")]) == 1
    assert "NOT ready: no_temporary_folder:" in capsys.readouterr().err
    assert tool.main(["--repo", str(tmp_path)]) == 1
    assert "NOT ready: not_a_repository:" in capsys.readouterr().err


def test_a_stopped_rehearsal_leaves_no_hub_behind(owner, tool, tmp_path, monkeypatch):
    owner.commit()
    hubs = []

    def interrupted(server):
        hubs.append(server._hub)
        raise KeyboardInterrupt

    monkeypatch.setattr(tool.Round, "_set_up", interrupted)
    with pytest.raises(KeyboardInterrupt):
        tool.main(["--repo", str(owner.path)])
    assert hubs[0].poll() is not None


def test_the_guide_agrees_with_a_pilot_tag_that_is_not_a_version():
    guide = " ".join((REPO / "docs/business/PILOT_GUIDE.md").read_text(encoding="utf-8").split())
    assert "ramura implicită sunt mai vechi" not in guide
    assert "Ramura implicită îl conține" in guide and "Numele nu începe cu `v`" in guide
    assert "python scripts/pilot_rehearsal.py <commit>" in guide


def test_the_guide_fetches_the_next_version_from_a_bundle_with_a_command_that_works(owner, tmp_path):
    """§15 for a server without GitHub access. The bundle holds the tag alone, as the owner makes it
    (docs/OWNER_TASKS.md, NWS-21)."""
    guide = (REPO / "docs/business/PILOT_GUIDE.md").read_text(encoding="utf-8")
    command, = re.findall(r"git -C /opt/jarvis-hub (fetch [^`]*?\.bundle[^`]*)`", guide)
    owner.commit()
    for tag in ("pilot-1", "pilot-2"):
        commit = owner.commit()
        git(owner.path, "tag", "-a", tag, "-m", tag)
        git(owner.path, "bundle", "create", str(tmp_path / f"{tag}.bundle"), tag)
    server = tmp_path / "server"
    git(tmp_path, "clone", "-q", "--branch", "pilot-1", str(tmp_path / "pilot-1.bundle"), str(server))
    git(server, *command.replace("/cale/nerva-pilot-nou.bundle", str(tmp_path / "pilot-2.bundle"))
        .replace("<eticheta-nouă>", "pilot-2").split())
    git(server, "checkout", "-q", "pilot-2")
    assert (git(server, "describe", "--tags"), git(server, "rev-parse", "HEAD")) == ("pilot-2", commit)


@pytest.mark.timeout(240)   # two starts of a real hub, the first without compiled files
def test_this_checkout_with_its_real_hub_installs_upgrades_and_keeps_its_data(owner, tool, capsys):
    """The files as they are here, committed or not. Only the installer is a stand-in: nothing is
    downloaded, its interpreter sees the packages of this one (``test_bootstrap_script.py`` has the
    real one)."""
    git(owner.path, "config", "core.compression", "0")   # time, not size, matters here
    into = [f"--git-dir={owner.path / '.git'}", f"--work-tree={REPO}"]
    git(REPO, *into, "add", "--", "agents", "deploy", "scripts", "skills", "serve.py", "install.sh",
        "requirements-beta.lock", ".gitignore")
    git(owner.path, "commit", "-q", "-m", "this checkout")
    git(owner.path, "reset", "-q", "--hard")
    packages = "".join(f"import site; site.addsitedir({folder!r})\n" for folder in site.getsitepackages())
    bootstrap = f"PACKAGES = {packages!r}\n{QUICK_BOOTSTRAP}"
    (owner.path / "scripts" / "bootstrap.py").write_text(bootstrap, encoding="utf-8", newline="\n")
    git(owner.path, "commit", "-q", "-a", "-m", "an installer that downloads nothing")
    commit = git(owner.path, "rev-parse", "HEAD")

    status = tool.main(["--repo", str(owner.path)])
    said = capsys.readouterr()
    assert (status, said.err) == (0, "")
    assert "organisation, account, document and" in said.out
    assert f"commit {commit}\nready to tag\n" in said.out
