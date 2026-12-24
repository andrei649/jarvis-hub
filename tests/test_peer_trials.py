"""WP-18: one hosted trial is prepared, checked and recorded without editing a CSV by hand."""

import csv
import datetime
import io
import socket
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from scripts import peer_trials  # noqa: E402

#: How many entries the register had when its counts were verified. Later trials add rows below them.
ENTRIES_ON_2026_12_24 = 39
RIGHT = {
    "Product": "Claude", "Client and version": "claude.ai in Chrome", "The product's own client": "yes",
    "Date": datetime.date.today().isoformat(), "Plan": "free", "Model shown": "claude-opus-4-5-20251124",
    "Minutes": "14", "Times you stepped in": "1",
    "First answer, North": "63", "First answer, South": "44", "First answer, total": "107",
    "First answer, larger region": "North",
    "Second answer, North": "63", "Second answer, South": "55", "Second answer, total": "118",
    "Second answer, change": "+11", "Second answer, larger region": "north",
    "Editable report made": "yes", "Change inspected in the app": "yes", "Report exported": "yes",
    "First version restored": "yes", "Restored version still there after reopening": "yes",
    "Both input files left unchanged": "yes", "Notes": "none",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refused(*_args, **_kwargs):
        raise AssertionError("peer_trials.py must not use the network")
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)


@pytest.fixture
def register(tmp_path):
    lines = peer_trials.REGISTER.read_text(encoding="utf-8").splitlines(keepends=True)
    copy = tmp_path / "register.csv"
    copy.write_text("".join(lines[:ENTRIES_ON_2026_12_24 + 1]), encoding="utf-8", newline="")
    return copy


@pytest.fixture
def run(capsys, register):
    def command(*argv):
        code = peer_trials.main(["--register", str(register), *map(str, argv)])
        said = capsys.readouterr()
        return code, said.out, said.err
    return command


@pytest.fixture
def kit(tmp_path, run):
    folder = tmp_path / "trial"
    assert run("kit", folder)[0] == 0
    return folder


def fill(folder, **changes):
    """Write *RIGHT* after each colon, as a person does; a change to None leaves the field empty."""
    answers = {**RIGHT, **{key.replace("__", ", ").replace("_", " "): value for key, value in changes.items()}}
    sheet = folder / "answers.txt"
    lines = []
    for line in sheet.read_text(encoding="utf-8").splitlines():
        key = line.partition(":")[0]
        lines.append(f"{key}: {answers[key] or ''}" if key in answers and not line.startswith("#") else line)
    sheet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sheet


def last_row(register):
    return list(csv.DictReader(io.StringIO(register.read_text(encoding="utf-8"))))[-1]


def test_status_counts_44_17_and_179_and_names_what_is_missing(run):
    code, out, _ = run("status")
    assert code == 0
    table = {line[:20].strip(): line[20:].split() for line in out.splitlines()[:8]}
    assert table["All"] == ["44", "17", "179"]
    assert table["OpenCode"] == ["24", "0", "16"] and table["OpenClaw"] == ["20", "0", "20"]
    assert table["ChatGPT"] == ["0", "1", "39"] and table["Google Antigravity"] == ["0", "2", "38"]
    missing = next(line for line in out.splitlines() if line.startswith("OpenCode: "))
    assert missing == "OpenCode: A04 A05 B02 B03 B04 B05 C02 C03 D06 D07 E03 E04 E05 F03 F04 F06"


def test_the_register_in_the_repository_is_readable_and_adds_up(capsys):
    assert peer_trials.main(["status"]) == 0
    totals = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("All ")).split()[1:]
    assert sum(map(int, totals)) == 240 and int(totals[0]) >= 44


def test_the_kit_holds_the_task_of_the_comparison_page(kit):
    assert {p.name for p in kit.iterdir()} == {"units.csv", "control.txt", "prompts.txt", "expected.txt", "answers.txt"}
    page = (repo_root / "docs/benchmarks/2026-12-02-workshop-comparison.md").read_text(encoding="utf-8")
    assert (kit / "units.csv").read_bytes() == b"region,units,unit_price\nNorth,7,9\nSouth,4,11\n"
    assert (kit / "units.csv").read_text(encoding="utf-8") in page
    prompts = (kit / "prompts.txt").read_text(encoding="utf-8")
    for number in ("1", "2"):
        written = next(line for line in page.splitlines() if line.startswith(f"{number}. “Use" if number == "1" else
                                                                             f"{number}. “Revise"))
        assert written[3:].strip("“”").replace("`", "") in prompts
    answers = (kit / "expected.txt").read_text(encoding="utf-8")
    assert "North 63, South 44, total 107" in answers and "North 63, South 55, total 118, change 11" in answers


def test_a_right_sheet_passes_and_add_appends_one_row(kit, run, register):
    sheet, before = fill(kit), register.read_bytes()
    code, out, _ = run("check", sheet)
    assert code == 0 and "Every step that was tried worked" in out and "Failed" not in out
    assert register.read_bytes() == before
    assert run("add", sheet)[0] == 0
    after = register.read_bytes()
    assert after.startswith(before) and after.count(b"\n") == before.count(b"\n") + 1
    row = last_row(register)
    assert (row["product"], row["trial_scope"], row["entry_point"]) == ("Claude", "client", "claude.ai in Chrome")
    assert row["workflow_ids"] == "A03 C01 C07 D02 D03 D05 E06"
    assert "total 107" in row["observation"] and "change 11" in row["observation"]
    assert "No step failed." in row["observation"] and "kept their SHA-256" in row["observation"]
    # the pairs are now counted, and a pair that was only related before is not counted twice
    table = {line[:20].strip(): line[20:].split() for line in run("status")[1].splitlines()[:8]}
    assert table["Claude"] == ["7", "5", "28"] and table["All"] == ["51", "14", "175"]


def test_a_wrong_total_is_recorded_as_a_failed_step(kit, run, register):
    sheet = fill(kit, Second_answer__total="117")
    code, out, _ = run("check", sheet)
    assert code == 0 and "Failed step: second answer, total: 117 instead of 118" in out
    assert run("add", sheet)[0] == 0
    observation = last_row(register)["observation"]
    assert "Failed: second answer, total: 117 instead of 118." in observation and "No step failed" not in observation


def test_a_trial_the_app_stopped_is_still_a_result(kit, run, register):
    second = {f"Second_answer__{part}": "not tried" for part in ("North", "South", "total", "change", "larger_region")}
    sheet = fill(kit, First_answer__total="none", First_answer__larger_region="South", Editable_report_made="no",
                 Change_inspected_in_the_app="not tried", Report_exported="not tried", First_version_restored="not tried",
                 Restored_version_still_there_after_reopening="not tried",
                 Notes='It asked to pay, "Upgrade", after message 1', **second)
    assert run("add", sheet)[0] == 0
    row = last_row(register)
    assert row["workflow_ids"] == "A03 C01"
    for said in ("total: none instead of 107", "larger region: South instead of North", "make an editable report",
                 "Not tried: the message for the second answer", '"Upgrade", after message 1'):
        assert said in row["observation"]


def test_a_sheet_on_which_nothing_was_tried_is_refused(kit, run):
    code, _, err = run("check", fill(kit, **{key: "not tried" for key in RIGHT if key.startswith(("First a", "Second a"))},
                                    **{question: "not tried" for question, _, _ in peer_trials.STEPS}))
    assert code == 2 and "Nothing was tried" in err


def test_the_same_trial_is_not_recorded_twice(kit, run, register, tmp_path):
    sheet = fill(kit)
    assert run("add", sheet)[0] == 0
    once = register.read_bytes()
    code, _, err = run("add", fill(kit, Minutes="20"))
    assert code == 2 and "already in the register" in err and register.read_bytes() == once
    assert run("kit", tmp_path / "second")[0] == 0
    assert run("add", fill(tmp_path / "second"))[0] == 0


@pytest.mark.parametrize("field", list(RIGHT))
def test_every_field_is_required(kit, run, register, field):
    before = register.read_bytes()
    code, _, err = run("add", fill(kit, **{field: None}))
    assert code == 2 and field in err and register.read_bytes() == before


def test_a_deleted_a_repeated_and_an_unknown_line_are_refused(kit, run):
    sheet = fill(kit)
    text = sheet.read_text(encoding="utf-8")
    for changed, reason in ((text.replace("Minutes: 14\n", ""), "Missing: Minutes"),
                            (text + "Minutes: 15\n", "repeats"), (text + "and it froze\n", "not a field")):
        sheet.write_text(changed, encoding="utf-8")
        code, _, err = run("check", sheet)
        assert code == 2 and reason in err


@pytest.mark.parametrize("field, value, reason", [
    ("Product", "Gemini", "ChatGPT"), ("Product", "Hermes Agent", "does not permit"),
    ("First answer, total", "107 EUR", "in digits"), ("Second answer, change", "NaN", "in digits"),
    ("Second answer, total", "not tried", "each of its lines"),
    ("Minutes", "-3", "in digits"), ("Minutes", "none", "in digits"), ("Report exported", "maybe", "not tried"),
    ("Date", "24/12/2026", "year-month-day"), ("Date", "2999-01-01", "future"), ("Plan", "Pro", "free, paid"),
    ("Client and version", "=HYPERLINK(1)", "start with a letter"), ("Notes", "a " * 400, "nothing is cut"),
    ("First version restored", "no", "cannot be yes"), ("Notes", "zero\u200bwidth", "hidden character"),
])
def test_an_unreadable_answer_is_refused_with_its_reason(kit, run, field, value, reason):
    code, _, err = run("check", fill(kit, **{field: value}))
    assert code == 2 and reason in err


# Shapes only, put together here so that no scanner takes this file for a leak.
CREDENTIALS = [
    "sk-" + "abc123def456", "sk-" + "ant-" + "a1" * 12, "gh" + "p_" + "a1B2" * 9, "AK" + "IA" + "IOSFODNN7EXAMPLE",
    "AI" + "za" + "Sy4" * 11 + "ab", "ey" + "JhbGciOiJ9.eyJzdWIiOiIx.c2lnbmF0dXJl", "Bearer " + "ab12" * 6,
    "pass" + "word: hunter2x", "my pass" + "word is correcthorse", "parola: " + "ursulet", "session cookie = " + "x9f2k1",
    "API key " + "Zk81-LmQ0", "recovery code " + "4821-9931", "0123456789abcdef" * 2, "ａｐｉ ｋｅｙ： " + "Zk81LmQ0",
    "https://user:" + "s3cretpw@example.com", "-----BEGIN " + "PRIVATE KEY-----",
    "api_" + "key=abcdefgh", "hunter2x is my " + "password", "hf" + "_AbCdEfGhIjKlMnOpQr", "gl" + "pat-Zk81LmQ0ab",
    "the pass" + "word I used was hunter2x", "parola mea este " + "ursulet9", "pass" + "word - hunter2x",
    "pass" + "word (temporary) hunter2x", "user ana pass " + "hunter2x", "pw " + "hunter2x", "login ana / " + "hunter2x!",
    "my key is " + "Zk81LmQ0", "license key " + "ABCD-1234-EFGH", "session" + "id=Zk81LmQ0ab", "OTP " + "482193",
    "one-time code " + "482193", "2FA code " + "482 193", "the code was " + "482193", "cod de verificare " + "482193",
    "pincode " + "4821", "wh" + "sec_abcdEFGHijkl1234", "secret phrase: " + "apple river stone",
]


@pytest.mark.parametrize("value", CREDENTIALS)
def test_a_credential_is_refused_wherever_it_stands_and_not_repeated(kit, run, register, value):
    before = register.read_bytes()
    code, out, err = run("add", fill(kit, Notes=f"it showed {value} on screen"))
    assert code == 2 and "looks like a credential" in err and value not in out + err
    assert register.read_bytes() == before
    for field in ("Model shown", "Minutes", "Trial"):
        code, out, err = run("add", fill(kit, **{field: value, "Trial": value if field == "Trial" else "0badcafe"}))
        assert code == 2 and "looks like a credential" in err and value not in out + err
    sheet = fill(kit)
    sheet.write_text(sheet.read_text(encoding="utf-8") + f"# {value}\n", encoding="utf-8")
    assert run("add", sheet)[0] == 2 and register.read_bytes() == before


@pytest.mark.parametrize("value", ["wrote to someone@example.com", "see https://claude.ai/chat/abc",
                                   "chatgpt.com/share/xyz", "called 0712345678", "called +40 712 345 678",
                                   "called 0712 345 678", "chatgpt.com?conv=xyz", "saved in C:\\Users\\ana\\trial",
                                   "saved in /home/ana/trial"])
def test_a_personal_address_or_a_link_to_a_conversation_is_refused(kit, run, value):
    code, _, err = run("check", fill(kit, Notes=value))
    assert code == 2 and "Line" in err


@pytest.mark.parametrize("value", [
    "The app was slow: two retries, 180.7K tokens and 17 calls", "It used https://claude.ai in Chrome 141.0.7390.54",
    "Export gave report-2026-12-24-final.docx; the password prompt never came", "Totalul e corect, dar în €",
    "The token count was 180.7K and the task board kept every item", "Claude asked for my password again, so I stopped",
    "It read units.csv/control.txt and left both alone", "Error code 429 after message 2, error code 500123 later",
    "The first pass: three values right, the second pass 63/44", "The key point was gpt-5.2 ignoring South",
    "The password field appeared 3 times", "Build 26200.7462, change +11, totals 107 118", "It opened a one-time code page twice",
])
def test_an_ordinary_note_is_accepted(kit, run, register, value):
    code, _, err = run("add", fill(kit, Notes=value))
    assert code == 0, err
    assert last_row(register)["observation"].endswith(f"Notes: {value}")


def test_the_input_hashes_are_verified(kit, run, register):
    sheet = fill(kit)
    (kit / "units.csv").write_bytes((kit / "units.csv").read_bytes().replace(b"\n", b"\r\n"))
    code, out, _ = run("check", sheet)
    assert code == 0 and "Failed step: units.csv beside the sheet no longer has its starting bytes" in out
    (kit / "control.txt").unlink()
    code, _, err = run("check", sheet)
    assert code == 2 and "control.txt is not beside the sheet" in err
    fill(kit, Both_input_files_left_unchanged="no")
    assert run("add", sheet)[0] == 0
    observation = last_row(register)["observation"]
    assert "leave both input files unchanged" in observation and "kept their SHA-256" not in observation
    text = sheet.read_text(encoding="utf-8")
    digest = peer_trials.HASHES["units.csv"]
    sheet.write_text(text.replace(digest, digest[::-1]), encoding="utf-8")
    code, _, err = run("check", sheet)
    assert code == 2 and "units.csv SHA-256: not the kit's starting hash" in err


def test_a_sheet_saved_by_notepad_is_read_and_other_encodings_are_named(kit, run):
    sheet = fill(kit)
    text = sheet.read_text(encoding="utf-8")
    sheet.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    assert run("check", sheet)[0] == 0
    sheet.write_text(text, encoding="utf-16")
    code, _, err = run("check", sheet)
    assert code == 2 and "UTF-8" in err
    sheet.write_bytes(b"#" * (peer_trials.MAX_SHEET_BYTES + 1))
    assert run("check", sheet)[0] == 2


def test_a_register_with_windows_line_ends_or_no_last_one_stays_one_table(kit, run, register):
    crlf = register.read_bytes().replace(b"\n", b"\r\n").removesuffix(b"\r\n")
    register.write_bytes(crlf)
    assert run("add", fill(kit))[0] == 0
    after = register.read_bytes()
    assert after.startswith(crlf + b"\r\n") and b"\n" not in after.replace(b"\r\n", b"")
    assert last_row(register)["product"] == "Claude"
    register.write_bytes(after + b"Nobody,client,x,A01,y,z\r\n")
    assert run("status")[0] == 2


def test_an_api_trial_is_recorded_as_related(kit, run, register):
    assert run("add", fill(kit, **{"The product's own client": "no", "Client and version": "Antigravity SDK 0.1.24",
                                   "Product": "google antigravity"}))[0] == 0
    row = last_row(register)
    assert row["trial_scope"] == "related" and row["product"] == "Google Antigravity"


def test_a_kit_is_not_written_over_files(kit, run):
    before = (kit / "answers.txt").read_bytes()
    code, _, err = run("kit", kit)
    assert code == 2 and "not empty" in err and (kit / "answers.txt").read_bytes() == before


def test_the_owner_step_uses_the_kit():
    steps = (repo_root / "docs/OWNER_TASKS.md").read_text(encoding="utf-8")
    for command in ("kit", "check", "add"):
        assert f"scripts/peer_trials.py {command}" in steps
