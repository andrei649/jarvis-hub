"""H633: options, headers, key isolation and cancellation of a named endpoint.

Runs on the hub and the two loopback providers of ``test_h276_endpoint_switch``: the owner
changes an endpoint over the admin routes and the providers record what reached them.
"""
import asyncio
import io
import json
import logging
from contextlib import suppress
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from agents.cli.nerva import Context, main
from agents.core import settings_db
from agents.core.llm import custom_endpoint_consent as consent
from agents.core.llm import custom_endpoints as metadata
from agents.core.llm.providers.custom_runtime import _KeyFilter
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from tests.test_h276_endpoint_switch import (  # noqa: F401
    AGENT,
    KEYS,
    MODEL,
    PATH,
    activate,
    add,
    files_holding,
    hub,
    providers,
    turn,
)
from tests.test_settings_db import temp_db  # noqa: F401

LOOKS_LIKE_A_KEY = "sk-" + "Ab3" * 16


async def configure(hub, key, options, **changes):
    revision = metadata.read_endpoint(key).revision
    return await hub.app.put(f"{PATH}/{key}", json={
        "options": options, "expected_revision": revision, **changes})


async def test_declared_headers_and_body_keys_reach_only_their_own_endpoint(hub, providers):
    await add(hub, providers["alpha"], extra_headers={"X-Title": "home hub"},
              extra_body={"top_p": 0.25, "chat_template_kwargs": {"enable_thinking": False}})
    await add(hub, providers["beta"], extra_headers={"X-Region": "north"})
    await activate(hub, "alpha")
    await turn(hub)
    checked = await hub.app.post(f"{PATH}/alpha/validate", json={})
    assert checked.json()["ok"] is True
    await activate(hub, "beta")
    await turn(hub)
    first, second = providers["alpha"].seen[0], providers["beta"].seen[0]
    assert first.headers["x-title"] == "home hub" and "x-region" not in first.headers
    assert first.body["top_p"] == 0.25
    assert first.body["chat_template_kwargs"] == {"enable_thinking": False}
    # What the hub decides for a request stays the hub's.
    assert first.body["model"] == MODEL and first.body["messages"]
    assert second.headers["x-region"] == "north" and "x-title" not in second.headers
    assert "top_p" not in second.body
    # The model list probe carries the same headers and key, and no chat body.
    probe = {key.lower(): value for key, value in providers["alpha"].models[0].items()}
    assert probe["x-title"] == "home hub" and probe["authorization"] == f"Bearer {KEYS['alpha']}"


REFUSED = [
    ({"extra_headers": {"Authorization": "Bearer other"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Api-Key": "abc"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Session-Id": "abc"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Trace": LOOKS_LIKE_A_KEY}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Trace": "0123456789abcdef" * 2}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Trace": "fw_" + "3xAmpLe9" * 3}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"pplx-" + "Ab3" * 16: "x"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"fw-" + "3xample9" * 3: "x"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"X-Trace": "id endpoint-switch-user"}}, "extra_headers", "holds_a_credential"),
    ({"extra_body": {"user": "0123456789abcdef" * 2}}, "extra_body", "holds_a_credential"),
    ({"extra_headers": {"X-Trace": "Basic dXNlcjpwYXNz"}}, "extra_headers", "holds_a_credential"),
    ({"extra_headers": {"Host": "example.org"}}, "extra_headers", "owned_by_the_hub"),
    ({"extra_headers": {"Content-Length": "1"}}, "extra_headers", "owned_by_the_hub"),
    ({"extra_headers": {"X-Forwarded-For": "10.0.0.1"}}, "extra_headers", "owned_by_the_hub"),
    ({"extra_headers": {"X-A": "one\r\nX-B: two"}}, "extra_headers", "invalid"),
    ({"extra_headers": {"X A": "one"}}, "extra_headers", "invalid"),
    ({"extra_headers": {"X-A": "1", "x-a": "2"}}, "extra_headers", "invalid"),
    ({"extra_headers": {f"X-{n}": "v" for n in range(17)}}, "extra_headers", "invalid"),
    ({"extra_body": {"model": "another"}}, "extra_body", "key_not_allowed"),
    ({"extra_body": {"tools": []}}, "extra_body", "key_not_allowed"),
    ({"extra_body": {"messages": []}}, "extra_body", "key_not_allowed"),
    ({"extra_body": {"stop": [LOOKS_LIKE_A_KEY]}}, "extra_body", "holds_a_credential"),
    ({"extra_body": {"chat_template_kwargs": {"api_key": "abc"}}}, "extra_body", "holds_a_credential"),
    ({"extra_body": {"stop": ["word " * 2000]}}, "options", "too_large"),
    ({"input_usd_per_mtok": 1}, "price", "needs_input_and_output"),
    ({"input_usd_per_mtok": -1, "output_usd_per_mtok": 1}, "input_usd_per_mtok", "invalid"),
    ({"input_usd_per_mtok": 10 ** 400, "output_usd_per_mtok": 1}, "input_usd_per_mtok", "invalid"),
    ({"input_usd_per_mtok": 1, "output_usd_per_mtok": -10 ** 400}, "output_usd_per_mtok", "invalid"),
    ({"input_usd_per_mtok": True, "output_usd_per_mtok": 1}, "input_usd_per_mtok", "invalid"),
    ({"unknown": 1}, "options", "invalid"),
]


async def test_a_refused_option_names_the_field_and_repeats_no_value(hub, providers, caplog):
    caplog.set_level(logging.DEBUG)
    await add(hub, providers["alpha"])
    before = metadata.read_endpoint("alpha")
    for options, field, reason in REFUSED:
        refused = await configure(hub, "alpha", options)
        assert (refused.status_code, refused.json()) == (422, {
            "error": "custom_endpoint_option_refused", "field": field, "reason": reason}), options
        assert metadata.read_endpoint("alpha") == before, options
    assert LOOKS_LIKE_A_KEY not in caplog.text and files_holding(hub.root, LOOKS_LIKE_A_KEY) == []


async def test_a_stored_endpoint_key_is_refused_as_an_option_of_any_endpoint(hub, providers):
    for server in providers.values():
        await add(hub, server)
    held = {"error": "custom_endpoint_option_refused", "reason": "holds_a_credential"}
    for endpoint, options, field in (
            ("alpha", {"extra_headers": {"X-Trace": KEYS["alpha"]}}, "extra_headers"),
            ("beta", {"extra_headers": {"X-Trace": f"id {KEYS['alpha']}"}}, "extra_headers"),
            ("beta", {"extra_headers": {KEYS["alpha"].title(): "1"}}, "extra_headers"),
            ("beta", {"extra_body": {"stop": ["a", KEYS["alpha"]]}}, "extra_body"),
            ("beta", {"extra_body": {"chat_template_kwargs": {KEYS["alpha"]: 1}}}, "extra_body")):
        refused = await configure(hub, endpoint, options)
        assert (refused.status_code, refused.json()) == (422, {**held, "field": field}), options
    created = await hub.app.post(PATH, json={
        "key": "gamma", "name": "Gamma", "base_url": providers["beta"].url, "model": MODEL,
        "auth_type": "none", "data_policy": "local", "options": {"extra_headers": {"X-A": KEYS["alpha"]}}})
    assert created.status_code == 422
    # The other order: the text is already an option when the owner stores it as a key.
    later = "delta-synthetic-key-0004"
    assert (await configure(hub, "beta", {"extra_headers": {"X-Trace": later}})).status_code == 200
    refused = await hub.app.put(f"{PATH}/alpha/credential", json={"secret": later})
    assert (refused.status_code, refused.json()) == (422, {**held, "field": "extra_headers"})
    assert later not in refused.text
    await activate(hub, "alpha")                      # the old key is still the one in use
    await turn(hub)
    assert providers["alpha"].seen[-1].headers["authorization"] == f"Bearer {KEYS['alpha']}"
    assert files_holding(hub.root, KEYS["alpha"]) == []


async def test_the_owner_sees_option_names_and_prices_but_never_the_values(hub, providers):
    await add(hub, providers["alpha"], extra_headers={"X-Title": "quiet words"},
              extra_body={"stop": ["other words"]})
    listing = await hub.app.get(PATH)
    row, = listing.json()["endpoints"]
    assert row["options"] == {"extra_headers": ["x-title"], "extra_body": ["stop"],
                              "input_usd_per_mtok": 1.0, "output_usd_per_mtok": 2.0}
    assert "quiet words" not in listing.text and "other words" not in listing.text
    for headers in ({"X-Admin-Token": ""}, {"X-Admin-Token": "", "X-User-Token": "endpoint-switch-user"}):
        assert (await hub.app.get(PATH, headers=headers)).status_code in (401, 403)
        change = await hub.app.put(f"{PATH}/alpha", headers=headers, json={"options": {}, "expected_revision": 1})
        assert change.status_code in (401, 403)
    assert metadata.read_endpoint("alpha").revision == 1


async def test_changed_options_need_a_new_activation_and_survive_a_restart(hub, providers, monkeypatch):
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    stale = await hub.app.put(f"{PATH}/alpha", json={"options": {}, "expected_revision": 9})
    assert stale.status_code == 409
    both = await configure(hub, "alpha", {}, name="Other")
    assert both.status_code == 422 and metadata.read_choice().active_key == "alpha"
    saved = await configure(hub, "alpha", {"extra_body": {"seed": 7}})
    assert saved.status_code == 200 and saved.json()["credential_configured"] is True
    # The owner chose the old configuration, so the new one does not run on that choice.
    assert metadata.read_choice().active_key is None
    await activate(hub, "alpha")
    await turn(hub)
    assert providers["alpha"].seen[-1].body["seed"] == 7
    assert providers["alpha"].seen[-1].headers["authorization"] == f"Bearer {KEYS['alpha']}"
    # A new process reads the same choice, proof and options.
    monkeypatch.setattr(settings_db, "_initialized", False)
    router = hub.orch.llm_router
    await router.refresh_custom(hub.orch.custom_endpoint_service)
    await turn(hub)
    assert providers["alpha"].seen[-1].body["seed"] == 7


async def test_an_endpoint_chosen_before_options_existed_keeps_its_choice(hub, providers, monkeypatch):
    await add(hub, providers["alpha"], priced=False)
    await activate(hub, "alpha")
    endpoint = metadata.read_endpoint("alpha")
    # The proof of an endpoint without options covers exactly the fields it always covered.
    fields = json.loads(consent._creation_message(endpoint, "home").partition(b"\0")[2])
    assert fields == ["home", "alpha", endpoint.base_url, MODEL, "bearer", "local", 1, "loopback"]
    conn = settings_db.get_conn()
    with conn:
        conn.execute("DROP TABLE custom_endpoint_options")
    conn.close()
    monkeypatch.setattr(settings_db, "_initialized", False)
    await hub.orch.llm_router.refresh_custom(hub.orch.custom_endpoint_service)
    assert (await turn(hub))["model_calls"] == [{"provider": "custom:alpha", "model": MODEL}]


async def test_options_changed_behind_the_hub_stop_the_endpoint(hub, providers):
    await add(hub, providers["alpha"], extra_headers={"X-Title": "home hub"})
    await add(hub, providers["beta"])
    await activate(hub, "alpha")
    conn = settings_db.get_conn()
    with conn:
        conn.execute("UPDATE custom_endpoint_options SET options_json=?",
                     ('{"extra_headers":{"x-title":"someone else"}}',))
    conn.close()
    reply = await turn(hub)
    assert "answer from" not in json.dumps(reply)
    assert providers["alpha"].seen == [] and providers["beta"].seen == []
    # Once released, a row that cannot be read does not keep the owner from changing another endpoint's key.
    conn = settings_db.get_conn()
    with conn:
        conn.execute("UPDATE custom_endpoint_options SET options_json='{nope' WHERE endpoint_key='alpha'")
    conn.close()
    cleared = await hub.app.request("DELETE", f"{PATH}/active", json={
        "expected_choice_epoch": metadata.read_choice().epoch})
    assert cleared.status_code == 200, cleared.text
    changed = await hub.app.put(f"{PATH}/beta/credential", json={"secret": "beta-synthetic-key-0003"})
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_server_that_repeats_its_key_does_not_put_it_in_the_conversation(
        hub, providers, path, caplog):
    caplog.set_level(logging.DEBUG)
    key = KEYS["alpha"]
    providers["alpha"].reply = f"your key is {key}, noted"
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    reply = await turn(hub, path)
    text = json.dumps(reply)
    assert "your key is" in text and key not in text
    assert key not in (await hub.app.get("/memory")).text and key not in caplog.text
    assert files_holding(hub.root, key) == []


async def _raw_server(answer):
    """A server that sends exactly *answer* to every request, also when it is not valid HTTP."""
    async def serve(reader, writer):
        with suppress(OSError, asyncio.IncompleteReadError):
            head = await reader.readuntil(b"\r\n\r\n")
            size = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")
                         if line.lower().startswith(b"content-length:")), 0)
            await reader.readexactly(size)
            writer.write(answer)
            await writer.drain()
            writer.close()
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    return server, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"


_ANSWER = json.dumps({"choices": [{"message": {"content": "fine"}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
_BODY = f"Content-Length: {len(_ANSWER)}\r\n\r\n{_ANSWER}"
#: Where a server can repeat the key outside the text of its answer, and whether it still answers.
ECHOES = {
    "header value": ("HTTP/1.1 200 OK\r\nX-Echo: %s\r\n" + _BODY, True),
    "header name": ("HTTP/1.1 200 OK\r\nX-%s: 1\r\n" + _BODY, True),
    "status text": ("HTTP/1.1 200 %s\r\n" + _BODY, True),
    "redirect": ("HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:1/?k=%s\r\nContent-Length: 0\r\n\r\n", False),
    "refusal": ("HTTP/1.1 401 %s\r\nContent-Length: 0\r\n\r\n", False),
    "broken status line": ("NOPE %s\r\n\r\n", False),
    "broken header line": ("HTTP/1.1 200 OK\r\n%s\r\n\r\n", False),
    "broken chunk": ("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%s\r\n", False),
}


async def test_a_key_repeated_outside_the_answer_text_reaches_no_log_line_reply_or_file(hub, providers, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpcore.http11").debug("another client %s", "is still logged")
    key = KEYS["alpha"]
    for number, (place, (answer, answers)) in enumerate(ECHOES.items()):
        server, url = await _raw_server((answer % key).encode())
        async with server:
            name = f"echo-{number}"
            body = {"key": name, "name": name, "base_url": url, "model": MODEL,
                    "auth_type": "bearer", "data_policy": "local"}
            assert (await hub.app.post(PATH, json=body)).status_code == 200
            stored = await hub.app.put(f"{PATH}/{name}/credential", json={"secret": key})
            assert stored.status_code == 200
            await activate(hub, name)
            for path in ("/chat", "/chat/stream"):
                reply = await turn(hub, path)
                text = reply["reply" if path == "/chat" else "text"]
                assert (text == "fine") is answers, (place, text)
                assert key not in json.dumps(reply), place
        records = [record.name for record in caplog.records
                   if key.lower() in logging.Formatter().format(record).lower()]
        assert records == [], place
    assert "another client is still logged" in caplog.text
    assert key not in (await hub.app.get("/memory")).text and files_holding(hub.root, key) == []


async def test_a_key_repeated_in_the_refusal_of_a_key_check_reaches_no_log_line_or_reply(hub, providers, caplog):
    """The check reads why it was refused (H008), and that text may be broken and hold the key."""
    caplog.set_level(logging.DEBUG)
    key = KEYS["alpha"]
    server, url = await _raw_server(
        f"HTTP/1.1 403 Forbidden\r\nTransfer-Encoding: chunked\r\n\r\n{key}\r\n".encode())
    async with server:
        await add(hub, SimpleNamespace(name="alpha", url=url))
        await activate(hub, "alpha")
        checked = await hub.app.post(f"{PATH}/alpha/validate", json={})
    assert checked.json()["ok"] is False and checked.json()["status_code"] == 403, checked.text
    assert key not in checked.text
    assert [record.name for record in caplog.records
            if key in logging.Formatter().format(record)] == []


def test_the_key_is_withheld_wherever_the_answer_is_cut_and_other_text_is_not_delayed():
    key = "synthetic-key-0001"
    whole = f"data: a {key} b\n\n".encode()
    for cut in range(len(whole) + 1):
        guard = _KeyFilter(key)
        parts = [guard.feed(whole[:cut]), guard.feed(whole[cut:]), guard.flush()]
        assert b"".join(parts) == b"data: a [endpoint key withheld] b\n\n", cut
    guard = _KeyFilter(key)
    assert guard.feed(b"data: hello\n\n") == b"data: hello\n\n"
    assert guard.feed(b"x synthetic-") == b"x " and guard.flush() == b"synthetic-"


#: Encoders that write "/", "+" or "=" in their own way, and a request quoted inside an answer.
SPELLINGS = {
    "as it is": lambda key: key,
    "PHP": lambda key: key.replace("/", "\\/"),
    ".NET": lambda key: key.replace("+", "\\u002B"),
    "Gson": lambda key: key.replace("=", "\\u003d"),
    "every character": lambda key: "".join(f"\\u{ord(char):04x}" for char in key),
    "quoted twice": lambda key: key.replace("/", "\\\\\\/").replace("+", "\\\\u002b"),
    "in an address": lambda key: quote(key, safe=""),
    "in a page": lambda key: key.replace("/", "&#x2F;").replace("=", "&#61;"),
}
SHARP_KEY = "k7Qd/x9+VbT2mLw4Zs8Rj1Hy6Nc3Pf5Ga=="


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_key_is_withheld_in_every_spelling_and_the_answer_still_parses(spelling):
    written = SPELLINGS[spelling](SHARP_KEY)
    answer = '{"content": "say \\"KEY\\" 100% \\\\ \\u00e9\\n &amp; &#38;"}'
    whole = answer.replace("KEY", written).encode()
    expected = json.loads(answer.replace("KEY", "[endpoint key withheld]"))
    for cut in range(len(whole) + 1):
        guard = _KeyFilter(SHARP_KEY)
        parts = [guard.feed(whole[:cut]), guard.feed(whole[cut:]), guard.flush()]
        assert json.loads(b"".join(parts)) == expected, cut
    guard = _KeyFilter(SHARP_KEY)
    assert json.loads(b"".join([*(guard.feed(bytes([byte])) for byte in whole), guard.flush()])) == expected


@pytest.mark.parametrize("key", ["synthetic\\key-0001", 'synthetic"key-0001', "synthetic%41key-0001", "synthetic-key-01\\"])
def test_a_key_that_itself_needs_escaping_is_withheld(key):
    for written in (key, json.dumps(key)[1:-1], quote(key, safe="")):
        guard = _KeyFilter(key)
        out = guard.feed(f'{{"content": "{written} b"}}'.encode()) + guard.flush()
        assert b"withheld]" in out and b"0001" not in out and b"key-01" not in out, written


def test_an_answer_without_the_key_passes_unchanged_and_a_run_of_backslashes_is_not_kept():
    text = json.dumps({"content": 'C:\\new "x" 50% off & more \u00e9\n' * 50}).encode()
    guard = _KeyFilter(SHARP_KEY)
    assert b"".join([*(guard.feed(text[at:at + 7]) for at in range(0, len(text), 7)), guard.flush()]) == text
    guard = _KeyFilter(SHARP_KEY)
    passed = sum(len(guard.feed(b"\\" * 1000)) for _ in range(20))
    assert passed >= 19_900 and passed + len(guard.flush()) == 20_000


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_key_with_escaped_characters_reaches_no_reply_history_or_file(hub, providers, path):
    for number, (name, spell) in enumerate(SPELLINGS.items()):
        answer = json.dumps({"choices": [{"message": {"content": "sent with KEY"}, "finish_reason": "stop"}]})
        answer = answer.replace("KEY", spell(SHARP_KEY))
        server, url = await _raw_server(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(answer)}\r\n\r\n{answer}".encode())
        async with server:
            body = {"key": f"echo-{number}", "name": name, "base_url": url, "model": MODEL,
                    "auth_type": "bearer", "data_policy": "local"}
            assert (await hub.app.post(PATH, json=body)).status_code == 200
            stored = await hub.app.put(f"{PATH}/echo-{number}/credential", json={"secret": SHARP_KEY})
            assert stored.status_code == 200
            await activate(hub, f"echo-{number}")
            reply = await turn(hub, path)
            assert reply["reply" if path == "/chat" else "text"] == "sent with [endpoint key withheld]", name
            assert SHARP_KEY not in json.dumps(reply)
    assert SHARP_KEY not in (await hub.app.get("/memory")).text and files_holding(hub.root, SHARP_KEY) == []


async def test_a_placeholder_key_of_a_local_server_does_not_change_its_answers(hub, providers, monkeypatch):
    monkeypatch.setitem(KEYS, "alpha", "lm-studio")
    providers["alpha"].reply = "Open LM Studio at the lm-studio folder"
    await add(hub, providers["alpha"], extra_headers={"X-Title": "lm-studio client"})
    await activate(hub, "alpha")
    assert (await turn(hub))["reply"] == "Open LM Studio at the lm-studio folder"


@pytest.mark.parametrize("key,masked", [
    ("lm-studio", False), ("not-needed", False), ("sk-no-key-required", False), ("Placeholder", False),
    ("12345678", False), ("short-1", False),
    ("synthetic-key-0001", True), ("aBcDeFgHiJkL", True), ("correct-horse-battery-staple", True),
])
def test_only_a_key_that_is_not_ordinary_words_is_searched_for_in_answers(key, masked):
    guard = _KeyFilter(key)
    out = guard.feed(f"a {key} b\n".encode()) + guard.flush()
    assert (key.encode() not in out) is masked


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_stopping_a_turn_hangs_up_on_the_endpoint_and_frees_the_switch(
        hub, providers, path, caplog):
    caplog.set_level(logging.DEBUG)
    for server in providers.values():
        await add(hub, server)
    await activate(hub, "alpha")
    providers["alpha"].hold = True

    def possibly_sent():
        rows = EGRESS_MONITOR.snapshot(limit=500)["recent"]
        return sum("custom:alpha" in row["plugin"] and "possibly sent" in row["reason"] for row in rows)

    earlier = possibly_sent()
    turn_id = "0" * 31 + "7"
    sending = asyncio.create_task(hub.app.post(
        path, json={"message": "Friday, a long answer.", "agent": AGENT, "session_id": "selected"},
        headers={"X-Nerva-Turn-Id": turn_id}))
    assert await asyncio.to_thread(providers["alpha"].entered.wait, 10)
    stopped = await hub.app.post("/chat/interrupt", json={"turn_id": turn_id})
    assert stopped.json()["interrupted"] == 1
    reply = await asyncio.wait_for(sending, 10)
    assert reply.status_code == 200
    # The connection was closed at the endpoint, not left to finish and bill in the background.
    assert await asyncio.to_thread(providers["alpha"].gone.wait, 5)
    assert providers["beta"].seen == []
    # What was sent is counted, with a size nobody claims to know.
    if path == "/chat":
        usage = reply.json().get("reply_usage")
        assert usage is None or usage["estimated_cost_usd"] is None
    assert possibly_sent() == earlier + 1
    # No retry, and the lease is free: the switch is accepted at once and serves the next turn.
    assert len(providers["alpha"].seen) == 1
    await activate(hub, "beta")
    assert (await turn(hub))["model_calls"] == [{"provider": "custom:beta", "model": MODEL}]
    assert len(providers["alpha"].seen) == 1
    for key in KEYS.values():
        assert key not in caplog.text and key not in reply.text


class _Hub:
    def __init__(self):
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        return {"identity": "custom:lab", "revision": 2, "options": {
            "extra_headers": ["x-title"], "extra_body": [], "input_usd_per_mtok": 0.0,
            "output_usd_per_mtok": 0.0, "unexpected": "hidden words"}}


def _cli(*args):
    fake, out, err = _Hub(), io.StringIO(), io.StringIO()
    code = main(["provider", "custom", *args], context=Context(
        environ={}, out=out, err=err, inp=io.StringIO(""), client_factory=lambda _env: fake))
    return code, fake.calls, out.getvalue() + err.getvalue()


def test_the_command_line_replaces_options_and_prints_only_their_names():
    code, calls, output = _cli("configure", "lab", "--revision", "1", "--header", "X-Title: home: hub",
                               "--body", '{"top_p": 0.5}', "--input-price", "0", "--output-price", "0")
    assert code == 0
    assert calls == [("PUT", "/api/admin/llm/custom-endpoints/lab", {"expected_revision": 1, "options": {
        "extra_headers": {"X-Title": "home: hub"}, "extra_body": {"top_p": 0.5},
        "input_usd_per_mtok": 0.0, "output_usd_per_mtok": 0.0}})]
    assert json.loads(output)["options"] == {
        "extra_headers": ["x-title"], "input_usd_per_mtok": 0.0, "output_usd_per_mtok": 0.0}
    assert "hidden words" not in output and "home: hub" not in output
    assert _cli("configure", "lab", "--revision", "1")[1][0][2]["options"] == {}
    for bad in (["--header", "no colon"], ["--body", "{nope"], ["--header", "A: 1", "--header", "A: 2"]):
        code, calls, _ = _cli("configure", "lab", "--revision", "1", *bad)
        assert code == 2 and calls == []
