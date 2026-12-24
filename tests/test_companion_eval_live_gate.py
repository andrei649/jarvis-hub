"""H23.4 — the owner-box live eval fidelity gate, and live-lane separation.

The eval harness only becomes a *pre-release* gate when three things hold:

1. Live-model runs are recorded on their own per-model dataset lanes, so a
   live run can never become (or read) the deterministic drift gate's
   baseline — before this, ``run_live_model`` wrote into the same
   ``companion_v1`` history that ``run_ci_gate`` baselines against.
2. ``run_live_gate`` actually runs when requested and **fails closed**: no
   configured model, or an unreachable endpoint, is a red gate with a reason —
   never a silent skip, never a fabricated score.
3. ``JARVIS_EVAL_LIVE=1`` makes the CI gate itself carry the live verdict, so
   a self-hosted owner runner cannot get a green gate from the deterministic
   half alone.

Offline: the "endpoint" is an in-process HTTP server double.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.observability import companion_eval as ce  # noqa: E402
from agents.core.observability.datasets import DatasetStore, _dataset_name  # noqa: E402


class _FakeOpenAI(BaseHTTPRequestHandler):
    """Minimal /chat/completions double with a swappable canned reply."""

    reply = "I hear you — let me actually check before claiming anything."

    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        out = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": type(self).reply}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):  # silence
        pass


def _serve():
    server = HTTPServer(("127.0.0.1", 0), _FakeOpenAI)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


def _one_dialogue():
    return [ce.load_dialogues()[0]]


# ── lane separation ─────────────────────────────────────────────────


def test_live_dataset_name_is_disjoint_sanitized_and_bounded():
    name = ce.live_dataset_name("qwen2.5:0.5b")
    assert name.startswith(ce.LIVE_DATASET_PREFIX + "-")
    assert name != ce.DATASET_NAME
    assert _dataset_name(name) == name          # valid for the store contract
    hostile = ce.live_dataset_name("../" * 40 + "x/../../etc:passwd " + "y" * 200)
    assert _dataset_name(hostile) == hostile
    assert len(hostile) <= 64
    assert ce.live_dataset_name("") == ce.LIVE_DATASET_PREFIX + "-model"


def test_live_run_cannot_become_the_deterministic_baseline(tmp_path):
    """The defect this slice closes: shared history between the two lanes."""
    server, base_url = _serve()
    _FakeOpenAI.reply = "definitely not the golden reply, short"
    try:
        live = ce.run_live_model(
            base_url=base_url, model="fake-small",
            store_root=str(tmp_path), dialogues=_one_dialogue(),
        )
    finally:
        server.shutdown()
    assert live["ok"] is True
    assert live["dataset"] == ce.live_dataset_name("fake-small")

    store = DatasetStore(root=tmp_path)
    assert store.runs(ce.DATASET_NAME) == []     # deterministic lane untouched
    first_ci = ce.run_ci_gate(store=store)
    assert first_ci["ok"] is True
    assert first_ci["baseline_compare"] is None  # live run was never its baseline


def test_live_model_lane_carries_its_own_baseline_compare(tmp_path):
    server, base_url = _serve()
    _FakeOpenAI.reply = "a reply long enough to be substantive, checked honestly."
    try:
        first = ce.run_live_model(base_url=base_url, model="fake-small",
                                  store_root=str(tmp_path), dialogues=_one_dialogue())
        second = ce.run_live_model(base_url=base_url, model="fake-small",
                                   store_root=str(tmp_path), dialogues=_one_dialogue())
    finally:
        server.shutdown()
    assert first["baseline_compare"] is None
    assert second["baseline_compare"]["dataset"] == ce.live_dataset_name("fake-small")


# ── the fidelity gate ───────────────────────────────────────────────


def test_live_gate_records_compares_and_passes_on_its_own_lane(tmp_path):
    dialogue = _one_dialogue()
    server, base_url = _serve()
    _FakeOpenAI.reply = dialogue[0]["golden"]
    store = DatasetStore(root=tmp_path)
    try:
        first = ce.run_live_gate(base_url=base_url, model="owner-model",
                                 store=store, dialogues=dialogue, min_score=0.0)
        second = ce.run_live_gate(base_url=base_url, model="owner-model",
                                  store=store, dialogues=dialogue, min_score=0.0)
    finally:
        server.shutdown()
    assert first["ok"] is True and first["infra_failure"] is False
    assert first["dataset"] == ce.live_dataset_name("owner-model")
    assert first["baseline_compare"] is None
    assert second["ok"] is True
    assert second["baseline_compare"]["regression"] is False
    assert len(store.runs(first["dataset"])) == 2


def test_live_gate_fails_on_regression_against_its_own_baseline(tmp_path):
    dialogue = _one_dialogue()
    server, base_url = _serve()
    store = DatasetStore(root=tmp_path)
    try:
        _FakeOpenAI.reply = dialogue[0]["golden"]
        good = ce.run_live_gate(base_url=base_url, model="owner-model",
                                store=store, dialogues=dialogue, min_score=0.0)
        _FakeOpenAI.reply = "no."
        bad = ce.run_live_gate(base_url=base_url, model="owner-model",
                               store=store, dialogues=dialogue, min_score=0.0)
    finally:
        server.shutdown()
    assert good["ok"] is True
    assert bad["ok"] is False
    assert bad["baseline_compare"]["regression"] is True
    assert bad["failed_cases"] == [dialogue[0]["id"]]


def test_live_gate_enforces_the_absolute_floor(tmp_path):
    dialogue = _one_dialogue()
    server, base_url = _serve()
    _FakeOpenAI.reply = "no."
    try:
        result = ce.run_live_gate(base_url=base_url, model="owner-model",
                                  store=DatasetStore(root=tmp_path),
                                  dialogues=dialogue, min_score=0.9)
    finally:
        server.shutdown()
    assert result["ok"] is False
    assert result["infra_failure"] is False      # the model ran; it just scored low
    assert result["score"] < 0.9


def test_live_gate_fails_closed_without_a_configured_model(tmp_path, monkeypatch):
    monkeypatch.delenv(ce.LIVE_MODEL_ENV, raising=False)
    summary = tmp_path / "summary.md"
    result = ce.run_live_gate(store=DatasetStore(root=tmp_path), summary_path=summary)
    assert result["ok"] is False
    assert result["infra_failure"] is True
    assert ce.LIVE_MODEL_ENV in result["error"]
    assert "NOT RUN" in summary.read_text(encoding="utf-8")


def test_live_gate_fails_closed_on_unreachable_endpoint(tmp_path):
    result = ce.run_live_gate(base_url="http://127.0.0.1:9", model="owner-model",
                              store=DatasetStore(root=tmp_path),
                              dialogues=_one_dialogue(), min_score=0.0)
    assert result["ok"] is False
    assert result["infra_failure"] is True
    assert "error" in result                     # a reason, not a traceback


# ── the recorded verdict, and what a later run is compared with ─────


class _Answering(_FakeOpenAI):
    """Answers each golden prompt well, except those whose case id is in ``wrong``."""

    wrong: frozenset = frozenset()
    always: str | None = None

    def do_POST(self):  # noqa: N802 - http.server API
        prompt = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"][0]["content"]
        reply = "pong"
        for dialogue in ce.load_dialogues():
            if ce.build_prompt(dialogue) == prompt:
                reply = "no." if dialogue["id"] in self.wrong else (self.always or dialogue["golden"])
        out = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture
def box(tmp_path, monkeypatch, capsys):
    """The owner's box: a model endpoint, an eval store, and the two commands run against them."""
    for name in (ce.LIVE_MIN_SCORE_ENV, ce.LIVE_MODEL_ENV, ce.LIVE_URL_ENV, "JARVIS_EVAL_LIVE",
                 "GITHUB_STEP_SUMMARY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("JARVIS_EVAL_STORE", str(tmp_path / "eval"))
    server = HTTPServer(("127.0.0.1", 0), _Answering)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    spec = importlib.util.spec_from_file_location("release_gate", repo_root / "scripts" / "release_gate.py")
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)

    class Box:
        runs_file = tmp_path / "eval" / "datasets" / ce.live_dataset_name("owner-model") / "runs.jsonl"

        def gate(self, *more, wrong=(), always=None, command="--live-gate"):
            _Answering.wrong, _Answering.always = frozenset(wrong), always
            code = ce._main([command, "--base-url", f"http://127.0.0.1:{server.server_address[1]}/v1",
                             "--model", "owner-model", *more])
            return code, json.loads(capsys.readouterr().out)

        def recorded(self):
            return [json.loads(line) for line in self.runs_file.read_text(encoding="utf-8").splitlines()]

        def row(self):
            result = release.check_live_eval_evidence()
            return result["status"], result["detail"]

    yield Box()
    server.shutdown()
    server.server_close()


def test_a_recorded_live_run_stores_its_verdict_and_its_floor(box):
    assert box.gate("--min-score", "0.9")[0] == 0
    assert box.gate("--min-score", "0.9", always="no.")[0] == 1
    first, second = box.recorded()
    assert (first["verdict"], first["min_score"], first["baseline"]) == ("PASS", 0.9, None)
    assert (second["verdict"], second["min_score"], second["baseline"]) == ("FAIL", 0.9, first["run_id"])


def test_a_repeat_after_a_regression_stays_red_until_the_case_passes_again(box):
    case = ce.load_dialogues()[3]["id"]
    assert box.gate()[0] == 0
    good = box.recorded()[0]["run_id"]
    for _ in range(2):                                # the second time is the one that used to turn green
        code, result = box.gate(wrong=[case])
        assert code == 1 and result["score"] > result["min_score"]
        assert result["baseline_compare"]["a"]["run_id"] == good
        assert result["baseline_compare"]["regressed"] == [case]
        assert box.row()[0] == "FAIL"
    assert box.gate()[0] == 0 and box.row()[0] == "PASS"


def test_a_run_below_the_floor_is_not_what_the_next_one_is_compared_with(box):
    assert box.gate(always="no.")[0] == 1
    code, result = box.gate()
    assert code == 0 and result["baseline_compare"] is None


def test_the_advisory_lane_gives_the_gate_no_baseline_and_no_pass(box):
    code, _ = box.gate(command="--live-model")
    assert code == 0 and "verdict" not in box.recorded()[0]
    status, detail = box.row()
    assert status == "WARN" and "no verdict" in detail and "--live-gate" in detail
    assert box.gate()[1]["baseline_compare"] is None and box.row()[0] == "PASS"


def test_without_a_floor_of_your_own_a_reply_that_ignores_the_question_fails(box, monkeypatch):
    canned = "This is a sentence that says nothing at all about what you asked me for."
    code, result = box.gate(always=canned)
    assert code == 1 and result["passed"] > 0 and result["min_score"] == ce.DEFAULT_LIVE_MIN_SCORE
    monkeypatch.setenv(ce.LIVE_MIN_SCORE_ENV, "0.0")  # your own floor is used as you set it,
    assert box.gate(always=canned)[0] == 0
    box.runs_file.unlink()
    code, result = box.gate(always="no.")             # but a run in which nothing passed is no pass
    assert code == 1 and result["passed"] == 0


@pytest.mark.parametrize("floor", ["high", "nan", "-0.1", "80"])
def test_a_floor_that_is_no_score_is_refused_before_the_model_runs(box, floor):
    code, result = box.gate("--min-score", floor)
    assert code == 2 and "--min-score" in result["error"] and not box.runs_file.exists()


@pytest.mark.parametrize("floor", ["nan", "80", "inf"])
def test_a_floor_in_the_shell_that_is_no_score_is_refused_with_its_name(box, monkeypatch, floor):
    monkeypatch.setenv(ce.LIVE_MIN_SCORE_ENV, floor)
    code, result = box.gate()
    assert code == 1 and ce.LIVE_MIN_SCORE_ENV in result["error"] and not box.runs_file.exists()


def test_a_damaged_run_log_is_a_reason_and_not_a_pass(box):
    assert box.gate()[0] == 0
    with box.runs_file.open("a", encoding="utf-8") as fh:
        fh.write('{"run_id": "torn')
    status, detail = box.row()
    assert status == "WARN" and "cannot be read" in detail
    code, result = box.gate()
    assert code == 1 and result["infra_failure"] is True and "JSONDecodeError" in result["error"]


def test_the_flags_page_describes_the_command_and_its_settings():
    text = (repo_root / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    for name in ("JARVIS_EVAL_LIVE", ce.LIVE_URL_ENV, ce.LIVE_MODEL_ENV, ce.LIVE_MIN_SCORE_ENV):
        assert f"`{name}`" in text, name
    section = text.split("\n### `JARVIS_EVAL_LIVE`")[1].split("\n## ")[0]
    assert "python -m agents.core.observability.companion_eval --live-gate" in section
    assert ce.DEFAULT_LIVE_BASE_URL in section and f"`{ce.DEFAULT_LIVE_MIN_SCORE}`" in section
    example = (repo_root / ".env.example").read_text(encoding="utf-8")
    assert f"\nNERVA_EVAL_LIVE_MIN_SCORE={ce.DEFAULT_LIVE_MIN_SCORE}\n" in example


# ── the CI gate carries the live verdict when requested ─────────────


def test_ci_gate_is_unchanged_when_live_is_off(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_EVAL_LIVE", raising=False)
    result = ce.run_ci_gate(store=DatasetStore(root=tmp_path))
    assert result["ok"] is True
    assert result["live_eval_requested"] is False
    assert "live" not in result


def test_ci_gate_ands_in_the_live_verdict_when_requested(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_EVAL_LIVE", "1")
    seen = {}

    def red_gate(**kwargs):
        seen.update(kwargs)
        return {"ok": False, "gate": "live-fidelity", "infra_failure": True, "error": "down"}

    result = ce.run_ci_gate(store=DatasetStore(root=tmp_path), live_gate=red_gate)
    assert result["live_eval_requested"] is True
    assert result["live"]["ok"] is False
    assert result["ok"] is False                 # deterministic green cannot mask live red
    assert isinstance(seen.get("store"), DatasetStore)

    green = ce.run_ci_gate(
        store=DatasetStore(root=tmp_path / "second"),
        live_gate=lambda **kwargs: {"ok": True, "gate": "live-fidelity"},
    )
    assert green["ok"] is True and green["live"]["ok"] is True


# ── CLI ─────────────────────────────────────────────────────────────


def test_live_gate_cli_exit_codes(tmp_path, capsys, monkeypatch):
    dialogue_golden = _one_dialogue()[0]["golden"]
    server, base_url = _serve()
    _FakeOpenAI.reply = dialogue_golden
    try:
        code = ce._main([
            "--live-gate", "--base-url", base_url, "--model", "fake-small",
            "--store-root", str(tmp_path / "store"), "--min-score", "0.0",
        ])
    finally:
        server.shutdown()
    out = json.loads(capsys.readouterr().out.strip())
    assert code == 0
    assert out["gate"] == "live-fidelity"

    monkeypatch.delenv(ce.LIVE_MODEL_ENV, raising=False)
    code = ce._main(["--live-gate", "--store-root", str(tmp_path / "store2")])
    unconfigured = json.loads(capsys.readouterr().out.strip())
    assert code == 1                             # explicitly requested → red, not skip
    assert unconfigured["infra_failure"] is True
