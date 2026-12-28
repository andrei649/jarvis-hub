"""H349 — a skill the model is served in full is a view and a use, counted apart.

Hermes's ``skill_view`` bumps both ``view_count`` and ``use_count`` in its usage sidecar
(an instruction-only skill is put to work by reading it), and its repeat-load dedup answers
a skill the session already holds with a short stub instead. The frozen H349 sentence asks
the same of Nerva: a ``skill_view`` served in full records a view and a use; the repeat
pointer (H326, ``already_loaded``) is a view only; a refusal counts nothing; running a
skill's command is a use only. The two counters are separate fields of the row and both
survive a restart of the store.

Everything runs the real loader, the real skill tools behind a ToolRPC server and a real
``SkillUsageStore`` on a temp file, read back from disk.
"""

from __future__ import annotations

import asyncio
import contextvars
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli.nerva import _skill_usage_suffix  # noqa: E402
from agents.core import settings_db  # noqa: E402
from agents.core.skills import loader as loader_mod  # noqa: E402
from agents.core.skills.loader import SkillLoader  # noqa: E402
from agents.core.skills.tools import LEDGER, TOOL_VIEW, bind_transcript, register_skill_tools  # noqa: E402
from agents.core.skills.usage import SkillUsageStore, usage_summary  # noqa: E402
from agents.core.tool_rpc import ToolRPCServer  # noqa: E402


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    """One Markdown skill from outside the product, a real loader and a real sidecar."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    root = tmp_path / "skills"
    folder = root / "ref"
    (folder / "references").mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(b"---\nname: ref\ndescription: ref helper\n---\nStep one.\nStep two.\n")
    (folder / "references" / "api.md").write_bytes(b"api notes\n")
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", root)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    LEDGER._sessions.clear()
    loader = SkillLoader()
    loader.discover()
    sidecar = tmp_path / "usage.json"
    store = SkillUsageStore(sidecar)
    loader.attach_usage(store)
    server = ToolRPCServer()
    register_skill_tools(server, loader=lambda: loader, session_id=lambda: "web-349",
                         posture=lambda: "operator/owner", origin=lambda: "hud")
    yield loader, store, sidecar, server
    LEDGER._sessions.clear()


def _view(server, args):
    reply = asyncio.run(server.handle({"tool": TOOL_VIEW, "args": args}, actor="friday"))
    assert reply["ok"] is True, reply
    return reply["result"]


def _counts(store, name="ref"):
    rec = store.get(name)
    return rec["view_count"], rec["use_count"]


def _on_disk(sidecar, name="ref"):
    """The row as a fresh store reads it from the file: what the next start sees."""
    rec = SkillUsageStore(sidecar).get(name)
    return rec["view_count"], rec["use_count"]


def test_a_view_served_in_full_is_a_view_and_a_use_and_both_persist(hub):
    loader, store, sidecar, server = hub
    assert _counts(store) == (0, 0)
    for refused in ({"name": "nope"}, {"name": "ref", "file": "../escape.md"},
                    {"name": "ref", "file": "references/missing.md"}):
        assert _view(server, refused)["ok"] is False, refused
    assert _counts(store) == (0, 0)                 # a refusal is neither a view nor a use

    whole = _view(server, {"name": "ref"})
    assert whole["ok"] is True and "Step one." in whole["body"]
    rec = store.get("ref")
    assert (rec["view_count"], rec["use_count"]) == (1, 1)
    # One write moved both counters: they carry the same moment.
    assert rec["last_used_at"] and rec["last_used_at"] == rec["last_viewed_at"]

    linked = _view(server, {"name": "ref", "file": "references/api.md"})
    assert linked["ok"] is True and linked["content"] == "api notes\n"
    assert _counts(store) == (2, 2)
    assert _on_disk(sidecar) == (2, 2)

    # The owner's views of it: the separate counters, and "used" instead of "never used".
    summary = usage_summary(store, "ref")
    assert (summary["view_count"], summary["use_count"], summary["patch_count"]) == (2, 2, 0)
    assert _skill_usage_suffix(summary).startswith(" · used 2×")


def test_the_repeat_pointer_is_a_view_but_not_a_use(hub):
    loader, store, sidecar, server = hub
    turn = contextvars.copy_context()
    turn.run(bind_transcript, "system", "prompt")          # a tool loop, as the turn binds it

    first = turn.run(_view, server, {"name": "ref"})
    assert "body" in first and "already_loaded" not in first
    assert _counts(store) == (1, 1)

    again = turn.run(_view, server, {"name": "ref"})
    assert again["already_loaded"] == "this_turn" and "body" not in again
    assert _counts(store) == (2, 1)                 # looked at again; nothing new was put to work

    reloaded = turn.run(_view, server, {"name": "ref", "reload": True})
    assert "body" in reloaded and "already_loaded" not in reloaded
    assert _counts(store) == (3, 2)
    assert _on_disk(sidecar) == (3, 2)


def test_running_a_command_is_a_use_and_not_a_view(hub):
    loader, store, sidecar, server = hub
    skill = loader.skills["ref"]

    async def ping(args):
        return "pong"

    skill.register_command("ping", ping)
    assert asyncio.run(skill.execute("ping")) == "pong"
    assert _counts(store) == (0, 1)
    _view(server, {"name": "ref"})
    assert _counts(store) == (1, 2)
    assert _on_disk(sidecar) == (1, 2)
