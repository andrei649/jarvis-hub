"""The wire to one saved gateway: a pinned HTTP client, over an SSH forward when it needs one (H175).

A link exists only while the owner uses it. The first request of a desktop window opened on a
gateway (or a test) creates it; editing or removing the gateway, ten idle minutes, this hub's
emergency stop, or the hub shutting down closes it, together with every reply still streaming
through it and an SSH connection that is still being made.

The emergency stop (the kill switch and ``/pause``) is read here, before every request and while
a link is open, whether or not the Action Kernel is on. One that cannot be read counts as engaged.

Every request goes through ``PluginHTTPClient``: the address is resolved once, checked and
pinned, the Action Kernel can refuse it when it is switched on, it is written to the network
monitor, TLS is verified and a redirect is never followed, so the access key reaches the one
address the owner typed. The machine that ssh contacts passes the same checks before ssh starts.

SSH gateways run ``ssh -N`` with one local forward and nothing else: no agent, no prompt, and
only a host key the owner already trusts. The one remote command this module knows is
``START_SCRIPT``, which starts the hub of a machine where none is running; it is sent only when
the owner presses Start on a gateway for which they saved the folder of that hub (H176).

A forward that was not used for a while must answer before a request is trusted to it: after the
computer slept, ssh can hold a dead connection open for most of a minute.

On Linux and macOS the local
end is a socket in a private folder, because the far hub takes whoever arrives there for a
local caller; Windows has no such socket, so there it is a loopback port.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import socket
import ssl
import tempfile
from collections.abc import AsyncIterable, Coroutine
from pathlib import Path
from typing import Any

import httpx

from agents.core.app_state import get_orch
from agents.core.environments import prepare_python_child_env
from agents.core.http_client import (
    PinnedTarget,
    PluginEgressError,
    PluginHTTPClient,
    _host_of,
    _record_egress,
    host_is_local,
)
from agents.core.hub_gateways import GatewayError
from agents.core.resilience import CircuitBreaker

logger = logging.getLogger("jarvis.gateways")

CONNECT_SECONDS = 10.0
SSH_START_SECONDS = 20.0
IDLE_SECONDS = 600.0
#: How soon an open link notices the emergency stop, whoever engaged it (page, chat, CLI).
STOP_CHECK_SECONDS = 0.5
#: A turn on the far hub can be silent this long before the wire is called dead.
REPLY_SECONDS = 900.0
#: A forward that carried nothing for this long is asked for a sign of life first, and gets
#: this long to give one before it is made again.
QUIET_SECONDS, ALIVE_SECONDS = 15.0, 4.0
#: How long the remote start command, and then the starting hub, may take.
COMMAND_SECONDS, BOOT_SECONDS = 30.0, 120.0

#: Two reads that every hub since the node mesh answers: one behind the admin guard, one
#: behind the user guard. Together they say whether the desktop would work there.
ADMIN_READ, USER_READ = "/api/admin/network/calls?limit=1", "/api/nodes"


def stopped() -> bool:
    """Whether this hub is stopped. A stop that cannot be read, or is not there, counts as one."""
    from agents.core.mcp.resilience import halted

    switch = getattr(get_orch(), "kill_switch", None)
    return switch is None or halted(switch, "gateways") is not None


def stop_refusal() -> GatewayError:
    return GatewayError("gateway_stopped", "This hub's emergency stop is on, so it contacts no "
                                           "gateway. Lift the stop on this hub first.", 409)


class _Stopped(PluginEgressError):
    """The emergency stop, as the refusal every other egress rule raises."""


class _GatewayClient(PluginHTTPClient):
    """The shared egress client, for an address the owner typed (``ssrf`` mode ``owner``)."""

    def _manifest_mode(self, url: str) -> str:
        return "owner"

    async def _prepare_target(self, method: str, url: str) -> PinnedTarget:
        if await asyncio.to_thread(stopped):   # before the name is even looked up
            reason = "egress blocked: emergency stop"
            _record_egress(self.plugin_name, _host_of(url), method, allowed=False, local=False,
                           reason=reason, url=url)
            raise _Stopped(reason)
        return await super()._prepare_target(method, url)

    async def admit_ssh(self, host: str, port: int) -> None:
        """What :meth:`_prepare_target` decides and records, for the machine ssh will contact."""
        url = f"ssh://{host}:{port}"
        try:
            await asyncio.to_thread(self._refuse_ssh, host, url)
        except PluginEgressError as exc:
            _record_egress(self.plugin_name, host, "SSH", allowed=False, local=False,
                           reason=str(exc), url=url)
            raise
        _record_egress(self.plugin_name, host, "SSH", allowed=True,
                       local=await asyncio.to_thread(host_is_local, host), url=url)

    def _refuse_ssh(self, host: str, url: str) -> None:
        from agents.core.security.ssrf import resolve_and_validate
        from agents.core.security.website_policy import website_refusal

        if stopped():
            raise _Stopped("egress blocked: emergency stop")
        if website := website_refusal(url):
            raise PluginEgressError(f"egress blocked: {website}")
        _ips, error = resolve_and_validate(host, mode="owner")
        if error:
            raise PluginEgressError(f"egress blocked: {error}")
        self._enforce_kernel("SSH", url, host)


class Link:
    def __init__(self, entry: dict[str, Any], token: str, headers: dict[str, str]) -> None:
        self.entry, self._token, self._headers = entry, token, headers
        self.revision = entry["revision"]
        self.loop = asyncio.get_running_loop()
        self.closed = asyncio.Event()
        self._opening = asyncio.Lock()
        self._active = 0
        self._idle: asyncio.TimerHandle | None = None
        self._watch: asyncio.Task | None = None
        self.why = GatewayError("gateway_closed", "That gateway was changed or closed.", 409)
        self._tunnel: _Tunnel | None = None
        self._client: _GatewayClient | None = None
        self._heard = self.loop.time()

    async def _ready(self) -> tuple[_GatewayClient, str]:
        async with self._opening:
            if self.closed.is_set():
                raise self.why
            ssh = self.entry.get("ssh")
            if self._tunnel and self._tunnel.alive() and not await self._still_there():
                logger.info("the ssh forward of a gateway stopped answering; making it again")
                await self._drop()
            if ssh and (self._tunnel is None or not self._tunnel.alive()):
                await self._drop()
                await self._new_client(None).admit_ssh(ssh["host"], ssh["port"])
                self._tunnel = await _Tunnel.open(ssh)
            if self._client is None:
                self._client = self._new_client(
                    self._tunnel.transport if self._tunnel and self._tunnel.path else None)
            return self._client, self._tunnel.base if self._tunnel else self.entry["url"]

    async def _still_there(self) -> bool:
        """Whether the forward carries traffic. Asked only after a quiet while, and only when no
        other request is using it: one that waits for a slow model must not be cut."""
        if self._client is None or self._active > 1 or self.loop.time() - self._heard < QUIET_SECONDS:
            return True
        with contextlib.suppress(TimeoutError, httpx.HTTPError, OSError):
            async with asyncio.timeout(ALIVE_SECONDS):
                async with self._client.stream("GET", self._tunnel.base + "/healthz",
                                               timeout=httpx.Timeout(ALIVE_SECONDS)):
                    self.heard()
                    return True
        return False

    def heard(self) -> None:
        self._heard = self.loop.time()

    def _new_client(self, transport_factory: Any) -> _GatewayClient:
        return _GatewayClient(
            f"gateway:{self.entry['id']}", transport_factory=transport_factory,
            # The owner decides when to give up on a gateway, not a breaker.
            circuit_breaker=CircuitBreaker(failure_threshold=2**31, key="gateway"))

    async def open(self, method: str, target: str, *, headers: dict[str, str] | None = None,
                   content: AsyncIterable[bytes] | None = None,
                   reply_seconds: float = REPLY_SECONDS) -> Reply:
        """Send one request; *target* is the path and query on the far hub."""
        self._hold()
        try:
            return Reply(self, *await self._unless_closed(
                self._send(method, target, headers or {}, content, reply_seconds)))
        except BaseException as exc:
            self._release()
            if isinstance(exc, (PluginEgressError, httpx.HTTPError, httpx.InvalidURL, OSError)):
                raise await self._why(exc) from None
            raise

    async def _why(self, exc: BaseException) -> GatewayError:
        """What went wrong, told apart for SSH: the connection, the far hub, or the SSH server."""
        failure = _failure(exc, self.entry["kind"])
        tunnel = self._tunnel
        if tunnel is None or failure.code != "gateway_unreachable" \
                or isinstance(exc, httpx.TimeoutException):
            return failure
        for _ in range(10):         # ssh says why a moment after it closes the forwarded end
            if not tunnel.alive():
                return GatewayError("ssh_lost", "The SSH connection ended. Try again.", 502)
            if found := tunnel.refused():
                return found
            await asyncio.sleep(0.02)
        return failure

    async def start_there(self) -> str:
        """Start the hub in the folder the owner saved, unless one answers already. Returns
        ``running`` or ``started``."""
        try:
            await _reach(self)
            return "running"
        except GatewayError as exc:
            if exc.code != "hub_not_running":
                raise
        self._hold()
        try:
            await self._unless_closed(self._command())
        finally:
            self._release()
        until = self.loop.time() + BOOT_SECONDS
        while True:
            try:
                await _reach(self)
                return "started"
            except GatewayError as exc:
                if exc.code != "hub_not_running" or self.closed.is_set():
                    raise
                if self.loop.time() > until:
                    raise GatewayError(
                        "start_silent", "It was started but does not answer. Look at "
                        f"{START_LOG.format(port=self.entry['ssh']['hub_port'])} on that machine.",
                        502) from None
            await asyncio.sleep(0.5)

    async def _command(self) -> None:
        ssh = self.entry["ssh"]
        await self._new_client(None).admit_ssh(ssh["host"], ssh["port"])
        await _run_start(ssh)

    async def _send(self, method: str, target: str, headers: dict[str, str],
                    content: AsyncIterable[bytes] | None,
                    reply_seconds: float) -> tuple[Any, httpx.Response]:
        client, base = await self._ready()
        sent = {**headers, **self._headers, "accept-encoding": "identity"}
        if self._token:
            sent["X-Admin-Token"] = self._token
        context = client.stream(
            method, base + target, headers=sent, content=content,
            timeout=httpx.Timeout(reply_seconds, connect=CONNECT_SECONDS, pool=CONNECT_SECONDS))
        return context, await context.__aenter__()

    async def _unless_closed(self, sending: Coroutine) -> Any:
        """The answer, or the reason the link was closed while it was still being asked for: a
        host that does not answer must not hold up the owner who removes it."""
        work = asyncio.ensure_future(sending)
        closed = asyncio.ensure_future(self.closed.wait())
        try:
            await asyncio.wait({work, closed}, return_when=asyncio.FIRST_COMPLETED)
            if self.closed.is_set():
                raise self.why
            return work.result()
        except BaseException:
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                context, _response = await work        # it had answered just before
                await context.__aexit__(None, None, None)
            raise
        finally:
            closed.cancel()

    # ── lifetime ─────────────────────────────────────────────────────
    def _hold(self) -> None:
        self._active += 1
        if self._watch is None and not self.closed.is_set():
            self._watch = self.loop.create_task(self._end_when_stopped())
        if self._idle:
            self._idle.cancel()
            self._idle = None

    def _release(self) -> None:
        self._active -= 1
        if not self._active and not self.closed.is_set():
            self._idle = self.loop.call_later(
                IDLE_SECONDS, lambda: self.loop.create_task(self._end_when_idle()))

    async def _end_when_idle(self) -> None:
        if not self._active:   # else it was taken up again between the timer and now
            await _end(self)

    async def _end_when_stopped(self) -> None:
        while True:   # each request asks for itself; this is for what is already open
            await asyncio.sleep(STOP_CHECK_SECONDS)
            if await asyncio.to_thread(stopped):
                break
        await _end(self, stop_refusal())

    async def _drop(self) -> None:
        client, self._client = self._client, None
        tunnel, self._tunnel = self._tunnel, None
        if client is not None:
            await client.close()
        if tunnel is not None:
            await tunnel.close()

    async def close(self, why: GatewayError | None = None) -> None:
        if why is not None and not self.closed.is_set():
            self.why = why
        self.closed.set()          # ends every reply, and whatever is still being opened
        if self._idle:
            self._idle.cancel()
        if self._watch and self._watch is not asyncio.current_task():
            self._watch.cancel()
        async with self._opening:
            await self._drop()

    def abandon(self) -> None:
        """Its event loop is gone (a stopped hub in the same process): only end the tunnel."""
        if self._tunnel is not None:
            self._tunnel.kill()


class Reply:
    """An open answer from the far hub; ``close`` is safe to call twice."""

    def __init__(self, link: Link, context: Any, response: httpx.Response) -> None:
        self._link, self._context = link, context
        self.status, self.headers = response.status_code, response.headers
        self._response = response
        link.heard()

    async def body(self):
        """The bytes as they arrive; ends at once when the link is closed under it."""
        chunks = self._response.aiter_raw().__aiter__()
        closed = asyncio.ensure_future(self._link.closed.wait())
        chunk = None
        try:
            while True:
                chunk = asyncio.ensure_future(anext(chunks, None))
                await asyncio.wait({chunk, closed}, return_when=asyncio.FIRST_COMPLETED)
                if self._link.closed.is_set() or (data := chunk.result()) is None:
                    return
                self._link.heard()
                yield data
        finally:
            for task in (chunk, closed):
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task

    async def read(self, limit: int) -> bytes:
        data = b""
        async for chunk in self.body():
            data += chunk
            if len(data) > limit:
                break
        return data[:limit]

    async def close(self) -> None:
        context, self._context = self._context, None
        if context is None:
            return
        self._link._release()
        with contextlib.suppress(Exception):   # the far side may already have hung up
            await context.__aexit__(None, None, None)


def _failure(exc: BaseException, kind: str) -> GatewayError:
    if isinstance(exc, _Stopped):
        return stop_refusal()
    text, cause = str(exc), exc
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return GatewayError(
                "certificate_refused",
                "Its certificate is not trusted by this computer, so nothing was sent.", 502)
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, PluginEgressError):
        if "DNS" in text:
            return GatewayError("ssh_unreachable" if kind == "ssh" else "gateway_unreachable",
                                "That name does not resolve.", 502)
        if "blocked by kernel" in text:
            return GatewayError("gateway_blocked", "This hub's safety controls stopped the "
                                                   "connection.", 502)
        return GatewayError("gateway_blocked", "This hub's network rules refuse that address.", 502)
    if isinstance(exc, httpx.TimeoutException):
        return GatewayError("gateway_unreachable", "It did not answer in time.", 502)
    return GatewayError("gateway_unreachable", "Nothing answered at that address.", 502)


# ── the SSH forward ──────────────────────────────────────────────────

class _Tunnel:
    def __init__(self, proc: Any, folder: Path, path: str, base: str) -> None:
        self._proc, self._folder, self.path, self.base = proc, folder, path, base
        self._errors = b""
        self._refusal: tuple[float, GatewayError | None] = 0.0, None
        self._drain: asyncio.Task | None = None

    def transport(self, _target: Any) -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(uds=self.path)

    def alive(self) -> bool:
        return self._proc.returncode is None

    def refused(self) -> GatewayError | None:
        """Why the far machine would not connect the forward, from what ssh said just now."""
        said = self._errors.decode("utf-8", "replace")
        now = asyncio.get_running_loop().time()
        if (at := said.rfind("open failed:")) >= 0:
            self._errors = b""         # it explains the requests of this moment, not later ones
            self._refusal = now, GatewayError(*(
                ("ssh_no_forward", "That SSH server does not allow port forwarding. Set "
                 "AllowTcpForwarding to local or yes on it.") if "prohibited" in said[at:] else
                ("hub_not_running", "The machine answers, but no hub listens on that port there. "
                 "Start it.")), 502)
        when, refusal = self._refusal
        return refusal if refusal and now - when < 1 else None

    @classmethod
    async def open(cls, target: dict[str, Any]) -> _Tunnel:
        program, key = _program(target)
        folder = Path(tempfile.mkdtemp(prefix="nerva-gw-"))   # 0700
        proc = None
        try:
            if os.name == "nt":
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    port = probe.getsockname()[1]
                path, listen, base = "", f"127.0.0.1:{port}", f"http://127.0.0.1:{port}"
            else:
                path = listen = str(folder / "hub")
                base = f"http://127.0.0.1:{target['hub_port']}"
            proc = await asyncio.create_subprocess_exec(
                *_ssh_argv(program, target, folder, listen, key),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                env=prepare_python_child_env(dict(os.environ)))
            tunnel = cls(proc, folder, path, base)
            tunnel._drain = asyncio.create_task(tunnel._keep_errors())
            await tunnel._wait_listening()
            return tunnel
        except BaseException as exc:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(exc, OSError):
                raise GatewayError("ssh_failed", "The ssh program could not start.", 502) from None
            raise

    async def _keep_errors(self) -> None:
        while chunk := await self._proc.stderr.read(4096):
            self._errors = (self._errors + chunk)[-8192:]

    async def _wait_listening(self) -> None:
        deadline = asyncio.get_running_loop().time() + SSH_START_SECONDS
        while self.alive():
            if await self._listening():
                return
            if asyncio.get_running_loop().time() > deadline:
                raise GatewayError("ssh_unreachable", "The SSH host did not answer in time.", 502)
            await asyncio.sleep(0.05)
        if self._drain:
            await self._drain
        raise _ssh_failure(self._errors.decode("utf-8", "replace"))

    async def _listening(self) -> bool:
        if self.path:
            return os.path.exists(self.path)
        try:
            _r, writer = await asyncio.open_connection("127.0.0.1", int(self.base.rsplit(":", 1)[1]))
        except OSError:
            return False
        writer.close()
        return True

    def kill(self) -> None:
        with contextlib.suppress(ProcessLookupError, OSError, RuntimeError):
            self._proc.kill()
        shutil.rmtree(self._folder, ignore_errors=True)

    async def close(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()
        try:
            await asyncio.wait_for(self._proc.wait(), 5)
        except TimeoutError:
            self.kill()
            await self._proc.wait()
        if self._drain:
            await self._drain
        shutil.rmtree(self._folder, ignore_errors=True)


def _program(target: dict[str, Any]) -> tuple[str, Path | str]:
    program = shutil.which("ssh")
    if program is None:
        raise GatewayError("ssh_missing", "The ssh program is not installed on this hub.", 502)
    key = target["identity_file"] and Path(target["identity_file"]).expanduser()
    if key and not key.is_file():
        raise GatewayError("ssh_key_missing", "The key file is not there.", 502)
    return program, key


def _ssh_options(target: dict[str, Any], folder: Path, key: Path | str) -> list[str]:
    """Options come from here only (``-F`` an empty file): the user's ssh config could add a
    ProxyCommand, another user or more forwards."""
    known = Path("~/.ssh/known_hosts").expanduser()
    if target["host_key"]:
        known = folder / "known_hosts"
        host = target["host"] if target["port"] == 22 else f"[{target['host']}]:{target['port']}"
        known.write_text(f"{host} {target['host_key']}\n", encoding="ascii", newline="\n")
    options = {
        "BatchMode": "yes", "StrictHostKeyChecking": "yes", "UserKnownHostsFile": f'"{known}"',
        "GlobalKnownHostsFile": os.devnull, "UpdateHostKeys": "no", "NumberOfPasswordPrompts": "0",
        "IdentitiesOnly": "yes", "IdentityAgent": "none", "ForwardAgent": "no", "ForwardX11": "no",
        "PermitLocalCommand": "no", "ControlMaster": "no", "ControlPath": "none",
        "ProxyCommand": "none", "Tunnel": "no", "GatewayPorts": "no",
        "ExitOnForwardFailure": "yes", "StreamLocalBindMask": "0177",
        "ConnectTimeout": str(int(CONNECT_SECONDS)), "ServerAliveInterval": "15",
        "ServerAliveCountMax": "3",
    }
    argv = []
    for name, value in options.items():
        argv += ["-o", f"{name}={value}"]
    if key:
        argv += ["-i", str(key)]
    return [*argv, "-p", str(target["port"]), "-l", target["user"]]


def _ssh_argv(program: str, target: dict[str, Any], folder: Path, listen: str,
              key: Path | str) -> list[str]:
    return [program, "-F", os.devnull, "-N", "-T", *_ssh_options(target, folder, key),
            "-L", f"{listen}:127.0.0.1:{target['hub_port']}", target["host"]]


#: Where the started hub writes, on the far machine, as the owner would type it there.
START_LOG = "~/.local/state/nerva/hub-{port}.log"
#: Sent on standard input to ``sh -s -- <folder> <port> <profile>``; the three words are data to it.
#: It starts the checkout's own ``serve.py`` with the checkout's own Python, detached, or says why not.
START_SCRIPT = """\
dir=$1 port=$2 profile=$3
case $dir in "~/"*) dir=$HOME/${dir#"~/"} ;; esac
cd -- "$dir" 2>/dev/null || { echo nerva:no_folder; exit 0; }
[ -f serve.py ] && [ -f agents/__init__.py ] || { echo nerva:not_nerva; exit 0; }
python=$PWD/.venv/bin/python
[ -x "$python" ] || { echo nerva:no_python; exit 0; }
log=$HOME/.local/state/nerva/hub-$port.log
(umask 077; mkdir -p "$HOME/.local/state/nerva" && : >>"$log") || { echo nerva:no_log; exit 0; }
JARVIS_PORT=$port NERVA_PORT=$port; export JARVIS_PORT NERVA_PORT
if [ -n "$profile" ]; then set -- "$python" -s scripts/nerva.py profile start "$profile" --port "$port"
else set -- "$python" -s serve.py; fi
if command -v setsid >/dev/null 2>&1; then set -- setsid "$@"; fi
nohup "$@" </dev/null >>"$log" 2>&1 &
echo nerva:started
"""
_START_REFUSED = {
    "no_folder": "That folder is not on that machine.",
    "not_nerva": "That folder does not hold a Nerva installation.",
    "no_python": "Nerva is not installed in that folder yet: it has no .venv. Run its installer there.",
    "no_log": "Nerva could not make its log folder in the home folder of that SSH user.",
}


async def _some(stream: asyncio.StreamReader, limit: int = 65536) -> bytes:
    """All of a short output. One that is longer is not what this module asked for."""
    try:
        await stream.readexactly(limit)
    except asyncio.IncompleteReadError as end:
        return end.partial
    raise GatewayError("start_refused", "That machine could not run the start command.", 502)


async def _run_start(target: dict[str, Any]) -> None:
    program, key = _program(target)
    folder = Path(tempfile.mkdtemp(prefix="nerva-gw-"))   # 0700
    remote = shlex.join(["sh", "-s", "--", target["hub_dir"], str(target["hub_port"]), target["profile"]])
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            program, "-F", os.devnull, "-T", "-o", "ClearAllForwardings=yes",
            *_ssh_options(target, folder, key), target["host"], remote,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=prepare_python_child_env(dict(os.environ)))
        async with asyncio.timeout(COMMAND_SECONDS):
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):   # ssh says why itself
                proc.stdin.write(START_SCRIPT.encode())
                await proc.stdin.drain()
                proc.stdin.close()
            out, said = await asyncio.gather(_some(proc.stdout), _some(proc.stderr))
            await proc.wait()
    except TimeoutError:
        raise GatewayError("ssh_unreachable", "The SSH host did not answer in time.", 502) from None
    except OSError:
        raise GatewayError("ssh_failed", "The ssh program could not start.", 502) from None
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        shutil.rmtree(folder, ignore_errors=True)
    if proc.returncode == 255:
        raise _ssh_failure(said.decode("utf-8", "replace"))
    # A login shell may print its own lines around ours.
    word = next((line[6:] for line in reversed(out.decode("utf-8", "replace").splitlines())
                 if line.startswith("nerva:")), "")
    if word != "started":
        raise GatewayError("start_refused", _START_REFUSED.get(
            word, "That machine could not run the start command."), 502)


def _ssh_failure(said: str) -> GatewayError:
    """OpenSSH's own words, as one of a few sentences; its raw text stays out of the answer."""
    if "HOST IDENTIFICATION HAS CHANGED" in said:
        return GatewayError("ssh_host_key_changed", "That machine shows another host key than the one "
                            "trusted here. It was set up again, or something stands in between. Check "
                            "the key on the machine itself before you replace it.", 502)
    if "Host key verification failed" in said:
        return GatewayError("ssh_host_key", "This computer does not trust that host key. Check the "
                            "key on the other machine and paste it into the gateway.", 502)
    if "Permission denied" in said or "Too many authentication failures" in said:
        return GatewayError("ssh_refused", "The SSH host refused the key.", 502)
    if any(word in said for word in ("Could not resolve", "timed out", "refused", "No route",
                                     "unreachable", "Connection closed", "Connection reset")):
        return GatewayError("ssh_unreachable", "The SSH host could not be reached.", 502)
    logger.warning("the ssh forward of a gateway ended while it was starting")
    return GatewayError("ssh_failed", "The SSH connection could not be made.", 502)


# ── live links: one per gateway, and one for each test in progress ───

_links: dict[str, Link] = {}
_tests: set[Link] = set()


async def link_for(registry: Any, gid: str) -> Link:
    """The live link of a tested gateway, opened with its present address and access key."""
    from agents.core.hub_gateways import require_passed

    while True:
        entry = await asyncio.to_thread(registry.get, gid)
        require_passed(entry)
        live = _links.get(gid)
        if live is not None and live.loop is asyncio.get_running_loop() \
                and live.revision == entry["revision"] and not live.closed.is_set():
            return live
        connection = await asyncio.to_thread(registry.connection, gid)
        if live is not None and _links.get(gid) is live:
            await _end(live)
        # The turn round the loop re-reads the entry: an edit that finished meanwhile must
        # not find its old address and key put back in use.
        _links.setdefault(gid, Link(*connection))


async def close(gid: str) -> None:
    """End everything that is open to a gateway, a test in progress included."""
    await asyncio.gather(*(_end(link) for link in [*_links.values(), *_tests]
                           if link.entry["id"] == gid))


async def close_all() -> None:
    await asyncio.gather(*(_end(link) for link in [*_links.values(), *_tests]))


async def _end(link: Link, why: GatewayError | None = None) -> None:
    if _links.get(link.entry["id"]) is link:
        del _links[link.entry["id"]]
    _tests.discard(link)
    if link.loop is asyncio.get_running_loop():
        await link.close(why)
    else:
        link.abandon()


# ── the two-step test ────────────────────────────────────────────────

CUT_SHORT = ("gateway_stopped", "gateway_closed")


@contextlib.asynccontextmanager
async def once(entry: dict[str, Any], token: str, headers: dict[str, str]):
    """A link of its own for one errand of the owner; it leaves nothing connected."""
    link = Link(entry, token, headers)
    _tests.add(link)
    try:
        yield link
    except GatewayError:
        if link.closed.is_set():
            raise link.why from None
        raise
    finally:
        await _end(link)


async def probe(entry: dict[str, Any], token: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    """Reach the hub, then sign in to it; each step says what it found. Uses its own link and
    closes it, so a test leaves nothing connected. A test that this hub cut short (an emergency
    stop, an edit) says nothing about the gateway, so it raises instead."""
    link = Link(entry, token, headers)
    _tests.add(link)
    legs: list[dict[str, Any]] = []
    try:
        for name, check in (("reach", _reach), ("sign_in", _sign_in)):
            try:
                legs.append({"name": name, "ok": True, "code": "ok", "message": await check(link)})
            except GatewayError as exc:
                if link.closed.is_set():
                    raise link.why from None
                if exc.code == "gateway_stopped":
                    raise
                legs.append({"name": name, "ok": False, "code": exc.code, "message": exc.message})
                break
    finally:
        await _end(link)
    if len(legs) == 1:
        legs.append({"name": "sign_in", "ok": False, "code": "not_tried",
                     "message": "Not tried: the hub was not reached."})
    return legs


async def _reach(link: Link) -> str:
    reply = await link.open("GET", "/healthz", reply_seconds=CONNECT_SECONDS)
    try:
        if 300 <= reply.status < 400:
            raise GatewayError("gateway_redirects", "It answers with a redirect. Enter the address "
                                                    "it redirects to.")
        try:
            answer = json.loads(await reply.read(65536)) if reply.status == 200 else None
        except (ValueError, httpx.HTTPError):
            answer = None
        if not isinstance(answer, dict) or answer.get("status") != "ok":
            raise GatewayError("not_a_hub", "Something answers there, but it is not a Nerva hub.")
        return "The hub answers."
    finally:
        await reply.close()


async def _sign_in(link: Link) -> str:
    for target in (ADMIN_READ, USER_READ):
        reply = await link.open("GET", target, reply_seconds=30.0)
        await reply.close()
        if reply.status == 200:
            continue
        if reply.status == 401:
            raise GatewayError("access_refused", "The hub refuses the access key. Enter its "
                                                 "administrator token.")
        if reply.status == 403:
            raise GatewayError("access_off", "That hub does not admit other machines yet. Set "
                               "JARVIS_ADMIN_TOKEN and JARVIS_USER_TOKEN on it, then restart it.")
        if reply.status == 400:
            raise GatewayError("host_refused", "The hub does not answer to this name. Add the name "
                                               "to JARVIS_ALLOWED_HOSTS on that hub.")
        raise GatewayError("not_a_hub", f"The hub answered {reply.status} when signing in. It may "
                                        "need an update.")
    return "The hub accepts you as its owner."
