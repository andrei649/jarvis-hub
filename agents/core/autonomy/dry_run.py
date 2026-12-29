"""
dry_run.py — H12.5 Preview / dry-run for autonomy (extends H6.2).

Before you approve an autonomous action (or its pattern), show exactly what it
*would* do — target, concrete effects, reversibility, and whether approval is
required — without executing anything. Closes the observability gap: no blind
actions. Reuses the H17.1 irreversibility classification.
"""

from __future__ import annotations

import json
import re
from typing import Union

try:
    from ..security.quarantine import QuarantinePolicy
    _POLICY = QuarantinePolicy()
except Exception:  # pragma: no cover - security module always present
    _POLICY = None

# payload keys that describe a concrete, observable effect
_EFFECT_KEYS = ("target", "url", "to", "recipient", "amount", "command",
                "path", "file", "channel", "query", "body", "cmd", "service", "privacy_note")


def _irreversible_tokens() -> tuple[str, ...]:
    """Kind/title tokens that imply an external or irreversible side effect.

    Derived from the policy's canonical classification sets (GOV-038 gap 2:
    a preview narrower than the policy told the human "reversible" about a
    purchase/booking the policy itself tiers as money) plus "exec", which the
    policy handles through sandbox kinds rather than a token."""
    from .policy import _EXTERNAL, _MONEY_OR_IRREVERSIBLE

    return tuple(dict.fromkeys((*_MONEY_OR_IRREVERSIBLE, *_EXTERNAL, "exec")))


_IRREVERSIBLE_TOKENS = _irreversible_tokens()


def _as_dict(task: Union[dict, object]) -> dict:
    if isinstance(task, dict):
        return task
    if hasattr(task, "to_dict"):
        return task.to_view() if hasattr(task, "to_view") else task.to_dict()
    return dict(getattr(task, "__dict__", {}))


def _is_irreversible(kind: str, title: str) -> bool:
    blob = f"{kind} {title}".lower()
    if _POLICY is not None and _POLICY.is_irreversible(kind.lower()):
        return True
    # Word-token membership, the policy's own matching semantics — a substring
    # test over the broader token set would flag "design" (sign) or "facebook"
    # (book) as irreversible. Compound tokens (submit_order) are split away by
    # the tokenizer, so those few match as literal substrings instead.
    words = set(re.split(r"[^a-z0-9]+", blob))
    return any(tok in blob if "_" in tok else tok in words for tok in _IRREVERSIBLE_TOKENS)


def outgoing_message(task: Union[dict, object]) -> tuple[str, str] | None:
    """``(where it goes, the words the chat will get)`` for a task that sends a written
    message (H062), posts a drafted pull request review (H648) or sends a picture and a
    question to an image model outside this computer (H311), else None.

    For the cards an owner decides on. It is not part of :func:`preview_task`, whose summary
    also goes to shared channels and is spoken aloud. The words are shown as the transport
    sends them: keys masked, invisible characters gone.
    """
    from ..channels.outbound_safety import sanitize_text

    t = _as_dict(task)
    payload = t.get("payload")
    if not isinstance(payload, dict):
        return None
    if t.get("kind") == "toolrpc.channel_send":
        args = payload.get("args")
        if not isinstance(args, dict):
            return None
        to, text = f"{args.get('channel')} ({args.get('destination')})", args.get("text")
    elif t.get("kind") == "channel.reply":
        reply = payload.get("reply") if isinstance(payload.get("reply"), dict) else {}
        chat, topic = reply.get("chat_id"), reply.get("message_thread_id")
        where_to = "" if chat is None else f" ({chat}{f':topic:{topic}' if topic is not None else ''})"
        to, text = f"{payload.get('channel') or ''}{where_to}", payload.get("text")
    elif t.get("kind") == "writeback.github.review_pull":
        # H648: the pull request review a webhook drafted, posted as written once approved.
        from ..webhook_review import where

        fields = payload.get("fields")
        if not isinstance(fields, dict):
            return None
        to, text = where(fields), fields.get("body")
    elif t.get("kind") == "toolrpc.vision_analyze_cloud":
        args = payload.get("args")
        if not isinstance(args, dict):
            return None
        region = args.get("region")
        part = ("\nPart: " + ", ".join(f"{key} {region.get(key)}" for key in ("x", "y", "width", "height"))
                + " px" if isinstance(region, dict) else "")
        to = f"{payload.get('model')} ({payload.get('address')})"
        text = f"Picture: {args.get('source')}{part}\nQuestion: {args.get('question')}"
    else:
        return None
    return (sanitize_text(to), sanitize_text(text)) if isinstance(text, str) and text else None


def script_request(task: Union[dict, object]) -> list[tuple[str, str]] | None:
    """All that a card to run a skill's own script approves (H342), one ``(name, text)`` a line,
    else None. An argument is written as a quoted string, so that no character in it, a space
    or an invisible one, reads as another; the stored values are named, never shown."""
    t = _as_dict(task)
    payload = t.get("payload")
    args = payload.get("args") if isinstance(payload, dict) and t.get("kind") == "toolrpc.skill_run" else None
    if not isinstance(args, dict):
        return None

    def many(key: str) -> list:
        return args[key] if isinstance(args.get(key), list) else []

    return [("skill", json.dumps(args.get("skill"))), ("script", json.dumps(args.get("script"))),
            *((f"argument {index}", json.dumps(arg)) for index, arg in enumerate(many("args"), 1)),
            *(("is given the stored value", json.dumps(name)) for name in many("values")),
            *(("is given the credential file", json.dumps(path)) for path in many("credential_files")),
            ("the skill's files", str(args.get("fingerprint") or "not named"))]


def agent_request(task: Union[dict, object]) -> list[tuple[str, str]] | None:
    """All that a card to start somebody else's agent approves (H421), one ``(name, text)`` a line, else None."""
    from ..channels.outbound_safety import sanitize_text

    t = _as_dict(task)
    payload = t.get("payload")
    args = payload.get("args") if isinstance(payload, dict) and t.get("kind") == "toolrpc.outside_agent" else None
    if not isinstance(args, dict):
        return None
    hosts = args.get("may_reach") if isinstance(args.get("may_reach"), list) else []
    return [("agent", str(args.get("agent") or "")), ("program", str(args.get("program") or "not named")),
            ("may reach", ", ".join(map(str, hosts)) or "not named"), ("works in", "a copy of the project, on a branch of its own"),
            ("task", sanitize_text(str(args.get("task") or "")))]


def code_request(task: Union[dict, object]) -> list[tuple[str, str]] | None:
    """All that a card to run code the model wrote approves (H305), one ``(name, text)`` a line,
    the code last and whole, else None. What looks like a secret is masked, but not the image: its digest looks like
    one. A character that nobody could see is refused before there is a card (``code_requests``)."""
    from ..code_requests import card_rows
    from ..security.scanner import SecretScanner

    t = _as_dict(task)
    payload = t.get("payload")
    args = payload.get("args") if isinstance(payload, dict) and t.get("kind") == "toolrpc.execute_code_run" else None
    if not isinstance(args, dict):
        return None
    mask = SecretScanner().redact
    return [(name, text if name == "image" else mask(text)) for name, text in card_rows(args)]


def clip_request(task: Union[dict, object]) -> list[tuple[str, str]] | None:
    """All that the card of a sound clip approves (H524): who gets the text, the voice and the whole text, else None.
    Not part of :func:`outgoing_message`, which also writes the words into the card sent to Telegram: before the
    approval this text goes nowhere."""
    from ..channels.outbound_safety import sanitize_text

    t = _as_dict(task)
    payload = t.get("payload")
    args = payload.get("args") if isinstance(payload, dict) and t.get("kind") == "toolrpc.text_to_speech" else None
    if not isinstance(args, dict):
        return None
    return [("sent to", str(payload.get("text_is_sent_to") or "not named")), ("voice", str(args.get("voice") or "")),
            ("text", sanitize_text(str(args.get("text") or "")))]


def browser_request(task: Union[dict, object]) -> list[tuple[str, str]] | None:
    """All that the card of a browser plan approves (H246), every step whole and in its order, one ``(name, text)`` a
    line, else None. Written as quoted strings, like a script's arguments; what looks like a secret is masked."""
    from ..security.scanner import SecretScanner

    t = _as_dict(task)
    payload = t.get("payload")
    args = payload.get("args") if isinstance(payload, dict) and t.get("kind") == "toolrpc.browser_run" else None
    if not isinstance(args, dict):
        return None
    mask = SecretScanner().redact

    def text(value: object) -> str:
        if isinstance(value, dict):
            value = {key: mask(part) if isinstance(part, str) else part for key, part in value.items()}
        return json.dumps(mask(value) if isinstance(value, str) else value, default=str)

    steps = args.get("steps") if isinstance(args.get("steps"), list) else []
    return [*((name, text(value)) for name, value in args.items() if name not in ("steps", "_binding")),
            *((f"step {index}", f"{step['action']} {text({k: v for k, v in step.items() if k != 'action'})}"
               if isinstance(step, dict) and re.fullmatch(r"[a-z_]{1,32}", str(step.get("action"))) else text(step))
              for index, step in enumerate(steps, 1))]


def _tier_of(raw) -> int:
    """The task's declared tier, or the fail-closed default when it declares none.

    ``int(t.get("risk_tier", 3) or 3)`` used to sit here: a READ_ONLY tier is ``0``,
    ``0 or 3`` is ``3``, so every read previewed as money-grade and "approval required" —
    the inverse of the GOV-038 intent it was written to serve. Only *absent* or
    unparseable tiers fall back to 3 now.
    """
    if raw is None or isinstance(raw, bool):
        return 3
    try:
        tier = int(raw)
    except (TypeError, ValueError):
        return 3
    return tier if 0 <= tier <= 3 else 3


def preview_task(task: Union[dict, object], *, autonomy_level: str | None = None) -> dict:
    """Return a non-executing preview of what *task* would do.

    ``autonomy_level`` lets a pipeline that decides its own approval floor
    (e.g. house intake: "ask" until autonomy is earned) stamp the preview with
    what will actually happen — anything but "act" forces approval, on top of
    (never instead of) the tier/irreversibility floor."""
    t = _as_dict(task)
    kind = str(t.get("kind", ""))
    title = str(t.get("title", ""))
    payload = t.get("payload") or {}
    tier = _tier_of(t.get("risk_tier"))

    irreversible = _is_irreversible(kind, title)
    # RiskTier scale: 0=READ_ONLY, 1=REVERSIBLE, 2=EXTERNAL, 3=IRREVERSIBLE_OR_MONEY —
    # approval is required from EXTERNAL up. GOV-038: this comparison used to be
    # inverted (`tier <= 2`), so a tier-3 money task previewed as "auto-approvable"
    # while a tier-0 read required approval; the unknown-tier default (3) now fails
    # closed instead of open.
    requires_approval = irreversible or tier >= 2
    if autonomy_level is not None and autonomy_level != "act":
        requires_approval = True

    from .file_undo import kept_copy

    kept = kept_copy(kind)
    if kind in ("prompt_optimization", "agent_promotion"):
        from ..capability_manifests import ACTION_CAPABILITY_MANIFESTS

        target = t.get("agent") or payload.get("agent" if kind == "prompt_optimization" else "bench_agent", "")
        effects = []
        summary = ACTION_CAPABILITY_MANIFESTS[kind].description
    else:
        target = (payload.get("target") or payload.get("url") or payload.get("to")
                  or payload.get("recipient") or "")
        effects = [{"field": k, "value": payload[k]} for k in _EFFECT_KEYS if payload.get(k)]
        summary = (
            f"Would run '{kind or 'task'}'"
            + (f" → {target}" if target else "")
            # H065: never "reversible" about a task whose own tier says otherwise.
            + f"; {kept['label'] if kept else 'IRREVERSIBLE' if irreversible or tier >= 2 else 'reversible'}"
            + f"; {'approval required' if requires_approval else 'auto-approvable'}."
            # What the hub says this request keeps about people, on every card with a summary.
            + (f" Privacy: {payload['privacy_note']}" if payload.get("privacy_note") else "")
        )
    from .terminal_risk import task_risk

    # H481: named from a fixed catalogue, so no part of the command is quoted here.
    risk = task_risk(t)
    if risk is not None and risk["level"] != "none":
        summary = f"{summary} {risk['summary']}"
    return {
        **({"command_risk": risk} if risk is not None else {}),
        **({"kept_copy": kept} if kept is not None else {}),
        "kind": kind,
        "title": title,
        "target": target,
        "effects": effects,
        "irreversible": irreversible,
        "risk_tier": tier,
        "requires_approval": requires_approval,
        "summary": summary,
        # PNB-055: this was hard-coded False, so the Decision Inbox chip read
        # "would queue" forever. A preview never executes anything; the field
        # says what submission WOULD do — run without approval, or queue for it.
        "would_execute": not requires_approval,
    }
