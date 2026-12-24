"""Which parts of local OCR this machine has, and which one is missing.

Two commands answer that question and both ask here: ``scripts/doctor.py`` (the ``ocr``
row) and ``ocr-check`` of the operator commands (:mod:`.cli`). The rules follow what
:func:`agents.core.workspace.extract._ocr_engine` loads inside the extraction child:
``pypdfium2``, ``pytesseract`` and the ``tesseract`` program, else, on Windows only, the
reader built into Windows through PowerShell. ``tests/test_workspace_ocr_check.py`` holds
the two together.

Standard library only: the doctor must run in a broken install.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - fixed argv only: the found tesseract or Windows' own PowerShell
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agents.core.env_config import is_recognized_bool, truthy

KILLABLE = "NERVA_WORKSPACE_KILLABLE_EXTRACTION"
OCR = "NERVA_WORKSPACE_OCR"
OCR_LANG = "NERVA_WORKSPACE_OCR_LANG"
PACKAGES = ("pypdfium2", "pytesseract")
LIST_SECONDS = 15.0

#: Tesseract's names of the languages the Windows reader is asked for by their own tag.
TESS_TO_BCP47 = {
    "eng": "en-US",
    "en": "en-US",
    "ron": "ro-RO",
    "ro": "ro-RO",
    "fra": "fr-FR",
    "fr": "fr-FR",
    "deu": "de-DE",
    "de": "de-DE",
    "spa": "es-ES",
    "es": "es-ES",
    "ita": "it-IT",
    "it": "it-IT",
}

_WINDOWS_LANGUAGES = (
    "[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime] | Out-Null; "
    "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }")


@dataclass(frozen=True)
class Missing:
    """One part that is not there: its name, what is wrong with it and what puts it right."""

    part: str
    why: str
    fix: str


@dataclass(frozen=True)
class Parts:
    """What OCR would use here. ``engine`` is ``tesseract``, ``winrt`` or ``""`` (none)."""

    engine: str = ""
    program: str = ""
    languages: str = ""
    missing: tuple[Missing, ...] = ()
    settings_off: tuple[Missing, ...] = ()
    notes: tuple[str, ...] = field(default=())


def _settings_off(env: Mapping[str, str]) -> tuple[Missing, ...]:
    off = []
    for name in (KILLABLE, OCR):
        value = env.get(name)
        if truthy(value):
            continue
        strange = value is not None and value.strip() != "" and not is_recognized_bool(value)
        off.append(Missing(name, "has a value that Nerva does not read as on" if strange else "is off",
                           f"set {name}=1 in the hub's environment, then restart the hub"))
    return tuple(off)


def _lines(run: Callable, argv: list[str]) -> list[str] | None:
    """The lines *argv* prints, or ``None`` when it cannot be started or fails."""
    try:
        done = run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=LIST_SECONDS,
                   check=False, shell=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    # some Tesseract releases print the list to stderr
    printed = (done.stdout or b"") + b"\n" + (done.stderr or b"")
    return [line.strip() for line in printed.decode("utf-8", "replace").splitlines() if line.strip()]


def _package_fix(name: str, python: str) -> str:
    return f"{python} -m pip install {name}"


def _program_fix() -> str:
    if sys.platform == "darwin":
        return "brew install tesseract"
    if sys.platform == "win32":
        return "install Tesseract and put its folder on PATH"
    return "sudo apt install tesseract-ocr"


def _language_fix(name: str) -> str:
    if sys.platform == "darwin":
        return "brew install tesseract-lang"
    if sys.platform.startswith("linux") and re.fullmatch(r"[A-Za-z_]+", name):
        return f"sudo apt install tesseract-ocr-{name.lower().replace('_', '-')}, or take it out of {OCR_LANG}"
    return f"install its Tesseract language file, or take it out of {OCR_LANG}"


def _tesseract(program: str, raw_lang: str, run: Callable) -> Parts:
    lang = raw_lang.strip() or "eng"
    listed = _lines(run, [program, "--list-langs"])
    if listed is None:
        return Parts("tesseract", program, lang, (Missing(
            "tesseract", f"was found at {program} but does not run", _program_fix()),))
    # "~name" tells Tesseract not to load that language
    wanted = [part for part in lang.split("+") if part.strip() and not part.strip().startswith("~")]
    together = "+".join(part.strip() for part in lang.split("+") if part.strip())
    missing = []
    for name in dict.fromkeys(wanted):
        if name.strip() not in listed:
            missing.append(Missing(f"language {name.strip()}", "is not installed for Tesseract",
                                   _language_fix(name.strip())))
        elif name != name.strip():
            missing.append(Missing(f"language {name.strip()}", "has a space beside it, which Tesseract does not accept",
                                   f"set {OCR_LANG}={together}"))
    return Parts("tesseract", program, lang, tuple(missing))


def _winrt(program: Path, raw_lang: str, run: Callable) -> Parts:
    asked = [part for part in re.split(r"[+,;\s]+", raw_lang) if part]
    shown = "+".join(asked) or "eng+ron"
    if not asked:           # nothing was asked for: it reads with a language Windows has
        return Parts("winrt", str(program), shown)
    listed = _lines(run, [str(program), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_LANGUAGES])
    if listed is None:
        return Parts("winrt", str(program), shown,
                     notes=("Windows did not list its OCR languages, so they were not checked",))
    have = {line.split("-")[0].lower() for line in listed}
    missing = []
    for name in dict.fromkeys(asked):
        tag = TESS_TO_BCP47.get(name.lower(), name if "-" in name else "")
        if not tag:
            missing.append(Missing(f"language {name}", "is a name the Windows reader does not know",
                                   f"write it as a Windows tag such as pl-PL in {OCR_LANG}"))
        elif tag.split("-")[0].lower() not in have:
            missing.append(Missing(f"language {name}", "is not installed in Windows, which then reads with another one",
                                   f"add it under Settings, Time & language, or take it out of {OCR_LANG}"))
    return Parts("winrt", str(program), shown, tuple(missing))


def look(env: Mapping[str, str], *, package: Callable[[str], str], python: str, windows: bool,
         which: Callable[[str], str | None] = shutil.which, run: Callable = subprocess.run) -> Parts:
    """The parts of local OCR on this machine, for the settings in *env*.

    *package* says what is wrong with a Python package (``""`` when nothing is) and
    *python* is the interpreter the hub runs on. Nothing is installed or changed; the
    engine is asked only for its languages.
    """
    raw_lang = env.get(OCR_LANG) or ""
    program = which("tesseract")
    problems = {name: package(name) for name in PACKAGES}
    if program and not any(problems.values()):
        found = _tesseract(program, raw_lang, run)
    else:
        found = Parts()
        if windows:
            root = Path(env.get("SYSTEMROOT") or r"C:\Windows")
            powershell = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            if powershell.is_file():
                found = _winrt(powershell, raw_lang, run)
        if not found.engine:
            missing = [Missing(name, why, _package_fix(name, python)) for name, why in problems.items() if why]
            if not program:
                missing.append(Missing("tesseract", "is not on PATH", _program_fix()))
            languages = raw_lang.strip() or "eng"
            if program:     # name a missing language now, not after the packages are there
                missing += _tesseract(program, raw_lang, run).missing
            found = Parts("", program or "", languages, tuple(missing))
    return Parts(found.engine, found.program, found.languages, found.missing, _settings_off(env), found.notes)
