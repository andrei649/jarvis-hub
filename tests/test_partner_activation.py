"""GAP-0 — one local command turns the files partners sent into an activation rate."""

from __future__ import annotations

import json

import pytest

from scripts import export_partner_feedback as exporter
from scripts import partner_activation

MINUTE, DAY = 60.0, 86_400.0
STEPS = ("intro", "model", "test_chat", "autonomy", "product_posture")


def _packet(folder, name, *, seconds=None, waiting=None, inferred=False, events=(), activation=None):
    """One install's file, made by the exporter partners run."""
    if activation is None:
        activation = {"measured": True, "activated": seconds is not None, "seconds": seconds,
                      "waiting_seconds": waiting, "inferred_start": inferred, "reason": None}
    packet = exporter.build_packet(
        environment={}, analytics_events=[{"name": event} for event in events], autonomy_rows=[], run_rows=[],
        feedback_rows=[], north_star={}, generated_at=name, activation=activation)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(packet), encoding="utf-8")
    return path


def _report(capsys, *paths, status=0):
    assert partner_activation.main([*map(str, paths), "--json"]) == status
    return json.loads(capsys.readouterr().out)


def test_three_files_give_one_of_three_and_where_the_others_stopped(tmp_path, capsys):
    _packet(tmp_path, "one", seconds=20 * MINUTE)
    _packet(tmp_path, "two", seconds=9 * DAY, events=["funnel.intro.complete", "funnel.model.start"])
    _packet(tmp_path, "three", waiting=8 * DAY, events=["funnel.test_chat.start", "funnel.model.start"])
    group = _report(capsys, tmp_path)["install"]
    assert group["installs"] == 3
    assert group["within_30_minutes"] == {"accepted": 1, "too_early": 0}
    assert group["within_7_days"] == {"accepted": 1, "too_early": 0}
    assert group["others"] == {"installs": 2, "last_step": {"model": 2}}

    assert partner_activation.main([str(tmp_path)]) == 0
    said = capsys.readouterr().out
    assert "first accepted action within 30 minutes: 1 of 3" in said
    assert "first accepted action within 7 days: 1 of 3" in said
    assert "2  Connect a model (model)" in said


def test_the_two_windows_are_counted_apart_and_include_their_last_second(tmp_path, capsys):
    for name, seconds in (("a", 30 * MINUTE), ("b", 30 * MINUTE + 1), ("c", 7 * DAY), ("d", 7 * DAY + 1)):
        _packet(tmp_path, name, seconds=seconds)
    group = _report(capsys, tmp_path)["install"]
    assert group["within_30_minutes"]["accepted"] == 1
    assert group["within_7_days"]["accepted"] == 3


def test_inferred_starts_are_counted_apart_and_never_in_the_rate(tmp_path, capsys):
    _packet(tmp_path, "real", waiting=8 * DAY)
    _packet(tmp_path, "inferred", seconds=1.0, inferred=True)
    report = _report(capsys, tmp_path)
    assert report["install"]["installs"] == 1 and report["install"]["within_30_minutes"]["accepted"] == 0
    assert report["inferred"]["installs"] == 1 and report["inferred"]["within_30_minutes"]["accepted"] == 1
    partner_activation.main([str(tmp_path)])
    assert "Counted from a later start (inferred, so the real time may be longer): 1 install" in capsys.readouterr().out


def test_an_install_exported_too_early_is_said_to_be_undecided(tmp_path, capsys):
    _packet(tmp_path, "young", waiting=2 * DAY)
    assert _report(capsys, tmp_path)["install"]["within_7_days"] == {"accepted": 0, "too_early": 1}
    partner_activation.main([str(tmp_path)])
    assert "within 7 days: 0 of 1 (1 exported before that time was up)" in capsys.readouterr().out


def test_nobody_opened_a_step_and_everybody_finished_are_two_different_answers(tmp_path, capsys):
    _packet(tmp_path, "none", waiting=8 * DAY)
    _packet(tmp_path, "all", waiting=8 * DAY, events=[f"funnel.{step}.complete" for step in STEPS])
    assert _report(capsys, tmp_path)["install"]["others"]["last_step"] == {"none": 1, "all_done": 1}


def test_a_file_from_before_the_clock_is_named_and_kept_out_of_the_rate(tmp_path, capsys):
    path = _packet(tmp_path, "old", waiting=1.0)
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["activation"]
    old["meta"]["schema"] = "jarvis-design-partner-export/v1"
    old["onboarding"] = {"seen_steps": ["test_chat"], "completed_steps": ["test_chat"], "complete": True}
    path.write_text(json.dumps(old), encoding="utf-8")
    report = _report(capsys, tmp_path)
    assert report["no_clock"] == 1 and report["install"]["installs"] == 0


@pytest.mark.parametrize("text", [
    "", "[]", "null", "{}", '{"meta": {"schema": "other/v1"}}', "[" * 100_000, "\x00\xff",
    '{"meta": {"schema": "jarvis-design-partner-export/v2"}, "activation": {"measured": true}}',
    '{"meta": {"schema": "jarvis-design-partner-export/v2"}, "activation": '
    '{"measured": true, "activated": true, "inferred_start": false, "seconds": NaN}}',
    '{"meta": {"schema": "jarvis-design-partner-export/v2"}, "activation": '
    '{"measured": true, "activated": true, "inferred_start": false, "seconds": -5}}',
    '{"meta": {"schema": "jarvis-design-partner-export/v2"}, "activation": '
    '{"measured": true, "activated": true, "inferred_start": false, "seconds": 1' + "0" * 400 + '}}'])
def test_a_file_that_cannot_be_counted_is_named_and_changes_the_exit_status(tmp_path, capsys, text):
    good = _packet(tmp_path, "good", seconds=60.0)
    bad = tmp_path / "bad.json"
    bad.write_text(text, encoding="utf-8")
    report = _report(capsys, good, bad, status=1)
    assert report["install"]["installs"] == 1
    assert [row["file"] for row in report["skipped"]] == [str(bad.resolve())]


def test_text_in_a_received_file_is_never_repeated_on_the_owners_screen(tmp_path, capsys):
    path = _packet(tmp_path, "hostile", waiting=8 * DAY)
    packet = json.loads(path.read_text(encoding="utf-8"))
    packet["onboarding"].update(last_step="\x1b[2Jpwned", completed_steps=[{"a": 1}, "\x1b[2Jpwned"])
    path.write_text(json.dumps(packet), encoding="utf-8")
    partner_activation.main([str(tmp_path)])
    said = capsys.readouterr().out
    assert "pwned" not in said and "no first-run step opened" in said


def test_the_same_file_twice_counts_once_and_a_folder_per_person_works(tmp_path, capsys):
    path = _packet(tmp_path / "ana", "2026-12-24-partner-feedback", seconds=60.0)
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / path.name).write_bytes(path.read_bytes())
    _packet(tmp_path / "ion", "2026-12-24-partner-feedback", waiting=8 * DAY)
    report = _report(capsys, tmp_path, path)
    assert report["install"]["installs"] == 2 and report["identical_copies"] == 1


def test_a_folder_without_files_is_not_a_rate_of_zero(tmp_path, capsys):
    assert partner_activation.main([str(tmp_path)]) == 1
    assert "0 installs" in capsys.readouterr().out
    assert partner_activation.main([str(tmp_path / "missing.json")]) == 1
    assert "Not read" in capsys.readouterr().out
