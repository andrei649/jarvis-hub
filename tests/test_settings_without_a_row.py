"""A setting that the hub reads has a row, so the owner can store it.

``settings_db.put_category`` drops a write to a name that no row declares and answers 200. Until 2026-12-27
the code read 31 such names. The guides told the owner to set several of them; the folders of Memory, Local
documents, could not be named at all; the channels of an escalation were looked up in a shape that the runtime
settings never had; and the switch "Nightly local backup" of the settings page stored one name while the job
read another.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core import local_docs, owner_config, settings_db
from agents.core.autonomy.escalation import chosen_channels

REPO = Path(__file__).resolve().parents[1]
ROWS = {(row["category"], row["key"]): row for row in settings_db.DEFAULTS}
CATEGORIES = {category for category, _key in ROWS}
_NAME = re.compile(r"([a-z_]+)\.([a-z][a-z0-9_]*)")
#: Readers that take the category and the key apart.
_TWO = {"get_value", "read_setting", "read_raw_setting", "value_source", "_gv", "_setting", "_read_setting"}


def _asked() -> dict[tuple[str, str], str]:
    """Every (category, key) that the hub asks its settings for by a literal name, with one place that does."""
    found: dict[tuple[str, str], str] = {}
    for path in sorted((REPO / "agents").rglob("*.py")):
        if "vendor" in path.parts:
            continue
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(call, ast.Call) or not call.args:
                continue
            function = call.func
            reader = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
            texts = [arg.value for arg in call.args[:2] if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
            if not texts:
                continue
            place = f"{path.relative_to(REPO).as_posix()}:{call.lineno}"
            if "get_setting" in reader or (reader == "get" and "_runtime_settings" in ast.unparse(function)):
                name = _NAME.fullmatch(texts[0])
                if name:
                    found.setdefault(name.groups(), place)
                elif texts[0] in CATEGORIES:       # a whole category: the runtime settings are flat, it is never there
                    found.setdefault((texts[0], "(the whole category)"), place)
            elif reader in _TWO and len(texts) == 2 and texts[0] in CATEGORIES:
                found.setdefault((texts[0], texts[1]), place)
    return found


def test_every_setting_that_the_hub_reads_has_a_row():
    asked = _asked()
    assert len(asked) > 150 and ("local_docs", "folders") in asked, "the search finds too little to prove anything"
    missing = {f"{'.'.join(pair)} ({place})" for pair, place in asked.items() if pair not in ROWS}
    assert not missing, ("nobody can store these: give each a row in settings_db.DEFAULTS\n" + "\n".join(sorted(missing)))


def test_every_shipped_default_passes_the_check_of_its_own_row():
    refused = [problem for (category, key), row in ROWS.items()
               for problem in settings_db.validate_category(category, {key: row["value"]})]
    assert refused == []


#: The rows of 2026-12-27: a value that is stored, and one that is refused.
STORED = {
    "agents.clarify_timeout_seconds": (600, 5), "autonomy.company_tick_seconds": (120, 59),
    "autonomy.escalation_channels": (["telegram"], ["not a name"]), "autonomy.learning_loop_interval_hours": (24, -1),
    "autonomy.max_subagent_depth": (2, 0), "autonomy.max_subagents": (5, 17), "autonomy.presence_ttl": (300, 0),
    "learning.auto_promote": (True, "yes"), "llm.execute_code_idle_ttl": (120, 1),
    "llm.execute_code_max_kernels": (2, 0), "llm.registry_planning_enabled": (True, 1),
    "llm.tool_result_context_window": (32_000, -1), "llm.tool_result_max_files": (10, 0),
    "llm.tool_result_retention_seconds": (600, 5), "llm.tool_result_thresholds": ({"file_search": 2000}, {"file_search": 0}),
    "mcp.authorization_servers": (["https://login.example.com/hub"], ["http://login.example.com"]),
    "mcp.oauth_secret": ("k" * 40, "short"), "memory.checkpoint_every": (1, 0), "memory.backup_keep": (30, 0),
    "memory.cross_channel_sessions": (True, "on"), "memory.decay_candidate_threshold": (0.5, "low"),
    "oracle.watch_enabled": (True, None), "plugins.stark_ga4_enabled": (True, 0),
    "security.sandbox_max_tool_calls": (10, 0), "system.ingestion_watcher_enabled": (False, 0),
    "system.log_scan_enabled": (False, 0), "system.reflection_enabled": (False, 0),
    "voice.wyoming_enabled": (True, "x"), "voice.wyoming_host": ("192.168.1.20", "0.0.0.0"), "voice.wyoming_port": (10_800, 70_000),
}


@pytest.mark.parametrize("name", STORED)
def test_a_value_is_stored_and_a_wrong_one_is_refused_by_name(name, monkeypatch, tmp_path):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    category, key = name.split(".")
    good, wrong = STORED[name]
    assert settings_db.validate_category(category, {key: good}) == []
    assert settings_db.put_category(category, {key: good}) == (1, [])
    assert settings_db.get_value(category, key) == good
    problems = settings_db.validate_category(category, {key: wrong})
    assert len(problems) == 1 and key in problems[0]


def test_the_key_that_signs_tokens_is_never_shown_and_may_be_named_by_a_variable():
    row = {**ROWS["mcp", "oauth_secret"], "value": "k" * 40}
    assert settings_db.view_rows("mcp", [row])[0]["value"] == settings_db.MASK
    assert settings_db.is_secret_setting("mcp", "oauth_secret")


def test_what_is_built_once_says_that_it_counts_after_a_restart():
    for name in ("autonomy.max_subagents", "autonomy.presence_ttl", "llm.tool_result_max_files", "oracle.watch_enabled",
                 "security.sandbox_max_tool_calls"):
        category, key = name.split(".")
        assert owner_config.setting_applies(category, key) == owner_config.RESTART, name
        assert "restart to apply" in ROWS[category, key]["label"], name
    assert owner_config.setting_applies("autonomy", "escalation_channels") == owner_config.SOON


# ── the channels of an escalation, on the running hub ────────────────────────

@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    """One running hub with a store of its own, for the tests of this file."""
    from agents.core import checkpoint

    home = tmp_path_factory.mktemp("hub")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setenv("JARVIS_KEY_DIR", str(home / "keys"))
        patch.setattr(web, "ADMIN_TOKEN", "owner-token")
        with TestClient(web.app, headers={"X-Admin-Token": "owner-token"}) as client:
            yield client


@pytest.fixture
def owner(booted):
    """The owner's client; every setting is back at its default for the next test."""
    yield booted
    for category in ("autonomy", "local_docs", "memory", "system"):
        settings_db.reset_category(category)
    web.orch.load_runtime_settings()


def _set(client, category, **values):
    answer = client.put(f"/api/admin/settings/{category}", json={"values": values})
    assert answer.status_code == 200, answer.text
    assert answer.json()["updated"] == len(values)
    web.orch.load_runtime_settings()


def test_an_escalation_goes_only_to_the_channels_the_owner_chose(owner, monkeypatch):
    sent = []

    def channel(name):
        async def send(message):
            sent.append(name)
            return True
        return SimpleNamespace(send=send)

    monkeypatch.setattr(web.orch, "channels", {"telegram": channel("telegram"), "voice": channel("voice")})
    assert owner.get("/api/autonomy/escalation/targets").json()["targets"] == ["telegram", "voice"]
    _set(owner, "autonomy", escalation_channels=["telegram"])
    assert owner.get("/api/autonomy/escalation/targets").json() == {"targets": ["telegram"], "available": ["telegram", "voice"]}
    assert web.orch._autonomy._escalation_router().targets() == ["telegram"]
    assert owner.post("/api/autonomy/escalate", json={"message": "a decision waits"}).json()["delivered"] == ["telegram"]
    assert sent == ["telegram"]
    _set(owner, "autonomy", escalation_channels=[])
    assert owner.get("/api/autonomy/escalation/targets").json()["targets"] == ["telegram", "voice"]


def test_the_owner_steps_for_the_away_channels_do_what_they_say(owner, monkeypatch):
    """docs/OWNER_TASKS.md: the setting by the label it has, the channels by the names they have."""
    steps = (REPO / "docs" / "OWNER_TASKS.md").read_text(encoding="utf-8")
    steps = " ".join(steps.split("desk-presence daemon", 1)[1].split("\n## ", 1)[0].split())
    shown, (unit, limits) = ROWS["autonomy", "escalation_channels"]["label"], ("900 seconds", "60 to 86400")
    assert re.search(r'name them in "([^"]+)" \(`autonomy\.escalation_channels`\)', steps)[1] == shown.split(",")[0]
    assert "restart to apply" in ROWS["autonomy", "presence_ttl"]["label"] and "restart the hub after a change" in steps
    assert ROWS["autonomy", "presence_ttl"]["value"] == 900 and unit in steps and limits in steps
    for ttl, stored in ((60, True), (86_400, True), (59, False), (86_401, False)):
        assert (settings_db.validate_category("autonomy", {"presence_ttl": ttl}) == []) is stored
    names = re.findall(r"`(\w+)` is ", steps)
    assert names == ["web", "voice"] and set(names) <= set(web.orch.channels)

    told = []

    def channel(name):
        async def send(message):
            told.append(name)
            return True
        return SimpleNamespace(send=send)

    async def card(_task):
        told.append("card")
        return True

    monkeypatch.setattr(web.orch, "channels", {name: channel(name) for name in ("telegram", *names)})
    notify = web.orch._autonomy._away_notifier(card, exclude={"telegram"})
    waiting = {"id": 7, "title": "Delete a file", "agent": "jarvis", "kind": "file.delete", "risk_tier": 2}
    try:
        for state, chosen, expected in (("away", [], ["card", "voice", "web"]), ("away", ["web"], ["card", "web"]),
                                        ("present", ["web"], ["card"])):
            assert owner.post("/api/presence/owner", json={"state": state, "source": "test"}).status_code == 200
            _set(owner, "autonomy", escalation_channels=chosen)
            told.clear()
            assert owner.portal.call(notify, waiting) is True
            assert told == expected, (state, chosen)
    finally:
        owner.post("/api/presence/owner", json={"state": "unknown", "source": "test"})


def test_no_choice_is_every_connected_channel():
    assert chosen_channels(None) is None and chosen_channels(SimpleNamespace()) is None
    assert chosen_channels(SimpleNamespace(get_setting=lambda name, default=None: "telegram")) is None


# ── the nightly jobs ─────────────────────────────────────────────────────────

def test_the_backup_switch_of_the_settings_page_reaches_the_nightly_copy(owner, monkeypatch):
    monkeypatch.setattr("agents.core.backup.create_backup", lambda **_kw: pytest.fail("a copy was made"))
    _set(owner, "memory", backup_auto_enabled=False)
    result = web.orch._scheduler.run_backup()
    assert result["ok"] is False and "backup_auto_enabled" in result["skipped"]
    kept = []
    monkeypatch.setattr("agents.core.backup.create_backup", lambda **_kw: {"archive": "a", "bytes": 1})
    monkeypatch.setattr("agents.core.backup.prune_backups", lambda keep: kept.append(keep) or [])
    _set(owner, "memory", backup_auto_enabled=True, backup_keep=21)
    assert web.orch._scheduler.run_backup()["ok"] is True and kept == [21]


def test_the_learning_loop_runs_as_often_as_the_owner_says(owner):
    from agents.core.scheduler_service import SchedulerService

    jobs = {}
    scheduler = SimpleNamespace(add_job=lambda _run, _kind, *, hours, id, replace_existing: jobs.__setitem__(id, hours))

    def cadence(config):
        jobs.clear()
        hub = SimpleNamespace(config=config, get_setting=web.orch.get_setting,
                              heartbeat_scheduler=SimpleNamespace(scheduler=scheduler))
        SchedulerService(hub).schedule_learning_loop()
        return sorted(set(jobs.values()))

    assert cadence({}) == [168.0]
    _set(owner, "autonomy", learning_loop_interval_hours=24)
    assert cadence({}) == [24.0]
    assert cadence({"autonomy": {"learning_loop_interval_hours": 12}}) == [12.0]     # agents.yaml names one
    _set(owner, "autonomy", learning_loop_interval_hours=0)
    assert cadence({}) == []


def test_reflection_switched_off_is_said_to_be_off_and_does_not_run(owner):
    assert owner.get("/api/reflection/status").json()["enabled"] is True
    _set(owner, "system", reflection_enabled=False)
    assert owner.get("/api/reflection/status").json()["enabled"] is False
    assert owner.post("/api/reflection/run").json()["result"] == {"skipped": True, "reason": "disabled"}


# ── the folders of Memory, Local documents ───────────────────────────────────

def test_the_owner_names_a_folder_and_it_is_read(owner, tmp_path, monkeypatch):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "a.md").write_text("The cipher of project ORION is TANGERINE.", encoding="utf-8")
    assert owner.get("/api/local-docs").json()["available"] == []
    _set(owner, "local_docs", folders={"papers": str(papers)})
    assert owner.get("/api/local-docs").json()["available"] == ["papers"]
    read = []

    async def index(_orch, folder, *_args, **_kwargs):
        read.append(folder)
        return 200, {"files_indexed": 1}

    monkeypatch.setattr("agents.core.learning.direct_memory.index_folder", index)
    assert owner.post("/api/local-docs/index", json={"key": "papers"}).json() == {"files_indexed": 1}
    assert read == [str(papers)]


def test_a_folder_that_holds_nervas_own_data_is_refused_when_saved_and_when_read(owner, monkeypatch, tmp_path):
    home = tmp_path / "home" / "nerva-data"
    (home / "chats").mkdir(parents=True)
    monkeypatch.setattr("agents.core.paths.data_root", lambda *_a: home)
    for folder in (home, home / "chats", home.parent):
        answer = owner.put("/api/admin/settings/local_docs", json={"values": {"folders": {"mine": str(folder)}}})
        assert answer.status_code == 422 and "Nerva's own data" in json.dumps(answer.json()), folder
    # A link that came to lead there after it was saved.
    docs = tmp_path / "docs"
    docs.mkdir()
    _set(owner, "local_docs", folders={"docs": str(docs)})
    docs.rmdir()
    docs.symlink_to(home / "chats", target_is_directory=True)
    answer = owner.post("/api/local-docs/index", json={"key": "docs"})
    assert answer.status_code == 400 and "Nerva's own data" in answer.json()["error"]


@pytest.mark.parametrize("folders", [
    ["/a"], {"papers": "papers"}, {"papers": ""}, {"papers": None}, {"": "/a"}, {" papers": "/a"}, {"a\nb": "/a"},
    {"papers": "/a\x00b"}, {"n" * 129: "/a"}, {f"n{i}": f"/a{i}" for i in range(33)},
])
def test_a_list_of_folders_that_is_none_is_refused(folders):
    assert settings_db.validate_category("local_docs", {"folders": folders})


async def test_a_link_that_leads_out_of_the_named_folder_is_not_read(tmp_path):
    private, papers = tmp_path / "private.md", tmp_path / "papers"
    private.write_text("the owner's diary", encoding="utf-8")
    papers.mkdir()
    (papers / "a.md").write_text("a paper", encoding="utf-8")
    (papers / "b.md").symlink_to(private)
    (papers / "c.md").symlink_to(papers / "a.md")
    kept = []

    async def remember(text, _metadata):
        kept.append(text)

    summary = await local_docs.LocalDocsIndexer(remember).index(papers)
    assert kept == ["a paper", "a paper"] and summary["skipped"] == ["b.md"]
