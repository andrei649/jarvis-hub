"""``ocr-check`` and the doctor's ``ocr`` row say the same thing, and it is what the extractor does.

The commands run through their real entry points. Tesseract, ``pypdfium2`` and
``pytesseract`` are stand-ins on ``PATH`` and ``PYTHONPATH``, so the real extraction child
loads them through the real ``_ocr_engine``.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

from agents.core.workspace import cli, extract, ocr_check, ocr_parts
from scripts import doctor
from tests.fixtures.workspace import samples

SETTINGS = ("NERVA_WORKSPACE_KILLABLE_EXTRACTION", "NERVA_WORKSPACE_OCR")
PACKAGES = ("pypdfium2", "pytesseract")
ROWS = ["A-1 Cafea boabe 12 2,35 28,20", "A-2 Ceai 3 19,90 59,70",
        "A-3 Cană 5 7,40 37,00", "A-4 Retur −2 7,40 −14,80"]

_PYPDFIUM2 = '''
class PdfDocument:
    def __init__(self, data): self.data = data
    def __getitem__(self, index): return _Page(self.data, index)
    def close(self): pass
class _Page:
    def __init__(self, data, index): self.data, self.index = data, index
    def render(self, scale): return self
    def to_pil(self): return self
'''
_PYTESSERACT = '''
import hashlib, json, os
def image_to_string(page, lang=None, timeout=0, config=""):
    if os.environ.get("NERVA_TEST_OCR_BROKEN"): raise RuntimeError("engine")
    scans = json.loads(os.environ["NERVA_TEST_OCR_SCANS"])
    return scans.get(hashlib.sha256(page.data).hexdigest(), scans["generated"])[page.index]
'''


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A computer on which OCR works; a test takes one part away."""
    site, programs = tmp_path / "site", tmp_path / "bin"
    site.mkdir()
    programs.mkdir()
    (site / "pypdfium2.py").write_text(_PYPDFIUM2, encoding="utf-8")
    (site / "pytesseract.py").write_text(_PYTESSERACT, encoding="utf-8")
    for name in PACKAGES:       # what this computer really has stays out, before and after
        monkeypatch.setitem(sys.modules, name, None)
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setenv("PYTHONPATH", str(site))
    monkeypatch.setenv("PATH", str(programs))
    monkeypatch.setenv("NERVA_WORKSPACE", "1")
    monkeypatch.setenv("NERVA_WORKSPACE_OCR_LANG", "ron+eng")
    for name in SETTINGS:
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(ocr_check, "_windows", lambda: False)
    monkeypatch.setattr(doctor, "_is_windows", lambda: False)
    # the doctor reads the interpreter these stand-ins are in, not the checkout's venv
    monkeypatch.setattr(doctor, "_hub_packages", lambda _root: {"scope": "hub_interpreter", "where": "", "gap": ""})

    def languages(*names: str) -> None:
        if os.name == "nt":
            lines = ["@echo off", *(f"echo {name}" for name in ("List:", *names))]
            (programs / "tesseract.bat").write_text("\r\n".join(lines) + "\r\n", encoding="ascii", newline="")
            return
        program = programs / "tesseract"
        program.write_text("#!/bin/sh\n" + "".join(f"echo '{name}'\n" for name in ("List:", *names)),
                           encoding="ascii")
        program.chmod(0o755)

    def scans(pdf: bytes = b"", pages=()) -> None:
        monkeypatch.setenv("NERVA_TEST_OCR_SCANS", json.dumps({
            "generated": ["\n".join(lines) for lines in ocr_check.GENERATED_PAGES],
            hashlib.sha256(pdf).hexdigest(): list(pages)}))

    def without(name: str) -> None:
        monkeypatch.setitem(sys.modules, name, None)
        (site / f"{name}.py").unlink()

    languages("eng", "osd", "ron")
    scans()
    yield SimpleNamespace(languages=languages, scans=scans, without=without, programs=programs, tmp=tmp_path)
    for name in PACKAGES:
        sys.modules.pop(name, None)


def _check(capsys, *argv: str) -> tuple[int, str, str]:
    code = cli.main(["ocr-check", *argv])
    out, err = capsys.readouterr()
    return code, out, err


def _missing(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("missing: ")]


@pytest.mark.parametrize(("take", "part", "reason"), [
    (lambda m, mp: mp.delenv(SETTINGS[0]), SETTINGS[0], f"ocr_partial:missing_{SETTINGS[0]}"),
    (lambda m, mp: mp.setenv(SETTINGS[1], "off"), SETTINGS[1], None),
    (lambda m, mp: m.without("pypdfium2"), "pypdfium2", "ocr_partial:missing_pypdfium2"),
    (lambda m, mp: m.without("pytesseract"), "pytesseract", "ocr_partial:missing_pytesseract"),
    (lambda m, mp: mp.setenv("PATH", str(m.tmp)), "tesseract", "ocr_partial:missing_tesseract"),
    (lambda m, mp: m.languages("eng"), "language ron", "ocr_partial:missing_language:ron"),
], ids=["killable-off", "ocr-off", "pypdfium2", "pytesseract", "tesseract", "language"])
def test_each_missing_part_has_its_own_line_a_nonzero_exit_and_the_same_doctor_row(
        machine, monkeypatch, capsys, take, part, reason):
    take(machine, monkeypatch)
    code, out, _err = _check(capsys)
    assert code == cli.EXIT_FAILED
    [line] = _missing(out)
    assert line.startswith(f"missing: {part} ") and "Fix: " in line
    assert "nothing was read" in out and "OCR works" not in out
    row = doctor.check_ocr()
    if reason is None:          # switched off on purpose: said, not warned about
        assert row.status == doctor.OK and f"turned off here: {part}" in row.detail
    else:
        assert (row.status, row.reason) == (doctor.WARN, reason) and row.data["steps"]
    if part in (*PACKAGES, "tesseract"):
        assert extract._ocr_engine() is None, "the extractor has no engine without this part"


def test_every_missing_part_is_named_at_once(machine, monkeypatch, capsys):
    for name in SETTINGS:
        monkeypatch.setenv(name, "da")
    machine.without("pypdfium2")
    machine.languages("osd")
    code, out, _err = _check(capsys)
    assert code == cli.EXIT_FAILED
    assert [line.split(". Fix")[0].removeprefix("missing: ") for line in _missing(out)] == [
        f"{SETTINGS[0]} has a value that Nerva does not read as on",
        f"{SETTINGS[1]} has a value that Nerva does not read as on",
        "pypdfium2 is not installed", "language ron is not installed for Tesseract",
        "language eng is not installed for Tesseract"]
    assert "PILOT_GUIDE §2" in out


def test_a_space_beside_a_language_is_named_because_tesseract_does_not_accept_it(machine, monkeypatch, capsys):
    monkeypatch.setenv("NERVA_WORKSPACE_OCR_LANG", " ron +eng ")     # the outer ones do no harm
    code, out, _err = _check(capsys)
    [line] = _missing(out)
    assert code == cli.EXIT_FAILED
    assert line.startswith("missing: language ron ") and "NERVA_WORKSPACE_OCR_LANG=ron+eng" in line
    assert doctor.check_ocr().reason == "ocr_partial:missing_language:ron"


def test_a_tesseract_that_does_not_run_and_a_package_that_does_not_load_are_missing(machine, capsys):
    program = next(machine.programs.iterdir())
    if os.name == "nt":
        program.write_text("@exit /b 3\r\n", encoding="ascii", newline="")
    else:
        program.write_text("#!/bin/sh\nexit 3\n", encoding="ascii")
    code, out, _err = _check(capsys)
    assert code == cli.EXIT_FAILED and "does not run" in _missing(out)[0]
    machine.languages("ron", "eng")
    (machine.tmp / "site" / "pytesseract.py").write_text("raise OSError('no library')", encoding="utf-8")
    sys.modules.pop("pytesseract", None)
    code, out, _err = _check(capsys)
    assert code == cli.EXIT_FAILED and "pytesseract is installed but cannot be loaded (OSError)" in out


def test_the_real_child_reads_the_generated_scan_and_scores_three_of_four_rows(machine, capsys):
    pdf = samples.build_blank_pdf(2)
    scan, rows = machine.tmp / "scan.pdf", machine.tmp / "rows.txt"
    scan.write_bytes(pdf)
    rows.write_text("\n".join(["A-1 | ... | 12 | 2,35 | 28,20", "", "a-2;Ceai;3;19,90;59,70",
                               "A-3\tCană\t5\t7,40\t37,00", "A-4 Retur -2 7,40 -14,80"]), encoding="utf-8")
    machine.scans(pdf, ["Cod Produs\n" + "\n".join(ROWS[:2]), ROWS[3]])      # the engine drops A-3
    code, out, _err = _check(capsys, "--pdf", str(scan), "--expect", str(rows))
    assert "generated scan: 2 pages read correctly in " in out
    assert "your file: 2 pages read in " in out
    assert "matched rows: 3/4" in out and "not matched: line 4 of" in out
    assert "limits: 20 s a page, 60 s a document, 50 scanned pages, 512 MiB of memory" in out
    assert "memory limit: 512 MiB" in out
    assert code == cli.EXIT_FAILED
    assert "Cafea" not in out, "the document's text stays out of the terminal"


def test_a_scan_the_engine_fails_on_is_zero_rows_and_says_why(machine, monkeypatch, capsys):
    monkeypatch.setattr(ocr_check, "_check_generated", lambda: True)
    monkeypatch.setenv("NERVA_TEST_OCR_BROKEN", "1")
    scan, rows = machine.tmp / "scan.pdf", machine.tmp / "rows.txt"
    scan.write_bytes(samples.build_blank_pdf(1))
    rows.write_text("A-1 12\n", encoding="utf-8")
    code, out, _err = _check(capsys, "--pdf", str(scan), "--expect", str(rows))
    assert code == cli.EXIT_FAILED
    assert "your file: not read (invalid_file)" in out and "matched rows: 0/1" in out


def test_a_pdf_with_its_own_text_does_not_count_as_ocr(machine, monkeypatch, capsys):
    monkeypatch.setattr(ocr_check, "_check_generated", lambda: True)
    scan = machine.tmp / "digital.pdf"
    scan.write_bytes(samples.build_pdf())
    code, out, _err = _check(capsys, "--pdf", str(scan))
    assert code == cli.EXIT_FAILED and "OCR was not used" in out


@pytest.mark.parametrize(("pdf", "expect", "said"), [
    (None, "A 1", "--expect needs --pdf"),
    ("absent", None, "no such file"),
    (b"\x89PNG\r\n", None, "not a PDF"),
    (b"%PDF-1.4", "\n\n", "no rows"),
    (b"%PDF-1.4", "A 1\n...\n", "line 2 has nothing to compare"),
    (b"%PDF-1.4", "A 1\n" * 5001, "more than 5000 rows"),
    (b"%PDF-" + b"x" * (1024 * 1024), None, "larger than the 1 MiB"),
], ids=["expect-alone", "absent", "png", "no-rows", "only-gap", "too-many-rows", "too-large"])
def test_files_that_cannot_be_used_are_refused_before_anything_is_read(
        machine, monkeypatch, capsys, pdf, expect, said):
    monkeypatch.setenv("NERVA_WORKSPACE_MAX_UPLOAD_MB", "1")
    monkeypatch.setattr(ocr_check, "_extract", lambda _data: pytest.fail("something was read"))
    argv = []
    if pdf is not None:
        argv += ["--pdf", str(machine.tmp / "in.pdf")]
        if pdf != "absent":
            (machine.tmp / "in.pdf").write_bytes(pdf)
    if expect is not None:
        (machine.tmp / "in.txt").write_text(expect, encoding="utf-8")
        argv += ["--expect", str(machine.tmp / "in.txt")]
    code, _out, err = _check(capsys, *argv)
    assert code == cli.EXIT_REFUSED and said in err


@pytest.mark.parametrize(("expected", "read", "lost"), [
    (["A 1 2"], "A 1 2 3", [1]),                    # a number too many is not a match
    (["A 1 2"], "A 12", [1]),
    (["A 2,00"], "A 200", [1]),                     # a lost decimal comma
    (["A ... 5"], "A x 5 y 5", []),
    (["A ... 5"], "A 5 y", [1]),
    (["A 1", "A 1"], "A 1", [2]),                   # one line on the page is one row
    (["A ...", "A 1"], "A 1\nA 2", []),             # the exact row chooses first
    (["Preţ | 1"], "PREȚ 1", []),
    (["A–1 2"], "A-1 2", [1]),                      # a dash in a code is not a minus sign
    (["A … 5"], "A x 5", []),
])
def test_a_row_counts_only_when_one_line_holds_all_of_it(expected, read, lost):
    rows = [(number, ocr_check._words(line)) for number, line in enumerate(expected, 1)]
    assert ocr_check.unmatched(rows, read) == lost


def test_a_table_read_column_by_column_is_told_apart_from_misread_figures(machine, monkeypatch, capsys):
    monkeypatch.setattr(ocr_check, "_check_generated", lambda: True)
    pdf = samples.build_blank_pdf(1)
    scan, rows = machine.tmp / "scan.pdf", machine.tmp / "rows.txt"
    scan.write_bytes(pdf)
    rows.write_text("A-1 | 12 | 2,35\nA-2 | 3 | 19,90\n", encoding="utf-8")
    machine.scans(pdf, ["A-1\nA-2\n\n12\n8\n\n2,35\n19,90"])
    _code, out, _err = _check(capsys, "--pdf", str(scan), "--expect", str(rows))
    assert "matched rows: 0/2" in out and "not matched: line 1, 2 of" in out
    assert "of these, line 1: every word was read, but not on one line" in out


def test_windows_uses_its_own_reader_without_tesseract_and_names_a_language_it_lacks(tmp_path):
    powershell = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    powershell.parent.mkdir(parents=True)
    powershell.write_bytes(b"")

    def look(lang: str, *, code: int = 0) -> ocr_parts.Parts:
        env = {"SYSTEMROOT": str(tmp_path), "NERVA_WORKSPACE_OCR_LANG": lang}
        return ocr_parts.look(env, package=lambda _name: "is not installed", python="python", windows=True,
                              which=lambda _name: None, run=lambda *_a, **_k: SimpleNamespace(
                                  returncode=code, stdout=b"en-US\r\nro\r\n", stderr=b""))

    assert (look("ron+eng").engine, look("ron+eng").missing) == ("winrt", ())
    assert look("").missing == ()
    assert [part.part for part in look("deu+eng+pol").missing] == ["language deu", "language pol"]
    unlisted = look("ron", code=1)
    assert unlisted.missing == () and unlisted.notes


def test_the_doctor_finds_the_packages_of_the_hubs_venv_without_running_it(monkeypatch, tmp_path):
    site = tmp_path / "lib" / "site-packages"
    site.mkdir(parents=True)
    (site / "pypdfium2.py").write_text("raise SystemExit('the venv ran')", encoding="utf-8")
    monkeypatch.setattr(doctor, "_hub_packages",
                        lambda _root: {"scope": "hub_venv", "where": "", "path": [str(site)], "gap": ""})
    problem = doctor._hub_package_problem(tmp_path)
    assert problem("pypdfium2") == "" and problem("pytesseract") == "is not installed"


@pytest.mark.skipif(os.name == "nt", reason="windows-lane os-posix-api: the POSIX child's thread limit")
def test_the_reading_child_holds_tesseract_to_one_thread(monkeypatch):
    from agents.core.workspace import extract_process

    seen = {}
    monkeypatch.setattr(extract_process.subprocess, "Popen", lambda _argv, **kwargs: seen.update(kwargs))
    extract_process._spawn_owned("pdf", 1.0, {})
    assert seen["env"]["OMP_THREAD_LIMIT"] == "1", "Tesseract ignores OMP_NUM_THREADS"
