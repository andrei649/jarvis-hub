#!/usr/bin/env python3
"""Check that this hub really makes and changes pictures, and keep a receipt.

    python scripts/media_acceptance.py                                a picture and a change of it, on this computer
    python scripts/media_acceptance.py --provider fal                 and one paid picture from that service
    python scripts/media_acceptance.py --video                        and one paid video of 5 seconds
    python scripts/media_acceptance.py --no-local --provider openai   only the paid picture

The hub has to run. The script asks it for each picture the way the Images page does, and then
waits: every picture and video needs your yes under Work -> Decisions, and this script cannot give
it. A paid one costs what its card says. Nothing is sent to a service before that yes.

What it checks on this computer: the picture has the size that was asked for; the change is a new
picture; outside the rectangle that was to change every point is as before; the first picture is
untouched. It also writes down what became of the chat model that had the graphics card. The receipt
(--receipt FILE, else printed) holds task numbers, sizes, SHA-256 digests and times. It holds no key,
no address and none of your own words.

It reads NERVA_HUB_URL, NERVA_ADMIN_TOKEN and NERVA_USER_TOKEN, as the terminal does.
Exit code: 0 all checks held, 1 one did not, 2 it could not start, 3 no yes came in time.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from agents.cli.client import HubClient, HubError, HubUnavailable  # noqa: E402

PROMPT = "a small blue boat on a calm lake, morning light"
CHANGE = "the same place in heavy snow"
SIZE = 512
REGION = {"x": 128, "y": 128, "width": 256, "height": 256}
MAX_PICTURE, MAX_VIDEO = 24 * 1024 * 1024, 24 * 1024 * 1024
WAITING = {"awaiting_approval": "waits for your yes under Work -> Decisions", "queued": "is approved and waits its turn",
           "generating": "is being made"}


class Failed(Exception):
    """A check that did not hold."""


class NoAnswer(Exception):
    """No yes, or no result, within --wait."""


def plain(exc: HubError) -> str:
    """The hub's reason, without the address that a lost connection names: the receipt is for showing."""
    return "the hub did not answer" if isinstance(exc, HubUnavailable) else f"the hub refused the request: {exc}"


class Run:
    def __init__(self, client: HubClient, *, wait: float, poll: float, say=print):
        self.client, self.wait, self.poll, self.say = client, wait, poll, say
        self.steps: list[dict] = []

    # ── asking and waiting ───────────────────────────────────────────────────────

    def ask(self, step: dict, **body) -> int:
        """Propose one picture or video; the number of its task."""
        try:
            answer = self.client.post("/api/media/generate", body)
        except HubError as exc:
            raise Failed(plain(exc)) from None
        number = answer.get("task_id") if isinstance(answer, dict) else None
        if type(number) is not int:
            why = (answer.get("error") or answer.get("reason")) if isinstance(answer, dict) else ""
            raise Failed(f"the hub made no card: {why or 'no reason given'}")
        step["task_id"] = number
        return number

    def follow(self, step: dict, number: int, read):
        """Look at task *number* until *read* answers something, and say each new state once."""
        started, said = time.monotonic(), ""
        while True:
            state, done = read(number)
            if done is not None:
                step["seconds"] = round(time.monotonic() - started, 1)
                return done
            if state != said:
                self.say(f"  task {number} {WAITING.get(state, state)}")
                said = state
            if time.monotonic() - started > self.wait:
                raise NoAnswer(f"task {number} {WAITING.get(state, state)}")
            time.sleep(self.poll)

    def picture(self, step: dict, **body) -> tuple[str, bytes]:
        def read(number):
            view = self.client.get(f"/api/media/generation-tasks/{number}")
            return view["state"], None if view["state"] in WAITING else view

        view = self.follow(step, self.ask(step, kind="image", **body), read)
        step["state"] = view["state"]
        if view.get("note"):
            step["chat_model"] = view["note"]
        if view["state"] != "ready":
            raise Failed(f"the picture ended as “{view['state']}”. {view.get('note') or 'The task under Decisions says more.'}")
        return view["artifact"]["id"], self.fetch(step, view["artifact"]["id"])

    def fetch(self, step: dict, artifact: str) -> bytes:
        data = self.client.fetch(f"/api/media/generated/{artifact}", limit=MAX_PICTURE)
        width, height = open_picture(data).size
        step.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), width=width, height=height)
        return data

    # ── the three runs ───────────────────────────────────────────────────────────

    def step(self, name: str, **facts) -> dict:
        self.say(f"{name}:")
        self.steps.append({"step": name, "held": False, **facts})
        return self.steps[-1]

    def local(self, server: dict) -> None:
        name = server["backend"]
        row = next((row for row in server.get("backends") or () if row["id"] == name), {})
        facts = {"made_by": name, "model": (row.get("models") or [""])[0]}
        first = self.step("a picture on this computer", **facts)
        number, before = self.picture(first, prompt=PROMPT, width=SIZE, height=SIZE)
        if (first["width"], first["height"]) != (SIZE, SIZE):
            raise Failed(f"it is {first['width']} by {first['height']} points, not {SIZE} by {SIZE}")
        first["held"] = True
        change = self.step("a change of it, in one rectangle", region=REGION, **facts)
        if not server.get("edit"):
            raise Failed(f"{name} cannot change a picture; that needs ComfyUI")
        change["changed_from"] = first["sha256"]
        edited, after = self.picture(change, prompt=CHANGE, reference=number, strength=70,
                                     region={**REGION, "sha256": first["sha256"]})
        if edited == number or after == before:
            raise Failed("the change is the same picture again")
        if outside := changed_outside(before, after):
            raise Failed(f"points outside the rectangle changed: {outside}")
        if self.client.fetch(f"/api/media/generated/{number}", limit=MAX_PICTURE) != before:
            raise Failed("the first picture is not what it was")
        change["held"] = True

    def paid(self, provider: str, model: str) -> None:
        step = self.step(f"a paid picture from {provider}", made_by=provider, model=model or "the service's usual one")
        self.picture(step, prompt=PROMPT, cloud=True, backend=provider, **({"model": model} if model else {}))
        step["held"] = True

    def video(self, provider: str) -> None:
        step = self.step(f"a paid video from {provider}", made_by=provider)

        def read(number):
            tasks = self.client.get("/autonomy/tasks?limit=200")["tasks"]
            task = next((task for task in tasks if task["id"] == number), None)
            if task is None:
                raise Failed(f"task {number} is not in the queue any more")
            state = {"blocked": "awaiting_approval", "approved": "queued", "running": "generating"}.get(task["status"], task["status"])
            return state, None if state in WAITING else task

        task = self.follow(step, self.ask(step, kind="video", cloud=True, prompt=PROMPT, duration=5), read)
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        step["state"] = result.get("status") or task["status"]
        made = (result.get("result") or {}).get("result") or {}
        if step["state"] != "ok" or not made.get("catalog_id"):
            raise Failed(f"the video ended as “{step['state']}”: {result.get('reason') or 'no video'}")
        data = self.client.fetch(f"/api/artifacts/{made['catalog_id']}/blob", limit=MAX_VIDEO)
        step.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), mime=made.get("mime"),
                    cost_usd={key: value for key, value in (result.get("cost") or {}).items() if key in ("usd", "reported_usd")})
        if len(data) != made.get("bytes"):
            raise Failed("the file is not as long as the hub says")
        step["held"] = True


def open_picture(data: bytes):
    from PIL import Image

    try:
        picture = Image.open(io.BytesIO(data))
        picture.load()
    except (OSError, ValueError, SyntaxError) as exc:
        raise Failed(f"the file is not a whole picture ({type(exc).__name__})") from None
    return picture


def changed_outside(before: bytes, after: bytes) -> list[int] | None:
    """The box around the changed points outside REGION, or None."""
    from PIL import Image, ImageChops

    pictures = [open_picture(data).convert("RGBA") for data in (before, after)]
    if pictures[0].size != pictures[1].size:
        return [0, 0, *pictures[1].size]
    box = (REGION["x"], REGION["y"], REGION["x"] + REGION["width"], REGION["y"] + REGION["height"])
    for picture in pictures:
        picture.paste(Image.new("RGBA", (REGION["width"], REGION["height"])), box)
    found = [channel.getbbox() for channel in ImageChops.difference(*pictures).split()]
    return next((list(box) for box in found if box), None)


def main(argv: list[str] | None = None, *, client: HubClient | None = None, say=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog="Every picture waits for your yes.")
    parser.add_argument("--no-local", action="store_true", help="leave out the picture and the change on this computer")
    parser.add_argument("--provider", default="", help="also one paid picture from this service, e.g. openai, fal, xai")
    parser.add_argument("--model", default="", help="the service's model; its usual one when left out")
    parser.add_argument("--video", action="store_true", help="also one paid video from the service chosen for videos")
    parser.add_argument("--receipt", type=Path, help="write the receipt to this file")
    parser.add_argument("--wait", type=float, default=1800, help="seconds to wait for each yes and its result (1800)")
    parser.add_argument("--poll", type=float, default=2.0, help=argparse.SUPPRESS)
    asked = parser.parse_args(argv)

    def cannot(why: str) -> int:
        say(f"Not started: {why}")
        return 2

    if asked.no_local and not asked.provider and not asked.video:
        return cannot("nothing is left to check.")
    try:
        client = client or HubClient.from_env()
        media = client.get("/api/media")
    except HubError as exc:
        return cannot(str(exc))
    local, chosen = media.get("local_image") or {}, (media.get("cloud_video") or {}).get("provider") or ""
    if not asked.no_local and not local.get("configured"):
        return cannot(f"pictures on this computer are not set up ({local.get('reason') or 'no reason given'}). "
                      "docs/LOCAL_IMAGE_SETUP.md says how.")
    if asked.video and not chosen:
        return cannot("no service is chosen for videos. docs/video-generation.md says how.")

    run, outcome = Run(client, wait=asked.wait, poll=asked.poll, say=say), 0
    try:
        if not asked.no_local:
            run.local(local)
        if asked.provider:
            run.paid(asked.provider, asked.model)
        if asked.video:
            run.video(chosen)
    except Failed as exc:
        outcome, run.steps[-1]["why"] = 1, str(exc)
        say(f"  did not hold: {exc}")
    except NoAnswer as exc:
        outcome, run.steps[-1]["why"] = 3, f"stopped waiting: {exc}"
        say(f"  stopped waiting: {exc}. A yes still counts: the hub makes the picture, and this receipt does not have it.")
    except HubError as exc:
        outcome, run.steps[-1]["why"] = 1, plain(exc)
        say(f"  did not hold: {plain(exc)}")
    receipt = json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), "held": outcome == 0, "steps": run.steps}, indent=2)
    if asked.receipt:
        asked.receipt.write_text(receipt + "\n", encoding="utf-8")
        say(f"Receipt: {asked.receipt}")
    else:
        say(receipt)
    say("All checks held." if outcome == 0 else "Not all checks held.")
    return outcome


if __name__ == "__main__":
    raise SystemExit(main())
