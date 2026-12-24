"""H580: a file a reply hands over reaches the owner where the reply is read: the console's chat,
`nerva chat`, Telegram and the run of a scheduled question; and one that may not leave never does.

One hub boots as it ships, with Telegram's side of the wire and the model as stand-ins.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3

import pytest

from agents.core import reply_attachments
from agents.core.channels import media_delivery
from tests.platform_marks import linked_test_file
from tests.telegram_hub import MP4, OWNER, PDF, PNG, booted, methods, ogg_opus, words

ADMIN = {"X-Admin-Token": "h580-owner"}
USER = {"X-User-Token": "h580-user"}
UPLOADS = {"sendPhoto", "sendDocument", "sendVideo", "sendVoice", "sendAnimation", "sendAudio"}
FILES = {"workspace/outputs/report.pdf": PDF, "outputs/photo.png": PNG, "outputs/clip.mp4": MP4,
         "outputs/note.ogg": ogg_opus(1), "outputs/page.html": b"<script>alert(1)</script>"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from agents import web

    patch = pytest.MonkeyPatch()
    patch.setenv("JARVIS_ACTION_KERNEL", "")
    patch.setenv("JARVIS_ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    patch.setenv("JARVIS_USER_TOKEN", USER["X-User-Token"])
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    patch.setattr(web, "USER_TOKEN", USER["X-User-Token"])
    try:
        with booted(tmp_path_factory.mktemp("h580")) as api:
            yield api
    finally:
        patch.undo()


@pytest.fixture
def hub(world, monkeypatch):
    from agents import web
    from agents.core.routers import _deps

    for guard in (web._user_guard, _deps.user_guard):       # the real doors
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    monkeypatch.setattr(world.orch.jobs, "_quiet", lambda: False)      # whatever the hour of the test is
    for name, data in FILES.items():
        (world.root / name).parent.mkdir(parents=True, exist_ok=True)
        (world.root / name).write_bytes(data)
    world.calls.clear()
    world.answers.clear()
    return world


def said(hub, reply, *, stream=False, headers=ADMIN, text="make it", **more):
    """The answer of one turn whose model says *reply*, and every byte of it on the wire."""
    hub.model.reply, before = reply, len(hub.model.calls)
    answer = hub.client.post("/chat/stream" if stream else "/chat", headers=headers, json={"message": text, **more})
    assert answer.status_code == 200, answer.text
    hub.told = "\n".join(call["system"] for call in hub.model.calls[before:])
    if not stream:
        return answer.json(), answer.text
    events = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
    end = next(event for event in events if event["type"] == "end")
    end["reply"], end["streamed"] = end["text"], "".join(e["text"] for e in events if e["type"] == "token")
    return end, answer.text


def fetch(hub, file, headers=ADMIN):
    return hub.client.get(f"/api/chat/attachments/{file if isinstance(file, str) else file['id']}", headers=headers)


def notes(answer):
    return " ".join(row["text"] for row in answer["notices"] if row["code"] == "attachment_refused")


def job(hub, **options):
    runner = hub.orch.jobs
    made = runner.create(name="Weekly report", schedule_text="0 9 * * 1", action={"type": "ask", "prompt": "make the report"},
                         **({"options": options} if options else {}))
    return made.id


def fire(hub, job_id):
    return hub.client.portal.call(lambda: hub.orch.jobs.fire(job_id, force=True))


# ── the file arrives ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
def test_a_generated_file_stands_beside_the_reply_and_no_frame_names_its_path(hub, stream):
    answer, wire = said(hub, "The report is ready.\n\nMEDIA: outputs/report.pdf\n\nAnything else?", stream=stream)
    assert answer["reply"] == "The report is ready.\n\nAnything else?"
    assert answer.get("streamed", answer["reply"]) == answer["reply"]
    (file,) = answer["attachments"]
    assert file == {"id": file["id"], "name": "report.pdf", "mime": "application/pdf", "size": len(PDF)}
    assert "MEDIA:" not in wire and "outputs/" not in wire and str(hub.root) not in wire
    # What was judged is what is handed over, also after the file has changed.
    (hub.root / "workspace/outputs/report.pdf").write_bytes(b"another file by now")
    got = fetch(hub, file)
    assert (got.status_code, got.content) == (200, PDF)
    assert got.headers["content-disposition"].startswith('attachment; filename="report.pdf"')
    assert "MEDIA: outputs/" in hub.told and str(hub.root) not in hub.told


def test_a_picture_a_sound_and_a_video_keep_their_type_and_a_web_page_is_only_bytes(hub):
    answer, _ = said(hub, "\n".join(f"MEDIA: outputs/{name}" for name in ("photo.png", "note.ogg", "clip.mp4", "page.html")))
    kinds = {file["name"]: fetch(hub, file).headers for file in answer["attachments"]}
    assert {name: headers["content-type"].split(";")[0] for name, headers in kinds.items()} == {
        "photo.png": "image/png", "note.ogg": "audio/ogg", "clip.mp4": "video/mp4", "page.html": "application/octet-stream"}
    for headers in kinds.values():
        assert headers["x-content-type-options"] == "nosniff" and headers["content-security-policy"].startswith("sandbox")
        assert headers["cache-control"] == "no-store"
    assert answer["reply"].startswith("Attached: photo.png (")          # words for a reply that had none


def test_the_same_reply_on_telegram_sends_the_file_once(hub):
    hub.model.reply = "Here it is.\nMEDIA: outputs/report.pdf"
    calls = hub.send({"text": "send me the report"}, lambda c: "sendDocument" in methods(c))
    assert [next(iter(files.values()))[1] for method, _f, files in calls if method in UPLOADS] == [PDF]
    assert "MEDIA:" not in words(calls)


def test_a_scheduled_question_hands_its_file_to_telegram_once_and_keeps_it_with_the_run(hub):
    hub.model.reply, before = "The weekly report.\n\nMEDIA: outputs/report.pdf", len(hub.model.calls)
    job_id = job(hub)
    run = fire(hub, job_id)
    assert run.status == "ok", run
    assert any("MEDIA: outputs/" in call["system"] for call in hub.model.calls[before:])
    assert methods(hub.calls) == ["sendMessage", "sendDocument"]
    text = words(hub.calls)
    assert "The weekly report." in text and f"Attached: report.pdf ({len(PDF)} bytes)" in text and "MEDIA:" not in text
    assert [next(iter(files.values()))[1] for method, _f, files in hub.calls if method in UPLOADS] == [PDF]

    for path, key in ((f"/api/jobs/{job_id}/runs", "runs"), ("/api/jobs/runs", "runs"), ("/api/jobs/inbox", "items")):
        rows = hub.client.get(path, headers=ADMIN).json()[key]
        (file,) = next(row for row in rows if row["job_id"] == job_id)["attachments"]
        assert fetch(hub, file).content == PDF
    assert hub.client.delete(f"/api/jobs/{job_id}", headers=ADMIN).status_code == 200
    assert fetch(hub, file).status_code == 404


def test_a_held_message_brings_its_file_when_the_quiet_hours_end_as_it_was_when_it_ran(hub, monkeypatch):
    runner = hub.orch.jobs
    hub.model.reply = "Night work.\nMEDIA: outputs/report.pdf"
    job_id = job(hub)
    monkeypatch.setattr(runner, "_quiet", lambda: True)
    assert "held" in fire(hub, job_id).summary and hub.calls == []
    (hub.root / "workspace/outputs/report.pdf").unlink()
    monkeypatch.setattr(runner, "_quiet", lambda: False)
    assert hub.client.portal.call(runner.flush_held) == 1
    assert [next(iter(files.values()))[1] for method, _f, files in hub.calls if method in UPLOADS] == [PDF]
    hub.client.portal.call(runner.flush_held)
    assert methods(hub.calls).count("sendDocument") == 1


def test_a_jobs_file_that_telegram_does_not_take_is_said_and_the_words_stay_delivered(hub):
    hub.model.reply = "The weekly report.\nMEDIA: outputs/report.pdf"
    hub.answers["sendDocument"] = [(413, {})]
    job_id = job(hub)
    run = fire(hub, job_id)
    assert run.status == "ok" and hub.orch.jobs.store.get(job_id).as_dict()["last_delivery_status"] == "ok"
    assert "Attachment 1 was not sent: it is too large for Telegram." in words(hub.calls)
    assert "Nerva keeps what was attached with this run" in words(hub.calls)


def test_a_job_that_answers_elsewhere_than_the_owners_chat_sends_no_file_there(hub):
    from agents.core import settings_db

    settings_db.put_category("channels", {"directory": {"team": {"channel": "telegram", "chat_id": -1005}}})
    hub.orch.load_runtime_settings()
    try:
        hub.model.reply = "The weekly report.\nMEDIA: outputs/report.pdf"
        assert fire(hub, job(hub, deliver=["#team"])).status == "ok"
    finally:
        settings_db.put_category("channels", {"directory": {}})
        hub.orch.load_runtime_settings()
    assert not UPLOADS & set(methods(hub.calls))
    assert "files go only to your own private chat" in words(hub.calls)


def test_the_kernel_decides_a_jobs_file_and_the_owner_can_approve_it(hub, monkeypatch):
    from agents.core.kernel import Decision, Verdict

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    asked = []

    def judge(verdict):
        def kernel(action):
            asked.append(action)
            return Decision(verdict, "by the test")
        monkeypatch.setattr(hub.adapter, "media_kernel", kernel)

    hub.model.reply = "The weekly report.\nMEDIA: outputs/report.pdf"
    judge(Verdict.DENY)
    store = reply_attachments.Store()
    job_id = job(hub)
    kept = store.keep(reply_attachments.run_source(job_id, 9), "r", [("outputs/report.pdf", _item())], [])
    row = {"job_id": job_id, "run_id": 9, "target": "telegram"}

    def send():
        delivery = hub.orch.jobs.text_delivery
        return hub.client.portal.call(delivery._files_to_chat, row, (hub.adapter, str(OWNER)), kept)

    assert send() == ["attachment 1 was not sent: the Action Kernel refused it (by the test)"]
    assert asked[0].kind == "channel_send" and asked[0].payload["attachment"]["sha256"] == _item().sha256
    judge(Verdict.QUEUE)
    monkeypatch.setattr(hub.adapter, "media_request", lambda cid, item, **more: {"ok": True, "task_id": 77})
    assert send() == ["attachment 1 waits for your approval. /approve 77 shows the request"]
    assert not UPLOADS & set(methods(hub.calls))
    judge(Verdict.GRANT)
    assert send() == [] and methods(hub.calls) == ["sendDocument"]


def _item():
    return media_delivery.resolve(media_delivery.located("outputs/report.pdf"))


# ── and one that may not leave never does ────────────────────────────────────

def test_a_file_that_may_not_leave_is_refused_by_name_of_the_reason_on_every_surface(hub, tmp_path, monkeypatch):
    private = tmp_path / ".ssh"
    private.mkdir()
    (private / "id_rsa").write_bytes(b"private key")
    out = hub.root / "outputs"
    for link in ("link.pdf", "twin.pdf"):
        (out / link).unlink(missing_ok=True)
    linked_test_file(out / "link.pdf", private / "id_rsa")
    os.link(private / "id_rsa", out / "twin.pdf")
    (out / "big.bin").write_bytes(b"x" * 9000)
    monkeypatch.setenv(media_delivery.MAX_BYTES_ENV, "8192")
    cases = {str(private / "id_rsa"): "not in a folder Nerva may send from",
             "outputs/link.pdf": "not in a folder Nerva may send from",       # where it really is
             "outputs/twin.pdf": "hard links",
             "outputs/../security/x": "climbs out with '..'",
             "outputs/big.bin": "larger than the attachment limit",
             "outputs/gone.pdf": "does not exist"}
    before = sorted(path.name for path in (hub.root / "reply-attachments").glob("*"))
    for path, why in cases.items():
        for stream in (False, True):
            answer, wire = said(hub, f"Here.\nMEDIA: {path}", stream=stream)
            assert why in notes(answer), (path, stream, answer["notices"])
            assert "attachments" not in answer and answer["reply"] == "Here." and str(private) not in wire
        hub.calls.clear()
        hub.model.reply = f"Here.\nMEDIA: {path}"
        assert fire(hub, job(hub)).status == "ok"
        assert methods(hub.calls) == ["sendMessage"] and why in words(hub.calls) and str(private) not in words(hub.calls)
    assert sorted(path.name for path in (hub.root / "reply-attachments").glob("*")) == before
    (out / "twin.pdf").unlink()


def test_four_files_go_with_one_reply_and_the_fifth_is_said(hub):
    for n in range(5):
        (hub.root / f"outputs/n{n}.txt").write_text(str(n), encoding="utf-8")
    answer, _ = said(hub, "All.\n" + "\n".join(f"MEDIA: outputs/n{n}.txt" for n in range(5)))
    assert [file["name"] for file in answer["attachments"]] == ["n0.txt", "n1.txt", "n2.txt", "n3.txt"]
    assert "Attachment 5 was not sent: a reply carries at most four files." in notes(answer)


def test_a_guest_gets_no_file_no_way_to_ask_for_one_and_no_path(hub, monkeypatch):
    answer, _ = said(hub, "Mine.\nMEDIA: outputs/report.pdf")
    before = len(list((hub.root / "reply-attachments").iterdir()))
    for stream in (False, True):
        got, wire = said(hub, "Here.\nMEDIA: outputs/report.pdf", stream=stream, headers=USER)
        assert "attachments" not in got and got["reply"] == "Here." and "report.pdf" not in wire
        assert notes(got) == reply_attachments.OWNER_ONLY
        assert hub.told and "MEDIA:" not in hub.told
    assert len(list((hub.root / "reply-attachments").iterdir())) == before
    assert fetch(hub, answer["attachments"][0], USER).status_code in (401, 403)
    assert fetch(hub, answer["attachments"][0], {}).status_code in (401, 403)
    assert fetch(hub, "at-" + "0" * 32).status_code == fetch(hub, "..%2Fsettings.db").status_code == 404


def test_a_line_in_a_code_block_and_the_text_of_a_command_attach_nothing(hub, monkeypatch):
    fenced = "Write it so:\n```\nMEDIA: outputs/report.pdf\n```"
    for stream in (False, True):
        answer, _ = said(hub, fenced, stream=stream)
        assert answer["reply"] == fenced and "attachments" not in answer
        assert answer.get("streamed", fenced) == fenced

    async def handled(*_args, **_kw):
        return "MEDIA: outputs/report.pdf"
    monkeypatch.setattr(hub.orch, "handle_input", handled)
    answer, _ = said(hub, "", text="/status")
    assert answer["reply"] == "MEDIA: outputs/report.pdf" and "attachments" not in answer


# ── afterwards ───────────────────────────────────────────────────────────────

def test_a_reopened_chat_has_its_files_until_it_is_deleted(hub):
    hub.client.portal.call(hub.orch.new_session, "h580-reopened")
    first, _ = said(hub, "One.\nMEDIA: outputs/report.pdf")
    chat = first["session_id"]
    (hub.root / "workspace/outputs/report.pdf").write_bytes(PDF + b"second")
    second, _ = said(hub, "One.\nMEDIA: outputs/report.pdf", session_id=chat)
    said(hub, "Two.\nMEDIA: outputs/gone.pdf", session_id=chat)
    for call in (lambda: hub.client.get(f"/sessions/{chat}/view", headers=ADMIN),
                 lambda: hub.client.post("/sessions/resume", headers=ADMIN, json={"session_id": chat})):
        answer = call()
        assert answer.status_code == 200, answer.text
        rows = [row for row in answer.json()["turns"] if row["role"] == "assistant"][-3:]
        assert [row["content"] for row in rows] == ["One.", "One.", "Two."]
        assert [row.get("attachments") for row in rows] == [first["attachments"], second["attachments"], None]
        assert rows[2]["attachment_notes"] == ["Attachment 1 was not sent: it does not exist."]
        assert "MEDIA:" not in json.dumps(answer.json()["turns"])
    assert [fetch(hub, f["attachments"][0]).content for f in (first, second)] == [PDF, PDF + b"second"]

    hub.client.portal.call(hub.orch.new_session, "h580-other")
    gone = hub.client.request("DELETE", f"/sessions/{chat}?confirm=DELETE", headers=ADMIN)
    assert gone.status_code == 200, gone.text
    assert fetch(hub, first["attachments"][0]).status_code == 404
    assert not (hub.root / "reply-attachments" / first["attachments"][0]["id"]).exists()


def test_a_reply_with_a_masked_key_in_it_keeps_its_file_in_a_reopened_chat(hub):
    """The conversation holds the reply without the key; the file is found by those words."""
    hub.client.portal.call(hub.orch.new_session, "h580-masked")
    key = "sk-" + "ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH1234"
    answer, _ = said(hub, f"The key {key} is old.\nMEDIA: outputs/report.pdf")
    row = hub.client.get(f"/sessions/{answer['session_id']}/view", headers=ADMIN).json()["turns"][-1]
    assert key not in row["content"] and row["content"].startswith("The key ")
    assert (row.get("attachments"), row.get("attachment_notes")) == (answer["attachments"], None)


def test_the_copies_are_records_to_the_skill_scan_and_to_a_profile_export(tmp_path, monkeypatch):
    """A kept film or report is no text for a model: it neither stops a skill consolidation nor
    counts as a mention of a skill, and an export names it for what it is."""
    from agents.core import profile_bundle_files
    from agents.core.skills import stored_text

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    big = media_delivery.DeliverableFile("film.mp4", b"x" * (stored_text.MAX_TREE_FILE_BYTES + 1), "video/mp4", "0" * 64)
    note = media_delivery.DeliverableFile("note.txt", b"the weekly-report skill", "text/plain", "0" * 64)
    reply_attachments.Store(tmp_path).keep("session:a", "r", [("outputs/film.mp4", big), ("outputs/note.txt", note)], ["n"])
    texts, unread = stored_text.read(None)
    assert not [row for row in texts + unread if "reply-attachments" in str(row.get("name"))]
    assert {"reply-attachments", "reply-attachments.db"} <= set(
        profile_bundle_files._RUN_TIME["its conversations and memory"])


def test_a_copy_goes_when_its_time_or_the_room_is_up_and_a_changed_one_is_not_handed_over(hub, tmp_path, monkeypatch):
    store, item = reply_attachments.Store(tmp_path), _item()
    day = 86_400.0
    (old,) = store.keep("session:a", "old", [("p", item)], [], now=0.0)
    assert store.read(old["id"], now=29 * day) is not None and store.read(old["id"], now=31 * day) is None
    store.sweep(now=31 * day)
    assert list((tmp_path / "reply-attachments").iterdir()) == []

    monkeypatch.setattr(reply_attachments, "MAX_TOTAL", len(PDF) * 2)
    ids = [store.keep("session:a", f"r{n}", [("p", item)], [], now=100 * day + n)[0]["id"] for n in range(3)]
    assert [store.read(i, now=100 * day + 9) is not None for i in ids] == [False, True, True]
    (tmp_path / "reply-attachments" / ids[2]).write_bytes(b"X" * len(PDF))
    assert store.read(ids[2], now=100 * day + 9) is None

    # A write that fails leaves neither a row nor a file, and the reply says so.
    monkeypatch.setattr(reply_attachments.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError):
        store.keep("session:a", "r9", [("p", item)], [], now=100 * day + 10)
    assert len(list((tmp_path / "reply-attachments").iterdir())) == 2
    monkeypatch.undo()
    monkeypatch.setattr(reply_attachments.Store, "keep", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError()))
    kept = asyncio.run(reply_attachments.collect("Here.\nMEDIA: outputs/report.pdf", source="session:a", owner=True))
    assert kept.text == "Here." and not kept.files and "no copy could be written" in kept.problems[0]


# ── the terminal ─────────────────────────────────────────────────────────────

def terminal(hub, *argv):
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main
    from tests.support.telegram_setup import opener

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                      client_factory=lambda env: HubClient(admin_token=ADMIN["X-Admin-Token"], opener=opener(hub.client)))
    return main(list(argv), context=context), out.getvalue(), err.getvalue(), context


def test_nerva_chat_names_the_file_and_saves_it_without_writing_over_one(hub, tmp_path):
    hub.model.reply = "Ready.\nMEDIA: outputs/report.pdf\nMEDIA: outputs/gone.pdf"
    code, out, err, _ = terminal(hub, "chat", "-z", "make it")
    assert (code, out) == (0, "Ready.\n") and f"attached: report.pdf ({len(PDF)} bytes)" in err
    assert "Attachment 2 was not sent: it does not exist." in err
    code, out, err, _ = terminal(hub, "chat", "-z", "make it", "--save-files", str(tmp_path))
    assert (code, out) == (0, "Ready.\n") and (tmp_path / "report.pdf").read_bytes() == PDF
    (tmp_path / "report.pdf").write_bytes(b"mine")
    code, _out, err, _ = terminal(hub, "chat", "-z", "make it", "--save-files", str(tmp_path))
    assert code == 1 and "exists already" in err and (tmp_path / "report.pdf").read_bytes() == b"mine"
    asked = len(hub.model.calls)
    code, _out, err, _ = terminal(hub, "chat", "make it", "--save-files", str(tmp_path / "nowhere"))
    assert code == 2 and "is not a folder" in err and len(hub.model.calls) == asked


def test_the_interactive_chat_lists_and_saves_what_its_replies_handed_over(hub, tmp_path, monkeypatch):
    from agents.cli.repl import Repl

    monkeypatch.chdir(tmp_path)
    *_, context = terminal(hub, "--version")
    context.err = io.StringIO()
    chat = Repl(context, history=False)
    chat.local("/attached 1")
    answer, _ = said(hub, "Ready.\nMEDIA: outputs/report.pdf")
    chat.show_reply(answer)
    answer["attachments"][0]["name"] = "../../etc/CON"
    chat.show_reply(answer)
    for line in ("/attached", "/attached 1", "/attached 1", "/attached 1 copy.pdf", "/attached 2", "/attached 3"):
        chat.local(line)
    shown = context.err.getvalue()
    assert "no reply here has handed over a file yet" in shown and "Attached [1] report.pdf" in shown
    assert (tmp_path / "report.pdf").read_bytes() == (tmp_path / "copy.pdf").read_bytes() == PDF
    assert "exists already" in shown and "usage: /attached" in shown
    assert (tmp_path / "_CON").read_bytes() == PDF


async def test_an_editor_is_told_the_names_and_the_reasons_because_it_draws_no_file(tmp_path):
    from tests.test_g11_acp import Editor, FakeBackend, _init, _wire

    class Hub(FakeBackend):
        async def stream_turn(self, *args, **more):
            return {**await super().stream_turn(*args, **more),
                    "attachments": [{"id": "at-" + "1" * 32, "name": "report.pdf", "mime": "application/pdf", "size": 45}],
                    "notices": [{"code": "attachment_refused", "text": "Attachment 2 was not sent: it does not exist."}]}

    editor = Editor()
    _server, close = await _wire(Hub(), editor)
    try:
        _reply, sid = await _init(editor, tmp_path)
        await editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "make it"}]})
        said_there = "".join(row["content"]["text"] for row in editor.kinds("agent_message_chunk"))
        assert "Attached: report.pdf. Open this conversation in Nerva" in said_there
        assert "Attachment 2 was not sent: it does not exist." in said_there
    finally:
        await close()
