"""H567: which lifecycle events there are, and how a program hears them.

One booted hub (``tests/support/lifecycle_hub.py``). Each event is made to happen the way it does
for a person, and what was told is read from the file that an approved hook writes, and from what
an activated extension was given. The last part asks a model client directly, over a pretended
network, how each kind of end of a request is told.
"""

from __future__ import annotations

import asyncio
import io
import re
import threading
import time
from pathlib import Path

import httpx
import pytest

from agents.core.extensions import events as bus_events
from agents.core.extensions.events import EXTENSION_EVENTS, FIELDS, OWNER_HOOK_EVENTS
from agents.core.extensions.manifest import EVENTS as DECLARABLE
from agents.core.hooks import runner, store
from agents.core.hooks.upstream import UPSTREAM_EVENTS
from tests.support.lifecycle_hub import ACTIONS, DRIVERS, lifecycle_hub, until
from tests.support.watching_extensions import watcher, watching_runtime

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "docs/research/hermes-inventory-v2026.8.31/04-cli-d.md"
WATCHED = sorted(name for name, spec in store.EVENTS.items() if spec["effect"] == "observe")


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    with lifecycle_hub(tmp_path_factory.mktemp("h567")) as made:
        yield made


@pytest.fixture
def hub(booted):
    yield booted
    booted.clear()


@pytest.fixture
def extension(hub, tmp_path):
    """Activated extensions on the running hub; what each was told is in ``.container.told``."""
    def make(*manifests):
        made = watching_runtime(tmp_path, *manifests)

        async def bind():
            await made.activate()
            EXTENSION_EVENTS.bind(made.runtime)

        hub.client.portal.call(bind)
        return made

    before = EXTENSION_EVENTS.bus
    yield make
    if EXTENSION_EVENTS.bus is not None and EXTENSION_EVENTS.bus is not before:
        hub.client.portal.call(EXTENSION_EVENTS.bus.aclose, 5)
    EXTENSION_EVENTS.bus = before


# ── the map ──────────────────────────────────────────────────────────────────

def test_every_hermes_event_has_its_nerva_event_or_the_reason_there_is_none():
    line = next(text for text in INVENTORY.read_text(encoding="utf-8").splitlines() if "37 valid hook events" in text)
    named = re.findall(r"`([a-z_]+)`", line.split("`VALID_HOOKS`:", 1)[1].split("`SHELL_UNSUPPORTED_HOOKS", 1)[0])
    assert len(named) == 37 and set(UPSTREAM_EVENTS) == set(named)
    for name, (event, note) in UPSTREAM_EVENTS.items():
        assert event in store.EVENTS if event else len(note) > 20, name
    # The name that a ported script reads on stdin leads back to the same event.
    for event, spec in store.EVENTS.items():
        if spec["hermes"] is None:
            continue
        # command.completed keeps the name that its scripts read before command.before existed.
        assert UPSTREAM_EVENTS[spec["hermes"]][0] == ("command.before" if event == "command.completed" else event)
    page = (ROOT / "docs/HOOKS.md").read_text(encoding="utf-8")
    for name, (event, _note) in UPSTREAM_EVENTS.items():
        row = next(text for text in page.splitlines() if text.startswith(f"| `{name}` |"))
        assert row.split("|")[2].strip() == (f"`{event}`" if event else "none"), name


def test_the_documents_list_every_event_with_the_fields_it_has():
    hooks = (ROOT / "docs/HOOKS.md").read_text(encoding="utf-8")
    for event, spec in store.EVENTS.items():
        row = next(text for text in hooks.splitlines() if text.startswith("|") and f"`{event}`" in text.split("|")[1])
        assert {"decide": "may stop it", "observe": "watches"}[spec["effect"]] in row.split("|")[3], event
        for field in set(spec["fields"]) - {"tool_name", "tool_input", "session_id"}:
            assert f"`{field}`" in row, (event, field)
    for page in ("docs/EXTENSIONS.md", "docs/OUTBOUND_WEBHOOKS.md"):
        text = (ROOT / page).read_text(encoding="utf-8").splitlines()
        for event, fields in FIELDS.items():
            row = next(line for line in text if line.startswith("|") and f"`{event}`" in line.split("|")[1])
            assert event.startswith("approval.") or all(f"`{field}" in row for field in fields), (page, event)


def test_the_extensions_page_takes_every_event_an_extension_can_declare():
    """It shows no report at all when one names an event the page does not know."""
    page = (ROOT / "frontend/src/panels/extension-inspection.tsx").read_text(encoding="utf-8")
    known = page.split("const EVENTS = new Set([", 1)[1].split("]);", 1)[0]
    assert set(re.findall(r"'([a-z.]+)'", known)) == DECLARABLE == set(FIELDS)


def test_a_test_run_of_a_hook_reads_every_field_of_its_event():
    from agents.core.routers.hooks import synthetic_fields

    for event, spec in store.EVENTS.items():
        assert set(synthetic_fields(event, "echo", {})) == set(spec["fields"]), event


def test_a_script_ported_from_hermes_is_told_where_its_event_is(hub):
    def refused(event):
        answer = hub.client.post("/api/hooks", json={"event": event, "argv": ["/usr/bin/true"]})
        assert answer.status_code == 422 and answer.json()["error"] == "unknown_event"
        return answer.json()["detail"]

    assert refused("api_request_error").startswith("Hermes's api_request_error is model.failed here")
    assert "has no event here: it rewrites what it is given" in refused("transform_llm_output")
    assert refused("no_such_event").startswith("one of tool.before")


def test_nerva_hooks_events_prints_the_catalogue_and_the_map(hub, monkeypatch):
    from agents.cli import nerva

    class Client:
        def get(self, path):
            return hub.client.get(path).json()

    monkeypatch.setattr(nerva.Context, "client", lambda self: Client())
    out = io.StringIO()
    assert nerva.main(["hooks", "events"], context=nerva.Context(environ={}, out=out, err=io.StringIO())) == 0
    stop, watch = out.getvalue().split("The hook is told, and its answer is not used:")
    watch, hermes = watch.split("Hermes's events:")
    assert [event for event in store.EVENTS if f"  {event}\n" in stop] == [
        "tool.before", "verify.before_stop", "command.before", "message.before"]
    assert [event for event in store.EVENTS if f"  {event}\n" in watch] == [e for e in store.EVENTS if e in WATCHED]
    assert "pre_api_request: model.requested" in hermes and "on_stream_delta: none here (" in hermes


# ── each event, from where it happens ────────────────────────────────────────

@pytest.fixture(scope="module")
def heard(booted, tmp_path_factory):
    """Every event once: what the hooks on it read, and what an extension was given."""
    hooks = booted.watch_all(WATCHED)
    made = watching_runtime(tmp_path_factory.mktemp("watchers"), watcher("boats", *DECLARABLE))

    async def bind():
        await made.activate()
        EXTENSION_EVENTS.bind(made.runtime)

    booted.client.portal.call(bind)
    try:
        for action in ACTIONS.values():
            action(booted)
        booted.settle()
        booted.client.portal.call(EXTENSION_EVENTS.bus.drain, 10)
    finally:
        EXTENSION_EVENTS.unbind()
        booted.clear()
    return ({event: [line["stdin"] for line in hook.told() if line["at"] == "end"] for event, hook in hooks.items()},
            [payload for _who, payload in made.container.told])


@pytest.mark.parametrize("event", WATCHED)
def test_an_event_is_told_when_it_happens_with_its_fields_and_nothing_else(heard, event):
    by_hook, by_extension = heard
    assert by_hook[event], "no hook was told"
    named = {ours: theirs for theirs, ours in OWNER_HOOK_EVENTS.items()}[event]
    given = [payload for payload in by_extension if payload["event"] == named]
    assert given, "no extension was told"
    for body in by_hook[event]:
        assert body["event"] == event and body["hook_event_name"] == (store.EVENTS[event]["hermes"] or event)
        assert set(body["extra"]) == set(store.EVENTS[event]["fields"]) - {"tool_name", "tool_input", "session_id"}
        assert body["tool_input"] is None
    for payload in given:
        assert set(payload) == {"event", "event_id", "occurred_at", *FIELDS[named]}
    # What was said, asked for, answered, written on the card or given to the tool is in none.
    assert "private" not in str([by_hook[event], given]).lower() and "hello there" not in str([by_hook[event], given])


def test_the_events_of_one_turn_name_each_other(heard):
    by_hook, _ = heard
    received = by_hook["message.received"][0]
    turn = received["extra"]["turn_id"]
    assert turn and received["extra"]["channel"] == "telegram" and received["extra"]["chars"] == len("hello there")
    asked = [body for body in by_hook["model.requested"] if body["extra"]["turn_id"] == turn]
    answered = [body for body in by_hook["model.completed"] if body["extra"]["turn_id"] == turn]
    ended = [body for body in by_hook["turn.completed"] if body["extra"]["turn_id"] == turn]
    assert len(ended) == 1 and ended[0]["extra"]["status"] == "ok"
    assert asked and [b["extra"]["request_id"] for b in asked] == [b["extra"]["request_id"] for b in answered]
    assert asked[0]["session_id"] == received["session_id"] and asked[0]["extra"]["agent_id"] == "jarvis"
    assert asked[0]["extra"]["provider"] == "lm-studio" and answered[0]["extra"]["http_status"] == 200


def test_a_request_that_fails_is_told_as_failed_and_never_as_completed(heard):
    by_hook, _ = heard
    turn = {body["extra"]["turn_id"] for body in by_hook["turn.completed"]}
    failed = {b["extra"]["request_id"]: b["extra"] for b in by_hook["model.failed"] if b["extra"]["turn_id"] in turn}
    assert failed and {(row["reason"], row["http_status"]) for row in failed.values()} == {("http_error", 503)}
    completed = {body["extra"]["request_id"] for body in by_hook["model.completed"]}
    assert not completed & set(failed)
    ended, asked = ([body["extra"]["request_id"] for name in names for body in by_hook[name] if body["extra"]["turn_id"] in turn]
                    for names in (("model.failed", "model.completed"), ("model.requested",)))
    assert sorted(ended) == sorted(asked)


def test_a_chat_that_moves_on_names_both_conversations(heard):
    by_hook, _ = heard
    # /new came before /compress, which moves a chat on as well.
    (moved, *_), (ended, *_), started = (by_hook[name] for name in ("session.reset", "session.ended", "session.started"))
    assert moved["extra"]["previous_session_id"] == ended["session_id"] != moved["session_id"]
    assert moved["session_id"] in [body["session_id"] for body in started]


def test_a_sub_agent_and_a_card_are_told_by_their_ids(heard):
    by_hook, _ = heard
    (began,), (stopped,) = by_hook["subagent.started"], by_hook["subagent.stopped"]
    assert began["extra"]["subagent_id"] == stopped["extra"]["subagent_id"] and stopped["extra"]["status"] == "done"
    first, second = (body["extra"]["task_id"] for body in by_hook["task.claimed"])
    assert [b["extra"]["task_id"] for b in by_hook["task.completed"]] == [first]
    assert [b["extra"]["task_id"] for b in by_hook["task.blocked"]] == [second]


def test_the_first_word_of_a_chat_ends_no_conversation_and_the_web_tells_the_same(hub):
    ended = hub.watch("session.ended", program="ended")
    started = hub.watch("session.started", program="started")
    hub.write("/new", chat="1000")
    before = len(until(lambda: ended.told()))
    hub.say("/new")
    hub.settle()
    assert len(ended.told()) == before + 2                      # one line as it starts, one as it ends
    assert len(started.told()) == len(ended.told())


def test_a_conversation_cleared_on_the_web_ends_and_the_empty_one_begins(hub):
    hook = next(iter(hub.watch_all(ORDER, program=lambda _event: "cleared").values()))
    hub.say("hello there")
    answer = hub.client.post("/memory/clear", headers={"X-Confirm": "true"}).json()
    hub.settle()
    told = [line["stdin"] for line in hook.told() if line["at"] == "end"]
    assert [body["event"] for body in told] == ORDER
    assert told[1]["session_id"] == told[2]["session_id"] == answer["new_session"]
    assert told[0]["session_id"] == told[2]["extra"]["previous_session_id"] != answer["new_session"]


# ── ordering ─────────────────────────────────────────────────────────────────

ORDER = ["session.ended", "session.started", "session.reset"]


def test_one_subscriber_sees_events_in_the_order_they_happened(hub):
    """The program that hears all three is slow the first time; another one is not held up by it."""
    slow = list(hub.watch_all(ORDER[::-1], program=lambda _event: "diary", mode="sleep 0.7").values())
    quick = hub.watch("session.reset", program="bell")
    hub.write("/new")
    until(lambda: slow[0].told())
    slow[0].mode("ok")
    until(lambda: [line for line in quick.told() if line["at"] == "end"])
    assert [line["at"] for line in slow[0].told()] == ["start"], "the quick one was done while the slow one began"
    hub.write("/new")
    hub.settle()
    told = slow[0].told()
    assert [line["event"] for line in told if line["at"] == "start"] == ORDER * 2
    assert [line["at"] for line in told] == ["start", "end"] * 6, "one at a time"
    resets = [line["stdin"] for line in told if line["event"] == "session.reset" and line["at"] == "start"]
    assert resets[1]["extra"]["previous_session_id"] == resets[0]["session_id"]


def test_an_extension_sees_events_in_the_order_they_happened(hub, extension):
    made = extension(watcher("diary", *ORDER, "command.completed"), watcher("bell", *ORDER))
    gate = threading.Event()

    async def behave(who, _payload):
        while who == "diary" and not gate.is_set():
            await asyncio.sleep(0.01)

    made.container.behave = behave
    hub.write("/new")
    hub.write("/help")
    until(lambda: made.container.heard("bell") == ORDER)
    assert made.container.heard("diary") == ORDER[:1]
    gate.set()
    until(lambda: len(made.container.heard("diary")) == 4)
    assert made.container.heard("diary") == [*ORDER, "command.completed"]
    ids = [int(payload["event_id"].split("-")[1]) for who, payload in made.container.told if who == "diary"]
    assert ids == sorted(ids)


def test_events_from_worker_threads_keep_their_order_too(hub, extension):
    from agents.core.observability.tool_events import TOOL_EVENTS

    made = extension(watcher("diary", "tool.completed"))
    names = [f"tool_{number:02d}" for number in range(20)]

    def record():
        for name in names:
            TOOL_EVENTS.record({"event": "tool_result", "tool": name, "status": "ok"})

    thread = threading.Thread(target=record)
    thread.start()
    thread.join()
    until(lambda: len(made.container.done) == len(names))
    assert [payload["tool"] for _who, payload in made.container.told] == names


# ── timeouts and bounds ──────────────────────────────────────────────────────

def test_a_program_that_hangs_is_killed_at_its_limit_and_hears_the_next_event(hub):
    hook = hub.watch("command.completed", program="hangs", mode="sleep 30", timeout_s=1)
    started = time.monotonic()
    first = hub.write("/help")
    assert first and time.monotonic() - started < 1, "the command did not wait for it"
    until(hook.told)
    hook.mode("ok")
    hub.write("/help")
    hub.settle()
    assert [run["outcome"] for run in hub.runs(hook.id)] == ["timeout", "ok"]
    assert [line["at"] for line in hook.told()] == ["start", "start", "end"]


def test_an_extension_that_hangs_is_stopped_at_the_limit_and_hears_the_next_event(hub, extension):
    made = extension(watcher("hangs", "command.completed", "session.ended"))
    EXTENSION_EVENTS.bus._timeout = 0.2

    async def behave(_who, payload):
        if payload["event"] == "session.ended":
            await asyncio.sleep(30)

    made.container.behave = behave
    hub.write("/new")
    hub.write("/help")
    until(lambda: made.container.done, seconds=5)
    assert [p["event"] for _w, p in made.container.cancelled] == ["session.ended"]
    assert [p["event"] for _w, p in made.container.done] == ["command.completed"]


def test_a_program_that_is_too_slow_loses_its_own_events_and_the_hooks_page_says_so(hub, monkeypatch):
    monkeypatch.setattr(runner._LANES, "each", 3)
    slow = hub.watch("command.completed", program="slow", mode="sleep 1.5")
    quick = hub.watch("command.completed", program="quick")
    for number in range(6):
        hub.write("/help")
        until(lambda count=number + 1: sum(line["at"] == "end" for line in quick.told()) == count)
    row = hub.row(slow.id)
    assert (row["waiting"], row["dropped"]) == (2, 3) and hub.row(quick.id)["dropped"] == 0
    assert hub.client.get("/api/hooks").json()["status"]["dropped_observations"] >= 3


# ── how one request of a model ends ──────────────────────────────────────────

class _Broken(httpx.AsyncByteStream):
    def __init__(self, error: Exception | None) -> None:
        self.error = error

    async def __aiter__(self):
        yield b"data: first\n"
        if self.error is not None:
            raise self.error
        yield b"data: [DONE]\n"
        yield b"data: never read\n"


def _asks(monkeypatch, handler, *, stream=False, read=None, path="/v1/chat/completions", body=None, caught=None):
    """What is told of one request that ``llm_async_client`` sends."""
    from agents.core.llm.egress import llm_async_client

    told = []
    monkeypatch.setattr(bus_events, "tell", lambda event, **fields: told.append((event, fields)))

    async def go():
        async with llm_async_client("lm-studio", base_url="http://127.0.0.1:9", trust_env=False,
                                    transport=httpx.MockTransport(handler)) as client:
            payload = body if body is not None else {"model": "small", "messages": [{"role": "user", "content": "secret"}]}
            try:
                if not stream:
                    await client.post(path, json=payload)
                    return
                async with client.stream("POST", path, json=payload) as response:
                    async for line in response.aiter_lines():
                        if read is not None:
                            await read(line)
                        if line.endswith("[DONE]"):
                            break
            except (httpx.HTTPError, ValueError, asyncio.CancelledError) as exc:
                if caught is not None:
                    caught.append(exc)

    asyncio.run(go())
    return told


def _raises(error):
    def handler(_request):
        raise error
    return handler


async def _chokes(_line):
    raise ValueError("this is no JSON")


async def _is_stopped(_line):
    raise asyncio.CancelledError


@pytest.mark.parametrize("handler, more, end", [
    (lambda r: httpx.Response(200, json={}), {}, ("model.completed", None, 200)),
    (lambda r: httpx.Response(200, stream=_Broken(None)), {"stream": True}, ("model.completed", None, 200)),
    (lambda r: httpx.Response(429, json={}), {}, ("model.failed", "http_error", 429)),
    (lambda r: httpx.Response(500, json={}), {"stream": True}, ("model.failed", "http_error", 500)),
    (_raises(httpx.ReadTimeout("slow")), {}, ("model.failed", "timeout", None)),
    (_raises(httpx.ConnectError("no")), {"stream": True}, ("model.failed", "connection", None)),
    (lambda r: httpx.Response(200, stream=_Broken(httpx.ReadError("cut"))), {"stream": True},
     ("model.failed", "connection", 200)),
    (lambda r: httpx.Response(200, stream=_Broken(None)), {"stream": True, "read": _chokes},
     ("model.failed", "error", 200)),
    (lambda r: httpx.Response(200, stream=_Broken(None)), {"stream": True, "read": _is_stopped},
     ("model.failed", "stopped", 200)),
], ids=["answer", "stream", "429", "500-stream", "timeout", "no-connection", "cut", "unreadable", "stopped"])
def test_a_request_has_one_end_and_it_is_the_true_one(monkeypatch, handler, more, end):
    told = _asks(monkeypatch, handler, **more)
    assert [event for event, _ in told] == ["model.requested", end[0]]
    asked, ended = told[0][1], told[1][1]
    assert (ended.get("reason"), ended["http_status"]) == end[1:] and asked.items() <= ended.items()
    assert asked["model"] == "small" and "secret" not in str(told) and "127.0.0.1" not in str(told)


def test_only_a_request_for_an_answer_that_leaves_is_told(monkeypatch):
    from agents.core.llm.data_handling import physical_request_scope

    def ok(_request):
        return httpx.Response(200, json={})

    assert _asks(monkeypatch, ok, path="/v1/embeddings", body={"input": "secret"}) == []
    assert _asks(monkeypatch, ok, path="/api/generate", body={"model": "small", "prompt": "", "keep_alive": 0}) == []
    caught: list = []

    rule = {"holds": False}

    def check():
        if rule["holds"]:
            raise ValueError("this data stays here")

    with pytest.raises(ValueError, match="stays here"), physical_request_scope(check):
        rule["holds"] = True
        assert _asks(monkeypatch, ok, caught=caught) == []
    assert len(caught) == 1, "the hub's own rule kept it here"


def test_an_error_around_a_retry_is_not_taken_for_its_own(monkeypatch):
    """A provider that failed is asked again inside ``except``: the second request went well."""
    from agents.core.llm.egress import llm_async_client

    told = []
    monkeypatch.setattr(bus_events, "tell", lambda event, **fields: told.append(event))

    async def go():
        async with llm_async_client("lm-studio", base_url="http://127.0.0.1:9", trust_env=False, transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, stream=_Broken(None)))) as client:
            try:
                raise ValueError("the first one")
            except ValueError:
                async with client.stream("POST", "/v1/chat/completions", json={"model": "small"}) as response:
                    async for _line in response.aiter_lines():
                        break

    asyncio.run(go())
    assert told == ["model.requested", "model.completed"]


def test_every_driver_and_every_event_is_accounted_for():
    assert set(DRIVERS) == set(WATCHED) and set(DRIVERS.values()) == set(ACTIONS)
