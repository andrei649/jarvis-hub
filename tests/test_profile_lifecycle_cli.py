"""Named profile management stays inside an isolated synthetic installation."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from agents.cli import nerva


def run_cli(tmp_path, *args, profile=None, alias_profile=None):
    env = os.environ.copy()
    env.pop("JARVIS_PROFILE", None)
    env.pop("NERVA_PROFILE", None)
    env.pop("JARVIS_ENV", None)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), JARVIS_USER_HOME=str(home),
               JARVIS_HOME=str(tmp_path / "install"), JARVIS_TESTING="1", PYTHONUTF8="1")
    if profile:
        env["JARVIS_PROFILE"] = profile
    if alias_profile:
        env["NERVA_PROFILE"] = alias_profile
    return subprocess.run([sys.executable, "-m", "agents.cli.nerva", *args],
                          env=env, text=True, capture_output=True, timeout=30)


def test_two_profiles_survive_process_restarts_without_crossing_data(tmp_path):
    for name, value in (("demo", "12"), ("house", "14")):
        created = run_cli(tmp_path, "profile", "create", name, "--json")
        assert created.returncode == 0, created.stderr
        root = tmp_path / "install-profiles" / name
        assert json.loads(created.stdout)["data_root"] == str(root)
        assert root.is_dir()
        if os.name == "posix":
            assert root.stat().st_mode & 0o077 == 0
        assert list(root.iterdir()) == []  # no copied credentials or settings
        saved = run_cli(tmp_path, "-p", name, "config", "set", "llm.tool_loop_max_iterations", value)
        assert saved.returncode == 0, saved.stderr

    listed = run_cli(tmp_path, "profile", "list", "--json")
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["active"] == "default"
    assert [row["name"] for row in payload["profiles"]] == ["default", "demo", "house"]

    for name, value in (("demo", "12"), ("house", "14")):
        selected = run_cli(tmp_path, "-p", name, "profile", "status", "--json")
        assert selected.returncode == 0, selected.stderr
        assert json.loads(selected.stdout)["active"] == name
        config = run_cli(tmp_path, "-p", name, "config", "path", "--json")
        assert config.returncode == 0, config.stderr
        assert json.loads(config.stdout)["data_root"] == str(tmp_path / "install-profiles" / name)
        loaded = run_cli(tmp_path, "-p", name, "config", "get", "llm.tool_loop_max_iterations")
        assert loaded.returncode == 0, loaded.stderr
        assert loaded.stdout.strip() == value
    assert not (tmp_path / "install" / "settings.db").exists()


@pytest.mark.parametrize("name", ["default", "../escape", "a/b", " A", "A", "", "x" * 33])
def test_create_rejects_reserved_or_unsafe_names(tmp_path, name):
    result = run_cli(tmp_path, "profile", "create", name)
    assert result.returncode != 0
    assert not (tmp_path / "install-profiles" / name).is_dir()


def test_create_refuses_existing_profile_and_linked_profile_root(tmp_path):
    first = run_cli(tmp_path, "profile", "create", "demo")
    assert first.returncode == 0, first.stderr
    again = run_cli(tmp_path, "profile", "create", "demo")
    assert again.returncode != 0
    assert (tmp_path / "install-profiles" / "demo").is_dir()

    external = tmp_path / "outside"
    external.mkdir()
    linked = tmp_path / "install-profiles" / "linked"
    try:
        linked.symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory links are unavailable")
    refused = run_cli(tmp_path, "profile", "create", "linked")
    assert refused.returncode != 0
    assert list(external.iterdir()) == []


def test_profile_commands_refuse_whitespace_aliases(tmp_path):
    made = run_cli(tmp_path, "profile", "create", "demo")
    assert made.returncode == 0, made.stderr
    assert run_cli(tmp_path, "-p", " demo", "profile", "status").returncode != 0
    assert run_cli(tmp_path, "profile", "status", profile=" demo").returncode != 0
    assert not (tmp_path / "install-profiles" / " demo").exists()


def test_archive_is_not_offered_without_runtime_safe_locking(tmp_path):
    result = run_cli(tmp_path, "profile", "archive", "demo")
    assert result.returncode != 0
    assert not (tmp_path / "install-profiles").exists()


@pytest.mark.parametrize("selection", [(), ("-p", "demo"), ("--profile=demo",)])
def test_start_check_uses_existing_profile_and_context_output(tmp_path, monkeypatch, selection):
    from scripts import start_profile

    root = tmp_path / "install-profiles" / "demo"
    root.mkdir(parents=True)
    (root / ".env").write_text("SYNTHETIC_SECRET=do-not-print-this\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={"JARVIS_HOME": str(tmp_path / "install"), "HOME": str(home),
                                 "JARVIS_TESTING": "1"}, out=out, err=err)
    monkeypatch.setattr(start_profile.subprocess, "Popen", lambda *a, **kw: pytest.fail("started hub"))
    monkeypatch.setattr(start_profile.os, "execve", lambda *a: pytest.fail("started hub"))
    before = list(root.iterdir())
    assert nerva.main([*selection, "profile", "start", "demo", "--port", "8123", "--check"],
                      context=ctx) == 0
    assert f"Profile:  {root}" in out.getvalue()
    assert "http://127.0.0.1:8123" in out.getvalue()
    assert "do-not-print-this" not in out.getvalue() + err.getvalue()
    assert list(root.iterdir()) == before
    assert not (tmp_path / "install").exists()


@pytest.mark.parametrize("port", ["0", "65536", "bad", "-1", "1" * 5000])
def test_start_requires_valid_explicit_port(tmp_path, port):
    result = run_cli(tmp_path, "profile", "start", "demo", "--port", port, "--check")
    assert result.returncode == 2
    assert not (tmp_path / "install-profiles").exists()


def test_start_refuses_missing_profile_and_conflicting_selection(tmp_path):
    missing = run_cli(tmp_path, "profile", "start", "demo", "--port", "8123", "--check")
    assert missing.returncode == 2 and not missing.stdout
    assert run_cli(tmp_path, "profile", "start", "demo", "--check").returncode == 2
    assert run_cli(tmp_path, "profile", "start", "default", "--port", "8123", "--check").returncode == 2
    assert run_cli(tmp_path, "profile", "create", "demo").returncode == 0
    assert run_cli(tmp_path, "profile", "create", "house").returncode == 0
    for selected, profile in (((), "house"), (("-p", "house"), None),
                              (("--profile=house",), None)):
        refused = run_cli(tmp_path, *selected, "profile", "start", "demo",
                          "--port", "8123", "--check", profile=profile)
        assert refused.returncode == 2 and not refused.stdout
    alias_conflict = run_cli(tmp_path, "profile", "start", "demo", "--port", "8123",
                             "--check", alias_profile="house")
    assert alias_conflict.returncode == 2 and not alias_conflict.stdout
    matching = run_cli(tmp_path, "-p", "demo", "profile", "start", "demo",
                       "--port", "8123", "--check", profile="demo")
    assert matching.returncode == 0, matching.stderr
    assert "http://127.0.0.1:8123" in matching.stdout


def test_start_reports_missing_checkout_launcher(tmp_path, monkeypatch):
    root = tmp_path / "install-profiles" / "demo"
    root.mkdir(parents=True)
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={"JARVIS_HOME": str(tmp_path / "install"), "JARVIS_TESTING": "1"},
                        out=out, err=err)
    monkeypatch.setattr(nerva, "REPO_ROOT", tmp_path)
    assert nerva.main(["profile", "start", "demo", "--port", "8123", "--check"], context=ctx) == 5
    assert out.getvalue() == ""
    assert "scripts/start_profile.py" in err.getvalue()


def _directory_link(link, target):
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory links are unavailable")


@pytest.mark.parametrize("link_parent", [False, True])
def test_linked_selected_profile_refuses_config_reads_and_writes(tmp_path, link_parent):
    from agents.core.paths import data_root

    base = tmp_path / "install-profiles"
    target = tmp_path / "other-profile"
    target.mkdir()
    # A real settings write in a separate process proves the target is otherwise usable.
    assert run_cli(tmp_path, "profile", "create", "house").returncode == 0
    assert run_cli(tmp_path, "-p", "house", "config", "set",
                   "llm.tool_loop_max_iterations", "14").returncode == 0
    if link_parent:
        # Move the synthetic profile parent aside, then link it to another directory.
        base.rename(tmp_path / "original-profiles")
        target = tmp_path / "original-profiles"
        link = base
        selected_name = "house"
    else:
        link = base / "linked"
        selected_name = "linked"
    try:
        _directory_link(link, target)
    except BaseException:
        if link_parent:
            target.rename(base)
        raise
    try:
        selected_env = {"JARVIS_HOME": str(tmp_path / "install"), "JARVIS_PROFILE": selected_name}
        with pytest.raises(RuntimeError, match="linked"):
            data_root(selected_env)
        assert data_root({**selected_env, "JARVIS_PROFILE": "default"}) == tmp_path / "install"
        for args, profile in (((), selected_name), (("-p", selected_name), None)):
            selected = (*args, "profile", "status")
            assert run_cli(tmp_path, *selected, profile=profile).returncode != 0
            keys = run_cli(tmp_path, *args, "config", "env", "--credentials", "--json", profile=profile)
            assert keys.returncode != 0 and not keys.stdout
            read = run_cli(tmp_path, *args, "config", "get",
                           "llm.tool_loop_max_iterations", profile=profile)
            write = run_cli(tmp_path, *args, "config", "set",
                            "llm.tool_loop_max_iterations", "99", profile=profile)
            assert read.returncode != 0, read.stdout
            assert write.returncode != 0, write.stdout
            assert "linked" in read.stderr.lower() and "linked" in write.stderr.lower()
        assert run_cli(tmp_path, "config", "path").returncode == 0
        if not link_parent:
            assert list(target.iterdir()) == []
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
        if link_parent:
            target.rename(base)
    assert run_cli(tmp_path, "-p", "house", "config", "get",
                   "llm.tool_loop_max_iterations").stdout.strip() == "14"
    if not link_parent:
        assert target.is_dir()


@contextlib.contextmanager
def _profile_hub(install, name, body, *, admin="synthetic-owner"):
    """A stand-in hub on loopback that runs profile *name* and answers the update route with
    *body*. Yields the paths it was asked for."""
    from agents.core import profile_endpoint
    from agents.core.paths import data_root

    env = {"JARVIS_HOME": str(install), "JARVIS_PROFILE": name}
    data_root(env).mkdir(parents=True, exist_ok=True)
    state, seen = SimpleNamespace(), []

    class Hub(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            allowed = self.path == "/healthz" or self.headers.get("X-Admin-Token") == admin
            known = self.path in ("/healthz", "/api/admin/ops/update/receipts")
            answer = body if self.path != "/healthz" else {"status": "ok"}
            raw = json.dumps(answer if allowed and known else {"error": "admin token required"}).encode()
            self.send_response(200 if allowed and known else 403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header(profile_endpoint.HEADER, state.profile_run)
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Hub)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    try:
        with profile_endpoint.publish(state, env, server.server_address[1]):
            thread.start()
            yield seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _update_status(install, name, *flags, admin="synthetic-owner"):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={"JARVIS_HOME": str(install), "JARVIS_ADMIN_TOKEN": admin}, out=out, err=err)
    return nerva.main(["-p", name, "update", "status", *flags], context=ctx), out.getvalue(), err.getvalue()


def _update_bodies():
    """What the hub answers in three states, with each record passed through the hub's own filter."""
    from agents.core.hub_update_apply import _public

    untrusted = {"trust": {"configured": False, "mode": None}, "in_progress": None,
                 "last_receipt": None, "receipts": []}
    trust = {"configured": True, "mode": "pinned", "commit": "b" * 40}
    moving = _public({"id": "111111111111", "kind": "update", "from": "a" * 40, "to": "b" * 40,
                      "phase": "restarting", "action_needed": "restart Nerva the way it was started"})
    done = _public({"id": "222222222222", "kind": "update", "from": "a" * 40, "to": "b" * 40,
                    "phase": "verified", "result": "verified"})
    broken = _public({"id": "333333333333", "kind": "rollback", "from": "b" * 40, "to": "a" * 40,
                      "phase": "rollback_incomplete", "result": "rollback_incomplete", "reason": "pip_failed",
                      "action_needed": "with Nerva stopped, run `pip install -r requirements.lock`"})
    return {
        "untrusted": (untrusted, ["trust: none \u2014 every apply is refused (`nerva update trust`)",
                                  "no update is recorded on this install"]),
        "in_progress": ({"trust": trust, "in_progress": moving, "last_receipt": None, "receipts": []},
                        ["trust: pinned \u00b7 " + "b" * 40,
                         f"in progress: update {'a' * 12} \u2192 {'b' * 12} (restarting)",
                         "  action needed: restart Nerva the way it was started"]),
        "finished": ({"trust": trust, "in_progress": None, "last_receipt": done, "receipts": [done]},
                     ["trust: pinned \u00b7 " + "b" * 40,
                      f"  222222222222 update   {'a' * 12} \u2192 {'b' * 12} verified"]),
        "needs_the_owner": ({"trust": trust, "in_progress": None, "last_receipt": broken, "receipts": [done, broken]},
                            ["trust: pinned \u00b7 " + "b" * 40,
                             f"  222222222222 update   {'a' * 12} \u2192 {'b' * 12} verified",
                             f"  333333333333 rollback {'b' * 12} \u2192 {'a' * 12} rollback_incomplete (pip_failed)",
                             "  action needed: with Nerva stopped, run `pip install -r requirements.lock`"]),
    }


@pytest.mark.parametrize("state", ["untrusted", "in_progress", "finished", "needs_the_owner"])
def test_update_status_prints_what_the_selected_profiles_hub_answers(tmp_path, state):
    install = tmp_path / "install"
    body, lines = _update_bodies()[state]
    other = {"trust": {"configured": False}, "in_progress": None, "receipts": [], "marker": "house"}
    with _profile_hub(install, "demo", body) as asked, _profile_hub(install, "house", other) as other_asked:
        assert _update_status(install, "demo") == (0, "\n".join(lines) + "\n", "")
        code, out, err = _update_status(install, "demo", "--json")
        assert (code, json.loads(out), err) == (0, body, "")
        assert asked.count("/api/admin/ops/update/receipts") == 2
        assert other_asked == [], "the hub of another profile is not contacted"
        code, out, _err = _update_status(install, "house", "--json")
        assert (code, json.loads(out)["marker"]) == (0, "house")


def test_update_status_without_the_profiles_hub_or_the_owner_key_says_so_and_fails(tmp_path):
    install = tmp_path / "install"
    body, _lines = _update_bodies()["finished"]
    with _profile_hub(install, "house", body) as house:
        (tmp_path / "install-profiles" / "demo").mkdir()
        code, out, err = _update_status(install, "demo")
        assert (code, out) == (1, "") and "profile" in err
        assert house == []
        code, out, err = _update_status(install, "house", admin="wrong")
        assert (code, out) == (4, "") and "JARVIS_ADMIN_TOKEN" in err


def test_the_doctor_of_a_named_profile_checks_the_hub_that_runs_that_profile(tmp_path, monkeypatch):
    from scripts import doctor

    install, seen = tmp_path / "install", []
    monkeypatch.setattr(doctor, "main", lambda argv, *, env: seen.append(doctor.hub_url(env)) or 0)

    def address(name, **environ):
        ctx = nerva.Context(environ={"JARVIS_HOME": str(install), **environ}, out=io.StringIO(), err=io.StringIO())
        assert nerva.main(["-p", name, "doctor"], context=ctx) == 0
        return seen[-1]

    with _profile_hub(install, "demo", {}):
        port = json.loads((tmp_path / "install-profiles" / "demo" / "hub.endpoint.json").read_text())["port"]
        assert address("demo") == f"http://127.0.0.1:{port}"
        assert address("demo", NERVA_HUB_URL="http://127.0.0.1:9") == "http://127.0.0.1:9", "the owner's own address wins"
        (tmp_path / "install-profiles" / "house").mkdir()
        (tmp_path / "install-profiles" / "house" / "hub.endpoint.json").write_text(
            json.dumps({"port": port, "run": "a" * 32}), encoding="utf-8")
        assert address("house") != f"http://127.0.0.1:{port}", "a stale record does not lead to another profile's hub"


@pytest.mark.parametrize("mode", [(), ("--local-pilot",)])
def test_the_doctor_of_a_profile_without_a_hub_asks_no_other_hub(tmp_path, capsys, mode):
    """The default address is where another profile's hub answers: neither its health nor a token
    belongs in this profile's report."""
    install = tmp_path / "install"
    with _profile_hub(install, "demo", {}) as asked:
        port = json.loads((tmp_path / "install-profiles" / "demo" / "hub.endpoint.json").read_text())["port"]
        (tmp_path / "install-profiles" / "house").mkdir()
        ctx = nerva.Context(environ={"JARVIS_HOME": str(install), "JARVIS_PORT": str(port),
                                     "JARVIS_ADMIN_TOKEN": "synthetic-owner"}, out=io.StringIO(), err=io.StringIO())
        nerva.main(["-p", "house", "doctor", "--json", *mode], context=ctx)
        rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)["checks"]}
        assert asked == []
        row = rows["hub" if mode else "readyz"]
        assert row["reason"] == "server_not_running"
        if not mode:
            assert "nerva profile start" in row["detail"] and rows["runtime_resolves"]["reason"] == "skipped:hub_down"
