"""Named profile management stays inside an isolated synthetic installation."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest


def run_cli(tmp_path, *args, profile=None):
    env = os.environ.copy()
    env.pop("JARVIS_PROFILE", None)
    env.pop("JARVIS_ENV", None)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), JARVIS_USER_HOME=str(home),
               JARVIS_HOME=str(tmp_path / "install"), JARVIS_TESTING="1", PYTHONUTF8="1")
    if profile:
        env["JARVIS_PROFILE"] = profile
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
