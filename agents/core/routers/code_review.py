"""F56 (E04) — First-class local Git Diff, inline file/line code review, and governed PR draft handoff."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess  # nosec B404 - only its exception classes
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from agents.core import codeintel, git_actions, git_scopes, worktrees, writeback_connectors
from agents.core.app_state import get_orch
from agents.core.file_tools import FileScope
from agents.core.paths import data_path
from agents.core.routers._deps import admin_guard
from agents.core.security.store_seal import open_text, seal_text
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["code-review"], dependencies=[Depends(admin_guard)])

_STORE_LOCK = threading.Lock()
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^-]{0,119}$")
_REVIEW_ID_RE = re.compile(r"^rev-[0-9a-f]{12}$")
_COMMENT_ID_RE = re.compile(r"^cmt-[0-9a-f]{10}$")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")

MAX_REVIEW_SESSIONS = 100
MAX_COMMENTS_PER_SESSION = 200
MAX_DIFF_BYTES = 256_000
#: The changed Python files in full, old and new together, as one diff.
MAX_SOURCE_BYTES = 4_000_000
#: The same lines and names whatever the repository's or the owner's own diff settings are.
_DIFF_ARGS = (
    "-c", "core.quotePath=false", "-c", "diff.suppressBlankEmpty=false",
    "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
)


class CodeReviewError(Exception):
    def __init__(self, reason: str, status_code: int = 400, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code
        self.detail = detail


def _err(exc: CodeReviewError):
    return nocache_json({"ok": False, "error": exc.reason, **({"detail": exc.detail} if exc.detail else {})},
                        status_code=exc.status_code)


def _file_scope() -> FileScope:
    return FileScope.from_env()


def _store_root() -> Path:
    return data_path("code_review")


def _has_symlink(path: Path) -> bool:
    for candidate in (path, *path.parents):
        with suppress(OSError):
            if candidate.is_symlink():
                return True
    return False


def _ensure_private_store_dir() -> Path:
    directory = _store_root()
    if _has_symlink(directory):
        raise CodeReviewError("store_symlink_refused", 403)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink() or not directory.is_dir():
        raise CodeReviewError("store_unavailable", 500)
    if os.name != "nt":
        # Owner-only private directory: 0o700 is stricter than world-readable 0o644/0o755.
        os.chmod(directory, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    return directory


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    parent = _ensure_private_store_dir()
    if target.parent != parent or target.is_symlink():
        raise CodeReviewError("store_symlink_refused", 403)
    # H495: a reviewed diff may hold a credential; it is encrypted in the file.
    raw = (seal_text(json.dumps(payload, ensure_ascii=False, indent=2)) + "\n").encode("utf-8")
    fd = -1
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    finally:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)


def _validate_git_ref(ref: str) -> str:
    cleaned = (ref or "").strip()
    if not cleaned or cleaned.startswith("-") or not _REF_RE.fullmatch(cleaned):
        raise CodeReviewError("invalid_git_ref", 400)
    return cleaned


def _resolve_scoped_repo(repo_path: str | None) -> Path:
    try:
        return git_actions.scoped_repo(repo_path, _file_scope())
    except git_actions.GitActionRefused as exc:
        raise CodeReviewError(exc.code, 400 if exc.code in ("file_scope_bad_path", "not_a_git_repository") else 403,
                              exc.detail) from None


_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _plain_name(name: str) -> str:
    """A name as it is on disk: git writes one with a quote, a control character or, by its default, a letter
    that is not ASCII between quotes, with C's escapes."""
    found = _QUOTED.fullmatch(name)
    if found is None:
        return name
    raw = bytearray()
    for part in re.finditer(r"\\([0-7]{3}|.)|([^\\]+)", found[1]):
        if part[2] is not None:
            raw += part[2].encode("utf-8", "surrogateescape")
        else:
            raw.append(int(part[1], 8) & 0xFF if len(part[1]) == 3 else _ESCAPES.get(part[1], ord(part[1]) & 0xFF))
    return raw.decode("utf-8", "replace")


def _diff_names(names: str) -> tuple[str, str]:
    """The two names of a ``diff --git`` line, without their ``a/`` and ``b/``."""
    half = len(names) // 2
    if names[:2] == "a/" and names[half : half + 3] == " b/" and names[2:half] == names[half + 3 :]:
        return names[2:half], names[2:half]  # one name twice, spaces and all
    if '"' in names:
        first = _QUOTED.match(names)
        left, _, right = (first[0], "", names[first.end() :].lstrip(" ")) if first else names.partition(' "')
        if not first:
            right = '"' + right
        a, b = _plain_name(left), _plain_name(right)
        return a.removeprefix("a/"), b.removeprefix("b/")
    parts = names.split(" ")
    a = parts[0][2:] if len(parts) >= 2 and parts[0].startswith("a/") else ""
    return a, parts[1][2:] if len(parts) >= 2 and parts[1].startswith("b/") else a


def parse_unified_diff(raw_diff: str) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    current_file: dict[str, Any] | None = None
    current_hunk: dict[str, Any] | None = None
    old_line = 0
    new_line = 0
    total_add = 0
    total_del = 0

    # Only "\n" ends a line of a diff: a form feed or U+2028 is part of the text.
    for line in (raw_diff or "").split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            a_path, b_path = _diff_names(line[len("diff --git ") :])
            current_file = {
                "path": b_path or a_path,
                "old_path": a_path or b_path,
                "status": "modified",
                "additions": 0,
                "deletions": 0,
                "hunks": [],
            }
            files.append(current_file)
            current_hunk = None
            continue
        if current_file is None:
            continue
        if line.startswith("new file mode "):
            current_file["status"] = "added"
            continue
        if line.startswith("deleted file mode "):
            current_file["status"] = "deleted"
            continue
        if line.startswith("rename from "):
            current_file["status"] = "renamed"
            current_file["old_path"] = _plain_name(line[len("rename from ") :].strip())
            continue
        if line.startswith("rename to "):
            current_file["status"] = "renamed"
            current_file["path"] = _plain_name(line[len("rename to ") :].strip())
            continue
        # Inside a hunk "--- x" is the removed line "-- x", not a header.
        if current_hunk is None and line.startswith(("--- ", "+++ ", "index ")):
            continue
        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_line = int(hunk_match.group(1))
            new_line = int(hunk_match.group(3))
            current_hunk = {
                "header": line,
                "old_start": old_line,
                "new_start": new_line,
                "lines": [],
            }
            current_file["hunks"].append(current_hunk)
            continue
        if current_hunk is None:
            continue
        if line.startswith("+"):
            current_hunk["lines"].append(
                {
                    "kind": "add",
                    "old_line": None,
                    "new_line": new_line,
                    "text": line[1:],
                }
            )
            new_line += 1
            current_file["additions"] += 1
            total_add += 1
        elif line.startswith("-"):
            current_hunk["lines"].append(
                {
                    "kind": "del",
                    "old_line": old_line,
                    "new_line": None,
                    "text": line[1:],
                }
            )
            old_line += 1
            current_file["deletions"] += 1
            total_del += 1
        elif line.startswith(" "):
            current_hunk["lines"].append(
                {
                    "kind": "context",
                    "old_line": old_line,
                    "new_line": new_line,
                    "text": line[1:],
                }
            )
            old_line += 1
            new_line += 1

    return {
        "files": files,
        "stats": {
            "files_changed": len(files),
            "additions": total_add,
            "deletions": total_del,
        },
    }


#: What a review looks at: everything not committed, what the branch committed since it left its base,
#: what the agent's last turn changed, or ("") what one plain ``git diff`` of the base ref shows.
Scope = Literal["", "uncommitted", "branch", "last-turn"]


def _read_repo_diff(repo_path: str | None, *, base_ref: str, staged: bool, scope: Scope = "") -> dict[str, Any]:
    clean_ref = _validate_git_ref(base_ref)
    repo_root = _resolve_scoped_repo(repo_path)

    head_proc = worktrees.run_git(repo_root, "rev-parse", "HEAD", limit=4096)
    if head_proc.returncode != 0 and scope != "uncommitted":
        raise CodeReviewError("git_head_unavailable", 400)
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""

    branch_proc = worktrees.run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD", limit=4096)
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "HEAD"

    more: dict[str, Any] = {}
    compared = ["--cached" if staged else clean_ref]
    if scope == "uncommitted" or (staged and not scope):
        # Read before the diff: when a file changes in between, an action on it is refused.
        try:
            more["seen"] = git_actions.seen(repo_root)
        except git_actions.GitActionRefused as exc:
            raise CodeReviewError(exc.code, 409, exc.detail) from None
    if scope:
        try:
            if scope == "last-turn":
                turn = git_scopes.last_turn(repo_root, parse_unified_diff)
                return {"ok": True, "repo_path": str(repo_root), "branch": branch, "base_ref": "HEAD", "staged": False,
                        "head_sha": head_sha, "scope": scope, **turn}
            if scope == "branch":
                clean_ref, left = git_scopes.branch_base(repo_root, "" if clean_ref == "HEAD" else clean_ref)
                compared, more = [left, "HEAD"], {"merge_base": left}
            else:
                clean_ref, compared = "HEAD", ["HEAD" if head_sha else git_scopes.empty_tree(repo_root)]
        except git_actions.GitActionRefused as exc:
            raise CodeReviewError(exc.code, 409, exc.detail) from None
        staged, more = False, {**more, "scope": scope}
    diff_proc = worktrees.run_git(repo_root, *_DIFF_ARGS, "--unified=3", *compared, "--", limit=MAX_DIFF_BYTES)
    if diff_proc.returncode != 0:
        if diff_proc.stderr == "git output exceeded its bound":
            raise CodeReviewError("diff_too_large", 413)
        raise CodeReviewError("git_diff_failed", 400)

    parsed = parse_unified_diff(diff_proc.stdout)
    if scope == "uncommitted":
        try:
            new = git_scopes.untracked(repo_root, parse_unified_diff, MAX_DIFF_BYTES - len(diff_proc.stdout))
        except git_actions.GitActionRefused as exc:
            raise CodeReviewError(exc.code, 409, exc.detail) from None
        there = {item["path"] for item in new}       # git calls one that only left the index deleted
        files = parsed["files"] = [item for item in parsed["files"] if item["path"] not in there] + new
        parsed["stats"] = {"files_changed": len(files), **{key: sum(item[key] for item in files) for key in ("additions", "deletions")}}
    more["compared"] = compared
    return {
        **more,
        "ok": True,
        "repo_path": str(repo_root),
        "branch": branch,
        "base_ref": clean_ref,
        "staged": staged,
        "head_sha": head_sha,
        "files": parsed["files"],
        "stats": parsed["stats"],
    }


def _full_versions(repo_root: Path, compared: list[str], renamed_from: list[str]) -> list[dict[str, str]] | str:
    """Both versions of each changed Python file, or why they could not be read. *renamed_from*:
    the old names that git needs to see a script renamed to a Python file as a rename.

    They come from git, as one diff with every line in it: no file of the checkout is opened
    here, so a link in it cannot lead the reader outside the approved folder."""
    try:
        proc = worktrees.run_git(
            repo_root, *_DIFF_ARGS, "--unified=1000000", *compared, "--",
            *(f"*{suffix}" for suffix in codeintel.PYTHON_SUFFIXES),
            *(f":(literal){name}" for name in renamed_from), limit=MAX_SOURCE_BYTES,
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    if proc.returncode != 0:
        return "too_large" if proc.stderr == "git output exceeded its bound" else "unavailable"
    found = []
    for item in parse_unified_diff(proc.stdout)["files"]:
        old: list[str] = []
        new: list[str] = []
        for hunk in item["hunks"]:
            for line in hunk["lines"]:
                text = line["text"].replace("\r", " ")
                if line["kind"] != "add":
                    old.append(text)
                if line["kind"] != "del":
                    new.append(text)
        found.append({"path": item["path"], "old_path": item["old_path"], "old": "\n".join(old), "new": "\n".join(new)})
    return found


def _read_reviewed_diff(repo_path: str | None, *, base_ref: str, staged: bool, scope: Scope = "") -> dict[str, Any]:
    """The diff, with the functions each Python file changed and the calls between them. They are
    read from git, so a file git does not know yet and what a turn changed have none."""
    diff = _read_repo_diff(repo_path, base_ref=base_ref, staged=staged, scope=scope)
    compared = diff.pop("compared", None)
    diff["data_flow"] = []
    python = [item for item in diff["files"]
              if compared and not item.get("untracked") and item["path"].endswith(codeintel.PYTHON_SUFFIXES)]
    for item in diff["files"]:
        item["functions"] = None  # not a Python file
    if not python:
        return diff
    versions = _full_versions(
        Path(diff["repo_path"]), compared,
        [item["old_path"] for item in python if not item["old_path"].endswith(codeintel.PYTHON_SUFFIXES)],
    )
    changes = codeintel.analyse_changes([] if isinstance(versions, str) else versions)
    missing = {
        "functions": [],
        "outside_changed": False,
        "unread": {"reason": versions if isinstance(versions, str) else "unavailable", "side": None, "line": None},
    }
    for item in python:
        # A rename or a mode change without a changed line has no text to compare.
        item.update(changes["files"].get(item["path"], missing) if item["hunks"] else {**missing, "unread": None})
    diff["data_flow"] = changes["data_flow"]
    return diff


def _session_path(review_id: str) -> Path:
    if not _REVIEW_ID_RE.fullmatch(review_id or ""):
        raise CodeReviewError("review_not_found", 404)
    return _ensure_private_store_dir() / f"{review_id}.json"


def _load_session_unlocked(review_id: str) -> dict[str, Any]:
    path = _session_path(review_id)
    if not path.is_file() or path.is_symlink():
        raise CodeReviewError("review_not_found", 404)
    try:
        data = json.loads(open_text(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise CodeReviewError("review_not_found", 404) from None
    if not isinstance(data, dict) or data.get("review_id") != review_id:
        raise CodeReviewError("review_not_found", 404)
    return data


def _list_sessions_sync() -> list[dict[str, Any]]:
    with _STORE_LOCK:
        directory = _ensure_private_store_dir()
        sessions: list[dict[str, Any]] = []
        for entry in directory.glob("rev-*.json"):
            if entry.is_symlink() or not _REVIEW_ID_RE.fullmatch(entry.stem):
                continue
            with suppress(OSError, ValueError):
                parsed = json.loads(open_text(entry.read_text(encoding="utf-8")))
                if isinstance(parsed, dict) and parsed.get("review_id") == entry.stem:
                    sessions.append(parsed)
        sessions.sort(key=lambda item: float(item.get("updated_at") or 0.0), reverse=True)
        return sessions


def reviews_by_checkout() -> dict[str, list[dict[str, Any]]]:
    """D05 — the saved reviews by the exact folder each was opened on, newest first."""
    found: dict[str, list[dict[str, Any]]] = {}
    for review in _list_sessions_sync():
        found.setdefault(str(review.get("repo_path") or ""), []).append(review)
    return found


def checkout_refusal(repo_path: str) -> str | None:
    """D05 — why a review may not open *repo_path*, or None."""
    try:
        _resolve_scoped_repo(repo_path)
    except CodeReviewError as exc:
        return exc.reason
    return None


def _evict_oldest_unlocked(directory: Path) -> None:
    candidates: list[tuple[float, Path]] = []
    for entry in directory.glob("rev-*.json"):
        if entry.is_symlink() or not _REVIEW_ID_RE.fullmatch(entry.stem):
            continue
        with suppress(OSError):
            candidates.append((entry.stat().st_mtime, entry))
    if len(candidates) >= MAX_REVIEW_SESSIONS:
        candidates.sort(key=lambda item: item[0])
        for _, victim in candidates[: len(candidates) - MAX_REVIEW_SESSIONS + 1]:
            with suppress(OSError):
                victim.unlink()


class CreateReviewSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="Local code review", min_length=1, max_length=160)
    repo_path: str = Field(default="", max_length=512)
    base_ref: str = Field(default="HEAD", min_length=1, max_length=120)
    staged: bool = False
    scope: Scope = ""


class AddReviewCommentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str = Field(..., min_length=1, max_length=400)
    side: Literal["LEFT", "RIGHT"] = "RIGHT"
    line_number: int = Field(..., ge=1, le=200_000)
    body: str = Field(..., min_length=1, max_length=2000)
    severity: Literal["nit", "suggestion", "warning", "blocker"] = "suggestion"


class PatchReviewCommentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolved: bool | None = None
    body: str | None = Field(default=None, min_length=1, max_length=2000)
    severity: Literal["nit", "suggestion", "warning", "blocker"] | None = None


class PreparePrDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=160)
    summary: str = Field(default="", max_length=2000)
    repo_slug: str = Field(default="", max_length=201)
    head_branch: str = Field(default="", max_length=120)
    base_branch: str = Field(default="main", min_length=1, max_length=120)
    enqueue_writeback: bool = False


def _create_session_sync(body: CreateReviewSessionBody) -> dict[str, Any]:
    diff_info = _read_repo_diff(body.repo_path, base_ref=body.base_ref, staged=body.staged, scope=body.scope)
    now = time.time()
    review_id = f"rev-{uuid.uuid4().hex[:12]}"
    session = {
        "review_id": review_id,
        "title": body.title.strip(),
        "repo_path": diff_info["repo_path"],
        "branch": diff_info["branch"],
        "base_ref": diff_info["base_ref"],
        "staged": diff_info["staged"],
        "scope": body.scope,
        "head_sha": diff_info["head_sha"],
        "stats": diff_info["stats"],
        "comments": [],
        "last_pr_draft": None,
        "created_at": now,
        "updated_at": now,
    }
    with _STORE_LOCK:
        directory = _ensure_private_store_dir()
        _evict_oldest_unlocked(directory)
        _atomic_write_json(directory / f"{review_id}.json", session)
    return session


def _add_comment_sync(review_id: str, body: AddReviewCommentBody) -> tuple[dict[str, Any], dict[str, Any]]:
    clean_file = body.file_path.strip().replace("\\", "/").lstrip("/")
    if not clean_file or ".." in clean_file.split("/"):
        raise CodeReviewError("invalid_comment_file_path", 400)
    with _STORE_LOCK:
        session = _load_session_unlocked(review_id)
        comments = session.setdefault("comments", [])
        if len(comments) >= MAX_COMMENTS_PER_SESSION:
            raise CodeReviewError("comment_limit_reached", 409)
        now = time.time()
        comment = {
            "comment_id": f"cmt-{uuid.uuid4().hex[:10]}",
            "file_path": clean_file,
            "side": body.side,
            "line_number": int(body.line_number),
            "body": body.body.strip(),
            "severity": body.severity,
            "resolved": False,
            "created_at": now,
            "updated_at": now,
        }
        comments.append(comment)
        session["updated_at"] = now
        _atomic_write_json(_session_path(review_id), session)
        return comment, session


def _patch_comment_sync(
    review_id: str,
    comment_id: str,
    body: PatchReviewCommentBody,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not _COMMENT_ID_RE.fullmatch(comment_id or ""):
        raise CodeReviewError("comment_not_found", 404)
    with _STORE_LOCK:
        session = _load_session_unlocked(review_id)
        target = next(
            (c for c in session.get("comments", []) if c.get("comment_id") == comment_id),
            None,
        )
        if target is None:
            raise CodeReviewError("comment_not_found", 404)
        if body.resolved is not None:
            target["resolved"] = bool(body.resolved)
        if body.body is not None:
            target["body"] = body.body.strip()
        if body.severity is not None:
            target["severity"] = body.severity
        now = time.time()
        target["updated_at"] = now
        session["updated_at"] = now
        _atomic_write_json(_session_path(review_id), session)
        return target, session


def _compile_pr_draft_sync(review_id: str, body: PreparePrDraftBody) -> dict[str, Any]:
    base_branch = _validate_git_ref(body.base_branch)
    with _STORE_LOCK:
        session = _load_session_unlocked(review_id)
    head_branch = _validate_git_ref(body.head_branch or session.get("branch") or "HEAD")
    pr_title = (body.title.strip() or session.get("title") or "Draft PR").strip()[:160]
    comments = session.get("comments") or []
    unresolved = [c for c in comments if not c.get("resolved")]
    resolved = [c for c in comments if c.get("resolved")]
    stats = session.get("stats") or {"files_changed": 0, "additions": 0, "deletions": 0}

    md_lines = [
        "## Summary",
        body.summary.strip() or f"Prepared from local code review `{review_id}` on `{head_branch}` (`{session.get('head_sha', '')[:12]}`).",
        "",
        "## Diff Statistics",
        f"- Files changed: **{stats.get('files_changed', 0)}** (`+{stats.get('additions', 0)}` / `-{stats.get('deletions', 0)}`)",
        f"- Base ref: `{session.get('base_ref', 'HEAD')}` -> Head SHA: `{session.get('head_sha', '')[:12]}`",
        "",
        f"## Inline Review Checklist ({len(unresolved)} open · {len(resolved)} resolved)",
    ]
    if not comments:
        md_lines.append("- No inline review comments recorded.")
    else:
        for item in comments:
            box = "x" if item.get("resolved") else " "
            md_lines.append(
                f"- [{box}] **{item['severity'].upper()}** `{item['file_path']}` "
                f"({item['side']} L{item['line_number']}): {item['body']}"
            )
    markdown = "\n".join(md_lines)

    writeback_outcome: dict[str, Any]
    repo_slug = body.repo_slug.strip()
    if repo_slug:
        if not _REPO_SLUG_RE.fullmatch(repo_slug) or ".." in repo_slug:
            raise CodeReviewError("invalid_repo_slug", 400)
        fields = {
            "repo": repo_slug,
            "title": pr_title,
            "head": head_branch,
            "base": base_branch,
            "body": markdown,
        }
        orch = get_orch()
        wb_broker = getattr(orch, "writeback", None) if orch else None
        if body.enqueue_writeback and wb_broker is not None:
            writeback_outcome = dict(
                wb_broker.request(
                    "github_pr",
                    "create_draft_pr",
                    fields,
                    source=f"code_review:{review_id}",
                )
            )
        else:
            writeback_outcome = dict(
                writeback_connectors.draft_task_payload(
                    "github_pr",
                    "create_draft_pr",
                    fields,
                )
            )
        writeback_outcome.setdefault(
            "status",
            "queued"
            if writeback_outcome.get("queued")
            else ("denied" if not writeback_outcome.get("ok") else "preview"),
        )
    else:
        writeback_outcome = {
            "ok": True,
            "queued": False,
            "status": "local_markdown_only",
            "requires_approval": True,
            "mode": "local_markdown_only",
        }

    draft_record = {
        "title": pr_title,
        "head_branch": head_branch,
        "base_branch": base_branch,
        "repo_slug": repo_slug or None,
        "markdown": markdown,
        "unresolved_count": len(unresolved),
        "resolved_count": len(resolved),
        "writeback": writeback_outcome,
        "generated_at": time.time(),
    }
    with _STORE_LOCK:
        latest = _load_session_unlocked(review_id)
        latest["last_pr_draft"] = draft_record
        latest["updated_at"] = draft_record["generated_at"]
        _atomic_write_json(_session_path(review_id), latest)
    return draft_record


@router.get("/api/code-review/diff")
async def code_review_diff(
    repo_path: str = Query("", max_length=512),
    base_ref: str = Query("HEAD", min_length=1, max_length=120),
    staged: bool = Query(False),
    scope: Literal["", "uncommitted", "branch", "last-turn"] = Query(""),
):
    try:
        return nocache_json(
            await asyncio.to_thread(
                _read_reviewed_diff,
                repo_path,
                base_ref=base_ref,
                staged=staged,
                scope=scope,
            )
        )
    except CodeReviewError as exc:
        return _err(exc)


@router.get("/api/code-review/sessions")
async def code_review_list_sessions():
    try:
        sessions = await asyncio.to_thread(_list_sessions_sync)
        return nocache_json({"ok": True, "sessions": sessions})
    except CodeReviewError as exc:
        return _err(exc)


@router.post("/api/code-review/sessions")
async def code_review_create_session(body: CreateReviewSessionBody):
    try:
        session = await asyncio.to_thread(_create_session_sync, body)
        return nocache_json({"ok": True, "session": session}, status_code=201)
    except CodeReviewError as exc:
        return _err(exc)


@router.post("/api/code-review/sessions/{review_id}/comments")
async def code_review_add_comment(review_id: str, body: AddReviewCommentBody):
    try:
        comment, session = await asyncio.to_thread(_add_comment_sync, review_id, body)
        return nocache_json({"ok": True, "comment": comment, "session": session}, status_code=201)
    except CodeReviewError as exc:
        return _err(exc)


@router.patch("/api/code-review/sessions/{review_id}/comments/{comment_id}")
async def code_review_patch_comment(review_id: str, comment_id: str, body: PatchReviewCommentBody):
    try:
        comment, session = await asyncio.to_thread(_patch_comment_sync, review_id, comment_id, body)
        return nocache_json({"ok": True, "comment": comment, "session": session})
    except CodeReviewError as exc:
        return _err(exc)


@router.post("/api/code-review/sessions/{review_id}/pr-draft")
async def code_review_prepare_pr_draft(review_id: str, body: PreparePrDraftBody):
    try:
        draft = await asyncio.to_thread(_compile_pr_draft_sync, review_id, body)
        return nocache_json({"ok": True, "draft": draft})
    except CodeReviewError as exc:
        return _err(exc)
