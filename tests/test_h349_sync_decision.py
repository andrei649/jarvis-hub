"""H349 — what a skill was used for decides whether it goes along to the owner's other devices.

Two hubs with homes of their own, a real loader, the real counters on disk and the real
encrypted push through a shared folder. A use is counted by running a skill's command and a
view by the owner loading a skill into a chat, as the hub itself counts them.
"""

from __future__ import annotations

import asyncio
import contextvars
import json

import pytest

from agents.core import settings_db
from agents.core.e2e_sync import E2ESync
from agents.core.skills.tools import LEDGER, TOOL_VIEW, bind_transcript, register_skill_tools
from agents.core.skills.usage import SkillUsageStore
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h345_skill_mirror import SKILL, Hub, hubs  # noqa: F401


class Counting(Hub):
    """A hub whose skills are counted, as the orchestrator wires them."""

    def start(self):
        super().start()
        store = self.orch.skill_usage = SkillUsageStore(self.home / "learning" / "skill_usage.json")
        self.orch.skills.attach_usage(store)
        self.orch.e2e_sync = E2ESync(usage=lambda: self.orch.skill_usage)
        return self

    def add(self, name):
        self.write(name, {"SKILL.md": SKILL.format(name=name)})
        self.orch.skills._load_skill(self.skills / name)

    def use(self, name):
        """One of its commands runs."""
        skill = self.orch.skills.skills[name]

        async def ping(args):
            return "pong"

        skill.register_command("ping", ping)
        assert asyncio.run(skill.execute("ping")) == "pong"

    def read(self, name):
        """The owner loads it into a chat; nothing of it ran."""
        self.orch.skills.note_usage(name, "view")

    def shown_to_the_model(self, name):
        """The model reads it whole, to work by it."""
        server = ToolRPCServer()
        register_skill_tools(server, loader=lambda: self.orch.skills, session_id=lambda: "web-1",
                             posture=lambda: "operator/owner", origin=lambda: "hud")
        turn = contextvars.copy_context()
        turn.run(bind_transcript, "system", "prompt")
        ask = {"tool": TOOL_VIEW, "args": {"name": name}}
        first = turn.run(asyncio.run, server.handle(ask, actor="friday"))
        assert first["ok"], first
        return first

    def decisions(self):
        return {row["skill"]: row for row in self.ok("GET", "/api/sync")["skill_decisions"]}


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    """A skill runs only while its switches can be read, so each test has settings of its own."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")


@pytest.fixture
def pair(tmp_path, monkeypatch, hubs):  # noqa: F811
    LEDGER._sessions.clear()
    yield Counting(tmp_path, monkeypatch, "study"), hubs[1]
    LEDGER._sessions.clear()


def _sent(pushed):
    return sorted(row["skill"] for row in pushed["skills_sent"])


def test_a_used_skill_goes_along_and_one_only_read_stays(pair):
    desk, laptop = pair
    for name in ("brief", "atlas", "drawer"):
        desk.add(name)
    desk.use("brief")
    desk.read("atlas")
    assert {name: row["reason"] for name, row in desk.decisions().items()} == dict.fromkeys(
        ("brief", "atlas", "drawer"), "not_chosen"), "nothing goes until the owner asks"
    assert _sent(desk.push()) == []

    answer = desk.ok("PUT", "/api/sync/used-skills", {"enabled": True})
    assert answer["sends"] == ["brief"]
    said = desk.decisions()
    assert (said["brief"]["send"], said["brief"]["why"], said["brief"]["use_count"]) == (True, "it was used on this hub", 1)
    assert (said["atlas"]["send"], said["atlas"]["reason"], said["atlas"]["view_count"]) == (False, "only_read", 1)
    assert said["drawer"]["reason"] == "never_used"
    assert _sent(desk.push()) == ["brief"]
    laptop.pull()
    assert [offer["folder"] for offer in laptop.offers()] == ["brief"], "and it is what arrives, for review"


def test_the_decision_follows_the_counters_through_a_restart_and_a_first_use(pair):
    desk, _ = pair
    desk.add("atlas")
    desk.ok("PUT", "/api/sync/used-skills", {"enabled": True})
    desk.shown_to_the_model("atlas")
    before = desk.decisions()["atlas"]
    assert before["reason"] == "used" and before["use_count"] >= 1, "a skill read whole is put to work"
    desk.start()
    after = desk.decisions()["atlas"]
    assert after == before, "the counts and the owner's answer are on disk"
    assert _sent(desk.push()) == ["atlas"]
    desk.orch.skill_usage.set_state("atlas", "stale")
    assert desk.decisions()["atlas"]["reason"] == "retired" and _sent(desk.push()) == []


def test_the_owners_word_about_one_skill_comes_before_the_counters(pair):
    desk, _ = pair
    for name in ("brief", "atlas"):
        desk.add(name)
    desk.use("brief")
    desk.ok("PUT", "/api/sync/used-skills", {"enabled": True})
    desk.ok("PUT", "/api/sync/skills/brief", {"enabled": False})
    desk.ok("PUT", "/api/sync/skills/atlas", {"enabled": True})
    assert {name: row["reason"] for name, row in desk.decisions().items()} == {
        "brief": "you_refused", "atlas": "you_chose"}
    assert _sent(desk.push()) == ["atlas"]


@pytest.mark.parametrize("marker, reason", [("PENDING_REVIEW", "awaiting_review"), ("ACQUIRED_SANDBOX_ONLY", "sandbox_only")])
def test_a_used_skill_that_a_push_leaves_out_is_not_said_to_go(pair, marker, reason):
    desk, _ = pair
    for name in ("brief", "atlas"):
        desk.add(name)
        desk.use(name)
        (desk.skills / name / marker).write_text("", encoding="utf-8")
    desk.ok("PUT", "/api/sync/skills/atlas", {"enabled": True})
    assert desk.ok("PUT", "/api/sync/used-skills", {"enabled": True})["sends"] == []
    assert {name: (row["send"], row["reason"]) for name, row in desk.decisions().items()} == dict.fromkeys(
        ("brief", "atlas"), (False, reason))
    assert _sent(desk.push()) == []
    for name in ("brief", "atlas"):
        (desk.skills / name / marker).unlink()
    assert {name: row["reason"] for name, row in desk.decisions().items()} == {"brief": "used", "atlas": "you_chose"}
    assert _sent(desk.push()) == ["atlas", "brief"]


def test_no_counter_leaves_the_hub_and_unreadable_counters_send_nothing(pair):
    desk, _ = pair
    desk.add("brief")
    desk.use("brief")
    desk.ok("PUT", "/api/sync/used-skills", {"enabled": True})
    pushed = desk.push()
    other = E2ESync()
    plain = json.dumps([other.decrypt_record(entry) for entry in pushed["manifest"]["entries"]])
    assert "brief" in plain and "use_count" not in plain and "last_used" not in plain

    class Broken:
        def get(self, name):
            raise OSError("no")

    desk.orch.skill_usage = Broken()
    assert desk.decisions()["brief"]["reason"] == "never_used" and _sent(desk.push()) == []


def test_only_the_owner_may_widen_what_is_sent(pair):
    desk, _ = pair
    desk.add("brief")
    assert desk.call("PUT", "/api/sync/used-skills", {"enabled": True}, admin=False).status_code in (401, 403)
    assert desk.ok("GET", "/api/sync")["share_used"] is False


async def test_the_hub_gives_its_sync_the_counters_it_keeps(monkeypatch, tmp_path):
    from tests.golden_harness import make_golden_orchestrator

    orch, _ = await make_golden_orchestrator(monkeypatch, tmp_path)
    assert orch.skill_usage is not None and orch.e2e_sync._usage() is orch.skill_usage
