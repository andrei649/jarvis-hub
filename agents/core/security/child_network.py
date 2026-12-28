"""H645: the owner's outbound restrictions, for the programs the hub starts.

The hub checks its own requests one by one (``http_client``). A program it starts has the
machine's network and asks nobody: a command, a script on this machine, an owner hook, a
local MCP server, the tests of a repository it pulled. While the owner restricts where Nerva
may go, such a program is **held**: it starts in a network of its own whose only way out is this
gate, and the gate applies the restrictions to every connection, so a redirect or a download it
starts is a new question too. ``docs/EGRESS_INVARIANTS.md`` names the programs that are not held.

**What restricts.** The owner's refused websites (``security.website_blocklist``, its shared
files and ``JARVIS_WEB_BLOCKED_DOMAINS``) and, for these programs only, a list of the hosts
they may reach (``security.child_network_hosts``; empty means every host the refused websites
leave). With neither set nothing here runs and a program starts exactly as before. A list
that cannot be read refuses every address.

**How a program is held** (Linux). ``child_network_launch`` puts it into a new network
namespace and hands the hub a listener opened inside it. The proxy variables point there, so
programs that honour them work as usual; one that ignores them has no route and no DNS. The
gate opens the connection itself, to the address it resolved and checked.

**Where a program cannot be held** it is not started (``child_network_not_held``): macOS and
Windows, a Linux that refuses unprivileged user namespaces, a command for another machine over
SSH, and a program the hub itself must connect to (the Hermes worker). The owner can name the
program in ``security.child_network_open``; it then starts with the machine's own network and
none of this applies to it.

**A website refused by name, asked for by its address.** An address says nothing about the
website behind it. So while names are refused, a held program may not ask for an internet address
by number, and may not reach an address that a refused name has now, under any name. An entry of
``child_network_hosts`` that names the host itself is the owner's word that it is meant.

**What the gate cannot see.** Inside an encrypted connection only the server name of its first
message, in a plain tunnel only the first HTTP request, and of any other protocol nothing. It does
not know the addresses of a refused site's other subdomains, nor of a pattern, nor those the
machine's resolver does not tell. And a program may ask another that is not held, such as the
Docker daemon or, under WSL, a program of Windows, or change a file that is run later. A list of the only hosts closes the middle one.

**A program with a list of its own** (:class:`Reach`, H421) is held always: whatever the owner restricts for
all programs holds for it too, and its own list is not lifted by ``security.child_network_open``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ipaddress
import logging
import os
import re
import socket
import subprocess  # nosec B404 - one fixed argv, below
import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from agents.core import host_programs, outbound, settings_db
from agents.core.env_config import env_int

from . import website_policy

logger = logging.getLogger("jarvis.security.child_network")

HOSTS_SETTING = "security.child_network_hosts"
OPEN_SETTING = "security.child_network_open"
#: The reason a program that cannot be held is refused with.
NOT_HELD = "child_network_not_held"
#: The gate's reason for a host that is not on the owner's list for these programs.
NOT_LISTED = "host_not_in_child_network_hosts"
#: An internet address asked for by number while the owner refuses websites by name.
NO_NAME = "address_without_name"
#: An address that a website refused by name has too.
SHARED = "address_of_refused_website"
#: A host that is not on the list of this one program, and a name of that list that leads home.
NOT_ITS_OWN = "host_not_on_this_programs_list"
LEADS_HOME = "name_leads_into_the_home_network"
#: The port the hub itself answers on, whatever name of this computer was used for it.
HUBS_PORT = "nervas_own_port"
#: The addresses of the refused names are still being asked for, for the first time.
NOT_YET = "refused_websites_not_looked_up_yet"
#: Egress rows of a program's connections are named after it: ``child:terminal:local-host``.
LEDGER_PREFIX = "child:"

MAX_HOSTS = 256
#: Free by construction: the listener is the first thing in a new network.
_PORT = 8118
_ADDRESS = f"http://127.0.0.1:{_PORT}"
_LAUNCHER = Path(__file__).with_name("child_network_launch.py")
_START_TIMEOUT = 15.0
_HEAD_TIMEOUT = 15.0
_DIAL_TIMEOUT = 10.0
_HEAD_LIMIT = 64 * 1024
_CHUNK = 64 * 1024
_MAX_CONNECTIONS = 128
_MAX_REPORTED = 20
#: How many refused names have their addresses looked up and how many at once, for how long a
#: connection waits for that, and after how long a name is asked for again: one that was answered,
#: and one that was not.
_MAX_LOOKED_UP = 256
_LOOKUPS_AT_ONCE = 64
_LOOKUP_SECONDS = 5.0
_LOOKUP_KEPT = 60.0
_LOOKUP_RETRY = 10.0
_NAME = re.compile(r"[\w.:@/-]{1,128}\Z")


class ChildNetworkRefused(OSError):
    """The program was not started: it could not be held to the owner's restrictions.

    An ``OSError`` so that a caller that knows nothing of it reports a failed start."""

    def __init__(self, label: str, why: str) -> None:
        self.reason = NOT_HELD
        self.label = label
        self.detail = (f"You restrict where Nerva may connect, and {why}. To let it run with this "
                       f"limit lifted for it alone, add {label} to {OPEN_SETTING}.")
        super().__init__(self.detail)


class Reach:
    """The only hosts one program may reach (H421): a host with everything below it, a pattern (``*.example.com``), or a
    host with one port. A name reaches the internet only; what is at home, the entry has to name itself, and for a loopback
    address of this computer the port too. The hub's own port no entry opens. Raises ``ValueError`` for what is no host."""

    def __init__(self, entries: Iterable[str]) -> None:
        self._rules = tuple(self._read(entry) for entry in entries)

    @staticmethod
    def _read(entry: str) -> tuple[str, int]:
        rule = website_policy._rule(entry)
        rest = entry.strip().split("://", 1)[-1].split("/", 1)[0]
        tail = rest.rpartition("]")[2] if rest.startswith("[") else rest if rest.count(":") == 1 else ""
        return rule, int(tail.rpartition(":")[2]) if ":" in tail else 0

    def _entries(self, host: str, port: int) -> list[tuple[str, int]]:
        name = website_policy._host(f"[{host}]" if ":" in host else host)
        return [(rule, only) for rule, only in self._rules if name and only in (0, port) and website_policy._matches(name, rule)]

    def names(self, host: str, port: int) -> bool:
        """An entry says this very host, not a pattern or the domain it is in."""
        name = website_policy._host(f"[{host}]" if ":" in host else host)
        return any(rule == name for rule, _only in self._entries(host, port))

    def refusal(self, host: str, port: int, addresses: Iterable[str] = ()) -> str | None:
        """Why the program may not reach *host* at *port*, there being at *addresses*, or None."""
        from .ssrf import BLOCKED_HOSTS, is_private_ip

        entries = self._entries(host, port)
        if not entries:
            return NOT_ITS_OWN
        for address in map(_reached, addresses):
            if port == env_int("JARVIS_PORT", 8080) and _own(address):
                return HUBS_PORT
            if ipaddress.ip_address(address).is_loopback:
                if not self.names(host, port) or not any(only for _rule, only in entries):
                    return LEADS_HOME
            elif address in BLOCKED_HOSTS or is_private_ip(address) and not self.names(host, port):
                return LEADS_HOME
        return None


# ── the owner's restrictions ─────────────────────────────────────────────────


def _setting(name: str) -> list[str]:
    """One of the two lists; raises when it cannot be read or is not a list of text."""
    category, _, key = name.partition(".")
    if not settings_db.DB_PATH.exists():
        return []  # a fresh profile; website_policy refuses for a store that disappeared
    found, value = settings_db.read_setting(category, key, readonly=True)
    problem = setting_problem(key, value) if found else None
    if problem:
        raise ValueError(problem)
    return [item.strip() for item in value if item.strip()] if found else []


def setting_problem(key: str, value: object) -> str | None:
    """Why the settings store must refuse *value*, or None."""
    if not isinstance(value, list) or len(value) > MAX_HOSTS or not all(isinstance(v, str) for v in value):
        return f"expected a list of at most {MAX_HOSTS} entries"
    for item in value:
        if not item.strip():
            continue
        if key == OPEN_SETTING.partition(".")[2]:
            if not _NAME.match(item.strip()):
                return "a program is named as the refusal names it, for example terminal:local-host or mcp:weather"
            continue
        try:
            website_policy._rule(item)
        except website_policy.WebsitePolicyError:
            return "expected host names, for example api.example.com or *.example.com"
    return None


def restricted() -> bool:
    """The owner restricts where Nerva may go. Unreadable is yes."""
    try:
        return website_policy.refuses_any() or bool(_setting(HOSTS_SETTING))
    except Exception as exc:
        logger.warning("the network list for programs could not be read (type=%s)", type(exc).__name__)
        return True


def is_open(label: str) -> bool:
    """The owner lets this program start with the machine's own network. Unreadable is no."""
    try:
        return label in _setting(OPEN_SETTING)
    except Exception:
        return False


def must_hold(label: str) -> bool:
    return restricted() and not is_open(label)


def destination_refusal(host: str) -> str | None:
    """Why a held program may not reach *host* (a name or an address), or None."""
    shown = f"[{host}]" if ":" in host else host
    reason = website_policy.website_refusal(shown)
    if reason is not None:
        return reason
    try:
        allowed = [website_policy._rule(item) for item in _setting(HOSTS_SETTING)]
    except Exception:
        return "website_policy_unavailable"
    name = website_policy._host(shown)
    if allowed and not (name and any(website_policy._matches(name, rule) for rule in allowed)):
        return NOT_LISTED
    return None


def _named(host: str) -> bool:
    """The owner's list of the only hosts names *host* itself, not through a pattern."""
    try:
        allowed = [website_policy._rule(item) for item in _setting(HOSTS_SETTING)]
    except Exception:
        return False
    name = website_policy._host(f"[{host}]" if ":" in host else host)
    return any(website_policy._matches(name, rule) for rule in allowed if not set(rule) & set("*?["))


def refuse_unless_open(label: str, why: str) -> None:
    """For a program that cannot be held at all: raises unless nothing restricts it or it is named."""
    if must_hold(label):
        raise ChildNetworkRefused(label, why)


def refuse_elsewhere(label: str) -> None:
    """For a command another machine runs."""
    refuse_unless_open(label, "this command runs on another machine, where that cannot be applied")


def refusal_message(host: str, reason: str) -> str:
    if reason == NOT_LISTED:
        why = f"it is not one of the hosts the owner lets programs reach ({HOSTS_SETTING})"
    elif reason == "website_blocked":
        why = "it is one of the owner's refused websites"
    elif reason == NO_NAME:
        why = ("the owner refuses websites by name, and an address does not say which website it is. "
               f"Ask by name, or let the owner list the address in {HOSTS_SETTING}")
    elif reason == SHARED:
        why = ("a website the owner refused has the same address. If it is another one, the owner can "
               f"list it in {HOSTS_SETTING}, together with every other host programs need: that list then "
               "holds all they may reach")
    elif reason == NOT_YET:
        why = ("the addresses of the websites the owner refused are still being looked up, so it is not "
               "known yet whether this is one of them. Try again in a moment")
    elif reason == NOT_ITS_OWN:
        why = "it is not one of the hosts the owner lets this program reach"
    elif reason == LEADS_HOME:
        why = ("that name leads to this computer or the home network, and the owner's list for this program does not "
               "say that it may go there")
    elif reason == HUBS_PORT:
        why = "that is Nerva's own port on this computer, which no outside agent may reach"
    else:
        why = "the owner's list of refused websites cannot be read"
    return f"Nerva refused the connection to {host}: {why}."


# ── one held program ─────────────────────────────────────────────────────────


class ChildNetwork:
    """The gate of one program. It opens with the program and closes itself when that ends."""

    def __init__(self, label: str, forward: Iterable[int] = (), reach: Reach | None = None) -> None:
        self.label = label
        self._reach = reach
        #: ``host (reason)`` of what was refused, for the program's own result. Bounded.
        self.refused: list[str] = []
        self._forward = frozenset(forward)
        self._servers: list[asyncio.Server] = []
        self._tasks: set[asyncio.Task] = set()
        self._pidfd = -1

    def report(self) -> dict:
        """What the caller adds to the program's result: nothing when nothing was refused."""
        return {"network_refused": list(self.refused)} if self.refused else {}

    async def _open(self, listeners: Sequence[tuple[int, socket.socket]], pidfd: int) -> None:
        for port, listener in listeners:
            handler = self._serve if port == _PORT else (
                lambda reader, writer, port=port: self._tracked(self._to_hub(reader, writer, port)))
            self._servers.append(await asyncio.start_server(handler, sock=listener, limit=_HEAD_LIMIT))
        self._pidfd = pidfd
        asyncio.get_running_loop().add_reader(pidfd, self._close)

    def _close(self) -> None:
        if self._pidfd >= 0:
            asyncio.get_running_loop().remove_reader(self._pidfd)
            os.close(self._pidfd)
            self._pidfd = -1
        for server in self._servers:
            server.close()
        self._servers = []
        for task in list(self._tasks):
            task.cancel()

    async def _tracked(self, work) -> None:
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            await work
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            logger.debug("a held program's connection ended early")
        finally:
            self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with _closing(writer):
            if len(self._tasks) >= _MAX_CONNECTIONS:
                await _reply(writer, 503, "busy", "Too many connections at once.")
                return
            await self._tracked(self._answer(reader, writer))

    async def _to_hub(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int) -> None:
        """The hub's own address for this program (the credential gateway), at the same port."""
        async with _closing(writer):
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)
            async with _closing(up_writer):
                await _splice(reader, up_writer, up_reader, writer)

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT)
        try:
            method, host, port, first = _parse_head(head)
        except ValueError:
            await _reply(writer, 400, "invalid_request", "This address takes proxy requests only.")
            return
        addresses, reason = await self._checked(method, host, port)
        if reason is not None:
            await self._refuse(writer, method, host, port, reason)
            return
        from . import program_door

        try:
            if not addresses and not outbound.takes_unknown(host, port, "https" if method == "CONNECT" else "http"):
                upstream = None
            else:
                upstream = await program_door.connect(method, host, port, first, addresses)
        except program_door.ProxyRefused as exc:
            await _reply(writer, 502, "proxy_refused", f"No connection to {host}: {exc}.")
            return
        if upstream is None:
            await _reply(writer, 502, "unreachable", f"No connection to {host}:{port}.")
            return
        up_reader, up_writer, first = upstream
        async with _closing(up_writer):
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                first = self._first_bytes(reader, port)
            await _splice(reader, up_writer, up_reader, writer, first=first)

    async def _checked(self, method: str, host: str, port: int) -> tuple[list[str], str | None]:
        """Where to connect to, or why not: the name asked for, then every address behind it."""
        if host == "127.0.0.1" and port in self._forward:
            return [host], None
        reason = await self._name_refusal(host, port)
        if reason is not None:
            return [], reason
        addresses: list[str] = []
        with contextlib.suppress(OSError, UnicodeError):
            found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(_reached(entry[4][0]) for entry in found))
        for address in addresses:
            # A refused address stays refused behind another name. The hosts list is about the
            # name that was asked for, so it is not asked again here.
            blocked = await asyncio.to_thread(
                website_policy.website_refusal, f"[{address}]" if ":" in address else address)
            if blocked is not None:
                return [], blocked
        reason = self._reach.refusal(host, port, addresses) if self._reach is not None else None
        if reason is None:
            reason = await self._refused_by_name(host, port, addresses)
        if reason is not None:
            return [], reason
        self._record(method, host, port, addresses)
        return addresses, None

    async def _name_refusal(self, host: str, port: int) -> str | None:
        """Why the program may not ask for *host* at all: what the owner restricts for every program, then its own list."""
        reason = await asyncio.to_thread(destination_refusal, host)
        return reason if reason is not None or self._reach is None else self._reach.refusal(host, port)

    async def _refused_by_name(self, host: str, port: int, addresses: list[str]) -> str | None:
        """Why *addresses* may belong to a website the owner refused by its name, or None."""
        from .ssrf import is_private_ip

        if not addresses or self._reach is not None and self._reach.names(host, port) or await asyncio.to_thread(_named, host):
            return None
        try:
            names = await asyncio.to_thread(website_policy.refused_names)
        except Exception:
            return "website_policy_unavailable"
        if not names:
            return None
        if _is_number(host) and not all(is_private_ip(address) for address in addresses):
            return NO_NAME
        refused, complete = await _lookups.addresses(names)
        if refused & set(addresses):
            return SHARED
        return None if complete else NOT_YET

    async def _first_bytes(self, reader: asyncio.StreamReader, port: int) -> bytes:
        """What the program says first in a tunnel, once the name in it has been checked too."""
        first = await _opening(reader)
        for name in _names_in(first):
            if not website_policy._host(f"[{name}]" if ":" in name else name):
                raise ValueError("a name that is no host name: a server may read it as a refused one")
            reason = await self._name_refusal(name, port)
            if reason is not None:
                self._note("CONNECT", name, port, reason)
                raise ValueError("refused name")
        return first

    async def _refuse(self, writer: asyncio.StreamWriter, method: str, host: str, port: int,
                      reason: str) -> None:
        self._note(method, host, port, reason)
        await _reply(writer, 403, reason, refusal_message(host, reason))

    def _note(self, method: str, host: str, port: int, reason: str) -> None:
        line = f"{host} ({reason})"
        if line not in self.refused and len(self.refused) < _MAX_REPORTED:
            self.refused.append(line)
        self._record(method, host, port, [], reason)

    def _record(self, method: str, host: str, port: int, addresses: list[str], reason: str = "") -> None:
        from agents.core.http_client import _record_egress

        from .ssrf import is_private_ip

        shown = f"[{host}]" if ":" in host else host
        _record_egress(LEDGER_PREFIX + self.label, host[:253], method, allowed=not reason, reason=reason,
                       local=bool(addresses) and all(is_private_ip(address) for address in addresses),
                       url=f"http://{shown}:{port}")


# ── starting it ──────────────────────────────────────────────────────────────


def _holdable(label: str) -> None:
    if not sys.platform.startswith("linux") or not hasattr(os, "unshare"):
        raise ChildNetworkRefused(label, "on this system a program cannot be held to that")


def _launch(ports: list[int], channel: socket.socket, argv: Sequence[str]) -> list[str]:
    return [sys.executable, "-I", "-S", str(_LAUNCHER), str(channel.fileno()),
            ",".join(str(port) for port in ports), *argv]


def popen(label: str, argv: Sequence[str], *, env: Mapping[str, str] | None = None,
          **kwargs: Any) -> tuple[subprocess.Popen, ChildNetwork | None]:
    """:func:`start` for a caller outside an event loop: a ``subprocess.Popen`` and its gate."""
    hold = must_hold(label)
    if hold:
        _holdable(label)
    argv, env = host_programs.ready(argv, env, cwd=kwargs.get("cwd"), held=hold)
    if not hold:
        return subprocess.Popen(argv, env=_way_out(env, label), **kwargs), None  # nosec B603 - the caller's argv, no shell
    ours, theirs = socket.socketpair()
    with ours:
        ours.settimeout(_START_TIMEOUT)
        with theirs:
            process = subprocess.Popen(  # nosec B603 - the launcher and the caller's argv, no shell
                _launch([_PORT], theirs, argv), env=_proxy_env(os.environ if env is None else env),
                pass_fds=(theirs.fileno(),), **kwargs)
        network = ChildNetwork(label)
        try:
            _hand_over(ours, process.pid, network, [_PORT])
        except BaseException:
            process.kill()
            process.communicate()
            raise
        return process, network


def popen_own(label: str, argv: Sequence[str], **kwargs: Any) -> subprocess.Popen:
    """For a fixed command of the hub's own in a folder that programs write to (``git`` in a project):
    held where this machine can hold it, because what is in the folder can make it run something.
    Where it cannot, it starts as before, and only the caller's own precautions stand (for ``git``,
    the check of the repository's config)."""
    if restricted() and can_hold():
        return popen(label, argv, **kwargs)[0]
    argv, kwargs["env"] = host_programs.ready(argv, kwargs.get("env"), cwd=kwargs.get("cwd"))
    return subprocess.Popen(argv, **kwargs)  # nosec B603 - the hub's own argv, no shell


def run(label: str, argv: Sequence[str], *, input: Any = None, timeout: float | None = None,
        capture_output: bool = False, **kwargs: Any) -> subprocess.CompletedProcess:
    """``subprocess.run`` for the arguments its callers use (not ``check``), held when the owner
    restricts. Raises as :func:`start` does."""
    if not must_hold(label):
        argv, env = host_programs.ready(argv, kwargs.get("env"), cwd=kwargs.get("cwd"))
        kwargs["env"] = _way_out(env, label)
        return subprocess.run(argv, input=input, timeout=timeout,  # nosec B603 - the caller's argv, no shell
                              capture_output=capture_output, **kwargs)
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    process, _network = popen(label, argv, **kwargs)
    with process:
        try:
            out, err = process.communicate(input, timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
    return subprocess.CompletedProcess(list(argv), process.returncode, out, err)


async def start(label: str, argv: Sequence[str], *, spawn: Callable[..., Any] | None = None,
                env: Mapping[str, str] | None = None, forward: Iterable[int] = (),
                reach: Reach | None = None, **kwargs: Any) -> tuple[Any, ChildNetwork | None]:
    """Start *argv* as ``asyncio.create_subprocess_exec`` does, held when the owner restricts, and always with *reach*.

    Returns the process and its gate (None when nothing restricts it, or the owner opened it).
    Raises :class:`ChildNetworkRefused` when it should be held and cannot be, and on Windows and under WSL
    :class:`~agents.core.host_programs.ProgramRefused` for a name that means another program there (H217); a
    program that does not exist raises what a direct start raises. *forward* are ports of the hub's own,
    on this machine's loopback, that the program finds at the same address."""
    spawn = spawn or asyncio.create_subprocess_exec
    hold = reach is not None or await asyncio.to_thread(must_hold, label)
    if hold:
        _holdable(label)
    argv, env = await asyncio.to_thread(partial(host_programs.ready, argv, env, cwd=kwargs.get("cwd"), held=hold))
    if not hold:
        return await spawn(*argv, env=await asyncio.to_thread(_way_out, env, label), **kwargs), None
    ports = [_PORT, *sorted(set(forward))]
    ours, theirs = socket.socketpair()
    try:
        ours.settimeout(_START_TIMEOUT)
        with theirs:
            process = await spawn(
                *_launch(ports, theirs, argv), env=_proxy_env(os.environ if env is None else env),
                pass_fds=(theirs.fileno(),), **kwargs)
        network = ChildNetwork(label, ports[1:], reach)
        try:
            await _in_thread(_hand_over, ours, process.pid, network, ports)
        except BaseException:
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(process.wait()), 5)
            raise
        return process, network
    finally:
        ours.close()


async def _in_thread(work: Callable, *args: Any) -> None:
    """``to_thread``, except that a cancellation waits for *work*: it uses the caller's socket."""
    job = asyncio.ensure_future(asyncio.to_thread(work, *args))
    try:
        await asyncio.shield(job)
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):
            args[0].shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(Exception):
            await job
        raise


def _hand_over(channel: socket.socket, pid: int, network: ChildNetwork, ports: list[int]) -> None:
    """Take the listeners from the launcher, open the gate, and only then let the program run."""
    try:
        message, descriptors, _flags, _peer = socket.recv_fds(channel, 256, len(ports))
        listeners = [socket.socket(fileno=fd) for fd in descriptors]
    except OSError:
        message, listeners = b"", []
    if message != b"ready" or len(listeners) != len(ports):
        for listener in listeners:
            listener.close()
        logger.warning("a program could not be held to the network lists (%s)",
                       message.decode("ascii", "replace") or "no answer")
        raise ChildNetworkRefused(network.label, "this machine does not let the hub hold a program to that "
                                                 "(no unprivileged user namespaces)")
    pidfd = os.pidfd_open(pid)
    # In a context of its own: what the gate answers belongs to the program, not to the turn
    # that happened to start it.
    contextvars.Context().run(
        asyncio.run_coroutine_threadsafe,
        network._open(list(zip(ports, listeners, strict=True)), pidfd), _gate_loop()).result(_START_TIMEOUT)
    channel.sendall(b"go")
    outcome = channel.recv(64)  # empty: the exec closed the launcher's end
    if outcome.startswith(b"exec:"):
        number = int(outcome[5:])
        raise OSError(number, os.strerror(number))  # FileNotFoundError, PermissionError, ...


_loop_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _gate_loop() -> asyncio.AbstractEventLoop:
    """The gates' own event loop, on a thread of its own: a busy hub does not stall a program,
    and a program started from any loop or thread is served the same."""
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="nerva-child-network", daemon=True).start()
        return _loop


def _way_out(env: Mapping[str, str] | None, label: str) -> dict[str, str] | None:
    """H281: *env* of a program that is not held, with the way out and the certificates the owner declared."""
    from . import program_door

    return program_door.environment(env, label)


def _proxy_env(env: Mapping[str, str]) -> dict[str, str]:
    """*env* with every proxy variable replaced by the gate, for this machine's addresses too."""
    from . import program_door

    kept = {name: value for name, value in program_door.certificates(env).items() if not name.lower().endswith("_proxy")}
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        kept[name] = kept[name.upper()] = _ADDRESS
    kept["no_proxy"] = kept["NO_PROXY"] = ""
    kept["NODE_USE_ENV_PROXY"] = "1"  # Node's own fetch reads the variables only when asked
    return kept


# ── the addresses of the refused names ───────────────────────────────────────


def _hosts_of(names: Iterable[str]) -> list[str]:
    """The site and its usual second name. Of a pattern only "*.site" says a name to look up."""
    sites = list(names)
    return list(dict.fromkeys(host for host in (
        *sites, *(f"www.{site.removeprefix('*.')}" for site in sites)) if not set(host) & set("*?[")))


class _Lookups:
    """The addresses the refused names have, asked for by the gates' own loop.

    Each name is asked for on its own, so that a slow one does not take the others' answers with
    it. A name keeps its last known addresses while a later lookup is late or fails."""

    def __init__(self) -> None:
        self._found: dict[str, frozenset[str]] = {}
        #: Names whose last lookup did not tell: it failed, or a blocking resolver answered it.
        self._untold: set[str] = set()
        self._due: dict[str, float] = {}
        self._asking: dict[str, asyncio.Task] = {}
        self._round = 0.0
        self._slots = asyncio.Semaphore(_LOOKUPS_AT_ONCE)
        self._pool = ThreadPoolExecutor(_LOOKUPS_AT_ONCE, "nerva-refused-names")

    async def addresses(self, names: tuple[str, ...]) -> tuple[frozenset[str], bool]:
        """The addresses these websites have, and whether each name has been asked for to the end
        at least once. Waits a few seconds at most; what is late counts from when it arrives."""
        hosts = _hosts_of(names[:_MAX_LOOKED_UP])
        now = asyncio.get_running_loop().time()
        for host in self._found.keys() - set(hosts) - self._asking.keys():
            del self._found[host], self._due[host]
            self._untold.discard(host)
        due = [host for host in hosts if host not in self._asking and self._due.get(host, now) <= now]
        if due:
            self._round = now
        for host in due:
            self._asking[host] = asyncio.ensure_future(self._ask(host))
        # A name that did not answer the last time is not waited for again.
        late = [self._asking[host] for host in hosts if host in self._asking and host not in self._untold]
        if late:
            await asyncio.wait(late, timeout=max(0.0, self._round + _LOOKUP_SECONDS - now))
        return (frozenset().union(*(self._found.get(host, ()) for host in hosts)),
                all(host in self._found for host in hosts))

    async def _ask(self, host: str) -> None:
        loop, told, found = asyncio.get_running_loop(), False, set()
        try:
            async with self._slots:
                entries = await loop.run_in_executor(
                    self._pool, socket.getaddrinfo, host, None, 0, socket.SOCK_STREAM)
            found = {_reached(entry[4][0]) for entry in entries}
            # "No address" (0.0.0.0) or this machine is how a blocking resolver and a blocklist in the
            # hosts file answer, not where the site is. Only "localhost" does mean this machine.
            if host.rpartition(".")[2] != "localhost":
                found -= {"127.0.0.1", "::1"}
            told = bool(found)
        except socket.gaierror as exc:
            told = exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME))
        except (OSError, ValueError):
            pass
        finally:
            self._found[host] = frozenset(found) if told else self._found.get(host, frozenset())
            (self._untold.discard if told else self._untold.add)(host)
            self._due[host] = loop.time() + (_LOOKUP_KEPT if told else _LOOKUP_RETRY)
            self._asking.pop(host, None)

    def unknown(self, names: Sequence[str]) -> int:
        """How many of these websites have no address the gate knows of, though they may have one:
        patterns, names past the bound, and names the resolver did not tell."""
        def unanswered(name: str) -> bool:
            host = f"www.{name[2:]}" if name.startswith("*.") else name
            return bool(set(host) & set("*?[")) or (host in self._untold and not self._found.get(host))

        return sum(1 for name in names[:_MAX_LOOKED_UP] if unanswered(name)) + len(names[_MAX_LOOKED_UP:])


_lookups = _Lookups()


def _is_number(host: str) -> bool:
    """*host* is an address in any spelling a resolver takes, not a name."""
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(host.partition("%")[0])
        return True
    try:
        socket.inet_aton(host)  # 0x7f.1, 2130706433
        return True
    except OSError:
        return False


# ── the wire ─────────────────────────────────────────────────────────────────


@contextlib.asynccontextmanager
async def _closing(writer: asyncio.StreamWriter):
    try:
        yield
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def _reply(writer: asyncio.StreamWriter, status: int, reason: str, message: str) -> None:
    body = (message + "\n").encode("utf-8")
    phrase = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}.get(status, "Service Unavailable")
    writer.write(f"HTTP/1.1 {status} {phrase}\r\nX-Nerva-Refused: {reason}\r\n"
                 f"Content-Type: text/plain; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
                 "Connection: close\r\n\r\n".encode("ascii") + body)
    await writer.drain()


def _authority(text: str, default: int | None) -> tuple[str, int]:
    match = re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[^\s:/?#@\[\]\\]{1,253})(?::(\d{1,5}))?", text)
    port = int(match[2]) if match and match[2] else default
    if match is None or port is None or not 1 <= port <= 65535:
        raise ValueError("authority")
    return match[1].strip("[]").lower(), port


def _parse_head(head: bytes) -> tuple[str, str, int, bytes]:
    """``(method, host, port, request to send on)`` of a proxy request; ValueError for any other."""
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ")
    if version not in ("HTTP/1.0", "HTTP/1.1") or not re.fullmatch(r"[A-Z]{1,16}", method):
        raise ValueError("request line")
    if method == "CONNECT":
        return (method, *_authority(target, None), b"")
    match = re.fullmatch(r"(?i:http)://([^/?#]+)([^#\s]*)", target)
    if match is None:
        raise ValueError("absolute http address expected")
    host, port = _authority(match[1], 80)
    kept = []
    for line in lines[1:]:
        name, colon, _value = line.partition(":")
        if not line:
            continue
        if not colon or name != name.strip() or "\n" in line or "\r" in line:
            raise ValueError("header")
        # The address decides the Host, never the program's own header.
        if name.lower() not in ("host", "connection", "keep-alive") and not name.lower().startswith("proxy-"):
            kept.append(line)
    path = match[2] if match[2].startswith("/") else "/" + match[2]
    sent = [f"{method} {path} {version}", f"Host: {match[1]}", *kept, "Connection: close", "", ""]
    return method, host, port, "\r\n".join(sent).encode("latin-1")


def _own(address: str) -> bool:
    """*address* is one of this computer's: only such a one can be listened on here."""
    if ipaddress.ip_address(address).is_loopback:
        return True
    try:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((address, 0))
        return True
    except OSError:
        return False


def _reached(address: str) -> str:
    """The address a connection to *address* ends at, in the form the owner's list has it: an IPv4
    address written as IPv6 is that IPv4 address, and "any address" is this machine's own."""
    parsed = ipaddress.ip_address(address.partition("%")[0])
    parsed = getattr(parsed, "ipv4_mapped", None) or parsed
    if parsed.is_unspecified:
        return "127.0.0.1" if parsed.version == 4 else "::1"
    return str(parsed)


async def _dial(addresses: list[str], port: int):
    for address in addresses:
        with contextlib.suppress(OSError, TimeoutError):
            return await asyncio.wait_for(asyncio.open_connection(address, port), _DIAL_TIMEOUT)
    return None


async def _splice(reader: asyncio.StreamReader, up_writer: asyncio.StreamWriter,
                  up_reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, first=b"") -> None:
    """Both ways until the far side is done. *first* goes ahead of what the program sends; it may
    still be on its way (a server that speaks first is heard meanwhile)."""
    async def onward() -> None:
        head = first if isinstance(first, bytes) else await first
        if head:
            up_writer.write(head)
            await up_writer.drain()
        await _copy(reader, up_writer)

    sending, receiving = asyncio.ensure_future(onward()), asyncio.ensure_future(_copy(up_reader, writer))
    try:
        await asyncio.wait({sending, receiving}, return_when=asyncio.FIRST_COMPLETED)
        if sending.done():
            sending.result()
        await receiving
    finally:
        for job in (sending, receiving):
            job.cancel()
        await asyncio.gather(sending, receiving, return_exceptions=True)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while chunk := await reader.read(_CHUNK):
        writer.write(chunk)
        await writer.drain()
    with contextlib.suppress(OSError, RuntimeError):
        writer.write_eof()


#: What some server skips ahead of a request: every character Python's ``str.split`` takes for a space.
_BLANK = rb"[\t-\r\x1c- \x85\xa0]"
_LEAD = re.compile(_BLANK + rb"*")
_TEXT = re.compile(_BLANK + rb"*(?:[!-~][^\n]*)?")


async def _opening(reader: asyncio.StreamReader) -> bytes:
    """The program's first message in a tunnel: a whole TLS hello or HTTP head, else what came.

    Whole or refused: a hello cut in pieces so that its name cannot be read is not sent on."""
    data = await reader.read(_CHUNK)

    async def more() -> bytes:
        chunk = await asyncio.wait_for(reader.read(_CHUNK), _HEAD_TIMEOUT)
        if not chunk or len(data) > _HEAD_LIMIT:
            raise ValueError("incomplete opening")
        return chunk

    if data[:1] == b"\x16":
        while _hello(data) is None:
            data += await more()
        return data
    if b"\x14" <= data[:1] <= b"\x18":
        # Some servers drop such a record (an alert, say) and read the hello that comes after it.
        raise ValueError("a TLS record ahead of the hello")
    if data[:1] >= b"\x80":
        while len(data) < 3:
            data += await more()
        if data[2] == 1:
            raise ValueError("an SSL 2 hello")
    # Text is read up to the end of its line: enough to know whether this is HTTP. A message
    # that begins with any other byte is another protocol and is not waited for.
    while _TEXT.fullmatch(data):
        data += await more()
    if _is_http(data):
        while not re.search(rb"\r\n\r\n|\n\n", _text(data)):
            data += await more()
    return data


def _text(first: bytes) -> bytes:
    return first[_LEAD.match(first).end():]


def _hello(data: bytes) -> bytes | None:
    """The TLS ClientHello in *data*, put together from its records, or None while incomplete."""
    message, at = b"", 0
    while at + 5 <= len(data):
        if data[at] != 0x16:
            raise ValueError("not a handshake record")
        size = int.from_bytes(data[at + 3:at + 5], "big")
        if at + 5 + size > len(data):
            return None
        message += data[at + 5:at + 5 + size]
        at += 5 + size
        if len(message) >= 4 and len(message) >= 4 + int.from_bytes(message[1:4], "big"):
            if message[0] != 1:
                raise ValueError("not a client hello")
            return message[4:4 + int.from_bytes(message[1:4], "big")]
    return None


def _is_http(first: bytes) -> bool:
    """As a lenient server reads it: empty lines ahead, any case, any spacing."""
    return b"http/" in _text(first).partition(b"\n")[0].lower()


def _names_in(first: bytes) -> list[str]:
    """The names a program's first message asks for; ValueError when it hides them."""
    if first[:1] == b"\x16":
        return _server_names(_hello(first) or b"")
    text = _text(first)
    if re.match(rb"PROXY[ \r\n]", text) or first.startswith(b"\r\n\r\n\0"):
        raise ValueError("a PROXY header: a server that takes one reads the real opening after it")
    line = text.partition(b"\n")[0]
    if not _is_http(first):
        if re.match(rb"GET" + _BLANK + rb"+[^\n]*[!-~]", text):
            raise ValueError("a request without a version: some servers read the headers after it all the same")
        return [_authority(host.decode("latin-1"), 80)[0]
                for host in re.findall(rb"\A[!-~]+" + _BLANK + rb"+[a-zA-Z]+://([^/?\s]*)", line)]
    if not line.lower().rpartition(b"http/")[2].startswith(b"1"):
        raise ValueError("HTTP/2 without TLS names its host in a form that is not read here")
    head = text.partition(b"\r\n\r\n")[0]
    if re.search(rb"\r(?!\n)|[\0-\x08\x0b\x0c\x0e-\x1f\x7f]", head):
        raise ValueError("a control character, which a server may take for the end of a line")
    if re.search(rb"\n[ \t]", head):
        raise ValueError("a header over several lines")
    line, *headers = re.split(rb"\r?\n", head)
    names = [_authority(host.decode("latin-1"), 80)[0] for host in re.findall(rb"://([^/?\s]*)", line.partition(b"?")[0])]
    words = re.split(_BLANK + rb"+", line)
    if words[0].upper() == b"CONNECT" and len(words) > 1:
        names.append(_authority(words[1].decode("latin-1"), 443)[0])
    # Some servers take 0x85 for the end of a line as well, so what follows one is read as a header too.
    for header in (*headers, *(part for line in headers for part in line.split(b"\x85")[1:])):
        name, _, value = header.partition(b":")
        if name.strip().lower() == b"host" and value.strip():
            names.append(_authority(value.strip().decode("latin-1"), 80)[0])
    return names


def _server_names(hello: bytes) -> list[str]:
    def take(at: int, width: int) -> tuple[int, int]:
        end = at + width + int.from_bytes(hello[at:at + width], "big")
        if at + width > len(hello) or end > len(hello):
            raise ValueError("hello")
        return at + width, end

    _, at = take(34, 1)         # after version and random: the session id,
    _, at = take(at, 2)         # the cipher suites,
    _, at = take(at, 1)         # the compression methods,
    if at == len(hello):
        return []
    at, stop = take(at, 2)      # and the extensions
    names = []
    while at < stop:
        kind = int.from_bytes(hello[at:at + 2], "big")
        begin, at = take(at + 2, 2)
        if kind == 0:
            entry, last = take(begin, 2)
            while entry < last:
                text, entry = take(entry + 1, 2)
                names.append(hello[text:entry].decode("ascii"))
    return names


# ── what the owner is told ───────────────────────────────────────────────────


@lru_cache(maxsize=1)
def can_hold() -> bool:
    """This machine lets the hub hold a program. Tried once, for real."""
    if not sys.platform.startswith("linux") or not hasattr(os, "unshare"):
        return False
    try:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [sys.executable, "-I", "-S", str(_LAUNCHER), "--check"], env={}, timeout=10,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def status() -> dict:
    """For the network monitor: whether programs are held, and which the owner let out."""
    active = restricted()
    report: dict[str, Any] = {"restricted": active, **({"can_hold": can_hold()} if active else {})}
    for key, name, effect in (("hosts", HOSTS_SETTING, "every address is refused to programs"),
                              ("open", OPEN_SETTING, "no program is let out")):
        try:
            report[key] = _setting(name)
        except Exception:
            report[key], report["problem"] = [], f"{name} could not be read; {effect}"
    with contextlib.suppress(Exception):  # unreadable refused websites refuse every address
        unknown = _lookups.unknown(website_policy.refused_names()) if active else 0
        if unknown:
            report["unknown_addresses"] = unknown
    return report


__all__ = ["HOSTS_SETTING", "LEDGER_PREFIX", "NOT_HELD", "NOT_LISTED", "OPEN_SETTING", "ChildNetwork",
           "ChildNetworkRefused", "Reach", "can_hold", "destination_refusal", "is_open", "must_hold", "popen", "popen_own",
           "refuse_elsewhere", "refuse_unless_open", "restricted", "run", "setting_problem", "start", "status"]
