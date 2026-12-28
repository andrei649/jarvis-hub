"""H280: set the limits of one command, then become it (POSIX).

Run by ``target_limits.launch`` as ``python -I -S limit_launch.py CPUS DATA FILE PROGRAM...``: how many
processors it may use, how many bytes of memory one process may ask for and how large one file may get,
0 for no limit. The limits hold for all it starts. Same process id, same user, same streams.

A limit that cannot be set ends it here with 126: a command never runs without the limits it was given.
Standard library only, like ``security/child_network_launch.py``: this runs outside the hub's environment.
"""

from __future__ import annotations

import os
import signal
import sys


def limit(cpus: int, data: int, file: int) -> None:
    import resource

    if cpus:
        have = sorted(os.sched_getaffinity(0))
        first = os.getpid() % len(have)            # not the same ones for every command
        os.sched_setaffinity(0, (have[first:] + have[:first])[:cpus])
    for which, value in ((resource.RLIMIT_DATA, data), (resource.RLIMIT_FSIZE, file)):
        if value:
            hard = resource.getrlimit(which)[1]
            value = value if hard == resource.RLIM_INFINITY else min(hard, value)
            resource.setrlimit(which, (value, value))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main(args: list[str]) -> int:
    try:
        limit(*(int(word) for word in args[:3]))
    except Exception as exc:  # noqa: BLE001 - any failure means the program is not started
        sys.stderr.write(f"The limits of this target could not be set ({type(exc).__name__}). Nothing ran.\n")
        return 126
    # Python ignores these two; a program expects the system's own behaviour.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    try:
        os.execvp(args[3], args[3:])  # nosec B606 - the argv the hub was given, no shell
    except OSError as exc:
        sys.stderr.write(f"{args[3]} could not be started: {exc.strerror}\n")
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
