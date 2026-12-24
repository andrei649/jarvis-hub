"""SW-04: a correction, a removal and a denial hold after the hub is started again.

One hub, as a person runs it, on a throwaway profile, with a model and a small MCP server of its own
on this machine. The model's side is every request it received, the server's side is the file where it
writes each ``tools/call``: neither is Nerva's word for what it did.

The skill tests at the end cover the other ways a file can change, without a hub process.

Saved facts are what **Forget fact** removes. What a chat itself said about them stays in that chat
(``docs/memory-removal.md``), so nobody says the facts aloud here.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from agents.core import maintenance_commands
from agents.core.skills import signing
from tests.platform_marks import make_reparse_link
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal
from tests.test_h331_pending_skill_review import ADMIN, _gen, _no_key, _write, client, hub  # noqa: F401

pytestmark = pytest.mark.timeout(290)   # three starts of a real hub and its worker's own interval

SERVER = Path(__file__).resolve().parent / "support" / "scripted_mcp_server.py"
FACTS = "/api/dashboard/today/entries"
FIRST, CORRECTED = "The spare key is under the blue pot.", "The spare key is on the green bench."
READ, ERASE, APPEND = "ledger_read", "ledger_erase", "ledger_append"
LEARN = "Keep how you water the ferns."


def _tool(name: str, **annotations: bool) -> dict:
    return {"name": name, "description": f"{name} of the trial ledger", "annotations": annotations,
            "inputSchema": {"type": "object", "properties": {"line": {"type": "string"}}}}


class Model(FakeOpenAIServer):
    """Calls the tool it is asked for, once per question, and answers the rest with fixed texts."""

    learned = False

    def tool_choice(self, payload: dict) -> dict | None:
        turn = payload["messages"][max(i for i, m in enumerate(payload["messages"]) if m["role"] == "user"):]
        asked = re.findall(r"Call (ledger_\w+) with (\w+)", str(turn[0]["content"]))   # what was said before too
        if not asked or len(turn) > 1:
            return None
        tool, line = asked[-1]
        call = {"name": f"mcp__ledger__{tool}", "arguments": json.dumps({"line": line})}
        assert call["name"] in [tool["function"]["name"] for tool in payload["tools"]]
        return {"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call_{line}", "type": "function", "function": call}]}}

    def reply(self, system: str, prompt: str) -> str:
        if LEARN not in prompt or self.learned:   # the question stays in the chat's history
            return "Certainly."
        self.learned = True
        return "Noted. [learn:water the ferns|check the soil,pour slowly|fern_watering]"

    def received(self) -> str:
        """Everything it was sent since the last time, as one text."""
        sent, self.requests[:] = [row["body"] for row in self.requests], []
        assert any(body.get("messages") for body in sent), "the hub asked the model nothing"
        return json.dumps(sent, ensure_ascii=False)


class Rehearsal:
    def __init__(self, hub, model, folder: Path):
        self.hub, self.model, self.calls = hub, model, folder / "calls.jsonl"
        self.command = " ".join(f'"{part.as_posix()}"' for part in (hub.python, SERVER, folder / "tools.json", self.calls))
        (folder / "tools.json").write_text(json.dumps(
            [_tool(READ, readOnlyHint=True), _tool(ERASE), _tool(APPEND)]), encoding="utf-8")

    def ledger(self) -> list[list[str]]:
        """What reached the MCP server, from its own file."""
        rows = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
        return [[row["tool"], row["arguments"]["line"]] for row in map(json.loads, rows)]

    def server(self) -> dict:
        return self.hub.json("GET", "/api/admin/mcp")["servers"][0]

    def say(self, message: str) -> dict:
        return self.hub.json("POST", "/chat", {"message": message})

    def new_chat(self) -> None:
        before = self.say("/whoami")["session_id"]
        assert self.say("/new")["session_id"] != before

    def ask(self, tool: str, line: str) -> list[int]:
        """The model asks for *tool* in a chat. The cards that wait for the owner because of it."""
        return self.say(f"Call {tool} with {line}")["pending_approvals"]

    def allow_once(self, tool: str) -> None:
        """**Allow once** on the MCP page."""
        digest = next(row["definition_digest"] for row in self.server()["tools"] if row["name"] == tool)
        self.hub.json("POST", "/api/admin/mcp/ledger/consent",
                      {"tool": tool, "definition_digest": digest, "duration": "once"})

    def decide(self, card: int, action: str) -> None:
        self.hub.json("POST", f"/autonomy/tasks/{card}/decision", {"action": action})

    def finished(self, *cards: int) -> list[dict]:
        limit = time.monotonic() + 60
        while True:
            rows = {row["id"]: row for row in self.hub.json("GET", "/autonomy/tasks")["tasks"]}
            if all(rows[card]["status"] not in ("blocked", "approved", "running", "pending") for card in cards):
                return [rows[card] for card in cards]
            assert time.monotonic() < limit, (rows, self.hub.last_lines())
            time.sleep(0.3)

    def pending_skills(self) -> list[str]:
        return [row["name"] for row in self.hub.json("GET", "/api/skills/pending")["pending"]]

    def review(self, skill: str) -> dict:
        return self.hub.json("GET", f"/api/skills/pending/{quote(skill)}")

    def approve(self, skill: str, reviewed: dict) -> tuple[int, dict]:
        status, body = self.hub.request("POST", f"/api/skills/{quote(skill)}/approve",
                                        {"expected_fingerprint": reviewed["fingerprint"]})
        return status, json.loads(body)

    def run_skill(self) -> str | None:
        """What the skill's own code answers in a chat, or None when the model answers instead."""
        ran = re.fullmatch(r"\[skill:\w+\] (\w+) . implement logic in fern_watering\(\)",
                           reply := self.say("fern_watering now")["reply"])
        assert ran or reply == "Certainly."
        return ran and ran[1]


@pytest.fixture
def place(tmp_path):
    with Model() as model, rehearsal(tmp_path, model=model, seconds=260) as hub:
        yield Rehearsal(hub, model, tmp_path)


def test_corrections_removals_and_denials_hold_after_the_hub_is_started_again(place):
    hub, model = place.hub, place.model
    hub.start()
    status, refusal = hub.request("POST", FACTS, {"store": "user", "value": FIRST})
    assert status == 400 and json.loads(refusal)["reason"] == "memory_disabled", "off until the owner turns it on"
    for category, values in (("cognition", {"enabled": True}), ("llm", {"tool_loop_enabled": True}),
                             ("system", {"autonomy_tick": 15})):   # the worker looks for approved cards this often
        hub.json("PUT", f"/api/admin/settings/{category}", {"values": values})

    # A fact is saved, reaches the model, and is corrected.
    saved = hub.json("POST", FACTS, {"store": "user", "value": FIRST})["entry"]
    place.say("Good morning.")
    assert FIRST in model.received()
    hub.json("PATCH", f"{FACTS}/{saved['entry_id']}", {"value": CORRECTED})

    # A skill the model proposes is reviewed, approved and run. Then its file is edited.
    place.say(LEARN)
    [skill] = place.pending_skills()
    assert place.run_skill() is None, "it does not run before the review"
    reviewed = place.review(skill)
    assert not reviewed["changed_since_approval"]
    assert place.approve(skill, reviewed)[0] == 200
    assert place.pending_skills() == [] and place.run_skill() == "executed"
    code = hub.data / "skills" / reviewed["folder"] / "main.py"
    code.write_text(code.read_text(encoding="utf-8").replace("executed", "edited"), encoding="utf-8")
    assert place.pending_skills() == [skill], "the edit waits for the owner at once"
    assert place.run_skill() is None, "neither the edited file nor the copy loaded before runs any more"
    assert place.pending_skills() == [skill]
    status, refusal = place.approve(skill, reviewed)
    assert status == 409 and refusal["reason"] == "reviewed_source_changed"

    hub.stop()
    model.requests.clear()
    hub.start()
    place.new_chat()
    place.say("Good evening.")
    sent = model.received()
    assert CORRECTED in sent and FIRST not in sent

    assert place.pending_skills() == [skill]
    assert place.run_skill() is None, "neither the edited file nor the old copy runs"
    again = place.review(skill)
    assert again["changed_since_approval"] and "changed after" in again["review_note"]
    assert "edited" in next(file["text"] for file in again["files"] if file["path"] == "main.py")
    assert place.approve(skill, again)[0] == 200
    assert place.pending_skills() == [] and place.run_skill() == "edited"

    # The MCP server: one read, one write refused, one write allowed once, and what is left revoked.
    seen = hub.json("POST", "/api/admin/mcp/reviews", {"name": "ledger", "command": place.command, "trust": "full",
                                                       "require_tool_consent": True})["review"]
    hub.json("POST", f"/api/admin/mcp/reviews/{seen['id']}/install",
             {"listing": seen["listing"], "tools": [READ, ERASE, APPEND]})
    assert place.server()["require_tool_consent"] is True and place.ledger() == [], "looking calls no tool"
    assert place.ask(READ, "one") == []
    [refused] = place.ask(ERASE, "two")
    place.decide(refused, "reject")
    [allowed] = place.ask(APPEND, "three")
    place.allow_once(APPEND)
    place.decide(allowed, "accept")
    assert place.finished(allowed)[0]["result"]["status"] == "ok"
    reached = [[READ, "one"], [APPEND, "three"]]
    assert place.ledger() == reached
    [waiting] = place.ask(APPEND, "four")   # a card from before the revoke and the restart
    place.allow_once(APPEND)
    assert hub.json("DELETE", f"/api/admin/mcp/ledger/consent?tool={APPEND}")["removed"] == 1
    place.allow_once(ERASE)                  # given and not used: it must not outlive this hub either
    assert place.server()["consent_grants"] == {"once_total": 1, "session_total": 0, "tools": [ERASE]}

    # Forget fact.
    [fact] = [row for row in hub.json("GET", FACTS)["entries"] if row["store"] == "user"]
    assert fact["value"] == CORRECTED
    hub.json("DELETE", f"{FACTS}/{fact['entry_id']}")
    hub.stop()
    model.requests.clear()

    hub.start()
    place.new_chat()
    hub.json("POST", "/api/admin/mcp/ledger/connect", {})
    server = place.server()
    assert server["require_tool_consent"] is True
    assert server["consent_grants"] == {"once_total": 0, "session_total": 0, "tools": []}
    [erase], [append] = place.ask(ERASE, "five"), place.ask(APPEND, "six")
    assert place.ledger() == reached, "asking alone sends nothing"
    # Even when the owner accepts the cards: no server gets a call without a new consent.
    for card in (waiting, erase, append):
        place.decide(card, "accept")
    for card in place.finished(waiting, erase, append):
        assert card["result"]["status"] == "failed" and "consent_required" in card["result"]["error"]
    assert place.ledger() == reached
    kept = {row["id"]: row["status"] for row in hub.json("GET", "/autonomy/tasks")["tasks"]}
    assert kept[refused] == "rejected"

    place.say("Good night.")
    assert place.run_skill() == "edited", "the second approval holds as well"
    hub.stop()   # whatever still ran has ended before the last look
    assert place.ledger() == reached
    sent = model.received()
    assert "Good night." in sent and CORRECTED not in sent and FIRST not in sent
    assert {row["host"] for row in hub.outgoing()} <= {"openaipublic.blob.core.windows.net"}   # the tokenizer's words


def _approved(hub) -> tuple[Path, str]:
    folder, name = _gen(hub)
    assert hub.loader.approve_generated_skill(name, hub.loader.pending_skill_fingerprint(name))
    return hub.root / folder, name


@pytest.mark.parametrize("change", ["code", "steps", "new file", "own signature"])
def test_any_change_of_an_approved_skill_is_listed_for_review_and_does_not_load(hub, client, change):
    folder, name = _approved(hub)
    waiting = lambda: client.get("/api/skills/pending", headers=ADMIN).json()["pending"]   # noqa: E731
    assert waiting() == [] and hub.loader.skills[name].module is not None
    target = folder / {"steps": "SKILL.md", "new file": "extra.py"}.get(change, "main.py")
    target.write_text((target.read_text(encoding="utf-8") if target.exists() else "") + "\n#more\n", encoding="utf-8")
    if change == "own signature":   # without a key anybody can write one that verifies
        signing.sign_skill(folder)
    [row] = waiting()
    assert row["name"] == name and row["changed_since_approval"] is True

    hub.loader.discover()
    loaded = hub.loader.skills[name]
    assert loaded.module is None and not loaded.owner_vouched and hub.loader.catalog_gate(loaded) == "sandboxed"
    assert [row["name"] for row in waiting()] == [name]
    assert f"Pending review (1): {name}" in maintenance_commands._report(maintenance_commands._diff({}, {}), hub.loader)
    fingerprint = client.get(f"/api/skills/pending/{name}", headers=ADMIN).json()["fingerprint"]
    reply = client.post(f"/api/skills/{name}/approve", headers=ADMIN, json={"expected_fingerprint": fingerprint})
    assert reply.status_code == 200 and waiting() == []
    assert hub.loader.skills[name].module is not None


def test_a_change_that_is_taken_back_needs_no_new_review(hub, client):
    folder, name = _approved(hub)
    code = (folder / "main.py").read_bytes()
    (folder / "main.py").write_bytes(code + b"# more\n")
    hub.loader.discover()
    assert hub.loader.skills[name].module is None
    (folder / "main.py").write_bytes(code)
    hub.loader.discover()
    assert hub.loader.skills[name].module is not None
    assert client.get("/api/skills/pending", headers=ADMIN).json()["pending"] == []
    assert client.get(f"/api/skills/pending/{name}", headers=ADMIN).status_code == 404


def test_a_changed_skill_can_be_rejected_like_any_other_that_waits(hub, client):
    folder, name = _approved(hub)
    (folder / "main.py").write_text("raise SystemExit\n", encoding="utf-8")
    assert client.post(f"/api/skills/{name}/discard", headers=ADMIN, json={}).status_code == 200
    assert not folder.exists() and name not in hub.loader.skills
    assert [path.name for path in hub.discarded.rglob("main.py")] == ["main.py"]


def test_a_changed_skill_that_was_renamed_leaves_no_copy_under_its_old_name(hub, client):
    folder, name = _approved(hub)
    steps = folder / "SKILL.md"
    steps.write_text(steps.read_text(encoding="utf-8").replace(name, "Sort Letters"), encoding="utf-8")
    fingerprint = client.get(f"/api/skills/pending/{name}", headers=ADMIN).json()["fingerprint"]
    reply = client.post(f"/api/skills/{name}/approve", headers=ADMIN, json={"expected_fingerprint": fingerprint})
    assert reply.status_code == 200 and hub.loader.skills["Sort Letters"].module is not None
    assert name not in hub.loader.skills


@pytest.mark.parametrize("held", [False, True])
def test_an_approved_skill_whose_folder_was_deleted_waits_for_no_review(hub, client, held):
    folder, name = _approved(hub)
    if held:   # changed and seen by a reload before it was deleted
        (folder / "main.py").write_text("#other\n", encoding="utf-8")
        hub.loader.discover()
        assert hub.loader.skills[name].hold == "changed"
    shutil.rmtree(folder)
    assert client.get(f"/api/skills/pending/{name}", headers=ADMIN).status_code == 404
    assert client.get("/api/skills/pending", headers=ADMIN).json()["pending"] == [], "nothing there to review or discard"


def test_a_link_put_into_an_approved_skill_is_reported_as_waiting_after_a_reload(hub, client, tmp_path):
    folder, name = _approved(hub)
    make_reparse_link(folder / "notes", tmp_path)
    hub.loader.discover()
    assert hub.loader.skills[name].module is None
    assert [row["name"] for row in client.get("/api/skills/pending", headers=ADMIN).json()["pending"]] == [name]
    assert f"Pending review (1): {name}" in maintenance_commands._report(maintenance_commands._diff({}, {}), hub.loader)


def test_a_skill_nobody_approved_is_not_offered_for_review_by_an_edit(hub, client):
    folder = _write(hub, "handmade")
    hub.loader.discover()
    (folder / "SKILL.md").write_bytes((folder / "SKILL.md").read_bytes() + b"More.\n")
    assert client.get("/api/skills/pending", headers=ADMIN).json()["pending"] == []
    assert client.get("/api/skills/pending/handmade", headers=ADMIN).status_code == 404
