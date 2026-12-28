"""H044 — the owner is walked to the permission, and afterwards Nerva shows that it really sees.

The drivers are the real ones for macOS, Linux and Windows; only the operating system under them is
a stand-in. The same on a real Linux desktop: ``test_h043_h044_desktop_native.py``.
"""
from __future__ import annotations

import base64
import io
import json
import sys
from types import SimpleNamespace

import pytest
from PIL import Image

from agents.cli import desktop_guide, nerva
from agents.cli.client import HubError, HubUnavailable
from agents.core import desktop_access, desktop_setup
from agents.core import host_probe as hp
from agents.core.desktop_drivers import DriverUnavailable, linux, macos
from agents.core.desktop_drivers import platform as chooser
from agents.core.desktop_drivers.capture import capture

ADMIN = {"X-Admin-Token": "owner-test-token"}
REAL_PROBE = hp.probe_host
PRIVATE = "Salary negotiation - draft"
MAC_LIBRARIES = ("pyobjc", "mss")


def picture(*, flat=False) -> bytes:
    image = Image.new("RGB", (64, 40), (0, 0, 0))
    if not flat:
        image.putpixel((3, 3), (200, 10, 10))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def mac_probe(*, accessibility=True, screen=True, libraries=MAC_LIBRARIES):
    return REAL_PROBE(
        {}, lambda name: object() if name in [hp.DEP_MODULES[one] for one in libraries] else None,
        {"ax_is_process_trusted": lambda: accessibility, "cg_preflight_screen_capture": lambda: screen,
         "process_elevated": lambda: False}, sys_platform="darwin")


class Mac:
    """macOS as the driver meets it: the accessibility calls and the screen."""

    def __init__(self, monkeypatch):
        self.names, self.image, self.asked, self.probe = [PRIVATE, "Save"], picture(), [], mac_probe()
        services = SimpleNamespace(
            AXUIElementCopyAttributeValue=lambda element, name, _: (0, element if name == "AXTitle" else None),
            AXUIElementPerformAction=lambda *a: self.asked.append("press"),
            AXUIElementSetAttributeValue=lambda *a: self.asked.append("type"))

        def elements():
            self.asked.append("read")
            return [(driver._describe(services, name), name) for name in self.names]

        def shoot():
            self.asked.append("picture")
            return self.image

        driver = macos.MacDesktopDriver(services=services, app_elements=elements, capture_fn=shoot)
        monkeypatch.setattr(chooser, "_adapter", lambda name: lambda locator=None: driver)
        monkeypatch.setattr(hp, "probe_host", lambda *a, **k: self.probe)


@pytest.fixture
def mac(monkeypatch):
    return Mac(monkeypatch)


class Terminal(io.StringIO):
    def isatty(self):
        return True


def run(*argv, hub=None, typed=None, environ=None):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(out=out, err=err, environ={"TERM_PROGRAM": "Apple_Terminal", **(environ or {})},
                        inp=io.StringIO() if typed is None else Terminal(typed), client_factory=lambda environ: hub or NoHub())
    code = nerva.main(["desktop", *argv], context=ctx)
    return code, out.getvalue(), err.getvalue()


class NoHub:
    def get(self, path):
        raise HubUnavailable("http://127.0.0.1:8080", "refused")


# ── a permission that is on is not yet a screen that is seen ─────────────────


def test_a_granted_flag_with_a_blank_capture_is_not_effective_access(mac):
    mac.image = picture(flat=True)
    code, out, _ = run("verify", "--here", "--json")
    answer = json.loads(out)
    look, shot = answer["checks"]
    assert code == 1 and answer["effective"] is False
    assert look["state"] == "effective" and (shot["state"], shot["reason"]) == ("refused", "blank_picture")
    assert "Screen Recording" in shot["hint"]


def test_a_screen_that_is_read_and_pictured_is_effective_and_nothing_of_it_is_told(mac):
    code, out, err = run("verify", "--here", "--json")
    assert code == 0 and json.loads(out)["effective"] is True
    text = run("verify", "--here")[1]
    assert "This terminal can see the screen" in text and "2 in sight" in text
    for said in (out, err, text):
        assert "Salary" not in said and base64.b64encode(mac.image).decode()[:24] not in said


def test_the_check_reads_and_takes_a_picture_and_can_do_nothing_else(mac):
    run("verify", "--here")
    assert mac.asked == ["read", "picture"]
    assert set(desktop_access.LOOKS) == {"observe", "screenshot"}


@pytest.mark.parametrize(("screen", "states", "touched"), [
    (False, ["refused", "refused"], []),        # the operator uses no driver at all without it
    (None, ["effective", "unknown"], ["read"]),
])
def test_a_permission_macos_does_not_confirm_is_never_tried(mac, screen, states, touched):
    """Trying is what makes macOS put its own question on the owner's screen."""
    mac.probe = mac_probe(screen=screen)
    code, out, _ = run("verify", "--here", "--json")
    checks = json.loads(out)["checks"]
    assert code == 1 and [one["state"] for one in checks] == states and mac.asked == touched
    assert checks[1]["reason"] == "screen_recording_permission_missing"


@pytest.mark.parametrize(("names", "state", "reason"), [
    ([], "unknown", "nothing_in_sight"), (["", " "], "unknown", "nothing_in_sight"), (["x"] * 300, "effective", "")])
def test_an_empty_window_proves_nothing_and_a_crowded_one_does(mac, names, state, reason):
    mac.names = names
    look = json.loads(run("verify", "--here", "--json")[1])["checks"][0]
    assert (look["state"], look["reason"]) == (state, reason)


@pytest.mark.parametrize("image", [b"not a picture", picture()[:60], b""])
def test_bytes_that_are_no_picture_are_not_a_yes(mac, image):
    mac.image = image
    shot = json.loads(run("verify", "--here", "--json")[1])["checks"][1]
    assert shot["state"] == "refused" and shot["reason"] == "unreadable_picture"


def test_windows_needs_its_switches_before_anything_is_looked_at(monkeypatch):
    for name in ("JARVIS_DESKTOP_HOST", "NERVA_DESKTOP_HOST"):
        monkeypatch.setenv(name, "")
    probe = hp.HostProbe(platform="windows", deps={name: name == "pywinauto" for name in hp.DEP_NAMES},
                         permissions={"process_elevated": False})
    monkeypatch.setattr(hp, "probe_host", lambda *a, **k: probe)
    code, out, _ = run("verify", "--here", "--json")
    assert code == 1 and {one["reason"] for one in json.loads(out)["checks"]} == {"desktop_host_disabled"}


# ── the guide ────────────────────────────────────────────────────────────────


class Hub:
    """A running hub whose macOS changes its answers as the owner goes along."""

    def __init__(self, *plans, effective=True):
        self.plans = [desktop_setup.plan(one).to_dict() for one in plans]
        self.looked, self.checked, self.effective = 0, 0, effective

    def get(self, path):
        assert path == "/api/host/probe"
        plan = self.plans[min(self.looked, len(self.plans) - 1)]
        self.looked += 1
        return {"probed": True, "setup": plan}

    def post(self, path, body=None, timeout=None):
        assert path == "/api/host/desktop-access"
        self.checked += 1
        state = "effective" if self.effective else "refused"
        return {"effective": self.effective, "platform": "macos", "checks": [
            {"key": "observe", "title": "Reading the controls in sight", "state": state, "reason": "", "detail": "", "hint": ""}]}


@pytest.fixture
def opened(monkeypatch):
    """The settings pages that were opened."""
    pages = []
    monkeypatch.setattr(desktop_guide, "_run", lambda argv, **kw: pages.append(argv))
    monkeypatch.setattr(desktop_guide, "LOOK_EVERY", 0.0)
    return pages


NEITHER = {"accessibility": False, "screen": False}


def test_setup_opens_each_page_waits_for_the_system_and_ends_with_the_proof(opened):
    hub = Hub(mac_probe(**NEITHER), mac_probe(**NEITHER), mac_probe(**NEITHER), mac_probe(screen=False), mac_probe(screen=False),
              mac_probe())
    code, out, _ = run("setup", hub=hub, typed="\ny\n")
    assert code == 0, out
    assert [argv[1].rsplit("?", 1)[1] for argv in opened] == ["Privacy_Accessibility", "Privacy_ScreenCapture"]
    assert out.index("Accessibility permission") < out.index("Screen Recording permission") < out.index("Nerva can see this screen now")
    assert "the program that started the hub" in out and "add it with +" in out
    assert hub.checked == 1


def test_permissions_on_paper_that_do_not_work_are_not_a_success(opened):
    code, out, _ = run("setup", hub=Hub(mac_probe(), effective=False))
    assert code == 1 and "Nerva cannot use this screen yet" in out and opened == []


def test_a_permission_that_does_not_arrive_ends_the_wait_with_what_to_do(opened):
    hub = Hub(mac_probe(screen=False))
    code, out, _ = run("setup", "--yes", "--wait", "0", hub=hub)
    assert code == 1 and len(opened) == 1 and hub.checked == 0
    assert "when it starts again" in out and "nerva hub restart" in out


@pytest.mark.parametrize("typed", [None, "n\n", ""])
def test_without_a_yes_no_page_opens(opened, typed):
    code, out, _ = run("setup", hub=Hub(mac_probe(screen=False)), typed=typed)
    assert code == 1 and opened == [] and "By hand: System Settings" in out


def test_a_missing_library_is_shown_as_lines_to_type_and_never_installed(opened):
    code, out, _ = run("setup", "--yes", hub=Hub(mac_probe(libraries=("pyobjc",))))
    assert code == 1 and opened == []
    assert ".venv/bin/python -m pip install mss==" in out and "pyobjc-framework" not in out


def test_without_a_hub_the_terminal_is_asked_and_named(mac, monkeypatch):
    """A new process looks each time: macOS keeps its first answer for as long as a program runs."""
    answers = [desktop_setup.plan(mac_probe()).to_dict(), {"effective": True, "platform": "macos", "checks": [
        {"key": "observe", "title": "x", "state": "effective", "reason": "", "detail": "", "hint": ""}]}]
    started = []

    def fresh(argv, **kw):
        started.append(argv)
        return SimpleNamespace(stdout=json.dumps(answers[len(started) - 1]).encode())

    monkeypatch.setattr(desktop_guide, "_run", fresh)
    code, out, _ = run("setup")
    assert code == 0 and "this terminal (not the hub)" in out and "The hub may still have to be given the same" in out
    assert [argv[0] for argv in started] == [sys.executable] * 2 and [argv[4] for argv in started] == ["status", "verify"]
    assert "Apple_Terminal" in desktop_guide._Here(nerva.Context(environ={"TERM_PROGRAM": "Apple_Terminal"})).grantee


@pytest.mark.parametrize("action", ["setup", "verify"])
def test_the_screen_of_a_hub_on_another_computer_is_not_guided_from_here(opened, action):
    hub = Hub(mac_probe(**NEITHER))
    code, _, err = run(action, hub=hub, environ={"NERVA_HUB_URL": "https://studio.example"})
    assert code == 2 and "another computer" in err and hub.looked == 0 and opened == []


def test_an_older_hub_is_said_and_a_refused_sign_in_is_not_taken_for_no_hub():
    class Old:
        def get(self, path):
            return {"probed": True}

    class Locked:
        def get(self, path):
            raise HubError(401, "unauthorized")

        url = "http://127.0.0.1:8080"

    code, _, err = run("verify", hub=Old())
    assert code == 1 and "older version" in err
    assert run("verify", "--json", hub=Locked())[0] not in (0, 1)


def test_a_mac_with_everything_given_is_ready_on_its_real_facts():
    """The probe reported no elevation for macOS, so no Mac could ever come out ready."""
    assert desktop_setup.plan(mac_probe()).ready is True


# ── the hub looks for itself ─────────────────────────────────────────────────


@pytest.fixture
def hub_client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.routers import host_probe as route

    for name in ("JARVIS_DESKTOP_HOST", "JARVIS_DESKTOP_ISOLATED", "JARVIS_UNIFIED_ACTION_API", "JARVIS_ACTION_KERNEL"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    orch = SimpleNamespace(autonomy=SimpleNamespace(policy=AutonomyPolicy()), kill_switch=None)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(route, "_probe", lambda: hp.probe_host())
    return SimpleNamespace(web=TestClient(web.app), orch=orch)


def test_the_hub_proves_its_own_access_through_the_kernel(mac, hub_client):
    answer = hub_client.web.post("/api/host/desktop-access", headers=ADMIN)
    assert answer.status_code == 200 and answer.json()["effective"] is True
    assert "Salary" not in answer.text and "image" not in answer.text
    assert mac.asked == ["read", "picture"]


def test_the_probe_page_carries_the_same_steps_the_terminal_shows(mac, hub_client):
    mac.probe = mac_probe(screen=False)
    setup = hub_client.web.get("/api/host/probe", headers=ADMIN).json()["setup"]
    assert setup["blocking"] == "screen_recording" and [s["key"] for s in setup["steps"]][0] == "display"


@pytest.mark.parametrize(("off", "reason"), [
    ("JARVIS_DESKTOP_HOST", "desktop_host_disabled"), ("JARVIS_DESKTOP_ISOLATED", "desktop_host_disabled"),
    ("JARVIS_UNIFIED_ACTION_API", "unified_action_api_disabled"), ("JARVIS_ACTION_KERNEL", "action_kernel_disabled")])
def test_a_switch_that_is_off_keeps_the_hub_from_looking(mac, hub_client, monkeypatch, off, reason):
    monkeypatch.setenv(off, "0")
    answer = hub_client.web.post("/api/host/desktop-access", headers=ADMIN).json()
    assert answer["effective"] is False and mac.asked == []
    assert {one["reason"] for one in answer["checks"]} == {reason} and "restart" in answer["checks"][0]["hint"]


def test_the_check_is_the_owners_alone_and_a_kernel_without_policy_refuses(mac, hub_client):
    assert hub_client.web.post("/api/host/desktop-access").status_code in (401, 403)
    hub_client.orch.autonomy = None
    answer = hub_client.web.post("/api/host/desktop-access", headers=ADMIN).json()
    assert answer["effective"] is False and mac.asked == []


def test_stop_all_agents_holds_the_check_back_too(mac, hub_client, tmp_path):
    from agents.core.security.capability import KillSwitch

    hub_client.orch.kill_switch = KillSwitch(tmp_path / "stop.json")
    hub_client.orch.kill_switch.engage(reason="stop")
    answer = hub_client.web.post("/api/host/desktop-access", headers=ADMIN).json()
    assert answer["effective"] is False and mac.asked == [] and "own rules" in answer["checks"][0]["hint"]


# ── a picture on X11 needs no extra library ──────────────────────────────────


def test_x11_takes_its_picture_with_pillow_when_mss_is_absent(monkeypatch):
    from PIL import ImageGrab

    asked = {}
    monkeypatch.setitem(sys.modules, "mss", None)
    monkeypatch.setattr(ImageGrab, "grab", lambda **kw: asked.update(kw) or Image.new("RGB", (4, 4), "red"))
    assert linux.LinuxDesktopDriver(platform="linux-x11")._screenshot().startswith(b"\x89PNG")
    assert asked == {"xdisplay": ""}           # the X server itself; no screenshot program that leaves a file
    with pytest.raises(DriverUnavailable):
        capture("macos")        # there Pillow would go through a file, so mss stays needed
