"""H089 — the gateway process under a service manager.

What the owner can do and observe:

* every refused configuration that no restart can cure leaves with 78, which the shipped
  units do not respawn on: a boot guard (open bind without a token, an unguarded channel, a
  mistyped posture flag, a guard in the lifespan that uvicorn swallowed), a refused profile;
  a ``.env`` refusal is retried once and is 78 when it repeats;
* under the launchd agent (no "do not restart on 78" there) a permanent refusal leaves 0;
* ``nerva service install|uninstall|show`` writes a systemd user unit or a launchd agent
  for this checkout, never replaces or follows a file it did not write, and only runs fixed
  manager commands when asked (``--now``).
"""
from __future__ import annotations

import io
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli import service_install as si
from agents.core import boot_guards, boot_refusal
from agents.core.env_alias import ConfigurationRefused

# ── exit 78 ──────────────────────────────────────────────────────────────────────

def test_an_open_bind_without_a_token_is_a_permanent_refusal(monkeypatch):
    for name in ("JARVIS_USER_TOKEN", "JARVIS_ADMIN_TOKEN", "NERVA_USER_TOKEN", "NERVA_ADMIN_TOKEN",
                 "JARVIS_ALLOW_INSECURE_BIND", "NERVA_ALLOW_INSECURE_BIND"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as stopped:
        boot_guards.assert_safe_bind("0.0.0.0")
    assert isinstance(stopped.value, ConfigurationRefused)
    assert stopped.value.exit_status == 78
    assert "without authentication" in str(stopped.value.code)   # the old text, unchanged
    assert boot_guards.last_refusal() is stopped.value


def test_a_mistyped_posture_flag_is_a_permanent_refusal():
    with pytest.raises(ConfigurationRefused) as stopped:
        boot_guards.assert_parseable_posture_flags({"JARVIS_CHANNEL_OPEN": "maybe"})
    assert stopped.value.exit_status == 78


def test_a_plain_systemexit_from_a_lifespan_guard_becomes_permanent(monkeypatch):
    import agents.core.proxy_trust as proxy_trust

    def refuse(*_a, **_k):
        raise SystemExit("Refusing to start: JARVIS_TRUSTED_PROXIES is not a CIDR list")

    monkeypatch.setattr(proxy_trust, "assert_parseable_trusted_proxies", refuse)
    monkeypatch.setattr(boot_guards, "assert_parseable_posture_flags", lambda *a, **k: None)
    with pytest.raises(ConfigurationRefused) as stopped:
        boot_guards.enforce_boot_posture()
    assert stopped.value.exit_status == 78
    assert "TRUSTED_PROXIES" in str(stopped.value)
    assert boot_guards.last_refusal() is stopped.value


def test_a_numeric_systemexit_passes_through_unchanged(monkeypatch):
    def stop():
        raise SystemExit(3)

    with pytest.raises(SystemExit) as stopped:
        boot_guards._permanent_refusals(stop)()
    assert not isinstance(stopped.value, ConfigurationRefused) and stopped.value.code == 3


def test_a_dotenv_refusal_is_retried_then_permanent_once_it_persists(tmp_path):
    marker = tmp_path / "boot-refusal.json"
    refused = ConfigurationRefused("JARVIS_HOME in .env names ${UNSET}", permanent=False)
    assert boot_refusal.exit_status(refused, path=marker, now=1000.0, wrapper="") == 1
    assert boot_refusal.exit_status(refused, path=marker, now=1060.0, wrapper="") == 78   # 60 s on
    other = ConfigurationRefused("another refusal", permanent=False)
    assert boot_refusal.exit_status(other, path=marker, now=1070.0, wrapper="") == 1
    # outside the window it is a fresh, retried refusal again
    assert boot_refusal.exit_status(other, path=marker, now=1070.0 + 3600, wrapper="") == 1
    # a start that got past the configuration forgets it
    boot_refusal.clear(marker)
    assert not marker.exists()
    assert boot_refusal.exit_status(other, path=marker, now=9000.0, wrapper="") == 1
    assert "another refusal" not in marker.read_text()     # only a digest is kept


def test_a_permanent_refusal_never_touches_the_marker(tmp_path):
    marker = tmp_path / "boot-refusal.json"
    assert boot_refusal.exit_status(ConfigurationRefused("x", permanent=True), path=marker, wrapper="") == 78
    assert not marker.exists()


def test_a_corrupt_or_linked_marker_is_ignored(tmp_path):
    marker = tmp_path / "boot-refusal.json"
    marker.write_text("{not json")
    assert boot_refusal.exit_status(ConfigurationRefused("y"), path=marker, now=5.0, wrapper="") == 1
    target = tmp_path / "elsewhere.json"
    target.write_text('{"digest": "x", "at": 5}')
    marker.unlink()
    marker.symlink_to(target)
    assert boot_refusal.exit_status(ConfigurationRefused("y"), path=marker, now=6.0, wrapper="") == 1


def test_under_launchd_a_permanent_refusal_leaves_zero(tmp_path):
    assert boot_refusal.exit_status(ConfigurationRefused("z", permanent=True),
                                    path=tmp_path / "m.json", wrapper="launchd") == 0
    assert boot_refusal.exit_status(ConfigurationRefused("z", permanent=True),
                                    path=tmp_path / "m.json", wrapper="nssm") == 78


def test_a_server_whose_lifespan_refused_leaves_78(monkeypatch, tmp_path):
    import serve

    monkeypatch.setattr(serve, "_restart_path", lambda environ=None: None)
    monkeypatch.setattr(boot_refusal, "_marker", lambda path: tmp_path / "m.json")
    monkeypatch.delenv("NERVA_SERVICE_WRAPPER", raising=False)

    class _Refused:
        started = False

        def run(self):
            boot_guards._refuse("Refusing to start: the telegram bot would answer any sender.")

    with pytest.raises(SystemExit) as stopped:
        serve.run_server(_Refused())
    assert stopped.value.code == 78

    class _Crashed:
        started = False

        def run(self):
            boot_guards._LAST_REFUSAL.clear()

    with pytest.raises(SystemExit) as stopped:
        serve.run_server(_Crashed())
    assert stopped.value.code == serve.STARTUP_FAILED_EXIT


# ── nerva service ────────────────────────────────────────────────────────────────

ROOT = Path("/opt/my nerva/50%off")
ROOT_OK = Path(__file__).resolve().parents[1]
_POSIX_SERVICE_UNIT = pytest.mark.skipif(
    os.name != "posix",
    reason="windows-lane install-ownership: systemd and launchd per-user service units are POSIX only",
)


@_POSIX_SERVICE_UNIT
def test_the_user_unit_quotes_paths_and_does_not_restart_on_78():
    unit = si.systemd_user_unit("/opt/my nerva/.venv/bin/py$thon", ROOT)
    assert "RestartPreventExitStatus=78" in unit and "Restart=on-failure" in unit
    assert "Type=notify" in unit and "WantedBy=default.target" in unit
    assert 'ExecStart="/opt/my nerva/.venv/bin/py$$thon" "/opt/my nerva/50%%off/serve.py"' in unit
    assert "WorkingDirectory=/opt/my nerva/50%%off" in unit
    assert si.MARKER in unit


def test_a_control_character_in_a_path_is_refused():
    with pytest.raises(si.ServiceError):
        si.systemd_user_unit("/usr/bin/python3", Path("/opt/x\nExecStartPre=/bin/rm"))


@_POSIX_SERVICE_UNIT
def test_the_launchd_agent():
    data = plistlib.loads(si.launchd_plist("/usr/bin/python3", ROOT, Path("/data/logs")))
    assert data["Label"] == si.LAUNCHD_LABEL
    assert data["ProgramArguments"] == ["/usr/bin/python3", str(ROOT / "serve.py")]
    assert data["KeepAlive"] == {"SuccessfulExit": False} and data["RunAtLoad"] is True
    assert data["EnvironmentVariables"] == {"NERVA_SERVICE_WRAPPER": "launchd"}
    assert data["StandardErrorPath"] == "/data/logs/service.err.log"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    monkeypatch.delenv("NERVA_PROFILE", raising=False)
    # Unit ownership tests format service-manager commands but never invoke a
    # host service. Keep that formatting independent of the CI image packages.
    monkeypatch.setattr("agents.core.service_status.systemctl_path", lambda **_: "/usr/bin/systemctl")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "serve.py").write_text("# hub\n")
    return tmp_path, checkout


def _ctx(environ=None):
    out, err = io.StringIO(), io.StringIO()
    ctx = SimpleNamespace(environ=environ if environ is not None else dict(os.environ), out=out, err=err,
                          say=lambda text="": out.write(text + "\n"))
    return ctx


def _ns(action, **kw):
    return SimpleNamespace(action=action, dry_run=kw.get("dry_run", False), force=kw.get("force", False),
                           now=kw.get("now", False), name=kw.get("name"))


@_POSIX_SERVICE_UNIT
def test_install_show_uninstall_on_linux(home, monkeypatch):
    tmp, checkout = home
    ran = []

    def runner(argv):
        ran.append(argv)
        return 0, ""

    ctx = _ctx()
    assert si.run(_ns("install", dry_run=True, now=True), ctx, platform="linux", python="/usr/bin/python3",
                  root=checkout, runner=runner) == 0
    unit = tmp / ".config/systemd/user/jarvis-hub.service"
    assert not unit.exists() and ran == []
    assert "would run: /usr/bin/systemctl --user enable --now jarvis-hub.service" in ctx.out.getvalue()

    ctx = _ctx()
    assert si.run(_ns("install", now=True), ctx, platform="linux", python="/usr/bin/python3",
                  root=checkout, runner=runner) == 0
    assert unit.is_file() and oct(unit.stat().st_mode & 0o777) == "0o644"
    assert ran == [["/usr/bin/systemctl", "--user", "daemon-reload"],
                   ["/usr/bin/systemctl", "--user", "enable", "--now", "jarvis-hub.service"]]
    assert "enable-linger" in ctx.out.getvalue()

    ctx = _ctx()
    si.run(_ns("show"), ctx, platform="linux", runner=runner, root=checkout)
    assert "installed:" in ctx.out.getvalue()

    ran.clear()
    ctx = _ctx()
    assert si.run(_ns("uninstall"), ctx, platform="linux", runner=runner, root=checkout) == 0
    assert not unit.exists()
    assert ran[0] == ["/usr/bin/systemctl", "--user", "disable", "--now", "jarvis-hub.service"]


@_POSIX_SERVICE_UNIT
def test_install_refuses_a_foreign_file_and_a_link(home, monkeypatch):
    tmp, checkout = home
    unit = tmp / ".config/systemd/user/jarvis-hub.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/somebody/else\n")
    ctx = _ctx()
    assert si.run(_ns("install"), ctx, platform="linux", python="/usr/bin/python3", root=checkout) == 1
    assert "was not written by this command" in ctx.err.getvalue()
    assert unit.read_text() == "[Service]\nExecStart=/somebody/else\n"
    ctx = _ctx()
    assert si.run(_ns("uninstall"), ctx, platform="linux", root=checkout) == 1 and unit.exists()
    # --force replaces it
    assert si.run(_ns("install", force=True), _ctx(), platform="linux", python="/usr/bin/python3",
                  root=checkout) == 0
    assert si.MARKER in unit.read_text()

    unit.unlink()
    victim = tmp / "victim"
    victim.write_text("keep")
    unit.symlink_to(victim)
    ctx = _ctx()
    assert si.run(_ns("install", force=True), ctx, platform="linux", python="/usr/bin/python3",
                  root=checkout) == 1
    assert "is a link" in ctx.err.getvalue() and victim.read_text() == "keep"


@_POSIX_SERVICE_UNIT
def test_install_on_macos_writes_the_agent(home):
    tmp, checkout = home
    ctx = _ctx()
    assert si.run(_ns("install"), ctx, platform="darwin", python="/usr/bin/python3", root=checkout) == 0
    plist = tmp / "Library/LaunchAgents/ai.nerva.hub.plist"
    data = plistlib.loads(plist.read_bytes())
    assert data["WorkingDirectory"] == str(checkout)
    assert (tmp / "data" / "logs").is_dir()
    assert "launchctl bootstrap gui/" in ctx.out.getvalue()


def test_a_profile_without_a_port_and_a_windows_without_tasks_are_refused(home):
    """H016: a profile has a service of its own, on a port of its own (tests/test_h016_service_lifecycle.py)."""
    _tmp, checkout = home
    ctx = _ctx({**os.environ, "JARVIS_PROFILE": "work"})
    assert si.run(_ns("install"), ctx, platform="linux", python="/usr/bin/python3", root=checkout) == 1
    assert "add --port PORT" in ctx.err.getvalue()
    ctx = _ctx()
    assert si.run(_ns("install"), ctx, platform="win32") == 2
    assert "install-service.ps1" in ctx.err.getvalue()


def test_the_verb_is_wired_into_nerva(home):
    from agents.cli import nerva

    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ=dict(os.environ), out=out, err=err)
    code = nerva.main(["service", "show"], context=ctx)
    assert code in (0, 2)


# ── security review (2026-11-12) ─────────────────────────────────────────────────

def test_m3_a_quick_restart_during_an_edit_is_retried_not_final(tmp_path):
    marker = tmp_path / "boot-refusal.json"
    refused = ConfigurationRefused("JARVIS_LOG_FILE in .env names ${LOGDIR}", permanent=False)
    assert boot_refusal.exit_status(refused, path=marker, now=100.0, wrapper="") == 1
    assert boot_refusal.exit_status(refused, path=marker, now=105.0, wrapper="") == 1    # 2nd, 5 s later
    assert boot_refusal.exit_status(refused, path=marker, now=110.0, wrapper="") == 78   # 3rd start in a row


def test_launchd_says_why_it_left_zero(tmp_path, capsys):
    assert boot_refusal.exit_status(ConfigurationRefused("z", permanent=True),
                                    path=tmp_path / "m.json", wrapper="launchd") == 0
    assert "refused permanently (status 78)" in capsys.readouterr().err


def _dry_install(kind, environ, tmp_path, monkeypatch, root):
    monkeypatch.setenv("HOME", str(tmp_path))
    said = []
    code = si.install(kind=kind, python="/usr/bin/python3", root=root, environ=environ,
                      dry_run=True, force=False, now=False, say=said.append)
    return code, "\n".join(said)


@_POSIX_SERVICE_UNIT
def test_r7_the_unit_keeps_a_custom_data_root(tmp_path, monkeypatch):
    home = str(tmp_path / "srv nerva$1%x")
    code, out = _dry_install("systemd", {"JARVIS_HOME": home, "NERVA_MEMORY_DIR": "/m",
                                         "JARVIS_MANAGED_DIR": "/etc/nerva"}, tmp_path, monkeypatch, ROOT_OK)
    assert code == 0
    assert f'Environment="JARVIS_HOME={home.replace("%", "%%")}"' in out
    assert 'Environment="NERVA_MEMORY_DIR=/m"' in out and 'Environment="JARVIS_MANAGED_DIR=/etc/nerva"' in out
    assert "JARVIS_MEMORY_DIR" not in out        # one spelling: the owner's


@_POSIX_SERVICE_UNIT
def test_r7_the_agent_keeps_a_custom_data_root_and_logs_there(tmp_path, monkeypatch):
    home = tmp_path / "srv-nerva"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    data = plistlib.loads(si.launchd_plist("/usr/bin/python3", ROOT_OK, home / "logs", {"JARVIS_HOME": str(home)}))
    assert data["EnvironmentVariables"]["JARVIS_HOME"] == str(home)
    assert data["StandardErrorPath"] == str(home / "logs" / "service.err.log")
    code, out = _dry_install("launchd", {"JARVIS_HOME": str(home)}, tmp_path, monkeypatch, ROOT_OK)
    assert code == 0 and "JARVIS_HOME" in out and str(home / "logs") in out


def test_a_location_with_a_control_character_is_refused():
    with pytest.raises(si.ServiceError):
        si.systemd_user_unit("/usr/bin/python3", ROOT_OK, {"JARVIS_HOME": "/srv/x\nExecStartPre=/bin/rm"})


@_POSIX_SERVICE_UNIT
def test_ownership_is_the_exact_marker_line_for_this_checkout(home):
    tmp, checkout = home
    unit = tmp / ".config/systemd/user/jarvis-hub.service"
    unit.parent.mkdir(parents=True)
    # a file that only mentions the marker somewhere is not ours
    unit.write_text(f"[Service]\nDescription=see {si.MARKER}\n")
    assert si.run(_ns("uninstall"), _ctx(), platform="linux", root=checkout) == 1 and unit.exists()
    # a unit this command wrote for ANOTHER checkout is not replaced or removed from here
    other = tmp / "other"
    other.mkdir()
    (other / "serve.py").write_text("# hub\n")
    unit.write_text(si.systemd_user_unit("/usr/bin/python3", other))
    assert si.run(_ns("install"), _ctx(), platform="linux", python="/usr/bin/python3", root=checkout) == 1
    assert si.run(_ns("uninstall"), _ctx(), platform="linux", root=checkout) == 1 and unit.exists()
    assert si.run(_ns("uninstall"), _ctx(), platform="linux", root=other,
                  runner=lambda argv: (0, "")) == 0 and not unit.exists()


# ── the current and the future service names (RB-3) ──────────────────────────────

JARVIS, NERVA = "jarvis-hub.service", "nerva.service"


@pytest.fixture
def units(home, monkeypatch):
    """This machine's unit folders, as `nerva service` sees them: none of the test host's."""
    from agents.core import service_status

    tmp, checkout = home
    system, user = tmp / "etc-systemd-system", tmp / ".config/systemd/user"
    system.mkdir()
    user.mkdir(parents=True)
    monkeypatch.setattr(service_status, "SYSTEM_UNIT_DIRS", (str(system),))
    monkeypatch.setattr(service_status, "USER_UNIT_DIRS", ("~/.config/systemd/user",))
    return SimpleNamespace(system=system, user=user, checkout=checkout)


def _service(units, action, *, platform="linux", ran=None, **kw):
    """`nerva service <action>` for the test checkout; (exit code, output, errors)."""
    ctx = _ctx()
    code = si.run(_ns(action, **kw), ctx, platform=platform, python="/usr/bin/python3", root=units.checkout,
                  runner=lambda argv: ((ran if ran is not None else []).append(argv), (0, ""))[1])
    return code, ctx.out.getvalue(), ctx.err.getvalue()


def test_the_installer_and_the_status_know_the_same_names_and_the_default_is_unchanged():
    from agents.core import service_status

    assert si.UNIT_NAMES == service_status.SYSTEMD_UNITS == (JARVIS, NERVA)
    assert si.UNIT_NAME == service_status.SYSTEMD_UNIT == JARVIS
    assert service_status.WINDOWS_SERVICES == ("JarvisHub", "Nerva")
    assert service_status.WINDOWS_SERVICE == "JarvisHub"


@_POSIX_SERVICE_UNIT
@pytest.mark.parametrize("unit", [JARVIS, NERVA])
def test_show_and_uninstall_find_the_service_under_either_name(units, unit):
    ran = []
    assert _service(units, "install", name=unit.removesuffix(".service"), now=True, ran=ran)[0] == 0
    assert [path.name for path in units.user.iterdir()] == [unit]
    assert ran[-1] == ["/usr/bin/systemctl", "--user", "enable", "--now", unit]
    assert f"journalctl --user -u {unit.removesuffix('.service')} -f" in (units.user / unit).read_text()

    code, out, _ = _service(units, "show")
    assert code == 0 and f"installed: {units.user / unit}\n" in out and "two hub services" not in out

    ran.clear()
    code, out, _ = _service(units, "uninstall", ran=ran)       # no name given: the one that is there
    assert code == 0 and f"removed {units.user / unit}" in out and list(units.user.iterdir()) == []
    assert ran[0] == ["/usr/bin/systemctl", "--user", "disable", "--now", unit]


@_POSIX_SERVICE_UNIT
@pytest.mark.parametrize("old, new", [(JARVIS, NERVA), (NERVA, JARVIS)])
@pytest.mark.parametrize("kw", [{}, {"force": True}, {"dry_run": True}, {"now": True}])
def test_an_install_under_the_other_name_is_refused_while_the_first_service_exists(units, old, new, kw):
    assert _service(units, "install", name=old.removesuffix(".service"))[0] == 0
    before, ran = (units.user / old).read_bytes(), []
    code, out, err = _service(units, "install", name=new.removesuffix(".service"), ran=ran, **kw)
    assert code == 1 and "two hubs on one data folder" in err and str(units.user / old) in err
    assert out == "" and ran == [] and not (units.user / new).exists()
    assert (units.user / old).read_bytes() == before
    # The way out it names works, and then the new name installs.
    step = f"service uninstall --name {old.removesuffix('.service')}"
    assert f"nerva {step}" in err
    kept = f"--name {old.removesuffix('.service')}"
    assert f"`nerva service install {kept}` updates its file" in err
    assert _service(units, "uninstall", name=old.removesuffix(".service"))[0] == 0
    assert _service(units, "install", name=new.removesuffix(".service"))[0] == 0


@_POSIX_SERVICE_UNIT
def test_a_system_service_under_the_other_name_refuses_the_install_too(units):
    old = units.system / JARVIS
    old.write_text("[Service]\nExecStart=/opt/jarvis-hub/.venv/bin/python serve.py\n")
    code, _out, err = _service(units, "install", name="nerva")
    assert code == 1 and str(old) in err and "sudo systemctl disable --now jarvis-hub" in err
    assert "deploy/systemd/README.md" in err and list(units.user.iterdir()) == []
    code, out, _ = _service(units, "show")
    assert code == 0 and str(old) in out and "system service" in out
    code, out, _ = _service(units, "uninstall")
    assert code == 0 and "nothing to remove" in out and str(old) in out and old.exists()
    # Under the same name it is written as before (it may serve another data root), and says so.
    code, out, _ = _service(units, "install")
    assert code == 0 and f"note: {old} is a system service" in out
    code, out, _ = _service(units, "show")
    assert code == 0 and "two hub services" in out


@_POSIX_SERVICE_UNIT
def test_another_checkouts_service_refuses_with_steps_that_fit_it(units):
    (units.user / JARVIS).write_text("[Service]\nExecStart=/somebody/else\n")
    code, _out, err = _service(units, "install", name="nerva")
    assert code == 1 and "systemctl --user disable --now jarvis-hub" in err
    assert "nerva service uninstall" not in err, "that command refuses a file it did not write"
    assert "To keep it, do nothing" in err and "updates its file" not in err, "nor would an install replace it"


@_POSIX_SERVICE_UNIT
def test_a_folder_that_cannot_be_read_refuses_the_install(units, monkeypatch):
    from agents.core import service_status

    hidden = str(units.system / NERVA)
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == hidden:
            raise PermissionError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(service_status.os, "stat", stat)
    code, _out, err = _service(units, "install")
    assert code == 1 and f"could not tell whether {hidden} exists" in err
    assert list(units.user.iterdir()) == []


@_POSIX_SERVICE_UNIT
def test_a_host_with_both_services_is_refused_with_the_reason_until_one_is_named(units):
    for unit in (JARVIS, NERVA):
        (units.user / unit).write_text(si.systemd_user_unit("/usr/bin/python3", units.checkout, unit=unit))
    for action, name in (("install", "jarvis-hub"), ("install", "nerva"), ("uninstall", None)):
        code, _out, err = _service(units, action, name=name)
        assert code == 1 and "two hubs on one data folder" in err, action
        assert "To keep it" not in err, "with both there, doing nothing keeps both"
        assert len(list(units.user.iterdir())) == 2
    code, out, _ = _service(units, "show")
    assert code == 0 and "two hub services" in out and JARVIS in out and NERVA in out
    assert _service(units, "uninstall", name="jarvis-hub")[0] == 0
    assert [path.name for path in units.user.iterdir()] == [NERVA]


@_POSIX_SERVICE_UNIT
def test_the_name_is_an_option_of_the_real_command(units):
    from agents.cli import nerva

    def cli(*argv):
        out, err = io.StringIO(), io.StringIO()
        return nerva.main(["service", *argv], context=nerva.Context(environ=dict(os.environ), out=out, err=err)), \
            out.getvalue(), err.getvalue()

    if not sys.platform.startswith("linux"):
        pytest.skip("windows-lane install-ownership: the systemd user unit is Linux only")
    assert cli("install")[0] == 0 and (units.user / JARVIS).is_file()
    code, _out, err = cli("install", "--name", "nerva")
    assert code == 1 and "two hubs on one data folder" in err
    assert cli("install", "--name", "other")[0] == 2


@_POSIX_SERVICE_UNIT
def test_the_launchd_agent_has_one_name(units):
    code, _out, err = _service(units, "install", platform="darwin", name="nerva")
    assert code == 1 and "ai.nerva.hub" in err
    assert _service(units, "install", platform="darwin")[0] == 0


@pytest.fixture
def windows_services(monkeypatch):
    """The Services registry key, through the same `winreg` the product imports."""
    registered: set[str] = set()

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def open_key(_root, path):
        if path.rsplit("\\", 1)[-1] not in registered:
            raise FileNotFoundError(path)
        return _Key()

    monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=open_key))
    monkeypatch.setattr("agents.core.service_status.sc_path", lambda *a, **k: None)
    return registered


@pytest.mark.parametrize("name", ["JarvisHub", "Nerva"])
def test_on_windows_show_and_uninstall_name_the_service_that_is_registered(units, windows_services, name):
    code, out, _ = _service(units, "show", platform="win32")
    assert code == 0 and "not installed" in out
    code, _out, err = _service(units, "uninstall", platform="win32")
    assert code == 2 and "nothing to remove" in err
    windows_services.add(name)
    code, out, _ = _service(units, "show", platform="win32")
    assert code == 0 and f"installed: the Windows service {name}" in out
    code, _out, err = _service(units, "uninstall", platform="win32")
    assert code == 2 and f"install-service.ps1 -Uninstall -ServiceName {name}" in err
    code, _out, err = _service(units, "install", platform="win32", name="nerva")
    assert code == 2 and "install-service.ps1 -ServiceName Nerva" in err
    windows_services.update({"JarvisHub", "Nerva"})
    code, out, _ = _service(units, "show", platform="win32")
    assert code == 0 and "two hub services" in out and "JarvisHub" in out and "Nerva" in out
    code, _out, err = _service(units, "uninstall", platform="win32")
    assert code == 2 and "-ServiceName JarvisHub" in err and "-ServiceName Nerva" in err


def _install_service(tmp_path, registered, *args):
    """Run the real install-service.ps1 with a stand-in nssm and a stand-in Services registry."""
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        return None
    work = tmp_path / f"run{len(list(tmp_path.glob('run*')))}"
    work.mkdir()
    names = ",".join(f"'{name}'" for name in registered)
    (work / "wrap.ps1").write_text(
        "function nssm { Add-Content -LiteralPath $env:NSSM_LOG -Value ($args -join ' ') }\n"
        "function Get-Command { @{ Source = 'nssm' } }\n"
        "function Test-Path { param($Path)\n"
        f"  if ($Path -like 'HKLM:*') {{ return (@({names}) -contains ($Path -split '\\\\')[-1]) }}\n"
        "  Microsoft.PowerShell.Management\\Test-Path $Path }\n"
        f"& '{ROOT_OK / 'deploy/windows/install-service.ps1'}' {' '.join(args)}\n"
        "exit $LASTEXITCODE\n", encoding="utf-8")
    log = work / "nssm.txt"
    env = {**os.environ, "NSSM_LOG": str(log), "ProgramData": str(work / "data"),
           "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "NO_COLOR": "1"}
    done = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(work / "wrap.ps1")],
                          env=env, capture_output=True, text=True, timeout=60, check=False)
    return done.returncode, " ".join((done.stdout + done.stderr).split()), \
        log.read_text().splitlines() if log.exists() else []


def test_the_windows_installer_refuses_a_second_name_and_removes_the_one_that_is_there(tmp_path):
    script = (ROOT_OK / "deploy/windows/install-service.ps1").read_text(encoding="utf-8")
    assert '[string]$ServiceName = "JarvisHub"' in script, "the default name is the owner's to change"
    assert '$KnownNames = @("JarvisHub", "Nerva")' in script
    app = tmp_path / "app"
    (app / ".venv/Scripts").mkdir(parents=True)
    (app / ".venv/Scripts/python.exe").write_bytes(b"MZ")
    (app / "serve.py").write_text("# stub\n")
    root = f"-InstallRoot '{app}'"
    for registered, args, code, said, ran in (
        (["JarvisHub"], f"-ServiceName Nerva {root}", 1, "service 'JarvisHub' is installed", None),
        (["Nerva"], root, 1, "service 'Nerva' is installed", None),
        ([], f"-ServiceName Nerva {root}", 0, "Installing service 'Nerva'", "start Nerva"),
        (["Nerva"], "-Uninstall", 0, "Removed service 'Nerva'", "remove Nerva confirm"),
        (["JarvisHub", "Nerva"], "-Uninstall", 1, "Both 'JarvisHub' and 'Nerva' are installed", None),
        (["JarvisHub", "Nerva"], "-Uninstall -ServiceName JarvisHub", 0, "Removed service 'JarvisHub'",
         "remove JarvisHub confirm"),
        ([], "-Uninstall", 0, "Nothing to remove", None),
    ):
        result = _install_service(tmp_path, registered, args)
        if result is None:      # no PowerShell here: the Windows and Ubuntu CI images have one
            return
        got, text, calls = result
        assert (got, said in text) == (code, True), (args, text)
        assert calls == [] if ran is None else calls[-1] == ran, (args, calls)


def test_the_shipped_units_stop_their_other_name_and_the_guide_renames_both_together():
    deploy = ROOT_OK / "deploy/systemd"
    for name, other in ((JARVIS, NERVA), ("jarvis-runtime.service", "nerva-runtime.service")):
        lines = (deploy / name).read_text(encoding="utf-8").splitlines()
        assert f"Conflicts={other}" in lines and f"After={other}" in lines
    for unit, other in ((JARVIS, NERVA), (NERVA, JARVIS)):
        lines = si.systemd_user_unit("/usr/bin/python3", Path("/opt/n"), unit=unit).splitlines()
        assert f"Conflicts={other}" in lines and f"After={other}" in lines and f"Conflicts={unit}" not in lines
    guide = (deploy / "README.md").read_text(encoding="utf-8")
    steps = guide[guide.index("## Rename the services"):].split("\n## ", 1)[0]
    assert "systemctl disable --now jarvis-hub jarvis-runtime" in steps
    assert "systemctl enable --now nerva nerva-runtime" in steps
    for old, new in (("jarvis-hub", "nerva"), ("jarvis-runtime", "nerva-runtime")):
        assert f"mv /etc/systemd/system/{old}.service /etc/systemd/system/{new}.service" in steps
