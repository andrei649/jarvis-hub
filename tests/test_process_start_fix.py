"""A start of a program that is cancelled ends, also when the whole loop is ending (CPython gh-103847)."""
import asyncio
import subprocess
import sys
import threading
import time

import pytest

from agents.core import process_start_fix

PIPE = asyncio.subprocess.PIPE
WAITS = (sys.executable, "-c", "import time; time.sleep(120)")


def _cancelled_after(turns: int, *, everything: bool) -> tuple[bool, list]:
    """Start a program, cancel after so many turns of the loop: (did it end in time, the errors)."""
    ended, errors = threading.Event(), []

    async def start():
        process = await asyncio.create_subprocess_exec(*WAITS, stdin=PIPE, stdout=PIPE, stderr=PIPE)
        try:
            await process.wait()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    async def main():
        task = asyncio.create_task(start())
        for _ in range(turns):
            await asyncio.sleep(0)
        if not everything:             # Stop, or a time limit
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    def run():
        try:
            asyncio.run(main())        # its end cancels every task that is left
        except BaseException as exc:
            errors.append(exc)
        ended.set()

    threading.Thread(target=run, daemon=True).start()
    return ended.wait(15), errors


@pytest.mark.parametrize("everything", [True, False], ids=["the loop ends", "one task is cancelled"])
def test_a_cancelled_start_ends_and_leaves_no_process(monkeypatch, everything):
    import agents.web  # noqa: F401 - the hub's own import puts the correction in force

    started, popen = [], subprocess.Popen

    def recorded(*args, **kwargs):
        child = popen(*args, **kwargs)
        started.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", recorded)
    for turns in range(9):
        assert _cancelled_after(turns, everything=everything) == (True, []), f"cancelled after {turns} turns"
    assert started
    until = time.monotonic() + 10
    while any(child.poll() is None for child in started) and time.monotonic() < until:
        time.sleep(0.02)
    assert all(child.poll() is not None for child in started)


async def test_an_ordinary_run_keeps_its_output_and_exit_status():
    process_start_fix.apply()
    code = "import sys; sys.stdout.write('o' * 300000); sys.stderr.write('e'); sys.exit(7)"
    for _ in range(5):
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", code, stdout=PIPE, stderr=PIPE)
        out, err = await process.communicate()
        assert (len(out), err, process.returncode) == (300000, b"e", 7)
    silent = await asyncio.create_subprocess_exec(sys.executable, "-c", "raise SystemExit(3)")
    assert await silent.wait() == 3


def test_the_correction_is_made_once_and_only_where_it_is_missing(monkeypatch):
    transport = process_start_fix.BaseSubprocessTransport
    here = sys.version_info < process_start_fix._CORRECTED_IN
    assert process_start_fix.apply() is here
    before = transport._try_finish
    assert process_start_fix.apply() is here and transport._try_finish is before
    monkeypatch.setattr(transport, "_try_finish", lambda self: None)
    monkeypatch.setattr(process_start_fix, "_CORRECTED_IN", (3, 0))
    untouched = transport._try_finish
    assert process_start_fix.apply() is False and transport._try_finish is untouched
