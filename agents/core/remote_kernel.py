"""A session's Python interpreter in a container on another machine (H540, H305).

It is the container of ``detached_kernel`` with the same limits (no network, read-only, no privileges, an image
pinned by its digest), started by Docker on one SSH machine the owner declared. What is different is here:

* Everything crosses the hardened SSH client of ``ssh_transport``: one connection for each step, the declared key
  and the pinned host key. The key stays on this computer. Code and answers travel on standard input, never in a
  command line of that machine.
* No folder is shared, so a script's tool calls come back over the same exchange. The hub writes them into the
  mailbox it gives every kernel and answers them there, with the approvals and limits of a kernel on this computer.
* Only Docker runs there. Where it is missing, or the image is, the cell is refused: Python never runs outside a
  container on that machine, nor on this computer instead.
* A container ends by itself (:data:`GUARD`) once the hub was silent for :data:`SILENCE` seconds, and after
  :data:`LIFETIME` in any case. So one is not left behind when the hub or the line is gone. It is housekeeping: a
  program in the container can pretend that the hub still speaks, and is then ended by the lifetime.

What comes back is untrusted text: its size, its form and the names of its calls are checked before use.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .detached_kernel import DETACHED_WORKER_SOURCE, MAILBOX_IO, MAX_PACKET
from .environments.file_rpc import MAX_RPC_FILE_BYTES, format_sequence
from .environments.remote_jobs import Unreachable, why_unreachable
from .session_kernels import (
    CHILD_RPC_ROOT,
    CRASHED,
    EXPIRED,
    KERNEL_UNAVAILABLE,
    STOPPED,
    TIMED_OUT,
    KernelKey,
    KernelRefused,
    KernelTeardownUnconfirmed,
    PipeKernelBackend,
    docker_kernel_argv,
)

logger = logging.getLogger("jarvis.remote_kernel")

#: Seconds without a word of the hub after which a container ends, and the most it lives.
SILENCE, LIFETIME = 120, 12 * 3600
#: How often the hub speaks to an idle one.
BEAT_SECONDS = 20.0
#: Seconds one step may take beside the time to connect.
START_SECONDS, STEP_SECONDS = 40, 20
#: How long one look waits there for something to report, while no answer of a tool is due.
LOOK_SECONDS = 4.0
MAX_CALLS_PER_LOOK = 32
#: A look brings a little more than one packet of output, and what the calls it reports weigh.
MAX_LOOK_BYTES = 2 * MAX_PACKET + 4 * MAX_RPC_FILE_BYTES

_BEAT = "/tmp/nerva-kernel-beat"  # noqa: S108  # nosec B108 - the container's own tmpfs
_CALLS = "/tmp/nerva-calls"  # noqa: S108  # nosec B108 - the container's own tmpfs

#: Process 1 of the container. The worker is its child: when this ends, the container does.
GUARD = f'''
import os, time
with open("{_BEAT}", "w"):
    pass
_child = os.fork()
if _child:
    _seen, _end = os.stat("{_BEAT}").st_mtime_ns, time.monotonic() + {LIFETIME}
    _until = time.monotonic() + {SILENCE}
    while time.monotonic() < min(_until, _end):
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == _child:
                break
            _beat = os.stat("{_BEAT}").st_mtime_ns
        except OSError:
            break
        if _beat != _seen:
            _seen, _until = _beat, time.monotonic() + {SILENCE}
        time.sleep(0.5)
    try:
        os.kill(_child, 9)
    except OSError:
        pass
    os._exit(0)
'''
REMOTE_WORKER_SOURCE = GUARD + DETACHED_WORKER_SOURCE

#: One step: say that the hub is there, hand over the answers and the request, and bring back what the worker wrote
#: and the tool calls it asks for. A marked line of JSON comes first, since a login shell may greet; the packets follow it
#: as they are.
STEP = MAILBOX_IO + f'''
import json, re, sys
ask = json.loads(sys.stdin.buffer.read())
for _ in range(500):
    if os.path.lexists(ROOT):
        break
    time.sleep(0.02)
os.utime("{_BEAT}")
CALLS = "{_CALLS}"
cell = os.path.join(CALLS, ask["cell"]) if ask["cell"] else ""
if cell:
    os.makedirs(cell, 0o700, exist_ok=True)
for seq, text in ask["answers"].items():
    part = os.path.join(cell, "res_%s.part" % seq)
    with open(part, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(part, os.path.join(cell, "res_%s.json" % seq))
if ask["request"] is not None:
    write_packet("request", ask["request"].encode("utf-8"))
packets, size, calls, weight = [], 0, [], 0
begun = time.monotonic()
end, first, last = begun + ask["wait"], 0.0, 0.0
while ask["look"]:
    packet = read_packet("response")
    now = time.monotonic()
    if packet is not None:
        packets.append(packet)
        size += len(packet)
        first, last = first or now, now
        if size > LIMIT:
            break
        continue
    for name in sorted(os.listdir(cell)) if cell else ():
        if re.fullmatch("req_[0-9]{{6,10}}[.]json", name) is None or len(calls) >= {MAX_CALLS_PER_LOOK} or weight > {MAX_RPC_FILE_BYTES}:
            continue
        path = os.path.join(cell, name)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read({MAX_RPC_FILE_BYTES} + 1)
        os.unlink(path)
        weight += len(raw)
        calls.append([int(name[4:-5]), raw[:{MAX_RPC_FILE_BYTES} + 1].decode("utf-8", "replace")])
    if calls or (packets and (now - last > 0.05 or now - first > 1.0)) or now > end:
        break
    time.sleep(0.001 if packets else 0.005)
out = sys.stdout.buffer
out.write(b"\\nnerva-step " + json.dumps({{"size": size, "calls": calls}}).encode("utf-8") + b"\\n")
for packet in packets:
    out.write(packet)
out.flush()
'''


class MachineRefused(KernelRefused):
    """``detail`` says it in a sentence for a person. No cell ran because of what it names."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.detail = detail


@dataclass(frozen=True)
class Machine:
    """One declared SSH machine as the owner has it now. ``mark`` changes with everything an approval is for."""

    name: str
    account: str
    mark: str
    transport: Any = field(repr=False, compare=False)
    #: The owner's time limit of one command there (H280), for one cell.
    seconds: int | None = None


@dataclass(slots=True)
class _Handle:
    name: str
    token: str
    machine: Machine
    mailbox: Path | None
    child_rpc_dir: str = _CALLS
    running: bool = True
    ended: str = ""
    cell_seconds: float = 0.0
    heard: float = 0.0
    used: float = 0.0
    began: float = 0.0
    busy: int = 0
    monitor: asyncio.Task | None = None
    execution_context: dict = field(default_factory=dict)

    @property
    def shown(self) -> dict:
        return {"backend": RemoteDockerBackend.name, "machine": self.machine.name}


def _said(raw: bytes) -> str:
    """The last line another machine said, as harmless text."""
    lines = [line for line in raw.decode("utf-8", "replace").splitlines() if line.strip()]
    return "".join(char if " " <= char <= "~" else " " for char in (lines[-1] if lines else ""))[:200].strip()


def _start_problem(machine: Machine, image: str, code: int, said: bytes) -> MachineRefused | None:
    """Why Docker there started nothing, where its answer says so."""
    if code in (126, 127) and b"OCI" not in said:
        return MachineRefused("remote_docker_missing", f"{machine.name} has no docker program that {machine.account} can start.")
    if b"o such image" in said or b"nable to find image" in said:
        return MachineRefused("remote_image_missing", f"{machine.name} does not have the image yet. On that machine, run: docker pull {image}")
    if re.search(rb"(?i)permission denied|cannot connect to the docker daemon|failed to connect to the docker api", said):
        return MachineRefused("remote_docker_refused", f"Docker on {machine.name} does not answer {machine.account}: {_said(said)}")
    return None


class _Reader:
    """The two reads of a stream the frame reader needs, over one exchange after another."""

    def __init__(self, backend: RemoteDockerBackend, handle: _Handle, *, cell: str = "", request: str | None = None) -> None:
        self.backend, self.handle, self.cell, self.request = backend, handle, cell, request
        self.buffer, self.due = b"", set()
        self.box = handle.mailbox / cell if handle.mailbox is not None and cell else None

    async def readline(self) -> bytes:
        while b"\n" not in self.buffer:
            await self._more()
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line + b"\n"

    async def readexactly(self, size: int) -> bytes:
        while len(self.buffer) < size:
            await self._more()
        body, self.buffer = self.buffer[:size], self.buffer[size:]
        return body

    async def _more(self) -> None:
        answers = await self._answers() if self.due else {}
        request, self.request = self.request, None
        packets, calls = await self.backend.step(
            self.handle, cell=self.cell, request=request, answers=answers, wait=0.1 if self.due else LOOK_SECONDS)
        if calls and self.box is None:
            raise KernelRefused(CRASHED)
        for seq, raw in calls:
            token = format_sequence(seq)
            self.due.add(token)
            await asyncio.to_thread(self._hand_in, token, raw)
        self.buffer += packets

    def _hand_in(self, token: str, raw: str) -> None:
        part = self.box / f"{token}.part"
        part.write_text(raw, encoding="utf-8", newline="")
        part.replace(self.box / f"req_{token}.json")

    async def _answers(self) -> dict[str, str]:
        """What the hub answered since. It waits a little for the first, so that the line is not asked in vain."""
        until = time.monotonic() + 1.0
        while True:
            found = {token: path for token in self.due if (path := self.box / f"res_{token}.json").exists()}
            if found or time.monotonic() > until:
                break
            await asyncio.sleep(0.01)
        answers = {}
        for token, path in found.items():
            answers[token] = await asyncio.to_thread(path.read_text, encoding="utf-8")
            with contextlib.suppress(OSError):
                path.unlink()
            self.due.discard(token)
        return answers


class RemoteDockerBackend(PipeKernelBackend):
    """Kernels on SSH machines. Which one is said at each start, in the context's ``machine``."""

    name = "ssh-docker"

    def __init__(self, image: str, *, idle_ttl_seconds: float, cell_timeout_seconds: float, estop: Callable[[], bool] = lambda: False) -> None:
        if not re.fullmatch(r"[^\s]+@sha256:[a-fA-F0-9]{64}", image):
            raise ValueError("session image must be pinned by digest")
        super().__init__(docker_kernel_argv(image), name=self.name, child_root=CHILD_RPC_ROOT)
        self.image, self._idle_ttl, self._cell_seconds = image, float(idle_ttl_seconds), float(cell_timeout_seconds)
        self._estop = estop

    # ── the wire ─────────────────────────────────────────────────────────────

    @staticmethod
    async def _ask(machine: Machine, argv: list[str], *, data: bytes | None = None, seconds: float = STEP_SECONDS,
                   most: int = MAX_PACKET) -> tuple[int, bytes, bytes]:
        answer = await machine.transport.exchange(
            machine.name, argv, stdin=data, timeout=int(machine.transport.connect_timeout + seconds), max_stdout=most)
        if (gone := why_unreachable(answer)) is not None:
            raise gone
        return answer["exit_code"], answer["stdout"], answer["stderr"]

    async def step(self, handle: _Handle, *, cell: str = "", request: str | None = None,
                   answers: Mapping[str, str] | None = None, wait: float = 0.0, look: bool = True) -> tuple[bytes, list[tuple[int, str]]]:
        ask = json.dumps({"cell": cell, "request": request, "answers": dict(answers or {}), "wait": wait, "look": look})
        try:
            code, out, _err = await self._ask(handle.machine, ["docker", "exec", "-i", handle.name, "python", "-c", STEP],
                                              data=ask.encode("utf-8"), seconds=STEP_SECONDS + wait, most=MAX_LOOK_BYTES)
        except Unreachable as gone:
            if gone.reason == "output_too_large":
                raise KernelRefused(CRASHED) from None
            raise self._lost(handle.machine, gone) from None
        if code:
            raise KernelRefused(CRASHED)              # no such container, or its worker broke the protocol
        handle.heard = time.monotonic()
        head, _, packets = out.partition(b"\nnerva-step ")[2].partition(b"\n")
        try:
            said = json.loads(head)
            calls = [(seq, raw) for seq, raw in said["calls"]]
            if (said["size"] != len(packets) or len(calls) > MAX_CALLS_PER_LOOK
                    or not all(type(seq) is int and 0 < seq < 10 ** 9 and isinstance(raw, str) for seq, raw in calls)):
                raise ValueError("answer out of form")
        except (KeyError, TypeError, ValueError):
            raise KernelRefused(CRASHED) from None
        return packets, calls

    @staticmethod
    def _lost(machine: Machine, gone: Unreachable) -> MachineRefused:
        return MachineRefused("machine_unreachable", f"{machine.name} could not be asked: {gone.said}.")

    # ── one kernel ───────────────────────────────────────────────────────────

    async def start(self, key: KernelKey, *, rpc_dir: str = "", child_rpc_dir: str = "",  # noqa: ARG002 - the manager's own
                    execution_context: Mapping[str, Any] | None = None) -> _Handle:
        context = dict(execution_context or {})
        machine = context.pop("machine", None)
        if type(machine) is not Machine:
            raise KernelRefused(KERNEL_UNAVAILABLE)
        token = secrets.token_hex(16)
        argv = list(self._argv(key, token, ""))        # no folder of this computer
        config = self._startup_config(token, context, "", argv, source="")
        argv[argv.index("-i")] = "-d"
        argv[3:3] = ["--pull", "never", "--log-driver", "none"]
        argv[-1] = REMOTE_WORKER_SOURCE
        now = time.monotonic()
        seconds = min(self._cell_seconds, machine.seconds or self._cell_seconds)
        handle = _Handle(argv[argv.index("--name") + 1], token, machine, Path(rpc_dir) if rpc_dir else None,
                         cell_seconds=seconds + machine.transport.connect_timeout, heard=now, used=now, began=now)
        self._validate_context(context)
        try:
            code, _out, said = await self._ask(machine, argv, seconds=START_SECONDS)
        except Unreachable as gone:
            refusal: BaseException = self._lost(machine, gone)
            if gone.never:
                raise refusal from None
        except BaseException as failure:
            refusal = failure
        else:
            if code == 0:
                return await self._greet(handle, config, context)
            known = _start_problem(machine, self.image, code, said)
            if known is not None:
                raise known
            refusal = MachineRefused("remote_docker_failed", f"Docker on {machine.name} did not start the session: {_said(said)}")
        await self._undo(handle, refusal)
        raise refusal

    async def _greet(self, handle: _Handle, config: dict, context: Mapping[str, Any]) -> _Handle:
        try:
            self._validate_context(context)
            reader = _Reader(self, handle, request=json.dumps(config) + "\n")
            ready = await asyncio.wait_for(self._read_reply(SimpleNamespace(stdout=reader), handle.token),
                                           START_SECONDS + handle.machine.transport.connect_timeout)
            if not ready.get("ready"):
                raise KernelRefused(CRASHED)
        except BaseException as failure:
            refusal = MachineRefused("remote_docker_failed", f"The session on {handle.machine.name} did not come up.") if (
                isinstance(failure, TimeoutError) or type(failure) is KernelRefused and failure.reason == CRASHED) else failure
            await self._undo(handle, refusal)
            raise refusal from None
        handle.execution_context = ready.get("execution_context") or {}
        handle.monitor = asyncio.create_task(self._watch(handle))
        return handle

    async def _undo(self, handle: _Handle, why: BaseException) -> None:
        try:
            await self.stop(handle)
        except Exception:
            raise KernelTeardownUnconfirmed(handle, cancelled=isinstance(why, asyncio.CancelledError)) from None

    async def _watch(self, handle: _Handle) -> None:
        """Speak to it while it is wanted, and end it when nobody used it: nothing else does while no cell comes."""
        while handle.running:
            await asyncio.sleep(BEAT_SECONDS)
            now = time.monotonic()
            stopped = await asyncio.to_thread(self._stopped)
            if not handle.busy and (stopped or now - handle.used > self._idle_ttl or now - handle.began > LIFETIME):
                handle.ended = STOPPED if stopped else EXPIRED
                with contextlib.suppress(KernelTeardownUnconfirmed):       # silent from here on, it ends itself
                    await self.stop(handle)
                handle.running = False
                return
            if now - handle.heard < BEAT_SECONDS:
                continue
            try:
                await self.step(handle, look=False)
            except MachineRefused:
                handle.running = time.monotonic() - handle.heard < SILENCE
            except KernelRefused:
                handle.running = False

    def _stopped(self) -> bool:
        try:
            return bool(self._estop())
        except Exception:
            return True                      # a stop switch that cannot be read is on

    def alive(self, handle: _Handle | None) -> bool:
        return handle is not None and handle.running

    async def probe(self, handle: _Handle) -> bool:
        """Whether it is there. A machine that does not answer says nothing of it: that is a refusal, not an end."""
        if not self.alive(handle) or time.monotonic() - handle.heard < 5:
            return self.alive(handle)
        try:
            await self.step(handle, look=False)
        except MachineRefused:
            handle.running = time.monotonic() - handle.heard < SILENCE
            if handle.running:
                raise
        except KernelRefused:
            handle.running = False
        return handle.running

    async def run_cell(self, handle: _Handle, cell: str, *, timeout: float, rpc_dir: str = "", max_tool_calls: int = 0,
                       sinks: Any = None) -> dict:
        cell_id = secrets.token_hex(16)
        request = json.dumps({"cell": cell, "cell_id": cell_id, "rpc_dir": rpc_dir, "max_calls": int(max_tool_calls)},
                             ensure_ascii=False) + "\n"
        if len(request.encode("utf-8")) > MAX_PACKET:
            raise KernelRefused(CRASHED)
        reader = _Reader(self, handle, cell=rpc_dir.rpartition("/")[2], request=request)
        handle.busy += 1
        try:
            return await asyncio.wait_for(self._read_reply(SimpleNamespace(stdout=reader), handle.token, sinks=sinks, cell_id=cell_id),
                                          timeout)
        except TimeoutError:
            raise KernelRefused(TIMED_OUT) from None
        except (OSError, ValueError):
            raise KernelRefused(CRASHED) from None
        finally:
            handle.busy -= 1
            handle.used = time.monotonic()

    async def stop(self, handle: _Handle) -> None:
        """End it, and know that it ended: a closed connection leaves a container running."""
        if handle.monitor is not None and handle.monitor is not asyncio.current_task():
            handle.monitor.cancel()
            await asyncio.wait([handle.monitor])
        try:
            code, _out, _err = await self._ask(handle.machine, ["docker", "rm", "-f", handle.name])
            if code:
                code, left, _err = await self._ask(handle.machine, [
                    "docker", "ps", "-a", "--filter", f"name=^/{handle.name}$", "--format", "{{.Names}}"])
                if code or handle.name.encode() in left:
                    raise KernelTeardownUnconfirmed(handle)
        except Unreachable:
            raise KernelTeardownUnconfirmed(handle) from None
        handle.running = False


class KernelBackends:
    """The kernels of this computer and those of other machines behind one manager. Each stays with what started it."""

    def __init__(self, local: PipeKernelBackend, remote: RemoteDockerBackend) -> None:
        self.local, self.remote = local, remote
        self.name = local.name

    def _of(self, handle: object) -> Any:
        return self.remote if isinstance(handle, _Handle) else self.local

    def child_rpc_dir(self, host_dir: str) -> str:
        return self.local.child_rpc_dir(host_dir)

    async def start(self, key: KernelKey, **how: Any) -> object:
        elsewhere = "machine" in (how.get("execution_context") or {})
        return await (self.remote if elsewhere else self.local).start(key, **how)

    def alive(self, handle: object) -> bool:
        return self._of(handle).alive(handle)

    async def probe(self, handle: object) -> bool:
        return await self._of(handle).probe(handle)

    async def run_cell(self, handle: object, cell: str, **how: Any) -> dict:
        return await self._of(handle).run_cell(handle, cell, **how)

    async def stop(self, handle: object) -> None:
        await self._of(handle).stop(handle)


__all__ = ["KernelBackends", "LIFETIME", "Machine", "MachineRefused", "RemoteDockerBackend", "SILENCE"]
