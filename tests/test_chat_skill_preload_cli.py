"""H338: CLI skill preload is structured, bounded, and conversation scoped."""

import io

import pytest

from agents.cli import nerva
from agents.cli import repl as R
from agents.cli.nerva import EXIT_USAGE, Context, main
from tests.test_h223_terminal_client import StreamHub
from tests.test_h224_terminal_interaction import FakeHub, _repl


def _script(argv):
    hub = FakeHub({("POST", "/chat"): {"reply": "ok", "session_id": "s1"}})
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, inp=io.StringIO(), out=out, err=err, client_factory=lambda _: hub)
    return main(["chat", *argv], context=ctx), hub.calls, err.getvalue()


def test_scripted_text_sends_canonical_distinct_preloads_without_changing_message():
    code, calls, _ = _script(["-s", "/Alpha,beta", "--skills", "gamma", "  hi  "])
    assert code == 0
    assert calls == [("POST", "/chat", {"message": "  hi  ", "preload_skills": ["alpha", "beta", "gamma"]})]
    assert _script(["hi"])[1][0][2] == {"message": "hi"}


@pytest.mark.parametrize("flags", [
    ["-s", ""], ["-s", "a,"], ["-s", "a", "-s", "/A"],
    ["-s", "bad.name"], ["-s", "1bad"], ["-s", "a/b"],
    ["-s", "a,b,c,d,e,f"], ["-s", "a" * 65],
])
def test_invalid_preload_is_usage_error_without_a_request(flags):
    code, calls, err = _script([*flags, "hi"])
    assert code == EXIT_USAGE and calls == [] and "--skills" in err


@pytest.mark.parametrize("args", [["/help"], ["--image", "x.png", "what?"],
                                      ["-i", "--image", "x.png", "what?"],
                                      ["--clipboard-image", "what?"]])
def test_preload_refuses_scripted_command_and_vision(args):
    code, calls, err = _script(["-s", "alpha", *args])
    assert code == EXIT_USAGE and calls == [] and "--skills" in err


def test_interactive_selection_applies_to_text_and_stream_then_clears_on_switch(tmp_path, monkeypatch):
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, session_id="one", skills=["alpha"])
    hub.answers[("POST", "/chat")] = {"reply": "ok", "session_id": "one"}
    hub.answers[("GET", "/sessions")] = {"sessions": [{"session_id": "one"}, {"session_id": "two"}]}
    repl.local("/preload")
    assert "alpha" in err.getvalue()
    repl.run_turn(R.Outgoing("hi", preload_skills=["alpha"], skills_generation=0))
    assert next(c[2] for c in hub.calls if c[1] == "/chat") == {
        "message": "hi", "session_id": "one", "preload_skills": ["alpha"]}
    repl.local("/switch 2")
    assert repl.skills == [] and "cleared" in err.getvalue()
    repl.run_turn(R.Outgoing("later", preload_skills=["alpha"], skills_generation=0))
    assert [c[2] for c in hub.calls if c[1] == "/chat"] == [
        {"message": "hi", "session_id": "one", "preload_skills": ["alpha"]}]
    assert "was not sent" in err.getvalue()


def test_streamed_turn_keeps_structured_preload(tmp_path, monkeypatch):
    hub = StreamHub([{"type": "start"}, {"type": "end", "text": "ok", "session_id": "one"}])
    repl, *_ = _repl(tmp_path, monkeypatch, hub, skills=["alpha"])
    repl.submit("hi")
    repl.run_turn(repl.queue.popleft())
    assert hub.streamed[0][1] == {"message": "hi", "preload_skills": ["alpha"],
                                  "tool_events": True}


def test_interactive_flag_passes_selection_to_repl(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(nerva, "_is_tty", lambda _: True)
    monkeypatch.setattr(R, "load_readline", lambda: None)
    monkeypatch.setattr(R.Repl, "run", lambda self: seen.update(skills=self.skills) or 0)
    hub = FakeHub()
    ctx = Context(environ={"JARVIS_HOME": str(tmp_path)}, inp=io.StringIO(), out=io.StringIO(),
                  err=io.StringIO(), client_factory=lambda _: hub)
    assert main(["chat", "-i", "-s", "Alpha,beta"], context=ctx) == 0
    assert seen == {"skills": ["alpha", "beta"]}


def test_slash_command_and_image_never_carry_preload(tmp_path, monkeypatch):
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, skills=["alpha"])
    hub.answers[("POST", "/chat")] = {"reply": "ok", "session_id": "one"}
    repl.submit("/help")
    item = repl.queue.popleft()
    repl.run_turn(item)
    assert next(c[2] for c in hub.calls if c[1] == "/chat") == {"message": "/help"}
    assert "without preload" in err.getvalue()
    repl.staged_images.append("staged.png")
    repl.submit("what is this?")
    assert repl.queue.popleft().preload_skills == []
    repl.local("/preload clear")
    assert repl.skills == []


def test_new_drops_selection_before_later_queued_text(tmp_path, monkeypatch):
    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, skills=["alpha"])
    repl.submit("first")
    assert repl.queue[0].preload_skills == ["alpha"]
    repl.submit("/new")
    repl.submit("second")
    assert repl.skills == [] and repl.queue[-1].preload_skills == []
    assert [item.message for item in repl.queue] == ["/new", "second"]
    assert "cleared" in err.getvalue() and "dropped 1 queued" in err.getvalue()


def test_hub_skills_stays_reachable_and_plain_switch_is_quiet(tmp_path, monkeypatch):
    hub = FakeHub({("POST", "/chat"): {"reply": "ok"},
                   ("GET", "/sessions"): {"sessions": [{"session_id": "two"}]}})
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, hub)
    repl.submit("/skills")
    repl.run_turn(repl.queue.popleft())
    assert [call[2] for call in hub.calls if call[1] == "/chat"] == [{"message": "/skills"}]
    before = err.getvalue()
    repl.local("/switch 1")
    assert "preload" not in err.getvalue()[len(before):]


def test_agent_switch_drops_queued_preload(tmp_path, monkeypatch):
    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, skills=["alpha"])
    repl.submit("queued")
    repl.submit("/agent athena")
    assert repl.skills == []
    assert [item.message for item in repl.queue] == ["/agent athena"]
    assert "dropped 1 queued" in err.getvalue()
