"""Tests for H12.5 — Autonomy dry-run / preview."""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.autonomy.dry_run import preview_task


# ── preview semantics ────────────────────────────────────────────────────────

async def test_admin_preview_shows_only_the_requested_command_or_edit(monkeypatch):
    import json
    from types import SimpleNamespace

    from agents.core.routers import autonomy

    task = SimpleNamespace(kind="toolrpc.terminal_run", risk_tier=3, payload={})
    queue = {1: task}
    monkeypatch.setattr(autonomy, "require_component", lambda *_: (None, queue, None))

    async def review(tool, **args):
        task.kind = "toolrpc." + tool
        task.payload = {"tool": tool, "target": tool, "args": args}
        response = await autonomy.autonomy_task_preview(1)
        card = json.loads(response.body)
        assert card["requires_approval"] and not card["would_execute"]
        assert "private extra" not in str(card)
        assert "python -m unittest" not in str(preview_task(task))
        return {item["field"]: item["value"] for item in card["effects"]}

    fields = await review("terminal_run", target="local-host", cwd="example", command="python -m unittest",
                          env={"extra": "private extra"})
    assert fields == {"target": "local-host", "cwd": "example", "command": "python -m unittest"}
    fields = await review("file_patch", path="calc.py", old_text="return price\n", new_text="", replace_all=True)
    assert fields == {"path": "calc.py", "old_text": repr("return price\n"), "new_text": "''", "replace_all": True}
    fields = await review("file_patch", path="calc.py", patches=[{"old_text": "private extra"}])
    assert "1" in fields["patches"] and "review" in fields["patches"].lower()
    marker = "sk-" + "a" * 44
    fields = await review("terminal_run", target="local-host", command=marker)
    assert marker not in str(fields) and "command" not in fields
    fields = await review("file_patch", path="calc.py", patch="line 1\n  line 2", old_text="private extra")
    assert fields == {"path": "calc.py", "patch": repr("line 1\n  line 2")}
    fields = await review("terminal_run", target="local-host", command="x" * 399 + "\U0001f30c")
    assert "command" not in fields and "review" in str(fields).lower()


def test_preview_irreversible_send():
    p = preview_task({"kind": "send_email", "title": "Reply to Bob",
                      "payload": {"to": "bob@x.com", "body": "hi"}, "risk_tier": 2})
    assert p["irreversible"] is True
    assert p["requires_approval"] is True
    assert p["target"] == "bob@x.com"
    assert any(e["field"] == "to" for e in p["effects"])
    assert p["would_execute"] is False
    assert "IRREVERSIBLE" in p["summary"]


def test_prompt_review_preview_describes_only_the_decision():
    preview = preview_task({
        "kind": "prompt_optimization",
        "risk_tier": 2,
        "payload": {"agent": "ana", "proposed_prompt": "private example", "body": "unused"},
    })
    assert preview["requires_approval"] and not preview["would_execute"]
    assert "manual commit" in preview["summary"]
    assert preview["target"] == "ana"
    assert preview["effects"] == []
    assert "private example" not in str(preview)


def test_preview_reversible_low_risk():
    # RiskTier scale: 0=READ_ONLY, 1=REVERSIBLE, 2=EXTERNAL, 3=IRREVERSIBLE_OR_MONEY.
    p = preview_task({"kind": "summarize", "title": "Summarize inbox",
                      "payload": {"query": "unread"}, "risk_tier": 1})
    assert p["irreversible"] is False
    assert p["requires_approval"] is False         # reversible + low risk (tier 1)
    assert p["would_execute"] is True              # PNB-055: the chip's green branch is real
    assert "reversible" in p["summary"]


def test_preview_high_risk_requires_approval_even_if_reversible():
    p = preview_task({"kind": "analyze", "title": "Deep scan",
                      "payload": {}, "risk_tier": 3})
    assert p["irreversible"] is False
    assert p["requires_approval"] is True          # tier 3 (money/irreversible) → approval
    assert "reversible" not in p["summary"]        # H065: the text never denies the tier beside it
    assert p["would_execute"] is False


def test_preview_money_kinds_read_irreversible_not_auto_approvable():
    """GOV-038: a tier-3 money task must never preview as 'reversible;
    auto-approvable' — that text is what the human reads before approving."""
    for kind in ("book_flight", "purchase_item", "withdraw_cash"):
        p = preview_task({"kind": kind, "title": "do it", "payload": {}, "risk_tier": 3})
        assert p["irreversible"] is True, kind      # policy-set tokens now recognized
        assert p["requires_approval"] is True, kind
        assert "IRREVERSIBLE" in p["summary"], kind


def test_preview_pipeline_autonomy_level_forces_approval_never_relaxes_it():
    """A pipeline with its own approval floor (house intake: ask-until-earned)
    stamps the preview with reality; "act" never overrides the tier floor."""
    low = {"kind": "house.control", "title": "light on → light.kitchen",
           "payload": {}, "risk_tier": 1}
    assert preview_task(low, autonomy_level="ask")["requires_approval"] is True
    assert preview_task(low, autonomy_level="act")["would_execute"] is True
    money = {**low, "risk_tier": 3}
    assert preview_task(money, autonomy_level="act")["requires_approval"] is True


def test_preview_unknown_tier_fails_closed_and_words_not_substrings():
    # A task with no risk_tier defaults to tier 3 → approval required (fail closed).
    p = preview_task({"kind": "mystery", "title": "?", "payload": {}})
    assert p["requires_approval"] is True and p["would_execute"] is False
    # Token matching is word-based: "design" must not flag via the "sign" token.
    p2 = preview_task({"kind": "design_review", "title": "Review mockups",
                       "payload": {}, "risk_tier": 1})
    assert p2["irreversible"] is False and p2["would_execute"] is True


def test_preview_accepts_task_object():
    class _T:
        def to_dict(self):
            return {"kind": "delete_file", "title": "rm logs",
                    "payload": {"path": "/tmp/x"}, "risk_tier": 2}
    p = preview_task(_T())
    assert p["irreversible"] is True and p["target"] == ""
    assert any(e["field"] == "path" for e in p["effects"])


# ── decision card integration ────────────────────────────────────────────────

def test_decision_card_includes_preview():
    from agents.core.autonomy.inbox import build_decision_card
    card = build_decision_card({"id": 1, "agent": "jarvis", "kind": "send_email",
                                "title": "Email the team", "risk_tier": 2,
                                "payload": {"to": "team@x.com"}})
    assert "Preview" in card["text"]


# ── endpoints ────────────────────────────────────────────────────────────────

def test_preview_endpoint():
    from agents import web
    with TestClient(web.app) as c:
        assert c.post("/api/autonomy/preview", json={}).status_code == 400
        r = c.post("/api/autonomy/preview",
                   json={"kind": "transfer", "title": "Move funds",
                         "payload": {"amount": 500, "to": "acct"}, "risk_tier": 1})
        assert r.status_code == 200
        body = r.json()
        assert body["irreversible"] is True and body["requires_approval"] is True
        assert body["would_execute"] is False


def test_preview_read_only_tier_is_not_money_grade():
    """A READ_ONLY tier is ``0`` — falsy. ``int(t.get("risk_tier", 3) or 3)`` turned it into
    3, so every declared read previewed as money-grade and approval-required, the inverse of
    the GOV-038 intent. Only an absent or unparseable tier falls back to 3 now."""
    read = preview_task({"kind": "tech_scout.finding", "title": "a finding", "payload": {}, "risk_tier": 0})
    assert read["risk_tier"] == 0
    assert read["requires_approval"] is False
    assert read["would_execute"] is True

    absent = preview_task({"kind": "analyze", "title": "no tier", "payload": {}})
    assert absent["risk_tier"] == 3 and absent["requires_approval"] is True
    garbage = preview_task({"kind": "analyze", "title": "bad tier", "payload": {}, "risk_tier": "high"})
    assert garbage["risk_tier"] == 3
    out_of_range = preview_task({"kind": "analyze", "title": "bad tier", "payload": {}, "risk_tier": 9})
    assert out_of_range["risk_tier"] == 3
    boolean = preview_task({"kind": "analyze", "title": "bad tier", "payload": {}, "risk_tier": True})
    assert boolean["risk_tier"] == 3


# ── Phase B (B1): the preview reports the command and service it would act on ──

def test_preview_reports_cmd_and_service_for_a_restart_proposal():
    # The observer proposes restart_service with payload {service, cmd}; the docket's
    # "Would run: <cmd>" reads these two effects. Before B1 neither was a listed key.
    p = preview_task({"kind": "restart_service", "title": "Restart ollama?",
                      "payload": {"service": "ollama", "cmd": "ollama serve"}, "risk_tier": 3})
    fields = {e["field"]: e["value"] for e in p["effects"]}
    assert fields["cmd"] == "ollama serve"
    assert fields["service"] == "ollama"


def test_preview_leaves_out_cmd_and_service_when_the_payload_has_none():
    p = preview_task({"kind": "summarize", "title": "Summarize", "payload": {"query": "x"}, "risk_tier": 1})
    assert {e["field"] for e in p["effects"]} == {"query"}


def test_the_card_of_a_reply_names_the_chat_and_the_topic_it_goes_to():
    from agents.core.autonomy.dry_run import outgoing_message

    def card(reply):
        return outgoing_message({"kind": "channel.reply", "payload": {"channel": "telegram", "reply": reply, "text": "Yes."}})

    assert card({"chat_id": 9, "message_thread_id": 4}) == ("telegram (9:topic:4)", "Yes.")
    assert card({"chat_id": -1001}) == ("telegram (-1001)", "Yes.")
    assert card(None) == card({}) == ("telegram", "Yes.")
