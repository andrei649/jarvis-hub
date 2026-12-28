"""H216 — a picture, a sound or a video of an approved folder is shown in the page, told by what it holds.

Through the routes, as the owner's page asks them. That the page comes back by itself after a restart of the hub is
``frontend/e2e/preview-recovery.spec.ts`` (a real hub that is killed and started again).
"""
from __future__ import annotations

import os

import pytest

from agents.core import file_browser as fb
from tests.platform_marks import file_browser_posix
from tests.test_g21_ops_surfaces import ADMIN, USER, client, env  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 60
SHOWN = {
    "photo.png": (PNG, "image/png"),
    "named-as-text.txt": (PNG, "image/png"),
    "photo.jpg": (b"\xff\xd8\xff\xe0" + b"\x00" * 60, "image/jpeg"),
    "moving.gif": (b"GIF89a" + b"\x00" * 60, "image/gif"),
    "photo.webp": (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 60, "image/webp"),
    "said.wav": (b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 60, "audio/wav"),
    "tagged.mp3": (b"ID3\x04\x00" + b"\x00" * 60, "audio/mpeg"),
    "bare.mp3": (b"\xff\xfb\x90\x00" + b"\x00" * 60, "audio/mpeg"),
    "said.opus": (b"OggS\x00\x02" + b"\x00" * 22 + b"OpusHead" + b"\x00" * 60, "audio/ogg"),
    "said.m4a": (b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 60, "audio/mp4"),
    "film.mp4": (b"\x00\x00\x00\x20ftypisom" + b"\x00" * 60, "video/mp4"),
    "film.webm": (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm" + b"\x00" * 60, "video/webm"),
}
NOT_SHOWN = {
    "drawing.svg": b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
    "page.html": b"<!doctype html><script>alert(1)</script>",
    "page.png": b"<!doctype html><script>alert(1)</script>",
    "ID3-notes.txt": b"ID3 tags are described here",
    "utf16.txt": "a text".encode("utf-16"),
    "report.pdf": b"%PDF-1.7\n\x00",
    "photo.heic": b"\x00\x00\x00\x20ftypheic" + b"\x00" * 60,
    "film.mkv": b"\x1a\x45\xdf\xa3\x9f\x42\x82\x88matroska" + b"\x00" * 60,
    "empty.png": b"",
}


def ask(client, env, route: str, name: str, headers=ADMIN):  # noqa: F811
    return client.get(f"/api/files/{route}", headers=headers, params={"root": env.root, "path": name})


@file_browser_posix
def test_a_picture_a_sound_and_a_video_are_shown_as_what_they_hold(env, client):  # noqa: F811
    for name, (data, kind) in SHOWN.items():
        (env.approved / name).write_bytes(data)
        read = ask(client, env, "read", name).json()
        assert (read["media"], read["binary"], read["text"]) == (kind, True, None), name
        shown = ask(client, env, "media", name)
        assert (shown.status_code, shown.content, shown.headers["content-type"]) == (200, data, kind), name
        assert shown.headers["x-content-type-options"] == "nosniff" and shown.headers["cache-control"] == "no-store"
        assert shown.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert shown.headers["content-disposition"] == "inline"
    assert ("file_browser_preview", f"showed {len(PNG)} bytes from share") in env.orch.audit.rows


@file_browser_posix
def test_nothing_that_can_carry_a_script_is_shown_whatever_its_name(env, client):  # noqa: F811
    for name, data in NOT_SHOWN.items():
        (env.approved / name).write_bytes(data)
        assert ask(client, env, "read", name).json()["media"] is None, name
        refused = ask(client, env, "media", name)
        assert (refused.status_code, refused.json()["error"]) == (415, "not_showable"), name


@file_browser_posix
def test_what_the_file_browser_refuses_is_not_shown_either(env, client, monkeypatch):  # noqa: F811
    (env.approved / "photo.png").write_bytes(PNG)
    for headers in ({}, USER):
        assert ask(client, env, "media", "photo.png", headers).status_code in {401, 403}
    (env.outside / "photo.png").write_bytes(PNG)
    os.symlink(env.outside / "photo.png", env.approved / "link.png")
    os.link(env.outside / "photo.png", env.approved / "hard.png")
    for name, reason in {"link.png": "symlink", "hard.png": "hard_link", "../outside/photo.png": "bad_path",
                         "vault/inside.txt": "denied_name", "docs": "not_a_file", "none.png": "not_found"}.items():
        assert ask(client, env, "media", name).json()["error"] == reason, name

    monkeypatch.setattr(fb, "SHOW_BYTES", len(PNG) - 1)
    assert ask(client, env, "read", "photo.png").json()["media"] is None
    assert ask(client, env, "media", "photo.png").json()["error"] == "too_large_to_show"
    assert ask(client, env, "download", "photo.png").status_code == 200


@file_browser_posix
def test_no_descriptor_is_left_open_by_a_refusal(env, client):  # noqa: F811
    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("only Linux lists its open files here")
    (env.approved / "page.html").write_bytes(b"<!doctype html>")
    ask(client, env, "media", "page.html")
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(20):
        ask(client, env, "media", "page.html")
    assert len(os.listdir("/proc/self/fd")) <= before + 2
