"""H293: reproduce a failed shard by file and seed, and keep the original failure when rerunning.

The runner is copied into a small repository of its own, with a handful of test files that fail in
known ways, and started as a person or the CI starts it. The last part takes the shell lines of
.github/workflows/ci.yml and runs them there.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RUNNER = "scripts/test_shard.py"
RECORDER = "tests/support/shard_recorder.py"
SEED = 293

# Draws from `random` and depends on the order of a set, so its message is the fingerprint of a seed.
DRAWS = """
import random
import pytest

IMPORTED = random.random()

@pytest.fixture
def made():
    return random.random()

def test_first():
    random.random()

def test_draw(made):
    order = "".join({"a", "b", "c", "d", "e", "f", "g", "h"})
    assert False, f"drew {random.random()} {made} {IMPORTED} {order}"
"""
LEAKS = """
import os

def test_leaves_a_mark():
    os.environ["SHARD_LEAK"] = "1"

def test_more():
    pass
"""
SUFFERS = """
import os

def test_finds_no_mark():
    assert "SHARD_LEAK" not in os.environ, "another file left its mark"
"""


def _repo(path: Path, files: dict[str, str]) -> Path:
    for name in (RUNNER, RECORDER):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, path / name)
    (path / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (path / "pytest.ini").write_text("[pytest]\naddopts = -q --timeout=30\n", encoding="utf-8")
    (path / ".gitignore").write_text("/logs/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    _commit(path)
    return path


def _commit(path: Path) -> None:
    for argv in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                  "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *argv], cwd=path, check=True, capture_output=True)


def _env() -> dict[str, str]:
    # What the machine running this suite sets for its own CI must not reach the small suite.
    return {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "GITHUB_", "SHARD_"))}


def _call(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, RUNNER, *args], cwd=repo, env=_env(), capture_output=True,
                          text=True, encoding="utf-8", timeout=120, check=False)


def _manifest(path: Path) -> dict:
    return json.loads((path / "manifest.json").read_text(encoding="utf-8"))


def _hashes(path: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir() if p.is_file()}


@pytest.fixture(scope="module")
def failed(tmp_path_factory):
    """One red run on an xdist worker: a seeded failure and a leak from one file into another."""
    repo = _repo(tmp_path_factory.mktemp("red"), {
        "tests/test_draws.py": DRAWS, "tests/test_leaks.py": LEAKS, "tests/test_suffers.py": SUFFERS,
        "tests/test_zz_after.py": "def test_fine():\n    pass\n"})
    out = repo / "logs" / "red"
    done = _call(repo, "run", "--shard", "1/1", "--seed", str(SEED), "--workers", "1", "--out", str(out),
                 "--", "--timeout=20", "--tb=short", "-k", "test_")
    return repo, out, done


def test_a_failed_shard_is_reproduced_by_file_and_seed_and_keeps_the_original_failure(failed, tmp_path):
    repo, out, done = failed
    assert done.returncode == 1, done.stdout + done.stderr
    record = _manifest(out)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True)
    assert (record["seed"], record["shard"], record["exit_code"]) == (SEED, {"index": 1, "total": 1}, 1)
    assert record["commit"] == head.stdout.strip()
    assert "--timeout=20" in record["argv"]
    drew = next(row for row in record["failures"] if row["nodeid"] == "tests/test_draws.py::test_draw")
    assert drew["file"] == "tests/test_draws.py" and drew["worker"] == "gw0"
    # The log alone is enough to run it again: seed, file and the command are printed.
    assert f"seed {SEED}" in done.stdout
    assert f"run --file tests/test_draws.py --seed {SEED}" in done.stdout

    before = _hashes(out)
    assert {"manifest.json", "junit.xml", "output.log", "files.txt"} <= set(before)
    again = _call(repo, "rerun", str(out / "manifest.json"), "--file", "tests/test_draws.py")
    assert again.returncode == 1 and "reproduced: 1 of 1 failed again with the same message" in again.stdout
    (row,) = _manifest(out / "rerun-1")["results"][0]["failures"]
    assert row["message"] == drew["message"]   # the same numbers and the same order of the set

    # By file and seed alone, without the record; another seed draws something else.
    for seed, same in ((SEED, True), (SEED + 1, False)):
        by_hand = tmp_path / str(seed)
        assert _call(repo, "run", "--file", "tests/test_draws.py", "--seed", str(seed), "--workers", "0",
                     "--out", str(by_hand)).returncode == 1
        assert (_manifest(by_hand)["failures"][0]["message"] == drew["message"]) is same

    # Fixed (or flaky): the rerun passes, and still neither hides nor replaces the first failure.
    test = repo / "tests" / "test_draws.py"
    try:
        test.write_text(DRAWS.replace("assert False", "assert True"), encoding="utf-8")
        passed = _call(repo, "rerun", str(out), "--file", "tests/test_draws.py")
    finally:
        test.write_text(DRAWS, encoding="utf-8")
    assert passed.returncode == 3
    assert "not reproduced; original failure kept" in passed.stdout
    assert drew["message"].splitlines()[0] in passed.stdout   # the first failure is shown beside it
    assert (out / "rerun-2" / "file" / "junit.xml").is_file()
    assert _hashes(out) == before


def test_the_default_rerun_replays_the_failing_worker_and_so_a_leak_between_two_files(failed):
    repo, out, _done = failed
    order = _manifest(out)["workers"]["gw0"]
    assert sorted(order) == ["tests/test_draws.py", "tests/test_leaks.py", "tests/test_suffers.py",
                             "tests/test_zz_after.py"]
    assert order.index("tests/test_leaks.py") < order.index("tests/test_suffers.py")
    alone = _call(repo, "rerun", str(out), "--file", "tests/test_suffers.py")
    assert alone.returncode == 3 and "not reproduced" in alone.stdout   # alone it passes: a leak
    whole = _call(repo, "rerun", str(out))
    assert whole.returncode == 1 and "reproduced: 2 of 2 failed again" in whole.stdout, whole.stdout
    assert "another file left its mark" in whole.stdout
    assert "pytest arguments not taken over: -k test_" in whole.stdout
    latest = max(out.glob("rerun-*"), key=lambda p: int(p.name.split("-")[1]))
    (result,) = _manifest(latest)["results"]
    last = max(order.index("tests/test_draws.py"), order.index("tests/test_suffers.py"))
    assert result["workers"] == {"main": order[:last + 1]} and "--timeout=20" in result["argv"]


def test_a_result_is_never_written_over(failed):
    repo, out, _done = failed
    before = _hashes(out)
    done = _call(repo, "run", "--file", "tests/test_zz_after.py", "--out", str(out))
    assert done.returncode == 2 and "never written over" in done.stderr
    assert _hashes(out) == before


@pytest.mark.parametrize(("change", "said"), [
    ({"files": ["tests/../../outside/test_x.py"]}, "'files'"),
    ({"files": ["-p", "evil"]}, "'files'"),
    ({"files": ["/etc/test_x.py"]}, "'files'"),
    ({"workers": {"../gw0": []}}, "'workers'"),
    ({"seed": 2**32}, "'seed'"),
    ({"seed": "1; true"}, "'seed'"),
    ({"kind": "rerun"}, "record of a rerun"),
    ({"format": 99}, "not a manifest"),
    ({"status": "running"}, "'workers'"),   # then the files beside it are read, by the same rules
])
def test_a_manifest_from_elsewhere_cannot_name_a_file_outside_the_tests(failed, tmp_path, change, said):
    repo, out, _done = failed
    (tmp_path / "order-gw0.txt").write_text("../outside/test_x.py\n", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({**_manifest(out), **change}), encoding="utf-8")
    done = _call(repo, "rerun", str(tmp_path / "manifest.json"))
    assert done.returncode == 2 and said in done.stderr, done.stderr
    assert not list(tmp_path.glob("rerun-*"))   # nothing was started


def test_arguments_in_a_manifest_that_could_load_code_are_not_taken_over(failed, tmp_path):
    repo, out, _done = failed
    asked = ["--timeout=20", "-p", "evil", "--rootdir=/", "-c", "evil.ini", "--tb=short"]
    (tmp_path / "manifest.json").write_text(json.dumps({**_manifest(out), "pytest_args": asked}), encoding="utf-8")
    done = _call(repo, "rerun", str(tmp_path), "--file", "tests/test_zz_after.py")
    assert "not taken over: -p evil --rootdir=/ -c evil.ini" in done.stdout
    argv = _manifest(tmp_path / "rerun-1")["results"][0]["argv"]
    assert argv[3:5] == ["--timeout=20", "--tb=short"] and "evil" not in argv


def test_a_run_with_both_kernel_switches_on_says_so_and_its_rerun_without_them_says_that(failed, tmp_path):
    """A red test of such a run passes without the switches: the record has to name them."""
    repo, _out, _done = failed
    bare = {key: value for key, value in _env().items() if not key.endswith(("_ACTION_KERNEL", "_UNIFIED_ACTION_API"))}
    on, record = {"JARVIS_ACTION_KERNEL": "1", "JARVIS_UNIFIED_ACTION_API": "1"}, tmp_path / "on"

    def call(env, *args):
        return subprocess.run([sys.executable, RUNNER, *args], cwd=repo, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=120, check=False)

    call({**bare, **on}, "run", "--file", "tests/test_draws.py", "--seed", str(SEED), "--workers", "0",
         "--out", str(record))
    assert {key: value for key, value in _manifest(record)["env"].items() if "ACTION" in key} == on
    without = call(bare, "rerun", str(record)).stdout
    for name in on:
        assert f"{name} was '1', here it is None" in without
    assert "here it is None" not in call({**bare, **on}, "rerun", str(record)).stdout


def _rerun_with(failed, tmp_path: Path, text: str) -> subprocess.CompletedProcess:
    """Run test_draws.py again from a copy of the red record, after the file was given another text."""
    repo, out, _done = failed
    record = shutil.copytree(out, tmp_path / "record", ignore=shutil.ignore_patterns("rerun-*"))
    test = repo / "tests" / "test_draws.py"
    try:
        test.write_text(text, encoding="utf-8")
        done = _call(repo, "rerun", str(record), "--file", "tests/test_draws.py")
    finally:
        test.write_text(DRAWS, encoding="utf-8")
    assert "drew 0." in done.stdout.split("THIS RERUN")[0]   # the first failure is shown in any case
    return done


@pytest.mark.parametrize(("text", "why"), [
    (DRAWS.replace("def test_draw(", "def test_renamed("), "not there"),
    (DRAWS.replace("def test_draw(", "@pytest.mark.skip\ndef test_draw("), "skipped"),
    (DRAWS.replace("    order =", "    pytest.skip('not on this machine')\n    order ="), "skipped"),
    (DRAWS.replace("def test_draw(", "@pytest.mark.xfail\ndef test_draw("), "expected to fail"),
    ("raise RuntimeError('cannot be imported')\n", "not there"),
])
def test_a_failed_test_that_did_not_run_again_is_not_called_not_reproduced(failed, tmp_path, text, why):
    done = _rerun_with(failed, tmp_path, text)
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 2 and last.startswith("cannot say: 1 of 1 did not run here (" + why), done.stdout


def test_a_rerun_by_a_python_without_pytest_says_that_nothing_was_tried(failed, tmp_path):
    # -S leaves site-packages out, and the child gets the same through a stand-in interpreter.
    repo, out, _done = failed
    record = shutil.copytree(out, tmp_path / "record", ignore=shutil.ignore_patterns("rerun-*"))
    code = ("import runpy, sys; sys.path[:] = [p for p in sys.path if 'site-packages' not in p]; "
            f"sys.argv = [{RUNNER!r}, 'rerun', {str(record)!r}, '--file', 'tests/test_draws.py']; "
            "import subprocess; real = subprocess.Popen; "
            "subprocess.Popen = lambda argv, *a, **k: real([argv[0], *(['-I', '-S'] if '-m' in argv else []), "
            "*argv[1:]], *a, **k); "
            f"runpy.run_path({RUNNER!r}, run_name='__main__')")
    done = subprocess.run([sys.executable, "-c", code], cwd=repo, env=_env(), capture_output=True, text=True,
                          encoding="utf-8", timeout=60, check=False)
    assert "No module named pytest" in done.stdout, done.stdout + done.stderr
    assert done.returncode == 2 and "cannot say: 1 of 1 did not run here" in done.stdout


def test_a_test_that_fails_for_another_reason_is_not_called_reproduced(failed, tmp_path):
    done = _rerun_with(failed, tmp_path, DRAWS.replace("    order =", "    import not_there\n    order ="))
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1 and last.startswith("failed again, but with another message: 1 of 1"), done.stdout


def test_addresses_and_temporary_directories_do_not_make_another_message():
    from scripts import test_shard as runner

    def way(when, message, root):
        return runner._way({"when": when, "message": message}, root)

    there = "at 0x7f01, /home/ci/repo/tests/x, /tmp/pytest-of-ci/pytest-3/popen-gw1/test_a0/f"
    here = "at 0x55aa, /srv/me/tests/x, /var/t/pytest-of-me/pytest-12/test_a0/f"
    assert way("call", there, "/home/ci/repo") == way("call", here, "/srv/me")
    assert way("call", there, "/home/ci/repo") != way("setup", here, "/srv/me")
    assert way("call", "drew 1", None) != way("call", "drew 2", None)
    assert way("call", "drew 1\nassert {'PID': 1}", None) == way("call", "drew 1\nassert {'PID': 2}", None)
    trace = "tests/x.py:{}: in <module>\nE   ModuleNotFoundError: No module named '{}'"
    assert way("collect", trace.format(1, "a"), None) == way("collect", trace.format(9, "a"), None)
    assert way("collect", trace.format(1, "a"), None) != way("collect", trace.format(1, "b"), None)


A, B = "tests/test_a.py::test_a", "tests/test_a.py::test_b"


@pytest.mark.parametrize(("expected", "failed_now", "outcomes", "exit_code", "status", "code", "said"), [
    ([A, B], {A: "m"}, {B: "passed"}, 1, "finished", 1, "of 2: 1 failed again with the same message, 1 passed"),
    ([A, B], {A: "m"}, {}, 134, "finished", 1, "1 failed again with the same message, 1 did not run"),
    ([A, B], {}, {A: "passed"}, 0, "finished", 2, "cannot say: 1 of 2 did not run here (not there; first " + B),
    ([A], {B: "x"}, {A: "passed"}, 1, "finished", 3, "not reproduced; original failure kept; failed now but not in the first run: 1"),
    ([A], {B: "x"}, {}, 1, "finished", 2, "cannot say: 1 of 1 did not run here"),
    ([A], {}, {A: "passed"}, 3, "finished", 2, "cannot say: pytest ended with exit 3"),
    ([A], {}, {A: "passed"}, 130, "interrupted", 130, "interrupted; 0 of 1 had failed again"),
    ([], {B: "x"}, {}, 1, "finished", 1, "1 failed now; the first run had recorded no failure there"),
    ([], {}, {}, 1, "finished", 2, "cannot say: pytest ended with exit 1"),
    ([], {}, {}, 0, "finished", 3, "nothing failed in what was run"),
])
def test_the_verdict_counts_only_what_ran(expected, failed_now, outcomes, exit_code, status, code, said):
    from scripts import test_shard as runner

    def rows(messages):
        return [{"nodeid": nodeid, "when": "call", "message": text} for nodeid, text in messages.items()]

    result = {"failures": rows(failed_now), "outcomes": outcomes, "exit_code": exit_code, "status": status}
    text, got = runner._verdict(ROOT, {}, rows(dict.fromkeys(expected, "m")), [result])
    assert got == code and said in text, text


def test_of_two_runs_started_at_once_with_one_result_directory_only_one_runs(failed, tmp_path):
    from scripts import test_shard as runner

    repo, _out, _done = failed
    for number in range(20):
        ready = threading.Barrier(4)

        def claim(ready=ready, asked=str(tmp_path / str(number))):
            ready.wait()
            try:
                return runner._new_result_dir(repo, asked, "files", 1)
            except runner.ShardError as exc:
                return str(exc)

        with ThreadPoolExecutor(4) as pool:
            got = [job.result() for job in [pool.submit(claim) for _ in range(4)]]
        assert sum(isinstance(one, Path) for one in got) == 1, got
        assert sum("never written over" in str(one) for one in got) == 3


@pytest.fixture(scope="module")
def crashing(tmp_path_factory):
    return _repo(tmp_path_factory.mktemp("crash"), {
        "tests/test_broken.py": "raise RuntimeError('cannot be imported')\n",
        "tests/test_dies.py": "import os\n\ndef test_ends_the_process():\n    os._exit(7)\n",
        "tests/test_waits.py": "import pathlib, time\n\ndef test_waits():\n"
                               "    pathlib.Path('logs/started').write_text('')\n    time.sleep(25)\n"})


def test_a_test_that_kills_its_process_is_recorded_and_reproduced(crashing):
    out = crashing / "logs" / "dies"
    done = _call(crashing, "run", "--file", "tests/test_dies.py", "--workers", "1", "--out", str(out))
    assert done.returncode == 1, done.stdout
    assert {row["nodeid"] for row in _manifest(out)["failures"]} == {"tests/test_dies.py::test_ends_the_process"}
    again = _call(crashing, "rerun", str(out))   # serial: here pytest itself dies, and reports nothing
    # It can have died of something else this time, so the verdict does not call it the same failure.
    assert again.returncode == 1 and "reproduced: 1 of 1 ended the test process again" in again.stdout, again.stdout
    assert "same message" not in again.stdout.splitlines()[-1]


def test_a_file_that_cannot_be_imported_is_recorded_and_reproduced(crashing):
    out = crashing / "logs" / "broken"
    done = _call(crashing, "run", "--file", "tests/test_broken.py", "--workers", "1", "--out", str(out))
    assert done.returncode not in (0, 5)
    (row,) = _manifest(out)["failures"]
    assert (row["file"], row["when"]) == ("tests/test_broken.py", "collect") and "cannot be imported" in row["message"]
    again = _call(crashing, "rerun", str(out))
    assert again.returncode == 1 and "reproduced: 1 of 1" in again.stdout, again.stdout


@pytest.mark.skipif(os.name == "nt", reason="Windows ends a process outright: there is no SIGTERM to handle")
def test_a_run_that_is_stopped_says_so_and_what_was_running(crashing):
    out = crashing / "logs" / "stopped"
    (crashing / "logs").mkdir(exist_ok=True)
    argv = [sys.executable, RUNNER, "run", "--file", "tests/test_waits.py", "--workers", "0", "--out", str(out)]
    with subprocess.Popen(argv, cwd=crashing, env=_env(), stdout=subprocess.DEVNULL) as child:
        until = time.monotonic() + 60
        while not (crashing / "logs" / "started").exists() and time.monotonic() < until:
            time.sleep(0.05)
        # Before the end, the record on disk is already there and is not a pass.
        early = _manifest(out)
        child.send_signal(signal.SIGTERM)
        assert child.wait(60) == 130
    assert (early["status"], early["exit_code"]) == ("running", None)
    record = _manifest(out)
    assert (record["status"], record["exit_code"]) == ("interrupted", 130)
    assert record["in_flight"] == {"main": "tests/test_waits.py::test_waits"}


def test_a_run_in_which_nothing_happens_is_stopped_and_names_the_test_it_hangs_in(tmp_path):
    repo = _repo(tmp_path / "repo", {"tests/test_stuck.py": "import time\n\ndef test_quick():\n    pass\n\n"
                                                            "def test_stuck():\n    time.sleep(600)\n"})
    out, started = repo / "logs" / "stuck", time.monotonic()
    done = _call(repo, "run", "--file", "tests/test_stuck.py", "--workers", "1", "--out", str(out),
                 "--stall-after", "4", "--", "--timeout=0")
    assert done.returncode == 130 and time.monotonic() - started < 60, done.stdout
    assert "stopped: no test started or ended for 4 s" in done.stdout
    assert "interrupted during tests/test_stuck.py::test_stuck [gw0]" in done.stdout
    record = _manifest(out)
    assert record["status"] == "interrupted" and record["in_flight"] == {"gw0": "tests/test_stuck.py::test_stuck"}


def test_the_limit_without_progress_is_above_every_limit_a_single_test_asks_for():
    from scripts import test_shard as runner

    # The tests that install a real service are skipped in the suite and run by their own workflow.
    asked = [int(number) for path in (ROOT / "tests").rglob("test_*.py")
             for text in [path.read_text(encoding="utf-8")] if "NERVA_SERVICE_NATIVE" not in text
             for number in re.findall(r"mark\.timeout\((\d+)", text)]
    assert asked and max(asked) < runner.STALLED_AFTER


@pytest.mark.skipif(os.name == "nt", reason="Windows ends a process outright: there is no SIGTERM to handle")
def test_a_second_signal_does_not_cut_off_the_writing_of_the_record(crashing):
    """GitHub sends the second one a moment after the first, while the record is being written."""
    logs, out = crashing / "logs", crashing / "logs" / "twice"
    logs.mkdir(exist_ok=True)
    for name in ("started", "writing"):
        (logs / name).unlink(missing_ok=True)
    slow = ("import pathlib, sys, time; sys.path.insert(0, '.'); from scripts import test_shard as r\n"
            "take = r._take_record\n"
            "def slowly(out):\n    pathlib.Path('logs/writing').write_text(''); time.sleep(2); return take(out)\n"
            "r._take_record = slowly\nr.ROOT = pathlib.Path('.').resolve()\nsys.exit(r.main(sys.argv[1:]))\n")
    argv = [sys.executable, "-c", slow, "run", "--file", "tests/test_waits.py", "--workers", "0", "--out", str(out)]
    with subprocess.Popen(argv, cwd=crashing, env=_env(), stdout=subprocess.DEVNULL) as child:
        for name, number in (("started", signal.SIGINT), ("writing", signal.SIGTERM)):
            until = time.monotonic() + 60
            while not (logs / name).exists() and time.monotonic() < until:
                time.sleep(0.02)
            child.send_signal(number)
        assert child.wait(60) == 130
    assert (_manifest(out)["status"], _manifest(out)["exit_code"]) == ("interrupted", 130)


def test_a_test_whose_worker_was_lost_is_a_failure_and_not_still_running(tmp_path):
    from scripts import test_shard as runner

    (tmp_path / "running-gw1.txt").write_text(A, encoding="utf-8")
    for when, flying in (("???", {}), ("died", {}), ("call", {"gw1": A})):   # after a failed call its teardown runs on
        (tmp_path / "failures.jsonl").write_text(json.dumps({"nodeid": A, "when": when}) + "\n", encoding="utf-8")
        assert runner._take_record(tmp_path)[2] == flying, when


def test_a_lost_process_is_not_called_the_same_failure():
    from scripts import test_shard as runner

    def verdict(first, now):
        rows = [[{"nodeid": nodeid, "when": when, "message": text} for nodeid, when, text in some] for some in (first, now)]
        return runner._verdict(ROOT, {}, rows[0], [{"failures": rows[1], "outcomes": {}, "exit_code": 1, "status": "finished"}])

    text, code = verdict([(A, "died", "")], [(A, "???", "")])
    assert code == 1 and "1 of 1 ended the test process again" in text and "same message" not in text
    text, code = verdict([(A, "died", ""), (B, "call", "m")], [(A, "died", ""), (B, "call", "m")])
    assert code == 1 and "1 failed again with the same message, 1 ended the test process again" in text


def test_a_rerun_that_cannot_start_never_says_that_the_failure_came_back(tmp_path, monkeypatch):
    from scripts import test_shard as runner

    with pytest.raises(runner.ShardError, match="cannot make"):
        runner._new_rerun_dir(tmp_path / "gone")
    nested = tmp_path / "manifest.json"
    nested.write_text("[" * 200_000, encoding="utf-8")
    assert runner.main(["rerun", str(nested)]) == 2

    def broken(*_args):
        raise RuntimeError("a fault of the runner itself")

    monkeypatch.setattr(runner, "load_manifest", broken)
    assert runner.main(["rerun", str(nested)]) == 2


# ---------------------------------------------------------------- the CI workflow

WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
JOBS = WORKFLOW["jobs"]
UBUNTU, WINDOWS, GROUPS = "test (ubuntu-latest)", "test (windows-latest)", "test-group"
TOTAL = len(JOBS[GROUPS]["strategy"]["matrix"]["group"])
FULL_MATRIX = ("github.event_name == 'push' || github.event_name == 'workflow_dispatch' || "
               "contains(github.event.pull_request.labels.*.name, 'ci-full')")
NOT_AN_OTHER_LABEL = "github.event.action != 'labeled' || github.event.label.name == 'ci-full'"


def _check_names(key: str) -> list[str]:
    """The names a job reports its checks under, as GitHub builds them."""
    job = JOBS[key]
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    ((axis, values),) = matrix.items() if matrix else ((None, [None]),)
    if axis is None:
        return [job.get("name", key)]
    template = job.get("name", f"{key} (${{{{ matrix.{axis} }}}})")
    return [template.replace(f"${{{{ matrix.{axis} }}}}", str(value)) for value in values]


def _job(check: str) -> dict:
    (key,) = [key for key in JOBS if check in _check_names(key)]
    return JOBS[key]


def _step(job: dict, part: str) -> dict:
    (step,) = [step for step in job["steps"] if part in str(step.get("run", "")) + str(step.get("uses", ""))]
    return step


def _plain(expression: str) -> str:
    return " ".join(str(expression).replace("${{", "").replace("}}", "").split())


def test_the_ubuntu_check_keeps_its_name_waits_for_every_group_and_is_never_skipped_by_a_red_one():
    ubuntu = _job(UBUNTU)
    assert ubuntu["needs"] == GROUPS and ubuntu["runs-on"] in ("ubuntu-latest", "${{ matrix.os }}")
    assert _plain(ubuntu["if"]) == f"!cancelled() && ({NOT_AN_OTHER_LABEL})"
    assert _plain(JOBS[GROUPS]["if"]) == NOT_AN_OTHER_LABEL
    # GitHub takes a skipped required check for a pass, and the newest check of a name counts. A run
    # started by another label skips this job, and must not report under the required name then: only
    # an unexpanded matrix keeps it from doing so.
    assert ubuntu.get("name") == "test (${{ matrix.os }})"
    merge = _step(ubuntu, "test_shard.py merge")
    assert merge["env"] == {"GROUPS_RESULT": "${{ needs.test-group.result }}"}
    assert "--needs" in merge["run"] and not merge.get("continue-on-error")
    names = [step.get("name") for step in ubuntu["steps"]]
    tail = ["Tracked backend test count matches this run", "Hermes area acceptance suites"]
    assert names[-2:] == tail and names[-3] == merge["name"]
    assert "--verify-test-count backend --test-result pytest-junit.xml" in ubuntu["steps"][-2]["run"]
    assert ubuntu["steps"][-1]["run"] == "python scripts/hermes_status.py verify --junit pytest-junit.xml"
    assert not any(step.get("continue-on-error") for job in (ubuntu, JOBS[GROUPS]) for step in job["steps"])


def test_the_groups_cover_the_whole_suite_and_always_leave_their_result():
    job = JOBS[GROUPS]
    groups = job["strategy"]["matrix"]["group"]
    assert job["strategy"]["fail-fast"] is False and job["runs-on"] == "ubuntu-latest"
    run = _step(job, "test_shard.py run")
    total = int(re.search(r"--shard \$\{\{ matrix\.group \}\}/(\d+)", run["run"])[1])
    assert groups == list(range(1, total + 1))
    # What the unsplit run used: the runner itself adds the rest of the old command line.
    assert run["run"].split(" -- ")[1].split() == ["--timeout=90", "-q", "--tb=short"]
    assert run["env"] == {"JARVIS_TESTING": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    assert _step(job, "ruff check")["if"] == "matrix.group == 1"
    upload = _step(job, "actions/upload-artifact@")
    assert upload["if"] == "always()" and job["steps"][-1] is upload
    # A second attempt must not take the name of the first, or its result could not be fetched.
    assert upload["with"]["name"] == "test-group-${{ matrix.group }}-attempt-${{ github.run_attempt }}"
    # A step that runs out of time ends alone; the upload still has the rest of the job's time.
    assert run["timeout-minutes"] <= job["timeout-minutes"] - 5
    download = _step(_job(UBUNTU), "actions/download-artifact@")
    assert download["with"]["pattern"] == "test-group-*"


def test_the_windows_lane_is_one_unsplit_job_that_waits_for_nobody():
    windows = _job(WINDOWS)
    assert "needs" not in windows and windows["timeout-minutes"] == 240
    assert _plain(windows["if"]) == f"({NOT_AN_OTHER_LABEL}) && ({FULL_MATRIX})"
    assert "python -m pytest tests/ -n auto --dist loadfile --timeout=90 -q --tb=short" in _step(windows, "pytest")["run"]
    assert _step(windows, "ruff check")


def test_the_test_jobs_hold_no_secret_no_write_right_and_only_pinned_actions():
    assert WORKFLOW["permissions"] == {"contents": "read"}
    for job in (_job(UBUNTU), _job(WINDOWS), JOBS[GROUPS]):
        assert "permissions" not in job and "secrets." not in json.dumps(job)
        for step in job["steps"]:
            assert "uses" not in step or re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", step["uses"])


@pytest.fixture(scope="module")
def ci_run(tmp_path_factory):
    """The workflow's own shell lines, run on a small repository: every group, then one plain run."""
    if os.name == "nt":
        pytest.skip("the split lane runs on ubuntu only and its steps are bash")
    repo = _repo(tmp_path_factory.mktemp("ci"), {
        f"tests/{name}.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n"
        for name in ("test_a", "test_b", "test_c", "test_d", "deep/test_e")} | {
        "tests/test_whole_file_skipped.py": "import pytest\npytest.skip('not here', allow_module_level=True)\n"})
    temp = tmp_path_factory.mktemp("runner-temp")
    line = _step(JOBS[GROUPS], "test_shard.py run")["run"]
    for group in JOBS[GROUPS]["strategy"]["matrix"]["group"]:
        done = _bash(repo, temp, line.replace("${{ matrix.group }}", str(group)))
        assert done.returncode == 0, done.stdout + done.stderr
        upload = _step(JOBS[GROUPS], "upload-artifact")["with"]["path"].replace("${{ runner.temp }}", str(temp))
        there = _step(_job(UBUNTU), "download-artifact")["with"]["path"].replace("${{ runner.temp }}", str(temp))
        shutil.move(upload, Path(there) / _artifact(group))   # upload, then download by pattern
    return repo, temp, Path(there)


def _artifact(group: int, attempt: int = 1) -> str:
    name = _step(JOBS[GROUPS], "upload-artifact")["with"]["name"]
    return name.replace("${{ matrix.group }}", str(group)).replace("${{ github.run_attempt }}", str(attempt))


def _step_process(temp: Path, line: str, **env: str) -> tuple[list[str], dict[str, str]]:
    """The process GitHub starts for a step: the line goes in a file, and bash reads that.

    With `bash -c` a single command would replace the shell by itself, which hides whether the
    line does so.
    """
    assert "${{" not in line, line
    script = temp / "step.sh"
    script.write_text(line + "\n", encoding="utf-8")
    # A run id is larger than a seed may be, as on GitHub today.
    env = {**_env(), "RUNNER_TEMP": str(temp), "GITHUB_RUN_ID": "47723352071", "GITHUB_RUN_ATTEMPT": "1",
           "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
           "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}", **env}
    return ["bash", "-e", str(script)], env


def _bash(repo: Path, temp: Path, line: str, **env: str) -> subprocess.CompletedProcess:
    argv, env = _step_process(temp, line, **env)
    return subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8",
                          timeout=120, check=False)


def _says(path: Path, text: str) -> bool:
    try:
        return text in path.read_text(encoding="utf-8")
    except FileNotFoundError:   # it goes away between two tests
        return False


@pytest.mark.skipif(os.name == "nt", reason="the split lane runs on ubuntu only and its steps are bash")
@pytest.mark.parametrize("ending", ["over its time", "killed outright"])
def test_a_group_that_is_cut_off_keeps_the_failures_it_had_seen(tmp_path, ending):
    repo = _repo(tmp_path / "repo", {"tests/test_hang.py": """
import os, random, time

def test_early_red():
    assert False, f"early failure, drew {random.random()}"

def test_hangs():
    if "GITHUB_RUN_ID" in os.environ:
        time.sleep(25)
"""})
    line = _step(JOBS[GROUPS], "test_shard.py run")["run"].replace("${{ matrix.group }}" + f"/{TOTAL}", "1/1")
    argv, env = _step_process(tmp_path, line)
    out = tmp_path / "test-group"
    with subprocess.Popen(argv, cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True) as step:
        try:
            until = time.monotonic() + 60
            while time.monotonic() < until and not (
                    (out / "failures.jsonl").exists() and _says(out / "running-gw0.txt", "hangs")):
                time.sleep(0.02)
            if ending == "over its time":   # as GitHub does it: to the step's own process alone
                step.send_signal(signal.SIGINT)
                time.sleep(0.1)
                step.send_signal(signal.SIGTERM)
                assert step.wait(9) == 130   # it gives a step 10 s
        finally:
            os.killpg(step.pid, signal.SIGKILL)
    before = _hashes(out)
    assert _manifest(out)["status"] == ("running" if ending == "killed outright" else "interrupted")

    whole = _call(repo, "rerun", str(out))
    assert whole.returncode == 1 and "reproduced: 1 of 1 failed again with the same message" in whole.stdout
    assert "the first run is not complete" in whole.stdout
    assert "while running tests/test_hang.py::test_hangs [gw0]" in whole.stdout
    if ending == "killed outright":
        test = repo / "tests" / "test_hang.py"
        test.write_text(test.read_text(encoding="utf-8").replace("assert False", "assert True"), encoding="utf-8")
        passed = _call(repo, "rerun", str(out), "--worker", "gw0")
        assert passed.returncode == 3 and "not reproduced; original failure kept" in passed.stdout, passed.stdout
        assert "early failure, drew 0." in passed.stdout
    joined = _call(repo, "merge", str(out), "--junit", str(tmp_path / "junit.xml"))
    assert joined.returncode == 1 and "tests/test_hang.py::test_early_red [gw0]" in joined.stdout, joined.stdout
    assert _hashes(out) == before


def _merge(ci_run, result: str = "success") -> subprocess.CompletedProcess:
    repo, temp, _there = ci_run
    return _bash(repo, temp, _step(_job(UBUNTU), "test_shard.py merge")["run"], GROUPS_RESULT=result)


def test_the_groups_together_give_the_junit_file_of_one_whole_run(ci_run):
    from scripts import hermes_status, status_sync

    repo, _temp, there = ci_run
    records = [_manifest(path) for path in sorted(there.iterdir())]
    files = [name for record in records for name in record["files"]]
    assert sorted(files) == sorted(p.relative_to(repo).as_posix() for p in (repo / "tests").rglob("test_*.py"))
    # One of them got no file; it passes empty instead of running the whole suite.
    assert len(files) == len(set(files)) == 6 and len(records) == TOTAL and [] in [record["files"] for record in records]
    assert {record["seed"] for record in records} == {47723352071 % 2**32}
    done = _merge(ci_run)
    assert done.returncode == 0, done.stdout + done.stderr
    whole = repo / "logs" / "whole"
    assert _call(repo, "run", "--seed", "1", "--workers", "2", "--out", str(whole)).returncode == 0
    merged, single = (path.read_text(encoding="utf-8") for path in (repo / "pytest-junit.xml", whole / "junit.xml"))
    assert status_sync.parse_junit_test_count(merged) == status_sync.parse_junit_test_count(single) >= 10
    assert sorted(hermes_status.read_junit(merged)) == sorted(hermes_status.read_junit(single))


@pytest.mark.parametrize("result", ["failure", "skipped"])
def test_the_check_is_red_when_the_groups_did_not_all_succeed(ci_run, result):
    done = _merge(ci_run, result)
    assert done.returncode == 1 and "not 'success'" in done.stdout


def _edit(path: Path, **change) -> None:
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")


@pytest.mark.parametrize(("spoil", "said"), [
    (lambda there, repo: shutil.rmtree(there / _artifact(2)), f"shard 2 of {TOTAL} is missing"),
    (lambda there, repo: shutil.rmtree(there), "cannot read"),
    (lambda there, repo: (there / _artifact(3) / "manifest.json").unlink(), f"shard 3 of {TOTAL} is missing"),
    (lambda there, repo: (there / _artifact(1) / "junit.xml").unlink(), "no readable junit.xml"),
    (lambda there, repo: _edit(there / _artifact(1) / "manifest.json", exit_code=1), "exit code 1"),
    (lambda there, repo: _edit(there / _artifact(1) / "manifest.json", exit_code=None), "exit code None"),
    (lambda there, repo: _edit(there / _artifact(1) / "manifest.json", commit="0" * 40), "commits differ"),
    (lambda there, repo: shutil.copytree(there / _artifact(1), there / _artifact(9)), "there 2 times"),
    (lambda there, repo: (repo / "tests" / "test_new.py").write_text(""), "ran in no shard, first tests/test_new.py"),
    (lambda there, repo: (repo / "tests" / "test_a.py").unlink(), "not in this checkout, first tests/test_a.py"),
])
def test_a_missing_failed_or_foreign_group_result_is_never_green(ci_run, tmp_path, spoil, said):
    repo, _temp, there = ci_run
    copy = shutil.copytree(repo, tmp_path / "repo")
    results = shutil.copytree(there, tmp_path / there.name)
    spoil(results, copy)
    done = _merge((copy, tmp_path, results))
    assert done.returncode == 1 and said in done.stdout, done.stdout + done.stderr


def test_a_red_group_still_gives_the_merged_file_for_the_steps_that_read_it(ci_run, tmp_path):
    repo, _temp, there = ci_run
    copy = shutil.copytree(repo, tmp_path / "repo")
    results = shutil.copytree(there, tmp_path / there.name)
    _edit(results / _artifact(1) / "manifest.json", exit_code=1)
    (copy / "pytest-junit.xml").unlink(missing_ok=True)
    assert _merge((copy, tmp_path, results)).returncode == 1
    assert "testcase" in (copy / "pytest-junit.xml").read_text(encoding="utf-8")


@pytest.mark.parametrize(("newest", "code"), [(0, 0), (1, 1)])
def test_of_a_group_that_was_run_again_the_newest_attempt_counts_and_the_first_failure_is_shown(
        ci_run, tmp_path, newest, code):
    repo, _temp, there = ci_run
    results = shutil.copytree(there, tmp_path / there.name)
    second = shutil.copytree(results / _artifact(2), results / _artifact(2, attempt=2))
    _edit(second / "manifest.json", attempt=2, exit_code=newest)
    _edit(results / _artifact(2) / "manifest.json", exit_code=1 - newest, failures=[
        {"nodeid": "tests/test_a.py::test_one", "file": "tests/test_a.py", "when": "call", "worker": "gw0",
         "message": "only the first time"}])
    done = _merge((repo, tmp_path, results))
    assert done.returncode == code, done.stdout + done.stderr
    assert "only the first time" in done.stdout and "superseded by a later attempt" in done.stdout


# ---------------------------------------------------------------- this repository


def test_every_test_file_of_this_repository_is_in_exactly_one_of_three_shards():
    from scripts import test_shard as runner

    files = runner.test_files(ROOT)
    assert "tests/test_h293_shard_rerun.py" in files and "tests/chaos/test_fault_injection.py" in files
    assert all(runner.FILE_RE.fullmatch(name) for name in files)   # a rerun can name each of them
    # Written out by hand, so that a change of the rule cannot move files between shards unseen.
    by_hand = [int(hashlib.sha256(name.encode()).hexdigest(), 16) % 3 + 1 for name in files]
    assert [runner.shard_of(name, 3) for name in files] == by_hand
    assert min(by_hand.count(shard) for shard in (1, 2, 3)) > len(files) / 4


def test_an_ordinary_run_is_not_seeded_and_does_not_load_the_recorder(request):
    asked = [str(arg) for arg in request.config.invocation_params.args]
    if any("shard_recorder" in arg for arg in asked):
        assert request.config.getoption("--shard-record")   # this very suite, started by the runner
    else:
        assert not request.config.pluginmanager.has_plugin("nerva-shard-recorder")
