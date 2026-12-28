"""The verification evidence ledger: what a check actually proved, per session and project.

Hermes keeps a passive ledger (``agent/verification_evidence.py``) of the verify commands
the agent ran in a code workspace and their result, and marks it stale when code is
edited. This is Nerva's ledger, written for Nerva's execution model, where a command and
an edit both run *after* an approval and outside the turn that asked:

* **Passive.** It runs nothing and blocks nothing. A row is written when an approved
  ``terminal_run`` finished (``autonomy_coordinator._rpc_terminal_run`` calls
  :func:`record_terminal` with the redacted result; for a program in the background,
  ``process_commands.note_check`` when it ends) and its command is a check: one of the
  project's verify commands (:func:`.project.verify_commands`), another known check
  program, or a script named ``nerva-verify-…`` (:func:`classify_other`). A check that
  could not start is a row too (``error``). An approved ``file_write``/``file_patch``/
  ``file_delete`` marks the project edited (:func:`mark_edited`).
* **Attributed.** The session is the one whose turn queued the call (:func:`note_task`,
  called at intake). A call queued before a restart has no session and counts for the
  project only.
* **Classified like Hermes.** The command is matched against the canonical commands
  with the same equivalences (``npm test`` = ``npm run test``, ``python3 -m pytest`` =
  ``pytest``, ``./scripts/x.sh`` = ``bash scripts/x.sh``); trailing arguments that name
  a file or test make it ``targeted``, otherwise ``full``. Kind: test, lint, typecheck,
  build, format or check, from the command's words. A check that is not one of the
  project's own is ``adhoc`` and a run of the owner's ``verify.before_stop`` program is
  ``hook``: both are kept, and neither ever stands for the project's checks.
* **A failure stays open** until the same check passes (:func:`open_failure`): another
  check that passes, or one test of a suite that failed, does not close it.
* **Not back-dated.** Each row carries the hash of the row before it (``row_hash`` over
  ``prev_hash`` and its fields) and, when the hub's signed intent log is available, the
  hash of the intent-log entry that anchored it (``audit_hash``, action
  ``verify.evidence``). :func:`verify_chain` re-checks both.
* **Bounded.** At most :data:`MAX_EVENTS` rows (oldest pruned), 200 changed paths per
  project and session, 1 200 characters of output tail, already redacted by the runner.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from typing import Any

from agents.core.persistence.shared_file import one_writer
from agents.core.security.store_seal import SealedConnection

logger = logging.getLogger("jarvis.verify.evidence")

MAX_EVENTS = 5_000
MAX_CHANGED_PATHS = 200
MAX_OUTPUT_CHARS = 1_200
MAX_TASKS = 512
#: Turn-end nudges for one generation of edits (a new edit starts a new generation).
MAX_NUDGES = 2

_lock = threading.Lock()
_tasks: OrderedDict[int, str] = OrderedDict()
_db_override: Path | None = None

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at REAL NOT NULL,
        session_id TEXT NOT NULL,
        task_id INTEGER,
        root TEXT NOT NULL,
        cwd TEXT NOT NULL,
        command TEXT NOT NULL,
        canonical TEXT NOT NULL,
        kind TEXT NOT NULL,
        scope TEXT NOT NULL,
        status TEXT NOT NULL,
        exit_code INTEGER NOT NULL,
        output_tail TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        row_hash TEXT NOT NULL,
        audit_hash TEXT NOT NULL DEFAULT '',
        tree TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_events_root ON events(root, id DESC)",
    """CREATE TABLE IF NOT EXISTS state (
        session_id TEXT NOT NULL,
        root TEXT NOT NULL,
        last_edit_at REAL,
        changed_paths TEXT NOT NULL DEFAULT '[]',
        nudges INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, root)
    )""",
    # What the turn's end still owes (``stop.py``). ``heard``: the newest failed check this
    # conversation was told about. ``edited_at``/``changed_paths``: the edits the owner's
    # ``verify.before_stop`` programs have not let pass; ``holds`` and ``held_by``: how often
    # one held them, and which.
    """CREATE TABLE IF NOT EXISTS gates (
        session_id TEXT NOT NULL,
        root TEXT NOT NULL,
        heard INTEGER NOT NULL DEFAULT 0,
        edited_at REAL,
        changed_paths TEXT NOT NULL DEFAULT '[]',
        holds INTEGER NOT NULL DEFAULT 0,
        held_by TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (session_id, root)
    )""",
)

#: A script somebody wrote to check one change (Hermes: ``hermes-verify-…``). The name is how
#: it is told from any other script; it is no part of the project, so neither writing nor
#: removing it changes what was proved.
_SCRIPT_RE = re.compile(r"(?:nerva|hermes)-(?:verify|ad-hoc)-[A-Za-z0-9_.-]+")

# Prose/data with nothing to verify (Hermes ``_NON_CODE_VERIFY_*``).
NON_CODE_EXTENSIONS = frozenset({".md", ".markdown", ".mdx", ".rst", ".txt", ".text", ".adoc", ".asciidoc",
                                 ".org", ".log", ".csv", ".tsv"})
NON_CODE_NAMES = frozenset({"license", "licence", "notice", "authors", "contributors", "changelog", "codeowners"})
_INTERPRETER_RE = re.compile(r"^(python|python3|py|node|bash|sh|ruby|perl)(?:[0-9]+(?:\.[0-9]+)*)?(?:\.exe)?$",
                             re.IGNORECASE)
_PY_FLAG_RE = re.compile(r"^-(?:[IBuEsSOd]+|3(?:\.\d+)?)$")
_PYTEST_SPELLINGS = (["python", "-m", "pytest"], ["uv", "run", "pytest"], ["poetry", "run", "pytest"],
                     ["pipenv", "run", "pytest"])
_TARGET_EXTENSIONS = (".py", ".js", ".jsx", ".ts", ".tsx", ".rs", ".go", ".java")
_TARGET_PREFIXES = ("test_", "tests", "spec", "__tests__")
_KIND_WORDS = (
    (frozenset({"lint", "eslint", "ruff", "flake8", "pylint"}), "lint"),
    (frozenset({"typecheck", "tsc", "mypy", "pyright"}), "typecheck"),
    (frozenset({"build", "compile", "package"}), "build"),
    (frozenset({"fmt", "format"}), "format"),
)


# ── storage ─────────────────────────────────────────────────────────────────

def db_path() -> Path:
    if _db_override is not None:
        return _db_override
    from agents.core.paths import data_path

    return data_path("verify", "evidence.db")


def set_db_path(path: Path | None) -> None:
    """Point the ledger at another file (tests)."""
    global _db_override
    _db_override = Path(path) if path is not None else None


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5, factory=SealedConnection)
    conn.row_factory = sqlite3.Row
    for ddl in _SCHEMA:
        conn.execute(ddl)
    if not _has_tree(conn):     # a ledger written before the fingerprint column
        with one_writer(conn):
            if not _has_tree(conn):
                conn.execute("ALTER TABLE events ADD COLUMN tree TEXT NOT NULL DEFAULT ''")
    return conn


def _has_tree(conn: sqlite3.Connection) -> bool:
    return "tree" in {row[1] for row in conn.execute("PRAGMA table_info(events)")}


# ── the project's file fingerprint ──────────────────────────────────────────

#: Folders a build or a test run writes into, and the VCS's own: never part of the fingerprint.
_TREE_SKIP = frozenset({".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
                        ".mypy_cache", ".ruff_cache", ".tox", ".nox", "dist", "build", "target", ".next",
                        ".turbo", ".cache", "coverage", "htmlcov", ".gradle", ".hermes"})
MAX_TREE_ENTRIES = 20_000


def tree_fingerprint(root: str) -> str:
    """A hash of every source file's path, size and modification time under *root*, or ''
    when the tree is too large to walk (then nothing counts as unchanged). An edit from
    anywhere — a terminal command, the owner's editor, a ``git pull`` — changes it."""
    import os

    digest = hashlib.sha256()
    seen = 0
    for here, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _TREE_SKIP and not d.endswith(".egg-info"))
        for name in sorted(files):
            seen += 1
            if seen > MAX_TREE_ENTRIES:
                return ""
            path = os.path.join(here, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if (name.endswith((".pyc", ".pyo")) or name in {".coverage", "junit.xml"}
                    or _SCRIPT_RE.fullmatch(name)):
                continue
            rel = os.path.relpath(path, root)
            digest.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


# ── task → session ──────────────────────────────────────────────────────────

def _current_session() -> str:
    try:
        from agents.core.llm.request_context import current_session

        return str(current_session() or "")
    except Exception:  # noqa: BLE001
        return ""


def note_task(task_id: object, session: str | None = None) -> None:
    """A gated call (terminal_run, file_write, file_delete) was queued in this turn: what it
    does once approved counts for the turn's session."""
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        return
    sid = str(session if session is not None else _current_session())
    if not sid:
        return
    with _lock:
        _tasks[task_id] = sid
        _tasks.move_to_end(task_id)
        while len(_tasks) > MAX_TASKS:
            _tasks.popitem(last=False)


def task_session(task_id: object) -> str:
    with _lock:
        return _tasks.get(task_id, "") if isinstance(task_id, int) else ""


# ── classification ──────────────────────────────────────────────────────────

def _tokens(command: str) -> list[str]:
    try:
        return [t for t in shlex.split(command) if t]
    except ValueError:
        return []


def _strip_prefix(tokens: list[str]) -> list[str]:
    """Drop ``env``, ``VAR=value`` assignments, ``command``/``time`` and ``timeout <n>``."""
    i = 1 if tokens and tokens[0] == "env" else 0
    while i < len(tokens) and "=" in tokens[i] and not tokens[i].startswith("-"):
        i += 1
    while i < len(tokens):
        if tokens[i] in {"command", "time", "noglob"}:
            i += 1
        elif tokens[i] == "timeout" and i + 1 < len(tokens) and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", tokens[i + 1]):
            i += 2
        else:
            break
    return tokens[i:]


def _normalize(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = re.sub(r"^(?:\./)+", "", tokens[i])
        name = token.replace("\\", "/").rsplit("/", 1)[-1]
        match = _INTERPRETER_RE.match(name)
        family = None
        if match:
            family = re.sub(r"[0-9.]+$", "", match.group(1).lower())
            family = "python" if family == "py" else family
        out.append(family or token)
        i += 1
        if family == "python":
            while i < len(tokens) and _PY_FLAG_RE.match(tokens[i]):
                i += 1
    return out


def _needles(canonical: list[str]) -> list[list[str]]:
    found = [canonical]
    if len(canonical) >= 3 and canonical[1] == "run" and canonical[0] in {"npm", "pnpm", "yarn", "bun"}:
        found.append([canonical[0], canonical[2]])
    if len(canonical) == 1 and "/" in canonical[0]:
        found += [["bash", canonical[0]], ["sh", canonical[0]]]
    if canonical == ["pytest"]:
        found += [list(s) for s in _PYTEST_SPELLINGS]
    return found


def _looks_like_target(arg: str) -> bool:
    return bool(arg) and not arg.startswith("-") and "=" not in arg and (
        any(m in arg for m in ("/", "\\", "::")) or arg.endswith(_TARGET_EXTENSIONS)
        or arg.startswith(_TARGET_PREFIXES))


#: Options that choose a part of the tests: a pass of such a run says nothing about the rest.
PART_ARGS = frozenset({"-k", "-m", "--lf", "--last-failed", "--sw", "--stepwise", "--ignore", "--ignore-glob", "--deselect", "-t",
                       "--testNamePattern", "--testPathPattern", "--testPathPatterns", "--testPathIgnorePatterns", "--related",
                       "--findRelatedTests", "--changed", "--changedSince", "--onlyChanged", "--onlyFailures", "-g", "--grep",
                       "--fgrep", "-run", "-skip", "-short", "--skip", "--filter", "--exclude", "--shard"})
#: Options without a value: a bare word after one of them is a name, not its value.
_NO_VALUE = frozenset({"--", "-q", "-v", "-vv", "-x", "-s", "--quiet", "--verbose", "--release"})


def _is_part(spelled: list[str], trailing: list[str]) -> bool:
    """Whether the arguments after a verify command make it check a part of the project."""
    if any(map(_looks_like_target, trailing)):
        return True
    if spelled[:1] == ["make"]:         # its options choose no tests, and a word is one more target
        return False
    for before, arg in zip(["--", *trailing], trailing, strict=False):
        if (arg.split("=", 1)[0] in PART_ARGS or "pytest" in spelled and re.match(r"-[km]\w", arg)
                or before in _NO_VALUE and arg != "." and "=" not in arg and not arg.startswith("-")):
            return True
    return False


def kind_for(canonical: str) -> str:
    words = set(re.split(r"[\s:/._-]+", canonical.lower()))
    kind = next((k for group, k in _KIND_WORDS if words & group), None)
    return kind or ("check" if "check" in words and "test" not in words else "test")


#: Arguments that make a verify command check nothing (print a version, list or collect
#: tests, a dry run): such a run is never evidence.
WEAK_ARGS = frozenset({"--version", "-V", "--help", "-h", "--collect-only", "--co", "--setup-plan", "--fixtures",
                       "--markers", "--listTests", "--list", "--list-tests", "--showConfig", "--no-run",
                       "--dry-run"})
#: ``make``'s own no-op modes (``-n`` is a real option elsewhere: pytest-xdist's worker count).
MAKE_WEAK_ARGS = frozenset({"-n", "--just-print", "--recon", "-q", "--question", "--dry-run", "-p",
                            "--print-data-base"})


def classify(command: str, canonical_commands: list[str]) -> tuple[str, str, str] | None:
    """``(canonical, kind, scope)`` when *command* runs one of *canonical_commands* and
    actually checks something (see :data:`WEAK_ARGS`)."""
    candidate = _normalize(_strip_prefix(_tokens(command)))
    if not candidate:
        return None
    # The longest first: a command that is one of them as a whole is not a part of a shorter one.
    for canonical in sorted(canonical_commands, key=lambda c: -len(_tokens(c))):
        needle = [re.sub(r"^(?:\./)+", "", t) for t in _tokens(canonical)]
        if not needle:
            continue
        for spelling in _needles(needle):
            spelled = _normalize(spelling)
            if candidate[: len(spelled)] == spelled:
                trailing = candidate[len(spelled):]
                weak = WEAK_ARGS | (MAKE_WEAK_ARGS if spelled[:1] == ["make"] else frozenset())
                # make's no-op flags may stand before the target too (``make -n test``).
                checked = candidate[1:] if spelled[:1] == ["make"] else trailing
                if any(arg in weak or arg.split("=", 1)[0] in weak for arg in checked):
                    return None
                scope = "targeted" if _is_part(spelled, trailing) else "full"
                return canonical, kind_for(canonical), scope
    return None


#: Programs that only check, whatever follows them (``WEAK_ARGS`` aside).
_CHECK_PROGRAMS = {
    **dict.fromkeys(("pytest", "tox", "nox", "unittest", "doctest", "jest", "vitest", "mocha", "ava", "rspec", "phpunit",
                     "ctest"), "test"),
    **dict.fromkeys(("mypy", "pyright", "basedpyright", "tsc", "vue-tsc"), "typecheck"),
    **dict.fromkeys(("flake8", "pylint", "eslint", "stylelint", "shellcheck", "hadolint", "golangci-lint"), "lint"),
}
#: Programs that check when this word follows them.
_CHECK_VERBS = {
    ("ruff", "check"): "lint", ("biome", "check"): "lint", ("biome", "lint"): "lint", ("playwright", "test"): "test",
    ("cargo", "test"): "test", ("cargo", "nextest"): "test", ("cargo", "clippy"): "lint", ("cargo", "check"): "check",
    ("cargo", "build"): "build", ("go", "test"): "test", ("go", "vet"): "lint", ("go", "build"): "build",
    ("deno", "test"): "test", ("deno", "lint"): "lint", ("deno", "check"): "typecheck", ("node", "--test"): "test",
    ("dotnet", "test"): "test", ("dotnet", "build"): "build", ("swift", "test"): "test", ("swift", "build"): "build",
    ("mix", "test"): "test", ("mvn", "test"): "test", ("mvn", "verify"): "test", ("mvn", "package"): "build",
    ("gradle", "test"): "test", ("gradle", "check"): "check", ("gradle", "build"): "build",
    ("gradlew", "test"): "test", ("gradlew", "check"): "check", ("gradlew", "build"): "build",
}
#: Formatters check only with this option; without it they rewrite the files.
_CHECK_FORMATS = {"ruff": "--check", "black": "--check", "prettier": "--check", "cargo": "--check"}
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_LAUNCHERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("hatch", "run"), ("pdm", "run"), ("bundle", "exec"),
              ("pnpm", "exec"), ("yarn", "exec"), ("npx",), ("bunx",), ("python", "-m"))
_LAUNCHER_FLAGS = frozenset({"--yes", "-y", "--no-install"})
_RUNS_A_SCRIPT = frozenset({"python", "node", "bash", "sh", "zsh", "ruby", "perl", "tsx", "ts-node", "php", "bun", "deno", "go",
                            "pwsh", "powershell"})
#: Options before a script: these take the next word, and these run other code or only parse the script.
_SCRIPT_OPTION_VALUE = re.compile(r"-[XWr]|-[eux]*o|--(?:import|require|loader|env-file)|-ExecutionPolicy")
_NO_SCRIPT_RUN = re.compile(r"-[a-z]*[cmnlp]|-e|--(?:check|eval|print)|-Command", re.IGNORECASE)


def _script_run(program: str, rest: list[str]) -> str:
    """The script that *program* runs with these arguments, or ''."""
    if program in {"bun", "deno", "go"} and rest[:1] == ["run"]:
        rest = rest[1:]
    while rest and rest[0].startswith("-"):
        if _NO_SCRIPT_RUN.fullmatch(rest[0]) and not (program in {"bash", "sh", "zsh"} and rest[0] == "-e"):
            return ""
        rest = rest[2 if _SCRIPT_OPTION_VALUE.fullmatch(rest[0]) else 1:]
    return rest[0] if rest else ""


def _program(token: str) -> str:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(?:exe|cmd|bat)$", "", name)


def classify_other(command: str) -> tuple[str, str] | None:
    """``(what it is called, kind)`` when *command* is a check without being one of the
    project's own: a known check program, a package script or make target named like one, or
    a script named ``nerva-verify-…``. The list is closed: a command that is not on it is
    not a check, whatever its words say."""
    from .project import VERIFY_TARGETS

    tokens = _normalize(_strip_prefix(_tokens(command)))
    called = " ".join(command.split())[:300]
    for launcher in _LAUNCHERS:
        if tuple(tokens[: len(launcher)]) == launcher:
            tokens = tokens[len(launcher):]
            while tokens and tokens[0] in _LAUNCHER_FLAGS:
                tokens = tokens[1:]
            tokens = _normalize(tokens)
            break
    if not tokens:
        return None
    script = tokens[0]
    if _program(script) in _RUNS_A_SCRIPT:
        script = _script_run(_program(script), tokens[1:])
    if _SCRIPT_RE.fullmatch(script.replace("\\", "/").rsplit("/", 1)[-1]):
        return called, "check"
    program, rest = _program(tokens[0]), tokens[1:]
    weak = WEAK_ARGS | (MAKE_WEAK_ARGS if program == "make" else frozenset())
    if any(arg in weak or arg.split("=", 1)[0] in weak for arg in rest):
        return None
    if program in _CHECK_PROGRAMS:
        return called, _CHECK_PROGRAMS[program]
    if rest and (program, rest[0]) in _CHECK_VERBS:
        return called, _CHECK_VERBS[program, rest[0]]
    if _CHECK_FORMATS.get(program) in rest and (program in {"black", "prettier"} or rest[0] in {"format", "fmt"}):
        return called, "format"
    named = rest[1:] if program in _SCRIPT_RUNNERS and rest[:1] == ["run"] else rest
    if (named and (program in _SCRIPT_RUNNERS or program == "make")
            and re.split(r"[:._-]", named[0])[0] in VERIFY_TARGETS):
        return called, kind_for(named[0])
    return None


def is_code_path(raw: object) -> bool:
    path = Path(str(raw or ""))
    if not path.name or _SCRIPT_RE.fullmatch(path.name):
        return False
    suffix = path.suffix.lower()
    return not (suffix in NON_CODE_EXTENSIONS or (not suffix and path.name.lower() in NON_CODE_NAMES))


# ── writing ─────────────────────────────────────────────────────────────────

_FIELDS = ("created_at", "session_id", "task_id", "root", "cwd", "command", "canonical", "kind", "scope",
           "status", "exit_code", "output_tail", "tree")


def _row_hash(prev_hash: str, row: dict[str, Any]) -> str:
    body = json.dumps({k: row[k] for k in _FIELDS}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{prev_hash}|{body}".encode()).hexdigest()


def _tail(result: dict) -> str:
    text = "\n".join(str(result.get(k) or "") for k in ("stdout", "stderr") if result.get(k))
    text = text.strip()
    return text[-MAX_OUTPUT_CHARS:]


def _insert(row: dict[str, Any], audit=None) -> dict[str, Any]:
    with _lock, closing(_connect()) as conn:
        last = conn.execute("SELECT row_hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
        prev = last["row_hash"] if last is not None else ""
        row = {**row, "prev_hash": prev}
        row["row_hash"] = _row_hash(prev, row)
        audit_hash = ""
        if audit is not None:
            try:
                entry = audit.record(
                    actor="verify", action="verify.evidence",
                    why=f"{row['status']}: {row['canonical']}"[:200],
                    metadata={"root": row["root"], "session_id": row["session_id"], "kind": row["kind"],
                              "scope": row["scope"], "exit_code": row["exit_code"], "row_hash": row["row_hash"]})
                audit_hash = str((entry or {}).get("entry_hash") or "")
            except Exception:  # noqa: BLE001 — an anchor that fails leaves the row unanchored
                logger.warning("verify evidence: intent-log anchor failed", exc_info=True)
        row["audit_hash"] = audit_hash
        cols = (*_FIELDS, "prev_hash", "row_hash", "audit_hash")
        cur = conn.execute(f"INSERT INTO events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",  # nosec B608 - fixed column names
                           tuple(row[c] for c in cols))
        row["id"] = int(cur.lastrowid or 0)
        if row["status"] == "passed" and row["scope"] == "full":
            # A full passing check proves the project for every session that edited it, except
            # one whose own check failed and did not pass since.
            edited = conn.execute("SELECT session_id FROM state WHERE root = ? AND last_edit_at <= ?",
                                  (row["root"], row["created_at"])).fetchall()
            for (session,) in edited:
                if _open_failure(conn, row["root"], session=session) is None:
                    conn.execute("UPDATE state SET changed_paths = '[]', nudges = 0, last_edit_at = NULL "
                                 "WHERE root = ? AND session_id = ?", (row["root"], session))
        count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        if count > MAX_EVENTS:
            conn.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY id LIMIT ?)",
                         (count - MAX_EVENTS,))
        conn.commit()
    return row


#: An approved command that never became a process. Any other answer without an exit code is
#: a refusal of the hub (nothing was tried) or a program that goes on in the background.
_NOT_STARTED = frozenset({"executable_not_found", "executable_not_permitted", "spawn_failed"})
#: The exit code a row carries when there is none: the program did not start or was killed.
NO_EXIT_CODE = -1


def record_terminal(task_id: object, args: dict, result: dict, *, audit=None, now: float | None = None,
                    scope=None) -> dict[str, Any] | None:
    """Record an approved ``terminal_run`` that finished, or could not start, when its command
    is a check. Returns the row, or None (not a check / nothing was tried)."""
    from .project import facts_for, folder_of, load_recipe, verify_commands

    if not isinstance(args, dict) or not isinstance(result, dict):
        return None
    command = args.get("command")
    exit_code, reason, status = result.get("exit_code"), result.get("reason"), ""
    said = _tail(result)
    if reason in _NOT_STARTED:
        exit_code, status, said = NO_EXIT_CODE, "error", f"It did not run: {reason}"
    elif reason == "timeout":
        said = said or "It was ended at its time limit."
    elif reason == "stopped":
        exit_code, status = NO_EXIT_CODE, "error"
        said = f"{said}\nIt was stopped before it ended.".strip()
    cwd = args.get("cwd") or result.get("cwd")
    if (not isinstance(command, str) or not command.strip() or isinstance(exit_code, bool)
            or not isinstance(exit_code, int) or not cwd):
        return None
    facts = facts_for(cwd, scope)
    if facts is None:
        return None
    try:
        recipe, _source = load_recipe(Path(facts.root))
    except Exception:  # noqa: BLE001 — a recipe that cannot be read only narrows the match
        recipe = None
    commands = verify_commands(facts, recipe)
    match = classify(command, commands)
    if match is None:
        other = classify_other(command)
        if other is None:
            return None
        match = (*other, "adhoc")
    canonical, kind, scope_name = match
    with _lock:
        session = _tasks.pop(task_id, "") if isinstance(task_id, int) else ""
    row = {
        "created_at": float(now if now is not None else time.time()), "session_id": session,
        "task_id": task_id if isinstance(task_id, int) and not isinstance(task_id, bool) else None,
        "root": facts.root, "cwd": folder_of(cwd, scope), "command": command[:1000], "canonical": canonical,
        "kind": kind, "scope": scope_name, "status": status or ("passed" if exit_code == 0 else "failed"),
        "exit_code": exit_code, "output_tail": said, "tree": tree_fingerprint(facts.root),
    }
    return _insert(row, audit)


def record_hook(session: str, root: str, run: dict, *, audit=None, now: float | None = None) -> dict[str, Any]:
    """One run of the owner's ``verify.before_stop`` program (``hooks.runner.before_stop``): it
    let the answer pass, held it, or could not say."""
    status = "failed" if run["held"] else "passed" if run["outcome"] == "ok" else "error"
    code = run.get("exit_code")
    said = str(run.get("message") or run.get("reason") or "")
    return _insert({
        "created_at": float(now if now is not None else time.time()), "session_id": session, "task_id": None,
        "root": root, "cwd": root, "command": str(run["command"])[:1000], "canonical": str(run["name"])[:300],
        "kind": "hook", "scope": "hook", "status": status, "exit_code": code if isinstance(code, int) else NO_EXIT_CODE,
        "output_tail": said[-MAX_OUTPUT_CHARS:], "tree": tree_fingerprint(root),
    }, audit)


def record_start(record: dict, tail: str, *, audit=None, now: float | None = None, scope=None) -> dict[str, Any] | None:
    """H023: a program in the background (``environments/processes``) answered on its port, or ended before
    it did. Recorded when it was started as its project's app, or is the start command of the recipe now; it
    proves that the project starts and nothing about its tests, so it is never a full check."""
    from .project import facts_for, load_recipe

    root = record.get("project") or ""
    if not root:
        facts = facts_for(record["cwd"], scope)
        recipe = load_recipe(Path(facts.root))[0] if facts is not None else None
        if recipe is None or not recipe.start or _tokens(recipe.start) != _tokens(record["command"]):
            return None
        root = facts.root
    with _lock:
        session = _tasks.pop(record["task_id"], "")
    answered = bool(record["ready_at"])
    code = record["exit_code"]
    return _insert({
        "created_at": float(now if now is not None else time.time()), "session_id": session, "task_id": record["task_id"],
        "root": root, "cwd": record["cwd"], "command": record["command"][:1000], "canonical": record["command"][:1000],
        "kind": "start", "scope": "start", "status": "passed" if answered else "failed",
        "exit_code": 0 if answered else code if isinstance(code, int) and code else 1,
        "output_tail": tail[-MAX_OUTPUT_CHARS:], "tree": tree_fingerprint(root),
    }, audit)


def mark_edited(task_id: object, path: object, *, now: float | None = None, scope=None) -> dict[str, Any] | None:
    """An approved write or delete changed *path*: the project's evidence is stale for the
    session whose turn queued it."""
    from .project import workspace_root

    if not path:
        return None
    found = workspace_root(str(path), scope)
    if found is None:
        return None
    root = str(found[0])
    with _lock:
        session = _tasks.pop(task_id, "") if isinstance(task_id, int) else ""
    if _SCRIPT_RE.fullmatch(Path(str(path)).name):
        return None
    edited_at = float(now if now is not None else time.time())
    with _lock, closing(_connect()) as conn:
        row = conn.execute("SELECT changed_paths FROM state WHERE session_id = ? AND root = ?",
                           (session, root)).fetchone()
        try:
            existing = json.loads(row["changed_paths"]) if row is not None else []
        except ValueError:
            existing = []
        merged = sorted(set(existing) | {str(path)})[-MAX_CHANGED_PATHS:]
        conn.execute(
            "INSERT INTO state (session_id, root, last_edit_at, changed_paths, nudges) VALUES (?, ?, ?, ?, 0) "
            "ON CONFLICT(session_id, root) DO UPDATE SET last_edit_at = excluded.last_edit_at, "
            "changed_paths = excluded.changed_paths, nudges = 0",
            (session, root, edited_at, json.dumps(merged)))
        if session and is_code_path(path):
            owed = conn.execute("SELECT changed_paths FROM gates WHERE session_id = ? AND root = ?",
                                (session, root)).fetchone()
            paths = sorted({*(_paths(owed["changed_paths"]) if owed is not None else ()), str(path)})[-MAX_CHANGED_PATHS:]
            conn.execute(
                "INSERT INTO gates (session_id, root, edited_at, changed_paths) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id, root) DO UPDATE SET edited_at = excluded.edited_at, "
                "changed_paths = excluded.changed_paths, holds = 0, held_by = ''",
                (session, root, edited_at, json.dumps(paths)))
        conn.commit()
    return {"session_id": session, "root": root, "last_edit_at": edited_at, "changed_paths": merged}


# ── reading ─────────────────────────────────────────────────────────────────

def _paths(raw: str) -> list[str]:
    try:
        return [p for p in json.loads(raw) if isinstance(p, str)]
    except (TypeError, ValueError):
        return []


def _open_failure(conn, root: str, *, session: str | None = None, tree: str = "") -> sqlite3.Row | None:
    """The newest check of *root* that failed and did not pass since: one of *session*, or,
    without a session, one that failed on the files as they are now (*tree*). The same check
    closes it: the whole one, or the same command again. A pass elsewhere in the repository
    is not the same check. A check that is not one of the project's own is also closed by a
    full pass of one that is. The owner's program is not a check here: it has its own turn."""
    whose, value = ("session_id = ?", session) if session is not None else ("tree = ? AND tree != ''", tree)
    return conn.execute(
        f"SELECT * FROM events AS f WHERE root = ? AND {whose} AND status = 'failed' AND scope != 'hook' "  # nosec B608 - fixed clauses
        "AND NOT EXISTS (SELECT 1 FROM events AS p WHERE p.root = f.root AND p.id > f.id AND p.status = 'passed' AND "
        "((p.canonical = f.canonical AND (p.scope = 'full' OR p.command = f.command) AND (p.cwd = f.cwd OR p.cwd = f.root)) "
        "OR (p.scope = 'full' AND f.scope NOT IN ('full', 'targeted')))) ORDER BY f.id DESC LIMIT 1",
        (root, value)).fetchone()

def _fresh_pass(conn, root: str, since: float | None, tree: str) -> sqlite3.Row | None:
    """The newest full passing check of *root* after *since* whose file fingerprint is the
    project's fingerprint now (*tree*); an unknown fingerprint is never fresh."""
    if not tree:
        return None
    return conn.execute(
        "SELECT * FROM events WHERE root = ? AND status = 'passed' AND scope = 'full' AND created_at >= ? "
        "AND tree = ? ORDER BY id DESC LIMIT 1", (root, since or 0.0, tree)).fetchone()


def status(root: str, session: str | None = None) -> dict[str, Any]:
    """The project's verification state: ``passed`` (a full passing check newer than the
    last edit, with the project's files unchanged since, and no check that fails on these
    files), ``stale`` (evidence older than an edit, or files changed since), ``failed``,
    ``error`` (it could not run), ``targeted``, ``adhoc`` or ``unverified``."""
    tree = tree_fingerprint(root)
    with _lock, closing(_connect()) as conn:
        params: tuple = (root, session) if session is not None else (root,)
        where = "root = ? AND session_id = ?" if session is not None else "root = ?"
        edits = conn.execute(f"SELECT MAX(last_edit_at) AS at FROM state WHERE {where}", params).fetchone()  # nosec B608 - fixed clauses
        last_edit = edits["at"] if edits is not None else None
        latest = conn.execute("SELECT * FROM events WHERE root = ? AND scope != 'hook' ORDER BY id DESC LIMIT 1",
                              (root,)).fetchone()
        fresh = _fresh_pass(conn, root, last_edit, tree)
        failure = _open_failure(conn, root, tree=tree)
    latest = failure or latest
    if fresh is not None and failure is None:
        return {"status": "passed", "root": root, "last_edit_at": last_edit, "evidence": dict(fresh)}
    if latest is None:
        return {"status": "unverified", "root": root, "last_edit_at": last_edit, "evidence": None}
    evidence = dict(latest)
    changed = not tree or evidence.get("tree") != tree
    state = ("stale" if (last_edit is not None and last_edit > evidence["created_at"])
             or (evidence["status"] == "passed" and changed) else evidence["status"])
    if state == "passed" and evidence["scope"] != "full":
        state = "adhoc" if evidence["scope"] == "adhoc" else "targeted"
    return {"status": state, "root": root, "last_edit_at": last_edit, "evidence": evidence}


def for_task(task_id: object) -> dict[str, Any] | None:
    """The ledger row an approved command wrote, by its task id (the newest), or None."""
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        return None
    with _lock, closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM events WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def passed_since_edit(root: str, command: str) -> bool:
    """Whether *command* passed in *root* as a **full** run (a targeted run never stands in
    for the suite) after the project's last edit, with the project's files unchanged since
    (the fingerprint taken when it passed). ``/verify run`` resumes after an approval."""
    tree = tree_fingerprint(root)
    if not tree:
        return False
    with _lock, closing(_connect()) as conn:
        edits = conn.execute("SELECT MAX(last_edit_at) AS at FROM state WHERE root = ?", (root,)).fetchone()
        since = edits["at"] if edits is not None and edits["at"] is not None else 0.0
        row = conn.execute(
            "SELECT id FROM events WHERE root = ? AND status = 'passed' AND scope = 'full' "
            "AND (command = ? OR canonical = ?) AND created_at >= ? AND tree = ? LIMIT 1",
            (root, command, command, since, tree)).fetchone()
    return row is not None


def pending(session: str) -> list[dict[str, Any]]:
    """Projects this session edited (code, not prose) whose checks did not all pass since: no
    full passing one, or one that failed and is still open (``failure``, and ``heard``, the
    newest failure the session was told about). ``nudges`` counts this generation of edits;
    ``adhoc``: a check that is not the project's own passed on the files as they are."""
    if not session or not db_path().exists():
        return []
    with _lock, closing(_connect()) as conn:
        rows = [(row, paths) for row in conn.execute(
            "SELECT s.*, COALESCE(g.heard, 0) AS heard FROM state AS s LEFT JOIN gates AS g "
            "ON g.session_id = s.session_id AND g.root = s.root "
            "WHERE s.session_id = ? AND s.last_edit_at IS NOT NULL ORDER BY s.last_edit_at DESC", (session,)).fetchall()
            if (paths := [p for p in _paths(row["changed_paths"]) if is_code_path(p)])]
    trees = {row["root"]: tree_fingerprint(row["root"]) for row, _ in rows}
    out = []
    with _lock, closing(_connect()) as conn:
        for row, paths in rows:
            root, tree = row["root"], trees[row["root"]]
            failure = _open_failure(conn, root, session=session)
            if failure is None and _fresh_pass(conn, root, row["last_edit_at"], tree) is not None:
                continue
            adhoc = conn.execute("SELECT 1 FROM events WHERE root = ? AND status = 'passed' AND scope = 'adhoc' "
                                 "AND created_at >= ? AND tree = ? AND tree != '' LIMIT 1",
                                 (root, row["last_edit_at"], tree)).fetchone()
            out.append({"root": root, "changed_paths": paths, "nudges": row["nudges"], "last_edit_at": row["last_edit_at"],
                        "heard": row["heard"], "failure": dict(failure) if failure is not None else None,
                        "adhoc": adhoc is not None})
    return out


def note_heard(session: str, root: str, failure: int) -> None:
    """The conversation was told about this failed check."""
    with _lock, closing(_connect()) as conn:
        conn.execute("INSERT INTO gates (session_id, root, heard) VALUES (?, ?, ?) ON CONFLICT(session_id, root) "
                     "DO UPDATE SET heard = MAX(heard, excluded.heard)", (session, root, int(failure)))
        conn.commit()


def owed(session: str) -> list[dict[str, Any]]:
    """The projects whose edits the owner's ``verify.before_stop`` programs did not let pass yet."""
    if not session or not db_path().exists():
        return []
    with _lock, closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM gates WHERE session_id = ? AND edited_at IS NOT NULL ORDER BY edited_at DESC",
                            (session,)).fetchall()
    return [{**dict(row), "changed_paths": _paths(row["changed_paths"])} for row in rows]


def settle_owed(session: str, root: str, edited_at: float, held_by: str = "") -> None:
    """The programs ran on the edits of *edited_at*: one held the answer (*held_by*), or they
    let it pass. An edit made meanwhile is still owed."""
    change = ("holds = holds + 1, held_by = ?", (held_by,)) if held_by else (
        "edited_at = NULL, changed_paths = '[]', holds = 0, held_by = ''", ())
    with _lock, closing(_connect()) as conn:
        conn.execute(f"UPDATE gates SET {change[0]} WHERE session_id = ? AND root = ? AND edited_at = ?",  # nosec B608 - fixed clauses
                     (*change[1], session, root, edited_at))
        conn.commit()


def note_nudged(session: str, root: str) -> None:
    with _lock, closing(_connect()) as conn:
        conn.execute("UPDATE state SET nudges = nudges + 1 WHERE session_id = ? AND root = ?", (session, root))
        conn.commit()


def recent(root: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 100))
    with _lock, closing(_connect()) as conn:
        if root is None:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events WHERE root = ? ORDER BY id DESC LIMIT ?",
                                (root, limit)).fetchall()
    return [dict(r) for r in rows]


def verify_chain(audit=None) -> dict[str, Any]:
    """Re-check every row's hash and its link to the row before it. With the intent log:
    every row must be anchored there with its hash (``unanchored`` names the first that is
    not), and the newest anchor must be a row the ledger still holds, so cutting rows off
    the end is seen (``truncated``)."""
    with _lock, closing(_connect()) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id").fetchall()]
    anchored: dict[str, str] = {}
    newest_anchor: str | None = None
    if audit is not None:
        try:
            for entry in audit.list(limit=100_000):       # newest first
                if entry.get("action") == "verify.evidence":
                    row_hash = str((entry.get("metadata") or {}).get("row_hash"))
                    anchored[str(entry.get("entry_hash"))] = row_hash
                    if newest_anchor is None:
                        newest_anchor = row_hash
        except Exception:  # noqa: BLE001
            return {"ok": False, "bad_id": None, "reason": "audit_unreadable", "n": len(rows)}
    prev: str | None = None
    for row in rows:
        if prev is not None and row["prev_hash"] != prev:
            return {"ok": False, "bad_id": row["id"], "reason": "link", "n": len(rows)}
        if _row_hash(row["prev_hash"], row) != row["row_hash"]:
            return {"ok": False, "bad_id": row["id"], "reason": "hash", "n": len(rows)}
        if audit is not None:
            if not row["audit_hash"]:
                return {"ok": False, "bad_id": row["id"], "reason": "unanchored", "n": len(rows)}
            if anchored.get(row["audit_hash"]) != row["row_hash"]:
                return {"ok": False, "bad_id": row["id"], "reason": "anchor", "n": len(rows)}
        prev = row["row_hash"]
    if audit is not None and newest_anchor is not None and (not rows or rows[-1]["row_hash"] != newest_anchor):
        return {"ok": False, "bad_id": None, "reason": "truncated", "n": len(rows)}
    return {"ok": True, "bad_id": None, "reason": "", "n": len(rows)}


def reset_for_tests() -> None:
    with _lock:
        _tasks.clear()


__all__ = [
    "MAX_NUDGES", "NO_EXIT_CODE", "classify", "classify_other", "db_path", "is_code_path", "kind_for", "mark_edited",
    "note_heard", "note_nudged", "note_task", "owed", "pending", "recent", "record_hook", "record_terminal",
    "reset_for_tests", "set_db_path", "settle_owed", "status", "task_session",
    "tree_fingerprint", "verify_chain",
]
