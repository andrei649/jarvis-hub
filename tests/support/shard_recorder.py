"""Pytest plugin of scripts/test_shard.py: the seed of each test, and what ran where.

The runner loads it with ``-p tests.support.shard_recorder``; an ordinary pytest run never
imports it, so nothing here changes a run that was not started by the runner. Standard library
only: it is imported before tests/conftest.py has pointed the process at a disposable data home.

It writes into the result directory, one small file per process, as the run goes, so a worker
that is killed still leaves its order behind:

  order-<worker>.txt    the test files, in the order this process started them
  running-<worker>.txt  the test in flight; still there after the run = the process died in it
  failures.jsonl        one line per failed phase, written by the controlling process only
  outcomes.jsonl        in a rerun: how each test that failed the first time ended now
"""

from __future__ import annotations

import hashlib
import json
import marshal
import random
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
from _pytest.assertion import rewrite

MESSAGE_LIMIT = 4000


def _one_order_for_written_sets() -> None:
    """Give a module that is compiled now the code its bytecode file will give the next process.

    With the same hash seed, a set written out in a source file has one order in freshly compiled
    code and, for some seeds, another when the code comes from the bytecode file (Python 3.12.13).
    The first run in a checkout compiles and a rerun reads, so the rerun would fail differently."""
    source_to_code, rewrite_test = SourceFileLoader.source_to_code, getattr(rewrite, "_rewrite_test", None)

    def read_back(code):
        return marshal.loads(marshal.dumps(code))

    def compiled(self, data, path, *args, **kwargs):
        return read_back(source_to_code(self, data, path, *args, **kwargs))

    def rewritten(*args, **kwargs):          # test files: pytest compiles and caches these itself
        stamp, code = rewrite_test(*args, **kwargs)
        return stamp, read_back(code)

    SourceFileLoader.source_to_code = compiled
    if rewrite_test is not None:
        rewrite._rewrite_test = rewritten


_one_order_for_written_sets()


def pytest_addoption(parser):
    group = parser.getgroup("shard", "scripts/test_shard.py")
    group.addoption("--shard-seed", type=int, default=0)
    group.addoption("--shard-record", default="")
    group.addoption("--shard-only", default="",
                    help='JSON {"files", "expect"}: collect everything, run these files in this order, '
                         'and write down how the tests in "expect" end')


def pytest_configure(config):
    if config.getoption("--shard-record"):
        config.pluginmanager.register(_Recorder(config), "nerva-shard-recorder")


def _file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def _message(report) -> str:
    crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
    text = getattr(crash, "message", None) or str(getattr(report, "longrepr", "") or "")
    if len(text) <= MESSAGE_LIMIT:
        return text
    # Both ends: an import error is a traceback whose last lines hold the cause.
    head, tail = text[:MESSAGE_LIMIT // 2], text[-MESSAGE_LIMIT // 2:]
    return f"{head}\n[... {len(text) - len(head) - len(tail)} characters left out ...]\n{tail}"


class _Recorder:
    def __init__(self, config):
        self.seed = config.getoption("--shard-seed")
        self.out = Path(config.getoption("--shard-record"))
        workerinput = getattr(config, "workerinput", None)
        self.controls = workerinput is None
        self.worker = "main" if self.controls else workerinput["workerid"]
        only = config.getoption("--shard-only")
        plan = json.loads(Path(only).read_text(encoding="utf-8")) if only else {"files": None, "expect": []}
        self.only, self.expect = plan["files"], set(plan["expect"])
        self.started: set[str] = set()
        self.collect_failures: set[str] = set()

    def _reseed(self, phase: str, nodeid: str) -> None:
        # Per test and phase, so a test draws the same numbers whatever ran before it.
        digest = hashlib.sha256(f"{self.seed}\0{phase}\0{nodeid}".encode()).digest()
        random.seed(int.from_bytes(digest[:8], "big"))

    @pytest.hookimpl(tryfirst=True)
    def pytest_make_collect_report(self, collector):
        if isinstance(collector, pytest.Module):
            self._reseed("import", collector.nodeid)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        self._reseed("setup", item.nodeid)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item):
        self._reseed("call", item.nodeid)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        if self.only is None:
            return
        rank = {name: place for place, name in enumerate(self.only)}
        left_out = [item for item in items if _file_of(item.nodeid) not in rank]
        items[:] = sorted((item for item in items if _file_of(item.nodeid) in rank),
                          key=lambda item: rank[_file_of(item.nodeid)])
        if left_out:
            config.hook.pytest_deselected(items=left_out)

    # Only the process that runs a test gets this hook, never the xdist controller.
    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item):
        name = _file_of(item.nodeid)
        if name not in self.started:
            self.started.add(name)
            with (self.out / f"order-{self.worker}.txt").open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(name + "\n")
        running = self.out / f"running-{self.worker}.txt"
        running.write_text(item.nodeid, encoding="utf-8", errors="backslashreplace", newline="\n")
        result = yield
        running.unlink(missing_ok=True)   # not in a finally: an aborted run keeps the name
        return result

    def _failed(self, report, when: str) -> None:
        gateway = getattr(getattr(report, "node", None), "gateway", None)
        row = {"nodeid": report.nodeid, "file": _file_of(report.nodeid), "when": when,
               "worker": getattr(gateway, "id", None) or self.worker, "message": _message(report)}
        with (self.out / "failures.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row) + "\n")

    def _ended(self, report) -> None:
        """Without this, a test that is gone or skipped would look the same as one that passed."""
        if self.controls and report.nodeid in self.expect:
            outcome = "expected to fail (xfail)" if report.skipped and hasattr(report, "wasxfail") else report.outcome
            with (self.out / "outcomes.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps({"nodeid": report.nodeid, "outcome": outcome}) + "\n")

    def pytest_runtest_logreport(self, report):
        if report.when == "call" or (report.when == "setup" and not report.passed):
            self._ended(report)
        if self.controls and report.failed:
            self._failed(report, report.when)

    def pytest_collectreport(self, report):
        self._ended(report)
        # Every xdist worker collects every file, so the controller hears of one error many times.
        if self.controls and report.failed and report.nodeid not in self.collect_failures:
            self.collect_failures.add(report.nodeid)
            self._failed(report, "collect")
