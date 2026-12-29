"""D24: a connected service that refuses says which of five things happened, and to whom.

Every request here goes through the real entry point (an approved task on the autonomy queue,
Pepper's mail and calendar skills) and the real ``PluginHTTPClient``; only the wire is a fake.
"""

import asyncio
import importlib.util
import json
import logging
import traceback
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from agents.core import connector_failures, env_config, http_client, plugin_gate, resilience
from agents.core.autonomy.call_broker import CallBroker
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker, InterruptBudget
from agents.core.plugins import oauth
from agents.core.plugins.gmail_plugin import GmailPlugin
from agents.core.plugins.google_calendar import GoogleCalendarPlugin
from agents.core.plugins.postiz import PostizPlugin
from agents.core.security.secret_broker import SecretBroker
from agents.core.social import SocialBroker
from agents.core.writeback import LIVE_FLAG, WriteBackBroker

ROOT = Path(__file__).resolve().parent.parent
KEY, API_KEY, TEXT = "KEYMARKER-9f1", "APIKEYMARKER-7c2", "PAYLOADMARKER"
MARKERS = (KEY, API_KEY, TEXT)
SCOPES = " ".join(oauth.GOOGLE_SCOPES.values())


@pytest.fixture
def wire(monkeypatch, caplog):
    """``wire(name, answer)``: the plugin client *name* gets *answer* for every request.
    An answer that is an exception is raised; an error body also repeats the request."""
    monkeypatch.setattr(resilience, "_circuit_breakers", {})
    monkeypatch.setattr(connector_failures, "_reported", set())

    async def at_once(_seconds):
        return None

    monkeypatch.setattr(resilience, "asyncio", SimpleNamespace(
        wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError, sleep=at_once))
    asked = []

    def connect(name, answer):
        def serve(request):
            asked.append(request)
            said = answer(request) if callable(answer) else answer
            if isinstance(said, Exception):
                raise said
            return said

        monkeypatch.setitem(http_client._clients, name, http_client.PluginHTTPClient(
            name, resolver=lambda host, mode="public": (["93.184.216.34"], None),
            transport_factory=lambda _target: httpx.MockTransport(serve)))
        return asked

    caplog.set_level(logging.DEBUG)
    return connect


def _logged(caplog):
    return "\n".join(r.getMessage() + "".join(traceback.format_exception(*r.exc_info) if r.exc_info else "")
                     for r in caplog.records)


def _clean(caplog, *replies):
    for where, text in (("log", _logged(caplog)), ("reply", json.dumps(replies, default=str))):
        assert not [m for m in MARKERS if m in text], where


# ── the write path: request, approve, run ───────────────────────────────────

FIELDS = {
    "github": ("create_issue", {"repo": f"o/{TEXT}", "title": TEXT}),
    "trello": ("create_card", {"list_id": TEXT, "name": TEXT}),
    "linear": ("create_issue", {"team_id": TEXT, "title": TEXT}),
    "todoist": ("create_task", {"content": TEXT}),
}


async def _approved_write(monkeypatch, tmp_path, target, *, account=None):
    monkeypatch.setenv(LIVE_FLAG, "1")
    prefix = f"{target}_{account}" if account else target
    secrets = SecretBroker()
    secrets.put(f"{prefix}_token", KEY)
    secrets.put(f"{prefix}_api_key", API_KEY)
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    try:
        broker = WriteBackBroker(enqueue=queue.enqueue, secret_broker=secrets)
        worker = AutonomyWorker(queue, executor=broker.execute)
        action, fields = FIELDS[target]
        asked = broker.request(target, action, fields, account_id=account)
        await worker.apply_decision(asked["task_id"], "accept", decided_by="owner")
        await worker.tick()
        return queue.get(asked["task_id"]).result
    finally:
        queue.close()


def _refusal(status, message="", headers=None, **body):
    return httpx.Response(status, headers=headers, json={**body, "message": message, "you_sent": MARKERS})


@pytest.mark.parametrize("target, answer, reason, step", [
    ("trello", httpx.Response(401, text=f"invalid token {KEY}"), "sign_in_expired", "trello_token and trello_api_key"),
    ("trello", httpx.Response(401, text="unauthorized permission requested"), "scope_missing", "permission"),
    ("github", _refusal(401, "Bad credentials"), "sign_in_expired", "github_token"),
    ("github", _refusal(403, "Resource not accessible by personal access token"), "scope_missing", "github_token"),
    ("github", _refusal(404, "Not Found", {"X-OAuth-Scopes": "gist", "X-Accepted-OAuth-Scopes": "public_repo, repo"}),
     "scope_missing", "github_token"),
    ("github", _refusal(403, "Repository was archived so is read-only."), "action_denied", "Ask whoever manages it"),
    ("github", _refusal(403, "You have exceeded a secondary rate limit"), "temporary_fault", "few minutes"),
    ("github", _refusal(403, "", {"X-RateLimit-Remaining": "0"}), "temporary_fault", "few minutes"),
    ("github", _refusal(429), "temporary_fault", "few minutes"),
    ("github", _refusal(503), "temporary_fault", "few minutes"),
    ("github", httpx.ReadTimeout(f"timed out {TEXT} {KEY}"), "temporary_fault", "look in GitHub before you ask again"),
    ("github", httpx.ConnectError(f"refused {TEXT}"), "temporary_fault", "few minutes"),
    ("github", _refusal(422, "Validation Failed"), "client_error", "names and ids"),
    # Linear refuses with HTTP 200; before, that was reported as a write that was made.
    ("linear", httpx.Response(200, json={"errors": [{"message": f"no {TEXT}", "extensions": {"code": "FORBIDDEN"}}]}),
     "action_denied", "Ask whoever manages it"),
    ("linear", httpx.Response(400, json={"errors": [{"extensions": {"code": "AUTHENTICATION_ERROR"}}]}),
     "sign_in_expired", "linear_token"),
])
async def test_an_approved_write_that_fails_says_why_and_leaks_nothing(
        monkeypatch, tmp_path, caplog, wire, target, answer, reason, step):
    asked = wire(f"writeback_{target}", answer)
    result = await _approved_write(monkeypatch, tmp_path, target)
    assert len(asked) == 1
    assert (result["status"], result["reason"]) == ("failed", reason)
    failure = result["failure"]
    assert failure["class"] == ("other" if reason == "client_error" else reason)
    assert (failure["service"], failure["account"]) == (target, "default")
    assert step in failure["next_step"]
    assert (failure.get("status") is not None) == (isinstance(answer, httpx.Response) and answer.status_code != 200)
    assert ("needs" in result) == (reason in ("sign_in_expired", "scope_missing"))
    assert f"service={target} class={failure['class']} status={failure.get('status', 'none')}" in _logged(caplog)
    _clean(caplog, result)


async def test_the_failure_names_the_account_that_was_used(monkeypatch, tmp_path, caplog, wire):
    wire("writeback_trello", httpx.Response(401, text="expired token"))
    result = await _approved_write(monkeypatch, tmp_path, "trello", account="work")
    assert result["failure"]["account"] == "work"
    assert result["needs"] == ["secret:trello_work_token", "secret:trello_work_api_key"]
    assert "trello_work_token" in result["failure"]["next_step"]


async def test_a_write_that_was_made_leaves_no_address_in_the_log_either(monkeypatch, tmp_path, caplog, wire):
    asked = wire("writeback_trello", httpx.Response(200, json={"id": "card"}))
    result = await _approved_write(monkeypatch, tmp_path, "trello")
    assert result["status"] == "ok" and KEY in str(asked[0].url)      # Trello takes its key there
    _clean(caplog, result)


async def test_a_key_that_its_source_has_ended_is_an_expired_sign_in(monkeypatch, tmp_path, caplog, wire):
    wire("writeback_github", http_client.EndedKeyRefused(f"egress blocked: {TEXT}"))
    result = await _approved_write(monkeypatch, tmp_path, "github")
    assert result["reason"] == "sign_in_expired" and "secret source" in result["failure"]["next_step"]
    _clean(caplog, result)


# ── the other approved writes: a post, a scheduled post, a call ─────────────

@pytest.mark.parametrize("service, answer, reason, step", [
    ("x", _refusal(401), "sign_in_expired", "x_api_token"),
    ("x", _refusal(403, detail="Your client app is not configured with the appropriate oauth1 app permissions"),
     "scope_missing", "x_api_token"),
    ("x", _refusal(403, detail="You are not permitted to perform this action."), "action_denied", "Ask whoever"),
    ("x", httpx.ReadTimeout(f"timed out {TEXT}"), "temporary_fault", "look in X before you ask again"),
    ("postiz", _refusal(401), "sign_in_expired", "POSTIZ_API_KEY"),
    ("postiz", _refusal(503), "temporary_fault", "few minutes"),
    ("postiz", _refusal(400), "client_error", "names and ids"),
    ("twilio", _refusal(401, "Authenticate", code=20003), "sign_in_expired", "twilio_auth_token"),
    ("twilio", _refusal(403), "action_denied", "Ask whoever"),
    ("twilio", httpx.ConnectError(f"refused {TEXT}"), "temporary_fault", "few minutes"),
    ("telnyx", _refusal(429), "temporary_fault", "few minutes"),
])
async def test_an_approved_post_or_call_that_fails_says_why_too(
        monkeypatch, tmp_path, caplog, wire, service, answer, reason, step):
    monkeypatch.setattr(plugin_gate, "_DYNAMIC_DOMAINS", {})
    secrets = SecretBroker()
    secrets.put("x_api_token", KEY)
    secrets.put("twilio_auth_token", KEY)
    secrets.put("telnyx_api_key", KEY)
    asked = wire({"x": "social_x", "postiz": "postiz"}.get(service, f"call_{service}"), answer)
    if service in ("twilio", "telnyx"):        # with the hub's budget, which records each call, and without
        budget = InterruptBudget() if service == "twilio" else None
        broker = CallBroker(secret_broker=secrets, budget=budget,
                            config={"twilio": {"account_sid": API_KEY, "from": "+1555"}})
        payload = broker.request("+40700", TEXT, provider=service)["payload"]
    else:
        broker = SocialBroker(secret_broker=secrets, postiz_resolver=lambda: PostizPlugin(
            "https://posts.example", KEY))
        fields = {"text": TEXT, "recipient": TEXT, "integration_id": TEXT, "publish_at": "2026-06-01"}
        payload = broker.request(service, "dm" if service == "x" else "schedule", fields)["payload"]
    result = await broker.execute(SimpleNamespace(id=7, payload=payload))
    assert len(asked) == 1
    assert (result["status"], result["reason"]) == ("failed", reason)
    failure = result["failure"]
    assert failure["class"] == ("other" if reason == "client_error" else reason)
    assert failure["service"] == service and step in failure["next_step"]
    _clean(caplog, result)


# ── Gmail and Google Calendar, through the skills that ask them ─────────────

@pytest.fixture
def google(monkeypatch, tmp_path):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", Fernet(Fernet.generate_key()))
    for name in ("GMAIL_ACCESS_TOKEN", "GOOGLE_CALENDAR_TOKEN"):
        monkeypatch.setenv(name, "")
    return lambda scope=SCOPES: oauth.save_token(
        "google", {"access_token": KEY, "refresh_token": API_KEY, "scope": scope})


def _skill(name):
    spec = importlib.util.spec_from_file_location(f"d24_{name}", ROOT / "optional-skills" / name / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _google_error(status, reason, message=""):
    return httpx.Response(status, json={"error": {"code": status, "message": f"{message} {TEXT} {KEY}",
                                                  "errors": [{"reason": reason}]}})


GOOGLE_ANSWERS = [
    (_google_error(401, "authError"), "sign_in_expired", "expirat"),
    (_google_error(403, "insufficientPermissions", "Insufficient Permission"), "scope_missing", "permisiunea"),
    (_google_error(403, "forbidden", "Forbidden"), "action_denied", "nu permite"),
    (_google_error(403, "rateLimitExceeded"), "temporary_fault", "nu răspunde acum"),
    (_google_error(429, "rateLimitExceeded"), "temporary_fault", "nu răspunde acum"),
    (_google_error(503, "backendError"), "temporary_fault", "nu răspunde acum"),
    (httpx.ReadTimeout(f"timed out {TEXT}"), "temporary_fault", "nu răspunde acum"),
]


def _google_side(answer):
    """Google's API gives *answer*; its sign-in service does not renew an expired sign-in."""
    def serve(request):
        if request.headers["host"] == "oauth2.googleapis.com":
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": f"{API_KEY}"})
        return answer
    return serve


@pytest.mark.parametrize("answer, failure_class, said", GOOGLE_ANSWERS)
async def test_mail_and_calendar_say_which_fault_it_is_each_time_they_are_asked(
        monkeypatch, caplog, wire, google, answer, failure_class, said):
    google()
    for name in ("gmail", "google-calendar"):
        wire(name, _google_side(answer))
    mail, calendar = GmailPlugin(), GoogleCalendarPlugin()
    triage, agenda = _skill("email_triage"), _skill("calendar")
    monkeypatch.setattr(triage, "_gmail", mail)
    monkeypatch.setattr(agenda, "_plugin", calendar)
    replies = []
    for _tick in range(5):                    # the breaker must not turn a refusal into "busy"
        for service, read in (("gmail", mail.list_messages(query=TEXT)), ("google_calendar", calendar.list_events())):
            [row] = await read
            replies.append(row)
            assert row["error"]
            assert row["failure"]["class"] == failure_class
            assert (row["failure"]["service"], row["failure"]["account"]) == (service, "google")
            assert row["failure"]["next_step"]
    lines = [r for r in caplog.records if "connector request failed" in r.getMessage() and r.levelno > logging.DEBUG]
    assert len(lines) == 2                    # a polled account that stays broken is said once each
    answers = [await triage.triage(TEXT), await agenda.today(), await agenda.free("tomorrow at 3pm")]
    resilience._circuit_breakers.clear()      # the write is sent, not stopped by an open breaker
    calendar.client.circuit_breaker.reset()
    answers.append(await agenda.add_event(f"{TEXT}|2026-06-01T10:00|2026-06-01T11:00"))
    assert all(said in text for text in answers), answers
    assert "Nu am putut crea evenimentul" in answers[-1]
    # A request that was cut off may have made the event: the owner is told to look first.
    assert ("verifică în Google Calendar" in answers[-1]) == isinstance(answer, httpx.ReadTimeout)
    assert not any("verifică în" in text for text in answers[:-1])
    _clean(caplog, replies, answers)


async def test_a_permission_left_unticked_is_not_a_missing_sign_in(caplog, wire, google):
    google(oauth.GOOGLE_SCOPES["calendar"])
    asked = wire("gmail", httpx.Response(200, json={}))
    [row] = await GmailPlugin().list_messages()
    assert row["failure"]["class"] == "scope_missing" and "leave every box ticked" in row["failure"]["next_step"]
    assert asked == []


async def test_the_calendar_skill_uses_the_sign_in_of_the_hub_and_names_a_missing_permission(
        monkeypatch, wire, google):
    agenda = _skill("calendar")
    ask = (agenda.today, lambda: agenda.free("tomorrow"), lambda: agenda.add_event("a|b|c"))
    wire("google-calendar", httpx.Response(200, json={"items": [], "id": "1"}))
    for scope, said in ((oauth.GOOGLE_SCOPES["gmail"], "nu are permisiunea necesară"), (SCOPES, None)):
        google(scope)
        for command in ask:
            monkeypatch.setattr(agenda, "_plugin", None)       # as after a restart
            answer = await command()
            assert "nu e conectat" not in answer and (said is None or said in answer), answer


async def test_a_stop_by_this_hub_does_not_turn_into_a_busy_service(caplog, wire, google):
    google()
    for name in ("gmail", "google-calendar"):
        wire(name, http_client.PluginEgressError("egress blocked by kernel: no"))
    mail, calendar = GmailPlugin(), GoogleCalendarPlugin()
    for _tick in range(8):                    # more than any breaker's threshold
        for read in (mail.list_messages(), calendar.list_events()):
            [row] = await read
            assert row["failure"]["class"] == "other" and "network rule" in row["failure"]["next_step"]


async def test_an_approved_write_stopped_by_this_hub_does_not_turn_into_a_busy_service_either(
        monkeypatch, tmp_path, wire):
    wire("writeback_github", http_client.PluginEgressError("egress blocked: website_blocked"))
    steps = []
    for turn in range(7):
        (tmp_path / str(turn)).mkdir()
        steps.append((await _approved_write(monkeypatch, tmp_path / str(turn), "github"))["failure"]["next_step"])
    assert all("network rule" in step for step in steps), steps


@pytest.mark.parametrize("stopped, failure_class", [
    (http_client.PluginEgressError("egress blocked by kernel: no"), "other"),
    (httpx.ReadTimeout("slow"), "temporary_fault"),
])
async def test_a_sign_in_that_cannot_be_renewed_now_keeps_its_reason_and_made_no_event(
        wire, google, stopped, failure_class):
    google()

    def serve(request):
        if request.headers["host"] == "oauth2.googleapis.com":
            raise stopped
        return httpx.Response(401)

    wire("google-calendar", serve)
    calendar = GoogleCalendarPlugin()
    with pytest.raises(connector_failures.ConnectorFailure) as failed:
        await calendar.create_event(TEXT, "a", "b")
    assert failed.value.failure_class == failure_class
    assert "carried out" not in failed.value.next_step       # Google refused the only request it got
    if failure_class == "other":
        for _tick in range(8):
            [row] = await calendar.list_events()
            assert row["failure"]["class"] == "other"


@pytest.mark.parametrize("cut", [httpx.ReadTimeout("slow"), TimeoutError(), httpx.RemoteProtocolError("gone"),
                                 httpx.Response(502), httpx.DecodingError("half an answer")])
async def test_a_write_that_may_have_been_made_is_sent_once_and_says_so(wire, google, cut):
    """Sent again, it could make a second event or mail; and the breaker that opens on the way
    would hide that the first one may have arrived."""
    google()
    asked = wire("google-calendar", cut)
    wire("gmail", cut)
    # Reads failed just before: one more failure opens the breaker of the client.
    calendar, mail = GoogleCalendarPlugin(), GmailPlugin()
    for plugin in (calendar, mail):
        plugin.client.circuit_breaker.failure_count = 4
    for write, label in ((lambda: calendar.create_event(TEXT, "a", "b"), "Google Calendar"),
                         (lambda: calendar.delete_event(TEXT), "Google Calendar"),
                         (lambda: mail.send_email(TEXT, TEXT, TEXT), "Gmail")):
        asked.clear()
        resilience._circuit_breakers.clear()
        calendar.client.circuit_breaker.state = mail.client.circuit_breaker.state = "closed"
        with pytest.raises(connector_failures.ConnectorFailure) as failed:
            await write()
        assert failed.value.failure_class == "temporary_fault"
        assert f"It may have been carried out: look in {label}" in failed.value.next_step
        assert len(asked) == 1


@pytest.mark.parametrize("body", ["", "<html>", "[]"])
async def test_an_event_that_google_took_is_made_even_when_its_answer_cannot_be_read(
        monkeypatch, wire, google, body):
    google()
    asked = wire("google-calendar", httpx.Response(200, text=body))
    agenda = _skill("calendar")
    monkeypatch.setattr(agenda, "_plugin", GoogleCalendarPlugin())
    assert (await agenda.add_event("a|b|c")).endswith("(b – c). [?]")
    assert len(asked) == 1


async def test_a_write_that_did_not_arrive_is_still_tried_again(wire, google):
    google()
    answers = [httpx.ConnectError("no"), httpx.Response(503), httpx.Response(200, json={"id": "1"})]
    asked = wire("google-calendar", lambda _request: answers.pop(0))
    assert (await GoogleCalendarPlugin().create_event(TEXT, "a", "b"))["id"] == "1"
    assert len(asked) == 3


async def test_the_next_step_names_the_variable_that_holds_the_sign_in_wherever_it_was_set(
        monkeypatch, wire, google):
    wire("gmail", httpx.Response(401))
    monkeypatch.setattr(env_config, "_PINNED", {"GMAIL_ACCESS_TOKEN": KEY})   # by an administrator
    [row] = await GmailPlugin(access_token=env_config.env_str("GMAIL_ACCESS_TOKEN")).list_messages()
    assert row["failure"]["class"] == "sign_in_expired"
    assert "Remove GMAIL_ACCESS_TOKEN" in row["failure"]["next_step"]


async def test_google_not_renewing_because_it_is_down_is_not_an_expired_sign_in(wire, google):
    google()

    def serve(request):
        return httpx.Response(503 if request.headers["host"] == "oauth2.googleapis.com" else 401)

    wire("gmail", serve)
    wire("google-calendar", serve)
    [row] = await GmailPlugin().list_messages()
    assert (row["failure"]["class"], row["failure"]["status"]) == ("temporary_fault", 503)


async def test_messages_that_cannot_be_read_are_not_an_empty_inbox(caplog, wire, google):
    google()

    def serve(request):
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "gone"}, {"id": "kept"}]})
        if request.url.path.endswith("/gone"):
            return httpx.Response(404)
        return refused or httpx.Response(200, json={"payload": {"headers": [{"name": "Subject", "value": TEXT}]}})

    wire("gmail", serve)
    refused = None
    assert [m["id"] for m in await GmailPlugin().list_messages()] == ["kept"]     # one is gone, the rest stay
    refused = _google_error(403, "insufficientPermissions")
    [row] = await GmailPlugin().list_messages()
    assert row["failure"]["class"] == "scope_missing"


async def test_mail_and_calendar_writes_raise_the_class_and_log_no_payload(caplog, wire, google):
    google()
    denied = _google_error(403, "forbidden")
    for name in ("gmail", "google-calendar"):
        wire(name, denied)
    mail, calendar = GmailPlugin(), GoogleCalendarPlugin()
    for write in (lambda: mail.send_email(TEXT, TEXT, TEXT), lambda: calendar.create_event(TEXT, "a", "b"),
                  lambda: calendar.update_event(TEXT, summary=TEXT), lambda: calendar.delete_event(TEXT)):
        with pytest.raises(connector_failures.ConnectorFailure) as stopped:
            await write()
        assert stopped.value.failure_class == "action_denied"
        _clean(caplog, str(stopped.value), stopped.value.public())
    for name in ("gmail", "google-calendar"):
        wire(name, httpx.Response(200, json={"id": "1"}))
    assert await GmailPlugin().send_email(TEXT, TEXT, TEXT) is True
    calendar = GoogleCalendarPlugin()
    assert (await calendar.create_event(TEXT, "a", "b"))["id"] == "1"
    assert await calendar.update_event(TEXT, summary=TEXT) and await calendar.delete_event(TEXT)
    _clean(caplog)
