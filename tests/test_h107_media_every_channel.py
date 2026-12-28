"""H107 — a photo, a document, a video and a voice note leave on every channel that says it carries files.

The hub boots as it ships; Telegram's side of the wire and the model are stand-ins.
"""
from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace

import pytest

from agents.core.autonomy.jobs import JobStore
from agents.core.channels import base as channel_base
from agents.core.channels import delivery_ledger, media_delivery
from agents.core.channels import telegram as telegram_module
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.gateway import Gateway
from tests.telegram_hub import GIF, GUEST, MP4, OWNER, PDF, PNG, booted, methods, ogg_opus, words

FILES = {"outputs/photo.png": PNG, "reports/report.pdf": PDF, "outputs/clip.mp4": MP4, "outputs/note.ogg": ogg_opus(3)}
UPLOADS = ("sendPhoto", "sendDocument", "sendVideo", "sendVoice", "sendAnimation", "sendAudio")

# With the Action Kernel on a file waits for the owner's yes; the test of that turns it on itself.
pytestmark = pytest.mark.usefixtures("action_kernel_off")


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    root = tmp_path_factory.mktemp("h107")
    for name, data in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    with booted(root) as api:
        yield api


def ask(hub, reply, done, **options):
    hub.model.reply = reply
    before = len(hub.model.calls)
    calls = hub.send({"text": f"send me what you made ({before})"}, done, **options)
    prompts = [call["system"] for call in hub.model.calls[before:]]
    assert prompts, "the model was asked"
    return calls, "\n".join(prompts)


def receipts():
    """The files' receipts (each has a key of its own), newest first."""
    return [row for row in delivery_ledger.store().recent(limit=200, channel="telegram") if row["keyed"]]


def test_the_owners_turn_sends_a_photo_a_document_a_video_and_a_voice_note(hub):
    before = len(receipts())
    lines = "\n".join(f"MEDIA: {name}" for name in FILES)
    calls, system = ask(hub, f"Here you are.\n{lines}", lambda c: "sendVoice" in methods(c))

    sent = {method: files for method, _fields, files in calls if method in UPLOADS}
    assert {method: next(iter(files.values()))[1] for method, files in sent.items()} == {
        "sendPhoto": PNG, "sendDocument": PDF, "sendVideo": MP4, "sendVoice": FILES["outputs/note.ogg"]}
    assert "Here you are." in words(calls) and "MEDIA:" not in words(calls)
    assert next(f for m, f, _ in calls if m == "sendVoice")["duration"] == "3"
    # The model was told how in that same turn, and not where on this machine the hub keeps its data.
    assert "MEDIA: outputs/" in system and str(hub.root) not in system

    ask(hub, "That was all.", lambda c: "That was all." in words(c))     # the turn before is over
    rows = receipts()[:len(receipts()) - before]
    assert [(row["state"], row["target"]) for row in rows] == [("sent", str(OWNER))] * 4


def test_a_picture_the_hub_generated_and_a_file_the_file_tools_saved_are_found_by_name(hub):
    picture = hashlib.md5(b"picture", usedforsecurity=False).hexdigest()
    for name, data in ((f"media/generated/{picture}.png", PNG), ("workspace/outputs/notes.txt", b"what I noted"),
                       ("outputs/wave.gif", GIF)):
        (hub.root / name).parent.mkdir(parents=True, exist_ok=True)
        (hub.root / name).write_bytes(data)
    calls, _ = ask(hub, f"MEDIA: media/generated/{picture}.png\nMEDIA: outputs/notes.txt\nMEDIA: outputs/wave.gif",
                   lambda c: "sendAnimation" in methods(c))
    assert [(m, next(iter(files.values()))[1]) for m, _f, files in calls if m in UPLOADS] == [
        ("sendPhoto", PNG), ("sendDocument", b"what I noted"), ("sendAnimation", GIF)]


def test_a_guest_is_neither_told_how_nor_sent_a_file(hub):
    calls, system = ask(hub, "Here.\nMEDIA: outputs/photo.png", lambda c: "only to the owner" in words(c), sender=GUEST)
    assert not set(methods(calls)) & set(UPLOADS)
    assert "You are on Telegram" in system and "MEDIA:" not in system


def test_only_a_turn_whose_own_reply_goes_to_the_owners_private_chat_is_told_how(hub):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.session_runtime import hub_started

    def told(chat=OWNER, scope="dm", ended=False):
        turn = telegram_module._TurnScope(hub.adapter, chat)
        turn.running = not ended
        running = telegram_module._RUNNING_TURN.set(turn)
        speaker = bind_turn_principal(Principal(channel="telegram", sender=str(OWNER), admin=True,
                                                chat=str(chat), scope=scope))
        try:
            return hub.adapter.attachment_guidance()
        finally:
            reset_turn_principal(speaker)
            telegram_module._RUNNING_TURN.reset(running)

    assert "MEDIA: outputs/" in told()
    assert told(chat=-1001, scope="group") == "" and told(ended=True) == ""
    with hub_started():         # /bg, /loop and scheduled instructions deliver words only
        assert told() == ""
    assert hub.adapter.attachment_guidance() == "", "outside any turn"


def test_each_file_that_does_not_leave_is_answered_with_its_reason_and_never_its_folder(hub, monkeypatch):
    monkeypatch.setenv(media_delivery.MAX_BYTES_ENV, "64")
    (hub.root / "outputs" / "small.txt").write_bytes(b"x")
    (hub.root / "outputs" / "big.bin").write_bytes(b"x" * 65)
    (hub.root / "settings.txt").write_bytes(b"x")
    reply = ("MEDIA: outputs/gone.png\nMEDIA: outputs/big.bin\n"
             f"MEDIA: {hub.root / 'settings.txt'}\nMEDIA: outputs/../settings.txt\nMEDIA: outputs/small.txt")
    calls, system = ask(hub, reply, lambda c: "Attachment 5" in words(c))
    told = words(calls)
    for line in ("Attachment 1 was not sent: it does not exist.",
                 "Attachment 2 was not sent: it is larger than the attachment limit.",
                 "Attachment 3 was not sent: it is not in a folder Nerva may send from.",
                 "Attachment 4 was not sent: the path climbs out with '..'.",
                 "Attachment 5 was not sent: a reply carries at most four files."):
        assert line in told
    assert str(hub.root) not in told and not set(methods(calls)) & set(UPLOADS)
    assert "64 bytes" in system


def test_telegrams_own_refusals_fall_back_or_say_why(hub, monkeypatch):
    waits = []

    async def wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(channel_base, "_resend_pause", wait)

    def flood(seconds):
        return 429, {"parameters": {"retry_after": seconds}}

    hub.answers.update({"sendPhoto": [flood(3)], "sendVideo": [(400, {"description": "Bad Request: wrong file"})],
                        "sendDocument": [], "sendVoice": [flood(40)]})
    try:
        calls, _ = ask(hub, "MEDIA: outputs/photo.png\nMEDIA: outputs/clip.mp4\nMEDIA: outputs/note.ogg",
                       lambda c: "Attachment 3" in words(c))
        assert [m for m in methods(calls) if m in UPLOADS] == [
            "sendPhoto", "sendPhoto", "sendVideo", "sendDocument", "sendVoice"]
        assert waits == [3.0]
        assert "Attachment 3 was not sent: Telegram asked to wait 40 seconds." in words(calls)
        # A second flood answer, a 500 (it may have arrived) and a 413 end the try.
        hub.answers.update({"sendPhoto": [flood(3), flood(3)], "sendVideo": [(500, {})], "sendDocument": [(413, {})]})
        calls, _ = ask(hub, "MEDIA: outputs/photo.png\nMEDIA: outputs/clip.mp4\nMEDIA: reports/report.pdf",
                       lambda c: "Attachment 3" in words(c))
        assert [m for m in methods(calls) if m in UPLOADS] == ["sendPhoto", "sendPhoto", "sendVideo", "sendDocument"]
        assert "Attachment 1 was not sent: Telegram asked to wait 3 seconds." in words(calls)
        assert "Attachment 2 may not have arrived: Telegram did not confirm it." in words(calls)
        assert "Attachment 3 was not sent: it is too large for Telegram." in words(calls)
        # A document has no plainer form left, and a 429 may name no time.
        hub.answers.update({"sendDocument": [(400, {"description": "Bad Request"})], "sendVideo": [(429, {})]})
        calls, _ = ask(hub, "MEDIA: reports/report.pdf\nMEDIA: outputs/clip.mp4", lambda c: "Attachment 2" in words(c))
        assert "Attachment 1 was not sent: Telegram refused it." in words(calls)
        assert "Attachment 2 was not sent: Telegram asked to wait." in words(calls)
    finally:
        hub.answers.clear()


def test_every_channel_of_the_hub_keeps_the_one_contract(hub):
    """H090: the wiring of the running hub, not of a channel built by a test."""
    for name, adapter in hub.orch.channels.items():
        assert adapter.descriptor is SHIPPED[name] and type(adapter).send.__outbound_safe__
        # A message that has to wait for the running turn may stop the code that turn runs.
        assert adapter.pre_turn_interrupt.__func__ is Gateway.pre_lane_interrupt
    assert set(hub.orch.channels) == set(SHIPPED)


@pytest.mark.asyncio
async def test_a_channel_carries_every_kind_or_says_in_words_that_it_carries_none(hub):
    channels = hub.orch.channels
    assert {name for name, adapter in channels.items() if adapter.descriptor.supports_media} == {"telegram"}
    assert set(channels) == {"telegram", "voice", "web"}, "a new channel states here what it carries"
    web = channels["web"]
    window = web.connect()
    try:
        assert await web.send(f"Done.\nMEDIA: {hub.root}/outputs/photo.png", client_id=window)
        shown = web.clients[window].queue.get_nowait()["content"]
        assert shown == "Done.\n[file photo.png: not sent, this channel carries no files]"
        # What is not a reply of the model stays as it was written.
        assert await web.send("MEDIA: a note from outside", client_id=window, plain=True)
        assert web.clients[window].queue.get_nowait()["content"] == "MEDIA: a note from outside"
    finally:
        await web.disconnect(window)


@pytest.mark.parametrize("mime, data, method, field", [
    ("image/png", PNG, "sendPhoto", "photo"), ("application/pdf", PDF, "sendDocument", "document"),
    ("video/mp4", MP4, "sendVideo", "video"), ("audio/ogg", FILES["outputs/note.ogg"], "sendVoice", "voice")],
    ids=["photo", "document", "video", "voice"])
def test_a_scheduled_reminder_sends_the_same_kinds(hub, tmp_path, monkeypatch, mime, data, method, field):
    """The whole job path: a stored attachment, the binding, the run and the upload."""
    from agents.core.artifact_store import BinaryArtifactStore
    from agents.core.autonomy.jobs import JobRunner

    monkeypatch.setenv("JARVIS_BINARY_ARTIFACTS", "1")
    item = BinaryArtifactStore(hub.root).put(data)
    before = len(hub.calls)

    async def fire():
        runner = JobRunner(JobStore(tmp_path / "jobs.db"), orch=hub.orch, scheduler=lambda: None, quiet=lambda: False)
        job = runner.create(name="report", schedule_text="0 9 * * *",
                            action={"type": "remind", "message": "your report", "media_ids": [item["id"]]})
        return await runner.fire(job.id)

    ran = hub.client.portal.call(fire)
    assert ran.status == "ok", ran
    sent = [(m, fields, files) for m, fields, files in hub.calls[before:] if m in UPLOADS]
    assert [(m, files[field][1]) for m, _f, files in sent] == [(method, data)]
    assert sent[0][1]["chat_id"] == str(OWNER) and sent[0][1].get("duration") == ("3" if method == "sendVoice" else None)
    assert sent[0][2][field][0].startswith(item["id"] + "."), "the stored id, with the ending of its kind"


@pytest.mark.parametrize("status, tried", [(400, ["sendPhoto", "sendDocument"]), (429, ["sendPhoto"]), (500, ["sendPhoto"])])
def test_a_scheduled_file_is_sent_again_only_after_a_definite_no(hub, status, tried):
    hub.answers["sendPhoto"] = [(status, {"parameters": {"retry_after": 1}})]
    before = len(hub.calls)

    async def send():
        return await hub.adapter.send_media(PNG, mime="image/png", filename="ba-" + "a" * 32, chat_id=OWNER)

    assert bool(hub.client.portal.call(send)) is (status == 400)
    assert methods(hub.calls[before:]) == tried


def test_with_the_action_kernel_on_a_file_waits_for_the_owner_and_only_that_file_leaves(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    content = PNG + b"of its own"
    picture = hub.root / "media" / "generated" / "eccbc87e4b5ce2fe28308fd9f2a7baf3.png"
    picture.parent.mkdir(parents=True, exist_ok=True)
    picture.write_bytes(content)

    def requested():
        calls, _ = ask(hub, f"Here.\nMEDIA: media/generated/{picture.name}", lambda c: "/approve" in words(c)
                       and "waits for your approval" in words(c))
        assert not set(methods(calls)) & set(UPLOADS)
        return int(re.search(r"waits for your approval\. /approve (\d+)", words(calls)).group(1))

    def approve(task_id):
        card = words(hub.send({"text": f"/approve {task_id}"}, lambda c: f"Request {task_id}" in words(c)))
        digest = hashlib.sha256(content).hexdigest()
        assert "eccbc87e....png" in card and "image/png" in card and digest[:8] in card and digest[-8:] in card
        assert "media/generated" in card and str(hub.root) not in card
        code = re.search(rf"/approve {task_id} (\w+)", card).group(1)
        before = len(hub.calls)
        hub.send({"text": f"/approve {task_id} {code}"}, lambda c: bool(words(c)))
        hub.client.portal.call(hub.orch.autonomy.tick)
        return hub.calls[before:], hub.orch.autonomy.queue.get(task_id)

    calls, task = approve(requested())
    assert [files["photo"][1] for m, _f, files in calls if m == "sendPhoto"] == [content]
    assert task.status == "done"

    changed = requested()
    picture.write_bytes(content[:-1] + b"x")
    calls, task = approve(changed)
    assert not set(methods(calls)) & set(UPLOADS)
    assert task.result["status"] == "blocked" and "was not sent: it has changed" in words(calls)


@pytest.mark.parametrize("answer, told", [
    ((400, {"description": "Bad Request"}), "was not sent: Telegram refused it."),
    ((413, {}), "was not sent: it is too large for Telegram."),
    ((429, {"parameters": {"retry_after": 40}}), "was not sent: Telegram asked to wait 40 seconds."),
    ((500, {}), "may not have arrived: Telegram did not confirm it.")], ids=["refused", "too-large", "flood", "unknown"])
def test_an_approved_file_that_telegram_does_not_take_is_answered_with_its_reason(hub, answer, told):
    path = str(hub.root / "reports" / "report.pdf")
    file = media_delivery.described(media_delivery.resolve(path), path)
    task = SimpleNamespace(payload={"thread_id": "telegram:1", "text": "File", "channel": "telegram",
                                    "reply": {"chat_id": OWNER}, "attachment": file})
    hub.answers["sendDocument"] = [answer]
    before = len(hub.calls)
    assert hub.client.portal.call(hub.orch.channel_replies.execute, task)["status"] == "failed"
    calls = hub.calls[before:]
    assert methods(calls) == ["sendDocument", "sendMessage"]
    assert f"The file you approved {told}" in words(calls)


def test_an_approved_file_leaves_only_for_a_chat_that_is_still_the_owners(hub, monkeypatch):
    item = media_delivery.resolve(str(hub.root / "outputs" / "photo.png"))
    before = len(hub.calls)

    async def send(chat):
        return await hub.orch.channel_manager.send_channel_file("telegram", item, chat_id=chat)

    assert bool(hub.client.portal.call(send, GUEST)) is False
    monkeypatch.setattr(hub.adapter, "is_owner_chat", None)     # nobody can say whose chat it is
    assert bool(hub.client.portal.call(send, OWNER)) is False
    assert not set(methods(hub.calls[before:])) & set(UPLOADS)


@pytest.mark.parametrize("change", [{"sha256": "0" * 64}, {"bytes": 0}, {"folder": ""}, {"name": None}, {"mime": 3}])
def test_a_request_without_a_whole_description_of_its_file_is_refused(change):
    from agents.core.automation_contracts import contract_denial
    from agents.core.channel_reply import CHANNEL_REPLY_CONTRACT

    file = {"folder": "outputs", "name": "a.png", "mime": "image/png", "bytes": 3, "sha256": " ".join(["0" * 8] * 8)}
    task = {"kind": "channel.reply", "thread_id": "telegram:1", "text": "File", "channel": "telegram",
            "reply": {"chat_id": OWNER}}
    assert not contract_denial(CHANNEL_REPLY_CONTRACT.evaluate({**task, "attachment": file}, now=0))
    broken = CHANNEL_REPLY_CONTRACT.evaluate({**task, "attachment": {**file, **change}}, now=0)
    assert "invalid_attachment" in contract_denial(broken)
