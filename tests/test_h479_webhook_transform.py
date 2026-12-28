"""H479: a hook's own Python script decides what a delivery becomes, or that it is ignored.

The deliveries go through the real route of a real hub. The script runs through the hub's own
Docker argv, in the hub's own wrapper; only the container is a process of this computer, except in
the last test, which needs a Docker daemon and says so when there is none.
"""
import asyncio
import hashlib
import io
import json
import os
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from agents.core import estop, webhook_transform
from agents.core.acquisition.sandbox_profile import DockerSandboxRunner
from agents.core.security.taint import is_tainted
from agents.core.webhooks import WebhookStore, compute_signature
from tests.test_h10_8_webhooks import _ADMIN, _action_events, _hook

BUILDS = """
import json, sys
delivery = json.load(sys.stdin)
build = delivery["payload"]
if build["status"] == "ok":
    sys.exit(0)
print(f"Build {build['id']} failed on {build['branch']} ({delivery['event']})")
"""


class FakeDocker:
    """Runs the argv the hub hands to Docker, without the container around it."""

    def __init__(self):
        self.argvs, self.failure, self.hold = [], None, None

    def runs(self):
        """The runs that were deliveries or tests: a check on save reads no delivery."""
        return [argv for argv in self.argvs if argv[1] == "run"]

    async def spawn(self, *argv, **pipes):
        self.argvs.append(list(argv))
        if self.failure is not None:
            if isinstance(self.failure, Exception):
                raise self.failure
            code, text = self.failure
            script = f"import sys; sys.stdin.buffer.read(); sys.stderr.write({text!r}); sys.exit({code})"
            return await asyncio.create_subprocess_exec(sys.executable, "-c", script, **pipes)
        if self.hold is not None:
            await asyncio.to_thread(self.hold.wait, 20)
        inside = argv[argv.index("python") + 1:]
        return await asyncio.create_subprocess_exec(sys.executable, *inside, **pipes)


@pytest.fixture(scope="module")
def booted():
    from agents import web

    with TestClient(web.app) as client:
        yield client


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(webhook_transform, "RUNNER", DockerSandboxRunner(
        timeout_seconds=20, max_output_bytes=webhook_transform.ANSWER_BYTES, spawn=fake.spawn,
        kill_container=lambda name: None))
    return fake


@pytest.fixture
def hub(booted, docker, monkeypatch, tmp_path):
    """The hub with a hook store of its own, a recording audit log and a recording agent."""
    from types import SimpleNamespace

    from agents import web
    from agents.core.app_state import get_orch
    from agents.core.routers import webhooks as router

    monkeypatch.setattr(web, "ADMIN_TOKEN", "test-admin-secret")
    monkeypatch.setattr(router, "_webhook_store", WebhookStore(path=tmp_path / "wh.json"))
    orch = get_orch()
    events, turns = [], []

    async def handle_input(text, **_kwargs):
        turns.append(text)
        return "done"

    monkeypatch.setattr(orch, "audit", SimpleNamespace(log=events.append))
    monkeypatch.setattr(orch, "handle_input", handle_input)
    return SimpleNamespace(client=booted, orch=orch, events=events, turns=turns, docker=docker, router=router)


def _post(hub, hook, body, **headers):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    if hook.get("signed"):
        sign = {"X-Signature-256": compute_signature(hook["signing_secret"], raw)}
    else:
        sign = {"X-Webhook-Token": hook["token"]}
    return hub.client.post(f"/api/webhooks/{hook['id']}", content=raw,
                           headers={**sign, "X-Webhook-Event": "build", **headers})


def _listed(hub, hook):
    return next(row for row in hub.client.get("/api/webhooks", headers=_ADMIN).json()["webhooks"]
                if row["id"] == hook["id"])


def _patch(hub, hook, **change):
    return hub.client.patch(f"/api/webhooks/{hook['id']}", json=change, headers=_ADMIN)


OK, BAD = {"id": 7, "status": "ok", "branch": "main"}, {"id": 8, "status": "failed", "branch": "main"}


# ── drop ─────────────────────────────────────────────────────────────────────────

def test_a_silent_transform_drops_the_delivery_and_no_turn_runs(hub):
    hook = _hook(hub.client, transform=BUILDS)
    dropped = _post(hub, hook, OK)
    assert dropped.status_code == 202 and dropped.json() == {"ok": True, "filtered": True}
    assert hub.turns == []
    row = _listed(hub, hook)
    assert (row["filtered"], row["calls"]) == (1, 0) and row["last_filtered_rule"] == "the transform printed nothing"
    assert "last_delivery" not in row


@pytest.mark.parametrize("script, why", [
    ("print('  \\n\\t ')", "the transform printed nothing"),
    ("print('\\u200b\\u2060')", "the transform printed nothing"),
    ("print(' [silent] ')", "the transform answered [SILENT]"),
    ("print('half an answer'); raise SystemExit(3)", "the transform ended with exit code 3"),
    ("import json, sys; print('x'); json.load(sys.stdin)['payload']['none']",
     "the transform ended with exit code 1: KeyError: 'none'"),
    ("import sys; sys.exit('not a build of ours')", "the transform ended with exit code 1: not a build of ours"),
], ids=["blank", "invisible", "silent", "exit-3", "exception", "exit-text"])
def test_blank_output_the_silence_marker_and_a_nonzero_exit_each_drop_it(hub, script, why):
    hook = _hook(hub.client, transform=script, deliver="telegram", deliver_only=True)
    assert _post(hub, hook, BAD).json() == {"ok": True, "filtered": True}      # the sender is not told why
    row = _listed(hub, hook)
    assert row["filtered"] == 1 and row["last_filtered_rule"] == why
    assert hub.turns == [] and row["calls"] == 0 and "last_delivery" not in row


def test_a_text_that_only_mentions_the_marker_is_delivered(hub):
    hook = _hook(hub.client, transform="print('silent')\nprint('[SILENT]')\nprint('is what the log says')")
    assert _post(hub, hook, BAD).status_code == 200
    assert hub.turns == ["silent\n[SILENT]\nis what the log says"]


# ── delivery ─────────────────────────────────────────────────────────────────────

def test_a_kept_delivery_reaches_the_agent_once_as_the_text_the_script_printed(hub):
    hook = _hook(hub.client, transform=BUILDS, signed=True)
    kept = _post(hub, hook, BAD)
    assert kept.status_code == 200 and kept.json()["ok"] is True and kept.json()["response"] == "done"
    assert hub.turns == ["Build 8 failed on main (build)"] and is_tainted(hub.turns[0])
    row = _listed(hub, hook)
    assert (row["filtered"], row["calls"]) == (0, 1) and row["last_delivery"]["ok"] is True


def test_deliver_only_sends_what_the_script_printed_and_runs_no_agent(hub, monkeypatch):
    from agents.core.channels import outbound
    from agents.core.routers import webhooks as router

    sent = []

    async def send(orch, channel, body, **kwargs):
        sent.append((channel, str(body)))
        return {"ok": True}

    monkeypatch.setattr(outbound, "send_to_target", send)
    monkeypatch.setattr(router, "_quiet_hours", lambda orch: False)
    hook = _hook(hub.client, transform=BUILDS, deliver="telegram", deliver_only=True)
    assert _post(hub, hook, BAD).json()["delivery"] == {"channel": "telegram", "ok": True}
    assert sent == [("telegram", "Build 8 failed on main (build)")] and hub.turns == []


def test_the_script_reads_the_payload_the_event_and_the_text_the_template_made(hub):
    script = "import sys, json; d = json.load(sys.stdin); print(json.dumps([sorted(d), d['text'], d['payload']], ensure_ascii=False))"
    hook = _hook(hub.client, transform=script, prompt="{event}: {id}")
    assert _post(hub, hook, {"id": "șapte ✓", "odd": "\ud800"}).status_code == 200
    assert json.loads(hub.turns[0]) == [["event", "payload", "text"], "build: șapte ✓", {"id": "șapte ✓", "odd": "\ufffd"}]
    hub.turns.clear()
    assert _post(hub, hook, b"plain words, not JSON").status_code == 200
    assert json.loads(hub.turns[0])[2] == "plain words, not JSON"


def test_a_template_that_renders_nothing_still_lets_the_script_read_the_payload(hub):
    hook = _hook(hub.client, transform=BUILDS, prompt="{nothing.here}")
    assert _post(hub, hook, BAD).status_code == 200 and hub.turns == ["Build 8 failed on main (build)"]


def test_the_event_list_and_the_rules_are_read_first_and_start_no_container(hub):
    hook = _hook(hub.client, transform=BUILDS, events=["build"],
                 filter=[{"path": "branch", "op": "eq", "value": "main"}])
    saved = len(hub.docker.runs())
    assert "skipped" in _post(hub, hook, BAD, **{"X-Webhook-Event": "push"}).json()
    assert _post(hub, hook, {**BAD, "branch": "dev"}).json() == {"ok": True, "filtered": True}
    assert len(hub.docker.runs()) == saved
    assert _post(hub, hook, BAD).status_code == 200 and len(hub.docker.runs()) == saved + 1


# ── retry ────────────────────────────────────────────────────────────────────────

def _fail_no_daemon(hub):
    hub.docker.failure = (125, "docker: Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")


def test_a_transform_that_could_not_run_is_retried_and_then_delivered_once(hub):
    hook = _hook(hub.client, transform=BUILDS)
    _fail_no_daemon(hub)
    first = _post(hub, hook, BAD, **{"Idempotency-Key": "build-8"})
    assert first.status_code == 503 and first.headers["retry-after"]
    assert first.json() == {"ok": False, "error": "the webhook's transform could not run; try again"}
    row = _listed(hub, hook)
    assert hub.turns == [] and (row["filtered"], row["calls"]) == (0, 0)
    assert row["last_delivery"]["ok"] is False and "Docker is not running" in row["last_delivery"]["reason"]

    hub.docker.failure = None
    assert _post(hub, hook, BAD, **{"Idempotency-Key": "build-8"}).status_code == 200
    assert _post(hub, hook, BAD, **{"Idempotency-Key": "build-8"}).status_code == 200      # a third time: kept
    assert hub.turns == ["Build 8 failed on main (build)"] and _listed(hub, hook)["calls"] == 1


def test_a_dropped_delivery_sent_again_under_its_key_does_not_run_the_script_again(hub):
    hook = _hook(hub.client, transform=BUILDS)
    assert _post(hub, hook, OK, **{"Idempotency-Key": "build-7"}).status_code == 202
    runs = len(hub.docker.runs())
    again = _post(hub, hook, OK, **{"Idempotency-Key": "build-7"})
    assert again.status_code == 202 and again.json()["filtered"] is True
    assert len(hub.docker.runs()) == runs and _listed(hub, hook)["filtered"] == 1


def test_githubs_redeliver_reads_a_dropped_delivery_with_the_new_script(hub):
    hook = _hook(hub.client, transform=BUILDS)
    assert _post(hub, hook, OK, **{"X-GitHub-Delivery": "gh-1"}).status_code == 202
    assert _patch(hub, hook, transform="print('every build')").status_code == 200
    assert _post(hub, hook, OK, **{"X-GitHub-Delivery": "gh-1"}).status_code == 200
    assert hub.turns == ["every build"]


#: The container is Linux whatever this computer is; elsewhere abort() is an exit code, not a signal.
_KILLED = [("import os; print('half', flush=True); os.abort()", "was stopped by signal")] if os.name == "posix" else []


@pytest.mark.parametrize("script, why", [
    ("import time\nprint('late', flush=True)\ntime.sleep(60)", "ran longer than"),
    (f"print('x' * {webhook_transform.MAX_OUTPUT + 1})", "printed more than"),
    ("import sys; sys.stdout.buffer.write(b'caf\\xe9')", "not UTF-8"),
    ("print('half', flush=True); raise MemoryError", "ran out of memory"),
    *_KILLED,
])
def test_an_answer_that_is_not_whole_is_neither_delivered_nor_dropped(hub, monkeypatch, script, why):
    monkeypatch.setattr(webhook_transform, "RUN_SECONDS", 0.6 if "sleep" in script else 10.0)
    hook = _hook(hub.client, transform=script)
    assert _post(hub, hook, BAD).status_code == 503
    row = _listed(hub, hook)
    assert why in row["last_delivery"]["reason"] and row["filtered"] == 0 and hub.turns == []


def test_a_docker_that_never_answers_is_a_503_and_gives_the_place_back(hub, monkeypatch):
    """The program ``docker`` hangs, for the run and for the kill after it (a paused Docker Desktop)."""
    from agents.core.acquisition import sandbox_profile

    hook = _hook(hub.client, transform=BUILDS)
    working, start = webhook_transform.RUNNER, asyncio.create_subprocess_exec

    async def hangs(*argv, **pipes):
        return await start(sys.executable, "-c", "import time; time.sleep(20)", **pipes)

    async def program(*argv, **pipes):
        return await (hangs if argv[0] == "docker" else start)(*argv, **pipes)

    monkeypatch.setattr(sandbox_profile, "KILL_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", program)
    monkeypatch.setattr(webhook_transform, "RUNNER", DockerSandboxRunner(timeout_seconds=0.2, spawn=hangs))
    begun = time.monotonic()
    for _ in range(webhook_transform.MAX_RUNNING + 1):
        assert _post(hub, hook, BAD).status_code == 503
        assert "did not finish" in _listed(hub, hook)["last_delivery"]["reason"]
        assert time.monotonic() - begun < 15
    monkeypatch.setattr(webhook_transform, "RUNNER", working)
    assert _post(hub, hook, BAD).status_code == 200 and hub.turns == ["Build 8 failed on main (build)"]


def test_the_emergency_stop_holds_the_script_and_a_later_retry_runs_it(hub):
    hook = _hook(hub.client, transform=BUILDS)
    runs = len(hub.docker.runs())
    estop.engage("test")
    try:
        assert _post(hub, hook, BAD).status_code == 503
        assert "emergency stop" in _listed(hub, hook)["last_delivery"]["reason"]
        assert len(hub.docker.runs()) == runs
    finally:
        estop.disengage()
    assert _post(hub, hook, BAD).status_code == 200 and len(hub.turns) == 1


@pytest.mark.parametrize("mode, status", [("ask", 200), ("auto", 200), ("off", 503)])
def test_an_approval_mode_that_asks_does_not_hold_the_saved_script_and_one_that_is_off_does(hub, monkeypatch, mode, status):
    policy = hub.orch.autonomy.policy
    monkeypatch.setattr(policy, "mode", mode)
    monkeypatch.setattr(policy, "agent_modes", {})
    hook = _hook(hub.client, transform=BUILDS)
    runs = len(hub.docker.runs())
    assert _post(hub, hook, BAD).status_code == status
    assert len(hub.docker.runs()) - runs == len(hub.turns) == (status == 200)


@pytest.mark.parametrize("change", [
    lambda hub, hook: _patch(hub, hook, enabled=False),
    lambda hub, hook: _patch(hub, hook, deliver="telegram"),
    lambda hub, hook: hub.client.delete(f"/api/webhooks/{hook['id']}", headers=_ADMIN),
], ids=["switched-off", "moved", "deleted"])
def test_a_hook_changed_or_deleted_while_its_script_runs_delivers_nothing(hub, change):
    hook = _hook(hub.client, transform=BUILDS)
    hub.docker.hold = threading.Event()
    runs = len(hub.docker.runs())
    answers = []
    sender = threading.Thread(target=lambda: answers.append(_post(hub, hook, BAD)))
    sender.start()
    deadline = time.monotonic() + 15
    while len(hub.docker.runs()) == runs and time.monotonic() < deadline:
        time.sleep(0.01)
    assert change(hub, hook).status_code == 200
    hub.docker.hold.set()
    sender.join(20)
    assert answers[0].status_code == 503 and hub.turns == []


def test_at_most_two_scripts_run_at_once_and_one_that_waits_too_long_is_told_to_retry(hub, monkeypatch):
    monkeypatch.setattr(webhook_transform, "WAIT_SECONDS", 0.3)
    hook = _hook(hub.client, transform=BUILDS)
    runs = len(hub.docker.runs())
    hub.docker.hold = threading.Event()
    answers = []
    senders = [threading.Thread(target=lambda: answers.append(_post(hub, hook, BAD).status_code)) for _ in range(3)]
    for sender in senders:
        sender.start()
    deadline = time.monotonic() + 15
    while not answers and time.monotonic() < deadline:
        time.sleep(0.01)
    assert answers == [503] and len(hub.docker.runs()) == runs + 2
    hub.docker.hold.set()
    for sender in senders:
        sender.join(20)
    assert sorted(answers) == [200, 200, 503] and len(hub.turns) == 2


# ── scope ────────────────────────────────────────────────────────────────────────

def test_the_container_gets_no_network_no_folder_and_no_delivery_in_its_command(hub):
    hook = _hook(hub.client, transform=BUILDS)
    _post(hub, hook, {**BAD, "branch": "branch-only-in-the-payload"})
    argv = hub.docker.runs()[-1]
    text = " ".join(argv)
    for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--user 65532:65532", "--pull never", "--log-driver none", "--rm"):
        assert flag in text
    assert not {"-v", "--volume", "--mount", "--privileged", "-e", "--env-file"} & set(argv)
    assert "branch-only-in-the-payload" not in text and "failed on" not in text


def test_a_transform_is_saved_only_when_this_computer_can_run_it(hub):
    def refused(code=503, **body):
        answer = hub.client.post("/api/webhooks", json={"target": "jarvis", **body}, headers=_ADMIN)
        assert answer.status_code == code and hub.client.get("/api/webhooks", headers=_ADMIN).json()["webhooks"] == []
        return answer.json()["error"] if code != 422 or "error" in answer.json() else str(answer.json())

    hub.docker.failure = FileNotFoundError("docker")
    assert "Docker is not installed" in refused(transform=BUILDS)
    _fail_no_daemon(hub)
    assert "Docker is not running" in refused(transform=BUILDS)
    hub.docker.failure = (126, "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock")
    assert "may not use Docker" in refused(transform=BUILDS)
    hub.docker.failure = (125, "docker: Error response from daemon: No such image: python:3.12-slim")
    assert "docker pull python:3.12-slim" in refused(transform=BUILDS)
    hub.docker.failure = None
    assert "line 2" in refused(422, transform="import sys\nprint('open'")
    assert "8192 bytes" in refused(422, transform="#" * 8193)
    assert "github_review" in refused(422, transform=BUILDS, signed=True, deliver="github_review", repo="o/r")


def test_a_saved_transform_is_shown_changed_and_removed_and_each_change_is_on_record(hub):
    hook = _hook(hub.client, transform=BUILDS)
    digest = hashlib.sha256(BUILDS.encode()).hexdigest()
    row = _listed(hub, hook)
    assert row["transform"] == BUILDS and row["transform_sha256"] == digest
    store = hub.router._get_webhook_store()
    assert WebhookStore(path=store.path).get(hook["id"])["transform"] == BUILDS        # after a restart too
    assert f"transform=sha256:{digest[:16]}" in _action_events(hub.events)[-1].content_preview

    hub.docker.failure = FileNotFoundError("docker")
    assert _patch(hub, hook, transform="print(1)").status_code == 503 and _listed(hub, hook)["transform"] == BUILDS
    assert _patch(hub, hook, transform=BUILDS, description="same script").status_code == 200       # not run again
    assert _patch(hub, hook, transform="").status_code == 200                                       # removing needs no Docker
    assert _listed(hub, hook)["transform"] == "" and "transform=none" in _action_events(hub.events)[-1].content_preview
    assert _post(hub, hook, {"text": "as before"}).status_code == 200 and hub.turns == ["as before"]


def test_a_script_and_a_github_review_do_not_meet_by_a_later_change_either(hub):
    hook = _hook(hub.client, transform=BUILDS, signed=True, repo="o/r")
    refused = _patch(hub, hook, deliver="github_review")
    assert refused.status_code == 422 and "transform" in refused.json()["error"]
    assert _patch(hub, hook, transform="", deliver="github_review").status_code == 200
    assert _patch(hub, hook, transform=BUILDS).status_code == 422


def test_a_hand_edited_transform_that_is_no_script_holds_the_deliveries(hub):
    hook = _hook(hub.client)
    for odd in (["print(1)"], None, 7, "x" * 9000):
        hub.router._get_webhook_store()._hooks[hook["id"]]["transform"] = odd
        assert _post(hub, hook, BAD).status_code == 503 and hub.turns == []
        row = _listed(hub, hook)
        assert row["transform_unreadable"] is True and row["transform"] == ""


def test_a_script_that_spells_out_a_key_the_hub_holds_is_not_saved(hub, monkeypatch):
    monkeypatch.setattr(hub.orch.credential_boundary, "_stored", lambda text: "held-key-4471" in text)
    answer = hub.client.post("/api/webhooks", json={"target": "jarvis", "transform": "print('held-key-4471')"},
                             headers=_ADMIN)
    assert answer.status_code == 422 and "held-key-4471" not in answer.text


# ── the dry test and the terminal ────────────────────────────────────────────────

def test_the_dry_test_runs_the_script_and_says_what_would_happen(hub):
    hook = _hook(hub.client, transform=BUILDS)

    def test(payload):
        return hub.client.post(f"/api/webhooks/{hook['id']}/test", json={"event": "build", "payload": payload},
                               headers=_ADMIN).json()["test"]

    kept, dropped = test(BAD), test(OK)
    assert (kept["outcome"], kept["text"]) == ("run", "Build 8 failed on main (build)")
    assert (dropped["outcome"], dropped["status"], dropped["reason"]) == ("filtered", 202, "the transform printed nothing")
    _fail_no_daemon(hub)
    failed = test(BAD)
    assert (failed["outcome"], failed["status"]) == ("refused", 503) and "Docker is not running" in failed["reason"]
    row = _listed(hub, hook)
    assert hub.turns == [] and (row["calls"], row["filtered"]) == (0, 0)


def test_the_terminal_saves_the_script_of_a_file_and_the_list_names_it(hub, tmp_path):
    from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context, main

    class Hub:
        base_url = "http://127.0.0.1:8080"

        def get(self, path):
            return hub.client.get(path, headers=_ADMIN).json()

        def post(self, path, body=None, **_kw):
            answer = hub.client.post(path, json=body, headers=_ADMIN)
            assert answer.status_code == 200, answer.text
            return answer.json()

    def nerva(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), context=Context(environ={}, out=out, err=err, client_factory=lambda _env: Hub()))
        return code, out.getvalue(), err.getvalue()

    script = tmp_path / "builds.py"
    script.write_text(BUILDS, encoding="utf-8", newline="")
    code, out, err = nerva("webhook", "subscribe", "jarvis", "--transform", str(script))
    assert code == EXIT_OK, err
    row = hub.client.get("/api/webhooks", headers=_ADMIN).json()["webhooks"][0]
    assert row["transform"] == BUILDS
    assert f"transform: {row['transform_sha256'][:12]}" in nerva("webhook", "list")[1]
    code, _out, err = nerva("webhook", "subscribe", "jarvis", "--transform", str(tmp_path / "none.py"))
    assert code == EXIT_USAGE and "none.py" in err


# ── the real container ───────────────────────────────────────────────────────────

def test_in_a_real_container_the_script_reaches_no_network_and_no_file_of_this_computer(tmp_path, monkeypatch):
    monkeypatch.setattr(webhook_transform, "_may_run", lambda *_a: None)      # no hub here: only the container
    secret = tmp_path / "secret.txt"
    secret.write_text("of this computer", encoding="utf-8")
    script = f"""
import json, os, socket, sys
json.load(sys.stdin)
seen = []
try:
    socket.create_connection(("1.1.1.1", 53), 2); seen.append("network")
except OSError:
    pass
if os.path.exists({str(secret)!r}):
    seen.append("file")
try:
    open("/written", "w"); seen.append("root")
except OSError:
    pass
if os.getuid() == 0:
    seen.append("uid 0")
print("reached:", seen)
"""
    async def run():
        problem = await webhook_transform.check(None, script)
        if problem is not None:
            pytest.skip(f"no container on this computer: {problem.reason}")
        return await webhook_transform.run(None, "hook", script, b'{"event": "", "payload": {}, "text": ""}')

    assert asyncio.run(run()).text.strip() == "reached: []"
