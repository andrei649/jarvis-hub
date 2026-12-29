"""H480 — a script sends a file to a configured channel with no model call: `nerva send --attach`.

The hub boots as it ships and the command is the real ``nerva``; Telegram's side of the wire is a
stand-in (``tests/telegram_hub.py``). A file that may not leave sends nothing at all.
"""
from __future__ import annotations

import hashlib
import io
import json

import pytest

from tests.telegram_hub import GUEST, MP4, OWNER, PDF, PNG, booted, methods, words

UPLOADS = {"sendPhoto", "sendDocument", "sendVideo", "sendVoice", "sendAnimation", "sendAudio"}
GROUP = -100777
ADMIN = {"x-admin-token": "adm-setup"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from agents import web

    root, patch = tmp_path_factory.mktemp("h480"), pytest.MonkeyPatch()
    patch.setenv("JARVIS_ACTION_KERNEL", "")
    patch.setattr(web, "ADMIN_TOKEN", "adm-setup")
    try:
        with booted(root) as api:
            yield api
    finally:
        patch.undo()


@pytest.fixture
def hub(world, monkeypatch):
    from agents.core import settings_db

    monkeypatch.chdir(world.root)
    for name, data in {"outputs/report.pdf": PDF, "outputs/photo.png": PNG, "outputs/clip.mp4": MP4}.items():
        (world.root / name).parent.mkdir(parents=True, exist_ok=True)
        (world.root / name).write_bytes(data)
    world.calls.clear()
    world.answers.clear()
    yield world
    settings_db.put_category("channels", {"directory": {}})
    world.orch.load_runtime_settings()


def named(hub, **chats):
    from agents.core import settings_db

    settings_db.put_category("channels", {"directory": {
        name: {"channel": "telegram", "chat_id": chat} for name, chat in chats.items()}})
    hub.orch.load_runtime_settings()


def send(hub, *argv, piped=""):
    return nerva(hub, "send", *argv, piped=piped)


def nerva(hub, *argv, piped=""):
    """The command as a shell runs it: the exit code, standard output, standard error."""
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main
    from tests.support.telegram_setup import opener

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=io.StringIO(piped),
                      client_factory=lambda env: HubClient(admin_token="adm-setup", opener=opener(hub.client)))
    return main(list(argv), context=context), out.getvalue(), err.getvalue()


def asking(hub, monkeypatch):
    """The owner's approval mode says that every action asks."""
    from agents.core.autonomy.mode import Dial

    policy = hub.orch.autonomy.policy
    monkeypatch.setattr(policy, "dial_source", lambda: Dial(mode="ask"))
    assert policy.in_force("jarvis").mode == "ask"


def uploads(hub):
    return [(method, fields["chat_id"], next(iter(files.values()))[1])
            for method, fields, files in hub.calls if method in UPLOADS]


def last_record(hub):
    return next(row for row in hub.orch.intent_log.list(limit=20) if row["action"] == "channel.send")


def refused(hub, code, out, err, why):
    """Nothing reached Telegram, the reason is told, and no path is repeated anywhere."""
    assert code == 1 and why in err and "nothing was sent" in err, (code, out, err)
    assert methods(hub.calls) == []
    row = last_record(hub)
    assert row["metadata"]["delivered"] is False
    assert str(hub.root) not in out + err + json.dumps(row)


def test_a_script_sends_an_approved_file_and_a_refused_one_sends_nothing(hub, tmp_path):
    code, out, err = send(hub, "--channel", "telegram", "-a", str(hub.root / "outputs/report.pdf"), "build finished")
    assert (code, err) == (0, "") and "sent to telegram" in out and "1 file" in out
    assert methods(hub.calls) == ["sendMessage", "sendDocument"] and words(hub.calls).strip() == "build finished"
    assert uploads(hub) == [("sendDocument", str(OWNER), PDF)]
    row = last_record(hub)["metadata"]
    assert row["delivered"] is True and row["source"] == "nerva.cli.send"
    assert row["files"] == [{"mime": "application/pdf", "bytes": len(PDF), "sha256": hashlib.sha256(PDF).hexdigest()}]
    assert "report.pdf" not in json.dumps(row)

    hub.calls.clear()
    elsewhere = tmp_path / "private.pdf"
    elsewhere.write_bytes(PDF)
    code, out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "-a", str(elsewhere), "again")
    refused(hub, code, out, err, "attachment 2 was not sent: it is not in a folder Nerva may send from")
    assert "private.pdf" not in out + err and "NERVA_MEDIA_DELIVERY_DIRS" in err


def _link(root, to):
    (root / "outputs/link.pdf").unlink(missing_ok=True)
    try:
        (root / "outputs/link.pdf").symlink_to(to)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("symlinks require Windows Developer Mode or SeCreateSymbolicLinkPrivilege")
        raise
    return "outputs/link.pdf"


def _file(root, name, data=b"x"):
    (root / name).write_bytes(data)
    return name


@pytest.mark.parametrize("make, why", [
    (lambda root: _link(root, root / "outputs/report.pdf"), "it is a link"),
    (lambda root: _link(root, _file(root, "settings.txt") and root / "settings.txt"), "not in a folder"),
    (lambda root: _file(root, "outputs/.env"), "protected folder"),
    (lambda root: _file(root, "outputs/id_rsa"), "looks like a secret"),
    (lambda root: _file(root, "outputs/empty.txt", b""), "it is empty"),
    (lambda root: _file(root, "outputs/big.bin", b"x" * 65), "larger than the attachment limit"),
    (lambda root: "outputs/gone.pdf", "it does not exist"),
    (lambda root: "outputs", "not a regular file"),
    (lambda root: f"{root}/outputs/../settings.txt", "climbs out"),
], ids=["link", "link-out", "hidden", "key", "empty", "large", "missing", "folder", "dots"])
def test_a_file_that_may_not_leave_keeps_the_words_back_too(hub, monkeypatch, make, why):
    if why.startswith("larger"):
        monkeypatch.setenv("JARVIS_MEDIA_DELIVERY_MAX_BYTES", "64")
    refused(hub, *send(hub, "--channel", "telegram", "-a", make(hub.root), "done"), why)


def test_a_file_goes_only_to_the_owners_private_chat(hub):
    named(hub, dev=GROUP, bob=GUEST, me=OWNER)
    for channel in ("#dev", "#bob"):
        code, out, err = send(hub, "--channel", channel, "-a", "outputs/report.pdf", "done")
        refused(hub, code, out, err, "files go only to your own private chat with the bot")
    # The same channels still take words, and a name of the private chat takes the file.
    assert send(hub, "--channel", "#dev", "done")[0] == 0
    assert send(hub, "--channel", "#me", "-a", "outputs/report.pdf")[0] == 0
    assert uploads(hub) == [("sendDocument", str(OWNER), PDF)]
    # Nerva's own messages may go to a group (the home channel): a file does not follow them there.
    hub.calls.clear()
    named(hub, home=GROUP)
    refused(hub, *send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done"), "/channels name me")


@pytest.mark.parametrize("channel", ["voice", "web"])
def test_a_channel_without_files_is_refused_by_name(hub, monkeypatch, channel):
    said = []

    async def spoken(message, **_kwargs):
        said.append(message)
        return True

    monkeypatch.setattr(hub.orch.channels["voice"], "send", spoken)
    monkeypatch.setattr(hub.orch.channels["web"], "clients", {"window": object()})
    refused(hub, *send(hub, "--channel", channel, "-a", "outputs/report.pdf", "done"), f"{channel} carries no files")
    assert said == []


def test_the_message_may_name_its_files_and_a_piped_body_may_not(hub):
    code, out, _err = send(hub, "--channel", "telegram", "-s", "[CI]", "green\nMEDIA: outputs/photo.png\nMEDIA:outputs/clip.mp4")
    assert code == 0 and "2 files" in out
    assert [m for m, _c, _d in uploads(hub)] == ["sendPhoto", "sendVideo"]
    assert words(hub.calls).strip() == "[CI]\n\ngreen"
    # A log, or any text a program wrote, cannot pick a file: the line stays a line, and the shell is told.
    hub.calls.clear()
    code, _out, err = send(hub, "--channel", "telegram", piped="line 1\nMEDIA: outputs/photo.png\n")
    assert code == 0 and not uploads(hub) and "MEDIA: outputs/photo.png" in words(hub.calls)
    assert "--attach" in err
    # Nor can the text of a request: only its own list of files is read.
    hub.calls.clear()
    reply = hub.client.post("/api/channels/send", headers=ADMIN,
                            json={"channel": "telegram", "text": "MEDIA: outputs/photo.png"})
    assert reply.status_code == 200 and not uploads(hub)


def test_a_path_is_read_from_the_shells_folder_and_a_file_needs_no_words(hub, monkeypatch):
    monkeypatch.chdir(hub.root / "outputs")
    code, out, _err = send(hub, "--channel", "telegram", "-a", "report.pdf", "-a", "./report.pdf", "--json")
    assert code == 0 and json.loads(out) == {"ok": True, "channel": "telegram", "audited": True, "files": 1, "waiting": []}
    assert methods(hub.calls) == ["sendDocument"]
    hub.calls.clear()
    # Elsewhere, outputs/ is the hub's own folder.
    monkeypatch.chdir(hub.root.parent)
    assert send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "-s", "[CI]")[0] == 0
    assert methods(hub.calls) == ["sendMessage", "sendDocument"] and words(hub.calls).strip() == "[CI]"


@pytest.mark.parametrize("argv, why", [
    (["--to", "telegram:0123456789ab", "-a", "outputs/report.pdf", "x"], "--attach goes with --channel"),
    (["--to", "telegram:0123456789ab", "x\nMEDIA: outputs/report.pdf"], "--attach goes with --channel"),
    (["--list", "-a", "outputs/report.pdf"], "--list takes no"),
    (["--channel", "telegram", *[part for n in range(5) for part in ("-a", f"outputs/{n}.pdf")], "x"], "at most 4 files"),
    (["--channel", "telegram", "-a", "", "x"], "a path"),
    (["--channel", "telegram", "--key", "build-7", "-a", "outputs/report.pdf", "x"], "files cannot be sent with one"),
    (["--channel", "telegram", "--key", "build-7", "x\nMEDIA: outputs/report.pdf"], "files cannot be sent with one"),
    (["--channel", "telegram", "-a", "x" * 1100, "x"], "a path"),
])
def test_a_request_that_cannot_be_right_is_a_usage_error_and_reaches_no_hub(hub, argv, why):
    code, _out, err = send(hub, *argv)
    assert code == 2 and why in err and methods(hub.calls) == []


def test_the_route_is_the_owners_and_judges_for_itself(hub, monkeypatch):
    body = {"channel": "telegram", "text": "done", "attachments": ["outputs/report.pdf"]}
    assert hub.client.post("/api/channels/send", json=body).status_code == 401
    many = hub.client.post("/api/channels/send", headers=ADMIN, json={**body, "attachments": ["outputs/a"] * 5})
    assert many.status_code == 422
    keyed = hub.client.post("/api/channels/send", headers=ADMIN, json={**body, "key": "build-7"})
    assert keyed.status_code == 422 and "files cannot be sent with one" in keyed.json()["error"]
    relative = hub.client.post("/api/channels/send", headers=ADMIN, json={**body, "attachments": ["report.pdf"]})
    assert relative.status_code == 422 and "not absolute" in relative.json()["error"]
    monkeypatch.setenv("JARVIS_CHANNEL_SEND_RATE", "1")
    from agents.core.channels import send_rate_limit

    send_rate_limit.reset()
    try:
        assert hub.client.post("/api/channels/send", headers=ADMIN, json={**body, "attachments": []}).status_code == 200
        hub.calls.clear()
        limited = hub.client.post("/api/channels/send", headers=ADMIN, json=body)
        assert limited.status_code == 422 and "send rate" in limited.json()["error"]
    finally:
        send_rate_limit.reset()
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    safe = hub.client.post("/api/channels/send", headers=ADMIN, json=body)
    assert safe.status_code == 422 and "safe mode" in safe.json()["error"]
    assert methods(hub.calls) == []


def test_what_arrived_and_what_did_not_are_both_told(hub):
    hub.answers["sendDocument"] = [(413, {})]
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "-a", "outputs/photo.png", "done")
    assert code == 1 and "attachment 1 was not sent: it is too large for Telegram" in err
    assert "the message and 1 of 2 files were sent" in err
    assert methods(hub.calls) == ["sendMessage", "sendDocument", "sendPhoto"]
    row = last_record(hub)["metadata"]
    assert row["delivered"] is True and [f["mime"] for f in row["files"]] == ["image/png"] and row["failed"] == 1
    # Words Telegram does not take keep the files back.
    hub.calls.clear()
    hub.answers["sendMessage"] = [(413, {})]
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done")
    assert code == 1 and "telegram refused the message" in err and not uploads(hub)
    # So do words that may have arrived, and those are not called refused.
    hub.calls.clear()
    hub.answers["sendMessage"] = [(500, {})]
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done")
    assert code == 1 and "not confirmed" in err and "may have arrived" in err and not uploads(hub)
    # A server error may come after the file was taken.
    hub.calls.clear()
    hub.answers.update(sendMessage=[], sendDocument=[(500, {})])
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf")
    assert code == 1 and "attachment 1 may not have arrived" in err


def test_the_receipt_of_the_words_and_the_count_of_the_files_are_told_together(hub):
    code, out, _err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done", "--json")
    answer = json.loads(out)
    assert code == 0 and answer["files"] == 1
    assert answer["receipt"]["state"] == "sent" and len(answer["receipt"]["message_ids"]) == 1
    row = last_record(hub)["metadata"]
    assert row["message_ids"] == answer["receipt"]["message_ids"] and len(row["files"]) == 1
    code, out, _err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done")
    assert code == 0 and "message " in out and "with 1 file" in out
    # The words of an agent's silence are not sent, the file is.
    hub.calls.clear()
    code, out, _err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "[SILENT]")
    assert code == 0 and out.strip() == "sent to telegram with 1 file" and methods(hub.calls) == ["sendDocument"]


def test_a_file_that_fails_unexpectedly_does_not_hide_the_ones_that_arrived(hub, monkeypatch):
    transport = hub.adapter.send_file

    async def breaks_on_the_picture(cid, item, **kwargs):
        if item.kind == "image":
            raise RuntimeError("broken")
        return await transport(cid, item, **kwargs)

    monkeypatch.setattr(hub.adapter, "send_file", breaks_on_the_picture)
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "-a", "outputs/photo.png",
                           "-a", "outputs/clip.mp4", "done")
    assert code == 1 and [method for method, _chat, _data in uploads(hub)] == ["sendDocument", "sendVideo"]
    assert "attachment 2 may not have arrived" in err and "the message and 2 of 3 files were sent" in err
    row = last_record(hub)["metadata"]
    assert [file["mime"] for file in row["files"]] == ["application/pdf", "video/mp4"] and row["failed"] == 1


def test_words_that_fail_unexpectedly_keep_the_files_back_and_the_try_is_on_record(hub, monkeypatch):
    async def breaks(*_args, **_kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(hub.orch.channel_manager, "send", breaks)
    before = len(hub.orch.intent_log.list(limit=1000))
    code, _out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done")
    assert code == 1 and "telegram raised RuntimeError" in err and methods(hub.calls) == []
    row = last_record(hub)
    assert len(hub.orch.intent_log.list(limit=1000)) == before + 1 and row["metadata"]["delivered"] is False
    assert row["metadata"]["reason"] == "telegram raised RuntimeError"


@pytest.mark.parametrize("kernel", ["", "1"])
def test_a_file_is_judged_only_as_a_kind_the_kernel_classifies(hub, monkeypatch, kernel):
    from agents.core.channels.media_delivery import DeliverableFile
    from agents.core.channels.telegram import FILE_KINDS
    from agents.core.kernel import Decision, Verdict
    from agents.core.kernel.registry import ACTION_REGISTRY, Mediation

    assert {ACTION_REGISTRY[kind] for kind in FILE_KINDS} == {Mediation.KERNEL}
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", kernel)
    monkeypatch.setattr(hub.adapter, "media_kernel", lambda _action: Decision(Verdict.GRANT))
    item = DeliverableFile("report.pdf", PDF, "application/pdf", hashlib.sha256(PDF).hexdigest())
    verdicts = {kind: hub.adapter.file_verdict(OWNER, item, kind=kind, title="x")[0] for kind in (*FILE_KINDS, "brand.new")}
    assert verdicts == {"channel.reply": "grant", "channel_send": "grant", "brand.new": "deny"}


def test_with_the_kernel_on_a_stopped_hub_sends_neither_the_file_nor_the_words(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    argv = ("--channel", "telegram", "-a", "outputs/report.pdf", "done")
    hub.orch.kill_switch.engage(reason="test")
    try:
        refused(hub, *send(hub, *argv), "the Action Kernel refused it (kill-switch engaged")
    finally:
        hub.orch.kill_switch.disengage()
    monkeypatch.setattr(hub.adapter, "media_kernel", None)      # on, and nobody to ask
    refused(hub, *send(hub, *argv), "the Action Kernel is not bound here")


def test_the_kernel_is_asked_about_the_very_bytes_that_leave(hub, monkeypatch):
    from agents.core.kernel import Decision, Verdict

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    seen = []

    def kernel(action):
        seen.append(action)
        (hub.root / "outputs/report.pdf").write_bytes(b"something else")     # swapped after the check
        return Decision(Verdict.GRANT)

    monkeypatch.setattr(hub.adapter, "media_kernel", kernel)
    assert send(hub, "--channel", "telegram", "-a", "outputs/report.pdf")[0] == 0
    assert [(action.kind, action.payload["attachment"]["sha256"]) for action in seen] == [
        ("channel_send", hashlib.sha256(PDF).hexdigest())]
    assert uploads(hub) == [("sendDocument", str(OWNER), PDF)]


def test_a_hub_that_is_slow_with_the_files_is_not_reported_as_missing(hub):
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main

    waited = []

    def slow(_request, timeout=None):
        waited.append(timeout)
        raise TimeoutError("timed out")

    err = io.StringIO()
    context = Context(environ={}, out=io.StringIO(), err=err, inp=io.StringIO(),
                      client_factory=lambda env: HubClient(admin_token="adm-setup", opener=slow))
    assert main(["send", "--channel", "telegram", "-a", "outputs/report.pdf", "done"], context=context) == 1
    assert waited == [600.0] and "may still be on their way" in err.getvalue()


def test_a_hub_that_knows_no_attachments_is_not_taken_at_its_word():
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda env: HubClient(
        admin_token="adm-setup", opener=lambda _request, timeout=None: io.BytesIO(
            b'{"ok": true, "channel": "telegram", "audited": true}')))
    assert main(["send", "--channel", "telegram", "-a", "outputs/report.pdf", "done"], context=context) == 1
    assert out.getvalue() == "" and "no file" in err.getvalue()


def test_with_the_kernel_on_a_file_it_leaves_to_the_owner_waits_and_the_approval_sends_it(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    assert send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "granted")[0] == 0
    assert uploads(hub), "the balanced mode grants the owner's own send"
    hub.calls.clear()

    asking(hub, monkeypatch)
    # Nobody wrote to the bot yet: there is no conversation to ask in, so nothing leaves. (Another file of tests may
    # have written to it in this process: the store of conversations is the process's.)
    with monkeypatch.context() as patch:
        patch.setattr(hub.orch.channel_inbox, "thread_of_chat", lambda *_a, **_kw: None)
        refused(hub, *send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done"), "write to the bot once")
    hub.model.reply = "hello"
    hub.send({"text": "hi"}, lambda calls: "hello" in words(calls))
    hub.calls.clear()

    code, out, err = send(hub, "--channel", "telegram", "-a", "outputs/report.pdf", "done", "--json")
    answer = json.loads(out)
    assert code == 0 and answer["files"] == 0 and len(answer["waiting"]) == 1, (out, err)
    task_id = answer["waiting"][0]
    assert "done" in words(hub.calls) and not uploads(hub)
    assert last_record(hub)["metadata"]["waiting"] == [task_id]
    code, out, _err = send(hub, "--channel", "telegram", "-a", "outputs/photo.png")
    assert code == 0 and "nothing was sent yet; 1 file waits for your approval as request" in out

    code, out, err = nerva(hub, "approvals", "accept", str(task_id))
    assert code == 0, (out, err)
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert uploads(hub) == [("sendDocument", str(OWNER), PDF)], "the approved file leaves, and only that one"


def test_the_list_says_which_destinations_take_a_file(hub):
    named(hub, dev=GROUP)
    rows = hub.client.get("/api/channels/targets", headers=ADMIN).json()
    assert {row["channel"]: row["files"] for row in rows["targets"]} == {"telegram": True, "web": False, "voice": False}
    assert [row["files"] for row in rows["names"]] == [False]
    _code, out, _err = send(hub, "--list", "telegram")
    assert "takes files" in out
