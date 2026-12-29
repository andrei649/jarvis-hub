#!/usr/bin/env python3
"""Finish-line driver: the queue, its proofs, the CI state and the Windows lane.

Stdlib only. Four commands:

    finish.py status              items, queue and CI state on main
    finish.py prove <slice>       run exactly the proof commands of one slice
    finish.py counters            copy CI's measured backend test count into
                                  project-status.json, then status_sync
    finish.py lane --log FILE     triage a `test (windows-latest)` job log into
                                  root-cause classes (docs/finish/windows-lane.md)

The queue lives in docs/finish/QUEUE.md and is the only source of slices; the
lane's classes and decisions live in docs/finish/windows-lane.rules.json. This
script never edits product code and never talks to the hub.
"""
from __future__ import annotations

import argparse
import collections
import fnmatch
import json
import re
import shlex
import shutil
import subprocess  # nosec B404 - argv lists only, never a shell; a developer tool
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.core.repository_address import REPOSITORY as REPO  # noqa: E402

QUEUE = ROOT / "docs" / "finish" / "QUEUE.md"
LANE_RULES = ROOT / "docs" / "finish" / "windows-lane.rules.json"
LANE_DOC = ROOT / "docs" / "finish" / "windows-lane.md"
STATUS_JSON = ROOT / "project-status.json"
GRAPH = ROOT / "docs" / "ai_graph.json"

REQUIRED_KEYS = ("item", "stare", "cai", "dovada", "rollback", "depinde")
STATES = ("urmeaza", "in-lucru", "in-review", "gata", "blocat-owner")
ITEM_RE = re.compile(r"^(?:[1-9]|igiena|decizie:\d{4}-\d{2}-\d{2})$")
DECISIONS = {
    "reparam": "reparăm codul ca să meargă pe Windows",
    "posix": "test legitim doar pe POSIX (marcat explicit, cu motiv)",
    "defect": "defect real de produs",
    "netriat": "netriat încă — se triază în felia proprie",
}


class FinishError(Exception):
    """A problem the owner can act on; printed without a traceback."""


# ---------------------------------------------------------------- the queue

def parse_queue(text: str) -> tuple[list[dict], list[dict]]:
    """Return (items, slices) from QUEUE.md. Raises FinishError on a bad slice."""
    items, slices, current = [], [], None
    for line in text.splitlines():
        row = re.match(r"^\|\s*([1-9])\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*$", line)
        if row and current is None:
            items.append({"id": row.group(1), "name": row.group(2), "state": row.group(3)})
            continue
        head = re.match(r"^## (F\d{2}[a-z]?) · (.+)$", line)
        if head:
            current = {"id": head.group(1), "title": head.group(2).strip(), "dovada": []}
            slices.append(current)
            continue
        if line.startswith("## "):
            current = None
            continue
        field = re.match(r"^- ([a-z-]+): (.*)$", line)
        if current is not None and field:
            key, value = field.group(1), field.group(2).strip()
            if key == "dovada":
                current["dovada"].append(value)
            else:
                current[key] = value
    for entry in slices:
        problems = validate_slice(entry)
        if problems:
            raise FinishError(f"{entry['id']}: " + "; ".join(problems))
    seen = set()
    for entry in slices:
        if entry["id"] in seen:
            raise FinishError(f"{entry['id']}: duplicate slice id")
        seen.add(entry["id"])
    for entry in slices:
        for dep in dependencies(entry):
            if dep not in seen:
                raise FinishError(f"{entry['id']}: depends on unknown slice {dep}")
    return items, slices


def validate_slice(entry: dict) -> list[str]:
    problems = [f"missing '{key}'" for key in REQUIRED_KEYS if not entry.get(key)]
    item = entry.get("item", "")
    if item and not ITEM_RE.match(item.split()[0]):
        problems.append(f"item '{item}' is not 1-9, 'igiena' or 'decizie:YYYY-MM-DD'")
    if entry.get("stare") and entry["stare"].split()[0] not in STATES:
        problems.append(f"stare '{entry['stare']}' is not one of {', '.join(STATES)}")
    if entry.get("dovada") and not proof_commands(entry):
        problems.append("no `backticked` proof command in 'dovada'")
    return problems


def dependencies(entry: dict) -> list[str]:
    return re.findall(r"F\d{2}[a-z]?", entry.get("depinde", ""))


def proof_commands(entry: dict) -> list[str]:
    commands = []
    for line in entry.get("dovada", []):
        commands.extend(re.findall(r"`([^`]+)`", line))
    return commands


def load_queue() -> tuple[list[dict], list[dict]]:
    if not QUEUE.is_file():
        raise FinishError(f"{QUEUE} is missing")
    return parse_queue(QUEUE.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ GitHub

def gh(args: list[str]) -> str:
    """Run the gh CLI and return stdout. Read-only calls only."""
    executable = shutil.which("gh")
    if executable is None:
        raise FinishError("the gh CLI is not installed")
    done = subprocess.run(  # nosec B603 - resolved gh binary, argv list, no shell
        [executable, *args], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False)
    if done.returncode != 0:
        raise FinishError(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def ci_state(run=gh) -> list[dict]:
    """Latest completed push run of ci.yml and e2e.yml on main, with failed jobs."""
    out = []
    for workflow in ("ci.yml", "e2e.yml"):
        runs = json.loads(run(["run", "list", "--workflow", workflow, "--branch", "main",
                               "--event", "push", "--status", "completed", "--limit", "1",
                               "--json", "databaseId,conclusion,headSha,createdAt"]))
        if not runs:
            out.append({"workflow": workflow, "conclusion": "none", "failed_jobs": []})
            continue
        latest = runs[0]
        failed = []
        if latest["conclusion"] != "success":
            jobs = json.loads(run(["run", "view", str(latest["databaseId"]), "--json", "jobs"]))
            failed = [job["name"] for job in jobs.get("jobs", [])
                      if job.get("conclusion") not in ("success", "skipped", "neutral")]
        out.append({"workflow": workflow, "run": latest["databaseId"],
                    "conclusion": latest["conclusion"], "sha": latest["headSha"][:8],
                    "created": latest["createdAt"], "failed_jobs": failed})
    return out


def measured_backend_count(log_text: str) -> int:
    """The N of the last `backend test count: N` line of a ubuntu test job log."""
    found = re.findall(r"backend test count: (\d+)", log_text)
    if not found:
        raise FinishError("the job log has no 'backend test count: N' line")
    return int(found[-1])


def set_tracked_backend(status_text: str, count: int) -> str:
    """Rewrite tests.backend in project-status.json text, leaving the rest byte-identical."""
    pattern = re.compile(r'("tests":\s*\{\s*"backend":\s*)\d+')
    if not pattern.search(status_text):
        raise FinishError("project-status.json has no tests.backend field")
    return pattern.sub(lambda m: f"{m.group(1)}{count}", status_text, count=1)


def gh_job_logs(job_id: str | int, run=None) -> str:
    """Fetch a GitHub Actions job log, retrying with --allow-escape-sequences when needed."""
    caller = gh if run is None else run
    endpoint = f"repos/{REPO}/actions/jobs/{job_id}/logs"
    try:
        return caller(["api", endpoint])
    except FinishError as exc:
        if "--allow-escape-sequences" not in str(exc):
            raise
        return caller(["api", "--allow-escape-sequences", endpoint])


# ------------------------------------------------------------ Windows lane

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
SUMMARY_RE = re.compile(r"^(?:\S+Z )?(FAILED|ERROR) (tests/[^\s:]+)::(\S.*?)(?: - (.*))?$")
SECTION_RE = re.compile(r"^(?:\S+Z )?_{2,} (.+?) _{2,}$")
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\S+Z ")


def parse_job_log(text: str) -> tuple[list[tuple[str, str, str, str]], dict[str, list[str]]]:
    """Return (failures, sections): summary rows and traceback text per test name."""
    rows, sections, current, in_summary = [], collections.defaultdict(list), None, False
    for line in text.splitlines():
        raw = ANSI_RE.sub("", line.rstrip("\r"))
        if "short test summary info" in raw:
            in_summary = True
            continue
        if in_summary:
            match = SUMMARY_RE.match(raw)
            if match:
                rows.append((match.group(1), match.group(2), match.group(3), match.group(4) or ""))
            continue
        match = SECTION_RE.match(raw)
        if match:
            name = re.sub(r"^ERROR at (?:setup|teardown) of ", "", match.group(1))
            current = []
            sections[name].append(current)
        elif current is not None:
            current.append(STAMP_RE.sub("", raw))
    return rows, {name: ["\n".join(body) for body in bodies] for name, bodies in sections.items()}


def _section_for(sections: dict[str, list[str]], path: str, test: str) -> str:
    bodies = sections.get(test.replace("::", "."), [])
    needle = path.replace("/", "\\")
    for body in bodies:
        if needle in body or path in body or len(bodies) == 1:
            return body
    return ""


def classify(rows, sections, rules: list[dict]) -> dict[str, dict]:
    """Assign every failure to the first rule that matches its message, traceback or file.

    A rule matches on `match` (regexes over the summary message plus the test's
    traceback section, or the message alone with scope=message) or on `files`
    (globs; an attribution by file, weaker than a traceback match). `not_tests`
    lists node ids a rule must not claim: tests shown to fail for another reason.
    """
    result: dict[str, dict] = {}
    for _kind, path, test, message in rows:
        section = _section_for(sections, path, test)
        chosen, how = "coada-lunga", "nepotrivit"
        for rule in rules:
            if f"{path}::{test}" in rule.get("not_tests", ()):
                continue
            hay = message if rule.get("scope") == "message" else message + "\n" + section
            if any(re.search(pattern, hay) for pattern in rule.get("match", [])):
                chosen, how = rule["id"], "urma"
                break
            if any(fnmatch.fnmatch(path, glob) for glob in rule.get("files", [])):
                chosen, how = rule["id"], "fisier"
                break
        bucket = result.setdefault(chosen, {"tests": 0, "by_file": collections.Counter(),
                                            "files": collections.Counter()})
        bucket["tests"] += 1
        bucket["files"][path] += 1
        if how == "fisier":
            bucket["by_file"][path] += 1
    return result


def render_lane(result: dict[str, dict], rules_doc: dict, source: str) -> str:
    meta = {}
    for rule in rules_doc["classes"]:
        meta.setdefault(rule["id"], rule)
    total = sum(bucket["tests"] for bucket in result.values())
    all_files = set()
    for bucket in result.values():
        all_files.update(bucket["files"])
    order = sorted(result, key=lambda rid: (rid == "coada-lunga", -result[rid]["tests"]))
    lines = [
        "# Banda Windows — triajul jobului `test (windows-latest)`",
        "",
        "> Generat de `python scripts/finish.py lane --log <jurnal> --write`. Nu edita de mână:",
        "> clasele, deciziile și motivele se schimbă în `windows-lane.rules.json`, apoi se regenerează.",
        "",
        f"Sursa: {source}. **{total} eșecuri în {len(all_files)} fișiere, {len(result)} clase.**",
        "",
        "O clasă primește una din trei decizii: **reparăm** codul ca să meargă pe Windows, testul e",
        "legitim **doar pe POSIX** (marcat explicit pe platformă, cu motivul scris aici), sau e",
        "**defect real** de produs. „Urmă” înseamnă că mesajul sau traceback-ul testului conține semnătura",
        "clasei; „fișier” înseamnă atribuire după fișierul de test, mai slabă, de confirmat în felie.",
        "",
        "| Clasă | Teste | Fișiere | Din care atribuite pe fișier | Decizie | Felie |",
        "|---|---:|---:|---:|---|---|",
    ]
    for rid in order:
        bucket, rule = result[rid], meta.get(rid, {})
        decision = DECISIONS.get(rule.get("decision", "netriat"), rule.get("decision", ""))
        lines.append(f"| [`{rid}`](#{rid}) | {bucket['tests']} | {len(bucket['files'])} | "
                     f"{sum(bucket['by_file'].values())} | {decision} | {rule.get('slice', '—')} |")
    absent = [rule for rid, rule in meta.items() if rid not in result]
    if absent:
        lines += ["", "## Clase fără eșecuri în această rulare", "",
                  "Regula rămâne în `windows-lane.rules.json`; o rulare fără eșecuri nu dovedește singură",
                  "că o clasă e închisă (un test instabil poate reveni).", ""]
        lines += [f"- `{rule['id']}` ({rule.get('slice', '—')}): {rule.get('title', '')}" for rule in absent]
    marked = [rule for rule in meta.values() if rule.get("mark")]
    if marked:
        lines += ["", "## Marcaje POSIX în vigoare", "",
                  "Testele de mai jos sunt sărite pe platformele unde produsul declară funcția nesuportată.",
                  "Fiecare marcaj e legat de steagul de suport al produsului, nu de numele sistemului, deci",
                  "testele rulează din nou în ziua în care produsul suportă platforma.", "",
                  "| Marcaj (`tests/platform_marks.py`) | Clasă | Teste | Motiv | Dovada că refuzul e testat |",
                  "|---|---|---:|---|---|"]
        for rule in marked:
            lines.append(f"| `{rule['mark']}` | `{rule['id']}` | {rule.get('marked', '?')} | "
                         f"{rule.get('mark_reason', '')} | {rule.get('mark_proof', '')} |")
    for rid in order:
        bucket, rule = result[rid], meta.get(rid, {})
        lines += ["", f"## {rid}", "",
                  f"**{rule.get('title', 'Eșecuri fără semnătură comună')}** — "
                  f"{bucket['tests']} teste în {len(bucket['files'])} fișiere.", ""]
        if rule.get("cause"):
            lines += [f"Cauza: {rule['cause']}", ""]
        decision = DECISIONS.get(rule.get("decision", "netriat"), "")
        lines += [f"Decizie: **{decision}**. {rule.get('reason', '')}".rstrip(), ""]
        lines.append("Fișiere: " + ", ".join(
            f"`{path.removeprefix('tests/')}` ({count})"
            for path, count in sorted(bucket["files"].items(), key=lambda kv: (-kv[1], kv[0]))))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- commands

def cmd_status(args) -> int:
    items, slices = load_queue()
    print("Itemi finish-line")
    for item in items:
        print(f"  {item['id']}  {item['state']:<28} {item['name']}")
    print("\nCoada")
    for entry in slices:
        print(f"  {entry['id']}  {entry['stare']:<14} item {entry['item']:<20} {entry['title']}")
    if args.offline:
        return 0
    print("\nCI pe main (ultima rulare completă pe push)")
    green = True
    for state in ci_state():
        green = green and state["conclusion"] == "success"
        failed = f"  picate: {', '.join(state['failed_jobs'])}" if state["failed_jobs"] else ""
        print(f"  {state['workflow']:<8} {state['conclusion']:<10} {state.get('sha', ''):<9}"
              f"{state.get('created', '')}{failed}")
    print("\nmain este", "VERDE" if green else "ROȘU")
    return 0 if green else 1


def cmd_prove(args) -> int:
    _items, slices = load_queue()
    entry = next((s for s in slices if s["id"].lower() == args.slice.lower()), None)
    if entry is None:
        raise FinishError(f"no slice {args.slice}; known: {', '.join(s['id'] for s in slices)}")
    failures = 0
    for command in proof_commands(entry):
        argv = shlex.split(command)
        if argv[0] in ("python", "python3"):
            argv[0] = sys.executable
        print(f"$ {command}", flush=True)
        if args.dry_run:
            continue
        # The argv comes from the tracked docs/finish/QUEUE.md, which the developer asked to prove.
        code = subprocess.run(argv, cwd=ROOT, check=False).returncode  # nosec B603 - no shell
        print(f"-> exit {code}", flush=True)
        failures += code != 0
    return 1 if failures else 0


def changed_paths(base: str = "origin/main") -> list[str]:
    """Tracked files this branch changes against the base, plus uncommitted and untracked ones."""
    git = shutil.which("git")
    if git is None:
        raise FinishError("git is not on PATH")
    found: list[str] = []
    for argv in (["diff", "--name-only", f"{base}...HEAD"], ["diff", "--name-only", "HEAD"],
                 ["ls-files", "--others", "--exclude-standard"]):
        done = subprocess.run([git, *argv], cwd=ROOT, capture_output=True, text=True,  # nosec B603
                              encoding="utf-8", errors="replace", check=False)
        if done.returncode != 0:
            raise FinishError(f"git {' '.join(argv)} failed: {done.stderr.strip()}")
        found += [line.strip() for line in done.stdout.splitlines() if line.strip()]
    return sorted(set(found))


_MEGA_HUB_EXCLUSIONS = frozenset({
    "agents/web.py",
    "serve.py",
    "agents/core/orchestrator.py",
    "agents/core/app_state.py",
    "agents/core/config.py",
})


def tests_for(
    paths: list[str],
    modules: dict[str, dict],
    *,
    depth: int = 2,
) -> tuple[list[str], list[str]]:
    """Test files the code graph ties to these paths (up to *depth* caller hops), and unknown paths.

    A changed test file is its own answer. A module answers with the tests that import it
    directly, plus (when ``depth >= 2``) tests of non-hub caller modules that import it.
    """
    tests: set[str] = set()
    unknown: list[str] = []
    for raw in paths:
        path = raw.replace("\\", "/")
        name = path.rsplit("/", 1)[-1]
        if path.startswith("tests/") and name.startswith("test_") and name.endswith(".py"):
            tests.add(path)
        elif path in modules:
            tests.update(modules[path].get("tst", ()))
            if depth >= 2:
                visited = {path}
                frontier = [path]
                for hop in range(1, max(1, min(4, depth))):
                    next_frontier: list[str] = []
                    for mod_name in frontier:
                        for caller in modules.get(mod_name, {}).get("by", ()):
                            if caller in visited or caller not in modules or caller in _MEGA_HUB_EXCLUSIONS:
                                continue
                            visited.add(caller)
                            c_info = modules[caller]
                            tests.update(c_info.get("tst", ()))
                            if hop + 1 < depth and len(c_info.get("by", ())) <= 40:
                                next_frontier.append(caller)
                    frontier = next_frontier
                    if not frontier:
                        break
        elif path.endswith(".py") and not path.startswith("tests/"):
            unknown.append(path)
    return sorted(tests), unknown


def _fallback_tests_for_unknown(unknown: list[str], root: Path = ROOT) -> list[str]:
    """Fast stem-match fallback when a brand-new module is not in docs/ai_graph.json yet."""
    tests_dir = root / "tests"
    if not unknown or not tests_dir.is_dir():
        return []
    found: set[str] = set()
    stems = {Path(p).stem for p in unknown if Path(p).stem and Path(p).stem != "__init__"}
    if not stems:
        return []
    for candidate in tests_dir.glob("test_*.py"):
        cname = candidate.stem
        if any(cname == f"test_{stem}" or cname.startswith(f"test_{stem}_") for stem in stems):
            found.add(f"tests/{candidate.name}")
    return sorted(found)


def cmd_tests_for(args) -> int:
    if not GRAPH.is_file():
        raise FinishError(f"{GRAPH.relative_to(ROOT).as_posix()} is missing; run `python scripts/ai_graph.py build`")
    modules = json.loads(GRAPH.read_text(encoding="utf-8"))["modules"]
    paths = args.paths or changed_paths(args.base)
    depth = getattr(args, "depth", 2)
    direct_only, _ = tests_for(paths, modules, depth=1)
    tests, unknown = tests_for(paths, modules, depth=depth)
    fallback = _fallback_tests_for_unknown(unknown, ROOT)
    all_tests = sorted(set(tests) | set(fallback))
    existing = [test for test in all_tests if (ROOT / test).is_file()]
    for path in unknown:
        print(f"# not in the graph (new file, or the graph is older than it): {path}", file=sys.stderr)
    transitive_added = len(set(tests) - set(direct_only))
    if depth <= 1 or transitive_added == 0:
        print("# direct importers only; a refusal reached through another module is not listed", file=sys.stderr)
    else:
        print(
            f"# includes transitive caller tests up to depth={depth} "
            f"({len(direct_only)} direct + {transitive_added} via callers)",
            file=sys.stderr,
        )
    if not existing:
        print("# no test file found for these paths", file=sys.stderr)
        return 0
    command = ["python", "-m", "pytest", *existing, "-q", "-p", "no:cacheprovider"]
    print(shlex.join(command), flush=True)
    if not args.run:
        return 0
    # The file list comes from the tracked code graph and git's own list of changed files.
    return subprocess.run([sys.executable, *command[1:]], cwd=ROOT, check=False).returncode  # nosec B603


def cmd_counters(args) -> int:
    if args.log:
        log_text = Path(args.log).read_text(encoding="utf-8", errors="replace")
    else:
        run_id = args.run
        if not run_id:
            runs = json.loads(gh(["run", "list", "--workflow", "ci.yml", "--branch", "main",
                                  "--event", "push", "--status", "completed", "--limit", "1",
                                  "--json", "databaseId"]))
            if not runs:
                raise FinishError("no completed ci.yml run on main")
            run_id = runs[0]["databaseId"]
        jobs = json.loads(gh(["run", "view", str(run_id), "--json", "jobs"]))["jobs"]
        job = next((j for j in jobs if j["name"] == "test (ubuntu-latest)"), None)
        if job is None:
            raise FinishError(f"run {run_id} has no 'test (ubuntu-latest)' job")
        log_text = gh_job_logs(job["databaseId"])
    count = measured_backend_count(log_text)
    before = STATUS_JSON.read_text(encoding="utf-8")
    after = set_tracked_backend(before, count)
    print(f"backend test count measured by CI: {count}")
    if after == before:
        print("project-status.json already agrees")
    elif args.check:
        print("project-status.json disagrees (run without --check to write it)")
        return 1
    else:
        STATUS_JSON.write_text(after, encoding="utf-8", newline="\n")
        print("project-status.json updated")
    if args.check or args.no_sync:
        return 0
    return subprocess.run(  # nosec B603 - this interpreter, a tracked script, fixed argv
        [sys.executable, str(ROOT / "scripts" / "status_sync.py"), "--reuse-test-counts"],
        cwd=ROOT, check=False).returncode


def cmd_lane(args) -> int:
    if args.log:
        text = Path(args.log).read_text(encoding="utf-8", errors="replace")
        source = args.source or f"jurnalul `{Path(args.log).name}`"
    else:
        text = gh_job_logs(args.job)
        source = args.source or f"jobul {args.job}"
    rules_doc = json.loads(LANE_RULES.read_text(encoding="utf-8"))
    rows, sections = parse_job_log(text)
    if not rows:
        raise FinishError("the log has no pytest failure summary (is this a green run?)")
    result = classify(rows, sections, rules_doc["classes"])
    if args.write:
        LANE_DOC.write_text(render_lane(result, rules_doc, source), encoding="utf-8", newline="\n")
        print(f"wrote {LANE_DOC.relative_to(ROOT)}")
    for rid, bucket in sorted(result.items(), key=lambda kv: -kv[1]["tests"]):
        print(f"{bucket['tests']:5d}  {len(bucket['files']):3d} fișiere  {rid}")
    print(f"{sum(b['tests'] for b in result.values()):5d}  total")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="items, queue and CI state on main")
    status.add_argument("--offline", action="store_true", help="skip the GitHub CI lookup")
    status.set_defaults(func=cmd_status)
    prove = sub.add_parser("prove", help="run exactly the proof commands of one slice")
    prove.add_argument("slice")
    prove.add_argument("--dry-run", action="store_true", help="print the commands only")
    prove.set_defaults(func=cmd_prove)
    counters = sub.add_parser("counters", help="align project-status.json with CI's count")
    counters.add_argument("--run", help="ci.yml run id (default: latest completed on main)")
    counters.add_argument("--log", help="read a saved ubuntu job log instead of calling gh")
    counters.add_argument("--check", action="store_true", help="report drift, write nothing")
    counters.add_argument("--no-sync", action="store_true", help="do not run status_sync.py")
    counters.set_defaults(func=cmd_counters)
    tests = sub.add_parser("tests-for", help="tests the code graph ties to changed files")
    tests.add_argument("paths", nargs="*", help="repository paths (default: everything this branch changes)")
    tests.add_argument("--base", default="origin/main", help="branch to compare with")
    tests.add_argument("--depth", type=int, default=2, help="caller hop depth in code graph (default: 2)")
    tests.add_argument("--run", action="store_true", help="run them instead of printing the command")
    tests.set_defaults(func=cmd_tests_for)
    lane = sub.add_parser("lane", help="triage a windows job log into root-cause classes")
    source = lane.add_mutually_exclusive_group(required=True)
    source.add_argument("--log", help="a saved `test (windows-latest)` job log")
    source.add_argument("--job", help="job id to fetch with gh")
    lane.add_argument("--source", help="how the document names its source")
    lane.add_argument("--write", action="store_true", help="rewrite docs/finish/windows-lane.md")
    lane.set_defaults(func=cmd_lane)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FinishError as exc:
        print(f"finish: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
