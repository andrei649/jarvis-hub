"""Optional OCR is bounded and is reachable only through the extraction child."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest

from agents.core.workspace import extract
from tests.fixtures.workspace import samples
from tests.fixtures.workspace.doc_helpers import docs_client, upload
from tests.support.smtp_sink import SmtpSink
from tests.support.workspace_fixtures import (  # noqa: F401 (ws is a fixture)
    authed,
    db,
    login,
    make_app,
    seed_company,
    ws,
)
from tests.test_workspace_assistant_helpers import ask, ask_stream, new_conversation, parse_sse
from tests.test_workspace_reports_support import configure_smtp, run_now

_FAKE_ENGINE_PATCH = (
    "from tests.support.workspace_ocr_page import fake_engine; "
    "extract._ocr_engine = lambda: fake_engine; "
)


async def _assert_killed(pid: int) -> None:
    """The native descendant, which would sleep for 120 s, was killed.

    A killed process shows as running until the scheduler lets it die, and only its
    own parent can wait for that: on a busy computer it takes some milliseconds.
    """
    deadline = time.monotonic() + 2
    while True:
        status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                                capture_output=True, check=False).stdout.strip()
        if not status or status.startswith(b"Z"):
            return
        assert time.monotonic() < deadline, f"descendant {pid} is still alive: {status!r}"
        await asyncio.sleep(0.01)


def _owned_script(monkeypatch, script: str) -> None:
    from agents.core.workspace import extract_process

    monkeypatch.setattr(extract_process, "_owned_command",
                        lambda: [sys.executable, "-c", script])


def _capture_owned(monkeypatch, script: str) -> tuple[dict, object, object]:
    from agents.core.workspace import extract_process

    command = extract_process._owned_command
    spawn = extract_process._spawn_owned
    captured = {}
    _owned_script(monkeypatch, script)

    def capture(kind, seconds, env):
        captured["scratch"] = env["TMPDIR"]
        process = spawn(kind, seconds, env)
        captured["process"] = process
        return process

    monkeypatch.setattr(extract_process, "_spawn_owned", capture)
    return captured, command, spawn


@pytest.mark.asyncio
async def test_missing_owned_pipe_raises_explicit_runtime_error():
    from agents.core.workspace import extract_process

    with pytest.raises(OSError, match='owned extraction input pipe unavailable'):
        await extract_process._send_owned_input(SimpleNamespace(stdin=None), b'data')
    with pytest.raises(OSError, match='owned extraction output pipe unavailable'):
        await extract_process._read_owned_line(SimpleNamespace(stdout=None), bytearray())


@pytest.mark.skipif(os.name == 'nt', reason='POSIX ps sampler')
def test_ps_sampler_uses_fixed_absolute_executable_and_argv(monkeypatch):
    from agents.core.workspace import extract_process

    seen = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout='')

    monkeypatch.setattr(extract_process.subprocess, 'run', fake_run)
    assert extract_process._session_members(1) == []
    assert len(seen) == 1
    argv, kwargs = seen[0]
    assert argv[0] in {'/bin/ps', '/usr/bin/ps'} and os.path.isabs(argv[0])
    assert argv[1:] == ['-A', '-o', 'pid=,rss=']
    assert kwargs['timeout'] == 1 and kwargs.get('shell', False) is False


@pytest.mark.skipif(os.name == 'nt', reason='POSIX owned OCR launch')
def test_owned_child_launch_is_fixed_argv_without_shell(monkeypatch):
    from agents.core.workspace import extract_process

    seen = []
    process = object()

    def fake_popen(argv, **kwargs):
        seen.append((argv, kwargs))
        return process

    monkeypatch.setattr(extract_process.subprocess, 'Popen', fake_popen)
    env = {'TEST_ONLY': 'value', 'OPENBLAS_NUM_THREADS': '16'}
    assert extract_process._spawn_owned('pdf', 1.5, env) is process
    argv, kwargs = seen[0]
    assert argv == [*extract_process._owned_command(), 'pdf', '1.5', '--owned-ocr']
    assert os.path.isabs(argv[0])
    assert kwargs['cwd'] == extract_process._REPO
    assert kwargs['env'] == {**env, 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1',
                             'OMP_THREAD_LIMIT': '1'}
    assert env['OPENBLAS_NUM_THREADS'] == '16'
    assert kwargs['start_new_session'] is True and kwargs['close_fds'] is True
    assert kwargs['shell'] is False
    assert kwargs['stdin'] is subprocess.PIPE and kwargs['stdout'] is subprocess.PIPE
    assert kwargs['stderr'] is subprocess.DEVNULL


@pytest.fixture(autouse=True)
def opt_in(monkeypatch):
    monkeypatch.setenv("NERVA_WORKSPACE_KILLABLE_EXTRACTION", "1")
    monkeypatch.setenv("NERVA_WORKSPACE_OCR", "1")


def test_sync_entry_does_not_invoke_native_engine(monkeypatch):
    def forbidden():
        pytest.fail("synchronous extraction reached the native OCR engine")

    monkeypatch.setattr(extract, "_ocr_engine", forbidden, raising=False)
    with pytest.raises(extract.ExtractionError) as caught:
        extract.extract_bytes(samples.build_blank_pdf(1), "pdf")
    assert caught.value.code == "no_text"


def test_windows_native_ocr_fails_closed_without_job_containment(monkeypatch):
    monkeypatch.setattr(extract.sys, "platform", "win32")
    monkeypatch.setattr(extract, "_ocr_engine", lambda: pytest.fail("engine invoked"))
    assert extract._ocr_pdf(b"ignored", 1, extract._Guard(1, 100)) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned OCR deadline probe")
@pytest.mark.parametrize(("deadline_json", "expected_code"), [
    ("1e100", "timeout"), ("NaN", "invalid_file"),
    ("Infinity", "invalid_file"), ('"bad"', "invalid_file"),
])
async def test_posix_parent_page_bound_rejects_delayed_or_nonfinite_child_frame(
        monkeypatch, deadline_json, expected_code):
    from agents.core.workspace import extract_process

    monkeypatch.setattr(extract, "OCR_PAGE_TIMEOUT_SECONDS", 0.03)
    # A fixed shell builtin avoids an extra interpreter startup inside this
    # 0.3 s probe. The owned subprocess and its session/group cleanup remain
    # real, including the blocked page worker.
    script = (
        "printf '%s\\n' "
        f"'{{\"event\":\"page_start\",\"page\":1,\"page_count\":1,\"deadline\":{deadline_json}}}'; "
        "exec /bin/sleep 1"
    )
    monkeypatch.setattr(extract_process, "_owned_command", lambda: ["/bin/sh", "-c", script])

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_owned_ocr(b'pdf', 'pdf', timeout=0.3)
    assert caught.value.code == expected_code
    if expected_code == "timeout":
        assert "OCR page deadline" in str(caught.value)


@pytest.mark.parametrize("flag", ["NERVA_WORKSPACE_OCR", "NERVA_WORKSPACE_KILLABLE_EXTRACTION"])
async def test_ocr_needs_both_flags(monkeypatch, flag):
    monkeypatch.delenv(flag)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(samples.build_blank_pdf(1), "pdf")
    assert caught.value.code == "no_text"


async def test_enabled_child_without_engine_keeps_no_text(monkeypatch):
    script = (
        "from agents.core.workspace import extract; "
        "extract._ocr_engine = lambda: None; "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(samples.build_blank_pdf(1), "pdf")
    assert caught.value.code == "no_text"


async def test_real_child_reports_ocr_marker_and_page_text(monkeypatch):
    script = (
        "import sys; from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    result = await extract.extract_document(samples.build_blank_pdf(2), "pdf")
    assert [(s.page, s.text) for s in result.segments] == [
        (1, "Scannedword page 1"), (2, "Scannedword page 2")]
    assert "ocr" in result.limits
    assert "wall_time" in result.limits


async def test_text_layer_never_calls_ocr_engine(monkeypatch):
    script = (
        "from agents.core.workspace import extract; "
        "extract._ocr_engine = lambda: (_ for _ in ()).throw(AssertionError('OCR called')); "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    result = await extract.extract_document(samples.build_pdf(), "pdf")
    assert result.char_count > 0
    assert "ocr" not in result.limits


async def test_failed_second_ocr_page_fails_whole_document(monkeypatch):
    script = (
        "import sys; from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    monkeypatch.setenv("NERVA_TEST_OCR_MODE", "fail_second")
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(samples.build_blank_pdf(2), "pdf")
    assert caught.value.code == "invalid_file"
    assert caught.value.page_count == 2


async def test_native_c_page_timeout_fails_whole_child_and_frees_slot(monkeypatch):
    from agents.core.workspace import extract_process

    real_owned_command = extract_process._owned_command
    script = (
        "import sys; from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "extract.OCR_PAGE_TIMEOUT_SECONDS = 0.02; "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    monkeypatch.setenv("NERVA_TEST_OCR_MODE", "c_stall")
    started = time.monotonic()
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(samples.build_blank_pdf(2), "pdf", timeout=3)
    assert caught.value.code == "timeout" and caught.value.page_count == 2
    assert time.monotonic() - started < (3.0 if os.name == "nt" else 1.5)
    monkeypatch.setattr(extract_process, "_owned_command", real_owned_command)
    monkeypatch.delenv("NERVA_TEST_OCR_MODE")
    assert (await extract.extract_document(samples.build_docx(), "docx")).char_count > 0


@pytest.mark.skipif(os.name == "nt", reason="native OCR is disabled on Windows")
def test_ocr_page_cap_and_text_budget(monkeypatch):
    monkeypatch.setattr(extract, "_ocr_engine", lambda: lambda *_: "More than ten chars")

    def progress(*_):
        return None
    with pytest.raises(extract.ExtractionError) as caught:
        extract._ocr_pdf(b"ignored", extract.MAX_OCR_PAGES + 1,
                         extract._Guard(1, 100), progress=progress)
    assert caught.value.code == "too_many_pages"
    with pytest.raises(extract.ExtractionError) as caught:
        extract._ocr_pdf(b"ignored", 1, extract._Guard(1, 10), progress=progress)
    assert caught.value.code == "too_much_text"


@pytest.mark.skipif(os.name == "nt", reason="native OCR is disabled on Windows")
def test_ocr_page_budget_includes_engine_work(monkeypatch):
    def slow(*_):
        time.sleep(0.03)
        return "Page text"

    monkeypatch.setattr(extract, "_ocr_engine", lambda: slow)
    with pytest.raises(extract.ExtractionError) as caught:
        extract._ocr_pdf(b"ignored", 1, extract._Guard(0.01, 100),
                         progress=lambda *_: None)
    assert caught.value.code == "timeout"


def test_tesseract_column_retry_requires_matching_rows_and_preserves_the_page(monkeypatch):
    original = "Office order\nOrder\nPaper\nPen\nUnits\nPrice\n2.35\n\n19.90\nTotal\n28.20\n59.70"
    recovered = "Office order\nOrder Units Price Total\nPaper 12 2.35 28.20\nPen 3 19.90 59.70"
    calls = []

    def recognize(image, **kwargs):
        calls.append(kwargs)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(extract, "time", SimpleNamespace(monotonic=lambda: 12.0))
    retry = extract._retry_ocr_columns
    answer = recovered
    assert retry(original, recognize, object(), "ron", 20.0) == recovered
    assert len(calls) == 1 and calls[0]["config"] == "--psm 4"
    assert calls[0]["lang"] == "ron" and 0 < calls[0]["timeout"] < 8
    missing_column = original.replace("Units\n", "")
    assert retry(missing_column, recognize, object(), "ron", 20.0) == recovered
    answer = recovered.replace("Office order", "Office order extra")
    assert retry(missing_column, recognize, object(), "ron", 20.0) == missing_column
    for invalid in (recovered.replace("28.20", "28.21"), recovered.replace("Order ", ""),
                   recovered.replace("Office order", "order Office"),
                   recovered.replace("Paper", "temp").replace("Pen", "Paper").replace("temp", "Pen"),
                   recovered.replace("28.20", "temp").replace("59.70", "28.20").replace("temp", "59.70"),
                   recovered + "\nUnexpected", RuntimeError("optional pass timed out")):
        answer = invalid
        assert retry(original, recognize, object(), "ron", 20.0) == original

    colors = "Item\nA\nB\nColor\nBlue\nRed\nQty\n1\n2\nTotal\n10\n20"
    answer = "Item Color Total Qty\nA Blue 1 10\nB Red 2 20"
    assert retry(colors, recognize, object(), "ron", 20.0) == colors
    answer = "Item Color Qty Total\nA Red 1 10\nB Blue 2 20"
    assert retry(colors, recognize, object(), "ron", 20.0) == colors
    answer = "Item Color Qty Total\nA Blue 1 10\nB Red 2 20"
    assert retry(colors, recognize, object(), "ron", 20.0) == answer

    calls.clear()
    assert retry(original, recognize, object(), "ron", 12.0) == original
    for ordinary in ("Two columns of prose", "Price\n1\n2", recovered):
        assert retry(ordinary, recognize, object(), "ron", 20.0) == ordinary
    assert not calls


def test_wrapped_invoice_can_recover_a_confirmed_quantity_column():
    # Default segmentation read one quantity and put both descriptions in a separate column.
    original = [
        ("Code", 0, 0), ("A", 0, 60), ("B", 0, 170),
        ("Item", 100, 0), ("Paper", 100, 60), ("recycled", 100, 90),
        ("Clips", 100, 170), ("black", 100, 200), ("12", 260, 60),
        ("Price", 350, 0), ("2.00", 350, 60), ("3.00", 350, 170), ("Total", 350, 270),
        ("Amount", 450, 0), ("24.00", 450, 60), ("9.00", 450, 170), ("33.00", 450, 270),
    ]
    text = "\n".join(word for word, _, _ in original)

    def read(header, confirmation, candidate="3"):
        def boxes(image, *, config, **kwargs):
            words = original
            if config:
                qty = confirmation if config == "--psm 6" else candidate
                words = sorted(original + [(header, 260, 0), (qty, 260, 170)], key=lambda w: (w[2], w[1]))
            return "\n".join(f"5\t1\t1\t1\t{y}\t1\t{x}\t{y}\t50\t16\t95\t{s}" for s, x, y in words)
        return extract._retry_ocr_columns(text, None, object(), "eng", time.monotonic() + 10, boxes)

    assert read("Qty", "3") == ("Code Item Qty Price Amount\nA Paper recycled 12 2.00 24.00\n"
                                "B Clips black 3 3.00 9.00\nTotal 33.00")
    assert read("Qty", "8") == text
    assert read("Qty", "8", "8") == text  # Two reads agree but contradict the printed price and amount.
    assert read("Unrelated", "3") == text


@pytest.mark.parametrize("separator", [".", ","])
def test_discounted_return_recovers_only_confirmed_signed_quantities(separator):
    # The default reading loses both quantities. A minus splits the last numeric column.
    words = [
        ("Description", 0, 0), ("Paper", 0, 60), ("Return", 0, 120), ("Qty", 180, 0),
        ("Price", 280, 0), ("12.50", 280, 60), ("7.00", 280, 120),
        ("Discount", 400, 0), ("2.00", 400, 60), ("0.00", 400, 120),
        ("Total", 400, 220), ("Amount", 520, 0), ("48.00", 520, 60),
        ("-7.00", 520, 120), ("41.00", 520, 220),
    ]
    text = "\n".join(s for s, _, _ in words).replace(".", separator)

    def read(first="-1", second="-1", count="4"):
        def boxes(image, *, config, **_):
            cells = words
            if config:
                qty = first if config == "--psm 4" else second
                cells = sorted([*words, (count, 180, 60), (qty, 180, 120)], key=lambda w: (w[2], w[1]))
            return "\n".join(f"5\t1\t1\t1\t{y}\t1\t{x}\t{y}\t60\t16\t95\t{s.replace('.', separator)}"
                             for s, x, y in cells)
        return extract._retry_ocr_columns(text, None, object(), "eng", time.monotonic() + 10, boxes)

    assert read() == ("Description Qty Price Discount Amount\nPaper 4 12.50 2.00 48.00\n"
                      "Return -1 7.00 0.00 -7.00\nTotal 41.00").replace(".", separator)
    assert read("-1", "1") == text
    assert read("1", "1") == text
    assert read(count="5") == text


def test_tesseract_invoice_keeps_verified_rows_blanks_and_footer(monkeypatch):
    # The first reading lost quantities and detached the totals, including the footer.
    original = "Shop\nItem Color\nBlue pen Red\nPad\nQty\nPrice\n1,25\n2,50\nSum\nAmount\n2,50\n7,50\n10,00"
    words = [
        ("Shop", 0, 0), ("Item", 0, 40), ("Color", 120, 40), ("Blue", 0, 80),
        ("pen", 35, 80), ("Red", 120, 80), ("Pad", 0, 120), ("Qty", 220, 40),
        ("Price", 320, 40), ("1,25", 320, 80), ("2,50", 320, 120), ("Sum", 320, 180),
        ("Amount", 420, 40), ("2,50", 420, 80), ("7,50", 420, 120), ("10,00", 420, 180),
    ]
    complete = words + [("2", 220, 80), ("3", 220, 120)]
    calls = []

    def data(image, *, config, lang, timeout):
        assert lang == "ron" and 0 < timeout < 8
        calls.append(config)
        if isinstance(candidate, Exception):
            raise candidate
        retry = candidate
        if config == "--psm 6" and ("Blue", 120, 120) in candidate:
            retry = complete
        source = sorted(retry, key=lambda w: (w[2], w[1])) if config else words
        return "\n".join(f"5\t1\t1\t1\t{y}\t1\t{x}\t{y}\t30\t16\t95\t{s}"
                         for s, x, y in source)

    monkeypatch.setattr(extract, "time", SimpleNamespace(monotonic=lambda: 12.0))

    def read(text=original, deadline=20.0):
        return extract._retry_ocr_columns(text, None, object(), "ron", deadline, data)

    candidate = complete
    assert read() == (
        "Shop\n| Item | Color | Qty | Price | Amount |\n"
        "| Blue pen | Red | 2 | 1,25 | 2,50 |\n| Pad | | 3 | 2,50 | 7,50 |\nSum 10,00"
    )
    assert calls == ["", "--psm 4", "--psm 6"]
    assert read(original.replace("Shop", "Shop notes")) == original.replace("Shop", "Shop notes")
    for invalid in (
        complete[1:], complete + [("extra", 120, 0)], complete + [("0", 355, 80)],
        complete + [("Blue", 120, 120)],
        [(("125" if s == "1,25" else s), x, y) for s, x, y in complete],
        [(s, x, 200 - y if x == 420 and y in (80, 120) else y) for s, x, y in complete],
        [(s, 165 if s == "Red" else x, y) for s, x, y in complete],
        RuntimeError("optional pass timed out"), ValueError("malformed boxes"),
    ):
        candidate = invalid
        assert read() == original
    # Romanian cedilla and comma-below spellings can name the same word. Keep the first reading.
    words[6] = ("Șervețele", 0, 120)
    complete[6] = ("Şerveţele", 0, 120)
    candidate = complete
    romanian = original.replace("Pad", "Șervețele")
    assert "| Șervețele | | 3 | 2,50 | 7,50 |" in read(romanian)
    calls.clear()
    assert read(deadline=12.0) == original
    assert not calls
    # Stop before a further pass when the first layout consumes the spare page budget.
    monkeypatch.setattr(extract, "time", SimpleNamespace(monotonic=lambda: 19.99 if calls else 12.0))
    assert read(romanian) == romanian
    assert calls == [""]


def test_ocr_render_consumes_engine_budget_without_rounding(monkeypatch):
    calls = []

    class FakePage:
        def render(self, *, scale):
            assert scale == extract.OCR_RENDER_SCALE
            time.sleep(0.02)
            return SimpleNamespace(to_pil=lambda: object())

    class FakeDocument:
        def __init__(self, data):
            assert data == b"pdf"

        def __getitem__(self, index):
            assert index == 0
            return FakePage()

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "pypdfium2", SimpleNamespace(PdfDocument=FakeDocument))
    monkeypatch.setitem(sys.modules, "pytesseract", SimpleNamespace(
        image_to_string=lambda *a, **kw: calls.append(kw["timeout"])))
    monkeypatch.setattr(extract.shutil, "which", lambda command: "/bin/true")
    reader = extract._ocr_engine()
    assert reader is not None
    with pytest.raises(TimeoutError):
        reader(b"pdf", 0, 0.01)
    assert calls == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX per-page timer")
def test_ocr_render_is_interrupted_at_page_deadline(monkeypatch):
    class SlowPage:
        def render(self, *, scale):
            time.sleep(0.2)
            return SimpleNamespace(to_pil=lambda: object())

    class FakeDocument:
        def __init__(self, data):
            pass

        def __getitem__(self, index):
            return SlowPage()

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "pypdfium2", SimpleNamespace(PdfDocument=FakeDocument))
    monkeypatch.setitem(sys.modules, "pytesseract", SimpleNamespace(
        image_to_string=lambda *a, **kw: pytest.fail("engine invoked")))
    monkeypatch.setattr(extract.shutil, "which", lambda command: "/bin/true")
    reader = extract._ocr_engine()
    assert reader is not None
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        reader(b"pdf", 0, 0.02)
    assert time.monotonic() - started < 0.1


@pytest.mark.skipif(os.name == "nt", reason="native OCR is disabled on Windows")
def test_ocr_memory_error_and_incomplete_page_are_failures(monkeypatch):
    def memory(*_):
        raise MemoryError("resource ceiling")

    monkeypatch.setattr(extract, "_ocr_engine", lambda: memory)
    with pytest.raises(MemoryError):
        extract._ocr_pdf(b"ignored", 1, extract._Guard(1, 100),
                         progress=lambda *_: None)
    monkeypatch.setattr(extract, "_ocr_engine", lambda: lambda _, index, __:
                        "" if index == 0 else "Second page text")
    with pytest.raises(extract.ExtractionError) as caught:
        extract._ocr_pdf(b"ignored", 2, extract._Guard(1, 100),
                         progress=lambda *_: None)
    assert caught.value.code == "no_text"
    assert caught.value.page_count == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner group proof")
async def test_document_handle_is_drained_when_both_enumerators_fail(monkeypatch):
    from agents.core.workspace import extract_process

    real_members = extract_process._session_members
    real_kernel = extract_process._kernel_session_members
    captured, command, spawn = _capture_owned(monkeypatch, "import time; time.sleep(120)")

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    monkeypatch.setattr(extract_process, "_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_kernel_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(b"x", "pdf", timeout=0.2)
    assert caught.value.code == "timeout"
    assert captured["process"].returncode is not None
    assert not os.path.exists(captured["scratch"])
    monkeypatch.setattr(extract_process, "_owned_command", command)
    monkeypatch.setattr(extract_process, "_spawn_owned", spawn)
    monkeypatch.setattr(extract_process, "_session_members", real_members)
    monkeypatch.setattr(extract_process, "_kernel_session_members", real_kernel)
    assert (await extract.extract_document(samples.build_docx(), "docx")).char_count > 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner group proof")
@pytest.mark.parametrize("ending", ["cancel", "deadline", "leader_exit"])
async def test_owned_cleanup_survives_dual_enumerator_failure(
        monkeypatch, tmp_path, ending):
    from agents.core.workspace import extract_process

    real_members = extract_process._session_members
    real_kernel = extract_process._kernel_session_members
    pid_file = tmp_path / "native.pid"
    script = (
        "from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        ("extract.OCR_PAGE_TIMEOUT_SECONDS = 0.8; " if ending == "deadline" else "") +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    captured, command, spawn = _capture_owned(monkeypatch, script)

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    mode = "early_exit_descendant" if ending == "leader_exit" else "sleep_descendant"
    monkeypatch.setenv("NERVA_TEST_OCR_MODE", mode)
    monkeypatch.setenv("NERVA_TEST_OCR_PID_FILE", str(pid_file))
    monkeypatch.setattr(extract_process, "_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_kernel_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    task = asyncio.create_task(extract.extract_document(samples.build_blank_pdf(1), "pdf", timeout=20))
    try:
        ready_deadline = asyncio.get_running_loop().time() + 15
        while not pid_file.exists() and not task.done() and asyncio.get_running_loop().time() < ready_deadline:
            await asyncio.sleep(0.01)
        assert pid_file.exists(), "the native descendant must start before its cleanup is tested"
        if ending == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(extract.ExtractionError) as caught:
                await task
            assert caught.value.code == ("timeout" if ending == "deadline" else "invalid_file")
        assert not os.path.exists(captured["scratch"])
        assert captured["process"].returncode is not None
        grandchild = int(pid_file.read_text())
        await _assert_killed(grandchild)
        monkeypatch.setattr(extract_process, "_owned_command", command)
        monkeypatch.setattr(extract_process, "_spawn_owned", spawn)
        monkeypatch.setattr(extract_process, "_session_members", real_members)
        monkeypatch.setattr(extract_process, "_kernel_session_members", real_kernel)
        monkeypatch.delenv("NERVA_TEST_OCR_MODE")
        assert (await extract.extract_document(samples.build_docx(), "docx")).char_count > 0
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, extract.ExtractionError):
                await task
        if pid_file.exists():
            with suppress(ProcessLookupError):
                child = int(pid_file.read_text())
                if os.getsid(child) != os.getsid(0):
                    os.killpg(os.getpgid(child), signal.SIGKILL)


@pytest.mark.skipif(os.name == "nt", reason="native OCR is disabled on Windows")
@pytest.mark.parametrize("mode", ["hang_descendant", "early_exit_descendant"])
async def test_ocr_owned_group_survives_dual_enumerator_failure_until_kill(
        monkeypatch, tmp_path, mode):
    from agents.core.workspace import extract_process

    real_spawn = extract_process._spawn_owned
    pid_file = tmp_path / "native.pid"
    scratch = None
    script = (
        "import sys; from agents.core.workspace import extract; "
        "from tests.support.workspace_ocr_page import fake_engine; "
        "extract._ocr_engine = lambda: fake_engine; "
        f"extract.OCR_PAGE_TIMEOUT_SECONDS = {0.5 if mode == 'early_exit_descendant' else 0.1}; "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )

    def spawn(kind, seconds, env):
        nonlocal scratch
        scratch = env["TMPDIR"]
        return real_spawn(kind, seconds, env)

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    monkeypatch.setenv("NERVA_TEST_OCR_MODE", mode)
    monkeypatch.setenv("NERVA_TEST_OCR_PID_FILE", str(pid_file))
    monkeypatch.setattr(extract_process, "_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_kernel_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    monkeypatch.setattr(extract_process, "_owned_command", lambda: [sys.executable, "-c", script])
    monkeypatch.setattr(extract_process, "_spawn_owned", spawn)
    try:
        with pytest.raises(extract.ExtractionError) as caught:
            await extract.extract_document(samples.build_blank_pdf(1), "pdf", timeout=2)
        assert caught.value.code == ("timeout" if mode == "hang_descendant" else "invalid_file")
        assert scratch is not None and not os.path.exists(scratch)
        child = int(pid_file.read_text())
        await _assert_killed(child)
    finally:
        if pid_file.exists():
            with suppress(ProcessLookupError):
                child = int(pid_file.read_text())
                if os.getsid(child) != os.getsid(0):
                    os.killpg(os.getpgid(child), signal.SIGKILL)


@pytest.mark.skipif(os.name == "nt", reason="native OCR is disabled on Windows")
@pytest.mark.parametrize("mode", ["normal_descendant", "error_descendant",
                                    "early_exit_descendant", "sleep_descendant"])
async def test_owned_ocr_reaps_native_descendants_without_enumeration(
        monkeypatch, tmp_path, mode):
    from agents.core.workspace import extract_process

    pid_file = tmp_path / "native.pid"
    script = (
        "from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "extract.OCR_PAGE_TIMEOUT_SECONDS = 0.3; "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    captured, _, _ = _capture_owned(monkeypatch, script)

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    monkeypatch.setenv("NERVA_TEST_OCR_MODE", mode)
    monkeypatch.setenv("NERVA_TEST_OCR_PID_FILE", str(pid_file))
    monkeypatch.setattr(extract_process, "_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_kernel_session_members", lambda sid: None)
    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    try:
        if mode == "normal_descendant":
            result = await extract.extract_document(samples.build_blank_pdf(1), "pdf", timeout=2)
            assert result.segments[0].text == "Scannedword page 1"
            assert "ocr" in result.limits
        else:
            with pytest.raises(extract.ExtractionError) as caught:
                await extract.extract_document(samples.build_blank_pdf(1), "pdf", timeout=2)
            assert caught.value.code == ("timeout" if mode == "sleep_descendant"
                                         else "invalid_file")
        assert not os.path.exists(captured["scratch"])
        child = int(pid_file.read_text())
        await _assert_killed(child)
    finally:
        if pid_file.exists():
            with suppress(ProcessLookupError):
                child = int(pid_file.read_text())
                if os.getsid(child) != os.getsid(0):
                    os.killpg(os.getpgid(child), signal.SIGKILL)


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned memory refusal proof")
async def test_memory_sampler_failure_kills_owned_native_descendant(monkeypatch, tmp_path):
    from agents.core.workspace import extract_process

    pid_file = tmp_path / "native.pid"
    script = (
        "from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    captured, _, _ = _capture_owned(monkeypatch, script)
    real_members = extract_process._session_members
    unavailable = threading.Event()

    def members(sid):
        return None if unavailable.is_set() else real_members(sid)

    monkeypatch.setattr(extract_process, "_session_members", members)
    monkeypatch.setattr(extract_process, "_kernel_session_members", lambda sid: None)
    monkeypatch.setenv("NERVA_TEST_OCR_MODE", "sleep_descendant")
    monkeypatch.setenv("NERVA_TEST_OCR_PID_FILE", str(pid_file))
    task = asyncio.create_task(extract.extract_document(samples.build_blank_pdf(1),
                                                        "pdf", timeout=3))
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text().strip().isdigit():
            break
        await asyncio.sleep(0.01)
    assert pid_file.exists()
    unavailable.set()
    with pytest.raises(extract.ExtractionError) as caught:
        await task
    assert caught.value.code == "invalid_file"
    assert not os.path.exists(captured["scratch"])
    child = int(pid_file.read_text())
    await _assert_killed(child)


@pytest.mark.skipif(os.name == "nt", reason="POSIX group identity proof")
async def test_group_is_signaled_while_original_leader_pid_is_reserved(monkeypatch, tmp_path):
    from agents.core.workspace import extract_process

    pid_file = tmp_path / "native.pid"
    script = (
        "from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    real_spawn = extract_process._spawn_owned
    real_killpg = os.killpg
    events = []
    captured = {}

    def spawn(kind, seconds, env):
        process = real_spawn(kind, seconds, env)
        captured["process"] = process
        captured["scratch"] = env["TMPDIR"]
        real_wait = process.wait

        def wait(*args, **kwargs):
            assert events == [("kill", process.pid)]
            events.append(("wait", process.pid))
            return real_wait(*args, **kwargs)

        process.wait = wait
        return process

    def killpg(pgid, sig):
        process = captured["process"]
        assert pgid == process.pid and sig == signal.SIGKILL
        assert process.returncode is None  # Popen has not waited or polled
        assert os.kill(process.pid, 0) is None  # the original PID is still reserved
        native = int(pid_file.read_text())
        assert os.getsid(native) == process.pid
        assert os.getpgid(native) == process.pid
        events.append(("kill", pgid))
        return real_killpg(pgid, sig)

    async def idle_watch(sid, stop, fault, signaled):
        await stop.wait()

    monkeypatch.setenv("NERVA_TEST_OCR_MODE", "early_exit_descendant")
    monkeypatch.setenv("NERVA_TEST_OCR_PID_FILE", str(pid_file))
    monkeypatch.setattr(extract_process, "_spawn_owned", spawn)
    monkeypatch.setattr(extract_process, "_watch_owned_memory", idle_watch)
    monkeypatch.setattr(extract_process.os, "killpg", killpg)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(samples.build_blank_pdf(1), "pdf", timeout=3)
    assert caught.value.code == "invalid_file"
    assert events == [("kill", captured["process"].pid),
                      ("wait", captured["process"].pid)]
    assert not os.path.exists(captured["scratch"])
    native = int(pid_file.read_text())
    await _assert_killed(native)


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned launch proof")
async def test_cancellation_during_owned_launch_reaps_before_slot_release(monkeypatch):
    from agents.core.workspace import extract_process

    started = threading.Event()
    release = threading.Event()
    real_spawn = extract_process._spawn_owned
    captured = {}
    _owned_script(monkeypatch, "import time; time.sleep(120)")

    def delayed(kind, seconds, env):
        captured["scratch"] = env["TMPDIR"]
        started.set()
        assert release.wait(2)
        child = real_spawn(kind, seconds, env)
        captured["process"] = child
        return child

    monkeypatch.setattr(extract_process, "_spawn_owned", delayed)
    task = asyncio.create_task(extract.extract_document(b"x", "pdf", timeout=3))
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert captured["process"].returncode is not None
    assert not os.path.exists(captured["scratch"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned queue proof")
async def test_owned_ocr_queue_deadline_counts_before_launch(monkeypatch):
    from agents.core.workspace import extract_process

    def forbidden_command():
        pytest.fail("queued OCR started after its deadline")

    monkeypatch.setattr(extract_process, "_owned_command", forbidden_command)
    assert extract_process._SLOTS.acquire(blocking=False)
    assert extract_process._SLOTS.acquire(blocking=False)
    try:
        with pytest.raises(extract.ExtractionError) as caught:
            await extract.extract_document(b"x", "pdf", timeout=0.03)
        assert caught.value.code == "timeout"
    finally:
        extract_process._SLOTS.release()
        extract_process._SLOTS.release()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sampled-RSS fallback")
async def test_mac_memory_watchdog_refuses_over_budget_child(monkeypatch):
    from agents.core.workspace import extract_process

    monkeypatch.setattr(extract_process, "MEMORY_LIMIT_BYTES", 1)
    _owned_script(monkeypatch, "import time; time.sleep(120)")
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(b"x", "pdf", timeout=3)
    assert caught.value.code == "too_much_text"


@pytest.mark.skipif(os.name == "nt", reason="POSIX descendant proof")
async def test_orphaned_native_child_is_reaped_after_worker_exits(monkeypatch, tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess,sys; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'],"
        "stdout=sys.stdout,stderr=sys.stderr); "
        f"open({str(pid_file)!r},'w').write(str(child.pid))"
    )
    _capture_owned(monkeypatch, script)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(b"x", "pdf", timeout=0.5)
    assert caught.value.code == "timeout"
    grandchild = int(pid_file.read_text())
    await _assert_killed(grandchild)


@pytest.mark.skipif(os.name == "nt", reason="POSIX descendant proof")
async def test_early_worker_failure_reaps_native_descendant_and_scratch(monkeypatch, tmp_path):
    from agents.core.workspace import extract_process

    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess,sys; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'],"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
        f"open({str(pid_file)!r},'w').write(str(child.pid)); "
        "sys.exit(7)"
    )
    captured, command, spawn = _capture_owned(monkeypatch, script)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract.extract_document(b"x", "pdf", timeout=3)
    assert caught.value.code == "invalid_file"
    assert not os.path.exists(captured["scratch"])
    grandchild = int(pid_file.read_text())
    await _assert_killed(grandchild)
    monkeypatch.setattr(extract_process, "_owned_command", command)
    monkeypatch.setattr(extract_process, "_spawn_owned", spawn)
    assert (await extract.extract_document(samples.build_docx(), "docx")).char_count > 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX descendant proof")
async def test_cancellation_reaps_native_descendant(monkeypatch, tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess,sys,time; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'],"
        "stdout=sys.stdout,stderr=sys.stderr); "
        f"open({str(pid_file)!r},'w').write(str(child.pid)); "
        "time.sleep(120)"
    )
    captured, _, _ = _capture_owned(monkeypatch, script)
    task = asyncio.create_task(extract.extract_document(b"x" * (2 * 1024 * 1024),
                                                        "pdf", timeout=5))
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip().isdigit():
            break
        await asyncio.sleep(0.01)
    assert pid_file.exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not os.path.exists(captured["scratch"])
    grandchild = int(pid_file.read_text())
    await _assert_killed(grandchild)


@pytest.mark.skipif(os.name == "nt", reason="POSIX session accounting proof")
def test_session_memory_enumeration_includes_separate_page_group():
    from agents.core.workspace import extract_process

    page = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],
                            process_group=0)
    try:
        members = extract_process._session_members(os.getsid(0))
        assert members is not None
        assert any(pid == page.pid and pgid == page.pid and rss > 0
                   for pid, pgid, rss in members)
    finally:
        page.kill()
        page.wait()


async def test_session_memory_watchdog_sums_document_and_page_groups(monkeypatch):
    from agents.core.workspace import extract_process

    killed = []
    monkeypatch.setattr(extract_process, "MEMORY_LIMIT_BYTES", 10)
    monkeypatch.setattr(extract_process, "_session_members",
                        lambda sid: [(101, 101, 6), (202, 202, 6)])
    monkeypatch.setattr(extract_process, "_kill_session_groups", killed.append)
    fault = []
    await extract_process._watch_memory(101, asyncio.Event(), fault)
    assert fault == ["too_much_text"]
    assert killed == [101]


def test_scanned_pdf_upload_retrieval_original_and_reindex(ws, monkeypatch):
    from agents.core.workspace import documents, retrieval

    script = (
        "import sys; from agents.core.workspace import extract; "
        + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    conn = db()
    company = seed_company(conn)
    client = docs_client()
    try:
        csrf = login(client, company.member_a.email)
        original = samples.build_blank_pdf(2)
        doc = upload(client, csrf, company.dept_a, "scan.pdf", original).json()
        assert doc["status"] == "ready" and doc["page_count"] == 2
        assert documents.file_path(doc["id"]).read_bytes() == original
        assert client.get(f"/api/workspace/documents/{doc['id']}/file").content == original
        hits = retrieval.search(conn, department_ids=[company.dept_a],
                                include_company=False, query="Scannedword")
        assert hits and hits[0].page == 1
        indexed = " ".join(row[0] for row in conn.execute(
            "SELECT text FROM chunks WHERE document_id = ?", (doc["id"],)))
        assert "page 1" in indexed and "page 2" in indexed
        with conn:
            conn.execute("UPDATE chunks SET text = 'stale' WHERE document_id = ?", (doc["id"],))
        updated = client.post(f"/api/workspace/documents/{doc['id']}/reindex",
                              headers=authed(client, csrf)).json()
        assert updated["status"] == "ready"
        hits = retrieval.search(conn, department_ids=[company.dept_a],
                                include_company=False, query="Scannedword")
        assert hits and hits[0].page == 1
        assert not conn.execute("SELECT 1 FROM chunks WHERE text = 'stale'").fetchone()
    finally:
        conn.close()


@pytest.fixture
def scans(ws, monkeypatch):
    """A signed-in member whose scans are read page by page from ``read_as``."""
    from fastapi.testclient import TestClient

    from agents.core.routers import (
        workspace_auth,
        workspace_chat,
        workspace_documents,
        workspace_reports,
    )

    _owned_script(monkeypatch, (
        "import sys; from agents.core.workspace import extract; " + _FAKE_ENGINE_PATCH +
        "from agents.core.workspace.extract_process import _worker; _worker()"))
    conn = db()
    company = seed_company(conn)
    client = TestClient(make_app(workspace_auth.router, workspace_documents.router,
                                 workspace_chat.router, workspace_reports.router))
    csrf = login(client, company.member_a.email)

    def read_as(*pages: str) -> None:
        monkeypatch.setenv("NERVA_TEST_OCR_PAGES", json.dumps(pages))

    def cited(question: str) -> tuple[dict, dict]:
        """Ask in a new conversation; the answer and its citation as a later visit reads them."""
        conversation = new_conversation(client, csrf, company.dept_a)
        asked = ask(client, csrf, conversation, question)
        assert asked.status_code == 201, asked.text
        read = client.get(f"/api/workspace/conversations/{conversation}").json()["messages"][-1]
        assert read["citations"] == asked.json()["assistant_message"]["citations"]
        [citation] = read["citations"]
        return read, citation

    yield SimpleNamespace(conn=conn, company=company, client=client, csrf=csrf, ws=ws,
                          read_as=read_as, cited=cited)
    conn.close()


def test_an_answer_from_page_two_of_a_scan_cites_that_page_and_its_original(scans):
    from agents.core.workspace import retrieval

    first = "Contract de livrare. Partile stabilesc termenul de livrare la zece zile."
    second = "Penalitatea pentru livrare cu intarziere este de 0,15% pe zi."
    originals = {}
    for title, pages in (("Contract scanat", (first, second)),
                         ("Alt contract scanat", ("Contract de livrare vechi.", "Anexa fara sume."))):
        scans.read_as(*pages)
        data = samples.build_blank_pdf(2) + f"\n% {title}\n".encode()
        response = upload(scans.client, scans.csrf, scans.company.dept_a, "scan.pdf", data, title=title)
        document = response.json()
        assert (document["status"], document["page_count"]) == ("ready", 2), response.text
        originals[document["id"]] = (title, data)
    contract = next(iter(originals))

    question = "Ce penalitate se plateste pentru livrare cu intarziere?"
    found = retrieval.search(scans.conn, department_ids=[scans.company.dept_a],
                             include_company=False, query=question)
    assert (found[0].document_id, found[0].page, found[0].text) == (contract, 2, second)
    assert len({(hit.document_id, hit.page) for hit in found}) > 1, "other pages compete"

    answer, citation = scans.cited(question)
    assert "0,15% pe zi" in answer["content"]
    assert (citation["document_id"], citation["title"], citation["page"], citation["excerpt"]) == (
        contract, "Contract scanat", 2, second)
    assert citation["chunk_id"] == found[0].chunk_id and citation["can_open"] is True
    download = scans.client.get(f"/api/workspace/documents/{citation['document_id']}/file")
    assert (download.status_code, download.content) == (200, originals[contract][1])
    assert download.content != originals[max(originals)][1]


def test_a_reindexed_invoice_scan_gives_a_products_amount_its_page_and_its_original(scans):
    from agents.core.workspace import retrieval

    # What the OCR reader returns for a checked invoice table (see the invoice tests above).
    table = ("| Produs | Cantitate | Pret | Valoare |\n"
             "| Hartie copiator | 10 | 25,00 | 250,00 |\n"
             "| Toner negru | 2 | 180,50 | 361,00 |\n"
             "Total 611,00")
    original = samples.build_blank_pdf(2)
    scans.read_as("Factura 104. Furnizor: Exemplu SRL.", "pagina ilizibila")
    uploaded = upload(scans.client, scans.csrf, scans.company.dept_a, "factura.pdf", original,
                      title="Factura 104").json()
    assert (uploaded["status"], uploaded["page_count"]) == ("ready", 2)

    def search(product: str):
        return retrieval.search(scans.conn, department_ids=[scans.company.dept_a],
                                include_company=False, query=product)

    assert search("toner") == []
    scans.read_as("Factura 104. Furnizor: Exemplu SRL.", table)
    reindexed = scans.client.post(f"/api/workspace/documents/{uploaded['id']}/reindex",
                                  headers=authed(scans.client, scans.csrf)).json()
    assert (reindexed["id"], reindexed["status"], reindexed["page_count"]) == (
        uploaded["id"], "ready", 2)

    for product, row in (("toner", "| Toner negru | 2 | 180,50 | 361,00 |"),
                         ("hartie", "| Hartie copiator | 10 | 25,00 | 250,00 |")):
        [hit] = search(product)
        assert (hit.document_id, hit.page) == (uploaded["id"], 2)
        assert row in hit.text.splitlines(), "the amount stays on its product's row"

    _, citation = scans.cited("Care este valoarea pentru toner negru?")
    assert "| Toner negru | 2 | 180,50 | 361,00 |" in scans.ws.engine.calls[-1]["prompt"]
    assert (citation["document_id"], citation["title"], citation["page"]) == (
        uploaded["id"], "Factura 104", 2)
    assert "| Toner negru | 2 | 180,50 | 361,00 |" in citation["excerpt"]
    assert citation["can_open"] is True
    download = scans.client.get(f"/api/workspace/documents/{citation['document_id']}/file")
    assert (download.status_code, download.content) == (200, original)
    assert download.headers["content-type"].startswith("application/pdf")


# ── "Read from a scan. Check figures against the page." ─────────────────────────────

SCAN_NOTE = {"ro": "Citit dintr-o scanare. Verifică cifrele pe pagină.",
             "en": "Read from a scan. Check figures against the page."}
SCANNED_FEE = "Penalitatea pentru intarziere este de 0,15% pe zi."
TYPED_LEAVE = "Concediul anual este de 21 de zile lucratoare."


def _typed_then_scanned_pdf(*lines: str) -> bytes:
    """One page with a text layer, then one page without."""
    import io

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(samples.build_pdf([lines]))).pages[0])
    writer.add_page(PdfReader(io.BytesIO(samples.build_blank_pdf(1))).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _add(scans, title: str, data: bytes) -> dict:
    response = upload(scans.client, scans.csrf, scans.company.dept_a, f"{title}.pdf", data, title=title)
    assert response.status_code == 201 and response.json()["status"] == "ready", response.text
    return response.json()


def _shown(scans, document_id: int) -> dict:
    """The document as its own page and the list show it (they must agree)."""
    detail = scans.client.get(f"/api/workspace/documents/{document_id}").json()
    listed = {d["id"]: d for d in scans.client.get("/api/workspace/documents").json()["documents"]}
    assert listed[document_id]["ocr"] == detail["ocr"]
    return detail


def _reindex(scans, document_id: int) -> dict:
    return scans.client.post(f"/api/workspace/documents/{document_id}/reindex",
                             headers=authed(scans.client, scans.csrf)).json()


def test_the_document_api_says_which_documents_were_read_from_a_scan(scans):
    scans.read_as(SCANNED_FEE)
    scan = _add(scans, "Contract scanat", samples.build_blank_pdf(1))
    typed = _add(scans, "Regulament", samples.build_pdf([[TYPED_LEAVE]]))
    scans.read_as("nefolosit", "Semnaturi si stampile")
    mixed = _add(scans, "Contract cu anexa", _typed_then_scanned_pdf("Contract nou."))
    assert (scan["ocr"], typed["ocr"], mixed["ocr"]) == (True, False, True)
    for document in (scan, typed, mixed):
        assert _shown(scans, document["id"])["ocr"] is document["ocr"]
    scans.read_as(SCANNED_FEE)
    assert _reindex(scans, scan["id"])["ocr"] is True
    assert _reindex(scans, typed["id"])["ocr"] is False


def test_every_reading_of_a_citation_from_a_scan_says_so(scans):
    scans.read_as(SCANNED_FEE)
    scan = _add(scans, "Contract scanat", samples.build_blank_pdf(1))
    _add(scans, "Regulament", samples.build_pdf([[TYPED_LEAVE]]))
    _, typed = scans.cited("Cate zile are concediul anual?")
    assert (typed["title"], typed["ocr"]) == ("Regulament", False)

    answer, citation = scans.cited("Ce penalitate se plateste pentru intarziere?")
    assert (citation["document_id"], citation["ocr"]) == (scan["id"], True)
    rated = scans.client.post(f"/api/workspace/messages/{answer['id']}/feedback", json={"value": 1},
                              headers=authed(scans.client, scans.csrf)).json()["message"]
    assert rated["citations"] == [citation]
    _, body = ask_stream(scans.client, scans.csrf, new_conversation(
        scans.client, scans.csrf, scans.company.dept_a), "Ce penalitate se plateste pentru intarziere?")
    events = dict(parse_sse(body))
    assert [c["ocr"] for c in events["sources"]["citations"]] == [True]
    assert [c["ocr"] for c in events["done"]["assistant_message"]["citations"]] == [True]

    # The figure in the answer still came from a scan when its document is unreadable or gone.
    conversation = f"/api/workspace/conversations/{answer['conversation_id']}"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NERVA_WORKSPACE_OCR", "0")
        failed = _reindex(scans, scan["id"])
    assert (failed["status"], failed["error"], failed["ocr"]) == ("failed", "no_text", False)
    assert scans.client.get(conversation).json()["messages"][-1]["citations"][0]["ocr"] is True
    assert scans.client.delete(f"/api/workspace/documents/{scan['id']}",
                               headers=authed(scans.client, scans.csrf)).status_code == 204
    [kept] = scans.client.get(conversation).json()["messages"][-1]["citations"]
    assert (kept["ocr"], kept["can_open"]) == (True, False)


def test_a_report_built_on_a_scan_says_so_on_its_page_in_its_files_and_in_its_email(scans):
    from agents.core.workspace import reports

    member = scans.company.member_a
    scans.read_as(SCANNED_FEE)
    _add(scans, "Contract scanat", samples.build_blank_pdf(1))
    _add(scans, "Regulament", samples.build_pdf([[TYPED_LEAVE]]))
    scans.ws.engine.reply = lambda *, system, prompt: " ".join(
        f"{line} [{prompt[:prompt.index(line)].count('<source id=')}]" for line in (SCANNED_FEE, TYPED_LEAVE))
    report_id = reports.create_report(scans.conn, member, {
        "department_id": scans.company.dept_a, "name": "Contracte",
        "instructions": "Rezuma penalitatea pentru intarziere si concediul anual."})
    with SmtpSink() as sink:
        configure_smtp(scans.conn, sink.port)
        scans.conn.execute(
            "UPDATE reports SET delivery_emails_json = ?, delivery_status = 'approved', "
            "delivery_approved_json = ? WHERE id = ?", ('["sef@client.ro"]', '["sef@client.ro"]', report_id))
        run_id = reports.start_manual_run(scans.conn, member, report_id)
        run_now(run_id)
        sink.wait_for(1)
        [mail] = sink.messages
    run = scans.client.get(f"/api/workspace/report-runs/{run_id}").json()
    assert {c["title"]: c["ocr"] for c in run["citations"]} == {"Contract scanat": True, "Regulament": False}
    number = next(c["n"] for c in run["citations"] if c["ocr"])

    for locale, note in SCAN_NOTE.items():
        scans.conn.execute("UPDATE users SET locale = ? WHERE id = ?", (locale, member.id))
        for kind in ("md", "html"):
            text = scans.client.get(f"/api/workspace/report-runs/{run_id}/export?format={kind}").text
            assert text.count(note) == 1
            assert f"[{number}] Contract scanat, p. 1. {note}" in text
    # A request that matches no text is written from the first passages, marked the same way.
    other = reports.start_manual_run(scans.conn, member, reports.create_report(scans.conn, member, {
        "department_id": scans.company.dept_a, "name": "Tot", "instructions": "xyzzy"}))
    run_now(other)
    opening = scans.client.get(f"/api/workspace/report-runs/{other}").json()["citations"]
    assert {c["title"]: c["ocr"] for c in opening} == {"Contract scanat": True, "Regulament": False}

    # The email has no list of sources, so it names the scanned ones itself.
    owner_note = f"[{number}] Contract scanat, p. 1. {SCAN_NOTE['ro']}"
    assert owner_note in mail.part("plain") and owner_note in mail.part("html")
    assert "Regulament" not in mail.part("plain")


def test_scans_read_before_the_upgrade_are_recognised_after_it(scans, monkeypatch):
    from agents.core.workspace import db as workspace_db
    from agents.core.workspace import scheduler

    scans.read_as(SCANNED_FEE)
    scan = _add(scans, "Contract scanat", samples.build_blank_pdf(1))
    scans.read_as("nefolosit", "Semnaturi si stampile")
    mixed = _add(scans, "Contract cu anexa", _typed_then_scanned_pdf("Contract nou."))
    typed = _add(scans, "Regulament", samples.build_pdf([[TYPED_LEAVE]]))
    monkeypatch.setenv("NERVA_WORKSPACE_OCR", "0")
    blank_page = _add(scans, "Pagina goala", _typed_then_scanned_pdf("Anexa fara scanare."))
    answer, _ = scans.cited("Ce penalitate se plateste pentru intarziere?")

    # Back to what a version 8 database holds: no column, no mark in the stored citation.
    scans.conn.execute("UPDATE messages SET citations_json = json_remove(citations_json, '$[0].ocr')")
    scans.conn.execute("ALTER TABLE documents DROP COLUMN ocr")
    scans.conn.execute("PRAGMA user_version = 8")
    upgraded = workspace_db.connect()
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == workspace_db.schema_version() == 9
    upgraded.close()
    monkeypatch.setenv("NERVA_WORKSPACE_OCR", "1")  # looking at an old file must not OCR it
    before = {row["id"]: row["updated_at"] for row in scans.conn.execute("SELECT * FROM documents")}

    asyncio.run(scheduler.WorkspaceScheduler().tick())
    assert {d["title"]: _shown(scans, d["id"])["ocr"] for d in (scan, mixed, typed, blank_page)} == {
        "Contract scanat": True, "Contract cu anexa": True, "Regulament": False, "Pagina goala": False}
    read = scans.client.get(f"/api/workspace/conversations/{answer['conversation_id']}").json()
    assert read["messages"][-1]["citations"][0]["ocr"] is True
    # Only the mark changed, and the next tick has nothing left to read.
    assert before == {row["id"]: row["updated_at"] for row in scans.conn.execute("SELECT * FROM documents")}

    async def never(*args, **kwargs):
        pytest.fail("a settled document was read again")

    monkeypatch.setattr(extract, "extract_document", never)
    asyncio.run(scheduler.WorkspaceScheduler().tick())


@pytest.mark.parametrize("change", ["read again without OCR", "deleted"])
def test_an_older_citation_from_a_scan_keeps_its_mark_when_the_document_changes(scans, monkeypatch, change):
    from agents.core.workspace import reports

    member = scans.company.member_a
    scans.read_as("nefolosit", SCANNED_FEE)
    mixed = _add(scans, "Contract cu anexa", _typed_then_scanned_pdf("Contract nou."))
    answer, _ = scans.cited("Ce penalitate se plateste pentru intarziere?")
    run_id = reports.start_manual_run(scans.conn, member, reports.create_report(scans.conn, member, {
        "department_id": scans.company.dept_a, "name": "Contracte", "instructions": "penalitate intarziere"}))
    run_now(run_id)
    # Stored before schema 9: no mark of their own.
    for table in ("messages", "report_runs"):
        for row in scans.conn.execute(f"SELECT id, citations_json FROM {table}").fetchall():
            older = [{k: v for k, v in c.items() if k != "ocr"} for c in json.loads(row["citations_json"])]
            scans.conn.execute(f"UPDATE {table} SET citations_json = ? WHERE id = ?",
                               (json.dumps(older, ensure_ascii=False), row["id"]))

    def marks() -> list[bool]:
        read = scans.client.get(f"/api/workspace/conversations/{answer['conversation_id']}").json()
        run = scans.client.get(f"/api/workspace/report-runs/{run_id}").json()
        return [c["ocr"] for c in read["messages"][-1]["citations"] + run["citations"][:1]]

    assert marks() == [True, True]
    if change == "deleted":
        assert scans.client.delete(f"/api/workspace/documents/{mixed['id']}",
                                   headers=authed(scans.client, scans.csrf)).status_code == 204
    else:
        monkeypatch.setenv("NERVA_WORKSPACE_OCR", "0")
        again = _reindex(scans, mixed["id"])
        assert (again["status"], again["ocr"]) == ("ready", False)
    assert marks() == [True, True]


def test_an_old_document_that_cannot_be_read_again_is_tried_once_and_left_as_it_is(scans, monkeypatch):
    from agents.core.workspace import documents, scheduler

    scans.read_as(SCANNED_FEE)
    scan = _add(scans, "Contract scanat", samples.build_blank_pdf(1))
    scans.conn.execute("UPDATE documents SET ocr = NULL")
    documents.file_path(scan["id"]).unlink()
    tries = []
    read_back = documents._read_again
    monkeypatch.setattr(documents, "_read_again", lambda row: tries.append(row["id"]) or read_back(row))
    ticking = scheduler.WorkspaceScheduler()
    for _ in range(2):
        asyncio.run(ticking.tick())
    assert tries == [scan["id"]]
    shown = _shown(scans, scan["id"])
    assert (shown["status"], shown["ocr"]) == ("ready", False) and SCANNED_FEE in shown["preview"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_linux_host_without_ps_reads_session_memory_from_proc(monkeypatch):
    """Review of #1321: python:3.12-slim ships no procps. The sampler returned None there,
    and the watcher refused every PDF as invalid_file. It now reads /proc."""
    from agents.core.workspace import extract_process

    monkeypatch.setattr(extract_process, "_PS_BINARIES", ("/nonexistent/ps",))
    members = extract_process._session_members(os.getsid(0))
    assert members is not None
    mine = [rss for pid, pgid, rss in members if pid == os.getpid()]
    assert mine and mine[0] > 0
    assert all(os.getsid(pid) == os.getsid(0) for pid, _, _ in members)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_a_text_pdf_with_ocr_on_and_no_ps_is_still_read(monkeypatch):
    from agents.core.workspace import extract_process

    monkeypatch.setattr(extract_process, "_PS_BINARIES", ("/nonexistent/ps",))
    script = (
        "from agents.core.workspace import extract; "
        "extract._ocr_engine = lambda: (_ for _ in ()).throw(AssertionError('OCR called')); "
        "from agents.core.workspace.extract_process import _worker; _worker()"
    )
    _owned_script(monkeypatch, script)
    result = await extract.extract_document(samples.build_pdf(), "pdf")
    assert result.char_count > 0 and "ocr" not in result.limits


def test_mixed_text_and_scanned_pdf_ocrs_only_missing_pages_in_reading_order(monkeypatch):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    text_reader = PdfReader(__import__("io").BytesIO(samples.build_pdf()))
    blank_reader = PdfReader(__import__("io").BytesIO(samples.build_blank_pdf(1)))
    writer.add_page(text_reader.pages[0])
    writer.add_page(blank_reader.pages[0])
    buf = __import__("io").BytesIO()
    writer.write(buf)
    mixed_pdf = buf.getvalue()

    seen_indices: list[int] = []

    def fake_ocr(_data: bytes, page_index: int, _seconds: float) -> str:
        seen_indices.append(page_index)
        return f"ScannedAppendix page {page_index + 1}"

    if sys.platform == "win32":
        from agents.core.workspace import win_job_process
        monkeypatch.setattr(win_job_process, "in_owned_child", lambda: True)
    monkeypatch.setattr(extract, "_ocr_engine", lambda: fake_ocr)

    events: list[tuple[str, int, int]] = []
    out = extract._extract_bytes_in_child(
        mixed_pdf,
        "pdf",
        timeout=30.0,
        progress=lambda kind, page, _deadline, total: events.append((kind, page, total)),
    )
    assert seen_indices == [1]
    assert out.page_count == 2
    assert out.limits == ("ocr",)
    assert [seg.page for seg in out.segments] == [1, 2]
    assert "ScannedAppendix page 2" in out.segments[1].text
    assert events == [("page_start", 2, 2), ("page_done", 2, 2)]

    # With OCR disabled (`extract_bytes`), the digital page still extracts without calling OCR.
    monkeypatch.setattr(extract, "_ocr_engine", lambda: pytest.fail("OCR must stay off in sync path"))
    sync_out = extract.extract_bytes(mixed_pdf, "pdf")
    assert sync_out.page_count == 2
    assert [seg.page for seg in sync_out.segments] == [1]
    assert sync_out.limits == ()


def test_romanian_ocr_normalizes_legacy_cedillas_to_comma_below_while_preserving_turkish(monkeypatch):
    class FakePage:
        def render(self, *, scale):
            return SimpleNamespace(to_pil=lambda: object())

    class FakeDocument:
        def __init__(self, _data):
            pass

        def __getitem__(self, _index):
            return FakePage()

        def close(self):
            pass

    raw_ocr = "Cod | Produs | Culoare | Preţ\nCT-02 | Şerveţele | Roşu | 19,90\nŢară: România"
    monkeypatch.setitem(sys.modules, "pypdfium2", SimpleNamespace(PdfDocument=FakeDocument))
    monkeypatch.setitem(
        sys.modules,
        "pytesseract",
        SimpleNamespace(image_to_string=lambda *_a, **_kw: raw_ocr, image_to_data=None),
    )
    monkeypatch.setattr(extract.shutil, "which", lambda _cmd: "/bin/true")

    for ro_lang in ("ron", "ron+eng", "eng+ron"):
        monkeypatch.setenv("NERVA_WORKSPACE_OCR_LANG", ro_lang)
        engine = extract._ocr_engine()
        assert engine is not None
        out = engine(b"pdf", 0, 10.0)
        assert out == "Cod | Produs | Culoare | Preț\nCT-02 | Șervețele | Roșu | 19,90\nȚară: România"

    for non_ro_lang in ("eng", "tur", "ron+tur"):
        monkeypatch.setenv("NERVA_WORKSPACE_OCR_LANG", non_ro_lang)
        engine = extract._ocr_engine()
        assert engine is not None
        assert engine(b"pdf", 0, 10.0) == raw_ocr


def test_romanian_invoice_cant_header_unicode_minus_and_integer_discounts():
    # Romanian invoice with abbreviated "Cant." header, integer discounts ("4", "0"),
    # and Unicode minus ("\u2212") return row where initial pass detached quantities.
    words = [
        ("Produs", 0, 0), ("Dosare", 0, 60), ("Retur", 0, 120), ("Cant.", 180, 0),
        ("Preț", 280, 0), ("4,25", 280, 60), ("7,00", 280, 120),
        ("Reducere", 400, 0), ("4", 400, 60), ("0", 400, 120),
        ("Total", 400, 220), ("Valoare", 520, 0), ("30,00", 520, 60),
        ("\u22127,00", 520, 120), ("23,00", 520, 220),
    ]
    text = "\n".join(s for s, _, _ in words)

    def boxes(_image, *, config, **_):
        cells = words
        if config:
            cells = sorted([*words, ("8", 180, 60), ("\u22121", 180, 120)], key=lambda w: (w[2], w[1]))
        return "\n".join(f"5\t1\t1\t1\t{y}\t1\t{x}\t{y}\t60\t16\t95\t{s}" for s, x, y in cells)

    out = extract._retry_ocr_columns(text, None, object(), "ron", time.monotonic() + 10, boxes)
    assert out == (
        "Produs Cant. Preț Reducere Valoare\n"
        "Dosare 8 4,25 4 30,00\n"
        "Retur \u22121 7,00 0 \u22127,00\n"
        "Total 23,00"
    )


