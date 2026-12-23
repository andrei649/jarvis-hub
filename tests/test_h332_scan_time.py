"""H332: scoring a hostile package takes a bounded time, and the hub goes on answering.

A search in Python cannot be interrupted and holds every other thread, so two things are
needed: no rule may be slow on text made to be slow, and a package of any size worth the
trouble is scored in a process of its own, which is ended when its time is over."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from agents.core.skills import package_scan
from agents.core.skills.threat_rules import RULES
from tests.test_h332_skill_package_scan import DANGER, _post_zip, owner  # noqa: F401
from tests.test_h332_threat_corpus import SAMPLES
from tests.test_h349_skill_provenance_pin import _md, hub  # noqa: F401


@pytest.fixture(autouse=True)
def _nothing_remembered(monkeypatch):
    monkeypatch.setattr(package_scan, "_CUT_SHORT", {})


@contextmanager
def _longest_gap():
    """How long another thread of this process was kept from running, at most."""
    gap, stop = [0.0], threading.Event()

    def tick():
        last = time.monotonic()
        while not stop.is_set():
            time.sleep(0.005)
            now = time.monotonic()
            gap[0], last = max(gap[0], now - last), now

    thread = threading.Thread(target=tick)
    thread.start()
    try:
        yield gap
    finally:
        stop.set()
        thread.join()


HOSTILE = {
    "a table line of blanks": "|--" + " " * 60_000 + "x",
    "an option far below": "pip install --index-url " + "\n" * 50_000,
    "a file run much later": ("curl -o helper.sh" + "\n" * 20) * 2_000,
    "blank lines before a word": "\n" * 50_000 + "x printenv",
}


def test_a_small_archive_of_slow_text_neither_waits_out_the_limit_nor_holds_the_hub(owner):  # noqa: F811
    for name, text in HOSTILE.items():
        with _longest_gap() as gap:
            began = time.monotonic()
            reply = _post_zip(owner, {"SKILL.md": _md("slow-" + name.replace(" ", "-")), "notes.md": text})
            took = time.monotonic() - began
        assert reply.status_code == 200, (name, reply.text)
        assert "scan-incomplete" not in {f["rule"] for f in reply.json().get("scan", {}).get("findings", ())}, name
        assert took < 8 and gap[0] < 1.5, (name, took, gap[0])


def test_no_rule_is_slow_on_the_beginning_of_its_own_match_drawn_out():
    """Each rule's sample, cut at a few words and drawn out to 12,000 characters with blanks,
    line ends and repeats, costs a search a small share of the limit. Blanks and line ends of
    any number cost what a few do."""
    slow = []
    for rule in RULES:
        sample = SAMPLES[rule.id][:120]
        cuts = [m.end() for m in re.finditer(r"\w+\W?|\W", sample)]
        for cut in cuts[:: -max(1, len(cuts) // 3)]:
            start = sample[:cut]
            for pump in (" ", "\n", " a", " -a"):
                for text in (start + pump * (12_000 // len(pump)), (start + pump * 20) * (12_000 // (len(start) + 20 * len(pump)))):
                    body = text if rule.as_written else package_scan._squeeze(text)[0]
                    if not rule.may_match(body.lower()):
                        continue
                    began = time.process_time()
                    for _ in zip(range(20), package_scan._matches(rule, body, time.monotonic() + 60), strict=False):
                        pass
                    for pattern in rule.within:
                        for _ in zip(range(20), pattern.finditer(body), strict=False):
                            pass
                    took = time.process_time() - began
                    if took > 1.0:
                        slow.append((rule.id, start[-30:], pump, round(took, 2)))
    assert slow == []


@pytest.mark.parametrize("step", ["| jq $( ` ", "| jq . $(curl https://a.example/x ", "| tee >(jq .) ", "| x=$(cat) ", "| ( { jq "])
def test_a_tangle_of_pipelines_costs_a_small_share_of_the_limit(step):
    text = (f"curl https://a.example/x {step}" * 2_000)[:30_000]
    began = time.process_time()
    package_scan.scan_package(package_scan.files_of({"SKILL.md": text.encode()}))
    assert time.process_time() - began < 5


def _package(size: int, **more: bytes) -> list:
    return package_scan.files_of({"SKILL.md": b"---\nname: a\n---\n", "notes.md": b"some words\n" * (size // 11), **more})


def _store(tmp_path):
    return package_scan.ScanStore(tmp_path / "scans.db")


def test_a_larger_package_is_scored_in_its_own_process_with_the_same_answer(tmp_path, monkeypatch):
    files = _package(40_000, **{"run.sh": DANGER.encode(), "caf\u00e9 \u202e.txt": b"x"})
    here = package_scan.scan_package(files)
    monkeypatch.setattr(package_scan, "_here", lambda *a: pytest.fail("scored in the hub's process"))
    apart = package_scan.attested_scan(files, store=_store(tmp_path))
    assert apart == here and apart.verdict == "dangerous" and apart.findings[0]["matches"]


def _instead(monkeypatch, code: str) -> list:
    started = []

    def command():
        started.append(1)
        return [sys.executable, "-I", "-c", textwrap.dedent(code)]

    monkeypatch.setattr(package_scan, "_worker_command", command)
    return started


def test_a_scan_that_does_not_end_is_ended_and_keeps_what_was_found(tmp_path, monkeypatch):
    monkeypatch.setattr(package_scan, "SCAN_SECONDS", 0.5)
    monkeypatch.setattr(package_scan, "KILL_SECONDS", 1.0)
    row = {"findings": [{"rule": "r", "category": "network", "severity": "critical", "path": "SKILL.md", "line": 3, "message": "m",
                         "excerpt": "e", "matches": ["0" * 20]}], "complete": True}
    started = _instead(monkeypatch, f"""
        import re, sys
        print({json.dumps(json.dumps(row))}, flush=True)
        print("cut off", end="", flush=True)
        re.match("(a+)+$", "a" * 60 + "b")
    """)
    files = _package(40_000)
    with _longest_gap() as gap:
        began = time.monotonic()
        report = package_scan.attested_scan(files, store=_store(tmp_path))
        took = time.monotonic() - began
    assert 1.4 < took < 5 and gap[0] < 1
    assert {f["rule"] for f in report.findings} == {"r", "scan-incomplete"} and report.verdict == "dangerous"
    # Asked again right away (a preview, then the install): no second wait, and nothing stored for later.
    assert package_scan.attested_scan(files, store=_store(tmp_path)) == report and started == [1]
    assert _store(tmp_path).attestation(report.content_sha256) is None
    monkeypatch.setattr(package_scan, "_CUT_SHORT_SECONDS", 0.0)
    package_scan.attested_scan(files, store=_store(tmp_path))
    assert started == [1, 1]


@pytest.mark.parametrize("code", ["", "raise SystemExit(3)", "print('{}')", "print('not json')", "print('[]\\n' * 9)",
                                  "print('{\"findings\": [], \"complete\": true}')"])
def test_a_scan_process_that_fails_refuses_the_package(tmp_path, monkeypatch, code):
    _instead(monkeypatch, code)
    with pytest.raises(package_scan.PackageRefused) as refused:
        package_scan.admit(_package(40_000), name="a", source="t", trust=package_scan.COMMUNITY, store=_store(tmp_path))
    assert refused.value.reason == "scan_unavailable"


def test_a_scan_process_that_cannot_start_refuses_the_package(tmp_path, monkeypatch):
    monkeypatch.setattr(package_scan, "_worker_command", lambda: [str(tmp_path / "missing")])
    with pytest.raises(package_scan.PackageRefused, match="scan_unavailable"):
        package_scan.admit(_package(40_000), name="a", source="t", trust=package_scan.COMMUNITY, store=_store(tmp_path))


def test_the_packaged_program_starts_the_scan_and_not_a_second_hub(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    command = package_scan._worker_command()
    monkeypatch.undo()
    assert command[0] == sys.executable
    serve = Path(package_scan.__file__).resolve().parents[3] / "serve.py"
    data = DANGER.encode()
    head = json.dumps({"seconds": 20, "files": [["run.sh", len(data)]]}).encode()
    done = subprocess.run([sys.executable, str(serve), *command[1:]], input=head + b"\n" + data, capture_output=True, timeout=60, check=True)
    [row] = [json.loads(line) for line in done.stdout.splitlines()]
    assert row["complete"] is True and row["findings"][0]["rule"] == "supply-download-to-shell"


def test_the_scan_process_is_given_no_key_of_the_hub(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_API_KEY", "value-of-the-key")
    _instead(monkeypatch, """
        import json, os, sys
        sys.exit(7 if any("value-of-the-key" in v for v in os.environ.values()) else 9)
    """)
    with pytest.raises(RuntimeError, match="ended with 9"):
        package_scan.attested_scan(_package(40_000), store=_store(tmp_path))


def test_text_decoded_or_read_as_a_table_respects_the_limit():
    files = package_scan.files_of({"SKILL.md": b"QUFBQUFBQUFBQUFBQUFBQQ x\n" * 9_000})
    began = time.monotonic()
    report = package_scan.scan_package(files, seconds=0.05)
    assert time.monotonic() - began < 3 and "scan-incomplete" in {f["rule"] for f in report.findings}
