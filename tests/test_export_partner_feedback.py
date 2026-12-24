"""H23.27 — explicit, portable and privacy-safe design-partner export."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "export_partner_feedback", REPO / "scripts" / "export_partner_feedback.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


exporter = _load()


def test_environment_is_allowlisted_not_host_fingerprinted():
    source = {
        "app_version": "0.11.0",
        "os": "Windows",
        "os_version": "11",
        "python": "3.12.4",
        "architecture": "AMD64",
        "system_profile": "balanced",
        "hostname": "andrei-pc",
        "username": "andrei",
        "cwd": "C:/Users/andrei/private",
        "token": "secret",
    }
    assert exporter.sanitize_environment(source) == {
        "app_version": "0.11.0",
        "os": "Windows",
        "os_version": "11",
        "python": "3.12.4",
        "architecture": "AMD64",
        "system_profile": "balanced",
    }


def test_north_star_fetch_rejects_non_http_schemes():
    with pytest.raises(ValueError):
        exporter.fetch_north_star("file:///etc/passwd")


def test_packet_aggregates_funnel_actions_failures_latency_and_feedback():
    packet = exporter.build_packet(
        environment={"app_version": "0.11.0", "os": "Windows"},
        analytics_events=[
            {"name": "funnel.intro.view"},
            {"name": "funnel.intro.complete"},
            {"name": "funnel.model.complete"},
        ],
        autonomy_rows=[{"status": "done"}, {"status": "rejected"}, {"status": "failed"}],
        run_rows=[
            {"ok": True, "latency_ms": 10, "input_preview": "private prompt"},
            {"ok": False, "latency_ms": 20, "output_preview": "private answer"},
            {"ok": True, "latency_ms": 100},
        ],
        feedback_rows=[
            {"kind": "nps", "score": 10, "message": "Excellent", "session_id": "private"},
            {"kind": "nps", "score": 4, "message": None},
            {"kind": "bug", "score": None, "message": "Button stuck"},
        ],
        north_star={"north_star": {"total_accepted": 1}, "guardrails_ok": True},
        generated_at="2026-07-12T00:00:00Z",
    )
    assert packet["onboarding"]["completed_steps"] == ["intro", "model"]
    assert packet["onboarding"]["complete"] is False
    assert packet["autonomy"] == {"accepted": 1, "rejected": 1, "failed": 1, "total": 3}
    assert packet["reliability"]["runs"] == 3
    assert packet["reliability"]["failures"] == 1
    assert packet["reliability"]["latency_ms"] == {"p50": 20.0, "p95": 92.0}
    assert packet["feedback"]["nps"] == 0
    assert packet["feedback"]["written"] == [
        {"kind": "nps", "score": 10, "message": "Excellent"},
        {"kind": "bug", "score": None, "message": "Button stuck"},
    ]
    json.dumps(packet)


def test_packet_never_copies_conversation_or_credentials():
    packet = exporter.build_packet(
        environment={"hostname": "secret-host", "api_key": "sk-private"},
        analytics_events=[{"name": "pageview", "props_json": '{"prompt":"private"}'}],
        autonomy_rows=[{"status": "done", "title": "private task", "payload": "private"}],
        run_rows=[
            {
                "ok": True,
                "latency_ms": 1,
                "input_preview": "PRIVATE PROMPT",
                "output_preview": "PRIVATE ANSWER",
            }
        ],
        feedback_rows=[],
        north_star={"north_star": {"total_accepted": 1}, "authorization": "Bearer private"},
        generated_at="t",
    )
    blob = json.dumps(packet).lower()
    for forbidden in (
        "private prompt",
        "private answer",
        "private task",
        "sk-private",
        "secret-host",
        "authorization",
        "input_preview",
        "output_preview",
    ):
        assert forbidden not in blob
    assert packet["meta"]["conversation_content_included"] is False
    assert "payload" not in packet["autonomy"]


def test_sqlite_readers_are_read_only_aggregate_inputs(tmp_path):
    feedback = tmp_path / "feedback.db"
    with sqlite3.connect(feedback) as conn:
        conn.execute(
            "CREATE TABLE feedback (id INTEGER, ts TEXT, kind TEXT, score INTEGER,"
            " message TEXT, session_id TEXT)"
        )
        conn.execute("INSERT INTO feedback VALUES (1, 't', 'nps', 9, 'works', 'private')")
    autonomy = tmp_path / "autonomy.db"
    with sqlite3.connect(autonomy) as conn:
        conn.execute("CREATE TABLE tasks (id INTEGER, status TEXT, title TEXT, payload TEXT)")
        conn.execute("INSERT INTO tasks VALUES (1, 'done', 'secret title', 'secret payload')")
    analytics = tmp_path / "analytics.db"
    with sqlite3.connect(analytics) as conn:
        conn.execute("CREATE TABLE events (id INTEGER, name TEXT, props_json TEXT)")
        conn.execute("INSERT INTO events VALUES (1, 'funnel.intro.complete', '{\"prompt\":\"x\"}')")

    assert exporter.read_feedback_rows(feedback) == [
        {"kind": "nps", "score": 9, "message": "works"}
    ]
    assert exporter.read_autonomy_rows(autonomy) == [{"status": "done"}]
    assert exporter.read_analytics_events(analytics) == [{"name": "funnel.intro.complete"}]


def test_run_history_reader_discards_previews(tmp_path):
    path = tmp_path / "run_history.json"
    path.write_text(
        json.dumps(
            {
                "jarvis": [
                    {
                        "ok": False,
                        "latency_ms": 42,
                        "input_preview": "private prompt",
                        "output_preview": "private answer",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert exporter.read_run_rows(path) == [{"ok": False, "latency_ms": 42.0}]


def test_missing_stores_degrade_to_empty_evidence(tmp_path):
    missing = tmp_path / "missing"
    assert exporter.read_feedback_rows(missing) == []
    assert exporter.read_autonomy_rows(missing) == []
    assert exporter.read_analytics_events(missing) == []
    assert exporter.read_run_rows(missing) == []


def test_markdown_is_shareable_and_repeats_privacy_boundary():
    packet = exporter.build_packet(
        environment={"app_version": "0.11.0"},
        analytics_events=[],
        autonomy_rows=[],
        run_rows=[],
        feedback_rows=[],
        north_star={},
        generated_at="2026-07-12T00:00:00Z",
    )
    markdown = exporter.render_markdown(packet)
    for heading in (
        "# Design-partner feedback export",
        "## Privacy boundary",
        "## Install environment",
        "## Onboarding",
        "## Autonomous actions & reliability",
        "## Feedback",
        "## North-star",
    ):
        assert heading in markdown
    assert "No conversation content" in markdown


# ── GAP-0: the activation clock and honest first-run steps ───────────────────

INSTALL_ID, TASK_ID = "ab" * 16, 987654321
CLOCK = {"schema": "nerva.activation.v1", "install_id": INSTALL_ID, "installed_at": 1000.0,
         "inferred_at_boot": False, "activated": None}
ACTIVATED = {"at": 2200.0, "seconds": 1200.0, "band": "under_an_hour", "task_id": TASK_ID,
             "task_kind": "private.kind", "decided_by": "admin", "decision": "accept"}


def _export(tmp_path, *events, clock=None, folder="data"):
    """The command a partner runs, on a data folder as the hub leaves it. The hub is stopped."""
    data, out = tmp_path / folder, tmp_path / f"out-{folder}"
    data.mkdir(exist_ok=True)
    with sqlite3.connect(data / "analytics.db") as conn:
        conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, name TEXT)")
        conn.executemany("INSERT INTO events (name) VALUES (?)", [(name,) for name in events])
    if clock is not None:
        (data / "activation.json").write_text(
            clock if isinstance(clock, str) else json.dumps(clock), encoding="latin-1")
    assert exporter.main([str(out), "--data-root", str(data), "--base-url", "http://127.0.0.1:9"]) == 0
    (text,) = [path.read_text(encoding="utf-8") for path in out.glob("*.json")]
    (page,) = [path.read_text(encoding="utf-8") for path in out.glob("*.md")]
    return json.loads(text), text, page


def test_one_finished_step_out_of_five_is_not_a_finished_onboarding(tmp_path):
    packet, _, _ = _export(tmp_path, "funnel.test_chat.complete")
    onboarding = packet["onboarding"]
    assert onboarding["complete"] is False
    assert onboarding["completed_steps"] == ["test_chat"]
    assert onboarding["open_steps"] == ["intro", "model", "autonomy", "product_posture"]


def test_an_opened_step_is_told_from_a_finished_one_and_from_one_never_opened(tmp_path):
    packet, _, _ = _export(tmp_path, "funnel.intro.start", "funnel.intro.complete", "funnel.autonomy.start",
                           "funnel.model.start", "funnel.elsewhere.start", "pageview")
    assert packet["onboarding"]["steps"] == {"intro": "done", "model": "started", "test_chat": "not_started",
                                             "autonomy": "started", "product_posture": "not_started"}
    assert packet["onboarding"]["last_step"] == "model"


def test_all_five_steps_are_a_finished_onboarding(tmp_path):
    from agents.core.routers.onboarding import _WIZARD_STEPS

    packet, _, _ = _export(tmp_path, *(f"funnel.{step['key']}.complete" for step in _WIZARD_STEPS))
    assert packet["onboarding"]["complete"] is True and packet["onboarding"]["open_steps"] == []


def test_the_file_keeps_the_activation_and_drops_the_ids(tmp_path):
    packet, text, page = _export(tmp_path, clock={**CLOCK, "activated": ACTIVATED})
    assert packet["activation"] == {"measured": True, "activated": True, "seconds": 1200.0,
                                    "waiting_seconds": None, "inferred_start": False, "reason": None}
    for private in (INSTALL_ID, str(TASK_ID), "private.kind", "install_id", "task_id"):
        assert private not in text and private not in page
    assert '"seconds": 1200.0' in page


def test_an_install_still_waiting_says_for_how_long_and_whether_the_start_was_inferred(tmp_path):
    packet, _, _ = _export(tmp_path, clock={**CLOCK, "inferred_at_boot": True})
    activation = packet["activation"]
    assert activation["activated"] is False and activation["seconds"] is None
    assert activation["waiting_seconds"] > 86_400 and activation["inferred_start"] is True


@pytest.mark.parametrize(("clock", "why"), [
    (None, "no activation clock"), ({}, "no activation clock"), ("{not json", "cannot be read"),
    ("\xff\xfe{", "cannot be read")])
def test_a_missing_or_damaged_clock_is_unknown_and_not_a_no(tmp_path, capsys, clock, why):
    packet, _, _ = _export(tmp_path, clock=clock)
    assert packet["activation"]["measured"] is False and packet["activation"]["activated"] is None
    assert why in packet["activation"]["reason"]
    assert "No activation time" in capsys.readouterr().out


def test_a_clock_of_another_install_is_not_passed_off_as_this_one(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "install_id").write_text("cd" * 16 + "\n", encoding="ascii")
    packet, text, _ = _export(tmp_path, clock=CLOCK)
    assert packet["activation"]["measured"] is False
    assert "another install" in packet["activation"]["reason"] and "cdcd" not in text


def test_a_profile_from_before_the_shared_install_id_keeps_its_own_clock(tmp_path, monkeypatch):
    from agents.core import first_action, install_identity

    profile = tmp_path / "base-profiles" / "trial"
    profile.mkdir(parents=True)
    (profile / "install_id").write_text(INSTALL_ID + "\n", encoding="ascii")
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "install_id").write_text("cd" * 16 + "\n", encoding="ascii")
    for name, value in (("JARVIS_HOME", str(tmp_path / "base")), ("JARVIS_PROFILE", "trial"),
                        ("JARVIS_MEMORY_DIR", ""), ("JARVIS_USER_HOME", "")):
        monkeypatch.setenv(name, value)
    install_identity.forget_cache()
    (profile / "activation.json").write_text(json.dumps(CLOCK), encoding="utf-8")
    try:
        first_action.infer_install_at_boot()        # the hub's start moves the clock to the shared id
        assert exporter.read_activation(profile)["measured"] is True
    finally:
        install_identity.forget_cache()


def test_exporting_leaves_the_data_folder_as_it_was(tmp_path):
    _export(tmp_path, clock=CLOCK)
    assert sorted(path.name for path in (tmp_path / "data").iterdir()) == ["activation.json", "analytics.db"]


def test_the_running_hub_answers_when_the_folder_has_no_clock():
    told = {"installed": True, "activated": True, "seconds": 90.0, "inferred_start": True,
            "install_id": INSTALL_ID, "task_kind": "private.kind"}
    packet = exporter.build_packet(environment={}, analytics_events=[], autonomy_rows=[], run_rows=[],
                                   feedback_rows=[], north_star={"activation": told}, generated_at="t")
    assert packet["activation"]["seconds"] == 90.0 and packet["activation"]["inferred_start"] is True
    assert INSTALL_ID not in json.dumps(packet) and "private.kind" not in json.dumps(packet)


@pytest.mark.parametrize(("name", "value", "folder"), [
    ("JARVIS_HOME", "own", "own"), ("JARVIS_USER_HOME", "home", "home/memory"),
    ("JARVIS_PROFILE", "trial", "base-profiles/trial")])
def test_the_default_folder_is_the_one_the_hub_uses(tmp_path, monkeypatch, name, value, folder):
    for other in ("JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_USER_HOME", "JARVIS_PROFILE"):
        monkeypatch.setenv(other, "")
    if name == "JARVIS_PROFILE":
        monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "base"))
        monkeypatch.setenv(name, value)
    else:
        monkeypatch.setenv(name, str(tmp_path / value))
    assert exporter.hub_data_root() == tmp_path / folder
