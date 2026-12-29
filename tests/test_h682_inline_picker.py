"""H682: any command or skill is found from Telegram, also one the command menu has no room for.

The hub boots as it ships, with 130 skills installed, so its owner's menu is full. Telegram's side of the
wire is a stand-in: it hands the bot what a person types after the bot's name in any chat (``inline_query``)
and keeps what the bot answers. A tapped result comes back as an ordinary message.
"""
from __future__ import annotations

import asyncio
import itertools
import threading

import pytest

from agents.core import settings_db
from tests.telegram_hub import GUEST, OWNER, _updates, booted, words

SKILLS = 130
BLOCKED, STRANGER = 6161, 7171
SKILL = "---\nname: {name}\ndescription: {about}\n---\nBODY OF {name}\n"
_queries = itertools.count(1)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents.core.channels import telegram as telegram_mod
    from agents.core.skills import bundles
    from agents.core.skills import loader as loader_mod

    root, patch = tmp_path_factory.mktemp("h682"), pytest.MonkeyPatch()
    skills = root / "skills"
    described = {f"zeta-{n}": f"what number {n} is for" for n in range(SKILLS)}
    described["orchard"] = "prune the apple trees"
    described["sprinkler"] = "opened with sk-ant-api03-" + "A1b2C3d4" * 12
    (skills / "twin").mkdir(parents=True)       # /twin names this one by its folder, the next by its name
    (skills / "twin" / "SKILL.md").write_text(SKILL.format(name="elder", about="one of two"), encoding="utf-8")
    for name, about in {**described, "twin": "two of two"}.items():
        folder = "younger" if name == "twin" else name
        (skills / folder).mkdir(parents=True)
        (skills / folder / "SKILL.md").write_text(SKILL.format(name=name, about=about), encoding="utf-8")
    patch.setattr(loader_mod, "_user_skills_dir", lambda: skills)
    patch.setattr(bundles, "bundles_dir", lambda: root / "bundles")
    patch.setattr(telegram_mod, "_backoff_sleep", lambda _delay: asyncio.sleep(0))
    bundles.save("Morning", ["orchard"], description="what I read at breakfast")
    try:
        with booted(root) as api:
            api.adapter._pairing.block("telegram", str(BLOCKED))
            with api.changed:
                assert api.changed.wait_for(lambda: {"default", OWNER} <= set(api.menus), 30)
            yield api
    finally:
        patch.undo()


def typed(hub, query, *, sender=OWNER, offset="", before=()):
    """*sender* types *query* after the bot's name, in whatever chat; what the bot offers them."""
    with hub.changed:
        asked = f"q{next(_queries)}"
        hub.updates.extend(before)
        hub.updates.append(question(asked, query, sender=sender, offset=offset))
        assert hub.changed.wait_for(lambda: answers(hub, asked), 20), hub.calls[-3:]
        [answer] = answers(hub, asked)
        return dict(answer)


def question(asked, query, *, sender=OWNER, offset=""):
    return {"update_id": next(_updates), "inline_query": {
        "id": asked, "from": {"id": sender, "is_bot": False}, "query": query, "offset": offset,
        "chat_type": "private"}}


def answers(hub, asked):
    return [fields for method, fields, _files in hub.calls
            if method == "answerInlineQuery" and fields["inline_query_id"] == asked]


def offered(answer):
    return [row["input_message_content"]["message_text"] for row in answer["results"]]


def every_page(hub, query="", sender=OWNER):
    texts, offset, pages = [], "", 0
    while True:
        answer = typed(hub, query, sender=sender, offset=offset)
        assert len(answer["results"]) <= 50 and len(answer["next_offset"].encode()) <= 64
        texts, offset, pages = texts + offered(answer), answer["next_offset"], pages + 1
        if not offset:
            return texts, pages


def asked_the_model(hub, text):
    hub.send({"text": text}, lambda calls: "Certainly" in words(calls))
    call = hub.model.calls[-1]
    return call["system"] + call["prompt"]


def test_a_skill_past_the_menu_cap_is_found_with_its_arguments_and_runs_when_tapped(hub):
    menu = {row["command"] for row in hub.menus[OWNER]}
    assert len(menu) == 100 and "zeta_99" not in menu, "the menu is full, and this skill is not in it"
    answer = typed(hub, "zeta-99 migrate  auth to OIDC")
    assert offered(answer) == ["/zeta_99 migrate  auth to OIDC"]
    [row] = answer["results"]
    assert row["type"] == "article" and row["description"] == "what number 99 is for"
    assert set(row["input_message_content"]) == {"message_text"}, "no formatting changes what is sent"
    seen = asked_the_model(hub, offered(answer)[0])
    assert "BODY OF zeta-99" in seen and "migrate  auth to OIDC" in seen


def test_pages_of_an_empty_search_hold_every_command_bundle_and_skill_once(hub):
    texts, pages = every_page(hub)
    assert len(texts) == len(set(texts)) and pages == -(-len(texts) // 50) >= 4
    commands = {f"/{command.name}" for command in hub.orch.commands.commands()}
    skills = {f"/zeta_{n}" for n in range(SKILLS)} | {"/orchard", "/sprinkler"}
    assert commands | skills | {"/bundle morning"} <= set(texts)
    # each is something the chat runs; a name two skills answer to is not (the chat refuses it)
    from agents.core.skills import bundles, slash_load

    orch = hub.orch
    for text in texts:
        found = orch.commands.get(text[1:].split()[0]) or slash_load.resolve(
            text, orch.skills, taken=orch._command_name_taken)
        assert found and getattr(found, "problem", "") == "", text
    assert "/elder" in texts and "/twin" not in texts and bundles.get("morning")
    # an offset that is not one the bot gave is the first page, and one past the end has nothing
    first = typed(hub, "")
    for odd in ("-50", "x", "٥٠", "9" * 60):
        assert typed(hub, "", offset=odd)["results"] == first["results"]
    beyond = typed(hub, "", offset="99999")
    assert beyond["results"] == [] and beyond["next_offset"] == ""


@pytest.mark.parametrize("query, first", [
    ("plan", "/plan"),                                      # its own name comes before /planner-like names
    ("/plan migrate auth to OIDC", "/plan migrate auth to OIDC"),
    ("PLAN Keep My Case", "/plan Keep My Case"),
    ("zeta_7", "/zeta_7"),                                  # exact before zeta_70, zeta_71 …
    ("zeta-7", "/zeta_7"),
    ("apple", "/orchard"),                                  # a word of what the skill says it does
    ("morning with eggs", "/bundle morning with eggs"),
    ("estop", "/pause"),                                    # another word the chat takes for /pause
])
def test_the_best_match_of_the_first_word_is_offered_first(hub, query, first):
    assert offered(typed(hub, query))[0] == first


def test_a_plugins_command_and_the_owners_quick_commands_are_offered_and_run_with_their_arguments(hub):
    from agents.core.extensions.command_bindings import ExtensionCommandBindings
    from agents.core.extensions.manifest import ExtensionManifest

    asked = []

    async def forecast(name, ctx):
        asked.append((name, ctx.args))
        return f"Forecast {len(asked)}."

    plugin = ExtensionCommandBindings(hub.orch.commands)        # what puts an installed plugin's commands in the hub
    plugin.install(ExtensionManifest("weather", "1.0.0", ("commands",), (), ("weather_now",), (), (), ()), forecast)
    try:
        settings_db.put_category("commands", {"quick_commands": {
            "Sunny": {"type": "alias", "target": "/weather_now tomorrow"},
            "disk_room": {"type": "exec", "command": "df -h"}}})
        for query, text, ran in (
                ("weather_now  in  Rome", "/weather_now  in  Rome", "in  Rome"),
                ("weather-now in Rome", "/weather_now in Rome", "in Rome"),
                ("sunny in  Rome", "/sunny in  Rome", "tomorrow in  Rome")):
            assert offered(typed(hub, query))[0] == text
            said = f"Forecast {len(asked) + 1}."
            hub.send({"text": text}, lambda calls, said=said: said in words(calls))
            assert asked[-1] == ("weather_now", ran)
        assert offered(typed(hub, "disk_room of  /home"))[0] == "/disk_room of  /home"
        assert {"/weather_now", "/sunny", "/disk_room"} <= set(every_page(hub)[0])
        for query in ("weather_now", "sunny", "disk_room"):
            assert typed(hub, query, sender=GUEST)["results"] == [], query
    finally:
        plugin.remove("weather")
        settings_db.put_category("commands", {"quick_commands": {}})
    for query in ("weather_now", "sunny", "disk_room"):
        assert typed(hub, query)["results"] == [], f"{query} is gone, and so is its offer"


def test_a_first_word_nothing_answers_to_offers_nothing(hub):
    answer = typed(hub, "nosuchthing with words")
    assert answer["results"] == [] and answer["next_offset"] == ""


def test_who_may_not_talk_to_the_bot_gets_an_empty_list_like_any_other(hub, monkeypatch):
    owner, looked = typed(hub, "zeta-99"), []
    real = hub.adapter.inline_catalogue
    monkeypatch.setattr(hub.adapter, "inline_catalogue", lambda uid: looked.append(uid) or real(uid))
    before = len(hub.calls)
    for sender in (STRANGER, BLOCKED):
        for query in ("", "zeta-99", "help"):
            answer = typed(hub, query, sender=sender)
            assert answer.pop("inline_query_id")
            assert answer == {"results": [], "next_offset": "", "is_personal": True,
                              "cache_time": owner["cache_time"]}
    assert owner["is_personal"] is True and looked == []
    assert {method for method, *_ in hub.calls[before:]} == {"answerInlineQuery"}, "nobody else hears of it"
    assert hub.adapter._pairing.status("telegram", str(STRANGER)) not in ("allowed", "pending")
    # an owner list that is set shuts out everybody it does not name, paired or not
    monkeypatch.setattr(hub.adapter, "allowed_users", [OWNER])
    assert typed(hub, "help", sender=GUEST)["results"] == []


def test_a_guest_is_offered_what_they_may_run_and_never_a_skill_until_they_are_revoked(hub):
    assert set(every_page(hub, sender=GUEST)[0]) == {"/help", "/whoami"}
    for query in ("zeta-99", "orchard", "morning", "pause", "apple"):
        assert typed(hub, query, sender=GUEST)["results"] == [], query
    settings_db.put_category("commands", {"user_allowed_commands": {"telegram": {"dm": ["status"]}}})
    try:
        assert offered(typed(hub, "status", sender=GUEST))[0] == "/status"
        hub.adapter._pairing.unpair("telegram", str(GUEST))
        assert typed(hub, "status", sender=GUEST)["results"] == []
    finally:
        hub.adapter._pairing.approve("telegram", str(GUEST))
        settings_db.put_category("commands", {"user_allowed_commands": {}})


def test_a_skill_the_owner_switched_off_is_not_offered_and_no_description_leaks_a_key(hub):
    settings_db.put_category("skills", {"disabled": ["zeta-99"]})
    try:
        assert "/zeta_99" not in offered(typed(hub, "zeta-99"))
    finally:
        settings_db.put_category("skills", {"disabled": []})
    [row] = typed(hub, "sprinkler")["results"]
    assert row["description"].startswith("opened with") and "A1b2C3d4" not in row["description"]


def test_the_offer_does_not_wait_for_the_owners_running_turn_nor_for_a_crowd_of_strangers(hub):
    release, running = threading.Event(), threading.Event()

    async def slow():
        running.set()
        while not release.is_set():
            await asyncio.sleep(0.01)

    hub.client.portal.start_task_soon(hub.adapter._in_chat, OWNER, slow)
    try:
        assert running.wait(5)
        crowd = [question(f"crowd{n}", "zeta", sender=80_000 + n) for n in range(60)]
        assert offered(typed(hub, "zeta-99 now", before=crowd)) == ["/zeta_99 now"]
    finally:
        release.set()
    told = {fields["inline_query_id"] for method, fields, _files in hub.calls if method == "answerInlineQuery"}
    assert len({name for name in told if name.startswith("crowd")}) <= 8


def test_only_the_last_of_the_words_typed_so_far_is_worth_an_answer(hub):
    typing = [question(f"typing{n}", "zeta-99"[:n]) for n in range(1, 8)]
    assert offered(typed(hub, "zeta-99", before=typing)) == ["/zeta_99"]
    assert not [n for n in range(1, 8) if answers(hub, f"typing{n}")]


def test_a_query_that_waited_out_an_outage_is_dropped_and_the_next_one_is_answered(hub):
    with hub.changed:
        hub.answers["getUpdates"] = [(502, {})]
        hub.updates.append(question("stale", "zeta-99"))
    hub.send({"text": "/version"}, lambda calls: "Nerva" in words(calls) or "not run" in words(calls))
    assert offered(typed(hub, "zeta-99")) == ["/zeta_99"]
    assert answers(hub, "stale") == []


@pytest.mark.parametrize("broken", [
    {"query": None}, {"query": 7}, {"offset": None}, {"offset": 50}, {"query": "/"}, {"query": " \u200b "}])
def test_a_malformed_query_gets_an_answer_and_the_bot_goes_on(hub, broken):
    asked = question(f"odd{next(_queries)}", "zeta-99")
    asked["inline_query"].update(broken)
    with hub.changed:
        hub.updates.append(asked)
        assert hub.changed.wait_for(lambda: answers(hub, asked["inline_query"]["id"]), 20)
    assert offered(typed(hub, "zeta-99")) == ["/zeta_99"]


def test_a_query_without_a_sender_or_an_id_is_left_alone(hub):
    before = len([1 for method, *_ in hub.calls if method == "answerInlineQuery"])
    bad = [question("", "help"), question("nobody", "help"), question("name", "help", sender="4242")]
    del bad[1]["inline_query"]["from"]
    typed(hub, "help", before=bad)
    assert len([1 for method, *_ in hub.calls if method == "answerInlineQuery"]) == before + 1


def say(hub, text, sender=OWNER):
    """The whole reply: a long one is first shown as it grows, with a cursor at its end."""
    def whole(calls):
        return [t for t in (str(f.get("text", "")) for _m, f, _files in calls)
                if "▍" not in t and any(end in t for end in ("End of command list", "Next:", "No command", "⛔"))]

    return whole(hub.send({"text": text}, whole, sender=sender))[-1]


def test_the_same_search_in_the_chat_needs_no_inline_mode(hub):
    assert "/zeta_99 — skill: what number 99 is for" in say(hub, "/commands zeta-99")
    assert "/orchard — skill" in say(hub, "/commands apple trees")
    found = say(hub, "/commands zeta")
    assert "page 1/7 (130 entries)" in found and "Next: /commands zeta 2" in found
    last = say(hub, "/commands zeta 7")
    assert "page 7/7" in last and "End of command list" in last
    assert "/zeta_99 — skill" in say(hub, "/commands zeta 99"), "a number that is no page is one more word"
    assert "No command" in say(hub, "/commands nosuchthing")
    assert "zeta" not in say(hub, "/commands zeta-99", sender=GUEST)


def test_a_room_is_told_the_name_and_not_what_the_owners_skill_is_for(hub):
    from agents.core.commands import Principal

    asked = hub.orch.commands.dispatch
    for scope, told in (("dm", True), ("group", False)):
        principal = Principal(channel="telegram", admin=True, scope=scope)
        answer = hub.client.portal.call(lambda who=principal: asked("/commands orchard", orch=hub.orch, principal=who))
        assert "/orchard — skill" in answer.reply and ("apple" in answer.reply) is told


def test_the_list_says_how_to_search_as_you_type_and_what_switches_it_on(hub, monkeypatch):
    listed = say(hub, "/commands")
    assert "Search as you type" not in listed and "/setinline to @BotFather for @nerva_bot" in listed
    monkeypatch.setattr(hub.adapter, "_answers_inline", True)
    listed = say(hub, "/commands")
    assert "Search as you type, in any chat: @nerva_bot" in listed and "/setinline" not in listed


def test_the_offer_and_the_search_are_in_the_language_of_the_pages_and_take_words_of_either(hub):
    from agents.core import appearance
    from agents.core.commands import Principal
    from agents.core.romanian_words import COMMANDS

    def ask(text):
        principal = Principal(channel="telegram", admin=True, scope="dm")
        return hub.client.portal.call(lambda: hub.orch.commands.dispatch(text, orch=hub.orch, principal=principal)).reply

    english = hub.orch.commands.get("whoami").description
    before = typed(hub, "whoami")
    appearance.update_appearance({"lang": "ro"})
    try:
        after = typed(hub, "whoami")
        assert offered(after) == offered(before), "what is sent is the same in both"
        assert before["results"][0]["description"] == english
        assert after["results"][0]["description"] == COMMANDS[english]
        assert "/whoami" in offered(typed(hub, "nivelul")) and "/whoami" in offered(typed(hub, "sender"))
        listed = ask("/commands")
        assert listed.startswith("Comenzi — pagina 1/") and "trimite /setinline la @BotFather pentru @nerva_bot" in listed
        found = ask("/commands zeta")
        assert "/zeta_0 — abilitate: what number 0 is for" in found and "Mai departe: /commands zeta 2" in found
        assert "Aici se termină lista de comenzi." in ask("/commands zeta 7")
        for text in ("/commands 0", "/commands 999", "/commands nosuchthing", "/commands " + "x" * 101):
            assert "Folosire: /commands [pagina] sau /commands <cuvinte> [pagina]" in ask(text), text
    finally:
        appearance.update_appearance({"lang": "en"})
