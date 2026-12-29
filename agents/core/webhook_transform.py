"""H479: the owner's own script between a webhook delivery and what it starts.

A hook may keep one small Python program (``transform``). It reads one JSON object from its
standard input, ``{"event", "payload", "text"}`` (``text`` is what the hook would have passed on),
and what it prints is what the agent, the workflow or the channel gets instead. A delivery is
dropped, for good, when the script prints nothing, prints ``[SILENT]``, or ends with an exit code
other than 0. Anything else that goes wrong (no Docker, too slow, too much output, bytes that are no
text, a stop) is :class:`TransformFailed`: the script decided nothing, so the sender is told to
try again.

The payload is written by whoever sends it, so the script runs only in a container of its own per
delivery: no network, no folder of this computer, a read-only root, no capability, an unprivileged
user, bounded memory, processes and time. There is no fallback to this computer. The script and the
delivery go into the container over standard input. The delivery is never in a command line, a file
or a container log; the script is on a command line inside the container, so it is no place for a
key. The program kept in the hook's record is what runs; there is no path that could later hold something else. Only
the admin routes write it, and every save is on the audit record with its fingerprint. That save is
the owner's standing yes; each run still asks the emergency stop and the Action Kernel.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import secrets
import unicodedata
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass

from .acquisition.sandbox_profile import DockerSandboxRunner
from .channels.outbound_safety import is_silence

logger = logging.getLogger("jarvis.webhooks")

MAX_OUTPUT = 32 * 1024       # bytes a script may print
RUN_SECONDS = 5.0            # the script itself, inside the container
CONTAINER_SECONDS = 20.0     # with the container's start and end
MAX_RUNNING = 2              # scripts at once, on the whole hub
WAIT_SECONDS = 10.0          # a delivery waits this long for its turn
MAX_WAITING = 16             # each of them holds its body in memory
ANSWER_BYTES = 192 * 1024    # the wrapper's answer; more than MAX_OUTPUT and an error text need
IMAGE = "python:3.12-slim"   # the hub's sandbox image, when no sandbox is composed
AGENT = "webhook"

#: Starts the script and answers one JSON line about it. It is a program of its own, so that how
#: the script ended (its exit code) is never confused with how Docker ended (125, 137).
_WRAPPER = r"""
import base64, json, subprocess, sys, threading
job = json.loads(sys.stdin.buffer.readline())
given = sys.stdin.buffer.read()
def answer(**what):
    sys.stdout.write(json.dumps(what)); sys.stdout.flush(); raise SystemExit(0)
try:
    compile(job["source"], "transform", "exec")
except SyntaxError as exc:
    answer(syntax=f"line {exc.lineno}: {exc.msg}")
except Exception as exc:
    answer(syntax=type(exc).__name__)
if job["check"]:
    answer(ready=True)
child = subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-c", job["source"]],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
late, said = [], [b""]
def stop():
    late.append(True); child.kill()
def feed():
    try:
        child.stdin.write(given); child.stdin.close()
    except (OSError, ValueError):
        pass
def listen():
    for part in iter(lambda: child.stderr.read1(65536), b""):
        said[0] = (said[0] + part)[-4096:]
timer = threading.Timer(job["seconds"], stop)
threads = [threading.Thread(target=work, daemon=True) for work in (feed, listen)]
for thread in [timer, *threads]:
    thread.start()
out = child.stdout.read(job["limit"] + 1)
over = len(out) > job["limit"]
if over:
    child.kill()
code = child.wait()
timer.cancel()
threads[1].join(1)
answer(exit=code, late=bool(late) and code != 0, over=over, out=base64.b64encode(out[:job["limit"]]).decode(),
       err=said[0].decode("utf-8", "replace"))
"""

RUNNER = DockerSandboxRunner(timeout_seconds=CONTAINER_SECONDS, max_output_bytes=ANSWER_BYTES)

#: Letters and marks that show as nothing, beside the format and control characters.
_BLANKS = "\u034f\u115f\u1160\u2800\u3164\uffa0"
_SURROGATE = re.compile("[\ud800-\udfff]")


class TransformFailed(Exception):
    """The script reached no decision. *reason* is for the owner; *status* answers a save."""

    def __init__(self, reason: str, *, status: int = 503) -> None:
        super().__init__(reason)
        self.reason, self.status = reason, status


@dataclass(frozen=True, slots=True)
class Transformed:
    text: str           # what goes on; "" for a dropped delivery
    dropped: str = ""   # why it was dropped


class _Places:
    """The places for running scripts, per event loop (a semaphore belongs to one loop)."""

    def __init__(self) -> None:
        self._loops: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    @asynccontextmanager
    async def one(self):
        state = self._loops.setdefault(asyncio.get_running_loop(), [asyncio.Semaphore(MAX_RUNNING), 0])
        busy = TransformFailed("too many transforms were running at once")
        if state[0].locked() and state[1] >= MAX_WAITING:
            raise busy
        state[1] += 1
        try:
            await asyncio.wait_for(state[0].acquire(), WAIT_SECONDS)
        except TimeoutError:
            raise busy from None
        finally:
            state[1] -= 1
        try:
            yield
        finally:
            state[0].release()


_PLACES = _Places()


def _image(orch) -> str:
    image = getattr(getattr(orch, "sandbox", None), "docker_image", None)
    return image if isinstance(image, str) and image and not image.startswith("-") else IMAGE


def _command(image: str, name: str) -> list[str]:
    return [
        "docker", "run", "--rm", "-i", "--pull", "never", "--name", name,
        "--network", "none", "--user", "65532:65532", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--read-only",
        "--memory", "256m", "--memory-swap", "256m", "--cpus", "1", "--pids-limit", "32",
        # A mount inside the container, not a path of this computer.
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--workdir", "/tmp",  # noqa: S108  # nosec B108
        "--log-driver", "none",        # the delivery must not stay in Docker's own log
        image, "python", "-I", "-X", "utf8", "-c", _WRAPPER,
    ]


def _not_started(result, image: str) -> str:
    said = str(result.stderr or "")
    lower = said.lower()
    if result.timed_out:
        return f"its container did not finish within {CONTAINER_SECONDS:g} seconds"
    if "filenotfounderror" in lower:
        return "Docker is not installed on this computer"
    if "no such image" in lower or "unable to find image" in lower:
        return f"the image {image} is not on this computer yet: run docker pull {image}"
    if "permission denied" in lower and "docker" in lower:
        return "the account that Nerva runs as may not use Docker"
    if "docker daemon" in lower or "docker api" in lower:
        return "Docker is not running on this computer"
    return f"its container ended without an answer (exit code {result.exit_code})"


async def _ask(orch, source: str, data: bytes, *, check: bool) -> dict:
    image, name = _image(orch), f"nerva-webhook-{secrets.token_hex(8)}"
    job = json.dumps({"source": source, "check": check, "seconds": RUN_SECONDS, "limit": MAX_OUTPUT})
    result = await RUNNER.run(_command(image, name), container_name=name, stdin=job.encode() + b"\n" + data)
    answer = None
    if result.exit_code == 0 and not result.timed_out:
        try:
            answer = json.loads(result.stdout)
        except ValueError:
            answer = None
    if not isinstance(answer, dict):
        raise TransformFailed(f"the transform could not run: {_not_started(result, image)}")
    if "syntax" in answer:
        raise TransformFailed(f"the transform is not valid Python: {str(answer['syntax'])[:200]}", status=422)
    return answer


def _may_run(orch, hook_id: str, source: str) -> None:
    """The stops and the kernel, for one run. The owner saved this exact script, so an approval
    mode that asks before an agent's action does not hold it; one that is off does."""
    from . import estop
    from .kernel import Action, Verdict
    from .kernel.binding import make_action_kernel
    from .webhooks import transform_digest

    try:
        switch = getattr(orch, "kill_switch", None)
        if estop.is_engaged() or (switch is not None and switch.is_halted()):
            raise TransformFailed("the emergency stop is on: the transform did not run")
        kernel = make_action_kernel(orch)
        if kernel is None:
            raise TransformFailed("the approval policy cannot be reached: the transform did not run")
        decision = kernel(Action(
            kind="tool.rpc", agent=AGENT, title="Run a webhook's transform in its container",
            payload={"tool": "webhook_transform", "target": hook_id, "sha256": transform_digest(source), "risk_tier": 1},
            origin="generated"))
        policy = getattr(getattr(orch, "autonomy", None), "policy", None) or getattr(orch, "autonomy_policy", None)
        asked = decision.verdict is Verdict.QUEUE and policy.effective_mode(AGENT) == "ask"
        if decision.verdict is not Verdict.GRANT and not asked:
            raise TransformFailed(f"the transform was not allowed to run: {decision.reason}")
    except TransformFailed:
        raise
    except Exception:
        logger.warning("webhook %s: the rules for its transform could not be read", hook_id, exc_info=True)
        raise TransformFailed("the rules for the transform could not be read: it did not run") from None


def delivery_input(event: str, payload, text: str) -> bytes:
    """What the script reads. JSON can name half a character, which UTF-8 cannot carry."""
    given = json.dumps({"event": event, "payload": payload, "text": text}, ensure_ascii=False)
    return _SURROGATE.sub("\ufffd", given).encode("utf-8")


def _shows_nothing(text: str) -> bool:
    return all(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Zs") or ch in _BLANKS for ch in text)


def _verdict(answer: dict) -> Transformed:
    code = answer.get("exit")
    if answer.get("over") is True:
        raise TransformFailed(f"the transform printed more than {MAX_OUTPUT} bytes: nothing was passed on")
    if answer.get("late") is True:
        raise TransformFailed(f"the transform ran longer than {RUN_SECONDS:g} seconds")
    if not isinstance(code, int) or isinstance(code, bool):
        raise TransformFailed("the transform's answer could not be read")
    if code < 0:
        raise TransformFailed(f"the transform was stopped by signal {-code} (out of memory?)")
    if code:
        said = str(answer.get("err") or "").strip().splitlines()
        if code == 1 and said and said[-1].partition(":")[0].strip() == "MemoryError":
            raise TransformFailed("the transform ran out of memory")
        return Transformed("", f"the transform ended with exit code {code}" + (f": {said[-1].strip()[:200]}" if said else ""))
    try:
        text = base64.b64decode(answer.get("out") or "", validate=True).decode("utf-8")
    except (TypeError, ValueError, binascii.Error):
        raise TransformFailed("the transform printed bytes that are not UTF-8 text") from None
    text = text.replace("\r\n", "\n").removesuffix("\n")
    if _shows_nothing(text):
        return Transformed("", "the transform printed nothing")
    if is_silence(text):
        return Transformed("", "the transform answered [SILENT]")
    return Transformed(text)


async def run(orch, hook_id: str, source: str, data: bytes) -> Transformed:
    """What one delivery becomes. Raises :class:`TransformFailed` when nothing was decided."""
    async with _PLACES.one():
        await asyncio.to_thread(_may_run, orch, hook_id, source)
        return _verdict(await _ask(orch, source, data, check=False))


async def check(orch, source: str) -> TransformFailed | None:
    """Why this computer cannot run *source*, or None. It starts the container a delivery would
    and compiles the script there; the script itself does not run."""
    try:
        boundary = getattr(orch, "credential_boundary", None)
        if boundary is not None and await asyncio.to_thread(boundary.holds_known_value, source):
            return TransformFailed("the transform spells out a key that the hub holds: take it out", status=422)
        async with _PLACES.one():
            await _ask(orch, source, b"", check=True)
    except TransformFailed as exc:
        return exc
    return None
