"""H645: start one program inside a network of its own (Linux), then get out of the way.

Run by ``child_network.start`` as ``python -I -S child_network_launch.py FD PORTS ARGV...``.
It moves itself into a new network namespace, where only a loopback device exists, opens the
listeners the hub will answer on, hands them to the hub over FD and then becomes ARGV: same
process id, same user, same standard streams. A program that ignores the proxy variables, or
opens a socket of its own, finds no route.

Standard library only: this file runs before the program, outside the hub's own environment.
"""

from __future__ import annotations

import os
import signal
import socket
import struct
import sys

_SIOCSIFFLAGS = 0x8914
_IFF_UP_RUNNING = 0x1 | 0x40


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="ascii") as handle:
        handle.write(text)


def enter(ports: list[int]) -> list[socket.socket]:
    """A new network with loopback up, and one listener in it for each of *ports*."""
    import fcntl

    uid, gid = os.getuid(), os.getgid()
    # The user namespace is what lets an ordinary user do this. It maps the one user the hub
    # runs as onto itself, so files keep their owner and nothing is gained by it.
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1")
    _write("/proc/self/gid_map", f"{gid} {gid} 1")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        fcntl.ioctl(control, _SIOCSIFFLAGS, struct.pack("16sh", b"lo", _IFF_UP_RUNNING))
    listeners = []
    for port in ports:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", port))
        listener.listen(64)
        listeners.append(listener)
    return listeners


def main(args: list[str]) -> int:
    if args == ["--check"]:
        enter([])
        return 0
    channel = socket.socket(fileno=int(args[0]))
    channel.set_inheritable(False)  # closed by the exec: the hub reads that as "it started"
    try:
        listeners = enter([int(port) for port in args[1].split(",")])
    except Exception as exc:  # noqa: BLE001 - any failure means the program is not started
        channel.sendall(f"held:{type(exc).__name__}".encode("ascii"))
        return 126
    socket.send_fds(channel, [b"ready"], [listener.fileno() for listener in listeners])
    for listener in listeners:
        listener.close()
    if channel.recv(2) != b"go":
        return 126
    # Python ignores these two; a program expects the system's own behaviour.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    program = args[2:]
    try:
        os.execvp(program[0], program)  # nosec B606 - the argv the hub was given, no shell
    except OSError as exc:
        channel.sendall(f"exec:{exc.errno or 0}".encode("ascii"))
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
