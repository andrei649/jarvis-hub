"""Regression tests for CodeQL security & regex-complexity hardening fixes."""

from __future__ import annotations

import time

from agents.core.channels.media_delivery import extract_directives
from agents.core.channels.outbound_safety import sanitize_outbound
from agents.core.quickbar import parse_command
from agents.core.security.command_content_scanner import scan_command_content
from agents.core.security.rag_guard import strip_ingress_memory_fences


def test_command_scanner_pure_sgr_color_codes_do_not_match_non_sgr_csi():
    """CSI final-byte class `[@-ln-~]` excludes `'m'` (`0x6D`) so pure SGR stays clean
    while cursor/erase/private-mode CSI sequences remain flagged."""
    clean = scan_command_content("printf '\x1b[1;32mOK\x1b[0m'")
    assert list(clean) == []

    flagged_cursor = scan_command_content("printf '\x1b[2J\x1b[H'")
    assert any("escape" in f.description for f in flagged_cursor)

    flagged_priv_m = scan_command_content("printf '\x1b[?1049m'")
    assert any("escape" in f.description for f in flagged_priv_m)


def test_outbound_safety_strips_noncharacters_without_corrupting_replacement_char():
    """Explicit `\\ufffe\\uffff` escapes strip U+FFFE/U+FFFF while preserving U+FFFD."""
    cleaned = sanitize_outbound("hello\ufffe\uffffworld\ufffd!")
    assert "\ufffe" not in cleaned
    assert "\uffff" not in cleaned
    assert "\ufffd" in cleaned
    assert cleaned == "helloworld\ufffd!"


def test_rag_guard_and_quickbar_and_media_regexes_stay_linear_on_adversarial_inputs():
    """Adversarial whitespace/prefix repetitions complete in linear time (< 0.5s)."""
    start = time.perf_counter()
    spaces = " " * 40_000
    assert strip_ingress_memory_fences(spaces + "retrieved memory") == spaces + "retrieved memory"
    repeated_open = "<memory-context " * 5_000
    assert strip_ingress_memory_fences(repeated_open) == repeated_open

    qb = parse_command("jarvis," + (" " * 20_000))
    assert qb["kind"] in {"query", "summon", "unresolved"}

    _body, paths = extract_directives("MEDIA:!" + ("\t" * 30_000))
    assert paths == ["!"]
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"Regex evaluation took {elapsed:.3f}s (expected linear < 0.5s)"
