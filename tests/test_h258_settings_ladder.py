"""H258 — the settings store's schema version, migration ladder and post-migration report.

A store is stamped with this build's version; a store below the support floor is not
auto-migrated and one above this build is never stamped down; rename / reshape / retire
steps carry the owner's value across (or keep it aside, named), never orphan it; and the
report names the settings and environment variables new since the previous version —
names only, never a value.
"""

from __future__ import annotations

import io
import json
import sqlite3

import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main
from agents.core import env_registry, settings_db, settings_ladder
from agents.core.settings_ladder import Step


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    return tmp_path


def _sql(sql, args=()):
    conn = sqlite3.connect(settings_db.DB_PATH)
    try:
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def _reinit(monkeypatch):
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.ensure_initialized()


def _meta(key):
    rows = _sql("SELECT value FROM settings_meta WHERE key=?", (key,))
    return rows[0][0] if rows else None


def _report():
    raw = _meta("last_report")
    return json.loads(raw) if raw else None


def _raw(category, key):
    rows = _sql("SELECT value, kind FROM settings WHERE category=? AND key=?", (category, key))
    return rows[0] if rows else None


def _put_raw(category, key, value, kind="text"):
    _sql("INSERT OR REPLACE INTO settings (category, key, value, label, kind, opts) VALUES (?,?,?,?,?,?)",
         (category, key, json.dumps(value), key, kind, "[]"))


def _cli(argv):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""), client_factory=lambda env: None)
    return main(argv, context=ctx), out.getvalue(), err.getvalue()


# ── the stamp and the report ─────────────────────────────────────────────────


def test_a_new_store_is_stamped_and_reports_nothing(store):
    settings_db.ensure_initialized()
    assert _meta("schema_version") == str(settings_ladder.STORE_VERSION)
    assert _report() is None
    assert json.loads(_meta("env_names")) == list(env_registry.entries())


def test_an_older_store_is_stamped_and_told_what_is_new(store, monkeypatch):
    settings_db.ensure_initialized()
    # an earlier build: no stamp, no env names recorded, one declaration it did not have
    _sql("DELETE FROM settings_meta")
    _sql("DELETE FROM settings WHERE category='llm' AND key='tool_loop_max_iterations'")
    _reinit(monkeypatch)
    report = _report()
    assert report["from_version"] == 0 and report["to_version"] == settings_ladder.STORE_VERSION
    assert report["new_settings"] == ["llm.tool_loop_max_iterations"]
    assert report["new_env"] == []                        # nothing recorded to compare against
    assert _meta("schema_version") == str(settings_ladder.STORE_VERSION)


def test_environment_variables_new_since_the_previous_build_are_named(store, monkeypatch):
    settings_db.ensure_initialized()
    names = list(env_registry.entries())
    _sql("UPDATE settings_meta SET value=? WHERE key='env_names'", (json.dumps(names[2:]),))
    _reinit(monkeypatch)
    assert _report()["new_env"] == names[:2]
    code, out, _ = _cli(["config", "check"])
    assert code == EXIT_OK
    assert f"settings store schema: version {settings_ladder.STORE_VERSION}" in out
    assert f"new environment variable {names[0]}" in out
    # the next start with nothing new keeps the last report as it was
    _reinit(monkeypatch)
    assert _report()["new_env"] == names[:2]


# ── the floor and a newer build ──────────────────────────────────────────────


def test_a_store_below_the_support_floor_is_not_migrated(store, monkeypatch):
    settings_db.ensure_initialized()
    _sql("UPDATE settings_meta SET value='1' WHERE key='schema_version'")
    _put_raw("legacy", "old_key", 12, "number")
    monkeypatch.setattr(settings_ladder, "STORE_VERSION", 3)
    monkeypatch.setattr(settings_ladder, "SUPPORT_FLOOR", 2)
    monkeypatch.setattr(settings_ladder, "STEPS", (
        Step(3, "rename", ("legacy", "old_key"), "renamed", to=("llm", "tool_loop_max_iterations")),))
    _reinit(monkeypatch)
    report = _report()
    assert report["refused"] == "too_old" and "older than 2" in report["detail"]
    assert _meta("schema_version") == "1"                 # not stamped past what ran
    assert _raw("legacy", "old_key") is not None          # the value is untouched
    code, out, _ = _cli(["config", "check"])
    assert code == EXIT_FAILED and "older than 2" in out
    code, out, err = _cli(["config", "migrate", "--dry-run"])
    assert code == EXIT_FAILED and "refused" in out and "older than 2" in out


def test_a_store_a_newer_build_stamped_is_never_stamped_down(store, monkeypatch):
    settings_db.ensure_initialized()
    _sql("UPDATE settings_meta SET value='9' WHERE key='schema_version'")
    _reinit(monkeypatch)
    assert _meta("schema_version") == "9" and _report()["refused"] == "newer"


# ── rename / reshape / retire ────────────────────────────────────────────────


def _ladder(monkeypatch, *steps):
    monkeypatch.setattr(settings_ladder, "STORE_VERSION", 2)
    monkeypatch.setattr(settings_ladder, "STEPS", tuple(steps))


def test_rename_carries_the_owners_value_and_drops_the_old_key(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("legacy", "old_key", 12, "number")
    _ladder(monkeypatch, Step(2, "rename", ("legacy", "old_key"), "renamed in v2",
                              to=("llm", "tool_loop_max_iterations")))
    code, out, _ = _cli(["config", "migrate", "--dry-run"])
    assert code == EXIT_OK and "rename   legacy.old_key" in out and "llm.tool_loop_max_iterations" in out
    _reinit(monkeypatch)
    assert settings_db.get_value("llm", "tool_loop_max_iterations") == 12
    assert _raw("legacy", "old_key") is None
    step = _report()["steps"][0]
    assert step["carried"] is True and step["to"] == "llm.tool_loop_max_iterations"
    assert _meta("schema_version") == "2"
    # a second start runs nothing again
    _reinit(monkeypatch)
    assert settings_db.get_value("llm", "tool_loop_max_iterations") == 12


def test_rename_never_overwrites_a_value_the_owner_set_on_the_new_key(store, monkeypatch):
    settings_db.ensure_initialized()
    settings_db.put_category("llm", {"tool_loop_max_iterations": 5})
    _put_raw("legacy", "old_key", 12, "number")
    _ladder(monkeypatch, Step(2, "rename", ("legacy", "old_key"), "renamed",
                              to=("llm", "tool_loop_max_iterations")))
    _reinit(monkeypatch)
    assert settings_db.get_value("llm", "tool_loop_max_iterations") == 5
    step = _report()["steps"][0]
    assert step["carried"] is False and step["kept_in"] == "settings_retired"
    kept = _sql("SELECT category, key, value FROM settings_retired")
    assert kept == [("legacy", "old_key", "12")]
    conn = sqlite3.connect(settings_db.DB_PATH)
    try:
        listed = settings_ladder.retired(conn)
    finally:
        conn.close()
    assert listed[0]["setting"] == "legacy.old_key" and listed[0]["value"] == 12   # not a secret: shown


def test_rename_leaves_an_untouched_old_default_behind(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("legacy", "old_key", 8, "number")
    _ladder(monkeypatch, Step(2, "rename", ("legacy", "old_key"), "renamed", to=("llm", "tool_loop_max_iterations"),
                              old_default=8, has_old_default=True))
    _reinit(monkeypatch)
    declared = settings_db._SPEC[("llm", "tool_loop_max_iterations")]["value"]
    assert settings_db.get_value("llm", "tool_loop_max_iterations") == declared
    assert _raw("legacy", "old_key") is None and _report()["steps"][0]["carried"] is False


def test_rename_of_an_encrypted_secret_keeps_it_encrypted(store, monkeypatch):
    settings_db.ensure_initialized()
    secret_key = sorted(settings_db.SECRET_KEYS)[0]
    category = next(c for (c, k) in settings_db._SPEC if k == secret_key)
    settings_db.put_category(category, {secret_key: "sk-h258-secret-value-123456"})
    stored = _raw(category, secret_key)[0]
    assert "sk-h258" not in stored                        # encrypted at rest
    _sql("UPDATE settings SET key='old_secret' WHERE category=? AND key=?", (category, secret_key))
    _sql("DELETE FROM settings WHERE category=? AND key=?", (category, secret_key))
    _reinit(monkeypatch)                                  # the new key is seeded empty again
    _ladder(monkeypatch, Step(2, "rename", (category, "old_secret"), "renamed", to=(category, secret_key)))
    _reinit(monkeypatch)
    assert _raw(category, secret_key)[0] == stored        # moved as stored, still encrypted
    assert settings_db.get_value(category, secret_key) == "sk-h258-secret-value-123456"
    assert "sk-h258" not in json.dumps(_report())


def test_reshape_converts_the_value_or_keeps_it_aside(store, monkeypatch):
    settings_db.ensure_initialized()
    _sql("UPDATE settings SET value=?, kind='text' WHERE category='general' AND key='wake_words'",
         (json.dumps("nerva, computer"),))
    _ladder(monkeypatch, Step(2, "reshape", ("general", "wake_words"), "a comma list became tags",
                              transform=lambda old: [w.strip() for w in old.split(",") if w.strip()]))
    _reinit(monkeypatch)
    assert settings_db.get_value("general", "wake_words") == ["nerva", "computer"]
    assert _raw("general", "wake_words")[1] == "tags"
    assert _report()["steps"][0]["carried"] is True


def test_a_reshape_that_cannot_convert_keeps_the_old_value_aside(store, monkeypatch):
    settings_db.ensure_initialized()
    _sql("UPDATE settings SET value=?, kind='text' WHERE category='general' AND key='wake_words'",
         (json.dumps("nerva"),))
    _ladder(monkeypatch, Step(2, "reshape", ("general", "wake_words"), "tags",
                              transform=lambda old: int("not a number")))
    _reinit(monkeypatch)
    declared = settings_db._SPEC[("general", "wake_words")]["value"]
    assert settings_db.get_value("general", "wake_words") == declared
    assert _sql("SELECT category, key, value FROM settings_retired") == [("general", "wake_words", '"nerva"')]
    assert _report()["steps"][0]["carried"] is False


def test_retire_removes_the_setting_and_keeps_its_value_aside(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("legacy", "gone", {"a": 1}, "json")
    _ladder(monkeypatch, Step(2, "retire", ("legacy", "gone"), "the feature was removed"))
    _reinit(monkeypatch)
    assert _raw("legacy", "gone") is None
    assert _sql("SELECT category, key, why FROM settings_retired") == [("legacy", "gone", "the feature was removed")]
    code, out, _ = _cli(["config", "check"])
    assert code == EXIT_OK and "retire legacy.gone" in out


def test_config_migrate_applies_the_ladder_and_prints_the_report(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("legacy", "gone", 1, "number")
    _ladder(monkeypatch, Step(2, "retire", ("legacy", "gone"), "removed"))
    code, out, err = _cli(["config", "migrate"])
    assert code == EXIT_OK, err
    assert "retire   legacy.gone" in out and "since the previous version" in out
    assert _raw("legacy", "gone") is None and _meta("schema_version") == "2"


def test_every_shipped_step_targets_a_declared_setting_and_never_converts_a_secret():
    for step in settings_ladder.STEPS:
        assert step.kind in settings_ladder.KINDS
        assert settings_ladder.SUPPORT_FLOOR < step.version <= settings_ladder.STORE_VERSION
        if step.kind != "retire":
            target = step.to if step.kind == "rename" else step.setting
            assert target in settings_db._SPEC
        if step.transform is not None:
            assert step.setting[1] not in settings_db.SECRET_KEYS
    versions = [s.version for s in settings_ladder.STEPS]
    assert versions == sorted(versions)


# ── review of 1bb285d0: M3 (secrets and the enc:: prefix), M4, M5, m1, m6 ─────────────────


def _row(conn, category, key):
    row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (category, key)).fetchone()
    return None if row is None else row[0]


def test_rename_into_an_encrypted_setting_stores_ciphertext_not_plaintext(store):
    # review r1a
    settings_db.init_db()
    conn = settings_db.get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (category, key, value, label, kind, opts) "
                     "VALUES ('plugins','old_twilio_token',?,'old','text','[]')",
                     (json.dumps("tw-plaintext-secret-0123456789"),))
        conn.execute("UPDATE settings SET value=? WHERE category='plugins' AND key='twilio_auth_token'",
                     (json.dumps(""),))
        step = Step(version=2, kind="rename", setting=("plugins", "old_twilio_token"),
                    to=("plugins", "twilio_auth_token"), why="renamed")
        report = settings_ladder.run(conn, spec=settings_db._SPEC, validate=settings_db._ladder_validate,
                                     steps=[step], current=2, floor=0, env_names=[])
        conn.commit()
        raw = _row(conn, "plugins", "twilio_auth_token")
    finally:
        conn.close()
    assert raw is not None and "tw-plaintext-secret" not in raw
    assert report["steps"][0]["carried"] is True
    assert settings_db.get_value("plugins", "twilio_auth_token") == "tw-plaintext-secret-0123456789"


def test_a_plaintext_enc_prefix_does_not_skip_the_new_declarations_validation(store):
    # review r1b
    settings_db.init_db()
    target = next((c, k) for (c, k), spec in settings_db._SPEC.items()
                  if spec.get("kind") == "select" and spec.get("opts") and k not in settings_db.SECRET_KEYS)
    conn = settings_db.get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (category, key, value, label, kind, opts) "
                     "VALUES (?, 'legacy_choice', ?, 'old', 'text', '[]')",
                     (target[0], json.dumps("enc::v1::not-a-ciphertext-just-text")))
        step = Step(version=2, kind="rename", setting=(target[0], "legacy_choice"), to=target, why="renamed")
        report = settings_ladder.run(conn, spec=settings_db._SPEC, validate=settings_db._ladder_validate,
                                     steps=[step], current=2, floor=0, env_names=[])
        conn.commit()
        raw = _row(conn, *target)
    finally:
        conn.close()
    assert "not-a-ciphertext" not in (raw or "")
    assert report["steps"][0]["carried"] is False


def test_a_secret_kept_aside_stays_encrypted_and_is_listed_masked(store, monkeypatch):
    settings_db.ensure_initialized()
    secret_key = sorted(settings_db.SECRET_KEYS)[0]
    category = next(c for (c, k) in settings_db._SPEC if k == secret_key)
    settings_db.put_category(category, {secret_key: "sk-h258-kept-aside-0123456789"})
    _ladder(monkeypatch, Step(2, "retire", (category, secret_key), "gone"))
    _reinit(monkeypatch)
    kept = _sql("SELECT value FROM settings_retired")
    assert kept and "sk-h258-kept-aside" not in kept[0][0]
    code, out, _ = _cli(["config", "retired"])
    assert code == EXIT_OK and f"{category}.{secret_key}" in out and "sk-h258" not in out
    code, out, _ = _cli(["config", "retired", "--purge"])
    assert code != EXIT_OK and _sql("SELECT COUNT(*) FROM settings_retired")[0][0] == 1
    code, out, _ = _cli(["config", "retired", "--purge", "--yes"])
    assert code == EXIT_OK and _sql("SELECT COUNT(*) FROM settings_retired")[0][0] == 0


def test_a_plaintext_credential_kept_aside_is_encrypted(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("legacy", "old_note", "use sk-live-abcdefghijklmnopqrstuvwxyz0123456789 here", "text")
    _ladder(monkeypatch, Step(2, "retire", ("legacy", "old_note"), "gone"))
    _reinit(monkeypatch)
    kept = _sql("SELECT value FROM settings_retired")[0][0]
    assert "sk-live" not in kept and json.loads(kept).startswith("enc::v1::")


def test_boot_on_a_refused_store_leaves_its_values_untouched(store, monkeypatch):
    # review r2
    settings_db.init_db()
    _sql("UPDATE settings SET value=? WHERE category='llm' AND key='guest_tools'", (json.dumps(["echo", "time"]),))
    _sql("DELETE FROM settings_migrations")
    _sql("INSERT OR REPLACE INTO settings_meta (key, value) VALUES ('schema_version', '-1')")
    _reinit(monkeypatch)
    assert _report().get("refused") == "too_old"
    assert json.loads(_raw("llm", "guest_tools")[0]) == ["echo", "time"]
    code, out, err = _cli(["config", "migrate"])
    assert code == EXIT_FAILED and "not migrated" in err
    assert json.loads(_raw("llm", "guest_tools")[0]) == ["echo", "time"]


@pytest.mark.parametrize("raw", ["null", "5", "true", '[["NERVA_X"]]'])
def test_init_survives_a_corrupt_env_names_row(store, monkeypatch, raw):
    # review r7
    settings_db.init_db()
    _sql("INSERT OR REPLACE INTO settings_meta (key, value) VALUES ('env_names', ?)", (raw,))
    _reinit(monkeypatch)
    assert settings_db.get_value("llm", "tool_loop_max_iterations") is not None


@pytest.mark.parametrize("report", [
    {"at": 1e300, "from_version": 0, "to_version": 1, "steps": [], "new_settings": ["a.b"]},
    {"at": "yesterday", "from_version": 0, "to_version": 1, "steps": [], "new_settings": ["a.b"]},
    {"at": 0, "steps": [{"kind": "rename", "setting": "a.b", "to": 5}]},
    {"at": 0, "new_env": [["NERVA_X"]]},
    {"at": 0, "steps": "not a list", "new_settings": {"a": 1}, "refused": "too_old", "detail": ["x"]},
])
def test_config_check_survives_a_corrupt_report(store, report):
    # review r6
    settings_db.init_db()
    _sql("INSERT OR REPLACE INTO settings_meta (key, value) VALUES ('last_report', ?)", (json.dumps(report),))
    code, out, _ = _cli(["config", "check"])          # must not raise
    assert code in (EXIT_OK, EXIT_FAILED) and "since the previous version" in out


# ── saved MCP server definitions: upgraded, kept aside, rolled back ──────────────────────
#
# The audit's closing check for H258: "Upgrade an obsolete MCP definition. Quarantine
# invalid entries and demonstrate rollback." A hand edit, an import or `config set` can save
# a transport or trust tier in any alias the loader accepts, or a transport the client never
# speaks (the deprecated HTTP+SSE, refused at connect: DRA-25); the loader skips an entry it
# cannot read and keeps the last of a repeated name, and the next save writes back only what
# it loaded, so the rest is erased. The entry check runs once per store: a definition spelled
# the old way is rewritten, an entry the loader cannot use is kept aside (never dropped), a
# failed run changes nothing, and the owner can put a kept-aside entry back.

_CANARY = "h258-synthetic-canary-0123456789abcdef"      # never a real credential
_OBSOLETE = {"name": "files", "transport": "  STDIO  ", "command": "mcp-files --root data",
             "trust": "readonly", "tools_deny": ["delete_*"], "timeout": 20}
_UPGRADED = {**_OBSOLETE, "transport": "stdio", "trust": "read-only"}
_HEALTHY = {"name": "notes", "transport": "stdio", "command": "mcp-notes", "trust": "read-only"}
_SSE = {"name": "legacy", "transport": "sse", "url": "https://legacy.example.test/sse",
        "headers": {"Authorization": "Bearer " + _CANARY}}
_SHADOWED = {"name": "notes", "transport": "stdio", "command": "mcp-notes-old", "trust": "full"}
_UNNAMED = {"transport": "stdio", "command": "mcp-anon"}
_LOOSE = "mcp-loose --flag"


def _servers():
    return json.loads(_raw("mcp", "servers")[0])


def _kept_aside():
    return _sql("SELECT id, category, key, kind, why, value FROM settings_retired ORDER BY id")


def _earlier_store(monkeypatch, servers):
    """A store as an earlier build left it: *servers* saved, the entry check never run."""
    settings_db.ensure_initialized()
    _put_raw("mcp", "servers", servers, "json")
    _sql("DELETE FROM settings_migrations WHERE name=?", (settings_ladder.MCP_SERVERS.name,))
    _reinit(monkeypatch)


def _snapshot():
    return {table: _sql(f"SELECT * FROM {table} ORDER BY 1, 2")      # noqa: S608 — fixed table names
            for table in ("settings", "settings_meta", "settings_migrations", "settings_retired")}


def test_an_obsolete_mcp_definition_is_upgraded_and_unusable_entries_are_kept_aside(store, monkeypatch):
    from agents.core.mcp import saved_reload
    from agents.core.mcp.client import MCPManager

    saved = [_OBSOLETE, _SSE, _SHADOWED, _UNNAMED, _LOOSE, _HEALTHY]
    with pytest.raises(saved_reload.SavedReloadRefused):
        saved_reload.candidates(saved)                    # before: one bad entry refuses the whole list
    _earlier_store(monkeypatch, saved)

    # the obsolete definition is rewritten in this build's spelling, every other key as it was
    assert _servers() == [_UPGRADED, _HEALTHY]
    # the entries the loader cannot use are out of the list and kept, one row each
    kept = _kept_aside()
    assert [(row[1], row[2], row[3]) for row in kept] == [("mcp", "servers", "entry")] * 4
    whys = [row[4] for row in kept]
    assert "entry 2 'legacy'" in whys[0] and "'sse'" in whys[0]
    assert "entry 3 'notes'" in whys[1] and "same name" in whys[1]
    assert whys[2].startswith("entry 4:") and "no name" in whys[2]
    assert whys[3].startswith("entry 5:") and "not a server object" in whys[3]
    assert json.loads(kept[2][5]) == _UNNAMED            # no credential in it: kept as it was stored
    # the report names them (labels only) and never carries a value
    line = _report()["steps"][0]
    assert (line["kind"], line["setting"], line["kept_in"]) == ("entries", "mcp.servers", "settings_retired")
    assert line["rewritten"] == ["entry 1 'files'"]
    assert [row["entry"] for row in line["kept_aside"]] == ["entry 2 'legacy'", "entry 3 'notes'", "entry 4", "entry 5"]
    everything = json.dumps(_report()) + json.dumps([list(row) for row in kept])
    assert _CANARY not in everything                      # a kept credential is encrypted, the report has none
    assert "mcp-loose" not in json.dumps(_report()) and "mcp-anon" not in json.dumps(_report())
    # what is left is what the loader registers and what a saved reload accepts
    manager = MCPManager()
    manager.load_from_config(_servers())
    assert sorted(manager.servers) == ["files", "notes"]
    assert manager.servers["notes"].command == "mcp-notes" and manager.servers["files"].trust == "read-only"
    assert sorted(saved_reload.candidates(_servers())[0]) == ["files", "notes"]


def test_config_check_and_retired_show_the_kept_aside_entries_without_a_credential(store, monkeypatch):
    _earlier_store(monkeypatch, [_OBSOLETE, _SSE, _UNNAMED])
    code, out, err = _cli(["config", "check"])
    assert code == EXIT_OK, err
    assert "entries mcp.servers" in out
    assert "rewritten in this build's spelling: entry 1 'files'" in out
    assert "kept aside, not loaded: entry 2 'legacy'" in out and "kept aside, not loaded: entry 3" in out
    assert "nerva config retired --restore" in out
    code, listed, err = _cli(["config", "retired"])
    assert code == EXIT_OK, err
    assert "mcp.servers" in listed and "entry 2 'legacy'" in listed and "mcp-anon" in listed
    assert _CANARY not in out + listed


def test_the_entry_check_runs_once_so_the_owners_later_list_stands(store, monkeypatch):
    _earlier_store(monkeypatch, [_SSE, _HEALTHY])
    assert _servers() == [_HEALTHY] and len(_kept_aside()) == 1
    _put_raw("mcp", "servers", [_HEALTHY, _SSE], "json")  # the owner's own write, afterwards
    _reinit(monkeypatch)
    assert _servers() == [_HEALTHY, _SSE] and len(_kept_aside()) == 1


def test_a_broken_later_duplicate_never_brings_back_the_entry_it_shadowed(store, monkeypatch):
    # The loader keeps the last entry of a name: here a server that never connects. The
    # earlier definition was not live before the upgrade and is not made live by it.
    _earlier_store(monkeypatch, [_HEALTHY, {**_SSE, "name": "notes"}])
    assert _servers() == []
    whys = [row[4] for row in _kept_aside()]
    assert whys[0].startswith("entry 1 'notes':") and "same name as entry 2" in whys[0]
    assert whys[1].startswith("entry 2 'notes':") and "'sse'" in whys[1]


def test_a_new_store_records_the_entry_check_and_a_current_list_is_not_rewritten(store, monkeypatch):
    settings_db.ensure_initialized()
    name = settings_ladder.MCP_SERVERS.name
    assert _sql("SELECT COUNT(*) FROM settings_migrations WHERE name=?", (name,)) == [(1,)]
    _earlier_store(monkeypatch, [_HEALTHY, _UPGRADED])    # nothing obsolete, nothing unusable
    assert _servers() == [_HEALTHY, _UPGRADED] and _kept_aside() == [] and _report() is None
    assert _sql("SELECT COUNT(*) FROM settings_migrations WHERE name=?", (name,)) == [(1,)]


def test_a_saved_value_that_is_not_a_list_is_kept_aside_whole(store, monkeypatch):
    _earlier_store(monkeypatch, {"files": {"command": "mcp-files"}})
    assert _servers() == []
    kept = _kept_aside()
    assert [(row[1], row[2], row[3]) for row in kept] == [("mcp", "servers", "json")]
    assert json.loads(kept[0][5]) == {"files": {"command": "mcp-files"}}
    code, out, err = _cli(["config", "retired", "--restore", str(kept[0][0])])
    assert code == EXIT_FAILED and "whole setting" in err and _servers() == []


def test_a_store_the_ladder_refuses_gets_no_entry_check(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("mcp", "servers", [_SSE], "json")
    _sql("DELETE FROM settings_migrations")
    _sql("UPDATE settings_meta SET value='9' WHERE key='schema_version'")
    _reinit(monkeypatch)
    assert _servers() == [_SSE] and _kept_aside() == []
    assert _sql("SELECT COUNT(*) FROM settings_migrations WHERE name=?", (settings_ladder.MCP_SERVERS.name,)) == [(0,)]


def test_an_entry_check_that_cannot_judge_changes_nothing_and_says_so(store, monkeypatch):
    def broken(value):
        raise TypeError("a judge that cannot read the list")

    check = settings_ladder.EntryCheck("mcp.servers:broken", ("mcp", "servers"), "a test check", broken)
    monkeypatch.setattr(settings_ladder, "ENTRY_CHECKS", (check,))
    settings_db.ensure_initialized()
    _put_raw("mcp", "servers", [_SSE], "json")
    _sql("DELETE FROM settings_migrations WHERE name=?", (check.name,))
    _reinit(monkeypatch)                                  # the store still opens
    assert _servers() == [_SSE] and _kept_aside() == []
    line = _report()["steps"][0]
    assert line["kind"] == "entries" and line["carried"] is False and "TypeError" in line["problem"]
    assert _sql("SELECT COUNT(*) FROM settings_migrations WHERE name=?", (check.name,)) == [(0,)]   # tried again


def test_a_migration_that_fails_before_it_commits_leaves_the_store_as_it_was(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("mcp", "servers", [_OBSOLETE, _SSE], "json")
    _put_raw("legacy", "gone", 7, "number")
    _sql("DELETE FROM settings_migrations WHERE name=?", (settings_ladder.MCP_SERVERS.name,))
    before = _snapshot()
    _ladder(monkeypatch, Step(2, "retire", ("legacy", "gone"), "removed"))
    refresh_labels = settings_db._refresh_labels

    def interrupted(conn):                                # after the ladder wrote, before the commit
        assert json.loads(conn.execute("SELECT value FROM settings WHERE category='mcp' AND key='servers'")
                          .fetchone()[0]) == [_UPGRADED]
        raise RuntimeError("the upgrade was interrupted")

    monkeypatch.setattr(settings_db, "_refresh_labels", interrupted)
    monkeypatch.setattr(settings_db, "_initialized", False)
    with pytest.raises(RuntimeError, match="interrupted") as failed:
        settings_db.ensure_initialized()
    # rolled back: values, stamp, markers and the kept-aside table are exactly as they were
    assert _snapshot() == before
    # and the failed run holds nothing open — the same store migrates on the next start
    # (the exception, with the frame that owned the connection, is still alive here)
    monkeypatch.setattr(settings_db, "_refresh_labels", refresh_labels)
    settings_db.ensure_initialized()
    assert failed.value is not None
    assert _servers() == [_UPGRADED] and _raw("legacy", "gone") is None and _meta("schema_version") == "2"
    assert sorted(row[3] for row in _kept_aside()) == ["entry", "number"]


def test_config_migrate_dry_run_names_the_entry_check_and_writes_nothing(store, monkeypatch):
    settings_db.ensure_initialized()
    _put_raw("mcp", "servers", [_OBSOLETE, _SSE, _UNNAMED], "json")
    _sql("DELETE FROM settings_migrations WHERE name=?", (settings_ladder.MCP_SERVERS.name,))
    code, out, err = _cli(["config", "migrate", "--dry-run"])
    assert code == EXIT_OK, err
    assert "entries  mcp.servers" in out and "1 to rewrite, 2 to keep aside" in out
    assert _servers() == [_OBSOLETE, _SSE, _UNNAMED] and _kept_aside() == []
    code, out, err = _cli(["config", "migrate"])
    assert code == EXIT_OK, err
    assert "entries  mcp.servers" in out and "1 rewritten, 2 kept aside" in out
    assert _servers() == [_UPGRADED] and len(_kept_aside()) == 2
    code, out, err = _cli(["config", "migrate", "--dry-run"])
    assert code == EXIT_OK and "entries" not in out       # once per store


class _AuditRows:
    def __init__(self):
        self.rows: list[tuple[str, str]] = []

    def log(self, event):
        self.rows.append((event.action_taken, event.content_preview))


def test_the_owner_puts_a_kept_aside_entry_back_and_the_copy_stays(store, monkeypatch):
    from agents.cli import nerva

    audit = _AuditRows()
    monkeypatch.setattr(nerva, "_audit_log", lambda: audit)
    _earlier_store(monkeypatch, [_HEALTHY, _SSE, _UNNAMED, _SHADOWED, _HEALTHY])
    assert _servers() == [_HEALTHY]
    ids = {row[4].split(":")[0]: row[0] for row in _kept_aside()}
    # every earlier entry of a name a later entry repeats is kept aside, an identical copy too
    assert sorted(ids) == ["entry 1 'notes'", "entry 2 'legacy'", "entry 3", "entry 4 'notes'"]
    legacy, unnamed, shadowed = ids["entry 2 'legacy'"], ids["entry 3"], ids["entry 4 'notes'"]

    code, out, err = _cli(["config", "retired", "--restore", str(legacy)])
    assert code == EXIT_OK, err
    assert _servers() == [_HEALTHY, _SSE]                 # as it was saved, its credential included
    assert "mcp.servers" in out and "restart" in out and f"--purge {legacy}" in out
    assert _CANARY not in out + err + json.dumps(audit.rows)
    assert ("settings_retired_restore", f"settings: kept-aside entry #{legacy} put back into mcp.servers (via cli)") \
        in audit.rows
    assert len(_kept_aside()) == 4                        # the kept copy stays until it is purged
    # a second time it is already there: refused, nothing written
    code, out, err = _cli(["config", "retired", "--restore", str(legacy)])
    assert code == EXIT_FAILED and "already" in err and _servers() == [_HEALTHY, _SSE]
    # an entry of a name the list holds would replace that server at load: refused
    code, out, err = _cli(["config", "retired", "--restore", str(shadowed)])
    assert code == EXIT_FAILED and "already" in err and _servers() == [_HEALTHY, _SSE]
    # an entry a write of the list refuses stays kept aside
    code, out, err = _cli(["config", "retired", "--restore", str(unnamed)])
    assert code == EXIT_FAILED and "non-empty name" in err and _servers() == [_HEALTHY, _SSE]
    # an id that is not kept aside, and --restore with --purge
    code, out, err = _cli(["config", "retired", "--restore", "9999"])
    assert code == EXIT_FAILED and "9999" in err
    code, out, err = _cli(["config", "retired", "--restore", str(legacy), "--purge", "--yes"])
    assert code != EXIT_OK and len(_kept_aside()) == 4
    # the next start does not take the owner's choice away again
    _reinit(monkeypatch)
    assert _servers() == [_HEALTHY, _SSE]


def test_a_managed_list_refuses_a_restore(store, monkeypatch):
    from agents.core import managed_scope

    _earlier_store(monkeypatch, [_HEALTHY, _SSE])
    kept_id = _kept_aside()[0][0]

    def pinned(category, key, value=None):
        raise managed_scope.ManagedRefused("mcp.servers is managed by your administrator")

    monkeypatch.setattr(managed_scope, "check_setting_write", pinned)
    code, out, err = _cli(["config", "retired", "--restore", str(kept_id)])
    assert code == EXIT_FAILED and "managed" in err and _servers() == [_HEALTHY]


def test_a_credential_shaped_name_is_never_echoed(store, monkeypatch):
    token = "sk-live-" + "a1b2c3d4" * 5
    _earlier_store(monkeypatch, [{"name": token, "transport": "sse"}, {"name": "x" * 300, "transport": "sse"}])
    shown = json.dumps(_report()) + json.dumps([row[4] for row in _kept_aside()])
    assert token not in shown and "x" * 65 not in shown
    assert [row["entry"] for row in _report()["steps"][0]["kept_aside"]] == ["entry 1", "entry 2"]


_RUN = {"name": "a", "command": "run-a"}
_URL = {"name": "a", "url": "https://a.example.test/mcp"}
_PROBES = [
    _RUN, {**_RUN, "transport": None}, {**_RUN, "transport": ""}, {**_RUN, "transport": "STDIO"},
    {**_URL, "transport": " Http "}, {**_URL, "transport": "streamable_http"}, {**_URL, "transport": "streamablehttp"},
    {**_RUN, "transport": "sse"}, {**_URL, "transport": "websocket"}, {**_RUN, "transport": 5},
    {**_RUN, "transport": True}, {**_RUN, "transport": {}}, {**_RUN, "transport": []},
    {**_RUN, "trust": "RO"}, {**_RUN, "trust": "read_only"}, {**_RUN, "trust": " rw "},
    {**_RUN, "trust": "Read-Write"}, {**_RUN, "trust": "admin"}, {**_RUN, "trust": 5},
    {**_RUN, "trust": None}, {**_RUN, "trust": {}}, {**_RUN, "note": {"kept": ["as", "is"]}},
    {"name": "a"}, {"name": "a", "command": ""}, {"name": "a", "command": None}, {**_URL, "transport": "http", "url": " "},
    {"name": "a", "transport": "http"}, {**_RUN, "transport": "http"},
    {"name": " "}, {"name": 5}, {"transport": "stdio"}, {}, [], "text", 5, None, True,
]


@pytest.mark.parametrize("entry", _PROBES, ids=[json.dumps(p)[:48] for p in _PROBES])
def test_the_entry_check_reads_a_definition_as_the_loader_does(entry):
    from agents.core.mcp import client, http_transport

    def loaded(rows):
        manager = client.MCPManager()
        manager.load_from_config(rows)
        # what the loader registers and its connect could ever start (client._connect_impl):
        # stdio with a command, streamable-http with a URL
        return [client._saved_row(server) for server in manager.servers.values()
                if server.transport in http_transport.SUPPORTED_TRANSPORTS
                and (server.command if server.transport == "stdio" else str(server.url or "").strip())]

    kept, aside, rewritten = settings_ladder.MCP_SERVERS.judge([entry])
    usable = loaded([entry])
    # kept exactly when the loader registers a server it can connect …
    assert bool(kept) == bool(usable) and len(kept) + len(aside) == 1
    # … and a rewritten definition is the same server to the loader: same transport, same trust tier
    assert loaded(kept) == usable
    if kept and not rewritten:
        assert kept == [entry]
    if kept:
        assert {k: v for k, v in kept[0].items() if k not in ("transport", "trust")} == \
            {k: v for k, v in entry.items() if k not in ("transport", "trust")}


@pytest.mark.parametrize("raw", [None, "", "stdio", " STDIO ", "HTTP", "Streamable_HTTP", "sse", "rw", " RO ",
                                 "Read-Write", "admin", 0, 5, True, False, {}, [], {"a": 1}, 1.5])
def test_the_entry_check_reads_one_spelling_as_the_loader_does(raw):
    from agents.core.mcp import client, http_transport

    assert settings_ladder._mcp_transport(raw) == http_transport.normalize_transport(raw)
    assert settings_ladder._mcp_trust(raw) == client.normalize_trust(raw)


def test_the_entry_check_spells_transports_and_trust_tiers_as_the_loader_does():
    from agents.core.mcp import client, http_transport

    assert settings_ladder._MCP_TRANSPORTS == http_transport._TRANSPORT_ALIASES
    assert set(settings_ladder._MCP_TRANSPORTS.values()) == set(http_transport.SUPPORTED_TRANSPORTS)
    assert settings_ladder._MCP_TRUST == client._TRUST_ALIASES
    for check in settings_ladder.ENTRY_CHECKS:
        assert check.setting in settings_db._SPEC and isinstance(settings_db._SPEC[check.setting]["value"], list)
    assert len({check.name for check in settings_ladder.ENTRY_CHECKS}) == len(settings_ladder.ENTRY_CHECKS)


@pytest.mark.parametrize("value", [None, 5, "text", {}, {"a": 1}, True, 1.5])
def test_the_entry_check_refuses_a_value_that_is_not_a_list(value):
    assert settings_ladder.MCP_SERVERS.judge(value) is None
