"""Offline credential presence for declared integrations, without exposing values."""

import io
import json

from agents.cli import nerva
from agents.core import env_provenance

SECRET = "planted-secret-never-print-123456"


def run(argv, environ):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ=environ, out=out, err=err, client_factory=lambda _env: None)
    code = nerva.main(argv, context=ctx)
    assert SECRET not in out.getvalue() + err.getvalue()
    return code, out.getvalue(), err.getvalue()


def test_missing_and_configured_sources_are_names_only(tmp_path, monkeypatch):
    repo_env = tmp_path / "repo.env"
    repo_env.write_text(f"EXA_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo_env)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(f"EXA_API_KEY={SECRET}\nTAVILY_API_KEY={SECRET}\n", encoding="utf-8")
    env = {"JARVIS_USER_HOME": str(home), "JARVIS_HOME": str(tmp_path / "data"),
           "EXA_API_KEY": SECRET, "JARVIS_TESTING": "1"}
    monkeypatch.setattr(nerva, "_settings", lambda: (_ for _ in ()).throw(AssertionError("settings read")))
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    doc = json.loads(out)
    rows = {row["id"]: row for row in doc["tools"]}
    exa = rows["search.exa"]
    assert exa["status"] == "present"
    assert exa["keys"][0]["source"] == "process environment"
    assert set(exa["keys"][0]["also_set_in"]) == {"repo .env", "data-home .env"}
    assert rows["search.tavily"]["status"] == "present"
    assert rows["search.tavily"]["keys"][0]["source"] == "data-home .env"
    missing = rows["search.parallel"]
    assert missing["status"] == "missing"
    assert "PARALLEL_API_KEY" in missing["setup"]
    assert "search" in missing["id"]
    assert "value" not in out.lower()


def test_profile_ignores_shared_dotenv_and_does_not_mutate(tmp_path, monkeypatch):
    repo_env = tmp_path / "repo.env"
    repo_env.write_text(f"TAVILY_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo_env)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(f"EXA_API_KEY={SECRET}\n", encoding="utf-8")
    root = tmp_path / "data"
    env = {"JARVIS_USER_HOME": str(home), "JARVIS_HOME": str(root), "JARVIS_TESTING": "1"}
    code, out, err = run(["-p", "work", "config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    doc = json.loads(out)
    rows = {row["id"]: row for row in doc["tools"]}
    assert doc["profile"] == "work"
    assert rows["search.exa"]["status"] == "missing"
    assert rows["search.tavily"]["status"] == "missing"
    assert not (tmp_path / "data-profiles").exists()


def test_disabled_dotenv_and_unreadable_store_are_not_claimed_ready(tmp_path, monkeypatch):
    repo_env = tmp_path / "repo.env"
    repo_env.write_text(f"TAVILY_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo_env)
    root = tmp_path / "data"
    (root / "security").mkdir(parents=True)
    (root / "security" / "secrets.enc").write_text(SECRET, encoding="utf-8")
    before = (root / "security" / "secrets.enc").read_bytes()
    env = {"JARVIS_HOME": str(root), "PYTHON_DOTENV_DISABLED": "1", "JARVIS_TESTING": "1"}
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    rows = {row["id"]: row for row in json.loads(out)["tools"]}
    assert rows["search.tavily"]["status"] == "unavailable"
    assert (root / "security" / "secrets.enc").read_bytes() == before
    assert not (root / "security" / "secrets.enc.key").exists()


def test_readable_output_names_affected_tool_and_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    env = {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_TESTING": "1"}
    code, out, err = run(["config", "env", "--credentials"], env)
    assert code == 0, err
    assert "Parallel" in out and "PARALLEL_API_KEY" in out
    assert "nerva config env-path" in out


def test_catalog_failure_is_unavailable_without_leaking_details(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    from agents.core import integrations_catalog

    def broken():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(integrations_catalog, "entries", broken)
    code, out, err = run(["config", "env", "--credentials", "--json"],
                         {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_TESTING": "1"})
    assert code == nerva.EXIT_UNAVAILABLE and not out
    assert "unavailable" in err


def test_blank_process_key_blocks_file_and_is_not_present(tmp_path, monkeypatch):
    repo_env = tmp_path / "repo.env"
    repo_env.write_text(f"EXA_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo_env)
    env = {"JARVIS_HOME": str(tmp_path / "data"), "EXA_API_KEY": "   ", "JARVIS_TESTING": "1"}
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "search.exa")
    assert row["status"] == "missing"
    assert row["keys"][0]["source"] is None
    assert row["keys"][0]["blocked_by"] == "process environment (blank)"
    assert row["keys"][0]["also_set_in"] == ["repo .env"]
    assert "Unset or fill EXA_API_KEY" in row["setup"]
    code, out, err = run(["config", "env", "--credentials"], env)
    assert code == 0, err
    assert "overrides repo .env" in out


def test_alternative_order_and_shared_consumers(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    env = {"JARVIS_HOME": str(tmp_path / "data"), "DASHSCOPE_API_KEY": SECRET,
           "ALIBABA_CODING_PLAN_API_KEY": SECRET, "JARVIS_TESTING": "1"}
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "model.alibaba-coding-plan")
    assert row["effective_key"] == "ALIBABA_CODING_PLAN_API_KEY"
    assert "model.alibaba" in row["keys"][1]["shared_with"]
    code, out, err = run(["config", "env", "--credentials", "--set"], env)
    assert code == 0, err
    assert "using ALIBABA_CODING_PLAN_API_KEY" in out
    assert "also read by model.alibaba" in out
    del env["ALIBABA_CODING_PLAN_API_KEY"]
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "model.alibaba-coding-plan")
    assert row["effective_key"] == "DASHSCOPE_API_KEY"


def test_unreadable_dotenv_is_unavailable_and_profile_setup_is_specific(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    root = tmp_path / "data"
    profile_env = tmp_path / "data-profiles" / "work" / ".env"
    profile_env.parent.mkdir(parents=True)
    profile_env.write_bytes(b"X" * (env_provenance.MAX_ENV_FILE_BYTES + 1))
    code, out, err = run(["-p", "work", "config", "env", "--credentials", "--json"],
                         {"JARVIS_HOME": str(root), "JARVIS_TESTING": "1"})
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "search.exa")
    assert row["status"] == "unavailable"
    assert "nerva -p work config env-path" in row["setup"]


def test_managed_source_lists_all_shadowed_layers(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agents.core import managed_scope

    repo_env = tmp_path / "repo.env"
    repo_env.write_text(f"EXA_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo_env)
    monkeypatch.setattr(managed_scope, "scope", lambda _env: SimpleNamespace(env={"EXA_API_KEY": SECRET}, problems=[]))
    monkeypatch.setattr(managed_scope, "env_pins", lambda *_args, **_kwargs: {"EXA_API_KEY": SECRET})
    env = {"JARVIS_HOME": str(tmp_path / "data"), "EXA_API_KEY": SECRET, "JARVIS_TESTING": "1"}
    code, out, err = run(["config", "env", "--credentials", "--json"], env)
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "search.exa")
    assert row["keys"][0]["source"] == env_provenance.LABELS[env_provenance.MANAGED]
    assert set(row["keys"][0]["also_set_in"]) == {"process environment", "repo .env"}


def test_value_resolution_failure_stays_unavailable_and_secret_free(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")

    def broken(_name, _env):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(env_provenance, "hub_value", broken)
    code, out, err = run(["config", "env", "--credentials", "--json"],
                         {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_TESTING": "1"})
    assert code == 0, err
    row = next(row for row in json.loads(out)["tools"] if row["id"] == "search.exa")
    assert row["status"] == "unavailable"
