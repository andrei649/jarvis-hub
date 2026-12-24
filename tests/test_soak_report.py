"""Tests for scripts/soak_report.py (H23.24 — the 72h-soak evidence collector)."""

import http.server
import importlib.util
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "soak_report", REPO / "scripts" / "soak_report.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


soak = _load()


def _fetch_factory(payloads: dict, *, down: set | None = None):
    down = down or set()

    def fetch(path: str):
        if path in down:
            return None, "unreachable: connection refused"
        return 200, payloads.get(path, {})

    return fetch


def _sample(
    uptime=None,
    ready=True,
    rss=None,
    db_total=None,
    wal=0,
    breaches=None,
    audit_ok=True,
    breakers=None,
    log_errors=None,
    at="t",
):
    sample = {
        "at": at,
        "health": {"status": 200, "body": {"status": "ok", "uptime_seconds": uptime}},
        "ready": {"status": 200 if ready else 503, "body": {"ready": ready}},
        "north_star": {
            "status": 200,
            "body": {
                "north_star": {"accepted_per_week": 3},
                "guardrail_breaches": breaches or [],
            },
        },
        "kernel": {"status": 200, "body": {"totals": {"grant": 5}}},
        "resilience": {"status": 200, "body": {"circuit_breakers": breakers or {}}},
        "audit": {"status": 200, "body": {"ok": audit_ok}},
    }
    if rss is not None:
        sample["memory"] = {"rss_bytes": rss, "source": "pid:1"}
    if db_total is not None:
        sample["db"] = {"files": {}, "total_bytes": db_total, "wal_bytes": wal}
    if log_errors is not None:
        sample["log_errors"] = log_errors
    return sample


def test_parse_duration_units_and_junk():
    assert soak.parse_duration("72h") == 72 * 3600
    assert soak.parse_duration("30m") == 1800
    assert soak.parse_duration("45") == 45
    assert soak.parse_duration("1.5d") == 1.5 * 86400
    try:
        soak.parse_duration("three days")
    except ValueError:
        pass
    else:  # pragma: no cover - failure path
        raise AssertionError("junk duration must raise")


def test_http_fetcher_rejects_non_http_schemes():
    with pytest.raises(ValueError):
        soak.http_fetcher("file:///etc/passwd")
    with pytest.raises(ValueError):
        soak.http_fetcher("ftp://localhost/data")


def test_collect_sample_shape_and_outage_is_recorded_not_raised():
    fetch = _fetch_factory(
        {"/healthz": {"status": "ok", "uptime_seconds": 12.5}},
        down={"/api/metrics/kernel"},
    )
    sample = soak.collect_sample(fetch, mem_reader=lambda: {"rss_bytes": 42, "source": "test"})
    assert sample["health"]["status"] == 200
    assert sample["health"]["body"]["uptime_seconds"] == 12.5
    assert sample["kernel"]["status"] is None
    assert "unreachable" in sample["kernel"]["error"]
    assert sample["memory"] == {"rss_bytes": 42, "source": "test"}


def test_queue_sample_keeps_depth_and_age_but_drops_task_content():
    fetch = _fetch_factory(
        {
            "/autonomy/status": {
                "stats": {"blocked": 1, "done": 2},
                "interrupt_budget_remaining": 3,
                "pending_decisions": [
                    {
                        "created_at": "2026-07-11T23:59:00+00:00",
                        "title": "private task title",
                        "payload": {"prompt": "private prompt"},
                    }
                ],
            }
        }
    )
    sample = soak.collect_sample(
        fetch,
        mem_reader=lambda: {},
        now_iso="2026-07-12T00:00:00+00:00",
    )
    body = sample["queue"]["body"]
    assert body == {
        "stats": {"blocked": 1, "done": 2},
        "depth": 1,
        "pending_decisions": 1,
        "oldest_pending_age_seconds": 60.0,
        "interrupt_budget_remaining": 3,
        "interrupt_budget_per_day": None,
    }
    assert "private" not in json.dumps(sample).lower()


def test_a_sample_keeps_which_capabilities_are_missing_and_not_their_descriptions():
    rows = [{"id": "plugin:a", "state": "wired", "description": "words " * 100},
            {"id": "plugin:b", "state": "missing", "description": "words " * 100}]
    body = {"capabilities": rows, "total": 2, "by_state": {"wired": 1, "missing": 1}}
    sample = soak.collect_sample(_fetch_factory({"/api/metrics/capabilities": body}))
    assert sample["capabilities"]["body"] == {"total": 2, "by_state": {"wired": 1, "missing": 1}, "missing": ["plugin:b"]}


def test_audit_endpoint_outage_is_an_audit_failure():
    sample = _sample(uptime=1, at="t1")
    sample["audit"] = {"status": None, "error": "unreachable"}
    assert soak.summarize([sample])["audit"]["failures"] == ["t1"]


def test_restart_detection_counts_uptime_resets():
    samples = [_sample(uptime=value) for value in (100.0, 200.0, 50.0, 60.0, 10.0)]
    summary = soak.summarize(samples)
    assert summary["availability"]["restarts_detected"] == 2
    assert summary["availability"]["last_uptime_seconds"] == 10.0


def test_memory_and_db_growth_math():
    samples = [
        _sample(uptime=1, rss=100, db_total=1000, wal=10),
        _sample(uptime=2, rss=150, db_total=1500, wal=600),
        _sample(uptime=3, rss=120, db_total=1400, wal=20),
    ]
    summary = soak.summarize(samples)
    assert summary["memory"]["growth_bytes"] == 20
    assert summary["memory"]["peak_rss"] == 150
    assert summary["database"]["growth_bytes"] == 400
    assert summary["database"]["wal_peak_bytes"] == 600


def test_guardrail_breaches_audit_failures_and_breakers_aggregate():
    samples = [
        _sample(
            uptime=1,
            breaches=["interrupt_rate"],
            audit_ok=True,
            breakers={"weather": {"state": "open"}},
        ),
        _sample(uptime=2, breaches=["interrupt_rate", "p95_latency"], audit_ok=False, at="t2"),
    ]
    summary = soak.summarize(samples)
    assert summary["guardrails"]["samples_with_breaches"] == 2
    assert summary["guardrails"]["breach_counts"]["interrupt_rate"] == 2
    assert summary["audit"]["failures"] == ["t2"]
    assert summary["circuit_breakers_non_closed"] == {"weather": 1}


def test_error_signatures_collapse_paths_hex_and_digits():
    counts = soak.scan_error_lines(
        [
            "2026-07-12 ERROR failed to open /home/andrei/data/file123.db after 42ms",
            "2026-07-13 ERROR failed to open /home/andrei/data/file999.db after 7ms",
            "INFO all good",
        ]
    )
    assert len(counts) == 1
    ((signature, count),) = counts.items()
    assert count == 2
    assert "/home" not in signature and "42" not in signature
    assert "<path>" in signature and "<n>" in signature


def test_summarize_empty_and_malformed_samples_never_raise():
    assert soak.summarize([]) == {"samples": 0}
    summary = soak.summarize([{"at": "x"}, {"garbage": True}])
    assert summary["samples"] == 2
    assert summary["availability"]["health_ok"] == 0


def test_render_report_sections_and_partial_marker():
    samples = [
        _sample(uptime=1, rss=100, db_total=1000),
        _sample(uptime=2, rss=110, db_total=1100),
    ]
    report = soak.render_report(
        soak.summarize(samples),
        generated_at="2026-07-12T00:00:00+00:00",
        meta={"interval": 300, "base_url": "http://x"},
        partial=True,
    )
    for heading in (
        "# Soak report",
        "## Availability & restarts",
        "## Process memory",
        "## Guardrails",
        "## North-star",
        "## Audit-chain",
        "## Error signatures",
    ):
        assert heading in report
    assert "Partial window" in report
    assert "Restarts detected" in report


def test_jsonl_roundtrip_skips_torn_lines(tmp_path):
    path = tmp_path / "samples.jsonl"
    good = _sample(uptime=5)
    path.write_text(json.dumps(good) + "\n{torn-line\n" + json.dumps(good) + "\n", encoding="utf-8")
    samples = soak.load_samples(path)
    assert len(samples) == 2
    assert soak.summarize(samples)["samples"] == 2


def test_sqlite_sizes_walks_data_dir(tmp_path):
    (tmp_path / "a.db").write_bytes(b"x" * 10)
    (tmp_path / "a.db-wal").write_bytes(b"x" * 5)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.sqlite").write_bytes(b"x" * 3)
    (tmp_path / "note.txt").write_bytes(b"ignored")
    sizes = soak.sqlite_sizes(tmp_path)
    assert sizes["total_bytes"] == 18
    assert sizes["wal_bytes"] == 5
    assert set(sizes["files"]) == {"a.db", "a.db-wal", str(Path("sub") / "b.sqlite")}


def test_cli_pid_is_optional_and_gating_is_opt_in():
    parser = soak.build_parser()
    bare = parser.parse_args([])
    # No --pid: the collector must not silently measure its own process. It records no
    # RSS series at all, and evaluate() downgrades the leak check to INCONCLUSIVE.
    assert bare.pid is None
    assert bare.fail_on_verdict is False
    assert parser.parse_args(["--pid", "123"]).pid == 123
    assert parser.parse_args(["--fail-on-verdict"]).fail_on_verdict is True


def _clean_summary(**overrides):
    """A summary that clears every A2 threshold; override one key to break one check."""
    samples = [
        _sample(uptime=i * 60, rss=100_000_000, db_total=1_000, wal=1_000, at=f"t{i}")
        for i in range(20)
    ]
    summary = soak.summarize(samples)
    summary.update(overrides)
    return summary


def test_evaluate_passes_a_clean_window():
    verdict = soak.evaluate(_clean_summary())
    assert verdict["verdict"] == soak.PASS
    assert verdict["failed"] == []
    assert verdict["inconclusive"] == []
    # every check carries its own evidence line for the report
    assert all(check["detail"] for check in verdict["checks"])


@pytest.mark.parametrize(
    ("overrides", "expected_check"),
    [
        ({"availability": {"health_ok": 1, "ready_ok": 20}}, "availability_health"),
        ({"availability": {"health_ok": 20, "ready_ok": 1}}, "availability_ready"),
        ({"availability": {"health_ok": 20, "ready_ok": 20, "restarts_detected": 1}}, "restarts"),
        ({"audit": {"failures": ["t3"], "last": {}}}, "audit_chain"),
        ({"guardrails": {"samples_with_breaches": 1, "breach_counts": {"x": 1}}}, "guardrails"),
        ({"circuit_breakers_non_closed": {"ollama": 2}}, "circuit_breakers"),
        ({"memory": {"first_rss": 100, "growth_bytes": 90}}, "memory_growth"),
        ({"database": {"wal_peak_bytes": 999 * 1024 * 1024}}, "wal_size"),
    ],
)
def test_evaluate_fails_each_threshold_independently(overrides, expected_check):
    verdict = soak.evaluate(_clean_summary(**overrides))
    assert verdict["verdict"] == soak.FAIL
    assert verdict["failed"] == [expected_check]


def _kernel_samples(**last):
    """Twenty clean samples with both switches on; *last* changes the final one."""
    samples = [_sample(uptime=i * 60, rss=100_000_000, db_total=1_000, wal=1_000, at=f"t{i}") for i in range(20)]
    for sample in samples:
        sample["kernel"]["body"] = {"enabled": True, "unified_action_api": True, "ungoverned_actions": 0}
    samples[-1]["kernel"]["body"].update(last)
    return soak.summarize(samples)


def test_a_soak_for_the_kernel_decision_passes_only_with_both_switches_on_throughout():
    assert soak.evaluate(_kernel_samples(), require_kernel=True)["verdict"] == soak.PASS
    for last, failed in (({"enabled": False}, ["kernel_switches"]),
                         ({"unified_action_api": False}, ["kernel_switches"]),
                         ({"unified_action_api": None}, ["kernel_switches"]),   # a hub that does not report it
                         ({"ungoverned_actions": 2}, ["ungoverned_actions"]),
                         ({"ungoverned_actions": None}, ["ungoverned_actions"])):
        summary = _kernel_samples(**last)
        verdict = soak.evaluate(summary, require_kernel=True)
        assert (verdict["verdict"], verdict["failed"]) == (soak.FAIL, failed), last
        # The weekly soak does not ask, so it does not change.
        assert soak.evaluate(summary)["verdict"] == soak.PASS
    assert soak.evaluate(soak.summarize([]), require_kernel=True)["verdict"] == soak.FAIL
    # The count starts again with the process: the highest sample decides, not the last.
    samples = [{"kernel": {"status": 200, "body": {"ungoverned_actions": count}}} for count in (0, 3, 0)]
    assert soak.summarize(samples)["kernel_rail"]["most_ungoverned"] == 3


def test_a_second_run_on_one_day_neither_counts_nor_replaces_the_first(tmp_path, monkeypatch, capsys):
    bodies = {path: {} for path in soak._ENDPOINTS.values()}
    bodies["/api/metrics/kernel"] = {"enabled": False}
    monkeypatch.setattr(soak, "http_fetcher", lambda *args, **kwargs: _fetch_factory(bodies))
    run = ["--duration", "0.2", "--interval", "0.1", "--output-dir", str(tmp_path), "--data-dir", str(tmp_path / "none")]
    assert soak.main(run) == 0
    first = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    bodies["/api/metrics/kernel"] = {"enabled": True}
    assert soak.main(run) == 0
    assert soak.main([*run, "--require-kernel", "--fail-on-verdict"]) == 1
    for name, content in first.items():
        assert (tmp_path / name).read_bytes() == content
    verdicts = sorted(tmp_path.glob("*-soak-verdict.json"))
    assert len(first) == 3 and len(verdicts) == 3
    for verdict in verdicts:
        samples = soak.load_samples(Path(str(verdict).replace("verdict.json", "samples.jsonl")))
        assert json.loads(verdict.read_text(encoding="utf-8"))["samples"] == len(samples) <= 4
        assert len({sample["kernel"]["body"]["enabled"] for sample in samples}) == 1
    assert "kernel_switches" in capsys.readouterr().out


def test_evaluate_never_passes_without_evidence():
    # A missing RSS series is not a pass — it is an ungraded check.
    verdict = soak.evaluate(_clean_summary(memory={}))
    assert verdict["verdict"] == soak.INCONCLUSIVE
    assert verdict["inconclusive"] == ["memory_growth"]
    assert verdict["failed"] == []
    # An empty summary is inconclusive on availability, not a silent pass.
    assert soak.evaluate({"samples": 0}, complete=False)["verdict"] == soak.FAIL


def test_evaluate_partial_window_is_inconclusive_not_pass():
    verdict = soak.evaluate(_clean_summary(), complete=False)
    assert verdict["verdict"] == soak.INCONCLUSIVE
    assert "window_complete" in verdict["inconclusive"]


def test_evaluate_reports_failure_before_missing_evidence():
    verdict = soak.evaluate(_clean_summary(memory={}, circuit_breakers_non_closed={"x": 1}))
    assert verdict["verdict"] == soak.FAIL


def test_report_renders_the_verdict_block():
    summary = _clean_summary()
    report = soak.render_report(
        summary,
        generated_at="2026-08-28T00:00:00+00:00",
        meta={"interval": 300, "duration": 259200, "base_url": "http://127.0.0.1:8080"},
        verdict=soak.evaluate(summary),
    )
    assert "## Verdict — **PASS**" in report
    assert "`audit_chain`" in report
    assert "no owner sign-off step" in report


def test_verdict_exit_codes_distinguish_fail_from_inconclusive():
    assert soak._VERDICT_EXIT[soak.PASS] == 0
    assert soak._VERDICT_EXIT[soak.FAIL] == 1
    assert soak._VERDICT_EXIT[soak.INCONCLUSIVE] == 3


# --- one command: a private hub, its own folder, its real process, and nothing else stopped ---

# Answers what the collector asks, holds the lock file the way serve.py does, and can be told to
# misbehave. It refuses a caller without this run's token.
_HUB = """
import http.server, json, os, signal, sys, time
from pathlib import Path

mode = sys.argv[1] if len(sys.argv) > 1 else ""
if mode == "refuses":
    print("Nerva did not start: the test says so")
    raise SystemExit(78)
if mode == "stubborn":
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
data = Path(os.environ["JARVIS_HOME"] + "-profiles") / os.environ["JARVIS_PROFILE"]
born = time.monotonic()
seen = 0
BODIES = {
    "/readyz": {"ready": True},
    "/api/metrics/kernel": {"enabled": os.environ.get("JARVIS_ACTION_KERNEL") == "1",
                            "unified_action_api": os.environ.get("JARVIS_UNIFIED_ACTION_API") == "1",
                            "ungoverned_actions": 0},
    "/api/security/audit/verify": {"valid": True},
}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        global seen
        seen += self.path == "/healthz"
        if mode == "dies" and seen > 3:
            print("Traceback: the test ends this hub", flush=True)
            os._exit(9)
        allowed = self.headers.get("X-Admin-Token") == os.environ["JARVIS_ADMIN_TOKEN"]
        body = json.dumps({"uptime_seconds": time.monotonic() - born, **BODIES.get(self.path, {})}).encode()
        self.send_response(200 if allowed else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["JARVIS_PORT"])), Handler)
(data / "keys.txt").write_text(os.environ.get("JARVIS_KEY_DIR", ""), encoding="utf-8")
(data / "hub.lock").write_text(str(os.getpid()), encoding="ascii")
server.serve_forever()
"""
# A Windows virtual environment's python.exe: it starts the real interpreter and waits for it.
_LAUNCHER = """
import os, subprocess, sys
from pathlib import Path
Path(__file__).with_suffix(".pid").write_text(str(os.getpid()), encoding="ascii")
raise SystemExit(subprocess.run([sys.executable, *sys.argv[1:]]).returncode)
"""


def _stand_in(tmp_path, monkeypatch):
    """Make --start run a small hub behind a launcher instead of this checkout's; name its misbehaviour."""
    hub, launcher = tmp_path / "fake_hub.py", tmp_path / "launcher.py"
    hub.write_text(_HUB, encoding="utf-8")
    launcher.write_text(_LAUNCHER, encoding="utf-8")
    # A window of half a second, on a machine that is busy with other tests.
    small = {"min_samples": 2, "max_rss_growth_ratio": 10, "missed_samples_allowed": 100}
    monkeypatch.setattr(soak, "DEFAULT_THRESHOLDS", {**soak.DEFAULT_THRESHOLDS, **small})

    def use(mode=""):
        command = [sys.executable, str(launcher), str(hub), *([mode] if mode else [])]
        monkeypatch.setattr(soak, "hub_command", lambda: command)
        return command

    use()
    return use


@pytest.fixture
def fake_hub(tmp_path, monkeypatch):
    return _stand_in(tmp_path, monkeypatch)


@pytest.fixture(scope="module")
def one_run(tmp_path_factory):
    """One run of the one command, for the tests that only read what it left."""
    tmp_path = tmp_path_factory.mktemp("one_run")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _stand_in(tmp_path, monkeypatch)
        monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "installed"))
        assert soak.main(_start(tmp_path)) == 0
    (run,) = _runs(tmp_path)
    return tmp_path, run


def _start(tmp_path, *more):
    return ["--start", "--duration", "0.6", "--interval", "0.2", "--output-dir", str(tmp_path / "runs"),
            "--fail-on-verdict", *more]


def _runs(tmp_path):
    return sorted(path for path in (tmp_path / "runs").iterdir() if path.is_dir())


def _samples(run):
    (path,) = run.glob("*-soak-samples.jsonl")
    return soak.load_samples(path)


def _port(run):
    (path,) = run.glob("*-soak-report.md")
    return int(re.search(r"http://127\.0\.0\.1:(\d+)", path.read_text(encoding="utf-8")).group(1))


def _answers(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return False
    return True


def _until(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_one_command_soaks_a_hub_with_both_kernel_switches_on(one_run):
    _, run = one_run
    (verdict,) = run.glob("*-soak-verdict.json")
    checks = {row["id"]: row["ok"] for row in json.loads(verdict.read_text(encoding="utf-8"))["checks"]}
    assert checks["kernel_switches"] is True and checks["server_alive"] is True and checks["memory_growth"] is True
    # The hub's data is this run's own, never the installed hub's.
    assert (run / "hub-profiles" / "soak" / "hub.lock").is_file() and (run / "server.log").is_file()


def test_the_private_hub_keeps_its_keys_in_the_run_folder(one_run):
    _, run = one_run
    # What the hub itself saw, although the collector's own environment named another folder.
    assert (run / "hub-profiles" / "soak" / "keys.txt").read_text(encoding="utf-8") == str(run.resolve() / "hub-keys")


def test_as_shipped_leaves_the_switches_alone_and_does_not_grade_them(tmp_path, fake_hub):
    assert soak.main(_start(tmp_path, "--as-shipped")) == 0
    (run,) = _runs(tmp_path)
    assert [sample["kernel"]["body"]["enabled"] for sample in _samples(run)] == [False] * len(_samples(run))
    assert "kernel_switches" not in next(run.glob("*-soak-verdict.json")).read_text(encoding="utf-8")


def test_the_measured_process_is_the_one_that_listens_and_not_its_launcher(one_run):
    tmp_path, run = one_run
    listening = int((run / "hub-profiles" / "soak" / "hub.lock").read_text(encoding="ascii"))
    guard = int((run / "guard.pid").read_text(encoding="ascii"))
    launcher = int((tmp_path / "launcher.pid").read_text(encoding="ascii"))
    assert len({listening, launcher, guard, os.getpid()}) == 4
    assert {sample["memory"]["source"] for sample in _samples(run)} == {f"pid:{listening}"}


def test_two_runs_get_two_folders(one_run, fake_hub, capsys):
    tmp_path, first = one_run
    before = {path.name: path.read_bytes() for path in first.iterdir() if path.is_file()}
    assert soak.main(_start(tmp_path)) == 0
    (second,) = set(_runs(tmp_path)) - {first}
    assert str(second) in capsys.readouterr().out
    assert {path.name: path.read_bytes() for path in first.iterdir() if path.is_file()} == before
    assert {path.name for path in second.iterdir() if path.is_file()} == set(before)
    assert len(before) == 5      # samples, report, verdict, server.log, guard.pid


def test_two_runs_in_one_second_still_get_two_folders(tmp_path):
    now = soak.datetime(2026, 12, 24, 3, 30, 0, tzinfo=soak.UTC)
    first, second = soak.run_folder(tmp_path / "runs", now), soak.run_folder(tmp_path / "runs", now)
    assert first != second and first.is_dir() and second.is_dir()


@pytest.mark.parametrize("mode", ["", "stubborn"])
def test_only_the_hub_this_run_started_is_stopped(tmp_path, fake_hub, monkeypatch, mode):
    monkeypatch.setattr(soak, "_STOP_SECONDS", 2)
    other_home = tmp_path / "other"
    (tmp_path / "other-profiles" / "mine").mkdir(parents=True)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # The owner's own hub: the same program, started the same way, on another port.
    other = subprocess.Popen(fake_hub(), env={**os.environ, "JARVIS_HOME": str(other_home), "JARVIS_PROFILE": "mine",
                                              "JARVIS_PORT": str(port), "JARVIS_ADMIN_TOKEN": "theirs"})
    try:
        _until(lambda: _answers(port))
        fake_hub(mode)
        assert soak.main(_start(tmp_path)) == 0
        (run,) = _runs(tmp_path)
        _until(lambda: not _answers(_port(run)))      # an ended process lets go of its port a moment later
        assert other.poll() is None and _answers(port)
    finally:
        lock = tmp_path / "other-profiles" / "mine" / "hub.lock"
        if lock.is_file():
            os.kill(int(lock.read_text(encoding="ascii")), signal.SIGTERM)
        other.wait(timeout=30)


def test_a_hub_that_dies_ends_the_window_and_fails_it(tmp_path, fake_hub, capsys):
    fake_hub("dies")
    begun = time.monotonic()
    assert soak.main(["--start", "--duration", "72h", "--interval", "0.1", "--output-dir", str(tmp_path / "runs"),
                      "--fail-on-verdict"]) == 1
    assert time.monotonic() - begun < 60
    (run,) = _runs(tmp_path)
    verdict = json.loads(next(run.glob("*-soak-verdict.json")).read_text(encoding="utf-8"))
    assert "server_alive" in verdict["failed"] and "window_complete" in verdict["inconclusive"]
    assert "exit status 9" in capsys.readouterr().out


def test_a_hub_that_does_not_start_is_no_verdict_and_says_why(tmp_path, fake_hub, capsys):
    fake_hub("refuses")
    assert soak.main(_start(tmp_path)) == 2
    (run,) = _runs(tmp_path)
    assert not list(run.glob("*-soak-*"))
    said = capsys.readouterr().err
    assert "exit status 78" in said and "Nerva did not start: the test says so" in said


def test_a_port_someone_else_holds_is_refused_before_anything_starts(tmp_path, fake_hub, capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert soak.main(_start(tmp_path, "--port", str(port))) == 2
    assert f"port {port}" in capsys.readouterr().err
    (run,) = _runs(tmp_path)
    assert not (run / "server.log").exists()


@pytest.mark.parametrize("wrong", [
    ["--start", "--base-url", "http://127.0.0.1:8080"], ["--start", "--pid", "1"], ["--start", "--data-dir", "x"],
    ["--start", "--log", "x"], ["--start", "--admin-token", "x"], ["--start", "--as-shipped", "--require-kernel"],
    ["--as-shipped"], ["--port", "9000"], ["--start", "--grade", "x"], ["--grade", "nowhere.jsonl"],
])
def test_a_private_hub_and_a_named_one_do_not_mix(wrong, capsys):
    with pytest.raises(SystemExit) as refused:
        soak.main(wrong)
    named = next(word for word in wrong if word != "--start")
    assert refused.value.code == 2 and named in capsys.readouterr().err


_AS_A_PROGRAM = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("soak_report", {script!r})
soak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(soak)
soak.hub_command = lambda: {command!r}
raise SystemExit(soak.main(sys.argv[1:]))
"""


def _program(command):
    code = _AS_A_PROGRAM.format(script=str(REPO / "scripts" / "soak_report.py"), command=command)
    return [sys.executable, "-c", code]


def test_the_final_report_prints_under_a_windows_code_page(tmp_path, fake_hub):
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"}
    done = subprocess.run([*_program(fake_hub()), *_start(tmp_path)[:-1]], env=env, capture_output=True, timeout=120)
    said = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "\N{WHITE HEAVY CHECK MARK} server_alive" in said and "UnicodeEncodeError" not in done.stderr.decode("utf-8")


@pytest.mark.skipif(os.name == "nt", reason="POSIX termination signals; Windows ends a process without asking it")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])      # SIGINT: a cancelled job, below
def test_a_stopped_run_keeps_its_evidence_and_leaves_no_hub_behind(tmp_path, fake_hub, name):
    begin = ["--start", "--duration", "1h", "--interval", "0.2", "--output-dir", str(tmp_path / "runs")]
    running = subprocess.Popen([*_program(fake_hub()), *begin], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _until(lambda: any((tmp_path / "runs").glob("*/*-soak-samples.jsonl")), seconds=60)
        running.send_signal(getattr(signal, name))
        said, _ = running.communicate(timeout=60)
    finally:
        running.kill()
    (run,) = _runs(tmp_path)
    assert running.returncode == 130, said
    assert "Partial window" in next(run.glob("*-soak-report.md")).read_text(encoding="utf-8")
    _until(lambda: not _answers(_port(run)))


@pytest.mark.parametrize("asleep_hours", [0, 7])
def test_a_machine_that_slept_through_the_window_does_not_pass_it(asleep_hours):
    begun = soak.datetime(2026, 12, 24, tzinfo=soak.UTC)
    minutes = [*range(10), *range(10 + asleep_hours * 60, 20 + asleep_hours * 60)]
    samples = [_sample(uptime=minute * 60, rss=100_000_000, db_total=1_000,
                       at=(begun + timedelta(minutes=minute)).isoformat()) for minute in minutes]
    verdict = soak.evaluate(soak.summarize(samples, interval=60))
    assert verdict["inconclusive"] == (["no_gap", "samples_taken", "coverage"] if asleep_hours else [])
    assert verdict["verdict"] == (soak.INCONCLUSIVE if asleep_hours else soak.PASS)


def test_the_verdict_says_how_long_the_window_was_and_which_code_ran(one_run):
    _, run = one_run
    verdict = json.loads(next(run.glob("*-soak-verdict.json")).read_text(encoding="utf-8"))
    assert verdict["requested_seconds"] == 0.6 and verdict["interval_seconds"] == 0.2 and verdict["complete"] is True
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    assert verdict["revision"].removesuffix("-dirty") == (head or "unknown")
    assert f"revision: `{verdict['revision']}`" in next(run.glob("*-soak-report.md")).read_text(encoding="utf-8")


def test_the_workflow_uses_the_one_command_and_never_a_shell_process_number():
    workflow = (REPO / ".github" / "workflows" / "soak.yml").read_text(encoding="utf-8")
    assert re.search(r"defaults:\n\s+run:\n\s+shell: bash\n", workflow)
    run = workflow.split("- name: Run soak")[1].split("- name:")[0]
    assert "exec python scripts/soak_report.py --start" in run      # so a cancelled job reaches the program
    stop = workflow.split("- name: Stop what a cancelled run left")[1].split("- name:")[0]
    assert "if: always()" in stop and "scripts/soak_report.py --stop soak-out/*/" in stop and "--fail-on-verdict" in run and "$SOAK_SWITCHES" in run
    assert "SOAK_SWITCHES: ${{ inputs.kernel && '--require-kernel' || '--as-shipped' }}" in workflow
    assert "$!" not in workflow and "SOAK_PID" not in workflow and "uvicorn" not in workflow
    # The hub's own data folder (its keys, its databases) is not evidence.
    assert "hub-profiles" not in workflow.split("- name: Upload soak evidence")[1]


# --- a window that was not really watched is not a pass, whatever its length ---

class _Clock:
    """Time that passes only while the program waits or samples. *naps* names, for the nth wait, the
    seconds the machine sleeps in it, and *held* the same for the nth request of a sample. The
    steady clock stands still meanwhile, except on Windows."""

    def __init__(self, naps=None, *, windows=False, sampling=0.0, held=None):
        self.wall, self.steady, self.waits, self.requests = 1_800_000_000.0, 0.0, 0, 0
        self.naps, self.windows, self.sampling = naps or (lambda wait: 0), windows, sampling
        self.held = held or (lambda request: 0)

    def time(self):
        return self.wall

    def monotonic(self):
        return self.steady

    def sleep(self, seconds):
        self.waits += 1
        self.passes(seconds, self.naps(self.waits))

    def request(self):
        self.requests += 1
        self.passes(self.sampling / len(soak._ENDPOINTS), self.held(self.requests))

    def passes(self, seconds, nap):
        self.wall += seconds + nap
        self.steady += seconds + (nap if self.windows else 0)


def _watch(tmp_path, monkeypatch, clock, *more, duration="72h", interval="5m"):
    """The real command against a hub that is always well, on a clock of the test's own."""
    bodies = {"/readyz": {"ready": True}, "/api/security/audit/verify": {"valid": True},
              "/api/metrics/kernel": {"enabled": True, "unified_action_api": True, "ungoverned_actions": 0}}
    answer = _fetch_factory(bodies)

    def fetch(path):
        clock.request()
        return answer(path)

    monkeypatch.setattr(soak, "time", clock)
    monkeypatch.setattr(soak.os, "fsync", lambda number: None)
    monkeypatch.setattr(soak, "http_fetcher", lambda *args, **kwargs: fetch)
    monkeypatch.setattr(soak, "process_memory", lambda pid: {"rss_bytes": 1000, "source": "test"})
    status = soak.main(["--duration", duration, "--interval", interval, "--pid", "1", "--require-kernel", "--fail-on-verdict",
                        "--data-dir", str(tmp_path / "none"), "--output-dir", str(tmp_path / "out"), *more])
    verdict = json.loads(next((tmp_path / "out").glob("*-soak-verdict.json")).read_text(encoding="utf-8"))
    return status, verdict, {row["id"]: row["detail"] for row in verdict["checks"]}


@pytest.mark.parametrize("sampling", [2.0, 40.0])
def test_a_whole_window_passes_and_takes_every_sample_it_should(tmp_path, monkeypatch, sampling):
    status, verdict, said = _watch(tmp_path, monkeypatch, _Clock(sampling=sampling))
    assert (status, verdict["verdict"], verdict["samples"]) == (0, "PASS", 865)
    assert "865 of the 865 samples" in said["samples_taken"]
    assert f"sampling usually takes {sampling} s" in said["coverage"]


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("asleep", [420, 200])      # longer than the interval, and hidden inside one
def test_many_short_sleeps_in_a_long_window_do_not_pass(tmp_path, monkeypatch, windows, asleep):
    clock = _Clock(lambda wait: asleep if wait % 300 == 100 else 0, windows=windows)
    status, verdict, said = _watch(tmp_path, monkeypatch, clock, duration="24h")
    assert status == 3 and "coverage" in verdict["inconclusive"] and verdict["failed"] == []
    missed = float(re.search(r"([\d,.]+) s of", said["coverage"]).group(1).replace(",", ""))
    assert missed >= 30_000
    assert said["coverage"] in next((tmp_path / "out").glob("*-soak-report.md")).read_text(encoding="utf-8")


@pytest.mark.parametrize("where", ["naps", "held"])      # between two samples, and in the middle of one
def test_a_short_window_that_was_mostly_frozen_does_not_pass(tmp_path, monkeypatch, where):
    clock = _Clock(windows=True, **{where: lambda number: 45 if number == 8 else 0})
    status, verdict, said = _watch(tmp_path, monkeypatch, clock, duration="60s", interval="1s")
    assert verdict["samples"] >= 12 and verdict["complete"] is True
    assert status == 3 and verdict["inconclusive"] == ["no_gap", "samples_taken", "coverage"], said


def _in_sample(number, seconds):
    """For ``_Clock(held=...)``: the machine is away for *seconds* in the middle of one sample."""
    return lambda request: seconds if request == (number - 1) * len(soak._ENDPOINTS) + 4 else 0


@pytest.mark.parametrize("number, away, duration, interval, windows, unmet", [
    (14, 50, "60s", "1s", True, ["no_gap", "samples_taken", "coverage"]),
    (21, 71 * 3600, "72h", "5m", True, ["no_gap", "samples_taken", "coverage"]),
    (61, 50, "60s", "1s", False, ["no_gap", "coverage"]),      # the steady clock stood still, the wall clock did not
])
def test_a_freeze_inside_the_last_sample_does_not_pass(tmp_path, monkeypatch, number, away, duration, interval, windows, unmet):
    clock = _Clock(windows=windows, sampling=0.4, held=_in_sample(number, away))
    status, verdict, said = _watch(tmp_path, monkeypatch, clock, duration=duration, interval=interval)
    assert verdict["samples"] == number and verdict["complete"] is True      # it was the last one
    assert status == 3 and verdict["inconclusive"] == unmet and verdict["failed"] == [], said


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("every", [1, 3])      # in every sample, so that a frozen one is the usual one, and in a third
def test_freezes_inside_samples_that_are_still_on_time_do_not_pass(tmp_path, monkeypatch, windows, every):
    clock = _Clock(windows=windows, sampling=2.0,
                   held=lambda request: 200 if request % (every * len(soak._ENDPOINTS)) == 4 else 0)
    status, verdict, said = _watch(tmp_path, monkeypatch, clock, duration="24h")
    assert verdict["samples"] == 289
    assert status == 3 and verdict["inconclusive"] == ["coverage"], said


def test_a_window_with_too_few_samples_does_not_pass_however_they_were_lost(tmp_path, monkeypatch):
    status, verdict, said = _watch(tmp_path, monkeypatch, _Clock(sampling=5.0), duration="5m", interval="1s")
    assert verdict["samples"] >= 12 and verdict["failed"] == []
    assert status == 3 and verdict["inconclusive"] == ["samples_taken"], said


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("interval, late", [(60, 70), (180, 0)])      # the next sample is late, or still on time
def test_a_freeze_in_a_sample_and_one_in_the_wait_after_it_are_each_counted_once(windows, interval, late):
    # A minute frozen in the second sample, then ten seconds away in the wait: seventy, not more or less.
    begun = [number * interval + (late if number > 1 else 0) for number in range(4)]
    start = soak.datetime(2026, 12, 24, tzinfo=soak.UTC)
    samples = [_sample(uptime=n, rss=1, db_total=1, at=(start + timedelta(seconds=n)).isoformat()) for n in begun]
    for number, (sample, start) in enumerate(zip(samples, begun, strict=True)):
        frozen, away = (60 if number == 1 else 0), (10 if number == 2 else 0)
        shift = 0 if windows or number < 2 else 70
        took = frozen if windows else 0
        sample["window"] = {"elapsed_seconds": start - shift + took, "took_seconds": took,
                            "asleep_seconds": 0 if windows else frozen, "away_seconds": away}
    assert soak.summarize(samples, interval=interval)["window"]["missed_seconds"] == 70


@pytest.mark.parametrize("held", [None, _in_sample(289, 280)])
def test_one_missed_sample_is_forgiven_and_an_hour_is_not(tmp_path, monkeypatch, held):
    clock = _Clock(None if held else lambda wait: 280 if wait == 5000 else 0, windows=bool(held), held=held)
    status, _, said = _watch(tmp_path, monkeypatch, clock, duration="24h")
    assert status == 0, said
    status, _, _ = _watch(tmp_path / "b", monkeypatch, _Clock(lambda wait: 3600 if wait == 5000 else 0), duration="24h")
    assert status == 3


def test_a_clock_that_is_set_back_does_not_hide_a_pause():
    samples = [_sample(uptime=n, rss=1, db_total=1, at=f"2026-12-24T0{n}:00:00+00:00") for n in (1, 2, 1, 2)]
    for sample, elapsed in zip(samples, (0, 3600, 7200, 10800), strict=True):
        sample["window"] = {"elapsed_seconds": elapsed, "took_seconds": 0, "away_seconds": 0}
    assert soak.summarize(samples, interval=60)["window"]["missed_seconds"] == 3 * 3540


def test_samples_that_do_not_say_when_they_were_taken_do_not_pass():
    samples = [_sample(uptime=n, rss=100, db_total=1, at="?") for n in range(20)]
    verdict = soak.evaluate(soak.summarize(samples, interval=60))
    assert verdict["inconclusive"] == ["no_gap", "samples_taken", "coverage"]


# --- the private hub never outlives the collector ---

def _alive(pid):
    psutil = pytest.importorskip("psutil")
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@contextmanager
def _collecting(tmp_path, command, *, env=None, wrap=None):
    """A collector as its own program, once its first sample is on disk; its folder, hub and guard."""
    begin = ["--start", "--duration", "1h", "--interval", "0.2", "--output-dir", str(tmp_path / "runs")]
    argv = [*_program(command), *begin]
    running = subprocess.Popen(wrap(argv) if wrap else argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    pids = []
    try:
        _until(lambda: any((tmp_path / "runs").glob("*/*-soak-samples.jsonl")), seconds=60)
        (run,) = _runs(tmp_path)
        pids = [int((run / name).read_text(encoding="ascii")) for name in ("hub-profiles/soak/hub.lock", "guard.pid")]
        yield running, run, *pids
    finally:
        running.kill()
        running.wait(timeout=30)
        for pid in filter(_alive, pids):      # only when the test failed
            os.kill(pid, signal.SIGTERM)


_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)      # on Windows both end a process without asking it


def test_a_collector_that_is_killed_takes_its_hub_with_it(tmp_path, fake_hub):
    with _collecting(tmp_path, fake_hub()) as (running, run, hub, guard):
        assert _alive(hub) and _alive(guard)
        os.kill(running.pid, _KILL)
        running.wait(timeout=30)
        _until(lambda: not _alive(hub) and not _alive(guard))
        assert not list(run.glob("*-soak-report.md"))
        # What it had measured is not lost, and is not taken for a whole window.
        assert soak.main(["--grade", str(next(run.glob("*-soak-samples.jsonl"))), "--fail-on-verdict"]) != 0
        report = next(run.glob("*-soak-report.md")).read_text(encoding="utf-8")
        assert "Partial window" in report
        # The file cannot know how the hub ended after its last sample, so the report does not say it.
        assert "the hub was still running at the last sample" in report and "until this run stopped it" not in report


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only the Linux kernel ends a process with its parent")
def test_the_hub_ends_when_its_guard_is_killed_with_the_collector(tmp_path, fake_hub):
    hub_alone = [fake_hub()[0], fake_hub()[2]]      # as on Linux, where no launcher stands in front of the hub
    with _collecting(tmp_path, hub_alone) as (running, _run, hub, guard):
        running.send_signal(signal.SIGSTOP)      # so that it cannot step in
        os.kill(guard, signal.SIGKILL)
        running.kill()
        _until(lambda: not _alive(hub))


@pytest.mark.skipif(os.name == "nt", reason="replays how a GitHub runner on Linux and macOS cancels a step")
def test_a_cancelled_job_leaves_a_report_and_no_hub(tmp_path, fake_hub):
    def as_a_step(argv):
        script = tmp_path / "step.sh"
        script.write_text("exec " + shlex.join(argv) + "\n", encoding="utf-8")
        return ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)]

    env = {**os.environ, "RUNNER_TRACKING_ID": "github_test"}
    with _collecting(tmp_path, fake_hub("stubborn"), env=env, wrap=as_a_step) as (running, run, hub, _guard):
        psutil = pytest.importorskip("psutil")
        assert psutil.Process(hub).environ()["RUNNER_TRACKING_ID"] == "github_test"
        running.send_signal(signal.SIGINT)
        _until(lambda: any(run.glob("*-soak-verdict.json")))
        assert _alive(hub)      # it does not listen to a polite request
        running.send_signal(signal.SIGTERM)      # the runner asks again, and the hub gets no more time
        assert running.wait(timeout=20) == 130
        _until(lambda: not _alive(hub))


def test_stop_ends_only_the_process_that_belongs_to_the_run_folder(tmp_path, fake_hub):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with _collecting(tmp_path, fake_hub()) as (running, run, hub, guard):
            other = tmp_path / "runs" / "older"      # its number was used again by someone else
            (other / "hub-profiles" / "soak").mkdir(parents=True)
            for name in ("guard.pid", "hub-profiles/soak/hub.lock"):
                (other / name).write_text(str(bystander.pid), encoding="ascii")
            assert soak.main(["--stop", str(other), str(tmp_path / "nowhere")]) == 0
            assert _alive(hub) and bystander.poll() is None
            assert soak.main(["--stop", str(run), str(other)]) == 0
            assert not _alive(guard) and bystander.poll() is None
            _until(lambda: not _alive(hub))
            running.wait(timeout=30)      # and the collector says that its hub was gone
            assert "server_alive" in next(run.glob("*-soak-verdict.json")).read_text(encoding="utf-8")
    finally:
        bystander.kill()
        bystander.wait()


# --- a report is not lost ---

def test_a_second_stop_signal_does_not_lose_the_report(tmp_path, monkeypatch):
    real, sent = soak.summarize, []

    def summarize(*args, **kwargs):      # the terminal that closes says it once more, while the report is made
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            if hasattr(signal, name):
                signal.raise_signal(getattr(signal, name))
                sent.append(name)
        return real(*args, **kwargs)

    def nap(wait):
        if wait == 2000:
            signal.raise_signal(signal.SIGTERM)
        return 0

    monkeypatch.setattr(soak, "summarize", summarize)
    before = signal.getsignal(signal.SIGTERM)
    status, verdict, _ = _watch(tmp_path, monkeypatch, _Clock(nap))
    assert status == 130 and len(sent) >= 3 and verdict["complete"] is False
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="nohup and SIGHUP are POSIX")
def test_a_run_under_nohup_outlives_its_terminal(tmp_path, monkeypatch):
    def nap(wait):
        if wait == 20:
            signal.raise_signal(signal.SIGHUP)
        return 0

    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        status, verdict, _ = _watch(tmp_path, monkeypatch, _Clock(nap), duration="60s", interval="2s")
    finally:
        signal.signal(signal.SIGHUP, before)
    assert (status, verdict["complete"]) == (0, True)


@pytest.mark.parametrize("torn", [False, True])
def test_a_samples_file_that_cannot_be_written_for_a_while_loses_nothing(tmp_path, monkeypatch, torn):
    real, calls = Path.open, []

    def held(self, mode="r", *args, **kwargs):
        if not (self.name.endswith("samples.jsonl") and mode[0] in "arwx" and mode != "r"):
            return real(self, mode, *args, **kwargs)
        calls.append(mode)
        if 15 <= len(calls) < 18:
            if torn:
                with real(self, "ab") as stream:
                    stream.write(b'{"at": "half a li')
            raise PermissionError(13, "another program holds the file")
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", held)
    status, verdict, said = _watch(tmp_path, monkeypatch, _Clock(), duration="2h")
    assert (status, verdict["samples"]) == (0, 25), said
    (path,) = (tmp_path / "out").glob("*-soak-samples.jsonl")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len({json.loads(line)["at"] for line in lines}) == len(lines) == 25
    assert "3 write(s) failed" in next((tmp_path / "out").glob("*-soak-report.md")).read_text(encoding="utf-8")


def test_samples_that_could_never_be_saved_are_still_graded(tmp_path, monkeypatch):
    real = Path.open

    def full(self, mode="r", *args, **kwargs):
        if self.name.endswith("samples.jsonl") and mode not in ("r", "rb"):
            raise OSError(28, "No space left on device")
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", full)
    status, verdict, _ = _watch(tmp_path, monkeypatch, _Clock(), duration="2h")
    assert (status, verdict["samples"]) == (0, 25)
    assert "25 sample(s) are only in this report" in next((tmp_path / "out").glob("*-soak-report.md")).read_text(encoding="utf-8")


def test_a_crash_and_a_report_that_cannot_be_written_do_not_look_like_a_failed_window(tmp_path, monkeypatch, capsys):
    out = ["--duration", "0.1", "--interval", "0.1", "--data-dir", str(tmp_path / "none"), "--fail-on-verdict",
           "--output-dir", str(tmp_path / "out")]
    with monkeypatch.context() as broken:
        broken.setattr(soak, "collect_sample", lambda *args, **kwargs: 1 / 0)
        assert soak.main(out) == 70
    assert "ZeroDivisionError" in capsys.readouterr().err
    monkeypatch.setattr(soak, "http_fetcher", lambda *args, **kwargs: _fetch_factory({}))
    write = Path.write_text

    def refused(self, *args, **kwargs):
        if self.name.endswith("report.md"):
            raise PermissionError(13, "no")
        return write(self, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "write_text", refused)
        assert soak.main(out) == 70
    (samples,) = (tmp_path / "out").glob("*-soak-samples.jsonl")
    said = capsys.readouterr()
    assert f"--grade {samples}" in said.err and "coverage" in said.out
    assert soak.main(["--grade", str(samples)]) == 0      # the way out that it names works
    assert list((tmp_path / "out").glob("*-soak-report.md"))
    for wrong in (["--duration", "soon"], ["--interval", "often"]):
        with pytest.raises(SystemExit) as refused_words:
            soak.main(wrong)
        assert refused_words.value.code == 2


def test_saved_samples_give_the_same_verdict_and_replace_nothing(tmp_path, monkeypatch):
    status, verdict, _ = _watch(tmp_path, monkeypatch, _Clock(), duration="2h")
    out = tmp_path / "out"
    (samples,) = out.glob("*-soak-samples.jsonl")
    before = {path.name: path.read_bytes() for path in out.iterdir()}
    # Neither the length, nor the interval, nor the kernel switches are asked for again.
    assert status == 0 and soak.main(["--grade", str(samples), "--duration", "1s", "--fail-on-verdict"]) == 0
    assert {name: (out / name).read_bytes() for name in before} == before
    (again,) = set(out.glob("*-soak-verdict.json")) - {out / name for name in before}
    again = json.loads(again.read_text(encoding="utf-8"))
    assert {**again, "generated_at": 0} == {**verdict, "generated_at": 0}
    assert again["requested_seconds"] == 7200 and "kernel_switches" in {row["id"] for row in again["checks"]}
    # A window that was cut off stays what it is, also when a line was torn.
    cut = tmp_path / "cut-soak-samples.jsonl"
    cut.write_bytes(b"".join(samples.read_bytes().splitlines(keepends=True)[:20])[:-5])
    assert soak.main(["--grade", str(cut), "--fail-on-verdict"]) == 3
    assert json.loads((tmp_path / "cut-soak-verdict.json").read_text(encoding="utf-8"))["inconclusive"] == ["window_complete"]


def test_the_report_says_how_long_the_window_was_and_when(tmp_path, monkeypatch):
    _watch(tmp_path, monkeypatch, _Clock())
    report = next((tmp_path / "out").glob("*-soak-report.md")).read_text(encoding="utf-8")
    samples = soak.load_samples(next((tmp_path / "out").glob("*-soak-samples.jsonl")))
    header = report.split("## Verdict")[0]
    assert "Requested: **3 days, 0:00:00**" in header
    assert f"first sample: `{samples[0]['at']}`" in header and f"last sample: `{samples[-1]['at']}`" in header


def test_this_machines_own_hub_is_never_asked_through_a_proxy(tmp_path, monkeypatch):
    asked = []

    class HubAndProxy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):      # a proxy is asked for a whole address, a server for a path
            asked.append(self.path)
            self.send_error(502 if "://" in self.path else 404)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), HubAndProxy) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        address = f"http://127.0.0.1:{proxy.server_address[1]}"
        for name in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(name, address)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(name, "")
        assert soak.main(["--base-url", address, "--duration", "0.1", "--interval", "0.1", "--admin-token", "mine",
                          "--data-dir", str(tmp_path / "none"), "--output-dir", str(tmp_path)]) == 0
        assert set(asked) == set(soak._ENDPOINTS.values())
        # A hub elsewhere is still reached the way this machine reaches everything else.
        asked.clear()
        assert soak.http_fetcher("http://hub.example")("/healthz")[0] == 502 and asked == ["http://hub.example/healthz"]
        proxy.shutdown()
