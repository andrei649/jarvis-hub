"""H057 — the menus the running hub gives Telegram, and what each name in them does when it is sent back.

The hub boots as it ships, with a bot token: its own wiring builds the adapter, the gateway and the commands.
Only Telegram's side is a stand-in (every request the adapter makes, and the updates it is handed) and the
model. Slack and Discord left the product on 2026-11-25; Telegram is the one chat platform there is.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.core import settings_db
from agents.core.channels import telegram as telegram_mod

OWNER = 4242
SKILL = """---
name: {name}
description: {about}
---
{body}
"""


class Telegram:
    """Telegram's side of the wire: what the bot sent, and the messages it is handed next."""

    def __init__(self):
        self.menus, self.sent, self.updates, self._id = {}, [], [], 0
        self.changed = threading.Condition()

    async def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content or b"{}") if "json" in request.headers.get("content-type", "") else {}
        result = True
        if method == "getMe":
            result = {"id": 999, "is_bot": True, "username": "nerva_bot"}
        elif method == "getUpdates":
            with self.changed:
                result = [u for u in self.updates if u["update_id"] >= int(request.url.params.get("offset") or 0)]
            if not result:
                await asyncio.sleep(0.1)
        elif method == "setMyCommands":
            with self.changed:
                scope = body.get("scope") or {"type": "default"}
                self.menus[scope.get("chat_id", scope["type"])] = body["commands"]
                self.changed.notify_all()
        elif method == "sendMessage":
            with self.changed:
                self.sent.append(body)
                self.changed.notify_all()
            result = {"message_id": len(self.sent)}
        return httpx.Response(200, json={"ok": True, "result": result})

    def say(self, text, wanted=lambda reply: True):
        """The owner writes *text* to the bot; the reply that fits."""
        with self.changed:
            before = len(self.sent)
            self._id += 1
            self.updates.append({"update_id": self._id, "message": {
                "message_id": self._id, "date": int(time.time()), "text": text, "from": {"id": OWNER},
                "chat": {"id": OWNER, "type": "private"}}})
            assert self.changed.wait_for(lambda: any(wanted(m["text"]) for m in self.sent[before:]), 15), \
                (text, self.sent[before:])
            return next(m["text"] for m in self.sent[before:] if wanted(m["text"]))


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web
    from agents.core.skills import bundles
    from agents.core.skills import loader as loader_mod
    from tests.golden_harness import FAKE_MODEL, FakeBackend

    root, patch, api = tmp_path_factory.mktemp("h057"), pytest.MonkeyPatch(), Telegram()
    skills = root / "skills"
    # A skill of its own name, one that shares its name with a bundle, and one that is named like a command.
    for name in ("Garden Notes", "Morning", "Pause"):
        folder = skills / name.lower().replace(" ", "-")
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(SKILL.format(name=name, about=f"about {name}", body=f"BODY OF {name}"), encoding="utf-8")
    patch.setattr(loader_mod, "_user_skills_dir", lambda: skills)
    patch.setattr(bundles, "bundles_dir", lambda: root / "bundles")
    patch.setenv("TELEGRAM_BOT_TOKEN", "4242:synthetic")
    patch.setenv("TELEGRAM_ALLOWED_USER_IDS", str(OWNER))
    patch.setenv("JARVIS_LLM_WARMUP", "0")
    real, model = httpx.AsyncClient, FakeBackend()
    patch.setattr(telegram_mod.httpx, "AsyncClient", lambda *a, **kw: real(transport=httpx.MockTransport(api)))
    settings_db.put_category("autonomy", {"owner_chat_id": str(OWNER)})
    settings_db.put_category("commands", {"quick_commands": {
        "tend": {"type": "alias", "target": "/version"}, "pause": {"type": "alias", "target": "/version"}}})
    bundles.save("Morning", ["Garden Notes"], description="what I read at breakfast")
    with TestClient(web.app) as client:
        router = web.orch.llm_router

        async def detect():
            router._backend, router._backend_name, router._detected_model = model, "fake-local", FAKE_MODEL
            router._local_model, router._local_available = FAKE_MODEL, True
            router._ollama_available = router._cloud_available = router._claude_available = False
            router._served_models_known = False   # an empty list left by another file would make it look again

        client.portal.call(detect)
        api.model, api.orch = model, web.orch
        with api.changed:
            assert api.changed.wait_for(lambda: {"default", OWNER} <= set(api.menus), 30), api.menus
        yield api
    settings_db.put_category("autonomy", {"owner_chat_id": ""})
    settings_db.put_category("commands", {"quick_commands": {}})
    patch.undo()


def menu(hub, scope):
    rows = hub.menus[scope]
    shown = {row["command"]: row["description"] for row in rows}
    assert len(shown) == len(rows) <= 100, "a name is in the menu once, and Telegram takes at most a hundred"
    assert all(re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name) and 0 < len(about) <= 256 for name, about in shown.items())
    return shown


def test_the_hub_gives_everyone_the_guests_menu_and_the_owner_every_kind_of_command(hub):
    registry, mine = hub.orch.commands, menu(hub, OWNER)
    assert set(menu(hub, "default")) == {"help", "whoami"}
    built_in = {command.name for command in registry.commands() if command.requires_args is not True}
    assert built_in & set(mine) == {name for name in built_in if re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name)}
    assert mine["tend"] == "Quick command" and mine["morning"] == "what I read at breakfast"
    assert mine["garden_notes"] == "about Garden Notes"
    # A quick command and a skill are called pause as well: the built-in one is what the menu shows.
    assert mine["pause"] == registry.get("pause").description


def test_a_name_from_the_menu_reaches_what_the_menu_says_built_in_first_then_quick_bundle_and_skill(hub):
    version = hub.say("/version")
    assert version.startswith("Nerva ")
    assert hub.say("/pause").startswith("Emergency stop engaged"), "not the quick command, nor the skill"
    hub.say("/resume")
    assert hub.say("/tend") == version, "the quick command stands for /version"
    assert hub.model.calls == [], "none of these is a question for the model"

    def asked(text):
        hub.say(text, lambda reply: reply.startswith("Certainly"))
        call = hub.model.calls[-1]
        return call["system"] + call["prompt"]

    seen = asked("/morning")                     # the bundle, not the skill of the same name
    assert "BODY OF Garden Notes" in seen and "BODY OF Morning" not in seen
    seen = asked("/garden_notes what now")
    assert "BODY OF Garden Notes" in seen and "what now" in seen
    assert len(hub.model.calls) == 2
    unknown = hub.say("/nothing_here")
    assert unknown.startswith("Unknown command /nothing_here.") and len(hub.model.calls) == 2


def test_every_name_the_owner_is_offered_is_one_the_chat_knows(hub):
    from agents.core import quick_commands
    from agents.core.skills import bundles, slash_load

    orch = hub.orch
    for name in menu(hub, OWNER):
        assert (orch.commands.get(name) or quick_commands.named(name) or bundles.get(name)
                or slash_load.resolve(f"/{name}", orch.skills, taken=orch._command_name_taken)), name
