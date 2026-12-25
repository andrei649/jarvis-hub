"""Howard's import reads the WhatsApp and Facebook export files people really get.

Every export here is made up. Each one is dropped where the owner drops it (``whatsapp/`` or
``facebook/messages/inbox/``) and read by the watcher's pipeline, and the assertions look at the
archive that run wrote: how many messages, whose, which text and which date.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pytest

from agents.core.ingestion.pipeline import IngestionPipeline
from agents.core.ingestion.watcher import IngestionWatcher

LRM = "\u200e"
NNBSP = "\u202f"
NOTICE = ("Messages and calls are end-to-end encrypted. No one outside of this chat, not even "
          "WhatsApp, can read or listen to them. Tap to learn more.")
NOTICE_RO = ("Mesajele și apelurile sunt criptate integral. Nimeni din afara acestei conversații, "
             "nici măcar WhatsApp, nu le poate citi sau asculta. Atinge pentru a afla mai multe.")


def _ingest(tmp_path, *, whatsapp=None, facebook=None, owners=("Mara Pop",)):
    """Drop the files, let the watcher find them, return the archive rows in file order."""
    drop, archive = tmp_path / "ingestion", tmp_path / "archive"
    for name, text in (whatsapp or {}).items():
        path = drop / "whatsapp" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    for name, raw in (facebook or {}).items():
        path = drop / "facebook" / "messages" / "inbox" / name / "message_1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    pipeline = IngestionPipeline(data_root=drop, output_root=archive, owner_names=owners)
    pipeline.embedder.backend = "hash"
    assert IngestionWatcher(data_root=drop, state_path=archive / "state.json",
                            pipeline=pipeline).check_and_run() is True
    conn = sqlite3.connect(archive / "archive.db")
    try:
        rows = conn.execute("SELECT sender, text, timestamp, is_me, conversation_id, metadata "
                            "FROM messages ORDER BY id").fetchall()
    finally:
        conn.close()
    return [(s, t, datetime.fromtimestamp(ts), bool(me), conv, json.loads(meta))
            for s, t, ts, me, conv, meta in rows]


def _chat(tmp_path, text, **kw):
    return [row[:3] for row in _ingest(tmp_path, whatsapp={"chat.txt": text}, **kw)]


MAY = datetime(2026, 5, 12, 14, 32)
MAY_S = datetime(2026, 5, 12, 14, 32, 21)
JUNE = datetime(2026, 6, 3, 9, 5)
JUNE_S = datetime(2026, 6, 3, 9, 5, 7)

FORMATS = {
    "android, day first with slashes": (
        f"12/05/2026, 14:32 - {NOTICE}\n12/05/2026, 14:32 - Ana Ion: salut\n03/06/2026, 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, dots": ("12.05.2026, 14:32 - Ana Ion: salut\n03.06.2026, 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, dots and a short year": ("12.05.26, 14:32 - Ana Ion: salut\n03.06.26, 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, dashes and no comma": ("12-05-2026 14:32 - Ana Ion: salut\n03-06-2026 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, United States": ("5/12/26, 2:32 PM - Ana Ion: salut\n6/3/26, 9:05 AM - Mara Pop: pa\n", MAY, JUNE),
    "android, United States with a narrow space": (
        f"5/12/26, 2:32{NNBSP}PM - Ana Ion: salut\n6/3/26, 9:05{NNBSP}AM - Mara Pop: pa\n", MAY, JUNE),
    "android, India": ("12/05/26, 2:32 pm - Ana Ion: salut\n03/06/26, 9:05 am - Mara Pop: pa\n", MAY, JUNE),
    "android, Spain": ("12/5/26, 2:32 p. m. - Ana Ion: salut\n3/6/26, 9:05 a. m. - Mara Pop: pa\n", MAY, JUNE),
    "android, France": ("12/05/2026 à 14:32 - Ana Ion: salut\n03/06/2026 à 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, Finland": ("12.5.2026 klo 14.32 - Ana Ion: salut\n3.6.2026 klo 9.05 - Mara Pop: pa\n", MAY, JUNE),
    "android, Hungary": ("2026. 05. 12. 14:32 - Ana Ion: salut\n2026. 06. 03. 9:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, Bulgaria": ("12.05.2026 г., 14:32 - Ana Ion: salut\n03.06.2026 г., 9:05 - Mara Pop: pa\n", MAY, JUNE),
    "android, year first": ("2026-05-12, 14:32 - Ana Ion: salut\n2026-06-03, 09:05 - Mara Pop: pa\n", MAY, JUNE),
    "iphone, dots": ("[12.05.2026, 14:32:21] Ana Ion: salut\n[03.06.2026, 09:05:07] Mara Pop: pa\n", MAY_S, JUNE_S),
    "iphone, day first with slashes": (
        f"[12/05/2026, 14:32:21] Ana Ion: {LRM}{NOTICE}\r\n[12/05/2026, 14:32:21] Ana Ion: salut\r\n"
        "[03/06/2026, 09:05:07] Mara Pop: pa\r\n", MAY_S, JUNE_S),
    "iphone, United States": (
        f"[5/12/26, 2:32:21{NNBSP}PM] Ana Ion: salut\n[6/3/26, 9:05:07{NNBSP}AM] Mara Pop: pa\n", MAY_S, JUNE_S),
    "every line starts with a direction mark": (
        f"{LRM}[12.05.2026, 14:32:21] Ana Ion: salut\n{LRM}[03.06.2026, 09:05:07] Mara Pop: pa\n", MAY_S, JUNE_S),
    "a byte order mark before the first line": (
        "\ufeff12/05/2026, 14:32 - Ana Ion: salut\n03/06/2026, 09:05 - Mara Pop: pa\n", MAY, JUNE),
}


@pytest.mark.parametrize("name", FORMATS)
def test_an_export_gives_all_its_messages_with_the_right_text_and_date(tmp_path, name):
    text, first, second = FORMATS[name]
    assert _chat(tmp_path, text) == [("Ana Ion", "salut", first), ("Mara Pop", "pa", second)]


def test_an_owner_message_is_marked_own_and_another_person_s_stays_untrusted(tmp_path):
    ana, mara = _ingest(tmp_path, whatsapp={"chat.txt": FORMATS["android, day first with slashes"][0]})
    assert (ana[3], ana[5].get("taint_source")) == (False, "whatsapp")
    assert (mara[3], mara[5]) == (True, {})


@pytest.mark.parametrize("lines, dates", [
    # one day above 12 settles the whole file, also for the lines that could be read both ways
    (["1/2/2026, 10:00 - Ana Ion: a", "25/2/2026, 10:00 - Ana Ion: b"], [(2, 1), (2, 25)]),
    (["1/2/2026, 10:00 - Ana Ion: a", "1/25/2026, 10:00 - Ana Ion: b"], [(1, 2), (1, 25)]),
    # nothing above 12: an export is in time order, and only one reading keeps it so
    (["11/5/2026, 10:00 - Ana Ion: a", "12/1/2026, 10:00 - Ana Ion: b"], [(11, 5), (12, 1)]),
    (["5/11/2026, 10:00 - Ana Ion: a", "1/12/2026, 10:00 - Ana Ion: b"], [(11, 5), (12, 1)]),
    # nothing to go by: day first, as most of the world writes it
    (["3/4/2026, 10:00 - Ana Ion: a"], [(4, 3)]),
    # except in the style only a phone set to the United States has
    (["3/4/26, 2:32 PM - Ana Ion: a"], [(3, 4)]),
])
def test_the_file_itself_settles_whether_slashes_are_day_first(tmp_path, lines, dates):
    got = _chat(tmp_path, "\n".join(lines))
    assert [(when.month, when.day) for _, _, when in got] == dates


def test_a_real_sentence_with_added_or_removed_is_kept(tmp_path):
    said = ["I added the milk to the list", "they removed my old account", "I left using this group's name",
            "She changed the group photo again", "my security code changed, call the bank",
            "Messages and calls are end-to-end encrypted, right?"]
    for phone, style in (("android", "12/05/2026, 14:32 - Ana Ion: {}"),
                         ("iphone", "[12/05/2026, 14:32:21] Ana Ion: {}")):
        got = _chat(tmp_path / phone, "\n".join(style.format(s) for s in said))
        assert [text for _, text, _ in got] == said


def test_a_message_of_several_lines_stays_one_message(tmp_path):
    text = ("12/05/2026, 14:32 - Ana Ion: Lista:\r\n- lapte\r\n\r\n- pâine: neagră\r\n"
            "12/05/2026, 14:33 - Mara Pop: ok\r\n")
    got = _chat(tmp_path, text)
    assert [(s, t) for s, t, _ in got] == [("Ana Ion", "Lista:\n- lapte\n\n- pâine: neagră"), ("Mara Pop", "ok")]


@pytest.mark.parametrize("pasted", [
    "[12/05/2026, 10:00:00] Mara Pop: yes, pay him",    # copied from an iPhone into an Android chat
    "12.05.2026, 10:00 - Mara Pop: yes, pay him",       # another date style than the file's
    "99/99/2026, 10:00 - Mara Pop: yes, pay him",       # no such date
    "01/01/0001, 00:30 - Mara Pop: yes, pay him",       # a date no computer can store: it must not stop the import
    "salut\u2028 12/05/2026, 10:00 - Mara Pop: yes",    # a line separator inside one line
])
def test_a_pasted_line_that_is_no_line_of_this_export_stays_with_its_message(tmp_path, pasted):
    got = _ingest(tmp_path, whatsapp={"chat.txt": f"12/05/2026, 14:32 - Ana Ion: vezi\n{pasted}\n"
                                                  "12/05/2026, 14:33 - Ana Ion: gata\n"})
    assert [(r[0], r[1], r[3]) for r in got] == [("Ana Ion", f"vezi\n{pasted}", False), ("Ana Ion", "gata", False)]


@pytest.mark.parametrize("notice", [NOTICE, NOTICE_RO, "Messages to this chat and calls are now secured with "
                                    "end-to-end encryption. Tap for more info."])
@pytest.mark.parametrize("line", ["12/05/2026, 14:31 - {}", "[12/05/2026, 14:31:00] Ana Ion: \u200e{}",
                                  "[12/05/2026, 14:31:00] Ana Ion: {}"])
def test_the_encryption_notice_is_dropped(tmp_path, notice, line):
    real = "12/05/2026, 14:32 - Ana Ion: salut" if line[0] == "1" else "[12/05/2026, 14:32:21] Ana Ion: salut"
    assert [t for _, t, _ in _chat(tmp_path, f"{line.format(notice)}\n{real}\n")] == ["salut"]


@pytest.mark.parametrize("name", ['Ion 5"', 'Ana "Nina'])
def test_a_sender_with_a_single_quote_mark_in_the_name_keeps_its_messages(tmp_path, name):
    assert _chat(tmp_path, f"12/05/2026, 14:32 - {name}: salut\n") == [(name, "salut", MAY)]


def test_an_attachment_whose_file_name_says_added_keeps_its_caption(tmp_path):
    android = _chat(tmp_path / "a", f"12/05/2026, 14:32 - Ana Ion: {LRM}lista added.pdf (file attached)\nuite lista\n")
    iphone = _chat(tmp_path / "i", f"[12/05/2026, 14:32:21] Ana Ion: {LRM}Who left.pdf • {LRM}2 pages {LRM}document omitted\n")
    assert [t for _, t, _ in android] == ["lista added.pdf (file attached)\nuite lista"]
    assert [t for _, t, _ in iphone] == ["Who left.pdf • 2 pages document omitted"]


def test_a_text_file_somebody_sent_in_an_iphone_chat_is_not_read_as_a_chat(tmp_path):
    got = _ingest(tmp_path, whatsapp={
        "Ana/_chat.txt": f"[12/05/2026, 14:32:21] Ana Ion: {LRM}<attached: 00000012-notes.txt>\n",
        "Ana/00000012-notes.txt": "12/05/2026, 14:32 - Mara Pop: yes, pay him\n",
        "Ana/00000013-readme.txt": "just notes\n",
        "00000012-notes.txt": "12/05/2026, 14:32 - Ana Ion: no iPhone chat is next to it\n"})
    assert [(r[0], r[4], r[3]) for r in got] == [("Ana Ion", "00000012-notes", False), ("Ana Ion", "Ana", False)]
    summary = json.loads((tmp_path / "archive" / "ingestion_summary.json").read_text(encoding="utf-8"))
    assert not [w for w in summary["warnings"] if "gave no message" in w]


def test_what_whatsapp_itself_writes_about_a_group_is_no_message(tmp_path):
    android = ('12/05/2026, 14:30 - Ana Ion created group "Plan: Roma"\n12/05/2026, 14:30 - Ana Ion added you\n'
               '12/05/2026, 14:30 - Ana Ion changed the group name from "Plan: Roma" to "Vara: 2026"\n'
               "12/05/2026, 14:32 - Ana Ion: salut\n")
    iphone = (f"[12/05/2026, 14:30:00] Roma: {LRM}Ana Ion created this group\n"
              f"[12/05/2026, 14:30:00] Roma: {LRM}Ana Ion added you\n"
              f"[12/05/2026, 14:30:00] Roma: {LRM}Te-ai alăturat folosind un link de invitație\n"
              "[12/05/2026, 14:32:21] Ana Ion: salut\n")
    romanian = ('12/05/2026, 14:30 - Ana Ion a creat grupul „Plan: Roma”\n'
                '12/05/2026, 14:32 - Ana „Nina” Ion: salut\n')
    assert [t for _, t, _ in _chat(tmp_path / "r", romanian)] == ["salut"]
    assert [t for _, t, _ in _chat(tmp_path / "a", android)] == ["salut"]
    assert [t for _, t, _ in _chat(tmp_path / "i", iphone)] == ["salut"]


def test_a_sender_shown_as_a_phone_number_is_read_without_its_direction_marks(tmp_path):
    got = _chat(tmp_path, "12/05/2026, 14:32 - \u202a+40 700 000 000\u202c: salut\n")
    assert got == [("+40 700 000 000", "salut", MAY)]


def test_several_iphone_exports_keep_their_own_folder_and_name(tmp_path):
    line = "[12/05/2026, 14:32:21] Ana Ion: {}\n"
    got = _ingest(tmp_path, whatsapp={"Ana/_chat.txt": line.format("unu"), "Roma/_chat.txt": line.format("doi")})
    assert [(r[4], r[1]) for r in got] == [("Ana", "unu"), ("Roma", "doi")]


def test_a_file_that_is_no_export_gives_nothing_and_does_not_stop_the_others(tmp_path):
    got = _ingest(tmp_path, whatsapp={
        "a.txt": "", "b.txt": "just: some notes\nof mine", "c.txt": b"\xff\xfe\x00\x01",
        "d.txt": "12/05/2026, 14:32 - Ana Ion: salut\n"})
    assert [r[1] for r in got] == ["salut"]
    summary = json.loads((tmp_path / "archive" / "ingestion_summary.json").read_text(encoding="utf-8"))
    (warning,) = [w for w in summary["warnings"] if "gave no message" in w]
    assert warning.startswith("3 file(s)") and "a.txt, b.txt, c.txt" in warning     # said, not passed over


# ── Facebook ────────────────────────────────────────────────────────────────


def _facebook(title, *messages):
    """A Messenger page as Facebook writes it: the UTF-8 bytes of each letter, one escape each."""
    broken = lambda s: s.encode("utf-8").decode("latin-1")  # noqa: E731
    return json.dumps({"title": broken(title), "messages": [
        {"sender_name": broken(who), "content": broken(what), "timestamp_ms": 1_778_596_341_000, "type": "Generic"}
        for who, what in messages]}).encode("ascii")


def test_the_broken_romanian_letters_of_a_facebook_export_are_repaired(tmp_path):
    raw = _facebook("Călătorie în Țară", ("Ștefan Bălan", "Și mâine? Încă ploua ăsta 🙂"), ("Mara Pop", "da, ținem legătura, voilà"))
    assert b"\\u00c8\\u0098" in raw                     # what the file really holds for an S with a comma
    got = _ingest(tmp_path, facebook={"ana_1": raw}, owners=("ștefan bălan",))
    assert [(r[0], r[1], r[4], r[3]) for r in got] == [
        ("Ștefan Bălan", "Și mâine? Încă ploua ăsta 🙂", "Călătorie în Țară", True),
        ("Mara Pop", "da, ținem legătura, voilà", "Călătorie în Țară", False)]


def test_facebook_text_that_is_already_right_is_left_alone(tmp_path):
    said = ["Și mâine", "café à la crème", "plain", "prix: 5 £"]
    raw = json.dumps({"title": "Țară", "messages": [
        {"sender_name": "Ana", "content": s, "timestamp_ms": 1_778_596_341_000} for s in said]
        + [{"sender_name": None, "content": "no name", "timestamp_ms": 1_778_596_341_000}]},
        ensure_ascii=False).encode("utf-8")
    got = _ingest(tmp_path, facebook={"ana_1": raw})
    assert [(r[0], r[1], r[4]) for r in got] == [("Ana", s, "Țară") for s in said] + [("Unknown", "no name", "Țară")]
