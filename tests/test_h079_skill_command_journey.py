"""H079 — one skill's command from the folder on disk to its removal, for the agent it belongs to.

Nothing sets the loader's list by hand: the folder is read from disk, the owner approves it, the chat lists
it and runs it, and the folder's removal takes the command away.
"""
import shutil

import pytest

from agents.core import settings_db
from agents.core.skills import loader as loader_mod
from agents.core.skills.approval import SkillApprovalStore
from tests.test_h026_skill_bundles import _answered, _hub, _say, isolated  # noqa: F401

BODY = "Water the ferns before the roses."


@pytest.fixture
def garden(tmp_path, monkeypatch):
    """A hub with two agents and the real loader over a folder that holds one skill for athena."""
    orch, seen = _hub(tmp_path, monkeypatch)
    other = type(orch.agents["athena"])("friday", {}, orch.llm_router)
    other.soul, other._checkpoint_manager = {"content": "identity"}, orch.checkpoints
    other._gen_params = lambda route: (512, 0)
    orch.agents["friday"] = other
    folder = loader_mod._user_skills_dir() / "garden-notes"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: Garden Notes\ndescription: what to water\nagents: [athena]\n---\n{BODY}\n", encoding="utf-8")
    orch.skills = loader_mod.SkillLoader(approval_store=SkillApprovalStore(tmp_path / "approvals.json"))
    orch.skills.discover()
    yield orch, seen, folder
    orch.checkpoints.close()


async def listed(orch, agent=None, *, by="/commands", **turn) -> bool:
    text = ""
    for page in range(1, 9):
        reply, _ = await _say(orch, f"{by} {page}", agent_override=agent, **turn)
        text += reply
        if "End of command list." in reply:
            return "/garden-notes — skill" in text or "/garden_notes — skill" in text
    raise AssertionError(text)


@pytest.mark.parametrize("stream", [False, True])
async def test_a_skill_command_from_the_folder_to_its_removal(garden, stream):
    orch, seen, folder = garden
    assert await listed(orch, "athena", stream=stream)
    reply, _ = await _say(orch, "/garden-notes and what about today?", agent_override="athena", stream=stream)
    assert _answered(reply) and len(seen.sent) == 1
    assert BODY in seen.sent[0] and "and what about today?" in seen.sent[0]

    assert not await listed(orch, "friday", stream=stream), "the list offers what this agent then refuses"
    reply, _ = await _say(orch, "/garden-notes today", agent_override="friday", stream=stream)
    assert "Nothing was sent to the model" in reply and len(seen.sent) == 1

    assert await listed(orch, stream=stream), "with nobody addressed the hub finds the agent it belongs to"
    reply, _ = await _say(orch, "/garden-notes today", stream=stream)
    assert _answered(reply) and BODY in seen.sent[1]

    settings_db.put_category("commands", {"user_allowed_commands": {"web": {"dm": ["commands"]}}})
    guest, _ = await _say(orch, "/commands", admin=False, stream=stream)
    assert "garden" not in guest, "a guest is told nothing of the owner's skills"
    shutil.rmtree(folder)
    reloaded, _ = await _say(orch, "/reload-skills")
    assert "Garden Notes" not in orch.skills.skills, reloaded
    assert not await listed(orch, "athena", stream=stream)
    reply, _ = await _say(orch, "/garden-notes today", agent_override="athena", stream=stream)
    assert reply.startswith("Unknown command /garden-notes.") and len(seen.sent) == 2


async def test_the_list_is_for_the_recipient_shown_on_the_desktop_and_through_an_alias(garden, monkeypatch):
    orch, _seen, _folder = garden
    monkeypatch.setattr("agents.core.chat_cloud_history.selected_agent", lambda: "friday")
    assert not await listed(orch)
    monkeypatch.setattr("agents.core.chat_cloud_history.selected_agent", lambda: "athena")
    assert await listed(orch)
    settings_db.put_category("commands", {"quick_commands": {"cmds": {"type": "alias", "target": "/commands"}}})
    assert await listed(orch, "athena", by="/cmds") and not await listed(orch, "friday", by="/cmds")
