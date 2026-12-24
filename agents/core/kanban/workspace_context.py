"""Closed-lifetime cwd/file binding for one controller-owned board execution."""

from __future__ import annotations

import sqlite3
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from agents.core.file_tools import (
    MAX_PATH_CHARS,
    FileScope,
    FileScopeError,
    FileTools,
    looks_secret_name,
)
from agents.core.tool_rpc import ToolContent

from .context import KanbanContext, current_context


@dataclass(eq=False)
class WorkspaceBinding:
    context: KanbanContext
    cwd: Path
    project_root: Path | None
    still_current: Callable[[], bool]
    identity: tuple[int, int]
    closed: bool = False

    def check(self) -> None:
        context = current_context()
        if (self.closed or context is not self.context or not context.can_mutate
                or context.delegated or not context.task_id
                or type(context.run_id) is not int or context.run_id <= 0):
            raise FileScopeError("outside_scope")
        try:
            if self.still_current() is not True:
                raise FileScopeError("outside_scope")
            _admitted_cwd(context, self.cwd)
            info = self.cwd.stat(follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != self.identity:
                raise FileScopeError("outside_scope")
        except (OSError, RuntimeError, ValueError) as exc:
            raise FileScopeError("outside_scope") from exc
        except Exception as exc:
            # A failed proof never falls back to the owner's ambient file roots.
            raise FileScopeError("outside_scope") from exc

    def file_scope(self) -> FileScope:
        self.check()
        return _WorkspaceFileScope(self)


def _admitted_cwd(context: KanbanContext, cwd: Path) -> None:
    if not cwd.is_absolute() or cwd.resolve(strict=True) != cwd or cwd.is_symlink():
        raise FileScopeError("outside_scope")
    from .upstream import kanban_db as kb

    managed = kb.workspaces_root(board=context.board).resolve() / context.task_id
    if cwd != managed:
        FileScope.from_env().resolve(str(cwd))


class _WorkspaceFileScope(FileScope):
    def __init__(self, binding: WorkspaceBinding):
        self.binding = binding
        super().__init__([binding.cwd])

    @property
    def roots(self):
        self.binding.check()
        return super().roots

    def root_for(self, path):
        self.binding.check()
        return super().root_for(path)

    def resolve(self, path):
        self.binding.check()
        return super().resolve(path)


_CURRENT: ContextVar[WorkspaceBinding | None] = ContextVar("nerva_kanban_workspace", default=None)
_LIFECYCLE_LOCK = threading.RLock()
_LIVE_BINDINGS: set[WorkspaceBinding] = set()


def current_workspace() -> WorkspaceBinding | None:
    binding = _CURRENT.get()
    if binding is not None:
        binding.check()
    return binding


def _lifecycle_is_bound(task_id: str, path: str | Path | None = None) -> bool:
    context = current_context()
    if context is None:
        return False
    return any(not binding.closed and (
        (binding.context.home == context.home and binding.context.board == context.board
         and binding.context.task_id == task_id)
        or (path is not None and binding.cwd == Path(path))
    ) for binding in _LIVE_BINDINGS)


def workspace_lifecycle_is_bound(task_id: str, *, path: str | Path | None = None) -> bool:
    """Defer cleanup until the bound runner exits, including after completion.

    This is only a cleanup-deferral predicate: it grants no filesystem effect
    and deliberately remains true after a terminal transition closes tool access.
    """
    with _LIFECYCLE_LOCK:
        return _lifecycle_is_bound(task_id, path)


@contextmanager
def workspace_reclamation_guard(task_id: str, path: Path) -> Iterator[bool]:
    """Serialize the last cleanup check/removal against new runner bindings."""
    with _LIFECYCLE_LOCK:
        yield not _lifecycle_is_bound(task_id, path)


@contextmanager
def workspace_scope(cwd: Path, *, still_current: Callable[[], bool],
                    project_root: Path | None = None) -> Iterator[WorkspaceBinding]:
    context = current_context()
    if (context is None or not context.can_mutate or context.delegated
            or not context.task_id or type(context.run_id) is not int or context.run_id <= 0
            or not callable(still_current)):
        raise FileScopeError("outside_scope")
    cwd = Path(cwd)
    _admitted_cwd(context, cwd)
    info = cwd.stat(follow_symlinks=False)
    binding = WorkspaceBinding(context, cwd, project_root, still_current, (info.st_dev, info.st_ino))
    from agents.core import worktrees

    with _LIFECYCLE_LOCK:
        binding.check()
        token = _CURRENT.set(binding)
        _LIVE_BINDINGS.add(binding)
    # G18: the card's tree is in use while it runs, so an owner prune or the tick reclaim
    # keeps it (they also keep every wt/ tree, which the board reclaims itself).
    worktrees.acquire(cwd)
    try:
        yield binding
    finally:
        worktrees.release(cwd)
        with _LIFECYCLE_LOCK:
            binding.closed = True
            _LIVE_BINDINGS.discard(binding)
            _CURRENT.reset(token)


def _attachments_dir(context: KanbanContext) -> Path | None:
    """The real folder of the running card's own attachments, or ``None``."""
    from .upstream import kanban_db as kb

    try:
        root = kb.attachments_root(board=context.board).resolve()
        folder = kb.task_attachments_dir(context.task_id, board=context.board).resolve()
    except (OSError, PermissionError, RuntimeError, ValueError):
        return None
    return folder if folder == root / context.task_id else None


def _attached_file(context: KanbanContext, raw_path: object) -> Path | None:
    """The file *raw_path* names when it is attached to the running card, else ``None``.

    The worker's prompt names its card's attachments by absolute path, and they lie outside
    its workspace. ``file_read`` alone may open one, by exactly the path the board recorded:
    a file directly in this card's attachments folder, reached through no link, that is still
    attached. Another card's files, a file that is only on disk there, listing, searching
    and writing stay refused. The caller has already checked that the run is current.
    """
    if (not isinstance(raw_path, str) or not raw_path or len(raw_path) > MAX_PATH_CHARS
            or "\x00" in raw_path):
        return None
    named = Path(raw_path)
    folder = _attachments_dir(context)
    if folder is None or not named.is_absolute():
        return None
    from .upstream import kanban_db as kb

    try:
        target = named.resolve()
        if target != folder / named.name:
            return None
        with kb.connect_closing(board=context.board) as conn:
            attached = {row.stored_path for row in kb.list_attachments(conn, context.task_id)}
    except (OSError, PermissionError, RuntimeError, ValueError, sqlite3.Error):
        return None
    if raw_path not in attached:
        return None
    if looks_secret_name(target.name):
        raise FileScopeError("secret_path")
    return target


class _WorkerFileTools(FileTools):
    def __init__(self, base: FileTools, binding: WorkspaceBinding):
        self.binding = binding
        # H505 — the owner's write roots (JARVIS_FILE_WRITE_ROOTS) are carried into the
        # card's workspace: a narrower scope for reads never lifts where writes may land.
        super().__init__(binding.file_scope(), write_scope=base.write_scope,
                         snapshots=base.snapshots, max_bytes=base.max_bytes,
                         authorizer=base._authorizer, audit=base._audit,
                         agent=binding.context.profile, spill_dirs=base._spill_dirs)
        # H444 — one handler is built per call, so it shares the owner's parsed-
        # document cache: paging a document must not reparse it on every page. The
        # cache is keyed by (suffix, SHA-256 of the admitted bytes), so it holds no
        # path or scope, and it is thread-safe.
        self._documents = base._documents

    def _resolve_read(self, raw_path):
        self.binding.check()
        try:
            return super()._resolve_read(raw_path)
        except FileScopeError:
            attached = _attached_file(self.binding.context, raw_path)
            if attached is None:
                raise
            return attached

    async def read_file(self, args):
        """An attachment may have come from the web (``kanban_attach_url``) or from another
        agent, so what is read from one says ``tainted``: the loop fences it as data."""
        folder = _attachments_dir(self.binding.context)     # asked first: the run may end meanwhile
        result = await super().read_file(args)
        body = result.structured if isinstance(result, ToolContent) else result
        if body.get("ok") is True and Path(body["path"]).parent == folder:
            body["tainted"] = True
        return result

    def _spill_file(self, raw_path):
        self.binding.check()
        return super()._spill_file(raw_path)


class _TreeFileTools(FileTools):
    """G18: file tools confined to one git worktree — a delegated child's own tree
    (H402) or the tree an owner's session moved into with ``/worktree new`` (H474).
    The tree must also lie inside the owner's file roots: it only ever narrows. The
    owner's write roots (``JARVIS_FILE_WRITE_ROOTS``) are carried into it (H505), so a
    tree outside them can be read and not written."""

    def __init__(self, base: FileTools, tree: Path):
        owner = base.scope
        if owner.root_for(tree) is None:
            raise FileScopeError("outside_scope")
        super().__init__(FileScope([tree]), write_scope=base.write_scope,
                         snapshots=base.snapshots, max_bytes=base.max_bytes,
                         authorizer=base._authorizer, audit=base._audit, agent=base.agent,
                         spill_dirs=base._spill_dirs)
        self._documents = base._documents


def file_tools_for_workspace(base: FileTools) -> FileTools:
    """Select a fresh scoped handler without mutating the shared instance/history."""
    binding = current_workspace()
    if binding is not None:
        return _WorkerFileTools(base, binding)
    from agents.core.worktrees import bound_tree

    tree = bound_tree()
    return _TreeFileTools(base, tree) if tree is not None else base
