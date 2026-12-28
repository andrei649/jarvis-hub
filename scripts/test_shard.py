#!/usr/bin/env python3
"""Run a fixed part of the test suite, and run a failed part again by file and seed.

  run --shard 2/3 [--seed N] [--out DIR] [-- pytest args]
        run the test files that belong to shard 2 of 3 (sha256 of the path, so a file stays in
        its shard when others come and go) and keep the result in DIR
  run --file tests/test_x.py --seed N
        run named files with a seed read off a log, when the result directory is not at hand
  rerun DIR/manifest.json [--worker gw1 | --file tests/test_x.py]
        run again what the failing worker ran, in its order, up to the file that failed, in one
        process with the same seed; --file runs that file alone. A run that was killed left its
        record in pieces beside the manifest; they are read too
  merge DIR... --junit OUT
        join the results of all shards into one JUnit file; fails unless every shard is there,
        passed, and together they ran each test file of this checkout exactly once. Of a shard
        that CI ran again the newest attempt counts, and the failures of the earlier are listed

The seed drives `random` (reset for every test) and PYTHONHASHSEED (the order of sets, also of one
written in a file, whether Python compiles that file now or reads its bytecode). A result
directory holds manifest.json, junit.xml, output.log and files.txt. It is written once: a rerun
goes to rerun-1, rerun-2, ... beside them and never touches the first failure. A rerun never exits
0: 1 = it failed again (or, where the first run had recorded no failure, something failed now),
3 = it ran and passed, and the first failure still stands, 2 = it was not tried here, because it is
gone or skipped or pytest could not run, 130 = the rerun was stopped.

A run in which no test starts or ends for --stall-after seconds is stopped as a stop signal stops
it: exit 130, with the failures seen until then and the test each worker was in.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import signal
import subprocess  # nosec B404  # fixed argv lists only, never a shell
import sys
import threading
import time
import traceback
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMAT = 1
MAX_SEED = 2**32 - 1   # the range of PYTHONHASHSEED
MAX_MANIFEST = 64 * 1024 * 1024
EXIT_AGAIN, EXIT_USAGE, EXIT_NOT_REPRODUCED, EXIT_STOPPED = 1, 2, 3, 130
STOP_PATIENCE = 4   # seconds; GitHub kills a step 10 s after the first signal
# Seconds without a test that starts or ends, after which a run is taken for stuck and stopped. pytest-xdist can
# wait for ever after a worker is lost. Above the longest limit a single test of this suite asks for.
STALLED_AFTER = 660
STOPPED_RE = re.compile(r"by a signal|no test started or ended for [\d.]+ s")
LOST = ("died", "???")   # how a test ends whose process is gone; the second is xdist's word for it

# What pytest's own norecursedirs leaves out, so a shard sees the files a plain run would.
SKIPPED_DIRS = {"build", "dist", "node_modules", "venv", "__pycache__"}
FILE_RE = re.compile(r"tests/(?:[\w\-][\w.\-]*/)*test_[\w.\-]*\.py")
WORKER_RE = re.compile(r"main|gw\d+")
# A manifest can come from anywhere, so a rerun takes over only arguments that cannot point
# pytest at another file, plugin or configuration.
REPLAYED_ARGS = re.compile(r"-q|-v+|-x|--tb=[a-z]+|--timeout=\d+|--timeout-method=[a-z]+")
RECORDED_ENV = ("CI", "GITHUB_ACTIONS", "JARVIS_TESTING", "PYTHONUTF8", "PYTHONIOENCODING",
                "PYTEST_ADDOPTS", "TZ", "JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API")
OUTER_PYTEST_ENV = ("PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_XDIST_WORKER_COUNT",
                    "PYTEST_XDIST_TESTRUNUID")
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
EMPTY_JUNIT = ('<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite '
               'name="pytest" errors="0" failures="0" skipped="0" tests="0" time="0" />'
               "</testsuites>")


class ShardError(Exception):
    """A request that cannot be carried out; the message is for the person who made it."""


# ---------------------------------------------------------------- files and shards


def test_files(root: Path) -> list[str]:
    """Every test file of the checkout, as sorted POSIX paths from its root."""
    found = []
    for path in (root / "tests").rglob("test_*.py"):
        name = path.relative_to(root)
        if path.is_file() and not any(part in SKIPPED_DIRS or part.startswith(".")
                                      for part in name.parts[:-1]):
            found.append(name.as_posix())
    return sorted(found)


def shard_of(name: str, total: int) -> int:
    return int(hashlib.sha256(name.encode("utf-8")).hexdigest(), 16) % total + 1


def parse_shard(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,4})/(\d{1,4})", text)
    if not match or not 1 <= int(match[1]) <= int(match[2]):
        raise argparse.ArgumentTypeError(f"{text!r} is not a shard like 2/3")
    return int(match[1]), int(match[2])


def parse_seed(text: str) -> int:
    if not re.fullmatch(r"\d{1,10}", text) or int(text) > MAX_SEED:
        raise argparse.ArgumentTypeError(f"{text!r} is not a seed from 0 to {MAX_SEED}")
    return int(text)


def named_file(root: Path, text: str) -> str:
    name = text.replace("\\", "/").removeprefix("./")
    if not FILE_RE.fullmatch(name):
        raise ShardError(f"{text!r} is not a test file of this repository (tests/.../test_*.py)")
    if not (root / name).is_file():
        raise ShardError(f"{name} is not in this checkout")
    return name


def commit_of(root: Path) -> str | None:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,  # nosec B603 B607
                              text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", sha) else None


# ---------------------------------------------------------------- one pytest run


def _write_json(path: Path, value: dict) -> None:
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8", newline="\n")
    os.replace(part, path)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _copy_new(source, sink) -> None:
    while chunk := source.read(1 << 16):
        sink.write(chunk)
    sink.flush()


def _on_stop_signals(handler) -> dict:
    """Set `handler` for each stop signal; returns what was there (nothing outside the main thread)."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    return {number: signal.signal(number, handler) for number in STOP_SIGNALS}


def _raise_interrupt(_signum, _frame):
    # Once is enough: GitHub sends a second signal while the first is still being dealt with.
    _on_stop_signals(signal.SIG_IGN)
    raise KeyboardInterrupt


@contextmanager
def _until_written():
    """Around a run and the writing of its record: once the run has ended, a stop signal waits for the record."""
    before = _on_stop_signals(_raise_interrupt)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _signs_of_life(out: Path) -> set:
    """Changes whenever a test starts or ends (the recorder's files) or anything is printed."""
    signs = set()
    with os.scandir(out) as entries:
        for entry in entries:
            with suppress(OSError):   # it can be gone by now, which is a sign of life too
                stat = entry.stat()
                signs.add((entry.name, stat.st_size, stat.st_mtime_ns))
    return signs


def _follow(argv: list[str], root: Path, env: dict[str, str], out: Path, stall_after: float) -> tuple[int, str]:
    """Run argv, keep all it prints in output.log and show it as it comes: (exit code, why it was
    stopped, empty for a run that ended by itself).

    The child writes to the file itself. With a pipe, a process that a test left behind would
    hold the other end open and this runner would wait for it.
    """
    log = out / "output.log"
    sink = getattr(sys.stdout, "buffer", None)
    # CI ends a step that is over its time with a signal; the record should still say how far it
    # got. The signal goes to the step's own process only, hence the `exec` in ci.yml.
    _on_stop_signals(_raise_interrupt)
    stopped = ""
    with log.open("wb") as kept, log.open("rb") as shown:
        child = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,  # nosec B603
                                 stdout=kept, stderr=subprocess.STDOUT)
        try:
            signs, seen, looked = None, time.monotonic(), 0.0
            while child.poll() is None:
                if sink:
                    _copy_new(shown, sink)
                if (now := time.monotonic()) - looked >= 1:
                    looked = now
                    if (latest := _signs_of_life(out)) != signs:
                        signs, seen = latest, now
                    elif now - seen >= stall_after:
                        stopped = f"no test started or ended for {stall_after:g} s"
                        break
                time.sleep(0.05)
        except KeyboardInterrupt:
            stopped = "by a signal"
        if stopped:
            _on_stop_signals(signal.SIG_IGN)
            child.terminate()
            try:
                child.wait(STOP_PATIENCE)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        _on_stop_signals(signal.SIG_IGN)   # the record comes next, and `_until_written` puts them back
        if sink:
            _copy_new(shown, sink)
    code = child.returncode
    return (EXIT_STOPPED if stopped else 128 - code if code < 0 else code), stopped


def _read_text(path: Path) -> str:
    if path.stat().st_size > MAX_MANIFEST:
        raise ShardError(f"{path} is too large for a record of this script")
    return path.read_text(encoding="utf-8", errors="replace")


def _read_lines(path: Path) -> list[str]:
    """The finished lines; a process that was killed can leave half of one at the end."""
    return _read_text(path).split("\n")[:-1]


def _read_rows(path: Path) -> list[dict]:
    rows = []
    for line in _read_lines(path) if path.is_file() else []:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _take_record(out: Path) -> tuple[dict[str, list[str]], list[dict], dict[str, str]]:
    """What the recorder plugin left in `out`: files per worker, failures, tests in flight."""
    workers = {path.stem.removeprefix("order-"): _read_lines(path)
               for path in sorted(out.glob("order-*.txt"), key=lambda p: (len(p.name), p.name))}
    failures = _read_rows(out / "failures.jsonl")
    # A test whose worker xdist has already given up is a failure, not something still running.
    lost = {row.get("nodeid") for row in failures if row.get("when") in LOST}
    in_flight = {path.stem.removeprefix("running-"): nodeid
                 for path in sorted(out.glob("running-*.txt"))
                 if (nodeid := _read_text(path)) and nodeid not in lost}
    return workers, failures, in_flight


def execute(root: Path, out: Path, files: list[str], *, seed: int, workers: str,
            pytest_args: list[str], only: list[str] | None = None, expect: list[str] | None = None,
            stall_after: float = STALLED_AFTER) -> dict:
    """Run pytest over `files` (collect them all, run just `only` when given) and say what happened.

    `outcomes` holds how each of the tests in `expect` ended; one that is not in it did not run.
    """
    (out / "files.txt").write_text("".join(f"{name}\n" for name in files), encoding="utf-8", newline="\n")
    argv = [sys.executable, "-m", "pytest", *pytest_args,
            "-p", "tests.support.shard_recorder", f"--shard-seed={seed}", f"--shard-record={out}"]
    if only is not None:
        _write_json(out / "only.json", {"files": only, "expect": expect or []})
        argv.append(f"--shard-only={out / 'only.json'}")
    # After the caller's arguments, so that these win. The list goes in a file: 600 paths are more
    # than a Windows command line holds.
    argv += ["-n", workers, "--dist", "loadfile", f"--junitxml={out / 'junit.xml'}",
             f"@{out / 'files.txt'}"]
    env = {key: value for key, value in os.environ.items() if key not in OUTER_PYTEST_ENV}
    env["PYTHONHASHSEED"] = str(seed)
    code, stopped = _follow(argv, root, env, out, stall_after)
    ran, failures, in_flight = _take_record(out)
    outcomes = {row["nodeid"]: row["outcome"] for row in _read_rows(out / "outcomes.jsonl")}
    known = {row.get("nodeid") for row in failures}
    if not stopped:
        # A test that ends its whole process (os._exit, a crash, the timeout) reports nothing.
        failures += [{"nodeid": nodeid, "file": nodeid.split("::", 1)[0], "when": "died", "worker": worker,
                      "message": "the test process ended while this test was running"}
                     for worker, nodeid in in_flight.items() if nodeid not in known]
    if code == 0 and failures:
        code = 1
    return {"argv": argv, "exit_code": code, "status": "interrupted" if stopped else "finished",
            "stopped": stopped, "workers": ran, "failures": failures, "in_flight": in_flight, "outcomes": outcomes,
            "finished_at": _now()}


def _drop_scratch(out: Path) -> None:
    """The recorder's own files; the manifest holds them by now."""
    for pattern in ("order-*.txt", "running-*.txt", "failures.jsonl", "outcomes.jsonl"):
        for path in out.glob(pattern):
            path.unlink(missing_ok=True)


# ---------------------------------------------------------------- run


def _first_line(text: object) -> str:
    return (str(text).strip().splitlines() or [""])[0][:300]


def _show(path: Path) -> str:
    return shlex.quote(str(path))


def _refuse_paths(root: Path, pytest_args: list[str]) -> None:
    for arg in pytest_args:
        if arg.startswith("@") or (not arg.startswith("-") and (root / arg.split("::", 1)[0]).exists()):
            raise ShardError(f"{arg}: name test files with --file, so that they are recorded")


def _new_result_dir(root: Path, asked: str | None, label: str, seed: int) -> Path:
    if asked is None:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        out = root / "logs" / "test-shards" / f"{stamp}-{label}-{seed}"
    else:
        out = Path(asked).absolute()
    try:
        out.mkdir(parents=True, exist_ok=True)
        taken = any(out.iterdir())
        if not taken:
            (out / "manifest.json").open("x").close()   # of two runs at once, one gets it
    except FileExistsError:
        taken = True
    except OSError as exc:
        raise ShardError(f"cannot make {out}: {exc.strerror or exc}") from None
    if taken:
        raise ShardError(f"{out} already holds something; a result is never written over")
    return out


def _ci_attempt() -> int | None:
    """Which try of the same CI run this is; "Re-run failed jobs" raises it."""
    text = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    return int(text) if re.fullmatch(r"[1-9]\d{0,5}", text) else None


def _report_run(manifest: dict, out: Path, label: str) -> None:
    seed, failures = manifest["seed"], manifest["failures"]
    print(f"\n{label}, seed {seed}: exit {manifest['exit_code']}, {len(manifest['files'])} files. "
          f"Result kept in {out}")
    for row in failures:
        print(f"  {row['nodeid']} [{row['worker']}] {_first_line(row['message'])}")
    if manifest["status"] == "interrupted":
        print(f"  stopped: {manifest['stopped']}")
        for worker, nodeid in manifest["in_flight"].items():
            print(f"  interrupted during {nodeid} [{worker}]")
    if manifest["exit_code"] == 0:
        return
    record = _show(out / "manifest.json")
    print(f"Run again what the failing worker ran:  python scripts/test_shard.py rerun {record}")
    for name in sorted({row["file"] for row in failures} & set(manifest["files"]))[:5]:
        print(f"Run {name} alone:  python scripts/test_shard.py rerun {record} --file {name}")
        print(f"  the same without this record:  python scripts/test_shard.py run --file {name} --seed {seed}")


def cmd_run(root: Path, args: argparse.Namespace, pytest_args: list[str]) -> int:
    _refuse_paths(root, pytest_args)
    if args.file:
        files, shard, label = list(dict.fromkeys(named_file(root, f) for f in args.file)), None, "files"
    else:
        index, total = args.shard or (1, 1)
        files = [name for name in test_files(root) if shard_of(name, total) == index]
        shard, label = {"index": index, "total": total}, f"shard {index} of {total}"
    seed = secrets.randbelow(MAX_SEED + 1) if args.seed is None else args.seed
    out = _new_result_dir(root, args.out, label.replace(" ", "-"), seed)
    manifest = {
        "format": FORMAT, "kind": "run", "shard": shard, "seed": seed, "commit": commit_of(root),
        "attempt": _ci_attempt(), "root": str(root),
        "python": platform.python_version(), "platform": platform.platform(),
        "env": {key: os.environ[key] for key in RECORDED_ENV if key in os.environ},
        "pytest_args": pytest_args, "files": files, "started_at": _now(), "status": "running",
        "exit_code": None, "workers": {}, "failures": [], "in_flight": {},
    }
    # Written before the first test: of a run that is killed outright this stays, and load_manifest
    # reads the rest from the recorder's own files.
    _write_json(out / "manifest.json", manifest)
    print(f"{label}, seed {seed}: {len(files)} test files, result in {out}", flush=True)
    if files:
        with _until_written():
            done = execute(root, out, files, seed=seed, workers=args.workers, pytest_args=pytest_args,
                           stall_after=args.stall_after)
            manifest.update({key: value for key, value in done.items() if key != "outcomes"})
            _write_json(out / "manifest.json", manifest)
    else:   # without a file, pytest would run the whole suite
        (out / "junit.xml").write_text(EMPTY_JUNIT, encoding="utf-8", newline="\n")
        (out / "output.log").write_text("no test file belongs to this shard\n", encoding="utf-8", newline="\n")
        manifest.update(argv=[], exit_code=0, status="finished", finished_at=_now())
        _write_json(out / "manifest.json", manifest)
    _drop_scratch(out)
    _report_run(manifest, out, label)
    return manifest["exit_code"]


# ---------------------------------------------------------------- reading a manifest


def _is_names(value: object, pattern: re.Pattern) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and pattern.fullmatch(v) for v in value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _wrong_field(data: dict) -> str | None:
    """The first field of a manifest that this script would not have written."""
    shard, workers, failures = data.get("shard"), data.get("workers"), data.get("failures")
    checks = {
        "seed": _is_int(data.get("seed")) and 0 <= data["seed"] <= MAX_SEED,
        "shard": shard is None or (isinstance(shard, dict) and _is_int(shard.get("index"))
                                   and _is_int(shard.get("total")) and 1 <= shard["index"] <= shard["total"]),
        "files": _is_names(data.get("files"), FILE_RE),
        "workers": isinstance(workers, dict) and all(
            WORKER_RE.fullmatch(key) and _is_names(value, FILE_RE) for key, value in workers.items()),
        "failures": isinstance(failures, list) and all(
            isinstance(row, dict) and all(isinstance(row.get(key), str) for key in
                                          ("nodeid", "file", "when", "worker", "message")) for row in failures),
        "exit_code": data.get("exit_code") is None or _is_int(data["exit_code"]),
        "commit": data.get("commit") is None or isinstance(data["commit"], str),
        "pytest_args": isinstance(data.get("pytest_args"), list)
        and all(isinstance(arg, str) for arg in data["pytest_args"]),
        "env": isinstance(data.get("env"), dict),
        "in_flight": isinstance(data.get("in_flight"), dict)
        and all(isinstance(nodeid, str) for nodeid in data["in_flight"].values()),
        "status": data.get("status") in ("running", "interrupted", "finished"),
        "attempt": data.get("attempt") is None or _is_int(data["attempt"]),
        "root": data.get("root") is None or isinstance(data["root"], str),
    }
    return next((name for name, fine in checks.items() if not fine), None)


def load_manifest(path: Path) -> dict:
    """Read a manifest as untrusted input: its paths and arguments go on a command line."""
    if path.is_dir():
        path = path / "manifest.json"
    try:
        data = json.loads(_read_text(path))
    except OSError as exc:
        raise ShardError(f"cannot read {path}: {exc.strerror or exc}") from None
    except (ValueError, RecursionError):   # the second: thousands of brackets inside each other
        raise ShardError(f"{path} is not JSON") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ShardError(f"{path} is not a manifest of this script")
    if data.get("kind") != "run":
        raise ShardError(f"{path} is the record of a rerun; name the manifest of the first run")
    if data.get("status") == "running":
        # Killed before it could write the end down (or not finished yet). What it had seen by
        # then is in the recorder's files, and goes through the same checks.
        try:
            data["workers"], data["failures"], data["in_flight"] = _take_record(path.parent)
        except OSError as exc:
            raise ShardError(f"cannot read the record beside {path}: {exc.strerror or exc}") from None
    if wrong := _wrong_field(data):
        raise ShardError(f"{path}: the field {wrong!r} is missing or malformed")
    return data


# ---------------------------------------------------------------- rerun


def _up_to_last_failure(order: list[str], failed: set[str]) -> list[str]:
    last = max((place for place, name in enumerate(order) if name in failed), default=len(order) - 1)
    return order[:last + 1]


def plan_rerun(manifest: dict, file: str | None, worker: str | None) -> list[dict]:
    """The pytest processes that replay a failure: a label, what each collects and what it runs."""
    files, workers = manifest["files"], manifest["workers"]
    if file is not None:
        if file not in files:
            raise ShardError(f"{file} was not part of this run")
        return [{"label": "file", "collect": [file], "run": [file]}]
    failed_on: dict[str, set[str]] = {}
    broken = set()   # could not even be imported, so no worker ran them
    for row in manifest["failures"]:
        if row["when"] == "collect":
            broken.add(row["file"])
        else:
            failed_on.setdefault(row["worker"], set()).add(row["file"])
    if worker is not None:
        if not workers.get(worker):
            raise ShardError(f"no worker {worker} ran a file; there are: {', '.join(workers) or 'none'}")
        return [{"label": worker, "collect": files,
                 "run": _up_to_last_failure(workers[worker], failed_on.get(worker, set()))}]
    # A worker imports every file of the shard before it runs its own, and an import can leave
    # something behind too, so the replay collects them all and runs that worker's.
    plan = [{"label": name, "collect": files, "run": _up_to_last_failure(workers[name], failed)}
            for name, failed in failed_on.items() if workers.get(name)]
    if broken & set(files):
        plan.append({"label": "collect", "collect": files, "run": sorted(broken & set(files))})
    if not plan:
        how = _stopped(manifest) or f"exit code {manifest['exit_code']}"
        raise ShardError(f"this run recorded no failed test ({how}). Name a --worker or a --file to run it again")
    return plan


def _stopped(manifest: dict) -> str:
    """How a run without an end was cut off; empty for one that ended by itself."""
    if manifest["status"] == "finished":
        return ""
    flying = ", ".join(f"{nodeid} [{worker}]" for worker, nodeid in manifest["in_flight"].items())
    why = manifest.get("stopped")
    why = f" ({why})" if isinstance(why, str) and STOPPED_RE.fullmatch(why) else ""
    return (f"it was stopped{why}" if manifest["status"] == "interrupted" else "it never wrote down its end") + (
        f" while running {flying}" if flying else "")


def _notes(root: Path, manifest: dict) -> list[str]:
    """What is different here from the run being replayed."""
    notes = []
    if how := _stopped(manifest):
        notes.append(f"the first run is not complete, {how}; what came after is not in it")
    here = commit_of(root)
    if manifest["commit"] != here:
        notes.append(f"the failure is from commit {manifest['commit']}, this checkout is {here}")
    if manifest.get("python") != platform.python_version():
        notes.append(f"it ran on Python {manifest.get('python')}, this is {platform.python_version()}")
    for key in RECORDED_ENV:
        then, now = manifest["env"].get(key), os.environ.get(key)
        if then != now:
            notes.append(f"{key} was {then!r}, here it is {now!r}")
    return notes


def _new_rerun_dir(beside: Path) -> Path:
    for number in range(1, 10000):
        try:
            (beside / f"rerun-{number}").mkdir()
        except FileExistsError:
            continue
        except OSError as exc:
            raise ShardError(f"cannot make {beside / f'rerun-{number}'}: {exc.strerror or exc}") from None
        return beside / f"rerun-{number}"
    raise ShardError(f"{beside} already holds 9999 reruns")


def _way(row: dict, *roots: str | None) -> tuple[str, str]:
    """How a test failed: the phase, and the first line of the message without what differs from
    place to place. The lines under it often print the whole environment or an object's fields."""
    if row["when"] in LOST:
        return "died", ""
    text = row["message"]
    for root in roots:
        text = text.replace(root, "<root>") if root and len(root) > 1 else text
    text = re.sub(r"0x[0-9a-fA-F]+", "0x", text)
    text = re.sub(r"[^\s'\"]*pytest-of-[^/\\]+[/\\]+pytest-\d+(?:[/\\]+popen-gw\d+)?", "<tmp>", text)
    # An import error comes as a whole traceback; its cause is in the lines that start with E.
    cause = [line for line in text.splitlines() if re.match(r"E\s", line)]
    return row["when"], "\n".join(cause) or _first_line(text)


def _verdict(root: Path, manifest: dict, first: list[dict], results: list[dict]) -> tuple[str, int]:
    then: dict[str, tuple[str, str]] = {}
    for row in first:
        then.setdefault(row["nodeid"], _way(row, manifest.get("root")))
    now: dict[str, set[tuple[str, str]]] = {}
    outcomes: dict[str, str] = {}
    for result in results:
        outcomes |= result["outcomes"]
        for row in result["failures"]:
            now.setdefault(row["nodeid"], set()).add(_way(row, str(root)))
    total = len(then)
    again = [nodeid for nodeid in then if nodeid in now]
    same = [nodeid for nodeid in again if then[nodeid] in now[nodeid]]
    # A crash, an os._exit and a test cut off by its time limit all look alike here.
    died = [nodeid for nodeid in same if then[nodeid][0] == "died"]
    passed = [nodeid for nodeid in then if nodeid not in now and outcomes.get(nodeid) == "passed"]
    not_tried = [nodeid for nodeid in then if nodeid not in now and outcomes.get(nodeid) != "passed"]
    if any(result["status"] == "interrupted" for result in results):
        return f"interrupted; {len(again)} of {total} had failed again by then", EXIT_STOPPED
    if again:
        if len(same) == total and not died:
            return f"reproduced: {total} of {total} failed again with the same message", EXIT_AGAIN
        if len(died) == total:
            return (f"reproduced: {total} of {total} ended the test process again; whether for the same reason, "
                    "only the two logs can say"), EXIT_AGAIN
        if not same and len(again) == total:
            return (f"failed again, but with another message: {total} of {total}; "
                    "that may be another fault; original failure kept"), EXIT_AGAIN
        counts = [(len(same) - len(died), "failed again with the same message"),
                  (len(died), "ended the test process again (compare the logs)"),
                  (len(again) - len(same), "failed with another message"),
                  (len(passed), "passed"), (len(not_tried), "did not run")]
        return (f"partly reproduced, of {total}: " + ", ".join(f"{n} {what}" for n, what in counts if n)
                + "; original failure kept"), EXIT_AGAIN
    if not_tried:
        ends = sorted({outcomes.get(nodeid, "not there") for nodeid in not_tried})
        codes = ", ".join(str(result["exit_code"]) for result in results)
        return (f"cannot say: {len(not_tried)} of {total} did not run here ({', '.join(ends)}; first "
                f"{not_tried[0]}; pytest exit {codes}); original failure kept"), EXIT_USAGE
    silent = [result["exit_code"] for result in results if result["exit_code"] and not result["failures"]]
    if silent:
        return (f"cannot say: pytest ended with exit {silent[0]} and named no failed test; "
                "original failure kept"), EXIT_USAGE
    if total:
        others = f"; failed now but not in the first run: {len(now)}" if now else ""
        return f"not reproduced; original failure kept{others}", EXIT_NOT_REPRODUCED
    if now:
        return f"{len(now)} failed now; the first run had recorded no failure there", EXIT_AGAIN
    return "nothing failed in what was run; the first run had recorded no failure there either", EXIT_NOT_REPRODUCED


def cmd_rerun(root: Path, args: argparse.Namespace, pytest_args: list[str]) -> int:
    _refuse_paths(root, pytest_args)
    path = Path(args.manifest).absolute()
    path = path / "manifest.json" if path.is_dir() else path
    manifest = load_manifest(path)
    plan = plan_rerun(manifest, named_file(root, args.file) if args.file else None, args.worker)
    present = set(test_files(root))
    for step in plan:
        if gone := [name for name in step["run"] if name not in present]:
            raise ShardError(f"{gone[0]} is not in this checkout; the failure is from commit {manifest['commit']}")
        step["collect"] = [name for name in step["collect"] if name in present]
    notes = _notes(root, manifest)
    kept = [arg for arg in manifest["pytest_args"] if REPLAYED_ARGS.fullmatch(arg)]
    if left := [arg for arg in manifest["pytest_args"] if arg not in kept]:
        notes.append(f"pytest arguments not taken over: {shlex.join(left)} (give them after --)")
    replayed = {name for step in plan for name in step["run"]}
    first = [row for row in manifest["failures"] if row["file"] in replayed]
    expected = list(dict.fromkeys(row["nodeid"] for row in first))
    out = _new_rerun_dir(path.parent)
    seed = manifest["seed"]
    results = []
    with _until_written():
        for step in plan:
            print(f"rerun of {step['label']}, seed {seed}: {len(step['run'])} files, "
                  f"the last is {step['run'][-1]}", flush=True)
            (out / step["label"]).mkdir()
            done = execute(root, out / step["label"], step["collect"], only=step["run"], expect=expected,
                           seed=seed, workers="0", pytest_args=[*kept, *pytest_args])
            results.append({"label": step["label"], "files": step["run"], **done})
            _drop_scratch(out / step["label"])
            if done["status"] == "interrupted":
                break
        verdict, code = _verdict(root, manifest, first, results)
        _write_json(out / "manifest.json", {
            "format": FORMAT, "kind": "rerun", "seed": seed, "commit": commit_of(root), "notes": notes,
            "expected": expected, "results": results, "verdict": verdict, "exit_code": code})
    print(f"\nFIRST FAILURE (kept in {path.parent})")
    for row in first:
        print(f"  {row['nodeid']} [{row['worker']}]\n    " + row["message"].strip().replace("\n", "\n    "))
    print(f"THIS RERUN (kept in {out})")
    for row in (row for result in results for row in result["failures"]):
        print(f"  {row['nodeid']}\n    " + row["message"].strip().replace("\n", "\n    "))
    for note in notes:
        print(f"note: {note}")
    print(verdict)
    return code


# ---------------------------------------------------------------- merge


def _newest_attempts(results: list[tuple[Path, dict]]) -> tuple[list, list]:
    """Split off the results of a shard that a later attempt of the same CI run did again."""
    newest: dict[object, int] = {}
    for _path, data in results:
        key = json.dumps(data["shard"], sort_keys=True)
        newest[key] = max(newest.get(key, 0), data.get("attempt") or 0)
    kept, earlier = [], []
    for path, data in results:
        last = (data.get("attempt") or 0) == newest[json.dumps(data["shard"], sort_keys=True)]
        (kept if last else earlier).append((path, data))
    return kept, earlier


def _merge_problems(root: Path, results: list[tuple[Path, dict]], earlier: list[tuple[Path, dict]]) -> list[str]:
    """Why these results do not add up to one complete green run of this checkout."""
    problems = []
    for path, data in results:
        if data["exit_code"] != 0:
            problems.append(f"{path.name}: exit code {data['exit_code']} ({data.get('status')})")
    totals = {data["shard"]["total"] for _path, data in results if data["shard"]}
    if any(data["shard"] is None for _path, data in results) or len(totals) != 1:
        problems.append("the results are not shards of one split")
    else:
        total = totals.pop()
        there = [data["shard"]["index"] for _path, data in results]
        for index in range(1, total + 1):
            if there.count(index) != 1:
                problems.append(f"shard {index} of {total} is " + (
                    "missing" if index not in there else f"there {there.count(index)} times"))
    commits = {data["commit"] for _path, data in results + earlier} | {commit_of(root)}
    if len(commits) != 1 or None in commits:
        problems.append("commits differ or are unknown: " + ", ".join(sorted(map(str, commits))))
    if len({tuple(data["pytest_args"]) for _path, data in results}) > 1:
        problems.append("the shards ran with different pytest arguments")
    ran = [name for _path, data in results for name in data["files"]]
    here = set(test_files(root))
    for text, names in (("ran in no shard", here - set(ran)), ("not in this checkout", set(ran) - here),
                        ("ran more than once", {name for name in set(ran) if ran.count(name) > 1})):
        if names:
            problems.append(f"{len(names)} test files {text}, first {min(names)}")
    return problems


def _merge_junit(paths: list[Path], target: Path) -> list[str]:
    """One JUnit file of the shape a single pytest run writes; returns what could not be read."""
    # Only this command needs the package, so run and rerun stay standard library only.
    from defusedxml import ElementTree
    from defusedxml.common import DefusedXmlException

    problems, merged, suite = [], None, None
    sums = dict.fromkeys(("errors", "failures", "skipped", "tests"), 0)
    seconds = 0.0
    for path in paths:
        try:
            root = ElementTree.parse(path).getroot()
            (one,) = root.iter("testsuite")
            counts = {key: int(one.get(key, "")) for key in sums}
            took = float(one.get("time", "0"))
        except (OSError, ValueError, ElementTree.ParseError, DefusedXmlException) as exc:
            problems.append(f"{path.parent.name}: no readable junit.xml ({type(exc).__name__})")
            continue
        sums = {key: sums[key] + counts[key] for key in sums}
        seconds += took
        if suite is None:
            merged, suite = root, one
        else:
            suite.extend(list(one))
    if merged is not None:
        for key, value in {**sums, "time": f"{seconds:.3f}"}.items():
            suite.set(key, str(value))
        target.write_bytes(ElementTree.tostring(merged, encoding="utf-8", xml_declaration=True))
    return problems


def cmd_merge(root: Path, args: argparse.Namespace, _pytest_args: list[str]) -> int:
    problems, results = [], []
    if args.needs != "success":
        problems.append(f"the jobs that ran the shards ended as {args.needs or 'unknown'!r}, not 'success'")
    for text in args.dirs:
        try:
            results.append((Path(text).absolute(), load_manifest(Path(text))))
        except ShardError as exc:
            problems.append(str(exc))
    results.sort(key=lambda pair: (pair[1]["shard"] or {}).get("index", 0))
    results, earlier = _newest_attempts(results)
    problems += _merge_problems(root, results, earlier)
    problems += _merge_junit([path / "junit.xml" for path, _data in results], Path(args.junit))
    for path, data in [*earlier, *results]:
        shard = data["shard"] or {}
        for row in data["failures"]:
            print(f"shard {shard.get('index')}, seed {data['seed']}: {row['nodeid']} [{row['worker']}] "
                  f"{_first_line(row['message'])}")
        print(f"{path.name}: {len(data['files'])} files, exit code {data['exit_code']}"
              + (", superseded by a later attempt" if (path, data) in earlier else ""))
    for problem in problems:
        print(f"not green: {problem}")
    if not problems:
        print(f"{len(results)} shards ran every test file once and passed; merged into {args.junit}")
    return 1 if problems else 0


# ---------------------------------------------------------------- command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one shard, or named files, and keep the result")
    what = run.add_mutually_exclusive_group()
    what.add_argument("--shard", type=parse_shard, metavar="K/N", help="default 1/1, every test file")
    what.add_argument("--file", action="append", help="a test file; may be given again")
    run.add_argument("--seed", type=parse_seed, help=f"0 to {MAX_SEED}; a random one is chosen and printed")
    run.add_argument("--workers", default="auto", help="parallel processes: auto (default), a number, 0 for none")
    run.add_argument("--out", help="a new directory for the result (default: under logs/test-shards)")
    run.add_argument("--stall-after", type=float, default=STALLED_AFTER, metavar="SECONDS",
                     help=f"stop a run in which no test starts or ends for so long (default {STALLED_AFTER})")
    run.set_defaults(call=cmd_run)
    rerun = commands.add_parser("rerun", help="run a failed result again with its seed and order")
    rerun.add_argument("manifest", help="manifest.json of the failed run, or its directory")
    part = rerun.add_mutually_exclusive_group()
    part.add_argument("--worker", help="the files of this worker (gw0, gw1, ... or main)")
    part.add_argument("--file", help="this file alone")
    rerun.set_defaults(call=cmd_rerun)
    merge = commands.add_parser("merge", help="join all shards into one JUnit file, or say why not")
    merge.add_argument("dirs", nargs="+", help="the result directory of each shard")
    merge.add_argument("--junit", required=True, help="the file to write")
    merge.add_argument("--needs", default="success", metavar="RESULT",
                       help="how the CI jobs that ran the shards ended; anything but success is red")
    merge.set_defaults(call=cmd_merge)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    parser = build_parser()
    args, pytest_args = parser.parse_args(argv[:cut]), argv[cut + 1:]
    if pytest_args and args.command == "merge":
        parser.error("merge takes no pytest arguments")
    if args.command == "run" and not re.fullmatch(r"auto|\d{1,3}", args.workers):
        parser.error("--workers is auto or a number")
    if args.command == "run" and not 1 <= args.stall_after <= 86400:
        parser.error("--stall-after is a number of seconds from 1 to 86400")
    try:
        return args.call(ROOT, args, pytest_args)
    except ShardError as exc:
        print(f"test_shard: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except Exception:
        if args.command != "rerun":
            raise
        traceback.print_exc()   # a rerun that ends with 1 says that the failure came back
        return EXIT_USAGE


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")   # a console that cannot show a test's message
    sys.exit(main())
