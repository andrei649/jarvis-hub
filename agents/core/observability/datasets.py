"""
datasets.py — H9.3b Dataset Regression Tracking (extends H9.3 eval harness).

Persistent, *versioned* eval datasets (JSONL) plus a run log, so eval scores can
be tracked over time and two runs compared to catch regressions — the piece a CI
gate needs on top of the in-memory H9.3 EvalHarness.

Layout (under ``root``, default ``memory_logs/eval``)::

    datasets/<name>/v1.jsonl        # one JSON case per line
    datasets/<name>/v2.jsonl
    datasets/<name>/runs.jsonl      # one JSON run-summary per line

A *case* is ``{"name", "prompt", "expect_contains"?, "metadata"?}``. Scorers are
callables and can't be serialized, so file datasets use ``expect_contains``
(substring) checks; in-process suites can still use the full EvalHarness.

Pure-Python, file-based, fully offline-testable (inject a fake runner).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

from agents.core.paths import data_path
from agents.core.security.store_seal import open_text, seal_text

from .eval import EvalCase, EvalHarness

_DATASET_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_MAX_DATASET_VERSION = 1_000_000


def _dataset_name(value: object) -> str:
    if (
        not isinstance(value, str)
        or _DATASET_NAME_RE.fullmatch(value) is None
        or value in {".", ".."}
    ):
        raise ValueError("dataset name must be a bounded path-free identifier")
    return value


def _dataset_version(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= _MAX_DATASET_VERSION
    ):
        raise ValueError("dataset version must be a bounded positive integer")
    return value


def _direct_child(base: Path, child: str) -> Path:
    """Return one canonical child anchored directly below *base*.

    The caller supplies an allowlisted component.  Canonicalising the complete
    candidate before the containment check also catches an on-disk symlink
    planted beneath the trusted dataset root.  Keep the explicit prefix check:
    besides documenting the trust boundary, it is the path-normalisation
    pattern understood by CodeQL's path-injection analysis.
    """
    resolved_base = os.path.realpath(os.fspath(base))
    candidate = os.path.realpath(os.path.join(resolved_base, child))
    trusted_prefix = os.path.join(resolved_base, "")
    if not candidate.startswith(trusted_prefix):
        raise ValueError("dataset path must remain inside the store root")
    if os.path.dirname(candidate) != resolved_base:
        raise ValueError("dataset path must remain inside the store root")
    return Path(candidate)


class DatasetStore:
    def __init__(self, root: str | Path = None) -> None:
        self.root = Path(root) if root is not None else data_path("eval")
        self.datasets_dir = self.root / "datasets"

    # ── paths ────────────────────────────────────────────────────────────────

    def _dir(self, name: str) -> Path:
        return _direct_child(self.datasets_dir, _dataset_name(name))

    def _version_file(self, name: str, version: int) -> Path:
        return _direct_child(self._dir(name), f"v{_dataset_version(version)}.jsonl")

    def _runs_file(self, name: str) -> Path:
        return _direct_child(self._dir(name), "runs.jsonl")

    # ── dataset versions ─────────────────────────────────────────────────────

    def versions(self, name: str) -> list[int]:
        d = self._dir(name)
        if not d.exists():
            return []
        out = []
        for f in d.glob("v*.jsonl"):
            if f.is_symlink() or not f.is_file():
                continue
            try:
                out.append(_dataset_version(int(f.stem[1:])))
            except ValueError:
                continue
        return sorted(out)

    def latest_version(self, name: str) -> Optional[int]:
        vs = self.versions(name)
        return vs[-1] if vs else None

    def save_version(self, name: str, cases: list[dict]) -> int:
        """Write *cases* as a new auto-incremented version; return its number."""
        d = self._dir(name)
        d.mkdir(parents=True, exist_ok=True)
        version = (self.latest_version(name) or 0) + 1
        path = self._version_file(name, version)
        with path.open("w", encoding="utf-8") as fh:
            for case in cases:
                fh.write(seal_text(json.dumps(case, ensure_ascii=False)) + "\n")      # H495
        return version

    def load(self, name: str, version: Optional[int] = None) -> list[dict]:
        """Load cases for *version* (default: latest). Empty list if missing."""
        if version is None:
            version = self.latest_version(name)
        if version is None:
            return []
        path = self._version_file(name, version)
        if not path.exists():
            return []
        cases = []
        for line in open_text(path.read_text(encoding="utf-8")).splitlines():
            line = line.strip()
            if line:
                cases.append(json.loads(line))
        return cases

    def list_datasets(self) -> list[dict]:
        if not self.datasets_dir.exists():
            return []
        out = []
        for d in sorted(self.datasets_dir.iterdir()):
            if d.is_symlink() or not d.is_dir():
                continue
            try:
                name = _dataset_name(d.name)
                if self._dir(name) != d.resolve():
                    continue
                latest = self.latest_version(name)
                runs = self._read_runs(name)
            except ValueError:
                continue
            out.append({
                "name": name,
                "latest_version": latest,
                "versions": self.versions(name),
                "cases": len(self.load(name, latest)) if latest else 0,
                "last_score": runs[-1]["score"] if runs else None,
                "runs": len(runs),
            })
        return out

    # ── runs ─────────────────────────────────────────────────────────────────

    def _read_runs(self, name: str) -> list[dict]:
        path = self._runs_file(name)
        if not path.exists():
            return []
        out = []
        for line in open_text(path.read_text(encoding="utf-8")).splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out

    def record_run(
        self,
        name: str,
        version: int,
        result: dict,
        judge: Callable[[dict], dict] | None = None,
    ) -> str:
        """Append a run summary (from EvalHarness.run) and return its run_id.

        A gate passes *judge*: what it returns for the finished record (its verdict,
        its floor) is written in the same line, so no run is ever on disk without it.
        """
        version = _dataset_version(version)
        run_id = uuid.uuid4().hex[:8]
        record = {
            "run_id": run_id,
            "ts": time.time(),
            "version": version,
            # None = an all-unscored run (WFL-088) — recorded honestly, not as 0.0.
            "score": (
                round(result["score"], 4) if result.get("score") is not None else None
            ),
            "passed": result.get("passed", 0),
            "total": result.get("total", 0),
            # keep per-case pass/score (drop responses) so we can diff later
            "cases": [
                {"name": r["name"], "passed": r["passed"], "score": r["score"]}
                for r in result.get("results", [])
            ],
        }
        if judge is not None:
            record.update(judge(record))
        self._dir(name).mkdir(parents=True, exist_ok=True)
        with self._runs_file(name).open("a", encoding="utf-8") as fh:
            fh.write(seal_text(json.dumps(record, ensure_ascii=False)) + "\n")
        return run_id

    def runs(self, name: str, last_n: int = 20) -> list[dict]:
        """Run summaries (without per-case detail), most-recent first."""
        items = self._read_runs(name)
        items.reverse()
        return [
            {k: v for k, v in r.items() if k != "cases"} for r in items[:last_n]
        ]

    def get_run(self, name: str, run_id: str) -> Optional[dict]:
        for r in self._read_runs(name):
            if r["run_id"] == run_id:
                return r
        return None

    def last_passed_run(self, name: str) -> Optional[dict]:
        """The newest run recorded with a PASS verdict; one without a verdict is not one."""
        for r in reversed(self._read_runs(name)):
            if r.get("verdict") == "PASS":
                return r
        return None

    def compare(self, name: str, run_a: str, run_b: str) -> dict:
        """Diff two runs: per-case regressions/improvements + score delta.

        ``run_a`` is the baseline, ``run_b`` the candidate. A *regression* is a
        case that passed in the baseline but fails in the candidate.
        """
        a = self.get_run(name, run_a)
        b = self.get_run(name, run_b)
        if a is None or b is None:
            return {"error": "run not found", "a": run_a, "b": run_b}
        return self.compare_records(name, a, b)

    @staticmethod
    def compare_records(name: str, a: dict, b: dict) -> dict:
        """:meth:`compare` for two records at hand, such as one that is not written yet."""
        a_cases = {c["name"]: c for c in a["cases"]}
        b_cases = {c["name"]: c for c in b["cases"]}
        shared = a_cases.keys() & b_cases.keys()
        regressed = sorted(
            n for n in shared if a_cases[n]["passed"] and not b_cases[n]["passed"]
        )
        improved = sorted(
            n for n in shared if not a_cases[n]["passed"] and b_cases[n]["passed"]
        )
        return {
            "dataset": name,
            "a": {"run_id": a["run_id"], "version": a["version"], "score": a["score"]},
            "b": {"run_id": b["run_id"], "version": b["version"], "score": b["score"]},
            "score_delta": round(b["score"] - a["score"], 4),
            "regressed": regressed,
            "improved": improved,
            "regression": bool(regressed),
        }

    # ── run a dataset through a runner (production: orchestrator.handle_input) ─

    async def run_dataset(
        self,
        name: str,
        runner: Callable[[str], Awaitable[str]],
        version: Optional[int] = None,
    ) -> dict:
        """Load a dataset version, evaluate it via EvalHarness, record the run."""
        if version is None:
            version = self.latest_version(name)
        if version is None:
            return {"error": f"dataset '{name}' has no versions"}
        raw = self.load(name, version)
        cases = [
            EvalCase(
                name=c.get("name", f"case-{i}"),
                prompt=c.get("prompt", ""),
                expect_contains=c.get("expect_contains"),
                metadata=c.get("metadata", {}),
            )
            for i, c in enumerate(raw)
        ]
        result = await EvalHarness(runner).run(cases)
        # WFL-088: in the FILE contract (module docstring) `expect_contains`
        # IS the criterion — a criterion-less case is UNSCORED, never a
        # fabricated pass. The harness's no-criterion default stays a
        # smoke-test affordance for ad-hoc lanes only.
        unscored = 0
        for case, row in zip(cases, result.get("results", []), strict=False):
            if case.expect_contains is None:
                row["scored"] = False
                row["score"] = None
                row["passed"] = False
                unscored += 1
        if unscored:
            scored_rows = [r for r in result["results"] if r.get("scored", True)]
            result["passed"] = sum(1 for r in scored_rows if r["passed"])
            result["score"] = (
                round(sum(r["score"] for r in scored_rows) / len(scored_rows), 4)
                if scored_rows else None
            )
            result["unscored"] = unscored
        run_id = self.record_run(name, version, result)
        out = {
            "run_id": run_id,
            "version": version,
            "score": result["score"],
            "passed": result["passed"],
            "total": result["total"],
            "results": result["results"],
        }
        if unscored:
            out["unscored"] = unscored
        return out
