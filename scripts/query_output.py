"""Shared stdout handling for the standalone backlog and ledger queries."""

import errno
import os
import stat
import sys
from contextlib import redirect_stdout


class _WindowsOutput:
    """Windows can report EINVAL when a downstream reader closes a pipe."""

    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def _send(self, operation, *args):
        try:
            return operation(*args)
        except OSError as exc:
            if exc.errno == errno.EINVAL and stat.S_ISFIFO(os.fstat(self.stream.fileno()).st_mode):
                raise BrokenPipeError from exc
            raise

    def write(self, text):
        return self._send(self.stream.write, text)

    def flush(self):
        return self._send(self.stream.flush)


def run_query(command, argv):
    output = _WindowsOutput(sys.stdout) if sys.platform == "win32" else sys.stdout
    try:
        with redirect_stdout(output):
            result = command(argv)
            output.flush()
            return result
    except BrokenPipeError:
        # Prevent a second failed flush during interpreter shutdown.
        with open(os.devnull, "w", encoding="utf-8") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return 0
