"""H043 — ``nerva desktop`` starts the installed desktop app and says whether it really came up.

The installed app here is a stand-in: a small program at the place where the real one is
installed, which leaves the same ownership record, prints the same lines and answers
``/readyz``. The real package is built, installed and started the same way by
``.github/workflows/desktop-native.yml``.
"""
from __future__ import annotations

import io
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path

import pytest

from agents.cli import desktop_launch, nerva
from agents.core import hub_process, uninstall
from tests.platform_marks import desktop_app_posix

ROOT = Path(__file__).resolve().parents[1]
APPIMAGE = "Nerva_0.9.2_amd64.AppImage"

FAKE_APP = r'''
import http.server, json, os, pathlib, sys, time
mode = os.environ["FAKE_APP"]
seen = pathlib.Path(os.environ["FAKE_SEEN"])
with seen.open("a", encoding="utf-8") as out:
    out.write(json.dumps({"argv": sys.argv, "pid": os.getpid(), "env": dict(os.environ)}) + "\n")
def say(line):
    print(line, file=sys.stderr, flush=True)
if mode == "handed-over":
    sys.exit(0)
if mode == "crash":
    say("error while loading shared libraries: libwebkit2gtk-4.1.so.0")
    sys.exit(127)
if mode == "refuses-checkout":
    say("Nerva hub: not starting one: /srv/nerva is not safe to run: /srv is writable by other users (group or world)")
    time.sleep(60)
    sys.exit(0)                     # it never goes on to serve: a copy the test missed ends by itself
if mode == "never-ready":
    time.sleep(60)
    sys.exit(0)
class Ready(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "15"); self.end_headers()
        self.wfile.write(b'{"ready": true}')
    def log_message(self, *a): pass
server = http.server.HTTPServer(("127.0.0.1", int(os.environ["FAKE_PORT"])), Ready)
data = pathlib.Path(os.environ["XDG_DATA_HOME"]) / "com.jarvis.hub"
data.mkdir(parents=True, exist_ok=True)
if mode != "external":
    (data / "hub-ownership.txt").write_text(
        f"version=1\npid={os.getpid()}\nstarted=1\nnonce={'a' * 32}\nexe=/x/python\nshell={os.getpid()}\n")
say("Nerva hub ready (already running)" if mode == "external" else "Nerva hub ready (started by this app)")
if mode == "no-window":
    time.sleep(0.5)                 # the app opens its windows after it called its hub ready
    say("HUD windows not opened: webview refused")
server.serve_forever()
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A home folder with the app installed in it, and a way to run ``nerva`` against it."""
    home = tmp_path / "home"
    port = _free_port()
    monkeypatch.setattr(desktop_launch, "HUB", ("127.0.0.1", port))
    monkeypatch.setattr(desktop_launch, "SETTLE_SECONDS", 0.1)
    monkeypatch.setattr(uninstall, "desktop_app_targets", _without_system(uninstall.desktop_app_targets, tmp_path))
    environ = {"HOME": str(home), "PATH": os.environ["PATH"], "DISPLAY": ":77", "JARVIS_HOME": str(tmp_path / "nerva"),
               "XDG_DATA_HOME": str(home / ".local/share"), "XDG_CONFIG_HOME": str(home / ".config"),
               "FAKE_APP": "ready", "FAKE_PORT": str(port), "FAKE_SEEN": str(tmp_path / "seen")}

    class Desk:
        env, app = environ, home / ".local/bin" / APPIMAGE

        def install(self, at: Path | None = None) -> Path:
            at = at or self.app
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(f"#!{sys.executable}\n{FAKE_APP}", encoding="utf-8")
            at.chmod(0o755)
            return at

        def run(self, *argv):
            out, err = io.StringIO(), io.StringIO()
            code = nerva.main(["desktop", *argv], context=nerva.Context(out=out, err=err, environ=self.env))
            return code, out.getvalue(), err.getvalue()

        def started(self) -> list[dict]:
            seen = Path(self.env["FAKE_SEEN"])
            return [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()] if seen.exists() else []

    desk = Desk()
    yield desk
    for one in desk.started():
        try:
            os.kill(one["pid"], signal.SIGKILL)
            os.waitpid(one["pid"], 0)
        except (ProcessLookupError, ChildProcessError):
            pass


def _without_system(real, tmp_path):
    """The real list of places, with this computer's own ``/usr`` and ``/Applications`` left out."""
    return lambda **kw: real(**{"system_root": tmp_path / "system", "platform": "linux", **kw})


# ── it starts, and it is really up ───────────────────────────────────────────


@desktop_app_posix
def test_nerva_desktop_starts_the_installed_app_and_reports_a_ready_hub(desk):
    desk.install()
    code, out, err = desk.run("--json")
    answer = json.loads(out)
    assert (code, err) == (0, "")
    assert answer["result"] == "ready" and answer["app"] == str(desk.app)
    assert answer["hub_started_by"] == "app"
    started, = desk.started()
    assert started["pid"] == answer["pid"] and started["argv"] == [str(desk.app)]
    # The app never searches for the installation: it is told which one this command belongs to.
    assert started["env"]["NERVA_DESKTOP_HUB_DIR"] == str(ROOT)


@desktop_app_posix
def test_the_app_outlives_the_command_and_its_terminal(desk):
    desk.install()
    code, out, _ = desk.run("--json")
    assert code == 0
    assert os.getsid(json.loads(out)["pid"]) != os.getsid(0)


@desktop_app_posix
def test_a_hub_that_ran_already_is_used_and_said_so(desk):
    desk.install()
    desk.env["FAKE_APP"] = "external"
    code, out, _ = desk.run()
    assert code == 0 and "was running already" in out and "keeps running when you quit the app" in out


@desktop_app_posix
def test_a_second_start_brings_the_running_copy_to_the_front(desk):
    desk.install()
    assert desk.run("--json")[0] == 0
    desk.env["FAKE_APP"] = "handed-over"
    code, out, _ = desk.run("--json")
    answer = json.loads(out)
    assert code == 0 and answer["result"] == "already_open"
    assert "pid" not in answer            # the process it started is gone; naming it would mislead


# ── which installation the app runs ──────────────────────────────────────────


@desktop_app_posix
def test_the_owners_own_choice_of_installation_is_kept(desk, tmp_path):
    desk.install()
    desk.env["NERVA_DESKTOP_HUB_DIR"] = "/srv/other"
    assert desk.run("--json")[0] == 0
    assert desk.started()[0]["env"]["NERVA_DESKTOP_HUB_DIR"] == "/srv/other"


@desktop_app_posix
def test_a_hub_dir_file_is_not_overruled(desk):
    desk.install()
    config = Path(desk.env["XDG_CONFIG_HOME"]) / "com.jarvis.hub"
    config.mkdir(parents=True)
    (config / "hub-dir.txt").write_text("/srv/other", encoding="utf-8")
    assert desk.run("--json")[0] == 0
    assert "NERVA_DESKTOP_HUB_DIR" not in desk.started()[0]["env"]


@desktop_app_posix
def test_the_app_is_given_the_named_profile_with_the_desktop_it_opens_on(desk, monkeypatch):
    from agents.core.paths import data_root

    desk.install()
    profile = data_root({**desk.env, "JARVIS_PROFILE": "studio"})
    profile.mkdir(parents=True)
    for name, value in desk.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(desktop_launch, "GUI_ENV", (*desktop_launch.GUI_ENV, "FAKE_APP", "FAKE_PORT", "FAKE_SEEN"))
    out = io.StringIO()
    code = nerva.main(["-p", "studio", "desktop", "--json"], context=nerva.Context(out=out, environ=desk.env))
    assert code == 0, out.getvalue()
    env = desk.started()[0]["env"]
    assert env["JARVIS_PROFILE"] == "studio" and env["DISPLAY"] == ":77"


@desktop_app_posix
@pytest.mark.parametrize("before", ["another-hub", "open-app", "late-hub"])
def test_a_hub_of_another_profile_is_never_reported_as_the_named_one(desk, monkeypatch, before):
    """The app takes whatever hub answers on its port; the owner asked for this profile's data."""
    from agents.core.paths import data_root

    desk.install()
    data_root({**desk.env, "JARVIS_PROFILE": "studio"}).mkdir(parents=True)
    if before != "late-hub":
        assert desk.run("--json")[0] == 0          # the hub, and the app, of the default profile
    if before == "open-app":                       # its hub was not up yet when the command looked
        first = [True]
        real = desktop_launch._not_ours
        monkeypatch.setattr(desktop_launch, "_not_ours", lambda root: not first.pop() if first else real(root))
    desk.env["FAKE_APP"] = "handed-over" if before == "open-app" else "external"
    for name, value in desk.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(desktop_launch, "GUI_ENV", (*desktop_launch.GUI_ENV, "FAKE_APP", "FAKE_PORT", "FAKE_SEEN"))
    already, out = len(desk.started()), io.StringIO()
    code = nerva.main(["-p", "studio", "desktop", "--json"], context=nerva.Context(out=out, environ=desk.env))
    answer = json.loads(out.getvalue())
    assert code == 1 and answer["result"] == "hub_of_another_profile" and "studio" in answer["reason"]
    assert len(desk.started()) - already == (before != "another-hub")      # known before: nothing was started


@desktop_app_posix
def test_a_hub_of_another_folder_is_used_and_told_apart_from_this_one(desk, monkeypatch):
    desk.install()
    desk.env["FAKE_APP"] = "external"
    assert f"not the hub of {desk.env['JARVIS_HOME']}" in desk.run()[1]
    monkeypatch.setattr(hub_process, "look", lambda root: hub_process.Hub(
        hub_process.READY, "", pid=9, host="127.0.0.1", port=desktop_launch.HUB[1], run={}))
    desk.env["FAKE_APP"] = "handed-over"
    code, out, _ = desk.run()
    assert code == 0 and "not the hub of" not in out


# ── it does not come up: the reason has a name, and nothing pretends ─────────


@desktop_app_posix
def test_an_app_that_ends_at_once_is_a_named_failure_with_its_log(desk):
    desk.install()
    desk.env["FAKE_APP"] = "crash"
    code, out, _ = desk.run("--json")
    answer = json.loads(out)
    assert code == 1 and answer["result"] == "app_ended" and answer["status"] == 127
    assert any("libwebkit2gtk" in line for line in answer["output"])
    assert "libwebkit2gtk" in Path(answer["log"]).read_text(encoding="utf-8")


@desktop_app_posix
def test_an_installation_the_app_will_not_run_is_said_in_its_own_words(desk):
    desk.install()
    desk.env["FAKE_APP"] = "refuses-checkout"
    code, _, err = desk.run("--timeout", "20")
    assert code == 1 and "writable by other users" in err and "nerva hub start" in err


@desktop_app_posix
def test_a_window_that_did_not_open_is_not_called_ready(desk, monkeypatch):
    monkeypatch.setattr(desktop_launch, "SETTLE_SECONDS", 1.5)
    desk.install()
    desk.env["FAKE_APP"] = "no-window"
    code, out, _ = desk.run("--json")
    assert code == 1 and json.loads(out)["result"] == "window_not_opened"


@desktop_app_posix
def test_a_hub_that_never_answers_ends_the_wait_and_says_the_app_is_open(desk):
    desk.install()
    desk.env["FAKE_APP"] = "never-ready"
    code, out, _ = desk.run("--json", "--timeout", "1")
    answer = json.loads(out)
    assert code == 1 and answer["result"] == "not_ready_in_time" and answer["pid"] == desk.started()[0]["pid"]


@desktop_app_posix
def test_a_hub_on_another_port_is_named_because_the_app_knows_only_one(desk, monkeypatch):
    desk.install()
    desk.env["FAKE_APP"] = "never-ready"
    monkeypatch.setattr(hub_process, "look", lambda root: hub_process.Hub(
        hub_process.READY, "", pid=9, host="127.0.0.1", port=8099, run={}))
    code, out, _ = desk.run("--json", "--timeout", "20")
    answer = json.loads(out)
    assert code == 1 and answer["result"] == "hub_on_another_port" and "8099" in answer["reason"]
    assert desk.started() == []           # known before anything was started


@desktop_app_posix
def test_no_wait_starts_it_and_claims_no_more(desk):
    desk.install()
    desk.env["FAKE_APP"] = "never-ready"
    code, out, _ = desk.run("--no-wait", "--json")
    assert code == 0 and json.loads(out)["result"] == "started"
    until = time.monotonic() + 20                  # the command did not wait, so the test does, to end what it started
    while not desk.started() and time.monotonic() < until:
        time.sleep(0.05)
    assert desk.started()


# ── nothing to start ─────────────────────────────────────────────────────────


def test_without_an_installed_app_nothing_starts_and_every_place_is_named(desk):
    code, out, _ = desk.run("--json")
    answer = json.loads(out)
    assert code == 1 and answer["result"] == "not_installed" and desk.started() == []
    assert any(place.endswith("usr/bin/jarvis-hub-desktop") for place in answer["looked_at"])
    assert any(".local/bin" in place for place in answer["looked_at"])
    assert "desktop/README.md" in answer["reason"]


@desktop_app_posix
def test_a_build_in_the_checkout_is_started_only_when_asked_for(desk, tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    built = desk.install(checkout / "desktop/src-tauri/target/release/jarvis-hub-desktop")
    monkeypatch.setattr(desktop_launch, "_repo", lambda: checkout)
    code, _, err = desk.run()
    assert code == 1 and "nerva desktop --source" in err and desk.started() == []
    code, out, _ = desk.run("--source", "--json")
    assert code == 0 and json.loads(out)["app"] == str(built)
    # A folder without serve.py is no installation, so the app is not pointed at it.
    assert "NERVA_DESKTOP_HUB_DIR" not in desk.started()[0]["env"]


@desktop_app_posix
def test_an_app_kept_elsewhere_can_be_named(desk, tmp_path):
    named = desk.install(tmp_path / "apps" / "My Nerva.AppImage")
    code, out, _ = desk.run("--app", str(named), "--json")
    assert code == 0 and json.loads(out)["app"] == str(named)
    code, out, _ = desk.run("--app", str(tmp_path / "nothing"), "--json")
    assert code == 1 and json.loads(out)["result"] == "not_installed"


def test_without_a_screen_the_app_is_not_started(desk, monkeypatch):
    monkeypatch.setattr(desktop_launch, "_platform", lambda: "linux")
    desk.install()
    desk.env.pop("DISPLAY")
    code, out, _ = desk.run("--json")
    assert code == 1 and json.loads(out)["result"] == "no_screen" and desk.started() == []


@pytest.mark.parametrize(("platform", "app", "program"), [
    ("darwin", "Applications/Nerva.app", "Contents/MacOS/jarvis-hub-desktop"),
    ("win32", "AppData/Local/Nerva", "jarvis-hub-desktop.exe"),
    ("linux", ".local/bin/Nerva_1.0.0_aarch64.AppImage", ""),
])
def test_the_program_inside_an_installed_app_is_found_on_each_system(tmp_path, platform, app, program):
    installed = tmp_path / app
    target = installed / program if program else installed
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    target.chmod(0o755)
    found = desktop_launch.find_app({}, platform=platform, home=tmp_path, system_root=tmp_path / "none", app_root=tmp_path)
    assert found.program == target


def test_of_several_appimages_the_newest_is_started(tmp_path):
    folder = tmp_path / "Applications"
    folder.mkdir()
    where = {"platform": "linux", "home": tmp_path, "system_root": tmp_path / "system", "app_root": tmp_path}
    for name in ("jarvis-hub_0.9.1", "Nerva_0.9.2", "Nerva_0.10.0", "Nerva_1.0.0"):       # each newer than the ones before
        (folder / f"{name}_amd64.AppImage").write_bytes(b"x")
        assert desktop_launch.find_app({}, **where).program.name == f"{name}_amd64.AppImage"
    package = tmp_path / "system/usr/bin/jarvis-hub-desktop"
    package.parent.mkdir(parents=True)
    package.write_bytes(b"x")
    assert desktop_launch.find_app({}, **where).program == package


def test_status_and_grant_still_answer_under_the_same_verb(desk):
    code, out, _ = desk.run("status", "--json")
    assert "steps" in json.loads(out)
    assert desk.run("grant", "nothing-such")[0] == 2
    assert desk.started() == []


# ── uninstall looks for the same app ─────────────────────────────────────────


def test_uninstall_finds_the_appimage_and_the_launcher_under_the_name_they_have_now(tmp_path):
    apps, launchers = tmp_path / "Applications", tmp_path / ".local/share/applications"
    apps.mkdir()
    launchers.mkdir(parents=True)
    for name in (APPIMAGE, "jarvis-hub_0.9.0_amd64.AppImage", "Nervana_1.0_amd64.AppImage", "nerva-notes.AppImage"):
        (apps / name).write_bytes(b"x")
    for name in ("appimagekit_0123abcd-Nerva.desktop", "nerva-notes.desktop"):
        (launchers / name).write_text("[Desktop Entry]", encoding="utf-8")
    rows = [Path(row["path"]).name for row in uninstall.desktop_app_targets(
        platform="linux", home=tmp_path, environ={}, system_root=tmp_path / "none", app_root=tmp_path)
        if row["exists"] and row["role"] in ("app", "integration")]
    assert sorted(rows) == sorted([APPIMAGE, "jarvis-hub_0.9.0_amd64.AppImage", "appimagekit_0123abcd-Nerva.desktop"])


def test_the_lines_the_command_waits_for_are_the_ones_the_app_prints():
    said = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "desktop/src-tauri/src").glob("*.rs"))
    for line in (desktop_launch.READY_LINE, desktop_launch.NOT_READY_LINE, desktop_launch.NO_START_LINE,
                 desktop_launch.NO_WINDOW_LINE):
        assert f'"{line}' in said
