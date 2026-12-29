"""H338: skills found on disk answer to their own slash name, stack, and preload for a terminal conversation.

One hub with the real loader over real folders. The terminal is ``nerva chat`` with its real client; only
the socket between the two and the model behind the hub are replaced.
"""
import asyncio
import io
import json
from urllib.error import HTTPError

import httpx
import pytest

from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_OK, Context, main
from agents.core import settings_db
from agents.core.skills import loader as loader_mod
from agents.core.skills.approval import SkillApprovalStore
from tests.test_h026_skill_bundles import _TOKEN, _hub, isolated  # noqa: F401

BODIES = {"Outline Notes": "Write three headings before any sentence.",
          "Edit Prose": "Cut every adverb.",
          "Check Facts": "Name the source of each number."}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """The hub and a way to run one ``nerva`` command line against it."""
    from agents import web

    orch, seen = _hub(tmp_path, monkeypatch)
    for name, body in BODIES.items():
        folder = loader_mod._user_skills_dir() / name.lower().replace(" ", "-")
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: writing\n---\n{body}\n", encoding="utf-8")
    orch.skills = loader_mod.SkillLoader(approval_store=SkillApprovalStore(tmp_path / "approvals.json"))
    orch.skills.discover()
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)

    async def nerva(*argv, typed=""):
        loop = asyncio.get_running_loop()
        transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 5000))

        async def send(request):
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080") as http:
                return await http.request(request.get_method(), request.full_url, content=request.data,
                                          headers=dict(request.header_items()))

        def opener(request, **_kwargs):
            answer = asyncio.run_coroutine_threadsafe(send(request), loop).result(60)
            if answer.status_code >= 400:
                raise HTTPError(request.full_url, answer.status_code, "", {}, io.BytesIO(answer.content))
            return io.BytesIO(answer.content)

        out, err = io.StringIO(), io.StringIO()
        context = Context(environ={"NERVA_HUB_URL": "http://127.0.0.1:8080", "JARVIS_ADMIN_TOKEN": _TOKEN},
                          client_factory=lambda env: HubClient.from_env(env, opener=opener),
                          out=out, err=err, inp=io.StringIO(typed))
        code = await asyncio.to_thread(main, list(argv), context=context)
        return code, out.getvalue() + err.getvalue()

    yield orch, seen, nerva
    orch.checkpoints.close()


def _loaded(prompt):
    return [name for name in sorted(BODIES, key=lambda n: prompt.find(BODIES[n])) if BODIES[name] in prompt]


async def test_names_from_the_folder_stack_and_preload_over_the_terminal(desk):
    orch, seen, nerva = desk

    # Registered by the loader alone: no list was written by hand.
    listed = ""
    for page in range(1, 9):
        code, text = await nerva("chat", "--agent", "athena", f"/commands {page}")
        assert code == EXIT_OK, text
        listed += text
        if "End of command list." in text:
            break
    assert all(f"/{slug} — skill" in listed for slug in ("outline-notes", "edit-prose", "check-facts")), listed

    # Stacked: both procedures in the order typed, and only the rest of the line is the instruction.
    code, text = await nerva("chat", "--agent", "athena", "/edit-prose /outline-notes Describe the harbour")
    assert code == EXIT_OK, text
    assert _loaded(seen.sent[-1]) == ["Edit Prose", "Outline Notes"]
    assert "User instruction: Describe the harbour" in seen.sent[-1]

    # Preloaded: each turn asks for them again, and the message stays what was typed.
    for turn in ("Describe the station", "And the market"):
        code, text = await nerva("chat", "--agent", "athena", "-s", "check-facts,outline-notes", turn)
        assert code == EXIT_OK, text
        assert _loaded(seen.sent[-1]) == ["Check Facts", "Outline Notes"] and turn in seen.sent[-1]
    code, text = await nerva("chat", "--agent", "athena", "Thank you")
    assert code == EXIT_OK and "Name the source" not in seen.sent[-1], "a turn that asks for nothing loads nothing"

    # What was saved is what was typed, in the history and in the title.
    kept = json.dumps(await orch.memory.get_history("s"), ensure_ascii=False)
    assert "/edit-prose /outline-notes Describe the harbour" in kept and "And the market" in kept
    assert orch.checkpoints.session_title("s")["title"] == "Describe the station"
    assert not any(body in kept for body in BODIES.values())


async def test_one_unavailable_member_refuses_the_whole_stack_and_the_whole_preload(desk):
    _orch, seen, nerva = desk
    settings_db.put_category("skills", {"disabled": ["Check Facts"]})
    for argv in (("/edit-prose /gone-away go",), ("-s", "edit-prose,gone-away", "go"),
                 ("/edit-prose /check-facts go",), ("-s", "edit-prose,check-facts", "go")):
        _code, text = await nerva("chat", "--agent", "athena", *argv)
        assert "nothing was sent to the model" in text and seen.sent == [], (argv, text)
