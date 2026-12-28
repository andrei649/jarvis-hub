#!/usr/bin/env python3
"""Try desktop control on this computer's real screen, in two windows of its own.

    python scripts/desktop_acceptance.py --grant                 try everything, print what held
    python scripts/desktop_acceptance.py --grant --receipt FILE  and keep the result as JSON

It opens two small windows, works only in them through the same path an approved plan takes
(validation, the look before a plan, the Action Kernel, the driver of this system), and closes
them again. With ``--grant`` you allow it to take the front of the screen and the pointer for
about half a minute: keep your hands off the mouse for that long. A step for any other window
is refused before it reaches the driver, and nothing of what else is open is written down.

It checks: finding the windows; a click, a text, a value and scrolling while another
window stays in front; the refusal of a step without its grant; focus and a key; the other clicks; a drag;
the owner taking over in the middle of a drag; the refusal until the desktop is handed back;
a new plan after that; and a window that is closed. On Windows also the volume, which goes to
another level for a moment and back. It does not press a media key, lock the screen, switch the
display off or change the brightness.

The exit code is 0 when everything held, 1 when something did not, 2 when it could not start.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import secrets
import subprocess  # nosec B404 - this script's own test window and one git question, never a shell
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

SWITCHES = ("DESKTOP_HOST", "DESKTOP_ISOLATED", "UNIFIED_ACTION_API", "ACTION_KERNEL")
LIBRARIES = {"Windows": "pywinauto", "Darwin": "pyobjc-framework-ApplicationServices", "Linux": "PyGObject"}
APPEARS_WITHIN, SEEN_WITHIN = 40.0, 5.0


class TestWindow:
    """One disposable window, and what it says was done to it."""

    def __init__(self, title: str, folder: Path) -> None:
        self.title, self.log = title, folder / f"{title.rsplit(' ', 1)[-1]}.jsonl"
        self.log.touch()
        here = Path(__file__).resolve().parent
        command = ([sys.executable, str(here / "desktop_acceptance_window.py"), title, str(self.log)]
                   if os.name != "nt" else
                   ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File",
                    str(here / "desktop_acceptance_window.ps1"), "-Title", title, "-Log", str(self.log)])
        # PowerShell's own console stays hidden; the window it makes is what appears.
        quiet = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.process = subprocess.Popen(command, **quiet)  # nosec B603 - fixed programs, no shell

    def events(self, since: int = 0) -> list[dict]:
        lines = self.log.read_text(encoding="utf-8").split("\n")[:-1]          # the last one may be half written
        return [json.loads(line) for line in lines[since:]]

    async def saw(self, since: int = 0, within: float = SEEN_WITHIN, **wanted) -> dict | None:
        until = time.monotonic() + within
        while True:
            for event in self.events(since):
                if all(event.get(key) == value for key, value in wanted.items()):
                    return event
            if time.monotonic() >= until or self.process.poll() is not None:
                return None
            await asyncio.sleep(0.05)

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=20)


class Trial:
    def __init__(self, folder: Path) -> None:
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.kernel import authorize

        self._policy, self._authorize = AutonomyPolicy(), authorize
        mark = secrets.token_hex(3)
        self.one, self.two = (TestWindow(f"Nerva test {mark} {name}", folder) for name in ("one", "two"))
        self.rows: list[dict] = []
        self.note = ""

    def _decide(self, action, capability=None):
        """The kernel's own decision. What it would put on a card, ``--grant`` has granted."""
        from agents.core.kernel import Decision, Verdict

        decision = self._authorize(action, capability, policy=self._policy)
        if decision.verdict is Verdict.QUEUE:
            return Decision(Verdict.GRANT, reason="granted_for_the_trial", tier=decision.tier)
        return decision

    async def plan(self, *steps: tuple[str, dict]) -> dict:
        """Run one plan the way an approved one runs, in the windows of this trial only."""
        from agents.core.routers.multimodal import execute_desktop_steps

        for action, args in steps:
            if action not in ("list_windows", "volume_set", "volume_mute") and args.get("window") not in (self.one.title, self.two.title):
                raise ValueError(f"{action} names no window of this trial")

        async def granted(_action, _args) -> bool:
            return True

        return await execute_desktop_steps(
            None, [{"action": action, "args": args} for action, args in steps],
            approver=granted, authorizer=self._decide)

    async def check(self, name: str, holds) -> None:
        started, self.note = time.monotonic(), ""
        try:
            problem = await holds()
        except Exception as exc:                                   # the next check can still say something
            problem = f"{type(exc).__name__}: {exc}"
        self.rows.append({"check": name, "holds": not problem, "seconds": round(time.monotonic() - started, 1),
                          **({"note": self.note} if self.note else {}),
                          **({"problem": str(problem)[:600]} if problem else {})})
        said = problem or self.note
        print(f"  {'ok  ' if not problem else 'FAIL'}  {name}{f': {said}' if said else ''}", flush=True)

    # ── the checks: each answers "" or what was wrong ────────────────────

    def _undisturbed(self, answer: dict) -> str:
        """The steps ran, and neither the front of the screen nor the pointer moved."""
        if not answer["ok"]:
            return json.dumps(answer)
        kept = [(row["result"].get("focus_kept"), row["result"].get("pointer_kept"))
                for row in answer["ran"] if "focus_kept" in row["result"]]
        return "" if kept and set(kept) == {(True, True)} else f"focus and pointer kept: {kept}"

    async def finds_the_windows(self) -> str:
        answer = await self.plan(("list_windows", {}))
        if not answer["ok"]:
            return json.dumps(answer)
        titles = {row["title"] for row in answer["ran"][0]["result"]["windows"]}
        return "" if {self.one.title, self.two.title} <= titles else "a window of the trial is not in the list"

    async def works_in_the_background(self) -> str:
        front = await self.plan(("focus_app", {"window": self.two.title, "foreground": True}))
        if not front["ok"]:
            return json.dumps(front)
        since = len(self.two.events())
        pressed = await self.plan(("click", {"name": "Save", "window": self.one.title}))
        problem = self._undisturbed(pressed)
        if problem:
            # Windows brings a classic button's own window forward when it is pressed. Nerva cannot
            # hold that back: what must hold is that the press happened and that it was said.
            if sys.platform != "win32" or [row.get("reason") for row in pressed.get("ran", [])] != ["focus_stolen"]:
                return problem
            self.note = "Windows brought the program forward for its button; the step said so and the plan stopped"
            back = await self.plan(("focus_app", {"window": self.two.title, "foreground": True}))
            if not back["ok"]:
                return json.dumps(back)
        answer = await self.plan(
            ("type", {"name": "Title", "text": "Nerva", "window": self.one.title}),
            ("set_value", {"name": "Volume", "value": "30", "window": self.one.title}),
            ("scroll", {"name": "Lines", "direction": "down", "notches": 5, "window": self.one.title}))
        problem = self._undisturbed(answer)
        if problem:
            return problem
        for wanted in ({"event": "clicked", "name": "Save"}, {"event": "text", "value": "Nerva"},
                       {"event": "value", "value": 30}, {"event": "scrolled", "down": True}):
            if await self.one.saw(**wanted) is None:
                return f"the window never saw {wanted}"
        return "the other window was touched" if self.two.events(since) else ""

    async def refuses_without_the_grant(self) -> str:
        since = len(self.one.events())
        answer = await self.plan(("key", {"chord": "f5", "window": self.one.title}))
        if answer.get("reason") != "foreground_grant_required":
            return json.dumps(answer)
        return "a key arrived" if self.one.events(since) else ""

    async def focuses_and_presses_a_key(self) -> str:
        answer = await self.plan(
            ("focus", {"name": "Title", "window": self.one.title, "foreground": True}),
            ("key", {"chord": "f5", "window": self.one.title, "foreground": True}))
        if not answer["ok"]:
            return json.dumps(answer)
        return "" if await self.one.saw(event="key", key="F5") else "the key did not arrive"

    async def clicks_with_the_pointer(self) -> str:
        place = {"name": "Pad", "window": self.one.title, "foreground": True}
        answer = await self.plan(("double_click", place), ("right_click", place), ("middle_click", place))
        if not answer["ok"]:
            return json.dumps(answer)
        for wanted in ({"button": "left", "count": 2}, {"button": "right"}, {"button": "middle"}):
            if await self.one.saw(event="pressed", name="Pad", **wanted) is None:
                return f"the window never saw {wanted}"
        return ""

    async def drags(self) -> str:
        answer = await self.plan(("drag", {"name": "Card", "to": "Tray", "window": self.one.title, "foreground": True}))
        if not answer["ok"]:
            return json.dumps(answer)
        return "" if await self.one.saw(event="released", name="Card", on="Tray") else "it was not let go over the tray"

    async def stops_when_the_owner_takes_over(self) -> str:
        from agents.core.desktop_session import desktop_session

        since = len(self.one.events())
        running = asyncio.ensure_future(self.plan(
            ("drag", {"name": "Card", "to": "Tray", "window": self.one.title, "foreground": True}),
            ("type", {"name": "Title", "text": "too late", "window": self.one.title})))
        if await self.one.saw(since, event="pressed", name="Card") is None:
            return "the drag did not begin: " + json.dumps(await running)
        desktop_session().take_over()
        answer = await running
        rows = [(row["status"], row.get("reason")) for row in answer["ran"]]
        if answer.get("reason") != "human_control" or rows != [("failed", "interrupted"), ("not_run", "human_control")]:
            return json.dumps(answer)
        released = await self.one.saw(since, event="released", name="Card")
        if released is None or released.get("on") == "Tray":
            return f"the button was not let go where it began: {released}"
        if any(event["event"] == "text" for event in self.one.events(since)):
            return "a text arrived after the takeover"
        refused = await self.plan(("click", {"name": "Save", "window": self.one.title}))
        return "" if refused.get("reason") == "human_control" else json.dumps(refused)

    async def works_again_after_the_handback(self) -> str:
        from agents.core.desktop_session import desktop_session

        desktop_session().hand_back()
        since = len(self.one.events())
        answer = await self.plan(("click", {"name": "Save", "window": self.one.title}))
        if not answer["ok"]:
            return json.dumps(answer)
        return "" if await self.one.saw(since, event="clicked", name="Save") else "the click did not arrive"

    async def leaves_other_windows_alone_when_one_is_closed(self) -> str:
        self.one.close()
        await asyncio.sleep(1)
        since = len(self.two.events())
        answer = await self.plan(("click", {"name": "Save", "window": self.one.title}))
        if answer.get("reason") not in ("window_not_found", "window_closed"):
            return json.dumps(answer)
        return "the other window was touched" if self.two.events(since) else ""

    async def sets_the_volume_and_puts_it_back(self) -> str:
        from agents.core.desktop_drivers import DriverError, windows_system

        try:
            before = await asyncio.to_thread(windows_system.sound_now)
        except DriverError as exc:
            self.note = "this computer has no sound output, so only the refusal was tried"
            answer = await self.plan(("volume_set", {"level": 30}))
            return "" if answer["ran"][-1].get("reason") == exc.reason else json.dumps(answer)
        level = 30 if abs(before["level"] - 30) > 10 else 50              # far enough to tell that it changed
        try:
            answer = await self.plan(("volume_set", {"level": level}), ("volume_mute", {"on": before["muted"]}))
            now = await asyncio.to_thread(windows_system.sound_now)
        finally:
            back = await self.plan(("volume_set", {"level": before["level"]}))
        if not answer["ok"] or not back["ok"]:
            return json.dumps([answer, back])
        if abs(now["level"] - level) > windows_system.ROUNDS_BY or now["muted"] != before["muted"]:
            return f"asked for {level}, and the computer says {now}"
        return "" if await asyncio.to_thread(windows_system.sound_now) == before else "the volume did not go back"

    async def run(self) -> None:
        for window in (self.one, self.two):
            if await window.saw(within=APPEARS_WITHIN, event="ready") is None:
                raise RuntimeError("the test window did not appear")
        await asyncio.sleep(1)                                      # until the system lists them too
        for check in (self.finds_the_windows, self.works_in_the_background, self.refuses_without_the_grant,
                      self.focuses_and_presses_a_key, self.clicks_with_the_pointer, self.drags,
                      self.stops_when_the_owner_takes_over, self.works_again_after_the_handback,
                      self.leaves_other_windows_alone_when_one_is_closed,
                      *([self.sets_the_volume_and_puts_it_back] if os.name == "nt" else [])):
            await self.check(check.__name__.replace("_", " "), check)

    def close(self) -> None:
        for window in (self.one, self.two):
            window.close()


def receipt(rows: list[dict], session: str) -> dict:
    from importlib import metadata

    library = LIBRARIES.get(platform.system(), "")
    try:
        version = metadata.version(library)
    except metadata.PackageNotFoundError:
        version = "from the system"
    revision = subprocess.run(  # nosec B603 B607 - a fixed question, no shell
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    return {"passed": bool(rows) and all(row["holds"] for row in rows), "checks": rows, "session": session,
            "system": platform.system(), "version": platform.version(), "library": f"{library} {version}",
            "python": platform.python_version(), "revision": revision.stdout.strip(),
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--grant", action="store_true", help="allow it to use the pointer and the front of the screen")
    parser.add_argument("--receipt", type=Path, help="write the result there, as JSON")
    options = parser.parse_args(argv)
    if not options.grant:
        print("This moves the pointer and brings windows to the front. Add --grant to allow it. Nothing was done.")
        return 2
    with tempfile.TemporaryDirectory(prefix="nerva-desktop-") as name:
        # Its own data folder and its own switches: a hub on this computer is neither read nor changed.
        # Each is one variable with two spellings, so both spellings get the same value.
        for suffix, value in {**dict.fromkeys(SWITCHES, "1"), "HOME": name}.items():
            os.environ[f"JARVIS_{suffix}"] = os.environ[f"NERVA_{suffix}"] = value
        from agents.core.desktop_drivers import driver_for_host

        choice = driver_for_host()
        if not choice.ok:
            print(f"This computer has no desktop driver: {choice.reason}. {choice.hint}")
            return 2
        trial = Trial(Path(name))
        try:
            asyncio.run(trial.run())
        except RuntimeError as exc:
            print(exc)
            return 2
        finally:
            trial.close()
        result = receipt(trial.rows, choice.platform)
    print("Everything held." if result["passed"] else "Not everything held.")
    if options.receipt:
        options.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
