"""H495 — one planted credential, walked through the places the hub stores or shows text.

The audit row's check is "Test one planted secret through every persisted and displayed
path". One synthetic key is planted through each store's or surface's own write path and
read back the way a person, the HUD or an export reads it: the bytes on disk, the reader
behind the HUD or the CLI, the body a chat adapter posts, the JSON a route answers.

Walked here, one test per path:

* logs — the hub log file, the log reader behind the HUD and ``nerva logs``, the support
  bundle;
* audit rows — the security audit database (finding, preview, action), the signed intent
  log (actor, action, why, cause, metadata), the autonomy worker's failure record, and the
  two intent-log routes (``POST /api/security/audit/action`` writes one,
  ``GET /api/security/audit/intent`` lists them to any signed-in user);
* transcripts — the session transcript export, a saved trajectory and its ShareGPT export;
* approval cards — the terminal owner-once card, the decision card as the Telegram adapter
  posts it, the admin preview of a queued terminal call;
* exports and replies — the day report's receipt, the error text a tool call returns.

The planted key has a vendor shape (``sk-ant-``), so the paths other than the two audit
stores are shown to mask a key their scanners know by its shape. A key of no known format
that the hub holds is walked through the two audit stores only, and the secret broker is
stood in for by a redactor installed with ``install_known_secret_redactor``. The intent-log
routes are called as handler functions, not over HTTP; the cards and the admin preview are
built from task dicts made here; the log reader and the support bundle read a line written
to a file here.

Not walked, because the planted key is still readable there (open work on H495; not a
complete list):

* a queued autonomy task's own row in ``autonomy.db`` — its title, its payload and the
  failure text stored as its result — and the HUD approval list that shows them. The
  payload is what the task runs with, and the HUD's edit decision sends a payload back, so
  neither can simply be masked;
* the data export (``POST /api/admin/export`` → ``data_export.export_data``), which copies
  ``autonomy.db``, and so a queued task's title, payload and result, as written;
* a large tool result spilled to disk (``tool_result_store``), which ``file_read`` pages
  back;
* conversation memory at rest;
* the in-memory request traces (``GET /api/traces`` and ``/api/traces/{id}``), which keep
  the start of the person's message and of the reply as written;
* rows written to either audit store before this change: they are signed history and are
  not rewritten (the last two tests pin that).

Other stores that keep text were not walked at all, so nothing is claimed for them: job
outputs and the job inbox, the OpenAI-compatible response store, missions, kanban task
bodies, tool-recovery questions and notes.

The second half pins the scrub the two audit stores run (``security/log_redaction``,
``scrub_credentials`` and ``scrub_record``): what it masks, what it leaves alone, and that it
withholds text it could not check.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.channels import outbound_safety  # noqa: E402
from agents.core.security import log_redaction  # noqa: E402
from agents.core.security.anchor import IntentLog  # noqa: E402
from agents.core.security.audit import AuditLogger  # noqa: E402
from agents.core.security.types import (  # noqa: E402
    ScanFinding,
    SecurityEvent,
    SecurityEventType,
    ThreatLevel,
)

# Assembled, never written out: a key-shaped literal in a file is what push protection
# refuses. No provider issued it.
CANARY_BODY = "Zq9Canary7"
CANARY = "sk-ant-" + CANARY_BODY * 4
MASK = "[REDACTED"
# No vendor shape and too short for the high-entropy rule: only the hub holding it marks it.
OPAQUE = "plain" + "-opaque-" + "value-0042"
BROKERED = "vault" + "-held-" + "value-0043"


def _text(blob) -> str:
    return blob.decode("utf-8", "replace") if isinstance(blob, bytes) else str(blob)


def _assert_masked(where: str, blob, *, marker: str = MASK) -> None:
    text = _text(blob)
    assert CANARY_BODY not in text, f"{where}: the planted credential is readable"
    assert marker in text, f"{where}: nothing was masked, so the text never went through this path"


def _files(root: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file())


def _security_event(action: str | None = None, preview: str | None = None) -> SecurityEvent:
    return SecurityEvent(
        event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
        findings=[ScanFinding(pattern_name="anthropic_key", matched_text=CANARY,
                              threat_level=ThreatLevel.CRITICAL, start=0, end=len(CANARY))],
        content_preview=f"terminal_run printed {CANARY}" if preview is None else preview,
        action_taken=f"terminal_run failed: the provider refused {CANARY}" if action is None else action)


def _intent_log(tmp_path: Path) -> IntentLog:
    return IntentLog(path=tmp_path / "intent_log.json", secret_key="k")


@pytest.fixture
def known_redactor(monkeypatch):
    """Install a known-secret redactor for one test, and put back what was there.

    The redactor and its stream attestation go back as a pair. Reinstalling the redactor
    alone drops the attestation, and the outbound gate then holds every streamed reply
    until its end for whatever test runs next in the same process."""
    for name in ("_known_redactor", "_known_stream_attestation"):
        monkeypatch.setattr(outbound_safety, name, getattr(outbound_safety, name))
    return outbound_safety.install_known_secret_redactor


@pytest.fixture
def hub_holds(monkeypatch, known_redactor):
    """The hub holds OPAQUE in its environment and BROKERED in its secret broker."""
    monkeypatch.setenv("H495_DEPLOY_TOKEN", OPAQUE)
    known_redactor(lambda text: text.replace(BROKERED, "[REDACTED:vault]"))


# ── logs ─────────────────────────────────────────────────────────────────────

_RAW_LOG_LINE = "2026-12-19 10:00:00  WARNING  jarvis.tools  tool output: {}\n"


def test_the_hub_log_file_never_holds_the_canary(tmp_path):
    from agents.core import log as core_log

    path = tmp_path / "hub.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    logger = logging.getLogger("jarvis.h495.canary")
    logger.handlers, logger.propagate = [handler], False
    logger.setLevel(logging.INFO)
    try:
        core_log.install_redaction()        # what setup_logging() puts on every handler
        logger.warning("tool output: %s", CANARY)
        try:
            raise RuntimeError(f"the provider refused {CANARY}")
        except RuntimeError:
            logger.exception("the call failed")
    finally:
        logger.handlers = []
        handler.close()
    _assert_masked("the hub log file", path.read_bytes())


def test_the_log_reader_masks_a_line_that_was_written_raw(tmp_path):
    from agents.core import log_tail

    path = tmp_path / "jarvis.log"
    path.write_text(_RAW_LOG_LINE.format(CANARY), encoding="utf-8")   # an uncovered process wrote it
    shown = log_tail.read_path(path)
    assert len(shown["entries"]) == 1
    _assert_masked("the log reader", json.dumps(shown))


def test_the_support_bundle_carries_no_canary(tmp_path, monkeypatch):
    from agents.core import support_bundle

    log = tmp_path / "jarvis.log"
    log.write_text(_RAW_LOG_LINE.format(CANARY), encoding="utf-8")
    monkeypatch.setenv("JARVIS_LOG_FILE", str(log))
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    try:
        audit.log(_security_event())
        bundle = support_bundle.build_bundle(SimpleNamespace(audit=audit), log_lines=50,
                                             environ={"H495_CANARY_API_KEY": CANARY})
    finally:
        audit.close()
    assert bundle["logs"]["included"] is True and len(bundle["logs"]["entries"]) == 1
    assert bundle["audit"]["window"] == 1
    _assert_masked("the support bundle", json.dumps(bundle) + support_bundle.render_text(bundle))


# ── audit rows ───────────────────────────────────────────────────────────────


def test_the_security_audit_database_never_holds_the_canary(tmp_path):
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    try:
        audit.log(_security_event())
        [event] = audit.query(limit=10)
        assert audit.verify_chain() == (True, None)
    finally:
        audit.close()
    _assert_masked("the audit row's finding", event.findings[0].matched_text)
    _assert_masked("the audit row's preview", event.content_preview)
    _assert_masked("the audit row's action", event.action_taken)
    assert event.action_taken.startswith("terminal_run failed: the provider refused")
    _assert_masked("the audit database on disk", _files(tmp_path))


def test_an_audit_row_masks_what_the_hub_holds_whatever_its_shape(tmp_path, hub_holds):
    """A reply that echoes a credential of no known format: the preview's own scanners
    cannot see it, the hub holding it is what marks it."""
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    try:
        audit.log(_security_event(action=f"deploy with {OPAQUE}",
                                  preview=f"here they are: {OPAQUE} and {BROKERED}"))
        shown = audit.preview(f"repeat: {OPAQUE}", 100)        # what a chat turn stores
        [event] = audit.query(limit=10)
        assert audit.verify_chain() == (True, None)
    finally:
        audit.close()
    assert event.content_preview == "here they are: [REDACTED:H495_DEPLOY_TOKEN] and [REDACTED:vault]"
    assert event.action_taken == "deploy with [REDACTED:H495_DEPLOY_TOKEN]"
    assert shown == "repeat: [REDACTED:H495_DEPLOY_TOKEN]"
    on_disk = _files(tmp_path)
    assert OPAQUE.encode() not in on_disk and BROKERED.encode() not in on_disk


def test_the_signed_intent_log_never_holds_the_canary(tmp_path):
    log = _intent_log(tmp_path)
    entry = log.record(
        actor=f"agent {CANARY}", action=f"toolrpc.execute {CANARY}",
        why=f"terminal_run failed: the provider refused {CANARY}",
        cause=f"cat .env printed {CANARY}",
        metadata={"detail": CANARY, CANARY: "a key that is the credential",
                  "request": {"argv": ["curl", "-H", f"x-api-key: {CANARY}"], "attempt": 2}})
    assert log.verify() == {"ok": True, "bad_seq": None, "n": 1}
    for part in ("actor", "action", "why", "cause", "metadata"):
        _assert_masked(f"the intent log entry's {part}", json.dumps(entry[part]))
    assert entry["metadata"]["request"]["attempt"] == 2
    _assert_masked("the intent log as listed", json.dumps(log.list()))
    _assert_masked("the intent log on disk", log.path.read_bytes())
    # A restart reads the file back, and the chain it finds still verifies.
    assert IntentLog(path=log.path, secret_key="k").verify()["ok"] is True


async def test_a_failed_action_leaves_no_canary_in_the_audit_trail(tmp_path):
    from agents.core.autonomy import AutonomyWorker, TaskQueue
    from agents.core.autonomy.audit_sink import ActionAuditSink

    log = _intent_log(tmp_path)

    async def refused(task):
        raise RuntimeError(f"401 from the provider for Authorization: Bearer {CANARY}")

    queue = TaskQueue(db_path=str(tmp_path / "tasks.db")).initialize()
    try:
        worker = AutonomyWorker(queue, audit=ActionAuditSink(log), executor=refused)
        task_id = worker.govern_enqueue(agent="steve", kind="demo.action", title="demo",
                                        payload={"risk_tier": 3})
        await worker.apply_decision(task_id, "accept", decided_by="owner")
        for _ in range(8):
            await worker.tick()
            if queue.get(task_id).status == "failed":
                break
        assert queue.get(task_id).status == "failed"
    finally:
        queue.close()
    assert "401 from the provider" in json.dumps(log.list())      # the failure was recorded
    assert log.verify()["ok"] is True
    _assert_masked("the autonomy failure in the intent log", log.path.read_bytes())


async def test_the_intent_log_routes_neither_store_nor_show_the_canary(tmp_path, monkeypatch):
    """POST /api/security/audit/action writes an entry from a request body; GET
    /api/security/audit/intent lists the entries to any signed-in user."""
    from agents.core.routers.security import audit_intent, audit_record_action

    log = _intent_log(tmp_path)
    monkeypatch.setitem(sys.modules, "agents.web", SimpleNamespace(orch=SimpleNamespace(intent_log=log)))

    class _Body:
        async def json(self):
            return {"actor": "owner", "action": "note", "why": f"rotated {CANARY}",
                    "cause": f"Authorization: Bearer {CANARY}", "metadata": {"client_secret": CANARY}}

    written = await audit_record_action(_Body())
    listed = await audit_intent(limit=100)
    assert written.status_code == 200 and listed.status_code == 200
    _assert_masked("the action route's answer", written.body)
    _assert_masked("the intent route's listing", listed.body)
    assert json.loads(listed.body)["verify"]["ok"] is True
    _assert_masked("the intent log on disk", log.path.read_bytes())


# ── transcripts ──────────────────────────────────────────────────────────────


async def test_the_transcript_export_never_holds_the_canary(tmp_path, monkeypatch):
    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, persistence
    from agents.core.memory.manager import MemoryManager
    from agents.core.orchestrator import Orchestrator
    from agents.core.session_transcript import read_transcript

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    try:
        memory = MemoryManager()
        memory.set_checkpoint_manager(checkpoints)
        orch = Orchestrator.__new__(Orchestrator)
        orch.checkpoints, orch.memory = checkpoints, memory
        orch._session_id_default = "existing-default"
        orch._turn_lease_max_wait = .01
        checkpoints.create_session_record("h495-canary")
        await memory.new_session("h495-canary")
        await memory.add_turn("h495-canary", "user", f"my key is {CANARY}")
        await memory.add_turn("h495-canary", "assistant", f"noted: {CANARY}", agent_id="jarvis")
        exported = await read_transcript(orch, "h495-canary")
    finally:
        checkpoints.close()
    assert "my key is" in _text(exported)
    _assert_masked("the transcript export", exported)


def test_a_saved_trajectory_and_its_export_never_hold_the_canary(tmp_path, monkeypatch):
    from agents.core import trajectory
    from agents.core.llm.request_context import session_scope

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv(trajectory.ENV_FLAG, "1")
    with session_scope("h495-canary"), trajectory.capture(
            agent_id="jarvis", model="local-model", system="You are Jarvis.",
            prompt=f"call the provider with {CANARY}") as recorder:
        recorder.finish(f"called it with {CANARY}")
    _assert_masked("the trajectory file", trajectory.path_for("h495-canary").read_bytes())
    _assert_masked("the ShareGPT export", trajectory.to_jsonl(trajectory.export("h495-canary")))


# ── approval cards ───────────────────────────────────────────────────────────


class _Response:
    status_code = 200
    is_success = True

    def __init__(self, message_id):
        self._id = message_id

    def raise_for_status(self):
        pass

    def json(self):
        return {"ok": True, "result": {"message_id": self._id}}


class _TelegramApi:
    is_closed = False

    def __init__(self):
        self.posts = []

    async def post(self, url, json=None, data=None, **kwargs):
        self.posts.append((url.rsplit("/", 1)[-1], dict(json or data or {})))
        return _Response(10 + len(self.posts))


def test_the_terminal_owner_once_card_hides_the_canary():
    from agents.core.autonomy.inbox import build_owner_once_card

    task = {"id": 9, "payload": {"tool": "terminal_run", "args": {
        "target": "local", "command": f"curl -H 'x-api-key: {CANARY}' https://api.example.test"}}}
    card = build_owner_once_card(task, "0123456789abcdef0123456789abcdef")
    assert "curl" in card["text"]
    _assert_masked("the owner-once card", json.dumps(card))


async def test_the_decision_card_telegram_posts_hides_the_canary():
    from agents.core.autonomy.inbox import build_decision_card
    from agents.core.channels.telegram import TelegramChannel

    channel = TelegramChannel("tok")
    channel.client = _TelegramApi()
    task = {"id": 7, "title": f"send {CANARY}", "agent": "steve", "kind": "email.send", "risk_tier": 3,
            "payload": {"rationale": f"because {CANARY}", "expected": f"a reply to {CANARY}"}}
    assert await channel.send_card(5, build_decision_card(task))
    assert channel.client.posts
    _assert_masked("the decision card as posted", json.dumps(channel.client.posts))


def test_the_admin_preview_of_a_terminal_call_hides_the_canary():
    from agents.core.autonomy.dry_run import preview_task
    from agents.core.routers.autonomy import _review_tool_args

    task = {"id": 9, "kind": "toolrpc.terminal_run", "title": "run", "risk_tier": 3,
            "payload": {"tool": "terminal_run", "args": {"target": "local", "command": f"echo {CANARY}"}}}
    preview = preview_task(task)
    _review_tool_args(preview, task["payload"])       # what GET /autonomy/tasks/{id}/preview adds
    shown = json.dumps(preview)
    assert CANARY_BODY not in shown and "terminal_run" in shown


# ── exports and replies ──────────────────────────────────────────────────────


def test_the_day_report_receipt_hides_the_canary(tmp_path, monkeypatch):
    from agents.core import day_report
    from agents.core.security import anchor

    log = _intent_log(tmp_path)
    # An entry from before the audit scrub: the receipt is what must still hide it.
    monkeypatch.setattr(anchor, "scrub_record", lambda value: value)
    entry = log.record("kernel", "authorize:tool.rpc", why=f"deny: {CANARY}", cause=f"asked with {CANARY}",
                       metadata={"verdict": "deny"})
    assert CANARY in entry["why"]
    _assert_masked("the receipt", json.dumps(day_report.build_receipt(log, entry["seq"]), default=str))


def test_the_error_text_a_tool_call_returns_hides_the_canary():
    from agents.core.tool_rpc import sanitize_error

    _assert_masked("the tool error", sanitize_error(RuntimeError(f"the provider refused {CANARY}")))


# ── the scrub the audit stores run ───────────────────────────────────────────


def test_what_the_hub_holds_is_masked_whatever_its_shape(tmp_path, monkeypatch, known_redactor):
    assert log_redaction.scrub_credentials(f"deployed with {OPAQUE} and {BROKERED}") == (
        f"deployed with {OPAQUE} and {BROKERED}")                   # unknown to the hub: plain words
    monkeypatch.setenv("H495_DEPLOY_TOKEN", OPAQUE)
    known_redactor(lambda text: text.replace(BROKERED, "[REDACTED:vault]"))
    assert log_redaction.scrub_credentials(f"deployed with {OPAQUE} and {BROKERED}") == (
        "deployed with [REDACTED:H495_DEPLOY_TOKEN] and [REDACTED:vault]")
    log = _intent_log(tmp_path)
    log.record("file_tools", "file.write", why=f"wrote {OPAQUE}", metadata={"args": [BROKERED]})
    stored = log.path.read_text(encoding="utf-8")
    assert OPAQUE not in stored and BROKERED not in stored and log.verify()["ok"] is True


def test_a_value_behind_a_credential_name_is_masked():
    scrub = log_redaction.scrub_credentials
    assert scrub("GET /callback?access_token=abc123&state=7") == (
        "GET /callback?access_token=[REDACTED:query_secret]&state=7")
    assert scrub('body {"client_secret": "opaque value"}') == 'body {"client_secret": "[REDACTED:secret_field]"}'
    assert scrub("X-Api-Key: 9f8e7d6c") == "X-Api-Key: [REDACTED:api_key_header]"
    assert scrub("password=hunter2hunter2") == "[REDACTED:password_assignment]"
    record = log_redaction.scrub_record({
        "client_secret": "opaque value", "Password": "hunter2", "headers": {"X-Api-Key": "9f8e", "Accept": "*/*"},
        "authorization": ["Token", "abc"], "api_key": None, "refresh_token": "", "access_key": True,
        "key": "llm.default_model", "secret_names": ["openai"], "token_count": 12})
    assert record == {
        "client_secret": "[REDACTED:secret_field]", "Password": "[REDACTED:secret_field]",
        "headers": {"X-Api-Key": "[REDACTED:secret_field]", "Accept": "*/*"},
        "authorization": "[REDACTED:secret_field]", "api_key": None, "refresh_token": "", "access_key": True,
        "key": "llm.default_model", "secret_names": ["openai"], "token_count": 12}


def test_a_key_that_ends_in_a_credential_name_masks_its_value(tmp_path):
    """A mapping key that is, or ends in, token, secret, api_key, apikey, password, passwd,
    passphrase or private_key masks its value whatever the value looks like; a key that only
    begins with such a word, or holds a flag, is left alone."""
    value = "opaque" + "-named-" + "value-0044"       # no vendor shape, and the hub does not hold it
    assert log_redaction.scrub_credentials(value) == value
    masked = "[REDACTED:secret_field]"
    named = {
        "token": value, "secret": value, "bot_token": value, "api_token": value, "GITHUB_TOKEN": value,
        "accessToken": value, "passphrase": value, "db-passwd": value, "ssh_private_key": value,
        "env": {"OPENAI_API_KEY": value, "PATH": "/usr/local/bin"},
        "token_count": 12, "max_tokens": 512, "key": "llm.default_model", "secret_names": ["openai"],
        "has_refresh_token": True,
    }
    assert log_redaction.scrub_record(named) == {
        "token": masked, "secret": masked, "bot_token": masked, "api_token": masked, "GITHUB_TOKEN": masked,
        "accessToken": masked, "passphrase": masked, "db-passwd": masked, "ssh_private_key": masked,
        "env": {"OPENAI_API_KEY": masked, "PATH": "/usr/local/bin"},
        "token_count": 12, "max_tokens": 512, "key": "llm.default_model", "secret_names": ["openai"],
        "has_refresh_token": True,
    }
    log = _intent_log(tmp_path)
    entry = log.record("tool_rpc", "toolrpc.execute", why="ran a deploy", cause="task:7",
                       metadata={"request": {"bot_token": value, "env": {"GITHUB_TOKEN": value}}, "attempt": 2})
    assert entry["metadata"] == {"request": {"bot_token": masked, "env": {"GITHUB_TOKEN": masked}}, "attempt": 2}
    assert value not in log.path.read_text(encoding="utf-8") and log.verify()["ok"] is True


def test_a_private_key_block_is_masked_whole():
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" + "h495"
    pem = f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n{body}\n-----END RSA PRIVATE KEY-----"
    assert log_redaction.scrub_credentials(f"read id_rsa:\n{pem}\ndone") == "read id_rsa:\n[REDACTED:private_key]\ndone"
    cut = log_redaction.scrub_credentials(f"read id_rsa:\n-----BEGIN PRIVATE KEY-----\n{body}")
    assert cut == "read id_rsa:\n[REDACTED:private_key]"            # a block cut short hides its tail too


def test_what_an_audit_row_is_about_is_left_alone(tmp_path):
    """A stored row keeps its file paths, hashes and ids: the log's high-entropy rule, which
    masks them, is not part of this scrub."""
    row_hash = hashlib.sha256(b"h495 evidence row").hexdigest()
    kept = {
        "posix": "/home/andrei/Documents/Projects/nerva/agents/core/security/audit.py",
        "windows": r"C:\Users\andrei\Documents\Projects\nerva\agents\core\security\audit.py",
        "commit": "3d8dc3d7ccef58090212ad85f1713657f1fb99aa", "row_hash": row_hash,
        "session_id": "5f2b6c1e-9a47-4d3e-8b21-7c6f0e4d9a12", "cnp": "1800101221144",
        "iban": "RO49AAAA1B31007593840000", "exit_code": 0, "ratio": 0.5, "ok": True, "none": None,
        "steps": ["task:7", ("a", 1)],
    }
    assert log_redaction.scrub_record(kept) == kept
    assert type(log_redaction.scrub_record(kept)["steps"][1]) is tuple
    # The log does mask these, which is why a row does not reuse the log's scan.
    in_a_log = log_redaction.SecretRedactionFilter().redact_text(" ".join(str(v) for v in kept.values()))
    assert kept["commit"] not in in_a_log and row_hash not in in_a_log and kept["session_id"] not in in_a_log
    from agents.core.log_catalogue import CatalogueRedactionFilter

    assert CatalogueRedactionFilter().redact_text(f"{kept['cnp']} {kept['iban']}") == (
        "[REDACTED:ro_cnp] [REDACTED:ro_iban]")
    log = _intent_log(tmp_path)
    entry = log.record("verify", "verify.evidence", why="passed: pytest", cause="task:7", metadata=kept)
    assert (entry["actor"], entry["action"], entry["why"], entry["cause"]) == (
        "verify", "verify.evidence", "passed: pytest", "task:7")
    # verify/evidence.py finds its anchor by this value: it has to come back unchanged.
    assert log.list()[0]["metadata"]["row_hash"] == row_hash
    assert log.record("kernel", "authorize:tool.rpc", "grant")["metadata"] == {}


@pytest.mark.parametrize("broken", ["gate", "names"])
def test_text_that_cannot_be_checked_is_withheld_not_stored(tmp_path, monkeypatch, broken):
    def boom(*args, **kwargs):
        raise RuntimeError("scanner down")

    if broken == "gate":
        monkeypatch.setattr(outbound_safety, "redact_secrets", boom)
    else:
        monkeypatch.setattr(log_redaction, "_named_rules", SimpleNamespace(redact=boom))
    assert log_redaction.scrub_credentials(f"x {CANARY}") == log_redaction.REDACTION_UNAVAILABLE
    log = _intent_log(tmp_path)
    entry = log.record("tool_rpc", "toolrpc.execute", why=f"failed with {CANARY}", cause="task:7",
                       metadata={"detail": CANARY, "attempt": 2})
    assert entry["why"] == entry["actor"] == log_redaction.REDACTION_UNAVAILABLE
    # Not even the key names could be checked, so the object is withheld whole.
    assert entry["metadata"] == {"withheld": log_redaction.REDACTION_UNAVAILABLE}
    assert CANARY_BODY not in log.path.read_text(encoding="utf-8") and log.verify()["ok"] is True
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    try:
        audit.log(_security_event())
        [event] = audit.query(limit=10)
        assert audit.verify_chain() == (True, None)
    finally:
        audit.close()
    assert event.action_taken == log_redaction.REDACTION_UNAVAILABLE
    assert event.content_preview == log_redaction.REDACTION_UNAVAILABLE
    assert CANARY_BODY.encode() not in _files(tmp_path)


def test_the_gates_own_withheld_notice_is_stored_as_the_marker(known_redactor):
    def boom(text):
        raise RuntimeError("vault locked")

    known_redactor(boom)
    # The transport gate answers its fixed sentence when it cannot check a text; the
    # constant here has to stay that sentence, or a row would store it as if it were words.
    assert outbound_safety.redact_secrets(f"x {CANARY}") == log_redaction._GATE_WITHHELD
    assert log_redaction.scrub_credentials(f"x {CANARY}") == log_redaction.REDACTION_UNAVAILABLE
    assert log_redaction.scrub_record([f"x {CANARY}", 7]) == [log_redaction.REDACTION_UNAVAILABLE, 7]
    assert log_redaction.scrub_record({"why": f"x {CANARY}"}) == log_redaction.REDACTION_UNAVAILABLE


def test_a_shape_the_scrub_cannot_walk_is_withheld_whole(tmp_path):
    deep: list = []
    for _ in range(log_redaction._MAX_DEPTH + 2):
        deep = [deep, CANARY]
    assert CANARY_BODY not in json.dumps(log_redaction.scrub_record(deep))
    loop: dict = {}
    loop["self"] = loop
    assert CANARY_BODY not in repr(log_redaction.scrub_record({"detail": CANARY, "loop": loop}))

    class Refuses(dict):
        def items(self):
            raise RuntimeError("not today")

    assert log_redaction.scrub_record(Refuses(detail=CANARY)) == log_redaction.REDACTION_UNAVAILABLE
    entry = _intent_log(tmp_path).record("a", "b", "c", metadata=Refuses(detail=CANARY))
    assert entry["metadata"] == {"withheld": log_redaction.REDACTION_UNAVAILABLE}


def test_the_log_switch_does_not_turn_the_audit_scrub_off(tmp_path, monkeypatch):
    monkeypatch.setattr(log_redaction, "_ENABLED", False)           # JARVIS_LOG_REDACTION=0
    entry = _intent_log(tmp_path).record("tool_rpc", "toolrpc.execute", why=f"failed with {CANARY}")
    _assert_masked("an intent entry with log redaction off", json.dumps(entry))
    audit = AuditLogger(db_path=str(tmp_path / "audit.db"))
    try:
        audit.log(_security_event())
        [event] = audit.query(limit=10)
    finally:
        audit.close()
    _assert_masked("an audit row's action with log redaction off", event.action_taken)


def test_intent_rows_written_before_the_scrub_still_verify_and_new_rows_chain_onto_them(tmp_path, monkeypatch):
    from agents.core.security import anchor

    log = _intent_log(tmp_path)
    with monkeypatch.context() as earlier:
        earlier.setattr(anchor, "scrub_record", lambda value: value)       # the code before this change
        log.record("tool_rpc", "toolrpc.execute", why=f"failed with {CANARY}")
    log.record("tool_rpc", "toolrpc.execute", why=f"failed again with {CANARY}")
    reopened = IntentLog(path=log.path, secret_key="k")
    assert reopened.verify() == {"ok": True, "bad_seq": None, "n": 2}
    newest, oldest = reopened.list()
    assert CANARY in oldest["why"]              # history is signed: it is not rewritten
    assert CANARY_BODY not in newest["why"] and MASK in newest["why"]


def test_audit_rows_written_before_the_scrub_still_verify_and_new_rows_chain_onto_them(tmp_path, monkeypatch):
    from agents.core.security import audit as audit_module

    db = str(tmp_path / "audit.db")
    with monkeypatch.context() as earlier:
        earlier.setattr(audit_module, "scrub_credentials", lambda value: value)   # the code before
        old = AuditLogger(db_path=db)
        try:
            old.log(_security_event())
        finally:
            old.close()
    audit = AuditLogger(db_path=db)
    try:
        audit.log(_security_event())
        assert audit.verify_chain() == (True, None)
        newest, oldest = audit.query(limit=10)
    finally:
        audit.close()
    assert CANARY in oldest.action_taken          # history is hashed: it is not rewritten
    assert CANARY_BODY not in newest.action_taken and MASK in newest.action_taken
