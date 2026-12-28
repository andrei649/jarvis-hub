"""docker_session.py: a container that stays between the commands of one execution target (H280).

A command for a container gets one that ends with it, unless the owner chose **Keep a session** for the
target. Then the commands go into one container, one at a time:

* Its ``/workspace`` is a folder of its own on this computer, and the only place where it keeps files. It has
  no network, no rights beyond those of the hub's user and none of the owner's files, like any container here.
* Docker holds it to the limits of the target. What it keeps on the disk is measured while a command runs and,
  for what a command left running, between them: a container that goes on past the limit is ended.
* It has a lifetime. The first program in it is ``sleep`` for that long, so it ends then by itself, whatever
  became of the hub. A command that comes later starts a new session.
* It is ended when the hub stops, on the emergency stop, when a command passes its time, and when the owner
  changes the target. What an unclean end of the hub left is ended at the next start.

**A session that was ended goes on.** The files are on this computer, so the next command gets a new container on
the same folder and is told so: programs that ran in the old one, and what they held in memory, are gone. The
lifetime goes on from where it began. A command that was cut off is never run again by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess  # nosec B404 - fixed docker command lines
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .target_limits import MB, SESSION_MINUTES, TargetLimits, folder_size

logger = logging.getLogger("jarvis.docker_session")

#: Below the data folder, where what model-written commands leave is kept: a backup leaves it out.
FOLDER = "cache/exec/sessions"
LABEL = "nerva.session"
#: The first start may fetch the image.
_START_SECONDS, _ASK_SECONDS = 300.0, 20.0
_LOOK_SECONDS, _BETWEEN_SECONDS = 0.5, 2.0
_NAME = re.compile(r"nerva-session-[0-9a-f]{12}")
SAID = {
    "recovered": "The container of this session had ended, so a new one was started. The files in /workspace are as they were; "
                 "programs that ran in the old one and what they held in memory are gone.",
    "limits": "The owner changed the target, so its container was replaced. The files in /workspace are as they were.",
    "files_gone": "The container of this session and its files are gone, so it begins empty.",
    "lifetime": "The session before this one reached its lifetime. This is a new one; the files in /workspace are still there.",
    "session_terminated": "The container ended while the command ran, so what the command did may be incomplete. It is not run "
                          "again by itself. The next command goes on in a new container with the same files.",
    "lifetime_limit": "The session reached its lifetime while the command ran, and ended. The next command starts a new one; the "
                      "files in /workspace stay.",
    "timeout": "The command passed its time limit of {seconds} s, so its container was ended. The files in /workspace stay.",
    "estop": "The emergency stop ended the container.",
    "storage_limit": "The files in /workspace take more than the {storage_mb} MB of the target, so the container was ended. They are "
                     "still there: a command that removes some of them can run.",
    "storage_unmeasured": "The files in /workspace cannot be measured, because a folder there cannot be read or there are too many "
                          "files, so the container was ended. They are still there: a command that puts it right can run.",
    "memory_limit": "It was killed, because the container used all of its {memory_mb} MB of memory.",
    "session_unavailable": "The container of this session could not be started: {why}. Nothing ran.",
}


class _Session:
    """What is known of the session of one target while this hub runs."""

    def __init__(self) -> None:
        self.one_at_a_time = asyncio.Lock()
        self.guard: asyncio.Task | None = None
        self.live = False
        self.settled = 0                           # what its files took when the last command ended


class DockerSessions:
    """The container sessions of one hub, one for each target that keeps one."""

    def __init__(self, folder: str | Path, *, estop: Callable[[], bool] | None = None, clock: Callable[[], float] = time.time) -> None:
        self.folder, self._estop, self._clock = Path(folder), estop, clock
        self._known: dict[str, _Session] = {}

    # ── the record ───────────────────────────────────────────────────────

    def _place(self, target: str) -> Path:
        return self.folder / re.sub(r"[^A-Za-z0-9_-]", "_", target)

    def files(self, target: str) -> Path:
        return self._place(target) / "files"

    def stored(self, target: str) -> dict[str, Any] | None:
        try:
            row = json.loads((self._place(target) / "session.json").read_text(encoding="utf-8"))
            return row if _NAME.fullmatch(row["container"]) and row["ends_at"] >= row["began_at"] else None
        except (OSError, KeyError, TypeError, ValueError):
            return None

    def _keep(self, target: str, row: dict[str, Any]) -> None:
        place = self._place(target)
        place.mkdir(parents=True, exist_ok=True, mode=0o700)
        draft = place / "session.json.new"
        draft.write_text(json.dumps(row), encoding="utf-8")
        os.replace(draft, place / "session.json")

    def view(self, target: str) -> dict[str, Any] | None:
        """How it is with the session of *target*, for the page. None when it never had one. Blocking."""
        row = self.stored(target)
        if row is None:
            return None
        size, known = folder_size(self.files(target)), self._known.get(target)
        runs = known is not None and known.live and self._clock() < row["ends_at"]
        return {"state": "running" if runs else "ended", "began_at": row["began_at"], "ends_at": row["ends_at"],
                "containers": row["generation"], "bytes": size[0] if size else None}

    # ── docker ───────────────────────────────────────────────────────────

    @staticmethod
    async def _docker(*words: str, seconds: float = _ASK_SECONDS) -> tuple[int, str]:
        """``(exit code, what it printed or complained of)``. Raises OSError without the program, TimeoutError without an answer."""
        proc = await asyncio.create_subprocess_exec("docker", *words, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), seconds)
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        return proc.returncode or 0, (out if not proc.returncode else err).decode("utf-8", "replace").strip()

    async def _state(self, container: str) -> tuple[bool, bool]:
        """``(it runs, it ran out of memory once)``."""
        code, text = await self._docker("inspect", "-f", "{{.State.Running}} {{.State.OOMKilled}}", container)
        return (text.startswith("true"), text.endswith("true")) if code == 0 else (False, False)

    async def _end_container(self, target: str) -> None:
        """End its container, and make sure of it: a name that nothing answers to any more."""
        row = self.stored(target)
        known = self._known.get(target)
        if row is not None:
            await self._docker("rm", "-f", row["container"])
            if (await self._state(row["container"]))[0]:
                raise OSError("a container could not be ended")
        if known is not None:
            known.live = False

    async def _user(self) -> list[str]:
        """The hub's own user, so what a command writes is its own, and it may write nowhere else as root."""
        if not hasattr(os, "getuid"):
            return []
        code, text = await self._docker("info", "-f", "{{json .SecurityOptions}}")
        rootless = code == 0 and "rootless" in text    # there the root of the container is the hub's user already
        return ["--user", "0:0" if rootless else f"{os.getuid()}:{os.getgid()}"]

    async def _start(self, target: str, row: dict[str, Any], sandbox: Any, limits: TargetLimits) -> None:
        from agents.core.sandbox import _bind_mount

        files = self.files(target)
        files.mkdir(parents=True, exist_ok=True, mode=0o700)
        memory = limits.memory_mb or sandbox.max_memory_mb
        left = max(1, int(row["ends_at"] - self._clock()))
        code, text = await self._docker(
            "run", "-d", "--rm", "--init", "--name", row["container"], "--label", f"{LABEL}={target}",
            "--network", "none", *await self._user(), "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", f"{memory}m", "--memory-swap", f"{memory}m", "--cpus", str(limits.cpus or 1),
            "--pids-limit", str(limits.processes or 50),
            *(["--ulimit", f"fsize={limits.storage_mb * MB}"] if limits.storage_mb else []),
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777",  # nosec B108 - inside the container
            *_bind_mount(str(files), "/workspace", readonly=False), "-e", "HOME=/workspace", "-w", "/workspace",
            sandbox.docker_image, "sleep", str(left), seconds=_START_SECONDS)
        if code != 0:
            raise OSError(text.splitlines()[-1][:300] if text else f"docker answered {code}")

    @staticmethod
    def _terms(sandbox: Any, limits: TargetLimits) -> str:
        """What the container was started with. Another answer means that it needs a new one."""
        text = json.dumps([sandbox.docker_image, sandbox.max_memory_mb, {**limits.shown(), "timeout_s": None}], sort_keys=True)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    async def _ready(self, target: str, sandbox: Any, limits: TargetLimits) -> tuple[dict[str, Any], str]:
        """The session with a container that runs, and what had to be done for it (a key of :data:`SAID`, or "")."""
        known, now, terms = self._known[target], self._clock(), self._terms(sandbox, limits)
        lasts, row = 60 * (limits.lifetime_minutes or SESSION_MINUTES), self.stored(target)
        why = ""
        if row is not None:
            ends = row["began_at"] + lasts
            runs = (await self._state(row["container"]))[0]
            if ends - now < 1 or row["ends_at"] - now < 1:
                why = "lifetime"
            elif not runs:
                why = "recovered" if self.files(target).is_dir() else "files_gone"
            elif row["terms"] != terms:
                why = "limits"
            else:
                self._guarded(target, limits)
                known.live = True
                return row, ""
            await self._end_container(target)
        fresh = row is None or why in ("lifetime", "files_gone")
        row = {"container": f"nerva-session-{secrets.token_hex(6)}", "terms": terms,
               "began_at": now if fresh else row["began_at"], "generation": 1 if fresh else row["generation"] + 1}
        row["ends_at"] = row["began_at"] + lasts
        # The record first: a container that nobody knows of would run on.
        await asyncio.to_thread(self._keep, target, row)
        await self._start(target, row, sandbox, limits)
        known.live = True
        known.settled = 0
        self._guarded(target, limits)
        return row, why

    # ── between commands ─────────────────────────────────────────────────

    def _stopped(self) -> bool:
        try:
            return self._estop is not None and self._estop()
        except Exception:
            return True                                # a stop switch that cannot be read is on

    async def _full(self, target: str, limits: TargetLimits, before: int) -> str:
        """Why its files have to end it (a key of :data:`SAID`), or "": they take more than the limit, and more than
        *before*, for what is too much already may shrink, or nobody can tell what they take."""
        if limits.storage_mb is None:
            return ""
        size = await asyncio.to_thread(folder_size, self.files(target))
        if size is None:
            return "storage_unmeasured"
        return "storage_limit" if size[0] > max(limits.storage_mb * MB, before) else ""

    def _guarded(self, target: str, limits: TargetLimits) -> None:
        known = self._known[target]
        if known.guard is not None:
            known.guard.cancel()
        known.guard = asyncio.create_task(self._guard(target, limits), name=f"container session {target}")

    async def _guard(self, target: str, limits: TargetLimits) -> None:
        """While no command runs in it: the emergency stop, the owner's settings and what is still written."""
        from .target_config import effective_targets

        def wanted() -> bool:
            return any(row.name == target and row.enabled and row.limits.session for row in effective_targets())

        known = self._known[target]
        while known.live:
            await asyncio.sleep(_BETWEEN_SECONDS)
            if known.one_at_a_time.locked():
                continue
            try:
                over = self._stopped() or not await asyncio.to_thread(wanted) or await self._full(target, limits, known.settled)
            except Exception:
                logger.warning("a container session could not be looked at and is ended", exc_info=True)
                over = True
            row = self.stored(target)
            if row is None or self._clock() >= row["ends_at"]:
                over = True
            if over and not known.one_at_a_time.locked():
                async with known.one_at_a_time:
                    with contextlib.suppress(OSError, TimeoutError):
                        await self._end_container(target)
                        return

    # ── a command ────────────────────────────────────────────────────────

    async def run(self, sandbox: Any, *, target: str, command: str, limits: TargetLimits, seconds: int) -> dict[str, Any]:
        """Run *command* in the session of *target*. Waits for the one before it."""
        known = self._known.setdefault(target, _Session())
        async with known.one_at_a_time:
            began = time.monotonic()
            if self._stopped():
                return {"ok": False, "reason": "estop", "detail": SAID["estop"] + " Nothing ran."}
            try:
                row, why = await self._ready(target, sandbox, limits)
            except (OSError, TimeoutError) as exc:
                known.live = False
                logger.warning("a container session could not be started", exc_info=True)
                text = SAID["session_unavailable"].format(why=str(exc) or "Docker did not answer in time")
                return {"ok": False, "reason": "session_unavailable", "detail": text}
            words = ["sh", "-c", command]
            if (refused := sandbox.dispatch_refused(words, seconds)):
                return {"ok": False, "exit_code": -1, "stdout": "", "stderr": refused, "duration": round(time.monotonic() - began, 3)}
            result = await self._execute(sandbox, target, row, words, limits, seconds)
            size = await asyncio.to_thread(folder_size, self.files(target))
            known.settled = size[0] if size else known.settled
        detail = " ".join(text for text in (SAID.get(why), result.get("detail")) if text)
        return {**result, "duration": round(time.monotonic() - began, 3), **({"detail": detail} if detail else {}),
                "session": {"container": row["generation"], "recovered": why == "recovered", "ends_at": round(row["ends_at"])}}

    async def _execute(self, sandbox: Any, target: str, row: dict[str, Any], words: list[str], limits: TargetLimits, seconds: int) -> dict[str, Any]:
        size = await asyncio.to_thread(folder_size, self.files(target))
        before = size[0] if size else 0
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-w", "/workspace", row["container"], *words, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        reading = asyncio.create_task(sandbox._read_output_capped(proc))
        until, reason = time.monotonic() + seconds, ""
        try:
            while not reading.done():
                await asyncio.wait({reading}, timeout=min(_LOOK_SECONDS, max(0.01, until - time.monotonic())))
                if reading.done():
                    break
                reason = "timeout" if time.monotonic() >= until else "estop" if self._stopped() else (
                    await self._full(target, limits, before))
                if reason:
                    await self._end_container(target)         # the client alone would leave the command running inside
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(reading), 5)
                    break
        except BaseException:
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.shield(self._end_container(target))
            raise
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
            if not reading.done():
                reading.cancel()
        out, err = reading.result() if reading.done() and not reading.cancelled() and reading.exception() is None else ("", "")
        code = proc.returncode if not reason else -1
        if not reason and code != 0:
            runs, memory = await self._state(row["container"])
            if not runs:
                self._known[target].live = False
                reason, code = "lifetime_limit" if self._clock() >= row["ends_at"] - 1 else "session_terminated", -1
            elif memory and code == 137:
                reason = "memory_limit"
        elif not reason and (reason := await self._full(target, limits, before)):
            await self._end_container(target)
        shown = {**limits.shown(), "memory_mb": limits.memory_mb or sandbox.max_memory_mb}
        detail = SAID[reason].format(**{"seconds": seconds, **shown}) if reason else ""
        return {"ok": code == 0 and not reason, "exit_code": code, "stdout": out, "stderr": err,
                **({"reason": reason, "detail": detail} if reason else {})}

    # ── its end ──────────────────────────────────────────────────────────

    async def end(self, target: str, *, files: bool = False) -> None:
        """End the session of *target*, once the command in it is over; with *files*, what it kept goes too.
        Raises OSError or TimeoutError when its container cannot be ended; then nothing is removed."""
        known = self._known.setdefault(target, _Session())
        async with known.one_at_a_time:
            await self._end_container(target)
            if files:
                await asyncio.to_thread(shutil.rmtree, self._place(target), True)

    async def shutdown(self) -> int:
        """End every container with the hub; how many there were. Their files stay."""
        live = [target for target, known in self._known.items() if known.live]
        for known in self._known.values():
            if known.guard is not None:
                known.guard.cancel()
        done = await asyncio.gather(*(self._end_container(target) for target in live), return_exceptions=True)
        for target, answer in zip(live, done, strict=True):
            if isinstance(answer, BaseException):
                logger.warning("the container of %s could not be ended; it ends with its lifetime", target)
        return len(live)

    def recover(self) -> int:
        """End what an earlier hub left running. How many records there were. Blocking."""
        rows = [row for path in self.folder.glob("*/session.json") if (row := self.stored(path.parent.name)) is not None]
        for row in rows:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(["docker", "rm", "-f", row["container"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # nosec B603 B607
                               stderr=subprocess.DEVNULL, timeout=_ASK_SECONDS, check=False)
        return len(rows)

    async def forget(self) -> list[str]:
        """"Forget me": every container ends and every file goes. The targets whose container would not end."""
        failed = []
        for path in tuple(self.folder.glob("*")):
            try:
                await self.end(path.name, files=True)
            except (OSError, TimeoutError):
                failed.append(path.name)
        return failed


def of(processes: Any) -> DockerSessions | None:
    """The container sessions of this hub. They stand with its programs, and end with them."""
    if processes is None:
        return None
    if processes.containers is None:
        processes.containers = DockerSessions(processes.folder.parent / FOLDER, estop=processes._estop)
    return processes.containers


__all__ = ["FOLDER", "SAID", "DockerSessions", "of"]
