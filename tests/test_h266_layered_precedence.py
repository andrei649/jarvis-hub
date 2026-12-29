"""H266 — one precedence order across the managed, local and secret sources, through
deletions and restarts.

A hub variable reaches the hub from five places, and the first that sets it wins:

1. the administrator's pin (``<managed dir>/.env``, applied last with override, G1);
2. the process environment the service manager starts the hub with;
3. the repo ``.env`` (a development checkout; absent in a packaged install);
4. the owner's data-home ``.env``;
5. the hub's encrypted secret store (the Integrations panel), applied at start only where
   nothing above set the name.

A deletion takes effect as follows. A stored key the owner removes in the panel leaves the
hub at once. A pin or a ``.env`` line that someone removes is still in effect until the hub
restarts. After that restart, the next source down supplies the name. A self-restart (the
owner's restart from the HUD, an update or a restore) must give the same answer as a
cold start by the service manager.

Every self-restart here runs ``serve.run_server``'s own restart, on both of its branches
that start the next hub: ``exec`` (Linux and macOS: the image is re-executed in place with
the environment run_server leaves) and ``spawn`` (a Windows session: a successor is started
with the environment it is handed). Only the process boundary is stubbed.
"""
from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

from agents.core import (
    env_alias,
    env_config,
    hub_restart,
    install_identity,
    integration_keys,
    managed_scope,
    sd_notify,
)
from agents.core import env_provenance as ep

NAME = "EXA_API_KEY"                         # a key the Integrations panel manages
PINNED = "h266-pinned-canary-0001"           # synthetic values only, one per source
PROCESS = "h266-process-canary-0002"
LOCAL = "h266-local-canary-0003"
STORED = "h266-stored-canary-0004"
CANARIES = (PINNED, PROCESS, LOCAL, STORED)


@pytest.fixture(params=["exec", "spawn"])
def hub(request, tmp_path, monkeypatch):
    """One installation: the administrator's managed folder, the owner's data home and its
    ``.env``, the hub's secret store under the data root, and no repo ``.env`` (a packaged
    install). ``cold_start`` and ``self_restart`` start the hub as a new process would:
    nothing loaded, nothing pinned, nothing placed by the panel yet. ``self_restart`` takes
    serve.run_server's restart branch the parameter names (``exec`` or ``spawn``)."""
    branch = request.param
    saved = dict(os.environ)
    saved_pins = env_config.pinned_environment()
    managed, home = tmp_path / "etc-nerva", tmp_path / "home"
    managed.mkdir()
    home.mkdir()
    monkeypatch.setattr(ep, "REPO_ENV_FILE", tmp_path / "no-repo" / ".env")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    for key in ("JARVIS_PROFILE", "NERVA_PROFILE", "JARVIS_MANAGED_DIR", "JARVIS_MANAGED", "NERVA_MANAGED",
                "JARVIS_HARDENED", "NERVA_HARDENED", NAME):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(managed))
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)       # no service manager to keep fed
    # a test process (a non-root CI runner) owns its temp folder: trusted here only
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr(integration_keys, "_PLACED", {})
    for state in ("_TABLE", "_FILES", "_LOADED", "_NOT_SET"):
        monkeypatch.setattr(ep, state, type(getattr(ep, state))())
    monkeypatch.setattr(ep, "_PROBLEMS", [])
    monkeypatch.setattr(ep, "_REPLACED", {}, raising=False)
    managed_scope.invalidate()

    def new_process() -> None:
        """What the hub's start does in a fresh process: load the .env files and the
        administrator's pins (``load_hub_env``), then put the panel's stored keys in effect
        where the environment left the name unset (``PluginManager.build``)."""
        monkeypatch.setattr(ep, "_HUB_LOADED", None)
        monkeypatch.setattr(ep, "_LOADED", {})              # a new process remembers no load
        monkeypatch.setattr(ep, "_REPLACED", {})            # ... and no value a pin replaced
        integration_keys._PLACED.clear()
        env_config.pin_environment({})
        managed_scope.invalidate()
        ep.load_hub_env()
        integration_keys.apply_stored()

    def cold_start(process: dict[str, str]) -> None:
        """The service manager starts the hub with *process* for the names under test."""
        for key in (NAME, "JARVIS_HARDENED", "NERVA_HARDENED"):
            os.environ.pop(key, None)
        os.environ.update(process)
        new_process()

    def self_restart() -> dict[str, str]:
        """The owner restarts the hub from the HUD (an update, a rollback and an approved
        restore restart it the same way): serve.run_server's own restart on the *branch*
        it names, with only the process boundary stubbed (the re-exec, the spawn, the hub
        lock and the descriptor sweep). The next hub starts with the environment that
        branch hands on, runs serve.py's first lines and loads. Returns that environment."""
        import serve

        expected = ep.successor_environ(os.environ)
        images: list[dict[str, str]] = []

        class _Server:
            should_exit = False
            started = True

            def run(self) -> None:
                assert hub_restart.request("approved owner restart") is True

        def _popen(argv, *, env, **_options):
            images.append(dict(env))
            return SimpleNamespace(pid=0)

        with monkeypatch.context() as boundary:
            boundary.setattr(serve, "_restart_path", lambda environ=None: branch)
            boundary.setattr(serve, "_close_on_exec_all", lambda: [])
            boundary.setattr(install_identity, "release_hub_lock", lambda: None)
            boundary.setattr(serve.os, "execv", lambda exe, argv: images.append(dict(os.environ)))
            boundary.setattr(subprocess, "Popen", _popen)
            serve.run_server(_Server())
        assert len(images) == 1, f"{branch}: the next hub was not started once"
        image = images[0]
        # The next hub's environment is successor_environ's, whichever branch started it
        # (serve.py's own notes for the next image aside). Names only in the message.
        notes = {sd_notify.RESTART_ENV, serve.RESTART_PREDECESSOR_ENV, env_alias.HANDOFF}
        differs = sorted(key for key in set(image) | set(expected)
                         if key not in notes and image.get(key) != expected.get(key))
        assert differs == [], f"{branch}: the next hub's environment differs from successor_environ at {differs}"
        for key in [key for key in os.environ if key not in image]:
            os.environ.pop(key, None)
        os.environ.update(image)
        sd_notify.continue_restart_keepalive()       # the next hub's first lines (serve.py)
        assert serve.wait_for_predecessor() is True  # a spawned successor: its predecessor is this pid
        new_process()
        return image

    def pin(text: str | None) -> None:
        """The administrator writes (None: deletes) the managed .env."""
        path = managed / ".env"
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")

    def home_env(text: str) -> None:
        """The owner edits the data-home .env (a removed line leaves the file in place)."""
        (home / ".env").write_text(text, encoding="utf-8")

    yield SimpleNamespace(cold_start=cold_start, self_restart=self_restart, pin=pin, home_env=home_env)
    hub_restart.reset()
    os.environ.clear()
    os.environ.update(saved)
    env_config.pin_environment(saved_pins)
    managed_scope.invalidate()


def _agree(value: str | None, layer: str | None, panel: str | None, shadowed: list[str] | None = None) -> None:
    """Every reader of the name gets *value*: the hub's getters, a direct read of the
    environment, the panel (its hint is the last characters of the value in effect), and
    the hub's record of the layer that supplied it. No view carries a value."""
    row = ep.provenance().get(NAME)
    status = integration_keys.status(NAME)
    seen = {"env_config": env_config.env_str(NAME) or None, "os.environ": os.environ.get(NAME)}
    assert seen == {"env_config": value, "os.environ": value}, seen
    assert status["source"] == panel and status["set"] is (value is not None), status
    assert status["hint"] == (f"…{value[-4:]}" if value else None)
    if layer is None:
        assert row is None or row["layer"] not in (ep.MANAGED, ep.PROCESS, ep.REPO_ENV, ep.USER_ENV), row
    else:
        assert row == {"layer": layer, "shadowed": shadowed or []}, row
    shown = repr((ep.provenance(), ep.files(), ep.problems(), managed_scope.describe()))
    assert not any(canary in shown for canary in CANARIES)


def test_precedence_across_managed_local_and_secret_sources_through_deletions_and_restarts(hub):
    # The owner typed a key in the Integrations panel while nothing else set the name: it is
    # in effect at once, from the hub's encrypted store.
    integration_keys.set_key(NAME, STORED)
    _agree(STORED, None, "hub")

    # Then the service exports the name, the owner's data-home .env sets it and the
    # administrator pins it. The pin wins over every other source.
    service = {NAME: PROCESS}
    hub.home_env(f"{NAME}={LOCAL}\n")
    hub.pin(f"{NAME}={PINNED}\n")
    hub.cold_start(service)
    _agree(PINNED, ep.MANAGED, "managed", [ep.PROCESS, ep.USER_ENV])
    assert integration_keys.stored_copy(NAME)                     # kept, not in effect

    # The administrator deletes the pin. The running hub keeps it until it restarts.
    hub.pin(None)
    assert env_config.env_str(NAME) == PINNED and os.environ[NAME] == PINNED
    # A restart from the HUD and a restart by the service manager give the same answer:
    # the process environment, over the owner's .env and the stored key.
    hub.self_restart()
    _agree(PROCESS, ep.PROCESS, "env", [ep.USER_ENV])
    hub.cold_start(service)
    _agree(PROCESS, ep.PROCESS, "env", [ep.USER_ENV])

    # The service stops exporting it: the owner's .env supplies it.
    hub.cold_start({})
    _agree(LOCAL, ep.USER_ENV, "env")

    # The owner deletes the .env line. It stays in effect until a restart, and then the
    # stored key fills the name.
    hub.home_env(f"# {NAME} removed\n")
    assert env_config.env_str(NAME) == LOCAL
    hub.self_restart()
    _agree(STORED, None, "hub")

    # The owner removes the stored key in the panel: it leaves the hub at once, without a
    # restart, and no later start brings it back.
    integration_keys.clear_key(NAME)
    _agree(None, None, None)
    assert not integration_keys.stored_copy(NAME)
    hub.self_restart()
    _agree(None, None, None)
    hub.cold_start({})
    _agree(None, None, None)


def test_a_self_restart_keeps_a_switch_the_service_exports_once_its_pin_is_deleted(hub):
    """The fail-open case. The service turns hardened mode on and the administrator pins it as
    well. The owner's data-home .env would turn it off. After the pin is deleted, the
    restart from the HUD must keep the service's value, as a restart by the service manager
    does. It must not hand the switch to the lower .env file."""
    service = {"NERVA_HARDENED": "1"}                             # the preferred spelling (RB-2)
    hub.home_env("NERVA_HARDENED=0\n")
    hub.pin("NERVA_HARDENED=1\n")
    hub.cold_start(service)
    assert env_config.env_flag("NERVA_HARDENED") is True
    assert ep.provenance()["JARVIS_HARDENED"] == {"layer": ep.MANAGED, "shadowed": [ep.PROCESS, ep.USER_ENV]}
    hub.pin(None)
    hub.self_restart()
    assert env_config.env_flag("NERVA_HARDENED") is True, "the restart dropped the service's value"
    assert ep.provenance()["JARVIS_HARDENED"] == {"layer": ep.PROCESS, "shadowed": [ep.USER_ENV]}
    hub.cold_start(service)
    assert env_config.env_flag("NERVA_HARDENED") is True
    # A pin that is still in place applies again after the restart, over the service's value.
    hub.pin("NERVA_HARDENED=0\n")
    hub.cold_start(service)
    hub.self_restart()
    assert env_config.env_flag("NERVA_HARDENED") is False
    assert ep.provenance()["JARVIS_HARDENED"] == {"layer": ep.MANAGED, "shadowed": [ep.PROCESS, ep.USER_ENV]}


def test_a_deleted_pin_does_not_survive_a_self_restart_as_process_environment(hub):
    """H266 review (a). The administrator's pin differs from the value the service exports,
    and the administrator deletes it. The next hub, and every later one a restart from the
    HUD starts, uses the service's value from the process environment. The deleted pin's
    value is in no environment the next hub gets: it does not come back labelled 'process'."""
    service = {NAME: PROCESS}
    hub.home_env(f"{NAME}={LOCAL}\n")
    hub.pin(f"{NAME}={PINNED}\n")
    hub.cold_start(service)
    _agree(PINNED, ep.MANAGED, "managed", [ep.PROCESS, ep.USER_ENV])
    hub.pin(None)
    for _ in range(3):
        image = hub.self_restart()
        assert image.get(NAME) == PROCESS and PINNED not in image.values()
        _agree(PROCESS, ep.PROCESS, "env", [ep.USER_ENV])
        assert PINNED not in os.environ.values()


def test_a_restart_with_the_pin_in_place_hands_on_the_services_switch_not_the_pin(hub):
    """H266 review (b), the fail-open case through a restart that happens while the pin is
    still in place. The service turns hardened mode on and the administrator pins it off.
    A restart from the HUD must hand the next hub the service's value, not the pin's, so
    that once the administrator deletes the pin, the next restart turns hardened mode on
    again, as a restart by the service manager does."""
    service = {"NERVA_HARDENED": "1"}
    hub.home_env("NERVA_HARDENED=0\n")
    hub.pin("NERVA_HARDENED=0\n")
    hub.cold_start(service)
    assert env_config.env_flag("NERVA_HARDENED") is False                 # the pin wins
    hub.self_restart()                                                     # with the pin in place
    assert env_config.env_flag("NERVA_HARDENED") is False
    assert ep.provenance()["JARVIS_HARDENED"] == {"layer": ep.MANAGED, "shadowed": [ep.PROCESS, ep.USER_ENV]}
    hub.pin(None)
    hub.self_restart()
    assert env_config.env_flag("NERVA_HARDENED") is True, "a restart from the HUD turned hardened mode off"
    assert ep.provenance()["JARVIS_HARDENED"] == {"layer": ep.PROCESS, "shadowed": [ep.USER_ENV]}
    hub.self_restart()
    assert env_config.env_flag("NERVA_HARDENED") is True
    hub.cold_start(service)
    assert env_config.env_flag("NERVA_HARDENED") is True


# ── what the running hub says waits for a restart ───────────────────────────────

ADMIN = {"X-Admin-Token": "h266-admin"}
PORT, HARDENED, TIMEOUT = "NERVA_PORT", "NERVA_HARDENED", "NERVA_LSP_TIMEOUT_SECONDS"


@pytest.fixture
def ask(hub, monkeypatch):
    """What the running hub answers to ``nerva config reload``: the real route, as the admin."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import owner_config
    from agents.core.routers import owner_config as route

    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN["X-Admin-Token"])
    monkeypatch.setattr(route, "get_orch", lambda: None)
    for name in ("JARVIS_PORT", PORT, "JARVIS_LSP_TIMEOUT_SECONDS", TIMEOUT):
        monkeypatch.setenv(name, "")                  # recorded, so what a load sets is taken back
        monkeypatch.delenv(name)
    owner_config.reset_for_tests()
    client = TestClient(web.app)

    def reload_and_ask() -> dict:
        reply = client.post("/api/admin/config/reload", json={}, headers=ADMIN)
        assert reply.status_code == 200, reply.text
        assert not any(canary in reply.text for canary in CANARIES)
        # Settings, Configuration reads the same list without a reload
        shown = client.get("/api/admin/config/names", headers=ADMIN).json()["pending_restart"]
        assert shown == reply.json()["needs_restart"]
        return reply.json()

    yield reload_and_ask
    owner_config.reset_for_tests()


def _restarted(hub) -> None:
    """A restart: a new process, which waits for nothing yet."""
    from agents.core import owner_config

    hub.self_restart()
    owner_config.reset_for_tests()


def test_the_running_hub_names_every_pin_that_waits_for_a_restart(hub, ask):
    """A pin is taken by a start only. While the hub runs, one the administrator adds, changes
    or deletes is named as waiting, with the value in effect left alone; after the restart
    that takes it, nothing waits."""
    hub.home_env(f"{NAME}={LOCAL}\n{TIMEOUT}=7\n")
    hub.pin(f"{NAME}={PINNED}\n{PORT}=9100\n")
    hub.cold_start({"NERVA_HARDENED": "1"})
    assert ask()["needs_restart"] == []

    # deleted: a key, a plain variable; added: a security switch and a value of a .env name
    hub.pin(f"{HARDENED}=0\n{TIMEOUT}=9\n")
    body = ask()
    assert body["needs_restart"] == sorted([NAME, PORT, HARDENED, TIMEOUT]), body
    assert (env_config.env_str(NAME), env_config.env_str(PORT), env_config.env_flag(HARDENED),
            env_config.env_str(TIMEOUT)) == (PINNED, "9100", True, "7")
    _restarted(hub)
    assert ask()["needs_restart"] == []
    assert (env_config.env_str(NAME), env_config.env_str(PORT), env_config.env_flag(HARDENED),
            env_config.env_str(TIMEOUT)) == (LOCAL, "", False, "9")

    # changed, then put back before any restart: it no longer waits
    hub.pin(f"{HARDENED}=0\n{TIMEOUT}=11\n")
    assert ask()["needs_restart"] == [TIMEOUT]
    hub.pin(f"{HARDENED}=0\n{TIMEOUT}=9\n")
    assert ask()["needs_restart"] == []


def test_a_deleted_stored_key_and_env_line_leave_the_running_hub_without_a_restart(hub, ask):
    integration_keys.set_key(NAME, STORED)
    hub.home_env(f"{NAME}={LOCAL}\n")
    hub.cold_start({})
    _agree(LOCAL, ep.USER_ENV, "env")
    hub.home_env("")                                  # the owner deletes the line in an editor
    body = ask()
    assert body["changed"] == [NAME] and body["needs_restart"] == []
    _agree(STORED, None, "hub")
    integration_keys.clear_key(NAME)
    _agree(None, None, None)
    assert ask()["count"] == 0
