"""``nerva desktop setup`` and ``nerva desktop verify``: from a fresh installation to a Nerva that
really sees this screen (H044).

**setup** walks the steps of ``agents.core.desktop_setup`` in their order. Where the system has a page
for a permission it opens that page after a yes, waits until the system itself reports the change, and
goes on. Where a library is missing it shows the lines to type and stops. At the end it does what
**verify** does: one look at the controls in sight and one picture, both thrown away
(``agents.core.desktop_access``). Only that gives exit status 0. Nothing here grants, installs or asks
the system for a permission.

On a Mac a permission belongs to one program. So the running hub is asked, because the hub is what
will use the screen; without one, or with ``--here``, the answer is about this terminal, and says so.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess  # nosec B404 - this interpreter, and the fixed openers of desktop_setup
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.cli.client import HubError, HubUnavailable, hub_url, is_loopback_url
from agents.core import desktop_access, desktop_setup

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
#: How long one permission is waited for, and how often it is looked at.
WAIT_SECONDS, LOOK_EVERY = 180.0, 2.0
_SETTLED = (desktop_setup.READY, desktop_setup.NOT_APPLICABLE)


def register(verbs) -> None:
    setup = verbs.add_parser(
        "setup", help="go through what is missing, one step at a time, and check that it works at the end")
    setup.add_argument("--yes", action="store_true", help="open the settings pages without asking first")
    setup.add_argument("--wait", type=float, default=WAIT_SECONDS, metavar="SECONDS",
                       help=f"how long to wait for one permission (default: {WAIT_SECONDS:g})")
    verify = verbs.add_parser(
        "verify", help="look at the screen once and say whether that works; nothing of it is kept")
    verify.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for one in (setup, verify):
        one.add_argument("--here", action="store_true", help="check this terminal, not the running hub")


def _repo() -> Path:
    return Path(__file__).resolve().parents[2]


# ── who is asked ──────────────────────────────────────────────────────────────


class _Hub:
    """The running hub: the program that will use the screen."""

    who = "the running hub"

    def __init__(self, ctx, first: dict[str, Any]) -> None:
        self._ctx, self._first = ctx, first

    def plan(self) -> dict[str, Any]:
        first, self._first = self._first, None
        return first or self._ctx.client().get("/api/host/probe").get("setup") or {}

    def access(self) -> dict[str, Any]:
        return self._ctx.client().post("/api/host/desktop-access", timeout=90.0)

    restart = "Restart the hub (`nerva hub restart`), or quit and start the desktop app if that runs it"
    grantee = ("the program that started the hub: your terminal, the desktop app, or python when the hub runs as a service")


class _Here:
    """This terminal. Asked in a new process each time: macOS keeps the first answer about a
    permission for as long as a program runs."""

    who = "this terminal (not the hub)"
    restart = "Quit the terminal program and open it again"

    def __init__(self, ctx) -> None:
        self._ctx = ctx
        terminal = str(ctx.environ.get("TERM_PROGRAM") or "")
        self.grantee = "the terminal you type this in" + (f" ({terminal})" if terminal.isprintable() and terminal else "")

    def _ask(self, action: str, seconds: float) -> dict[str, Any]:
        argv = [sys.executable, "-m", "agents.cli.nerva", "desktop", action, "--json"]
        done = _run(argv + (["--here"] if action == "verify" else []), cwd=_repo(), env={**self._ctx.environ, "PYTHONUTF8": "1"},
                    capture_output=True, timeout=seconds, check=False)
        try:
            return json.loads(done.stdout.decode("utf-8", errors="replace"))
        except ValueError:
            return {}

    def plan(self) -> dict[str, Any]:
        return self._ask("status", 60.0)

    def access(self) -> dict[str, Any]:
        return self._ask("verify", 90.0)


_run: Callable[..., Any] = subprocess.run


def _subject(ns: argparse.Namespace, ctx) -> _Hub | _Here | int:
    if ns.here:
        return _Here(ctx)
    url = hub_url(ctx.environ)
    if not is_loopback_url(url):
        ctx.err.write(f"the hub at {url} runs on another computer, and its screen is there. Run this command on that "
                      "computer, or add --here for this one\n")
        return EXIT_USAGE
    try:
        found = ctx.client().get("/api/host/probe")
    except HubUnavailable:
        return _Here(ctx)
    except HubError as exc:
        if exc.status != 404:
            raise
        found = {}
    if not isinstance(found, dict) or not isinstance(found.get("setup"), dict):
        ctx.err.write("the running hub could not say what is missing (it may be an older version); restart it, or add --here "
                      "to check this terminal\n")
        return EXIT_FAILED
    return _Hub(ctx, found["setup"])


# ── verify ────────────────────────────────────────────────────────────────────


def _check_here() -> dict[str, Any]:
    from agents.core.host_probe import probe_host

    return asyncio.run(desktop_access.check_here(probe_host()))


def verify(ns: argparse.Namespace, ctx) -> int:
    subject = _subject(ns, ctx)
    if isinstance(subject, int):
        return subject
    # Asked for on its own this command is a new process already, so it looks for itself.
    report = _check_here() if isinstance(subject, _Here) else subject.access()
    if getattr(ns, "json", False):
        ctx.dump({**report, "checked": "hub" if isinstance(subject, _Hub) else "terminal"})
    else:
        _tell(ctx, subject, report)
    return EXIT_OK if report.get("effective") is True else EXIT_FAILED


def _tell(ctx, subject: _Hub | _Here, report: dict[str, Any]) -> None:
    if not report.get("checks"):
        ctx.err.write(f"the check did not run ({report.get('reason') or 'no answer'})\n")
        return
    ctx.say(f"checked: {subject.who}, on {report['platform']}. Nothing of the screen was kept")
    ctx.out.write(desktop_access.render(report))
    if report.get("effective") is True:
        ctx.say("Nerva can see this screen now." if isinstance(subject, _Hub) else
                "This terminal can see the screen. The hub may still have to be given the same: with the hub running, "
                "run `nerva desktop verify` again")
    else:
        ctx.say("Nerva cannot use this screen yet. `nerva desktop setup` goes through what is missing")


# ── setup ─────────────────────────────────────────────────────────────────────


def _step(report: dict[str, Any], key: str) -> dict[str, Any]:
    return next((one for one in report.get("steps") or () if one.get("key") == key), {})


def _yes(ns: argparse.Namespace, ctx, question: str) -> bool | None:
    """The owner's answer; None when nobody is there to give one."""
    if ns.yes:
        return True
    isatty = getattr(ctx.inp, "isatty", None)
    if not callable(isatty) or not isatty():
        return None
    ctx.out.write(f"{question} [Y/n] ")
    ctx.out.flush()
    said = ctx.inp.readline()
    return bool(said) and said.strip().lower() in ("", "y", "yes")


def _wait(subject: _Hub | _Here, key: str, seconds: float) -> dict[str, Any]:
    """The step as the system reports it, once it is settled or *seconds* are over."""
    until = time.monotonic() + max(0.0, seconds)
    while True:
        step = _step(subject.plan(), key)
        if step.get("state") in _SETTLED or time.monotonic() >= until:
            return step
        time.sleep(LOOK_EVERY)


def _grant(ns: argparse.Namespace, ctx, subject: _Hub | _Here, step: dict[str, Any], platform: str) -> bool:
    """One permission: its page, the owner's move, and the system's word that it is given."""
    opener = desktop_setup.openers_for((f"{platform}.{step['key']}",)).get(f"{platform}.{step['key']}")
    if opener is None:
        ctx.say("  This has to be put right first. Then run `nerva desktop setup` again")
        return False
    ctx.say(f"  Switch it on for {subject.grantee}. If it is not in the list, add it with +")
    go = _yes(ns, ctx, f"  Open {opener.label}?")
    if not go:
        ctx.say(f"  By hand: {opener.label}. Then run `nerva desktop setup` again"
                + (" (--yes opens it without asking)" if go is None else ""))
        return False
    known = desktop_setup.Step(step["key"], step["title"], step["state"], "", opener=opener)
    opened = desktop_setup.open_settings(known, spawn=lambda argv: _run(argv, check=False))
    if not opened.get("ok"):
        ctx.say(f"  The page did not open ({opened.get('reason')}). By hand: {opener.label}")
    ctx.say(f"  Waiting until macOS reports it (up to {ns.wait:g} s; Ctrl-C stops the wait, not the permission)")
    after = _wait(subject, step["key"], ns.wait)
    if after.get("state") in _SETTLED:
        ctx.say(f"  given: {after.get('detail') or step['title']}")
        return True
    ctx.say(f"  Not reported yet. If you did switch it on: macOS tells a program only when it starts again. {subject.restart}, "
            "then run `nerva desktop setup` again")
    return False


def setup(ns: argparse.Namespace, ctx) -> int:
    subject = _subject(ns, ctx)
    if isinstance(subject, int):
        return subject
    report = subject.plan()
    if not report.get("steps"):
        ctx.err.write("this computer could not be looked at; `nerva desktop status` says more\n")
        return EXIT_FAILED
    ctx.say(f"what {subject.who} needs to see and use this screen ({report['platform']}):")
    for step in report["steps"]:
        if step["state"] in _SETTLED:
            ctx.say(f"\n[ok] {step['title']}: {step['detail']}")
            continue
        ctx.say(f"\n[..] {step['title']}: {step['detail']}")
        if step.get("hint"):
            ctx.say(f"  {step['hint']}")
        if step.get("commands"):
            for line in desktop_setup.shown_commands(step["commands"]):
                ctx.say(line)
            ctx.say("  Nerva installs none of these itself. Then run `nerva desktop setup` again"
                    + (", after a restart of the hub" if isinstance(subject, _Hub) else ""))
            return EXIT_FAILED
        if not _grant(ns, ctx, subject, step, report["platform"]):
            return EXIT_FAILED
    ctx.say("\nEverything is in place on paper. Now one look at the controls in sight and one picture, to see that it works")
    found = subject.access()
    _tell(ctx, subject, found)
    return EXIT_OK if found.get("effective") is True else EXIT_FAILED
