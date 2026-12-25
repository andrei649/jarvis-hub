"""H606: the owner's ordered list for a profile rests a model that failed, and says who answered.

The order, the per-row checks and the consent are proven in ``test_h374_provider_chain.py``;
this file proves the cooldown over the same real chat routes, adapters and quota file.
"""
import asyncio
import io
import json

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm import model_rests, quota
from tests.test_h374_provider_chain import (  # noqa: F401 - the hub fixtures
    CLAUDE,
    CLAUDE_HOST,
    GEMINI,
    HAIKU,
    LOCAL,
    booted,
    claude_reply,
    claude_row,
    gemini_reply,
    gemini_row,
    hub,
    local_reply,
    local_row,
    notices,
    order,
)


@pytest.fixture
def clock(monkeypatch):
    """The rests' own clock: ``clock.pass_(seconds)`` moves it on."""
    class Clock:
        now = 1_800_000_000.0

        def time(self):
            return self.now

        def pass_(self, seconds):
            self.now += seconds

    fake = Clock()
    monkeypatch.setattr(model_rests, "time", fake)
    return fake


def gemini_answers(row):
    return gemini_reply(stream=row.stream)


def claude_streams(row):
    text = [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "claude answer"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}}]
    return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in text))


def claude_answers(row):
    return claude_streams(row) if row.stream else claude_reply()


def refuse_connection(row):
    raise httpx.ConnectError("synthetic refusal")


def hang(row):
    raise httpx.ReadTimeout("synthetic silence")


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
@pytest.mark.parametrize(("failure", "reason"), [(503, "HTTP 503"), (refuse_connection, "connection failed")])
async def test_the_next_message_goes_straight_to_the_second_model_and_the_first_returns_after_its_rest(
        hub, clock, path, tools, failure, reason):  # noqa: F811
    if tools:
        hub.tools([])
    order(gemini_row())
    hub.answers = {"anthropic": failure, "gemini": gemini_answers}
    assert (await hub.ask(path=path))["said"] == "gemini answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("gemini", GEMINI)]

    hub.sent.clear()
    second = await hub.ask(path=path)
    assert second["said"] == "gemini answer" and hub.wires() == [("gemini", GEMINI)]
    # The reply names the model that answered, and why and until when the first one was not asked.
    assert GEMINI in notices(second) and CLAUDE in notices(second)
    assert "resting until" in notices(second) and reason in notices(second)
    assert second["model_calls"] == [{"provider": "gemini", "model": GEMINI}]
    assert hub.metered[-1] == ("cloud-fallback", GEMINI)

    clock.pass_(model_rests.REST_SECONDS + 1)
    hub.sent.clear()
    hub.answers["anthropic"] = claude_answers
    third = await hub.ask(path=path)
    assert third["said"] == "claude answer" and hub.wires() == [("anthropic", CLAUDE)]
    assert "resting" not in notices(third)


async def test_a_provider_that_did_not_answer_in_time_is_not_asked_twice_but_the_next_message_passes_it(hub, clock):  # noqa: F811
    order(gemini_row())
    hub.answers = {"anthropic": hang, "gemini": gemini_answers}
    await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE)]
    hub.sent.clear()
    assert (await hub.ask())["said"] == "gemini answer"
    assert hub.wires() == [("gemini", GEMINI)]


async def test_the_rest_doubles_up_to_its_limit_and_an_answer_ends_it(hub, clock):  # noqa: F811
    order(gemini_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    waits = []
    for _ in range(7):
        await hub.ask()
        waits.append(round(model_rests.Rests().of("anthropic", CLAUDE_HOST, CLAUDE).until - clock.now))
        clock.pass_(waits[-1] + 1)
    assert waits == [30, 60, 120, 240, 480, 900, 900]
    hub.answers["anthropic"] = claude_answers
    assert (await hub.ask())["said"] == "claude answer"
    hub.answers["anthropic"] = 503
    await hub.ask()
    assert round(model_rests.Rests().of("anthropic", CLAUDE_HOST, CLAUDE).until - clock.now) == 30


async def test_a_clock_that_was_set_back_does_not_prolong_a_rest(hub, clock):  # noqa: F811
    order(gemini_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    await hub.ask()
    clock.pass_(-86_400)
    hub.sent.clear()
    await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE), ("gemini", GEMINI)]
    assert round(model_rests.Rests().of("anthropic", CLAUDE_HOST, CLAUDE).until - clock.now) == 30


async def test_the_wait_the_provider_named_is_the_rest(hub, clock):  # noqa: F811
    order(gemini_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(503, headers={"retry-after": "75"}),
                   "gemini": gemini_answers}
    await hub.ask()
    assert round(model_rests.Rests().of("anthropic", CLAUDE_HOST, CLAUDE).until - clock.now) == 75


async def test_a_refused_account_rests_every_model_of_that_provider_until_its_key_changes(hub, clock):  # noqa: F811
    order(claude_row(), gemini_row())
    hub.answers = {"anthropic": 402, "gemini": gemini_answers}
    await hub.ask()
    hub.sent.clear()
    said = await hub.ask()
    assert hub.wires() == [("gemini", GEMINI)] and f"anthropic/{HAIKU}: resting until" in notices(said)
    # The owner resets the provider's keys, as the Keys page does.
    from agents.core.llm import key_pools

    key_pools.reset("anthropic", None)
    hub.sent.clear()
    hub.answers["anthropic"] = claude_answers
    assert (await hub.ask())["said"] == "claude answer"


async def test_a_rest_never_leaves_a_message_without_an_answer(hub, clock):  # noqa: F811
    order(local_row(), gemini_row())
    # Everything fails once, so everything rests.
    hub.answers = {"anthropic": 503, "lm-studio": 503, "gemini": 503}
    await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup"), ("gemini", GEMINI)]
    # The last one is back: it is asked although it rests.
    hub.sent.clear()
    hub.answers["gemini"] = gemini_answers
    assert (await hub.ask())["said"] == "gemini answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup"), ("gemini", GEMINI)]


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
async def test_the_resting_first_model_is_asked_when_the_rest_of_the_list_fails(hub, clock, tools):  # noqa: F811
    if tools:
        hub.tools([])
    order(gemini_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    await hub.ask()
    hub.sent.clear()
    hub.answers = {"anthropic": claude_answers, "gemini": 503}
    payload = await hub.ask()
    assert payload["said"] == "claude answer"
    assert hub.wires() == [("gemini", GEMINI), ("anthropic", CLAUDE)]
    assert payload["model_calls"][-1] == {"provider": "anthropic", "model": CLAUDE}
    hub.sent.clear()                     # it answered, so it rests no longer
    assert (await hub.ask())["said"] == "claude answer" and hub.wires() == [("anthropic", CLAUDE)]


async def test_a_resting_cloud_model_does_not_open_a_way_out_for_a_local_agent(hub, clock):  # noqa: F811
    order(gemini_row(), local_row())
    hub.answers = {"lm-studio": 503, "gemini": gemini_answers, "ollama": 503}
    for _ in range(3):
        await hub.ask(agent="frigga")
    assert {row.provider for row in hub.sent} <= {"lm-studio", "ollama"}


async def test_a_guests_own_key_neither_rests_the_owners_model_nor_waits_for_it(hub, clock, monkeypatch):  # noqa: F811
    from agents.core.llm import local_fallback

    order(gemini_row())
    hub.answers = {"anthropic": 401, "gemini": gemini_answers}
    monkeypatch.setattr(local_fallback, "runs_on_own_key", lambda backend: True)
    await hub.ask()
    assert model_rests.Rests().names() == []
    monkeypatch.setattr(local_fallback, "runs_on_own_key", lambda backend: False)
    await hub.ask()
    assert model_rests.Rests().names() == [("anthropic", CLAUDE_HOST, "")]
    monkeypatch.setattr(local_fallback, "runs_on_own_key", lambda backend: True)
    hub.sent.clear()
    await hub.ask()
    assert hub.wires()[0] == ("anthropic", CLAUDE)


async def test_a_guest_is_not_told_which_of_the_owners_models_rests(hub, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hub.web.app, "dependency_overrides", {})
    order(local_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.answers = {"lm-studio": lambda row: (httpx.Response(503) if row.model == "first"
                                             else local_reply(stream=row.stream))}
    guest = {"headers": {"X-User-Token": "guest-value"}, "session_id": None}
    await hub.ask(**guest)
    said = await hub.ask(**guest)
    assert said["said"] == "local answer" and "the first model is resting until" in notices(said)
    assert "lm-studio/first" not in notices(said)


async def test_without_a_list_the_chosen_model_is_asked_every_time(hub, clock):  # noqa: F811
    hub.answers = {"anthropic": 503}
    for _ in range(2):
        payload = await hub.ask()
        assert payload["notices"] == []
    assert hub.wires() == [("anthropic", CLAUDE)] * 6      # H394: three times for each message


async def test_a_model_the_provider_no_longer_has_is_passed_over(hub, clock):  # noqa: F811
    order(gemini_row())
    gone = {"type": "error", "error": {"type": "not_found_error", "message": f"model: {CLAUDE}"}}
    hub.answers = {"anthropic": lambda row: httpx.Response(404, json=gone), "gemini": gemini_answers}
    payload = await hub.ask()
    assert payload["said"] == "gemini answer" and "HTTP 404" in notices(payload)


async def test_each_profile_has_its_own_order_and_its_own_rests(hub, clock, monkeypatch, tmp_path):  # noqa: F811
    order(gemini_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers,
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    await hub.ask()
    first_db, first_store = settings_db.DB_PATH, quota.get_store()
    # Another profile is another data folder: its own settings and its own quota file.
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "work" / "settings.db")
    (tmp_path / "work").mkdir()
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    quota.set_store(quota.QuotaStore(tmp_path / "work" / "provider_quota.db"))
    order(local_row())
    hub.sent.clear()
    assert (await hub.ask())["said"] == "local answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup")]
    # Back in the first profile, after a restart: its own order, and Claude still rests.
    monkeypatch.setattr(settings_db, "DB_PATH", first_db)
    quota.set_store(quota.QuotaStore(first_store.path))
    hub.sent.clear()
    assert (await hub.ask())["said"] == "gemini answer" and hub.wires() == [("gemini", GEMINI)]


async def test_an_unreadable_rest_file_never_stops_a_message(hub, clock, monkeypatch):  # noqa: F811
    def broken(*_):
        raise OSError("disk")

    order(gemini_row())
    for name in ("rest_model", "model_rests", "end_model_rests"):
        monkeypatch.setattr(quota.QuotaStore, name, broken)
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    for _ in range(2):
        assert (await hub.ask())["said"] == "gemini answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("gemini", GEMINI)] * 2


async def test_the_owner_sees_the_rests_and_ends_them(hub, clock):  # noqa: F811
    hub.web.app.state.runtime_profile = ("default", "default")
    url = "/api/admin/local-fallbacks"
    order(gemini_row(), local_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    await hub.ask()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
        owner, guest = {"X-Admin-Token": "owner-value"}, {"X-User-Token": "guest-value"}
        before = (await http.get(url, headers=owner)).json()
        assert [(r["provider"], r["place"], r["model"], r["reason"]) for r in before["resting"]] == [
            ("anthropic", CLAUDE_HOST, CLAUDE, "HTTP 503")]
        assert (await http.delete(url + "/rests", headers=guest)).status_code in (401, 403)
        assert model_rests.Rests().of("anthropic", CLAUDE_HOST, CLAUDE) is not None
        after = await http.delete(url + "/rests", headers=owner)
    assert after.status_code == 200 and after.json()["resting"] == []
    assert after.json()["revision"] == before["revision"]      # a rest never makes a tab stale
    hub.sent.clear()
    hub.answers["anthropic"] = claude_answers
    assert (await hub.ask())["said"] == "claude answer" and hub.wires() == [("anthropic", CLAUDE)]
    assert LOCAL in json.dumps(before["rows"])


async def test_the_terminal_names_a_resting_model_and_asks_it_again(hub, monkeypatch, tmp_path):  # noqa: F811
    from agents.cli.nerva import Context, main

    def cli(action):
        out = io.StringIO()
        assert main(["config", "fallbacks", action], context=Context(environ={}, out=out, err=out)) == 0, out.getvalue()
        return out.getvalue()

    monkeypatch.setattr("agents.core.paths.data_path", lambda *parts: tmp_path.joinpath(*map(str, parts)))
    quota.set_store(quota.QuotaStore(tmp_path / "provider_quota.db"))
    order(gemini_row())
    hub.answers = {"anthropic": 503, "gemini": gemini_answers}
    await hub.ask()
    assert f"anthropic/{CLAUDE} is resting until" in cli("list") and "HTTP 503" in cli("list")
    cli("retry")
    assert "resting" not in cli("list")
    hub.sent.clear()
    hub.answers["anthropic"] = claude_answers
    assert (await hub.ask())["said"] == "claude answer" and hub.wires() == [("anthropic", CLAUDE)]


@pytest.mark.parametrize("first", ["cloud", "local"])
@pytest.mark.parametrize(("path", "tools"), [("/chat", False), ("/chat", True), ("/chat/stream", True)])
async def test_a_model_the_turns_own_time_limit_cut_off_rests_too(hub, clock, monkeypatch, path, tools, first):  # noqa: F811
    """The usual silence: the turn's limit is not longer than any provider's read timeout."""
    if tools:
        hub.tools([])
    order(local_row())
    if first == "local":
        hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False

    async def silent(row):
        if row.model == "backup":
            return local_reply(stream=row.stream)
        await asyncio.sleep(30)

    hub.answers = {"anthropic": silent, "lm-studio": silent}
    monkeypatch.setattr(type(hub.orch), "_agent_call_timeout", lambda self, **_: (limit, "flat"))
    limit = 1.5
    await hub.ask(path=path)
    assert len(hub.sent) == 1                      # not asked twice for one message
    limit = 60.0
    hub.sent.clear()
    second = await hub.ask(path=path)
    assert second["said"] == "local answer" and hub.wires() == [("lm-studio", "backup")]


async def test_a_turn_someone_stopped_starts_no_rest(hub, clock):  # noqa: F811
    order(local_row())
    asked = asyncio.Event()

    async def silent(row):
        asked.set()
        await asyncio.sleep(30)

    hub.answers = {"anthropic": silent}
    turn = asyncio.create_task(hub.ask())
    await asyncio.wait_for(asked.wait(), 20)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert model_rests.Rests().names() == []


async def test_a_model_cut_off_after_the_rest_of_the_turn_used_the_time_does_not_rest(hub, clock, monkeypatch):  # noqa: F811
    hub.tools([])
    order(local_row())

    async def claude(row):
        await asyncio.sleep(1.2 if len(hub.sent) == 1 else 30)
        return claude_reply(call=("call-1", "stamp"))

    hub.answers = {"anthropic": claude}
    monkeypatch.setattr(type(hub.orch), "_agent_call_timeout", lambda self, **_: (2.0, "flat"))
    await hub.ask()
    assert len(hub.sent) == 2 and model_rests.Rests().names() == []
