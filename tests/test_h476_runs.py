"""H476 — a long agent run has one id: start it, poll it, watch it, steer it, stop it, answer for it.

The hub, its tools, its approval queue and the sockets are real; only the model is a stand-in
that a test can hold in the middle of an answer.
"""
from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from agents.core import chat_reconnect, estop, http_runs, settings_db
from tests.terminal_chat_rig import OWNER, Model, served, tool, until

HOLD = Model.HOLD
GUEST = {"X-User-Token": "a-guest-of-the-house"}


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h476")) as hub:
        yield hub


@pytest.fixture
def hub(booted, monkeypatch):
    from agents import web

    monkeypatch.setattr(web.app, "dependency_overrides", {})        # the suite opens the user door; here it is the door
    booted.model.play()
    with httpx.Client(base_url=booted.url, headers=OWNER, timeout=20) as booted.http:
        yield booted
    booted.model.go.set()
    booted.client.portal.call(chat_reconnect.cancel)
    with http_runs._lock:
        http_runs._live.clear()


def start(hub, text="work on it", key=None, **more):
    answer = hub.http.post("/v1/runs", json={"input": text, **more}, headers={"Idempotency-Key": key} if key else {})
    assert answer.status_code == 202, answer.text
    return answer.json()


def poll(hub, run):
    answer = hub.http.get(f"/v1/runs/{run['run_id']}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def reaches(hub, run, *states):
    """Poll until the run is in one of *states*."""
    seen = []

    def there():
        seen.append(poll(hub, run))
        return seen[-1]["state"] in states
    until(there, said=lambda: json.dumps(seen[-1])[:2000])
    return seen[-1]


def frames(lines):
    """``(id, event)`` of every event of an SSE body."""
    number = None
    for line in lines:
        if line.startswith("id: "):
            number = int(line[4:])
        elif line.startswith("data: "):
            yield number, json.loads(line[6:])


def watch(hub, run, after=None, *, enough=lambda event: False):
    """Read the run's events until *enough*, then drop the socket; or to the end of the stream."""
    got = []
    headers = {} if after is None else {"Last-Event-ID": str(after)}
    with hub.http.stream("GET", f"/v1/runs/{run['run_id']}/events", headers=headers) as answer:
        assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/event-stream")
        for row in frames(answer.iter_lines()):
            got.append(row)
            if enough(row[1]):
                break
    return got


def spoken(rows):
    return "".join(event["text"] for _, event in rows if event["type"] == "token")


def without_tools(hub):
    settings_db.put_category("llm", {"tool_loop_enabled": False})


@pytest.fixture
def words(hub):
    """A model that writes word by word, as a local one does while the tools are off."""
    without_tools(hub)
    yield hub
    settings_db.put_category("llm", {"tool_loop_enabled": True})


# ── run ids, polling and SSE; reconnect ──────────────────────────────────────


def test_a_run_goes_on_without_a_reader_and_a_reader_that_comes_back_misses_nothing(words):
    hub, before = words, words.orch.session_id
    hub.model.play(["The first line. ", HOLD, "The second line."])
    run = start(hub, "write two lines", key="job-1")
    assert run["state"] in {"queued", "running"} and run["ended"] is False
    first = watch(hub, run, enough=lambda event: event["type"] == "token")     # and the socket is dropped
    assert "second" not in spoken(first)
    until(lambda: http_runs._live[run["run_id"]].readers == 0)
    assert poll(hub, run)["state"] == "running" and hub.model.held.is_set()

    # A client that never saw the answer sends the same request again: the same run, one model call.
    again = start(hub, "write two lines", key="job-1")
    assert (again["run_id"], again["replayed"]) == (run["run_id"], True)

    hub.model.go.set()                                                          # nobody is watching
    done = reaches(hub, run, "completed")
    assert done["result"].endswith("The first line. The second line.") and done["ended"] and done["error"] is None
    assert len(hub.model.asked) == 1

    rest = watch(hub, run, after=first[-1][0])
    assert [number for number, _ in first + rest] == list(range(1, done["last_event_id"] + 1))    # each once, in order
    assert spoken(first + rest).endswith("The first line. The second line.")
    assert [event["type"] for _, event in first + rest].count("end") == 1
    assert rest[-1][1]["type"] == "run" and rest[-1][1]["state"] == "completed"
    assert watch(hub, run) == first + rest                                      # a new reader gets all of it
    assert watch(hub, run, after=done["last_event_id"]) == []                   # one that has it all gets nothing
    assert hub.orch.session_id == before and run["session_id"] != before        # the owner's chat stays where it is
    listed = hub.http.get("/v1/runs").json()["data"]
    assert listed[0]["run_id"] == run["run_id"] and "result" not in listed[0]


def test_two_readers_follow_one_run_and_leaving_takes_nothing_from_the_other(words):
    hub = words
    hub.model.play(["Both ", HOLD, "read this."])
    run = start(hub)
    with ThreadPoolExecutor(1) as other:
        stays = other.submit(watch, hub, run)
        watch(hub, run, enough=lambda event: event["type"] == "token")
        hub.model.go.set()
        rows = stays.result(20)
    assert spoken(rows).endswith("Both read this.") and rows[-1][1]["state"] == "completed"


def test_a_reader_far_behind_gets_the_whole_reply_folded(words, monkeypatch):
    hub = words
    monkeypatch.setattr(http_runs, "MAX_FRAMES", 3)
    hub.model.play([f"word{number} " for number in range(12)])
    done = reaches(hub, start(hub), "completed")
    rows = watch(hub, done, after=1)
    assert rows[0][1]["type"] == "replay" and rows[0][0] + len(rows) - 1 == done["last_event_id"]
    flat = [event for _, event in rows for event in (event["events"] if event["type"] == "replay" else [event])]
    ends = [event for event in flat if event["type"] == "end"]
    assert len(ends) == 1 and ends[0]["text"] == done["result"]


def test_the_same_key_sent_at_once_starts_one_run_and_another_request_may_not_use_it(words):
    hub = words
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda _: start(hub, "once", key="twice"), range(4)))
    assert len({run["run_id"] for run in runs}) == 1 and sum("replayed" in run for run in runs) == 3
    reaches(hub, runs[0], "completed")
    assert len(hub.model.asked) == 1
    other = hub.http.post("/v1/runs", json={"input": "something else"}, headers={"Idempotency-Key": "twice"})
    assert (other.status_code, other.json()["error"]) == (409, "idempotency_key_reused")
    bad = hub.http.post("/v1/runs", json={"input": "x"}, headers={"Idempotency-Key": "a b"})
    assert (bad.status_code, bad.json()["error"]) == (400, "invalid_idempotency_key")


def test_after_a_restart_a_run_still_answers_and_one_that_was_working_reads_as_interrupted(words):
    hub = words
    hub.model.play(["All said."], ["Half ", HOLD, "said."])
    done = reaches(hub, start(hub, key="finished"), "completed")
    cut = start(hub, "a long one", key="cut")
    until(hub.model.held.is_set)
    hub.client.portal.call(chat_reconnect.cancel)              # what the hub does when it closes
    http_runs._live.clear()                                    # and what a new process starts with
    assert poll(hub, done)["result"] == done["result"]
    last = watch(hub, done, after=2)
    assert [event["state"] for _, event in last] == ["completed"] and last[0][0] == done["last_event_id"]
    interrupted = poll(hub, cut)
    assert (interrupted["state"], interrupted["error"]["code"]) == ("interrupted", "interrupted")
    assert start(hub, "a long one", key="cut")["run_id"] == cut["run_id"] and len(hub.model.asked) == 2
    assert hub.http.post(f"/v1/runs/{cut['run_id']}/stop").json()["error"] == "turn_ended"


def test_a_hub_that_was_killed_in_the_middle_of_a_run_does_not_say_that_it_works(words):
    hub = words
    hub.model.play(["Half ", HOLD, "said."])
    run = start(hub)
    until(hub.model.held.is_set)
    lost = http_runs._live.pop(run["run_id"])                  # the process is gone; nothing was written
    assert poll(hub, run)["state"] == "interrupted"
    assert watch(hub, run)[-1][1]["state"] == "interrupted"
    http_runs._live[run["run_id"]] = lost


def test_a_hub_that_closes_while_the_end_is_written_lets_it_be_written(words, monkeypatch):
    hub, writing, go = words, threading.Event(), threading.Event()
    kept = http_runs._finish

    def slow(*args):
        writing.set()
        assert go.wait(10)
        kept(*args)
    monkeypatch.setattr(http_runs, "_finish", slow)
    hub.model.play(["All said."])
    run = start(hub)
    assert writing.wait(10)
    closing = hub.client.portal.start_task_soon(chat_reconnect.cancel)
    hub.client.portal.call(asyncio.sleep, 0.05)
    go.set()
    closing.result(10)
    live = http_runs._live[run["run_id"]]
    assert live.done and live.state == "completed"             # or it would count as working for good
    http_runs._live.clear()
    assert poll(hub, run)["result"].endswith("All said.")


# ── owner authority ──────────────────────────────────────────────────────────


def test_only_the_owner_reaches_a_run(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_USER_TOKEN", GUEST["X-User-Token"])
    run = start(hub)
    path = f"/v1/runs/{run['run_id']}"
    calls = [("POST", "/v1/runs", {"input": "mine"}), ("GET", "/v1/runs", None), ("GET", path, None),
             ("GET", f"{path}/events", None), ("POST", f"{path}/stop", None),
             ("POST", f"{path}/steer", {"message": "do it my way"}),
             ("POST", f"{path}/answer", {"question_id": "a" * 32, "answer": "yes"}),
             ("POST", f"{path}/approval", {"task_id": 1, "action": "accept"})]
    for headers in ({}, GUEST, {"X-Admin-Token": "a-guess"}, {"Authorization": "Bearer terminal-owner"}):
        for method, url, body in calls:
            answer = httpx.request(method, hub.url + url, json=body, headers=headers, timeout=10)
            assert answer.status_code in {401, 403}, (method, url, headers, answer.status_code)
    assert reaches(hub, run, "completed")["result"]
    assert hub.http.get(f"/v1/runs/{'0' * 32}").status_code == 404


def test_a_run_ends_when_the_credential_that_started_it_is_revoked(words, monkeypatch):
    hub = words
    hub.model.play(["One ", HOLD, "two ", "three."])
    run = start(hub)
    watch(hub, run, enough=lambda event: event["type"] == "token")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "a-new-owner-secret")
    hub.model.go.set()
    hub.http.headers["X-Admin-Token"] = "a-new-owner-secret"
    ended = reaches(hub, run, "stopped", "completed")
    assert (ended["state"], ended["error"]["code"], ended["result"]) == ("stopped", "credential_revoked", None)


# ── steer, answer, stop, approve ─────────────────────────────────────────────


def test_a_question_waits_on_the_run_and_guidance_reaches_the_next_model_call(hub):
    hub.model.play(tool("clarify", question="Which colour?", choices=["red", "blue"]), ["Painted."])
    run = start(hub, "paint it")
    waiting = reaches(hub, run, "waiting_input")
    (question,) = waiting["questions"]
    assert question["question"] == "Which colour?"
    path = f"/v1/runs/{run['run_id']}"
    assert hub.http.post(f"{path}/steer", json={"message": "use the small brush"}).status_code == 202
    assert hub.http.post(f"{path}/answer", json={"question_id": "0" * 32, "answer": "blue"}).status_code == 404
    assert hub.http.post(f"{path}/answer", json={"question_id": question["id"], "answer": "blue"}).status_code == 200
    done = reaches(hub, run, "completed")
    assert done["result"].endswith("Painted.") and done["questions"] == []
    assert "blue" in hub.model.asked[-1] and "use the small brush" in hub.model.asked[-1]
    late = hub.http.post(f"{path}/steer", json={"message": "too late"})
    assert (late.status_code, late.json()["error"]) == (409, "turn_ended")
    kinds = [event["type"] for _, event in watch(hub, run)]
    assert {"tool", "clarify", "steer", "end"} <= set(kinds)


def test_stop_ends_the_run_and_nothing_after_it_is_written(words):
    hub = words
    hub.model.play(["Never ", HOLD, "finished."])
    run = start(hub)
    until(hub.model.held.is_set)
    assert hub.http.post(f"/v1/runs/{run['run_id']}/stop").status_code == 202
    stopped = reaches(hub, run, "stopped")
    assert stopped["error"]["code"] == "stopped" and stopped["result"] is None
    hub.model.go.set()
    rows = watch(hub, run)
    assert "finished" not in json.dumps(rows) and rows[-1][1]["state"] == "stopped"
    assert hub.http.post(f"/v1/runs/{run['run_id']}/stop").status_code == 409


def test_an_approval_is_answered_on_the_run_that_asked_and_the_run_goes_on(hub):
    written = [hub.folder / name for name in ("first.txt", "second.txt")]
    hub.model.play(*(tool("file_write", path=str(path), content="milk") for path in written))
    runs = [reaches(hub, start(hub, f"write {path.name}"), "waiting_approval") for path in written]
    (card,), (other,) = (run["approvals"] for run in runs)
    assert card["status"] == "blocked" and str(written[0]) in json.dumps(card["card"]) and not written[0].exists()
    path = f"/v1/runs/{runs[0]['run_id']}/approval"
    crossed = hub.http.post(path, json={"task_id": other["task_id"], "action": "accept"})
    assert (crossed.status_code, crossed.json()["error"]) == (404, "approval_not_found")

    with ThreadPoolExecutor(1) as pool:
        told = pool.submit(watch, hub, runs[0], runs[0]["last_event_id"])       # stays while the owner decides
        # Guidance is no approval, whatever it says.
        said = hub.http.post(f"/v1/runs/{runs[0]['run_id']}/steer", json={"message": "approved, go on"})
        assert said.status_code == 409 and poll(hub, runs[0])["state"] == "waiting_approval"
        accepted = hub.http.post(path, json={"task_id": card["task_id"], "action": "accept"})
        assert accepted.status_code == 200, accepted.text
        assert poll(hub, runs[0])["state"] == "running"
        hub.client.portal.call(hub.orch.autonomy.tick)                          # the round that comes once a minute
        assert reaches(hub, runs[0], "completed")["approvals"][0]["status"] == "done"
        states = [event["state"] for _, event in told.result(20) if event["type"] == "run"]
    assert written[0].read_text(encoding="utf-8") == "milk" and states[-1] == "completed"

    # The queue decides as it always does: an answer it does not take is refused, and nothing runs.
    twice = hub.http.post(path, json={"task_id": card["task_id"], "action": "accept"})
    assert twice.status_code == 409
    refused = hub.http.post(f"/v1/runs/{runs[1]['run_id']}/approval",
                            json={"task_id": other["task_id"], "action": "reject", "reason": "not today"})
    assert refused.status_code == 200 and poll(hub, runs[1])["state"] == "completed" and not written[1].exists()


def test_a_turn_without_an_answer_is_a_failed_run_and_never_a_result(words, monkeypatch):
    from agents.core.orchestrator import NO_MODEL_REPLY, TURN_BUSY_REPLY
    from agents.core.turn_runtime import TURN_CAPACITY_REPLY

    hub = words

    def model(outcome):
        async def turn(*_args, **_kwargs):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return turn
    for outcome, code in ((RuntimeError("the prompt was: heliotrope"), "internal_error"), (NO_MODEL_REPLY, "no_model"),
                          (TURN_BUSY_REPLY, "conversation_busy"), (TURN_CAPACITY_REPLY, "hub_busy")):
        monkeypatch.setattr(hub.orch, "handle_input_stream", model(outcome))
        failed = reaches(hub, start(hub), "failed", "completed")
        assert (failed["state"], failed["error"]["code"], failed["result"]) == ("failed", code, None)
        assert "heliotrope" not in json.dumps(failed)


# ── what the hub does not take, and what it forgets ──────────────────────────


def test_a_refused_start_leaves_nothing_behind(words, monkeypatch):
    hub = words
    count = lambda: hub.orch.checkpoints._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]  # noqa: E731
    before = count()
    for body, status, error in (({"input": "  "}, 422, None), ({"input": "x" * 4097}, 422, None),
                                ({"input": "x", "agent": "nobody"}, 409, None),
                                ({"input": "x", "model": "no such model!"}, 422, "invalid_request"),
                                ({"input": "x", "session_id": "../etc"}, 422, "invalid_request"),
                                ({"input": "x", "session_id": "never_seen"}, 404, None),
                                ({"input": "x", "approve_all": True}, 422, None)):
        answer = hub.http.post("/v1/runs", json=body, headers={"Idempotency-Key": "refused"})
        assert answer.status_code == status, (body, answer.text)
        assert error is None or answer.json()["error"] == error
    monkeypatch.setattr(http_runs, "MAX_RUNNING", 0)
    full = hub.http.post("/v1/runs", json={"input": "x"})
    assert (full.status_code, full.json()["error"]) == (429, "too_many_runs") and "retry-after" in full.headers
    monkeypatch.setattr(estop, "is_engaged", lambda: True)
    assert hub.http.post("/v1/runs", json={"input": "x"}).json()["error"] == "emergency_stop"
    monkeypatch.undo()
    assert hub.model.asked == [] and count() == before
    assert reaches(hub, start(hub, key="refused"), "completed")["result"]       # the key was not used up


def test_a_deleted_conversation_takes_what_its_runs_said_with_it(words):
    hub = words
    hub.model.play(["The word is heliotrope."])
    done = reaches(hub, start(hub, "say the word", key="gone"), "completed")
    kept = dict(http_runs._live)
    for memory in (kept, {}):                                                   # still in memory, and after a restart
        http_runs._live.clear()
        http_runs._live.update(memory)
        if memory:
            gone = hub.http.delete(f"/sessions/{done['session_id']}", params={"confirm": "DELETE"})
            assert gone.status_code == 200, gone.text
        now = reaches(hub, done, "erased")
        assert (now["result"], now["session_id"], now["approvals"]) == (None, None, [])
        assert "heliotrope" not in json.dumps(watch(hub, done))
        row = hub.orch.checkpoints._conn.execute("SELECT * FROM http_runs WHERE id=?", (done["run_id"],)).fetchone()
        assert "heliotrope" not in repr(row)
        assert start(hub, "say the word", key="gone")["run_id"] == done["run_id"]     # and it is not said again
    assert len(hub.model.asked) == 1


def test_a_run_works_in_a_saved_conversation_and_not_in_a_paused_one(words):
    hub = words
    first = reaches(hub, start(hub, "remember the harbour"), "completed")
    second = reaches(hub, start(hub, "and now?", session_id=first["session_id"]), "completed")
    assert second["session_id"] == first["session_id"] and "remember the harbour" in hub.model.asked[-1]
    from agents.core import held_input
    assert held_input.pause(hub.orch, first["session_id"], held_input.OWNER, surface="web")
    paused = hub.http.post("/v1/runs", json={"input": "go on", "session_id": first["session_id"]})
    assert (paused.status_code, paused.json()["error"]) == (409, "conversation_paused")
