#!/usr/bin/env python3
"""How long the existing Python and TypeScript diagnostics take after a file write (D22).

Every sample is one ``file_write`` through :class:`agents.core.file_tools.FileTools`, the
call the model makes, on fixed files built below. Each write plants one new unknown name;
a write whose report does not name it is counted as a wrong answer and never timed.

* cold start: the server is started for a workspace it has never seen (``LspManager.start``)
* first: the first write after that start
* repeated: the writes that follow in the same file, server warm
* no server: the same writes when no language server is found (the fallback)

Only servers Nerva already supports and that are already on this machine are measured.
Nothing is installed or downloaded, and the workspaces, their trust record and the
servers' state live in temporary directories that are removed at the end.

    python scripts/bench_lsp_diagnostics.py                          # print the page
    python scripts/bench_lsp_diagnostics.py --json-out X --md-out Y  # and write it down

Exit code: 0 measured, 1 a server that is present answered wrongly or did not start (or a
write was damaged), 2 nothing to measure because diagnostics are switched off.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import statistics
import subprocess  # nosec B404 - `node --version` only, never a shell
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agents.core.codeintel.lsp import confine
from agents.core.codeintel.lsp import manager as lsp_manager
from agents.core.codeintel.lsp.client import SETTLE_SECONDS, LspError
from agents.core.codeintel.lsp.manager import LspManager
from agents.core.codeintel.lsp.registry import BY_ID, ServerSpec
from agents.core.file_tools import FileScope, FileTools, SnapshotStore

SCHEMA = "nerva.lsp_diagnostics_bench.v1"
RECORDED_JSON = REPO / "docs" / "benchmarks" / "2026-12-24-lsp-diagnostics.json"
SERVERS = {"pyright": ".py", "pylsp": ".py", "typescript": ".ts"}
#: The two waits past which a faster engine is worth proposing, without Nerva's own fixed wait.
FIRST_LIMIT_MS = 5000.0      # cold start and first write together
REPEATED_LIMIT_MS = 2000.0
LARGE_BLOCKS = 100

PY_HEAD = '''from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Item:
    name: str
    price: float
    tags: list[str] = field(default_factory=list)


def load(path: Path) -> list[Item]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [Item(row["name"], float(row["price"]), list(row.get("tags", []))) for row in rows]
'''
PY_BLOCK = '''

class Basket{n}:
    def __init__(self, items: Iterable[Item] = ()) -> None:
        self.items = list(items)

    def total(self, discount: float = 0.0) -> float:
        amount = sum(item.price for item in self.items)
        return round(amount * (1.0 - discount), 2)

    def by_tag(self, tag: str) -> dict[str, float]:
        return {{item.name: item.price for item in self.items if tag in item.tags}}
'''
TS_HEAD = '''export interface Item {
  name: string;
  price: number;
  tags: string[];
}

export function load(text: string): Item[] {
  const rows = JSON.parse(text) as Array<Partial<Item>>;
  return rows.map((row) => ({ name: row.name ?? "", price: Number(row.price), tags: row.tags ?? [] }));
}
'''
TS_BLOCK = '''
export class Basket{n} {{
  constructor(private readonly items: Item[] = []) {{}}

  total(discount = 0): number {{
    const amount = this.items.reduce((sum, item) => sum + item.price, 0);
    return Math.round(amount * (1 - discount) * 100) / 100;
  }}

  byTag(tag: string): Map<string, number> {{
    return new Map(this.items.filter((item) => item.tags.includes(tag)).map((item) => [item.name, item.price]));
  }}
}}
'''
TSCONFIG = '{"compilerOptions": {"strict": true, "target": "ES2022", "module": "ESNext"}, "include": ["*.ts"]}\n'
FILES = {
    "small.py": PY_HEAD + PY_BLOCK.format(n=0),
    "large.py": PY_HEAD + "".join(PY_BLOCK.format(n=n) for n in range(LARGE_BLOCKS)),
    "small.ts": TS_HEAD + TS_BLOCK.format(n=0),
    "large.ts": TS_HEAD + "".join(TS_BLOCK.format(n=n) for n in range(LARGE_BLOCKS)),
}


def with_mistake(name: str, n: int) -> str:
    """The fixed file *name* with one unknown name on a new last line."""
    line = f"result = bench_missing_{n}\n" if name.endswith(".py") else f"export const result = bench_missing_{n};\n"
    return f"{FILES[name]}\n{line}"


def file_facts() -> list[dict]:
    return [{"name": name, "lines": text.count("\n"), "bytes": len(text.encode("utf-8")),
             "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()} for name, text in FILES.items()]


def summary(samples: list[float]) -> dict:
    ms = [round(s, 2) for s in samples]
    return {"runs": len(ms), "median_ms": round(statistics.median(ms), 2) if ms else None,
            "slowest_ms": sorted(ms, reverse=True)[:3], "samples_ms": ms}


# ── the servers ─────────────────────────────────────────────────────────────────

class OneServer(LspManager):
    """The product's manager, finding only *only* (or nothing at all)."""

    def __init__(self, only: str | None, **kw) -> None:
        super().__init__(**kw)
        self.only = only

    def locate(self, row: ServerSpec) -> tuple[str | None, str | None]:
        return super().locate(row) if row.id == self.only else (None, None)


def _pinned(row: ServerSpec) -> dict[str, str]:
    return dict(re.split(r"==|(?<=.)@", package, maxsplit=1) for package in row.recipe.packages)


def _version(package: str, binary: Path) -> str:
    """The version of *package* the server at *binary* came with, read from its own metadata."""
    real = binary.resolve()
    dist = package.replace("-", "_")
    for site in ("lib/python*/site-packages", "Lib/site-packages"):
        for info in sorted(real.parent.parent.glob(f"{site}/{dist}-*.dist-info")):
            return info.name.removeprefix(f"{dist}-").removesuffix(".dist-info")
    for ancestor in real.parents:
        modules = ancestor if ancestor.name == "node_modules" else ancestor / "node_modules"
        try:
            return str(json.loads((modules / package / "package.json").read_text(encoding="utf-8"))["version"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return "unknown"


def _node_version() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    try:
        out = subprocess.run(  # nosec B603 - fixed argv, no shell
            [node, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


# ── the writes ──────────────────────────────────────────────────────────────────

def _judge(result: dict, target: Path, text: str, n: int, served: bool) -> str:
    """Why this write must not be timed, or ``""``."""
    if result.get("ok") is not True or target.read_text(encoding="utf-8") != text:
        return "write_damaged"
    report = result.get("lsp_diagnostics")
    if not served:
        return "unexpected_report" if report is not None else ""
    if not isinstance(report, dict) or report.get("status") != "ok":
        return str((report or {}).get("reason") or "no_report")
    named = re.compile(rf"\bbench_missing_{n}\b")
    return "" if any(named.search(d["message"]) for d in report["new"]) else "mistake_not_reported"


async def _one_run(server: str | None, name: str, base: Path, args: argparse.Namespace,
                   samples: dict[str, list[float]], wrong: Counter) -> float:
    """One fresh workspace: start, the first write, the repeated ones. Returns Nerva's fixed wait."""
    root = base / "ws"
    (root / ".git").mkdir(parents=True)
    target = root / name
    target.write_text(FILES[name], encoding="utf-8", newline="")
    if name.endswith(".ts"):
        (root / "tsconfig.json").write_text(TSCONFIG, encoding="utf-8")
    manager = OneServer(server, tools=args.tools_dir, search_path="" if args.no_path else None,
                        trust_file=base / "trust.json")
    manager.trust.trust(root, by="benchmark")
    lsp_manager.set_manager(manager)
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(base / "snapshots"))
    fixed = 0.0
    try:
        if server:
            began = time.perf_counter()
            await manager.start(server, root)
            samples["cold_start"].append((time.perf_counter() - began) * 1000)
        for n in range(args.repeats + 1):
            text = with_mistake(name, n)
            began = time.perf_counter()
            result = await tools.write_file({"path": str(target), "content": text}, approved=True)
            took = (time.perf_counter() - began) * 1000
            problem = _judge(result, target, text, n, server is not None)
            if problem:
                wrong[problem] += 1
            else:
                samples["repeated" if n else "first"].append(took)
        for client in manager.clients.values():
            # A server that does not say which version of the file it judged is waited for until it
            # has been quiet for SETTLE_SECONDS, once before the write and once after it.
            if client.end_mark is None and any(doc.published_version is None and doc.seq for doc in client._docs.values()):
                fixed = 2 * SETTLE_SECONDS * 1000
    finally:
        await manager.shutdown()
        if server:
            shutil.rmtree(manager.state_dir(server, root), ignore_errors=True)
    return fixed


async def _case(server: str | None, name: str, args: argparse.Namespace) -> dict:
    samples: dict[str, list[float]] = {stage: [] for stage in
                                       (("cold_start",) if server else ()) + ("first", "repeated")}
    wrong: Counter = Counter()
    fixed = 0.0
    for _ in range(args.cold):
        with tempfile.TemporaryDirectory(prefix="nerva-lsp-bench-", ignore_cleanup_errors=True) as tmp:
            try:
                fixed = max(fixed, await _one_run(server, name, Path(tmp), args, samples, wrong))
            except LspError as exc:
                wrong["start: " + (exc.detail or exc.reason)] += 1
                break   # it will not start the next time either; do not wait for every run
    return {"server": server, "file": name, "fixed_wait_ms": fixed, "wrong_answers": dict(wrong),
            "measured": {stage: summary(values) for stage, values in samples.items()}}


# ── the report ──────────────────────────────────────────────────────────────────

def proposal(cases: list[dict], environment: dict) -> dict:
    """Whether the numbers justify asking the owner for a faster engine; ``None``: they cannot say."""
    needs = "The owner's approval of the new dependency. This benchmark approves none."
    over, seen = [], False
    for case in cases:
        measured = case["measured"]
        cold, first, again = (measured.get(k, {}).get("median_ms") for k in ("cold_start", "first", "repeated"))
        if case["server"] is None or None in (cold, first, again):
            continue
        seen = True
        for what, took, limit in (("first write with its cold start", cold + first, FIRST_LIMIT_MS),
                                  ("repeated write", again, REPEATED_LIMIT_MS)):
            took -= case["fixed_wait_ms"]
            if took > limit:
                over.append(f"{case['server']} on {case['file']}: {what} {took:.0f} ms, limit {limit:.0f} ms")
    load, cpus = environment.get("load_before"), environment.get("cpus")
    if over and load and cpus and load > cpus:
        return {"faster_engine": None, "needs": needs, "why":
                f"the numbers are past the limits, but the machine had more work than processors (load {load} on "
                f"{cpus}), which makes every one of them longer. Measure again on a quiet machine first. Past the "
                f"limits here: {'; '.join(over)}"}
    if over:
        return {"faster_engine": True, "why": "; ".join(over), "needs": needs}
    why = ("every median is within the limits" if seen else "no server was measured, so there is no number to act on")
    return {"faster_engine": False, "why": why, "needs": needs}


async def _measure(args: argparse.Namespace) -> dict:
    load = getattr(os, "getloadavg", lambda: (None,))
    started_load = load()[0]
    probe = LspManager(tools=args.tools_dir, search_path="" if args.no_path else None)
    off = lsp_manager.disabled_servers()
    servers, cases = [], []
    for server, suffix in SERVERS.items():
        row = BY_ID[server]
        binary, source = probe.locate(row)
        fact = {"id": server, "status": "measured", "source": source, "versions": {}, "as_pinned": False}
        servers.append(fact)
        if binary is None or server in off:
            fact["status"] = "disabled" if binary else "not_installed"
            continue
        pinned = _pinned(row)
        fact["versions"] = {package: _version(package, Path(binary)) for package in pinned}
        fact["as_pinned"] = fact["versions"] == pinned
        mine = [await _case(server, name, args) for name in FILES if name.endswith(suffix)]
        if not any(case["measured"]["first"]["runs"] for case in mine):
            fact["status"] = "failed"
        cases += mine
    cases += [await _case(None, name, args) for name in FILES]
    environment = {"system": platform.system(), "machine": platform.machine(), "cpus": os.cpu_count(),
                   "load_before": started_load and round(started_load, 1),
                   "load_after": load()[0] and round(load()[0], 1),
                   "python": platform.python_version(), "node": _node_version(),
                   "isolation": confine.isolation()}
    return {
        "schema": SCHEMA, "taken_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "environment": environment,
        "settings": {"cold_runs": args.cold, "repeated_writes_per_run": args.repeats,
                     "timeout_seconds": probe.timeout},
        "files": file_facts(), "servers": servers, "cases": cases, "proposal": proposal(cases, environment),
    }


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}" if value < 10 else f"{value:.0f}"


def render(report: dict) -> str:
    env, settings = report["environment"], report["settings"]
    verdict = {True: "Yes", False: "No", None: "Not decided"}[report["proposal"]["faster_engine"]]
    lines = [
        "# How long diagnostics take after a file write", "",
        "Written by `python scripts/bench_lsp_diagnostics.py`; do not edit by hand. Every number is a whole",
        "`file_write` in milliseconds, with the check before the write, the write and the check after it. Each write",
        "plants one new unknown name, and only a write whose report names it is timed.", "",
        f"Taken {report['taken_at']} on {env['system']} {env['machine']}, {env['cpus']} processors, load "
        f"{env['load_before']} before and {env['load_after']} after, Python {env['python']}, Node "
        f"{env['node'] or 'not found'}, sandbox `{env['isolation']}`.",
        f"{settings['cold_runs']} fresh workspaces per file, {settings['repeated_writes_per_run']} repeated writes in each.",
        "", "## Servers", "", "| Server | Result | Versions | As Nerva pins them |", "| --- | --- | --- | --- |"]
    for row in report["servers"]:
        versions = ", ".join(f"{name} {version}" for name, version in row["versions"].items()) or "-"
        lines.append(f"| {row['id']} | {row['status'].replace('_', ' ')} | {versions} | "
                     f"{('yes' if row['as_pinned'] else 'no') if row['versions'] else '-'} |")
    lines += ["", "## Times", "", "| Server | File | What | Runs | Median | Slowest three | Not timed |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for case in report["cases"]:
        wrong = ", ".join(f"{why.replace('_', ' ')} {count}" for why, count in case["wrong_answers"].items()) or "none"
        for stage, row in case["measured"].items():
            lines.append(f"| {case['server'] or 'no server'} | {case['file']} | {stage.replace('_', ' ')} | {row['runs']} | "
                         f"{_ms(row['median_ms'])} | {', '.join(_ms(s) for s in row['slowest_ms']) or '-'} | {wrong} |")
    if any(c["wrong_answers"] for c in report["cases"]):
        lines += ["", "\"Not timed\" counts, for the server and file, the writes whose report was missing or wrong. "
                  "`mistake not reported`: the server answered, and its answer did not name the planted mistake."]
    fixed = [c for c in report["cases"] if c["fixed_wait_ms"] and c["measured"]["first"]["runs"]]
    if fixed:
        lines += ["", f"{', '.join(sorted({c['server'] for c in fixed}))} does not say which version of the file it judged, "
                  f"so Nerva waits until it has been quiet for {SETTLE_SECONDS * 1000:.0f} ms, before and after the write. "
                  f"Those {fixed[0]['fixed_wait_ms']:.0f} ms are in the first and repeated numbers, and a faster engine "
                  "would not remove them."]
    lines += ["", "## The fixed files", "", "| File | Lines | Bytes | SHA-256 |", "| --- | --- | --- | --- |"]
    lines += [f"| {f['name']} | {f['lines']} | {f['bytes']} | `{f['sha256'][:16]}` |" for f in report["files"]]
    found = report["proposal"]
    lines += ["", "## Is a faster engine worth proposing?", "",
              f"{verdict}: {found['why']}.", "",
              f"The limits are {FIRST_LIMIT_MS / 1000:.0f} s for the first write with its cold start and "
              f"{REPEATED_LIMIT_MS / 1000:.0f} s for a repeated one, medians, without Nerva's own fixed wait. They are a "
              "working rule of this benchmark, not a decision of the owner.", "", f"Needed first: {found['needs']}", ""]
    return "\n".join(lines)


def _count(text: str) -> int:
    value = int(text)
    if not 1 <= value <= 200:
        raise argparse.ArgumentTypeError("must be between 1 and 200")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Time the existing Python and TypeScript diagnostics.")
    parser.add_argument("--cold", type=_count, default=5, help="fresh workspaces per file (default 5)")
    parser.add_argument("--repeats", type=_count, default=5, help="repeated writes in each (default 5)")
    parser.add_argument("--tools-dir", type=Path, help="where the servers are (default: Nerva's own tools directory)")
    parser.add_argument("--no-path", action="store_true", help="ignore servers found only on PATH")
    parser.add_argument("--json-out", type=Path, help="write the full report here")
    parser.add_argument("--md-out", type=Path, help="write the page here")
    args = parser.parse_args(argv)
    if not lsp_manager.enabled():
        print("Diagnostics are switched off (JARVIS_LSP=0): there is nothing to measure.", file=sys.stderr)
        return 2
    if args.tools_dir is not None:
        args.tools_dir = args.tools_dir.resolve()
    before = lsp_manager._MANAGER
    try:
        report = asyncio.run(_measure(args))
    finally:
        lsp_manager.set_manager(before)
    page = render(report)
    for path, text in ((args.json_out, json.dumps(report, indent=1) + "\n"), (args.md_out, page)):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
    print(page)
    return 1 if any(case["wrong_answers"] for case in report["cases"]) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
