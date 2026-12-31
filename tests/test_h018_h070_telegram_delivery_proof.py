"""H018 and H070: a message addressed from the shell and a file named in a reply arrive on Telegram once,
in the chat they were for, and the person who sent them is told what Telegram confirmed.

The hub is the real app with its lifespan, the commands are the real ``nerva``, and Telegram answers on
loopback under the certificate of ``api.telegram.org``: what is checked is what went over the wire.
"""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import re
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.cli.client import HubClient
from agents.cli.nerva import Context, main
from agents.core.channels import delivery_ledger, live_trial, media_delivery
from agents.core.channels import telegram as telegram_module
from tests.support import telegram_setup
from tests.support.telegram_setup import GOOD, nerva
from tests.telegram_hub import _form
from tests.test_g16_channel_media_sms import _make_link

OWNER, GROUP = 41018070, -1007018070
ADMIN = {"X-Admin-Token": "adm-setup"}
PNG = live_trial.picture()


class _Handler(telegram_setup._Handler):
    """Telegram's side of a send: the body as it came, and the answers a test scripts per method."""

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        method = self.path.rsplit("/", 1)[-1]
        kind = self.headers.get("Content-Type") or ""
        files: dict = {}
        if kind.startswith("multipart"):
            body, files = _form(SimpleNamespace(headers={"content-type": kind}, content=raw))
        else:
            body = json.loads(raw) if raw else {}
        if not method.startswith(("send", "edit")) or method == "sendChatAction":
            self._method(method, body)
            return
        sink = self.server.sink
        with sink.changed:
            answer = sink.script.get(method, []).pop(0) if sink.script.get(method) else None
        if answer == "lost":                        # it has the message, and its answer never comes back
            self.close_connection = True
        elif isinstance(answer, tuple):
            self._answer(answer[0], {"ok": False, "description": answer[1]})
        else:
            chat = answer if type(answer) is int else int(body["chat_id"])
            self._answer(200, {"ok": True, "result": {"message_id": body.get("message_id") or sink.next_number(),
                                                       "chat": {"id": chat}}})
        with sink.changed:
            sink.sent.append((method, body, files))
            sink.changed.notify_all()


class BotApi(telegram_setup.BotApi):
    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self._server.RequestHandlerClass = _Handler
        self.sent: list[tuple[str, dict, dict]] = []
        self.script: dict[str, list] = {}
        self.changed = threading.Condition()

    def until(self, done, seconds: float = 15.0) -> list:
        with self.changed:
            assert self.changed.wait_for(lambda: done(self.sent), seconds), self.sent
            return list(self.sent)


def uploads(sent) -> list[tuple[str, bytes]]:
    return [(method, next(iter(files.values()))[1]) for method, _body, files in sent if files]


def words(sent) -> str:
    return "\n".join(str(body.get("text", "")) for _method, body, _files in sent)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One hub with a connected bot, for the whole file."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import channel_config, estop, integration_keys, safe_mode, settings_db
    from agents.core.channels import send_rate_limit
    from tests.golden_harness import FAKE_MODEL, FakeBackend

    folder = tmp_path_factory.mktemp("h018")
    patch, model = pytest.MonkeyPatch(), FakeBackend()
    for name in ("TELEGRAM_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "http_proxy",
                 "all_proxy", "no_proxy", "SSL_CERT_FILE", "AUTONOMY_OWNER_CHAT_ID", "JARVIS_ACTION_KERNEL",
                 "NERVA_ACTION_KERNEL", "JARVIS_SAFE_MODE", "NERVA_SAFE_MODE", "JARVIS_PROFILE", "NERVA_PROFILE",
                 "JARVIS_USER_HOME", "NERVA_USER_HOME", "JARVIS_MEMORY_DIR", "JARVIS_PROXY", "NERVA_PROXY",
                 "JARVIS_NO_PROXY", "NERVA_NO_PROXY", "JARVIS_CA_BUNDLE", "NERVA_CA_BUNDLE",
                 "JARVIS_MEDIA_DELIVERY_DIRS", "JARVIS_MEDIA_DELIVERY_MAX_BYTES",
                 "JARVIS_CHANNEL_SEND_RATE", "JARVIS_CHANNEL_SEND_RATES"):
        patch.setenv(name, "")
        patch.delenv(name)
    safe_mode.reset()
    send_rate_limit.reset()
    patch.setattr(integration_keys, "_store_path", lambda: folder / "security" / "secrets.enc")
    patch.setattr(settings_db, "DB_PATH", folder / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setattr(web, "ADMIN_TOKEN", "adm-setup")
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    before = delivery_ledger._STORE
    with BotApi(folder) as api:
        for name, value in {"JARVIS_HOME": str(folder), "TELEGRAM_BOT_TOKEN": GOOD, "TELEGRAM_ALLOWED_USER_IDS": str(OWNER),
                            "HTTPS_PROXY": api.proxy, "SSL_CERT_FILE": api.certificate, "JARVIS_LLM_WARMUP": "0",
                            "JARVIS_INBOUND_BATCH_MS": "0"}.items():
            patch.setenv(name, value)
        settings_db.put_category("autonomy", {"owner_chat_id": str(OWNER)})
        settings_db.put_category("channels", {"rate_limit": 600})
        estop.disengage()
        delivery_ledger.set_store(delivery_ledger.ReliabilityStore(folder / "channel_reliability.db"))
        try:
            with TestClient(web.app) as client:
                router = web.orch.llm_router

                async def detect():
                    router._backend, router._backend_name, router._detected_model = model, "fake-local", FAKE_MODEL
                    router._local_model, router._local_available = FAKE_MODEL, True
                    router._ollama_available = router._cloud_available = router._claude_available = False

                client.portal.call(detect)
                yield SimpleNamespace(client=client, api=api, orch=web.orch, model=model, root=folder,
                                      adapter=web.orch.channels["telegram"])
        finally:
            delivery_ledger.store().close()
            delivery_ledger.set_store(before)
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    patch.undo()


@pytest.fixture
def hub(world):
    if world.adapter._lanes is not None:
        world.client.portal.call(world.adapter._lanes.settle)
    world.api.sent.clear()
    world.api.script.clear()
    yield world
    if world.adapter._lanes is not None:
        world.client.portal.call(world.adapter._lanes.settle)
    world.api.script.clear()


def cli(hub, *argv, **options):
    return nerva(hub.client, *argv, **options)


def rows(state=None):
    found = delivery_ledger.store().recent(limit=200, channel="telegram")
    return [row for row in found if state is None or row["state"] == state]


# ── H018: a message addressed from the shell ─────────────────────────────────


def test_a_send_from_the_shell_reaches_the_owner_chat_and_shows_telegrams_own_number(hub):
    code, out, err = cli(hub, "send", "--channel", "telegram", "-s", "[CI]", "build 7 <finished>")

    assert code == 0, err
    (method, body, _files), = hub.api.sent
    assert method == "sendMessage" and body["chat_id"] == OWNER
    assert body["text"] == "[CI]\n\nbuild 7 &lt;finished&gt;" and body["parse_mode"] == "HTML"
    number = hub.api._numbers
    assert out == f"sent to telegram (chat ...8070, message {number})\n" and str(OWNER) not in out
    assert (rows()[0]["state"], rows()[0]["target"]) == ("sent", str(OWNER))

    code, out, _ = cli(hub, "send", "--channel", "telegram", "--json", "again")
    assert code == 0 and json.loads(out)["receipt"] == {
        "state": "sent", "message_ids": [hub.api._numbers], "chat": "...8070"}
    assert cli(hub, "send", "--channel", "telegram", "-q", "quiet") [:2] == (0, "")


@pytest.mark.parametrize("answer, state, said", [
    ("lost", "unknown", "not confirmed: telegram did not confirm the message: it may have arrived"),
    ((502, "Bad Gateway"), "unknown", "not confirmed: telegram did not confirm the message: it may have arrived"),
    ((400, "Bad Request: can't parse entities"), "failed", "not sent: telegram refused the message: it could not read it"),
], ids=["answer-lost", "telegram-failed", "refused"])
def test_a_script_is_told_whether_a_failed_send_may_have_arrived(hub, answer, state, said):
    hub.api.script["sendMessage"] = [answer] * 2
    code, out, err = cli(hub, "send", "--channel", "telegram", "backup finished")
    assert (code, out, err) == (1, "", said + "\n")
    # Only the refusal is tried in another form (as plain words); what may have arrived is not repeated.
    assert len(hub.api.sent) == (2 if state == "failed" else 1)
    assert rows()[0]["state"] == state

    hub.api.script["sendMessage"] = [answer] * 2
    code, out, _ = cli(hub, "send", "--channel", "telegram", "--json", "backup finished")
    assert code == 1 and json.loads(out)["receipt"] == {"state": state, "message_ids": [], "chat": "...8070"}


def test_a_message_of_which_a_part_arrived_names_that_part(hub, monkeypatch):
    hub.api.script["sendMessage"] = [None, "lost"]
    # The hub puts a long message in several; the shell's own bound is below that length today.
    pieces = telegram_module.chunk
    monkeypatch.setattr(telegram_module, "chunk", lambda text, size: pieces(text, 1000))
    code, _, err = cli(hub, "send", "--channel", "telegram", "a" * 900 + "\n\n" + "b" * 900)
    assert code == 1 and len(hub.api.sent) == 2
    assert err == ("sent in part: telegram took only a part of the message: message "
                   f"{hub.api._numbers} arrived, the rest did not\n")


def test_a_key_keeps_a_script_that_runs_again_from_sending_twice(hub):
    send = ("send", "--channel", "telegram", "--key", "backup-7", "backup finished")
    assert cli(hub, *send)[0] == 0
    code, out, _ = cli(hub, *send)
    assert code == 0 and out == "already sent to telegram with this key; nothing was sent now\n"
    assert len(hub.api.sent) == 1

    # An answer that was lost: the first try may be in the chat, so the second one is held back.
    hub.api.script["sendMessage"] = ["lost"]
    assert cli(hub, *send[:4], "lost-1", "x")[0] == 1
    code, _, err = cli(hub, *send[:4], "lost-1", "x")
    assert code == 1 and err.startswith("not sent: an earlier try with this key may have arrived") and len(hub.api.sent) == 2

    # A definite no is not in the chat: the same key goes again, three times at most.
    hub.api.script["sendMessage"] = [(400, "Bad Request")] * 6
    for _ in range(3):
        assert cli(hub, *send[:4], "refused-1", "x")[0] == 1
    code, _, err = cli(hub, *send[:4], "refused-1", "x")
    assert code == 1 and "every try with this key failed" in err
    assert not hub.api.script["sendMessage"], "three tries, each in its two forms, and no more"


def test_a_key_holds_for_one_destination_and_for_two_scripts_at_once(hub):
    from agents.core import settings_db

    settings_db.put_category("channels", {"directory": {"dev": {"channel": "telegram", "chat_id": GROUP, "thread_id": 3}}})
    hub.orch.load_runtime_settings()
    try:
        with ThreadPoolExecutor(4) as pool:
            found = list(pool.map(lambda _: cli(hub, "send", "--channel", "telegram", "--key", "same", "one"), range(4)))
        assert [body["chat_id"] for _m, body, _f in hub.api.sent] == [OWNER]
        assert sum("message" in out and "already" not in out for _c, out, _e in found) == 1, found
        code, out, err = cli(hub, "send", "--channel", "#dev", "--key", "same", "one")
        assert code == 0 and "sent to #dev (chat ...8070, message" in out, err
        assert hub.api.sent[-1][1]["chat_id"] == GROUP and hub.api.sent[-1][1]["message_thread_id"] == 3
    finally:
        settings_db.put_category("channels", {"directory": {}})
        hub.orch.load_runtime_settings()


@pytest.mark.parametrize("argv, why", [
    (["--channel", "telegram", "--key", "two words", "x"], "a key is 1 to 100"),
    (["--channel", "telegram", "--key", "", "x"], "a key is 1 to 100"),
    (["--to", "telegram:1", "--key", "k", "x"], "--key goes with --channel"),
    (["--list", "--key", "k"], "--list takes no")])
def test_a_key_that_cannot_hold_is_refused_before_anything_is_sent(hub, argv, why):
    code, _, err = cli(hub, "send", *argv)
    assert code == 2 and why in err and not hub.api.sent
    reply = hub.client.post("/api/channels/send", json={"channel": "telegram", "text": "x", "key": "a b"}, headers=ADMIN)
    assert reply.status_code == 422 and not hub.api.sent


@pytest.mark.parametrize("fault, code, said", [
    (TimeoutError("timed out"), 1, "not confirmed: the hub did not answer in time: the message may have arrived"),
    (http.client.RemoteDisconnected("closed"), 1, "not confirmed: the hub went away before it answered: the message may"),
    (urllib.error.URLError(ConnectionRefusedError(111, "refused")), 3, "no hub at"),
    (http.client.InvalidURL("nonnumeric port: '80a'"), 3, "no hub at")], ids=["slow", "died", "not-there", "no-address"])
def test_a_hub_that_goes_away_with_the_message_is_not_reported_as_no_hub(hub, monkeypatch, fault, code, said):
    def dial(request, timeout=None):
        assert timeout >= 60, "a send may wait for Telegram's answer and for its retries"
        raise fault

    monkeypatch.setattr(telegram_setup, "opener", lambda client: dial)
    found, _, err = cli(hub, "send", "--channel", "telegram", "x")
    assert found == code and err.startswith(said)


def test_a_hub_that_hangs_before_it_was_asked_to_send_is_no_hub():
    def dial(request, timeout=None):
        assert request.full_url.endswith("/healthz"), "the message goes out after the hub said which one it is"
        raise TimeoutError("timed out")

    client = HubClient(admin_token="adm-setup", opener=dial)
    client._profile_run = "run"
    err = io.StringIO()
    context = Context(environ={}, out=io.StringIO(), err=err, inp=io.StringIO(), client_factory=lambda env: client)
    assert main(["send", "--channel", "telegram", "x"], context=context) == 3
    assert err.getvalue().startswith("no hub at")


# ── H070: files named in a reply ─────────────────────────────────────────────


@pytest.fixture
def outputs(hub):
    folder = hub.root / "outputs"
    folder.mkdir(exist_ok=True)
    (folder / "chart.png").write_bytes(PNG)
    return folder


def ask(hub, reply, done):
    """The owner writes to the bot, and the model answers *reply*."""
    hub.model.reply = reply
    hub.api.say(OWNER, f"show me the chart ({time.monotonic_ns()})")
    return hub.api.until(done)


def test_a_reply_attachment_is_uploaded_once_even_when_telegrams_answer_is_lost(hub, outputs):
    hub.api.script["sendPhoto"] = ["lost"]
    sent = ask(hub, "Here it is.\nMEDIA: outputs/chart.png", lambda s: "may not have arrived" in words(s))

    assert uploads(sent) == [("sendPhoto", PNG)], "the bytes of the file, once"
    assert "Here it is." in words(sent) and "MEDIA:" not in words(sent)
    assert "Attachment 1 may not have arrived: Telegram did not confirm it." in words(sent)
    digest = hashlib.sha256(PNG).hexdigest()
    receipt = next(row for row in rows() if row["keyed"] and row["state"] == "unknown")
    assert receipt["target"] == str(OWNER) and digest not in json.dumps(rows())

    # The same message handled again (the hub read it a second time) sends neither words nor file.
    update = hub.api._said[-1]
    before, asked = len(hub.api.sent), len(hub.model.calls)
    hub.client.portal.call(hub.adapter._handle_update, update)
    hub.client.portal.call(hub.adapter._lanes.settle)      # the model answered with the file again
    assert len(hub.model.calls) > asked, "the turn ran again: its reply was held back, not the message"
    ask(hub, "Something else.", lambda s: "Something else." in words(s))
    assert uploads(hub.api.sent) == [("sendPhoto", PNG)]
    assert "Here it is." not in words(hub.api.sent[before:])


def test_a_path_that_may_not_leave_uploads_nothing(hub, outputs):
    private = hub.root / "private.txt"
    private.write_text("private", encoding="utf-8")
    _make_link(outputs / "link.txt", private)
    sent = ask(hub, f"MEDIA: outputs/../private.txt\nMEDIA: outputs/link.txt\nMEDIA: {private}",
               lambda s: "Attachment 3" in words(s))
    assert uploads(sent) == [] and str(hub.root) not in words(sent)
    for number, why in enumerate(("the path climbs out", "it is not in a folder", "it is not in a folder"), start=1):
        assert f"Attachment {number} was not sent: {why}" in words(sent)


# ── the check the owner runs on the real bot ─────────────────────────────────


def test_the_owners_check_sends_each_thing_once_and_reports_what_telegram_confirmed(hub):
    code, out, err = cli(hub, "channels", "trial", "telegram", "--json")

    assert code == 0, out + err
    report = json.loads(out)
    assert report["ok"] is True and report["mode"] == "live" and report["bot"]
    assert [(step["step"], step["status"]) for step in report["steps"]] == [("addressed-send", "passed"), ("media", "passed")]
    assert {body["chat_id"] for _m, body, _f in hub.api.sent} <= {OWNER, str(OWNER)}
    # What the report says is what arrived: two files, five messages, and each file byte for byte.
    sent = {hashlib.sha256(data).hexdigest(): method for method, data in uploads(hub.api.sent)}
    files = report["steps"][1]["checks"][0]["files"]
    assert {row["sha256"]: row["method"] for row in files} == sent and len(uploads(hub.api.sent)) == 2
    assert sorted(sent.values()) == ["sendDocument", "sendPhoto"]
    assert len(hub.api.sent) == 7 and words(hub.api.sent).count("was not sent:") == 2
    # It leaves nothing behind and gives nothing private away.
    assert not list((hub.root / "outputs").glob("delivery-check-*"))
    for private in (GOOD, GOOD.split(":")[1], str(OWNER), str(hub.root), "forbidden", "MEDIA"):
        assert private not in out
    audit = json.dumps(hub.client.get("/api/admin/audit?limit=50", headers=ADMIN).json())
    assert "delivery check, live: addressed-send passed, media passed" in audit

    # Run again, it is a new check: everything arrives once more.
    code, out, _ = cli(hub, "channels", "trial", "telegram", "--steps", "media")
    assert code == 0 and "media: passed" in out and "addressed-send" not in out and len(uploads(hub.api.sent)) == 4


def _no_dedupe(monkeypatch):
    opened = delivery_ledger.ReliabilityStore.open_delivery

    def forgets(self, channel, target, body, *, key=None, **options):
        return opened(self, channel, target, body, key=f"{key}:{time.monotonic_ns()}", **options)

    monkeypatch.setattr(delivery_ledger.ReliabilityStore, "open_delivery", forgets)


def _no_path_check(monkeypatch):
    def allows(path, **_options):
        data = Path(path).read_bytes()
        return media_delivery.DeliverableFile(Path(path).name, data, "text/plain", hashlib.sha256(data).hexdigest())

    monkeypatch.setattr(media_delivery, "resolve", allows)


@pytest.mark.parametrize("breaks, script, said", [
    (_no_dedupe, {}, ["The same delivery asked for again was not recognised.", "were uploaded again.",
                      "handled a second time uploaded a file."]),
    (_no_path_check, {}, ["A file that may not leave was uploaded."]),
    (None, {"sendPhoto": ["lost"]}, ["Telegram did not confirm a file: it may or may not have arrived."]),
    (None, {"sendDocument": [(400, "no"), (400, "no")]}, ["Telegram confirmed 1 of 2 files"]),
    (None, {"sendMessage": [OWNER + 1]}, ["does not name the chat the message was sent to."]),
    (None, {"sendMessage": ["lost"]}, ["The message did not arrive once: telegram did not confirm"]),
    (None, {"sendMessage": [None, None, None, None, "lost"]}, ["so it proves nothing."]),
], ids=["sent-twice", "path-allowed", "answer-lost", "file-refused", "wrong-chat", "words-lost", "refusal-line-lost"])
def test_the_check_fails_when_delivery_is_not_as_it_should_be(hub, monkeypatch, breaks, script, said):
    if breaks is not None:
        breaks(monkeypatch)
    hub.api.script.update({method: list(answers) for method, answers in script.items()})
    code, out, _ = cli(hub, "channels", "trial", "telegram")
    assert code == 1 and "failed" in out
    for sentence in said:
        assert re.search(r"NOT OK .*" + re.escape(sentence), out), out
    assert not list((hub.root / "outputs").glob("delivery-check-*"))


def test_a_connection_that_failed_and_was_made_again_is_not_a_delivery_that_may_have_arrived(hub, monkeypatch):
    post, seen = hub.adapter.client.post, set()

    async def flaky(url, **body):
        method = url.rsplit("/", 1)[-1]
        if method in ("sendMessage", "sendPhoto") and method not in seen:
            seen.add(method)
            raise httpx.ConnectError("no route")
        return await post(url, **body)

    monkeypatch.setattr(hub.adapter.client, "post", flaky)
    code, out, err = cli(hub, "channels", "trial", "telegram")
    assert code == 0 and "NOT OK" not in out, out + err
    assert seen == {"sendMessage", "sendPhoto"} and len(hub.api.sent) == 7 and len(uploads(hub.api.sent)) == 2


def test_a_check_whose_answer_did_not_come_back_is_not_reported_as_no_hub(hub, monkeypatch):
    def dial(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(telegram_setup, "opener", lambda client: dial)
    code, _, err = cli(hub, "channels", "trial", "telegram")
    assert code == 1 and err.startswith("not confirmed: the hub did not answer in time") and "Start the hub" not in err


def test_the_check_does_not_start_or_skips_with_the_reason_when_it_could_prove_nothing(hub, monkeypatch):
    from agents.core import estop, safe_mode, settings_db

    path = "/api/admin/channels/telegram/trial"
    assert hub.client.post(path, json={}).status_code == 401
    assert hub.client.post(path, json={"steps": ["everything"]}, headers=ADMIN).status_code == 422
    assert hub.client.post("/api/admin/channels/voice/trial", json={}, headers=ADMIN).status_code == 404
    assert cli(hub, "channels", "trial", "telegram", "--steps", "everything")[0] == 2

    def refused(why):
        code, _, err = cli(hub, "channels", "trial", "telegram")
        assert code == 1 and err.startswith("not started: ") and why in err and "HTTP" not in err
        assert not hub.api.sent

    with monkeypatch.context() as patch:
        patch.setattr(safe_mode, "enabled", lambda: True)
        refused("safe mode")
    with monkeypatch.context() as patch:
        patch.setattr(estop, "is_engaged", lambda: True)
        refused("emergency stop")
    with monkeypatch.context() as patch:
        patch.setattr(live_trial, "_running", True)
        refused("is running")
    with monkeypatch.context() as patch:
        patch.setitem(hub.orch.channel_manager.channels, "telegram", None)
        refused("is not connected")

    def skipped(why):
        code, out, _ = cli(hub, "channels", "trial", "telegram", "--steps", "media")
        assert code == 1 and out.startswith("media: skipped\n") and why in out and not hub.api.sent

    with monkeypatch.context() as patch:
        patch.setenv("JARVIS_ACTION_KERNEL", "1")
        skipped("waits for your approval")
    for chat, why in ((str(GROUP), "only to the owner's private chat"), ("", "No owner chat"),
                      (str(OWNER + 5), "not one of the owner's user ids")):
        settings_db.put_category("autonomy", {"owner_chat_id": chat})
        hub.orch.load_runtime_settings()
        try:
            skipped(why)
        finally:
            settings_db.put_category("autonomy", {"owner_chat_id": str(OWNER)})
            hub.orch.load_runtime_settings()


def test_answers_that_did_not_come_over_tls_are_reported_as_a_simulation(hub, monkeypatch):
    def telegram(request):
        body = json.loads(request.content) if request.content else {}
        result = {"message_id": 5, "chat": {"id": body["chat_id"]}} if body else {"id": 1, "username": "stand_in"}
        return httpx.Response(200, json={"ok": True, "result": result})

    monkeypatch.setattr(hub.adapter, "client", httpx.AsyncClient(transport=httpx.MockTransport(telegram)))
    code, out, _ = cli(hub, "channels", "trial", "telegram", "--steps", "addressed-send")
    assert code == 0 and "This was a simulation" in out


def test_the_steps_the_command_offers_are_the_ones_the_hub_has():
    from agents.cli import channels as command

    assert command.TRIAL_STEPS == live_trial.STEPS
