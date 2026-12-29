"""A real hub and a model on loopback, for the trial of one piece of work through a crash (SW-03).

``python sw03_hub.py PORT`` makes one installation (tests/support/rehearsal_hub.py: a clone of this
checkout as it is on disk, on a named throwaway profile) and does what the lines of its standard
input say, one JSON answer for each:

* ``start``: the hub on 127.0.0.1:PORT, the same address each time, as a browser tab needs;
* ``kill``: the hub is ended at once, with nothing of it finishing, as a crash or a lost window;
* ``model off`` and ``model on``: the program that serves the local model ends, or starts again;
* ``seen``: what the model server was asked and what left, or tried to leave, this machine.

The model answers from the attached file, writes a reply to a question with ``SLOW`` in it one word
at a time for as long as somebody reads, and answers any other question at once.

When its input closes, also because the spec was killed, the hub ends and the clone is removed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from tests.support.fake_openai_server import FakeOpenAIServer  # noqa: E402
from tests.support.rehearsal_hub import RehearsalHub, free_port, rehearsal  # noqa: E402

SECONDS = 540.0   # for all of it; the spec's own limit is shorter
SLOW = "Write slowly"
WARM_UP = "."
NOT_A_KEY = "synthetic-value-for-the-trial-0000000000"   # with one, the hub could try a cloud model
QUESTION = re.compile(r".*\nUser: (.*?)\nRespond as ", re.DOTALL)   # the last one: earlier ones are the conversation
AMOUNT = re.compile(r"^(\w+): (\d+)$", re.MULTILINE)


def question(prompt: str) -> str:
    """What is asked now, without what the hub puts around it. Another request (a title) as it is."""
    found = QUESTION.match(prompt)
    return found[1] if found else prompt


class Model(FakeOpenAIServer):
    """Adds up the amounts of the attached file, so its answer shows that the file arrived."""

    def reply(self, system: str, prompt: str) -> str:
        amounts = [(name, int(value)) for name, value in AMOUNT.findall(question(prompt))]
        if amounts:
            listed = "\n".join(f"- {name}: {value}" for name, value in amounts)
            return f"# Monthly costs\n\n{listed}\n\nTotal: {sum(value for _, value in amounts)}"
        return f"A short answer to: {question(prompt).splitlines()[0][:120]}"

    def stream_chunks(self, prompt: str, reply: str, model: str, completion_id: str) -> Iterator[dict]:
        if SLOW not in question(prompt):
            yield from super().stream_chunks(prompt, reply, model, completion_id)
            return
        base = {"id": completion_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        for number in range(1, 2000):
            yield {**base, "choices": [{"index": 0, "delta": {"content": f"word{number} "}, "finish_reason": None}]}
            if self.stopping.wait(0.1):
                raise BrokenPipeError   # the model's own program ended

    def seen(self) -> dict:
        """The question of every completion, and the number of other requests. What the hub sends by
        itself when it starts, a dot to have the model loaded, is not a question."""
        rows = [row["body"] for row in self.requests if row["path"] == "/v1/chat/completions"]
        questions = [next((str(message.get("content")) for message in reversed(body.get("messages") or [])
                           if message.get("role") == "user"), "") for body in rows]
        return {"questions": [question(text) for text in questions if text != WARM_UP],
                "others": len(self.requests) - len(rows)}


def main() -> None:
    port = int(sys.argv[1])
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    with tempfile.TemporaryDirectory(prefix="nerva-sw03-", ignore_cleanup_errors=True) as folder:
        # A hub that is ended at once leaves its own temporary folders: they go with this one.
        os.environ.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), folder))
        with Model(port=free_port()) as model, rehearsal(Path(folder), model=model, seconds=SECONDS) as hub:
            with (hub.data / ".env").open("a", encoding="utf-8") as env:
                env.write(f"GEMINI_API_KEY={NOT_A_KEY}\nANTHROPIC_API_KEY={NOT_A_KEY}\n")
            serve(hub, model, port)


def serve(hub: RehearsalHub, model: Model, port: int) -> None:
    for line in iter(sys.stdin.readline, ""):
        answer: dict = {}
        match line.strip():
            case "start":
                hub.start(port=port)
                answer = {"token": hub._token}
            case "kill":
                hub.kill()
            case "model off":
                model.stop()
            case "model on":
                model.start()
            case "seen":
                answer = {**model.seen(), "outgoing": hub.outgoing()}
            case other:
                raise SystemExit(f"not a command of this trial: {other!r}")
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
