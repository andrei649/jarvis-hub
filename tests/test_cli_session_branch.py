"""Owner CLI for reviewing and placing retained conversation branches."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_AUTH, EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, main

SID = "source_195"
PROJECT = "workshop_195"
REVISION = "a" * 64
REQUEST = "00000000-0000-4000-8000-000000000195"
SECRET = "PRIVATE_RAW_195"


@pytest.fixture
def hub():
    state = SimpleNamespace(payload=None, status=200, calls=[])

    def opener(request, **_kwargs):
        state.calls.append(request)
        data = json.dumps(state.payload).encode()
        if state.status >= 400:
            raise HTTPError(request.full_url, state.status, SECRET, {}, io.BytesIO(data))
        return io.BytesIO(data)

    state.factory = lambda env: HubClient.from_env(env, opener=opener)
    return state


def run(hub, *args):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"NERVA_HUB_URL": "http://127.0.0.1:8765", "JARVIS_ADMIN_TOKEN": "owner"},
                  client_factory=hub.factory, out=out, err=err, inp=io.StringIO())
    code = main(["sessions", *args], context=ctx)
    return code, out.getvalue(), err.getvalue()


def review():
    return {"session_id": SID, "revision": REVISION, "source": "codex", "project_id": PROJECT,
            "projects": [{"id": PROJECT, "title": "Workshop"}],
            "members": [{"session_id": SID, "project_id": PROJECT},
                        {"session_id": "child_195", "project_id": PROJECT}],
            "turns": [{"turn": 0, "role": "user", "content": "Hello", "agent_id": None,
                       "timestamp": "2026-12-09T10:00:00Z"},
                      {"turn": 3, "role": "assistant", "content": "Redacted answer",
                       "agent_id": "nerva", "timestamp": "2026-12-09T10:01:00Z"}],
            "branch_from": None}


@pytest.mark.parametrize("action", ["branch", "move"])
def test_review_shows_actual_turns_and_affected_members_with_allowlisted_json(hub, action):
    hub.payload = {**review(), "hidden_instructions": SECRET}
    hub.payload["turns"][0]["tool_calls"] = SECRET
    code, out, err = run(hub, action, SID, "--json")
    assert code == EXIT_OK and not err
    assert json.loads(out) == review()
    assert SECRET not in out
    assert [(r.method, r.full_url) for r in hub.calls] == [
        ("GET", f"http://127.0.0.1:8765/sessions/{SID}/branch")]
    hub.calls.clear()
    code, out, err = run(hub, action, SID)
    assert code == EXIT_OK and not err
    assert "child_195" in out and "Workshop" in out
    if action == "branch":
        assert "[0]" in out and "[3]" in out
    assert SECRET not in out


def test_fork_uses_explicit_revision_index_request_and_optional_project(hub):
    hub.payload = {"session_id": "new_195", "source_session_id": SID, "through_turn": 3,
                   "project_id": PROJECT, "turn_count": 2, "existing": False, "secret": SECRET}
    code, out, err = run(hub, "branch", SID, "--through-turn", "3", "--revision", REVISION,
                         "--request-id", REQUEST, "--project-id", PROJECT, "--json")
    assert code == EXIT_OK and not err
    assert json.loads(out) == {key: value for key, value in hub.payload.items() if key != "secret"}
    req = hub.calls[0]
    assert req.method == "POST" and req.full_url.endswith(f"/sessions/{SID}/branch")
    assert json.loads(req.data) == {"revision": REVISION, "through_turn": 3,
                                    "project_id": PROJECT, "request_id": REQUEST}


def test_move_and_detach_send_whole_conversation_target(hub):
    hub.payload = {"session_id": SID, "project_id": None, "moved": 2, "secret": SECRET}
    code, out, err = run(hub, "move", SID, "--revision", REVISION, "--detach", "--json")
    assert code == EXIT_OK and not err and json.loads(out) == {"session_id": SID,
                                                                 "project_id": None, "moved": 2}
    req = hub.calls[0]
    assert req.method == "PUT" and req.full_url.endswith(f"/sessions/{SID}/project")
    assert json.loads(req.data) == {"revision": REVISION, "project_id": None}


def test_review_accepts_deleted_project_and_mixed_member_placements(hub):
    hub.payload = review()
    hub.payload["projects"] = []
    hub.payload["members"][1]["project_id"] = None
    code, out, err = run(hub, "move", SID)
    assert code == EXIT_OK and not err
    assert PROJECT in out and "child_195 (detached)" in out


def test_human_review_does_not_render_terminal_control_sequences(hub):
    hub.payload = review()
    hub.payload["projects"][0]["title"] = "Workshop\x1b[2J"
    hub.payload["turns"][0]["content"] = "Hello\x1b[2J\rnext"
    code, out, err = run(hub, "branch", SID)
    assert code == EXIT_OK and not err and "Hello" in out
    assert "\x1b" not in out and "\r" not in out


def test_a_long_conversation_is_reviewed_page_by_page_and_forked_whole(hub):
    hub.payload = {**review(), "earlier_turns": 150, "next_turn": 260, "incomplete": True}
    hub.payload["turns"] = [{**row, "turn": 160 + at, "images": 1, "tools": 2}
                            for at, row in enumerate(hub.payload["turns"])]
    code, out, err = run(hub, "branch", SID, "--from-turn", "160")
    assert code == EXIT_OK and not err
    assert hub.calls[0].full_url.endswith(f"/sessions/{SID}/branch?from_turn=160")
    assert "150 earlier messages" in out and "--from-turn 60" in out and "--from-turn 260" in out
    assert "1 image · 2 tool calls" in out and "no longer kept" in out and "unmasked text" in out
    code, out, _ = run(hub, "branch", SID, "--from-turn", "160", "--json")
    assert json.loads(out) == hub.payload
    hub.payload = {"session_id": "new_195", "source_session_id": SID, "through_turn": 160, "project_id": None,
                   "turn_count": 151, "existing": False}
    fork = ("--through-turn", "160", "--revision", REVISION, "--request-id", REQUEST)
    code, out, err = run(hub, "branch", SID, *fork)
    assert code == EXIT_OK and "151 retained turns" in out
    calls = len(hub.calls)
    for args in (("--from-turn", "-1"), ("--from-turn", "3", *fork)):
        code, _, err = run(hub, "branch", SID, *args)
        assert code == EXIT_USAGE and "--from-turn" in err and len(hub.calls) == calls


@pytest.mark.parametrize("bad", ["missing_project", "missing_member_project", "too_many_turns"])
def test_malformed_review_fails_closed(hub, bad):
    hub.payload = review()
    if bad == "missing_project":
        del hub.payload["project_id"]
    elif bad == "missing_member_project":
        del hub.payload["members"][0]["project_id"]
    else:
        hub.payload["turns"] = [hub.payload["turns"][0]] * 101
    code, out, err = run(hub, "branch", SID)
    assert code == EXIT_FAILED and not out and err


@pytest.mark.parametrize("args", [
    ("branch", SID, "--through-turn", "3"),
    ("branch", SID, "--through-turn", "3", "--revision", REVISION),
    ("branch", SID, "--through-turn", "-1", "--revision", REVISION, "--request-id", REQUEST),
    ("branch", SID, "--through-turn", "3", "--revision", "bad", "--request-id", REQUEST),
    ("branch", SID, "--through-turn", "3", "--revision", REVISION, "--request-id", "bad"),
    ("move", SID, "--revision", REVISION),
    ("move", SID, "--detach"),
    ("move", SID, "--revision", REVISION, "--detach", "--project-id", PROJECT),
    ("move", "../private"),
])
def test_invalid_arguments_never_contact_hub(hub, args):
    code, out, err = run(hub, *args)
    assert code == EXIT_USAGE and not out and not hub.calls


@pytest.mark.parametrize("action,args", [
    ("branch", ("--through-turn", "3", "--revision", REVISION, "--request-id", REQUEST)),
    ("move", ("--revision", REVISION, "--detach")),
])
def test_mutation_malformed_success_never_claims_completion(hub, action, args):
    hub.payload = {"session_id": SID, "secret": SECRET}
    code, out, err = run(hub, action, SID, *args)
    assert code == EXIT_FAILED and not out and err and SECRET not in err
    assert len(hub.calls) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422, 500, 503])
def test_refused_request_does_not_echo_private_server_error(hub, status):
    hub.status, hub.payload = status, {"detail": SECRET, "error": SECRET}
    code, out, err = run(hub, "branch", SID)
    assert code == (EXIT_AUTH if status in (401, 403) else EXIT_FAILED)
    assert not out and err and SECRET not in err and len(hub.calls) == 1


def test_help_exposes_review_and_mutation_flags():
    from agents.cli.nerva import build_parser

    parser = build_parser()
    assert "branch" in parser.format_help() or "sessions" in parser.format_help()
    sessions = next(a for a in parser._actions if a.dest == "verb").choices["sessions"]
    help_text = sessions.format_help()
    assert "branch" in help_text and "move" in help_text
