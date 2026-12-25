"""One retained chat transfer through the CLI; no real hub or profile."""

import hashlib
import io
import json
import os
from types import SimpleNamespace

from agents.cli.nerva import EXIT_AUTH, EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, main

SID = "source_chat"


def document():
    return {"schema_version": 2, "session_id": SID, "scope": "retained_current_history",
            "redacted": True, "turn_count": 1,
            "turns": [{"role": "user", "content": "hello", "agent_id": None,
                       "timestamp": "2026-12-01T00:00:00Z"}],
            "placement": {"archived": True, "pinned": True, "title": "Old chat"}}


def run(args, *, reply=None, url="http://127.0.0.1:8080"):
    calls = []

    class Client:
        def get(self, path):
            calls.append(("GET", path, None))
            return reply if reply is not None else document()

        def post(self, path, body):
            calls.append(("POST", path, body))
            return reply

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"NERVA_HUB_URL": url}, out=out, err=err,
                  inp=io.StringIO(), client_factory=lambda _env: Client())
    code = main(["sessions", *args], context=ctx)
    return SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), calls=calls)


def test_transfer_export_requests_v2_and_projects_only_placement():
    raw = {**document(), "private": "do not print"}
    result = run(["transcript", SID, "--transfer"], reply=raw)
    assert result.code == EXIT_OK and not result.err
    assert json.loads(result.out) == document()
    assert "do not print" not in result.out
    # Asked once more, since the transfer format cannot say that older messages are left out (H640).
    assert result.calls == [("GET", f"/sessions/{SID}/transcript{query}", None) for query in ("?transfer=true", "")]


def test_restore_preview_and_confirm_send_identical_file_bytes(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text(json.dumps(document(), ensure_ascii=False), encoding="utf-8")
    SHA = hashlib.sha256(path.read_bytes()).hexdigest()
    preview = {"preview_sha256": SHA, "source_session_id": SID, "turn_count": 1,
               "title": "Old chat", "archived": True, "pinned": True, "legacy": False, "existing": False}
    first = run(["restore", str(path)], reply=preview)
    assert first.code == EXIT_OK
    assert SHA in first.out and "Old chat" in first.out
    assert first.calls == [("POST", "/sessions/import", {"transcript": path.read_text(encoding="utf-8")})]
    committed = {"session_id": "new_chat", "turn_count": 1, "title": "Old chat",
                 "archived": True, "pinned": True, "existing": False}
    second = run(["restore", str(path), "--confirm", SHA, "--json"], reply=committed)
    assert second.code == EXIT_OK and json.loads(second.out) == committed
    assert second.calls == [("POST", "/sessions/import", {
        "transcript": path.read_text(encoding="utf-8"), "confirm_sha256": SHA})]


def test_restore_refuses_remote_hub_before_reading(tmp_path):
    missing = tmp_path / "missing.json"
    result = run(["restore", str(missing)], url="https://example.test")
    assert result.code == EXIT_AUTH and not result.out and not result.calls


def test_restore_refuses_invalid_confirmation_without_request(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text("{}", encoding="utf-8")
    result = run(["restore", str(path), "--confirm", "short"])
    assert result.code == EXIT_USAGE and not result.out and not result.calls


def test_restore_refuses_nonregular_file_without_request(tmp_path):
    result = run(["restore", str(tmp_path)])
    assert result.code == EXIT_FAILED and not result.out and not result.calls


def test_restore_refuses_oversized_and_linked_files_without_request(tmp_path, monkeypatch):
    large = tmp_path / "large.json"
    large.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    result = run(["restore", str(large)])
    assert result.code == EXIT_FAILED and not result.out and not result.calls
    link = tmp_path / "linked.json"
    small = tmp_path / "small.json"
    small.write_text("{}", encoding="utf-8")
    if os.name == "nt":
        # Windows CI can lack link creation rights. Exercise the same rejection
        # with an ordinary readable file reported as a link by the filesystem.
        link.write_bytes(small.read_bytes())
        original = type(link).is_symlink
        monkeypatch.setattr(type(link), "is_symlink", lambda p: p == link or original(p))
    else:
        link.symlink_to(small)
    result = run(["restore", str(link)])
    assert result.code == EXIT_FAILED and not result.out and not result.calls


def test_restore_does_not_send_a_changed_file_for_confirmation(tmp_path):
    path = tmp_path / "edited.json"
    path.write_text("changed after preview", encoding="utf-8")
    result = run(["restore", str(path), "--confirm", "a" * 64])
    assert result.code == EXIT_FAILED and not result.calls


def test_restore_optional_archive_origin_and_project_status(tmp_path):
    path = tmp_path / "chat.json"
    path.write_text(json.dumps(document(), ensure_ascii=False), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    preview = {
        "preview_sha256": sha,
        "source_session_id": SID,
        "turn_count": 1,
        "title": "Old chat",
        "archived": True,
        "pinned": False,
        "legacy": False,
        "existing": False,
        "archive_origin": "auto_idle",
        "project_id": None,
        "requested_project_id": "board-missing",
        "project_status": "absent",
    }
    first = run(["restore", str(path)], reply=preview)
    assert first.code == EXIT_OK
    assert "origin=auto_idle" in first.out
    assert "project=board-missing (absent, detached)" in first.out
    committed = {
        "session_id": "new_chat",
        "turn_count": 1,
        "title": "Old chat",
        "archived": True,
        "pinned": False,
        "existing": False,
        "archive_origin": "auto_idle",
        "project_id": None,
        "requested_project_id": "board-missing",
        "project_status": "absent",
    }
    second = run(["restore", str(path), "--confirm", sha, "--json"], reply=committed)
    assert second.code == EXIT_OK and json.loads(second.out) == committed

