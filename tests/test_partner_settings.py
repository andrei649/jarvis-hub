"""GAP-0 — the partner settings where something is already there: another value, another file, a key
in use, an administrator's pin, nobody to ask. A fresh install with ``--partner``, a second run and
the hub that starts from it are in ``tests/test_bootstrap_script.py``.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from agents.core import env_provenance, managed_scope, settings_db
from agents.core.security import anchor
from scripts import partner_settings as partner
from tests.platform_marks import make_reparse_link

NAMES = tuple(prefix + tail for prefix in ("JARVIS_", "NERVA_") for tail in (
    "HARDENED", "AUDIT_KEY", "PLUGIN_GRANTS", "PLUGIN_LEAST_PRIVILEGE", "PROFILE", "MANAGED_DIR", "KEY_DIR",
    "USER_HOME", "HOST", "USER_TOKEN", "SAFE_MODE", "ALLOW_INSECURE_BIND"))
KEY = "synthetic-audit-key-0123456789"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A hub's data folder and an empty place for each ``.env``; nothing of this machine's own."""
    for name in NAMES:
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    data, home, repo = tmp_path / "data", tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    environ = {"JARVIS_HOME": str(data), "JARVIS_USER_HOME": str(home), "JARVIS_KEY_DIR": str(tmp_path / "keys")}
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(settings_db, "DB_PATH", data / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", repo / ".env")
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    for table in ("_TABLE", "_FILES", "_LOADED", "_REPLACED"):
        monkeypatch.setattr(env_provenance, table, {})
    managed_scope.invalidate()

    def apply(**kwargs):
        """The step as its script runs it: the ``.env`` files are loaded into the process first."""
        env_provenance.refresh_names([partner.HARDENED, partner.AUDIT_KEY, partner.GRANTS])
        return partner.apply(environ, **kwargs)

    yield SimpleNamespace(tmp=tmp_path, data=data, env=home / ".env", repo_env=repo / ".env", environ=environ,
                          apply=apply, setenv=lambda name, value: (monkeypatch.setenv(name, value),
                                                                   environ.update({name: value})))
    managed_scope.invalidate()


def refused(box, reason, **kwargs):
    before = {path: path.read_bytes() for path in box.tmp.rglob(".env") if path.is_file()}
    with pytest.raises(partner.PartnerRefused) as caught:
        box.apply(**kwargs)
    assert caught.value.reason == reason
    assert {path: path.read_bytes() for path in box.tmp.rglob(".env") if path.is_file()} == before
    assert settings_db.get_value("product", "posture") == "off", "nothing was written"
    return caught.value.detail


def test_a_key_and_lines_of_the_owners_own_stay_and_only_what_is_missing_is_added(box):
    box.env.write_bytes(b"# mine\r\nOTHER='a b'\r\nJARVIS_AUDIT_KEY=" + KEY.encode()
                        + b"\r\nexport JARVIS_HARDENED=off  # later\r\n")
    box.env.chmod(0o644)
    done = box.apply(grants="none")
    assert box.env.read_bytes() == (b"# mine\r\nOTHER='a b'\r\nJARVIS_AUDIT_KEY=" + KEY.encode()
                                    + b"\r\nexport JARVIS_HARDENED=1  # later\r\nNERVA_PLUGIN_GRANTS=''\r\n")
    assert done["key"] == "kept" and KEY not in json.dumps(done)
    if os.name != "nt":
        assert box.env.stat().st_mode & 0o777 == 0o600


def test_the_file_that_wins_is_the_one_that_is_changed(box):
    box.repo_env.write_text("NERVA_HARDENED=0\n", encoding="utf-8")
    box.env.write_text("NERVA_HARDENED=1\n", encoding="utf-8")
    assert box.apply(grants="none")["env_file"] == str(box.repo_env)
    assert box.repo_env.read_text(encoding="utf-8").startswith("NERVA_HARDENED=1\nNERVA_AUDIT_KEY=")
    assert box.env.read_text(encoding="utf-8") == "NERVA_HARDENED=1\n"
    assert partner.check() == []


@pytest.mark.parametrize("name, value", [("NERVA_HARDENED", "0"), ("JARVIS_HARDENED", "ture"), ("NERVA_AUDIT_KEY", "")])
def test_a_value_of_this_shell_that_would_win_is_named_and_nothing_is_written(box, name, value):
    from agents.core import env_alias

    box.setenv(name, value)
    env_alias.normalize(os.environ)
    assert name.partition("_")[2] in refused(box, "process_env")


def test_a_value_only_this_shell_has_is_written_down_for_the_next_start(box):
    box.setenv("JARVIS_HARDENED", "1")
    box.setenv("JARVIS_AUDIT_KEY", KEY)
    done = box.apply(grants="none")
    text = box.env.read_text(encoding="utf-8")
    assert "NERVA_HARDENED=1\n" in text
    assert KEY not in text and "AUDIT_KEY" not in text and done["key_from"] == "environment"


def test_a_linked_env_file_is_refused_before_the_settings_change(box):
    real = box.tmp / "elsewhere.env"
    real.write_text("A=1\n", encoding="utf-8")
    make_reparse_link(box.env, real, scratch_root=box.tmp)
    if not box.env.is_file():
        pytest.skip("windows-lane symlink-privilege: only a link to a file is what this test is about")
    refused(box, "env_file", grants="none")
    assert real.read_text(encoding="utf-8") == "A=1\n"


def test_records_signed_before_still_verify_because_their_key_becomes_the_audit_key(box):
    log_path = box.data / "security" / "intent_log.json"
    log = anchor.IntentLog(log_path)
    log.record("jarvis", "note", "why", {"n": 1})
    assert box.apply(grants="none")["key"] == "taken over"
    assert os.environ["JARVIS_AUDIT_KEY"], "in force in this process"
    again = anchor.IntentLog(log_path)
    again.record("jarvis", "note", "why", {"n": 2})
    assert again.verify() == {"ok": True, "bad_seq": None, "n": 2}


def test_a_workspace_signed_with_a_key_of_its_own_is_not_broken_without_asking(box):
    anchor.IntentLog(box.data / "security" / "intent_log.json").record("jarvis", "note", "why", {"n": 1})
    from agents.core.workspace import audit, db

    place = db.existing_db_path()
    place.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(place) as conn:
        conn.execute("CREATE TABLE audit (id INTEGER PRIMARY KEY, key_fp TEXT)")
        conn.execute("INSERT INTO audit (key_fp) VALUES (?)", (audit.key_fingerprint(b"another-key"),))
    conn.close()
    audit.key_path().parent.mkdir(parents=True, exist_ok=True)
    audit.key_path().write_text("another-key", encoding="utf-8")
    detail = refused(box, "two_signing_keys", grants="none")
    assert "NERVA_AUDIT_KEY" in detail and "another-key" not in detail
    # the way out that it names
    box.env.write_text("NERVA_AUDIT_KEY=another-key\n", encoding="utf-8")
    assert box.apply(grants="none")["key"] == "kept"


@pytest.mark.parametrize("file, pin", [("config.yaml", "product: {posture: 'off'}\n"), (".env", "NERVA_HARDENED=0\n")])
def test_an_administrators_pin_is_not_written_over(box, file, pin):
    managed = box.tmp / "managed"
    managed.mkdir()
    (managed / file).write_text(pin, encoding="utf-8")
    box.setenv("JARVIS_MANAGED_DIR", str(managed))
    managed_scope.invalidate()
    with pytest.raises(managed_scope.ManagedRefused):
        box.apply(grants="none")
    assert not box.env.exists() and settings_db.get_value("product", "posture") == "off"


def test_a_stricter_guardrails_choice_stays(box):
    settings_db.put_category("security", {"guardrails_mode": "BLOCK"})
    done = box.apply(grants="none")
    assert settings_db.get_value("security", "guardrails_mode") == "BLOCK"
    assert "security.guardrails_mode" not in done["changed"]


def test_with_nobody_to_ask_no_agent_is_named_and_the_next_run_asks_once(box):
    done = box.apply()
    assert done["grants"] == [] and done["asked"] is False
    assert "GRANTS" not in box.env.read_text(encoding="utf-8")
    asked = []
    done = box.apply(ask=lambda: asked.append(1) or [])
    assert asked == [1] and done["changed"] == ["NERVA_PLUGIN_GRANTS"]
    assert box.apply(ask=lambda: asked.append(2))["changed"] == [] and asked == [1]
    assert box.apply(grants="telegram:pepper")["grants"] == ["telegram:pepper"]


def test_an_empty_line_of_a_copied_example_is_not_taken_for_an_answer(box):
    box.env.write_text("NERVA_HARDENED=0\nNERVA_PLUGIN_GRANTS=\n", encoding="utf-8")
    assert box.apply(ask=lambda: [("a2a", "stark")])["grants"] == ["a2a:stark"]


@pytest.mark.parametrize("grants, reason", [
    ("social_y:veronica", "unknown_plugin"), ("social_x:nobody", "unknown_agent"), ("social_x", "grant_unreadable"),
    ("social_x:frigga", "local_agent"), ("social_x:Ultron", "local_agent"), ("websearch:stark", "unknown_plugin"),
    ("1:stark", "unknown_plugin")])
def test_a_name_that_cannot_be_given_stops_the_step_before_anything_is_written(box, grants, reason):
    refused(box, reason, grants=grants)


def test_a_question_left_unanswered_writes_nothing(box):
    refused(box, "cancelled", ask=lambda: partner.ask_grants(io.StringIO("veronica\nsocial_x\n")))
    refused(box, "cancelled", ask=lambda: partner.ask_grants(io.StringIO("veronica\n")))


def test_naming_an_agent_again_replaces_its_plugins(box):
    typed = io.StringIO("veronica\n1 2\nveronica\nsocial_x, a2a\nstark\n\n\n")
    assert partner.ask_grants(typed) == [("a2a", "veronica"), ("social_x", "veronica")]


def test_what_would_stop_the_hub_from_starting_is_named(box):
    box.setenv("JARVIS_HOST", "0.0.0.0")
    with pytest.raises(partner.PartnerRefused) as caught:
        box.apply(grants="none")
    assert caught.value.reason == "check_failed" and "the hub would not start" in caught.value.detail


def test_the_change_is_on_the_audit_log_once_by_name_and_signed(box):
    box.apply(grants="none")
    box.apply(grants="none")
    with sqlite3.connect(box.data / "security" / "audit.db") as conn:
        rows = conn.execute("SELECT content_preview, hash_algo FROM security_events").fetchall()
    conn.close()
    assert len(rows) == 1 and rows[0][1] == "hmac-sha256"
    assert "NERVA_HARDENED" in rows[0][0] and "product.posture" in rows[0][0]
    assert os.environ["JARVIS_AUDIT_KEY"] not in rows[0][0]


def test_what_is_piped_in_is_never_taken_for_an_answer(monkeypatch):
    """``curl … | bash``: the standard input is the rest of the install script."""
    monkeypatch.setattr("sys.stdin", io.StringIO("echo the script\n"))
    monkeypatch.setattr("sys.stderr", io.StringIO())
    assert partner._terminal() is None


def test_a_change_that_is_not_on_the_audit_log_is_said(box, monkeypatch):
    from agents.core.security import audit

    monkeypatch.setattr(audit, "open_offline", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    assert box.apply(grants="none")["recorded"] is False
    assert settings_db.get_value("product", "posture") == "design_partner"


@pytest.mark.parametrize("left", ["nothing", "another key", "only the audit log"])
def test_records_signed_with_a_key_that_is_not_here_stop_the_step(box, monkeypatch, left):
    """A hub whose service gives it ``NERVA_AUDIT_KEY``: this shell does not have it, and a new key
    would make every record it signed read as tampered with."""
    from agents.core.security import audit

    log_path, audit_path = box.data / "security" / "intent_log.json", box.data / "security" / "audit.db"
    monkeypatch.setenv("JARVIS_AUDIT_KEY", KEY)
    if left != "only the audit log":
        anchor.IntentLog(log_path).record("jarvis", "note", "why", {"n": 1})
    else:
        assert partner._record("a change of settings")
    monkeypatch.delenv("JARVIS_AUDIT_KEY")
    if left == "another key":
        (box.tmp / "keys").mkdir()
        (box.tmp / "keys" / "intent_log.key").write_text("another-key", encoding="utf-8")
    detail = refused(box, "signing_key_elsewhere", grants="none")
    assert "NERVA_AUDIT_KEY" in detail and "another-key" not in detail
    # the way out that it names
    box.env.write_text(f"NERVA_AUDIT_KEY={KEY}\n", encoding="utf-8")
    assert box.apply(grants="none")["key"] == "kept"
    assert anchor.IntentLog(log_path).verify()["ok"]
    log = audit.AuditLogger(str(audit_path))
    assert log.verify_chain() == (True, None)
    log._conn.close()


def test_a_key_taken_over_before_is_found_again_when_its_line_is_gone(box, monkeypatch):
    anchor.IntentLog(box.data / "security" / "intent_log.json").record("jarvis", "note", "why", {"n": 1})
    assert box.apply(grants="none")["key"] == "taken over"
    monkeypatch.delenv("JARVIS_AUDIT_KEY")
    box.env.write_text("NERVA_HARDENED=1\nNERVA_PLUGIN_GRANTS=''\n", encoding="utf-8")
    assert box.apply(grants="none")["key"] == "taken over"
    with sqlite3.connect(box.data / "security" / "audit.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM security_events").fetchone() == (2,)
    conn.close()
