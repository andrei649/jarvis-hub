"""Inbound webhook trigger endpoints (H10.8) — extracted from web.py (CLN-3).

H153/H200: a hook can be switched off without losing its token (PATCH), and
creating, switching and deleting one each write an audit row that names the hook,
its target and whether it is signed, never its token or signing secret.

H153 (the rest of a Hermes subscription): a hook's event list and prompt template,
set on create or by PATCH, and the receiver switch (setting
``webhooks.receiver_enabled``) that refuses every delivery at once.

H153 review: where a delivery goes (``deliver``: the log, or one of the owner's own
channels through ``send_to_target``; ``deliver_only`` skips the agent; quiet hours hold
a push, which is then noted on the hook), a description, a receiver switch that fails
closed and is read off the event loop, and a body cap.

H153 third round: a delivery reaches its channel for real (the quiet-hours rule ran for
the first time), a push that fails is recorded on the hook and is never a 500 after the
turn, the text goes as plain text, each hook is capped per hour, and the hook and the
receiver are read again after the turn, before anything is pushed.

H039 (the Hermes row closed): a declarative payload filter (``filter``, set on create or
by PATCH, checked after the event list and before anything runs; a delivery a rule turns
away is answered 202 and counted as filtered), and ``POST /api/webhooks/{id}/test``, a
signed sample delivery run through the same receive path dry, whose report says what a
real delivery like it would do.

H648: GitHub as the sender. A signed hook accepts GitHub's own signature header, GitHub's
delivery id makes a redelivery run once, and ``deliver: github_review`` has the hook's agent
review each pull request of one repository and leaves the review as a draft that waits for
the owner's approval (``agents/core/webhook_review.py``).

H479: a hook's ``transform`` (set on create or by PATCH, after a trial start of its container) runs
after the rules and before anything else: it drops the delivery (202, counted as filtered), or what
it printed is what goes on. One that could not decide is a 503, so the sender's retry runs.
"""

import asyncio
import contextlib
import json
import logging
import math
import re
import time
import unicodedata

from typing import Annotated

from fastapi import APIRouter, Request, Depends
from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictStr, WithJsonSchema,
                      model_validator)
from pydantic.json_schema import SkipJsonSchema

from agents.core.action_origin import INBOUND_ACTION_ORIGIN, bind_action_origin, reset_action_origin
from agents.core.security.taint import TaintedStr
from agents.core.turn_runtime import TURN_CAPACITY_REPLY, TURN_STALLED_REPLY, nothing_sent
from agents.core.security.log_redaction import scrub_record
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.web_helpers import error_json, nocache_json, shown_json
from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard, audit_door
from agents.core import webhook_transform
from agents.core.webhooks import (
    DELIVER_CHOICES, DELIVER_REVIEW, FILTER_OPS, MAX_FILTER_RULES, SIGNATURE_HEADERS, transform_digest)

logger = logging.getLogger("jarvis.webhooks")

router = APIRouter(tags=["webhooks"])

_webhook_store = None


def _get_webhook_store():
    global _webhook_store
    if _webhook_store is None:
        from agents.core.webhooks import WebhookStore
        _webhook_store = WebhookStore()
    return _webhook_store


def _event_name(value: str) -> str:
    from agents.core.webhooks import MAX_EVENT_NAME

    name = value.strip()
    if not name or len(name) > MAX_EVENT_NAME or not name.isprintable() or "," in name:
        raise ValueError(f"an event name is 1 to {MAX_EVENT_NAME} printable characters, no comma")
    return name


def _destination(value: str) -> str:
    from agents.core.webhooks import destination_problem

    problem = destination_problem(value)
    if problem:
        raise ValueError(problem)
    return value


def _filter_rules(value: list) -> list:
    from agents.core.webhooks import filter_problem

    problem = filter_problem(value)
    if problem:
        raise ValueError(problem)
    return value


def _repository(value: str) -> str:
    from agents.core.webhook_review import REPO_RULE, valid_repo

    if value and not valid_repo(value):
        raise ValueError(REPO_RULE)
    return value


def _transform_source(value: str) -> str:
    from agents.core.webhooks import transform_problem

    problem = transform_problem(value)
    if problem:
        raise ValueError(problem)
    return value


EventName = Annotated[StrictStr, AfterValidator(_event_name)]
EventList = Annotated[list[EventName], Field(max_length=32)]
PromptTemplate = Annotated[StrictStr, Field(max_length=2_000)]
# The schema names the choices; the validator (not an enum) gives a refused Hermes
# destination its own reason.
Destination = Annotated[StrictStr, AfterValidator(_destination),
                        WithJsonSchema({"type": "string", "enum": list(DELIVER_CHOICES)})]
Description = Annotated[StrictStr, Field(max_length=500)]
# H648 — the one GitHub repository (owner/name) a github_review hook reviews; "" for none.
Repository = Annotated[StrictStr, Field(max_length=140), AfterValidator(_repository)]
# H479 — the owner's Python program over each delivery; "" for none.
Transform = Annotated[StrictStr, AfterValidator(_transform_source)]
# H039 — the payload filter: the store's own validator names the rule at fault; the schema
# shows a rule's shape (a dotted path, one of the ops, and the value the op takes).
FilterRules = Annotated[list[dict], AfterValidator(_filter_rules), WithJsonSchema({
    "type": "array", "maxItems": MAX_FILTER_RULES,
    "items": {"type": "object", "required": ["path", "op"], "additionalProperties": False,
              "properties": {"path": {"type": "string", "maxLength": 128},
                             "op": {"type": "string", "enum": list(FILTER_OPS)},
                             "value": {}}},
})]


class WebhookCreateBody(BaseModel):
    """A new hook. A field this model does not know is refused (a Hermes-shaped create
    that carries ``skills`` or ``deliver_chat_id`` hears no, rather than a silent drop)."""
    model_config = ConfigDict(extra="forbid")
    target: str = Field(..., max_length=128)
    target_type: str = Field("agent", pattern="^(agent|workflow)$")
    name: str = Field("", max_length=128)
    signed: bool = False   # H16.4 — require an HMAC X-Signature-256 (or GitHub's header)
    events: EventList = Field(default_factory=list)   # H153 — empty: every event
    prompt: PromptTemplate = ""                        # H153 — empty: the payload's text
    deliver: Destination = "log"                       # H153 review — where the result goes
    deliver_only: StrictBool = False                   # H153 review — skip the agent
    description: Description = ""
    filter: FilterRules = Field(default_factory=list)  # H039 — empty: no rule
    repo: Repository = ""                              # H648 — for deliver=github_review
    transform: Transform = ""                          # H479 — runs in a container; empty: none

    @model_validator(mode="after")
    def _somewhere_to_go(self):
        from agents.core.webhooks import TRANSFORM_NOT_FOR_REVIEWS, delivery_problem, review_problem

        problem = (delivery_problem(self.deliver, self.deliver_only)
                   or review_problem(self.deliver, self.repo, signed=self.signed,
                                     target_type=self.target_type, deliver_only=self.deliver_only)
                   or (TRANSFORM_NOT_FOR_REVIEWS if self.transform.strip() and self.deliver == DELIVER_REVIEW else ""))
        if problem:
            raise ValueError(problem)
        return self


class WebhookUpdateBody(BaseModel):
    """H153 — what PATCH may change; at least one field, and none of them null (the
    schema says so too: a null is not advertised)."""
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | SkipJsonSchema[None] = None
    events: EventList | SkipJsonSchema[None] = None
    prompt: PromptTemplate | SkipJsonSchema[None] = None
    deliver: Destination | SkipJsonSchema[None] = None
    deliver_only: StrictBool | SkipJsonSchema[None] = None
    description: Description | SkipJsonSchema[None] = None
    filter: FilterRules | SkipJsonSchema[None] = None
    repo: Repository | SkipJsonSchema[None] = None
    transform: Transform | SkipJsonSchema[None] = None

    @model_validator(mode="after")
    def _a_real_change(self):
        if not self.model_fields_set:
            raise ValueError("nothing to change")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class WebhookTestBody(BaseModel):
    """H039 — what a test delivery carries, each part optional: the event it names (else
    the hook's first subscribed event, else ``test``) and its JSON object payload (else
    a small sample that says it is a test)."""
    model_config = ConfigDict(extra="forbid")
    event: EventName | SkipJsonSchema[None] = None
    payload: dict | SkipJsonSchema[None] = None


class WebhookTestReport(BaseModel):
    """What a test delivery found (H039): how it authenticated and whether the receiver
    accepted that, the receiver's and the hook's switches, and what a real delivery like
    it would do (``outcome``: run, deliver_only, skipped, filtered or refused, with the
    HTTP status a sender would see and the reason when it would not run)."""
    event: str
    auth: str                    # "hmac" or "token": how the sample authenticated
    authenticated: bool          # the receiver's own check accepted it
    receiver: str                # "on", "off" or "unreadable"
    enabled: bool
    outcome: str
    status: int
    reason: str = ""
    target: str
    deliver: str
    deliver_only: bool
    text: str = ""               # what the agent or channel would receive (cut)
    sample: dict                 # the headers (credential masked) and payload a sender posts


class WebhookTestReply(BaseModel):
    ok: bool
    test: WebhookTestReport


def _printable(value, limit: int = 128) -> str:
    """One line of printable text: a target cannot forge a second audit line."""
    return "".join(ch if ch.isprintable() else " " for ch in str(value))[:limit]


def _quoted(value, limit: int = 160) -> str:
    """A JSON string (quotes and control characters escaped): an owner-chosen target
    cannot pass off its own text as the row's id or flags."""
    return json.dumps(str(value)[:limit])


async def _audit_webhook(action: str, record: dict) -> None:
    """H153 — a hook created, switched or deleted: its id, target and signed flag,
    never its token or signing secret (the precedent is admin._audit_settings_change)."""
    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch else None
    if audit is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    target = f"{record.get('target_type')}:{record.get('target')}"
    events = json.dumps(record.get("events") or [], ensure_ascii=False)
    prompt = record.get("prompt") if isinstance(record.get("prompt"), str) else ""
    store = _get_webhook_store()
    source = store.stored_transform(record)
    script = "unreadable" if source is None else f"sha256:{transform_digest(source)[:16]}" if source else "none"
    rules = store.stored_filter(record)
    rule_count = "unreadable" if rules is None else f"{len(rules)} rule" + ("" if len(rules) == 1 else "s")
    preview = (f"webhook {action}: id={_printable(record.get('id'))} target={_quoted(target)} "
               f"transform={script} events={events} prompt={len(prompt)} chars filter={rule_count} "
               f"deliver={store.destination(record)} deliver_only={store.delivers_only(record)} "
               f"repo={_quoted(store.review_repo(record))} "
               f"signed={bool(record.get('signed'))} enabled={store.is_enabled(record)}")
    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE,
            timestamp=time.time(),
            content_preview=preview,
            action_taken=f"webhook_{action}",
        ))
    except Exception:
        logger.warning("webhook %s: the audit row could not be written", action, exc_info=True)


# SEC-1: webhook *management* is admin-only. Creating a webhook mints a trigger
# token and a webhook can run an agent/workflow, so an unguarded management
# surface defeats the trigger's own token/HMAC auth. The trigger route below
# stays open by design — it authenticates per-webhook (token or HMAC).
@router.get("/api/webhooks", dependencies=[Depends(admin_guard)])
async def list_webhooks():
    """List configured inbound webhooks (tokens masked)."""
    return shown_json({"webhooks": _get_webhook_store().list()})      # H495


async def _transform_refusal(source: str):
    """H479 — why *source* cannot be saved as a transform, as an answer, or None. It is tried
    where it will run: a hook never keeps a script that this computer cannot start."""
    if not source.strip():
        return None
    problem = await webhook_transform.check(get_orch(), source)
    return nocache_json({"error": problem.reason}, status_code=problem.status) if problem is not None else None


@router.post("/api/webhooks", dependencies=[Depends(admin_guard)])
async def create_webhook(body: WebhookCreateBody):
    """Create an inbound webhook; the token is returned ONCE."""
    refusal = await _transform_refusal(body.transform)
    if refusal is not None:
        return refusal
    try:
        rec = _get_webhook_store().create(body.target, body.target_type, body.name, signed=body.signed,
                                          events=body.events, prompt=body.prompt, deliver=body.deliver,
                                          deliver_only=body.deliver_only, description=body.description,
                                          filter=body.filter, repo=body.repo, transform=body.transform)
    except ValueError as exc:
        return error_json(exc, 400, "invalid webhook target")
    await _audit_webhook("create", rec)
    # H495: the token and the signing secret are shown this once; what was typed is masked.
    return nocache_json({**scrub_record(rec), **{key: rec[key] for key in ("token", "signing_secret") if key in rec}})


@router.patch("/api/webhooks/{hook_id}", dependencies=[Depends(admin_guard)])
async def update_webhook(hook_id: str, body: WebhookUpdateBody):
    """Switch a hook on or off, or change its event list or prompt template (H153).
    It keeps its token; a disabled hook refuses every delivery after authentication."""
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    store = _get_webhook_store()
    current = store.get(hook_id)
    try:
        changes = restore_edit({name: (current or {}).get(name) for name in changes}, changes)      # as the list showed it
    except MaskedEdit as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    if current is not None and {"deliver", "deliver_only", "repo", "transform"} & set(changes):
        from agents.core.webhooks import delivery_problem

        problem = delivery_problem(changes.get("deliver", store.destination(current)),
                                   changes.get("deliver_only", store.delivers_only(current))) \
            or store.review_change_problem(current, **{key: changes[key] for key in
                                                       ("deliver", "deliver_only", "repo", "transform")
                                                       if key in changes})
        if problem:      # a fixed sentence, not exception text
            return nocache_json({"error": problem}, status_code=422)
    if current is not None and changes.get("transform", current.get("transform")) != current.get("transform"):
        refusal = await _transform_refusal(changes["transform"])
        if refusal is not None:
            return refusal
    try:
        rec = store.update(hook_id, **changes)
    except ValueError as exc:
        return error_json(exc, 422, "invalid webhook change")
    if rec is None:
        return nocache_json({"error": "webhook not found"}, status_code=404)
    if set(changes) == {"enabled"}:
        await _audit_webhook("enable" if body.enabled else "disable", rec)
    else:
        await _audit_webhook("update", rec)
    return shown_json({"ok": True, "webhook": rec})


@router.delete("/api/webhooks/{hook_id}", dependencies=[Depends(admin_guard)])
async def delete_webhook(hook_id: str):
    store = _get_webhook_store()
    rec = store.get(hook_id)
    ok = store.delete(hook_id)
    if ok and rec is not None:
        await _audit_webhook("delete", rec)
    if not ok:
        return nocache_json({"ok": False, "error": "webhook not found"}, status_code=404)
    return nocache_json({"ok": True})


def _masked_credential(headers: dict) -> dict:
    """The sample's headers as the report shows them: the token and the signature are
    cut to a hint. The signature is the HMAC of this very body, which an admin could
    replay to run the hook; the report is for reading, not for sending."""
    shown = dict(headers)
    if "x-signature-256" in shown:
        shown["x-signature-256"] = shown["x-signature-256"][:15] + "…"      # "sha256=" + 8 hex
    if "x-webhook-token" in shown:
        shown["x-webhook-token"] = shown["x-webhook-token"][:4] + "…"
    return shown


@router.post("/api/webhooks/{hook_id}/test", dependencies=[Depends(admin_guard)], response_model=WebhookTestReply)
async def test_webhook(hook_id: str, body: WebhookTestBody | None = None):
    """H039 — a signed test delivery, dry. The hub builds a sample for the hook's event
    (or the one given), signs it the way a sender must (the HMAC of the raw body, or the
    token header), verifies it with the receiver's own checks and runs it through the
    same event, filter and template path as a real delivery, without running the target,
    pushing anywhere or counting a call. The report says what a real delivery like it
    would do and shows the sample as a sender posts it, with the credential masked."""
    from agents.core import safe_mode
    from agents.core.webhooks import RECEIVER

    store = _get_webhook_store()
    hook = store.get(hook_id)
    if hook is None:
        return nocache_json({"error": "webhook not found"}, status_code=404)
    sample = store.sample_delivery(hook_id, event=body.event if body else None,
                                   payload=body.payload if body else None)
    headers, raw = sample["headers"], sample["raw"]
    if hook.get("signed"):
        auth, authenticated = "hmac", store.verify_delivery(hook_id, raw, headers)
    else:
        auth, authenticated = "token", store.verify(hook_id, headers.get("x-webhook-token", ""))
    state = await RECEIVER.astate()
    receiver = "off" if safe_mode.enabled() else {True: "on", False: "off"}.get(state, "unreadable")
    enabled = store.is_enabled(hook)
    kind, event, text, reason = _classify(store, hook, headers, raw)
    if receiver == "on" and authenticated and enabled and kind == RUN:
        kind, text, reason = await _transform(store, hook, raw, event, text)
    # In the order the trigger decides: the receiver, the credential, the hook's switch,
    # then what the delivery itself is.
    status = 200
    if receiver != "on":
        outcome, status = "refused", 503
        reason = "the webhook receiver is off" if receiver == "off" else "the webhook receiver's state cannot be read"
    elif not authenticated:
        outcome, status, reason = "refused", 401, f"invalid or missing {'signature' if auth == 'hmac' else 'token'}"
    elif not enabled:
        outcome, status, reason = "refused", 403, "webhook disabled"
    elif kind == FAILED:
        outcome, status = "refused", 503
    elif kind != RUN:
        outcome, status = kind, 202
    else:
        outcome = "deliver_only" if store.delivers_only(hook) else RUN
    report = WebhookTestReport(
        event=event or sample["event"], auth=auth, authenticated=authenticated, receiver=receiver,
        enabled=enabled, outcome=outcome, status=status, reason=reason,
        target=f"{hook.get('target_type')}:{hook.get('target')}", deliver=store.destination(hook),
        deliver_only=store.delivers_only(hook), text=text[:500],
        sample={"headers": _masked_credential(headers), "payload": sample["payload"]})
    try:
        store.mark_tested(hook_id, outcome, reason)
    except Exception:
        logger.warning("webhook %s: the test outcome could not be saved", hook_id, exc_info=True)
    await _audit_webhook("test", hook)
    return _answer(WebhookTestReply(ok=True, test=report).model_dump())


#: The largest body a delivery may carry (a GitHub push with hundreds of commits is a
#: few megabytes). A larger one is refused with 413 once the cap is crossed, before the
#: rest is read, because the trigger holds the raw body to check its signature.
MAX_BODY_BYTES = 5 * 1024 * 1024


async def _receiver_refusal():
    """H153 — the platform-level switch (setting ``webhooks.receiver_enabled``, on by
    default), read off the event loop through ``webhooks.RECEIVER``, which fails closed:
    off, and a store that cannot be read, both refuse. The refusal, or None to go on."""
    from agents.core import safe_mode
    from agents.core.webhooks import RECEIVER

    if safe_mode.enabled():
        # H490: an owner-configured hook starts agent runs and pushes out; not in safe mode.
        safe_mode.note("outbound_webhooks")
        return nocache_json({"error": "the webhook receiver is off in safe mode"}, status_code=503)
    state = await RECEIVER.astate()
    if state is True:
        return None
    if state is None:
        return nocache_json({"error": "the webhook receiver's state cannot be read"}, status_code=503)
    return nocache_json({"error": "the webhook receiver is off"}, status_code=503)


async def _capped_body(request: Request):
    """The raw body, or None when it is larger than :data:`MAX_BODY_BYTES`."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


#: The router's clock (seconds since the epoch): quiet hours read the local hour from it.
_now = time.time


def _quiet_hours(orch) -> bool:
    """The owner's night, as the jobs read it: ``ambient.quiet_hours_start`` to
    ``ambient.quiet_hours_end`` (22 to 7 by default), hours taken modulo 24, on the
    router's clock read in the app zone the jobs use (H450), not the host's."""
    from agents.core.autonomy.jobs import (
        DEFAULT_QUIET_END, DEFAULT_QUIET_START, QUIET_END_SETTING, QUIET_START_SETTING, quiet_hour, setting_hour)
    from agents.core.autonomy.schedule_runtime import is_night

    return is_night(quiet_hour(_now()),
                    start=setting_hour(orch, QUIET_START_SETTING, DEFAULT_QUIET_START),
                    end=setting_hour(orch, QUIET_END_SETTING, DEFAULT_QUIET_END))


#: Where the whole text of a delivery is kept, by what produced it: ``(the quiet-hours
#: note, the cut note)``. An agent's reply is in its session; the rendered text of a
#: deliver-only hook and a workflow's output are not kept by this route.
_KEPT = {
    True: ("the reply is in the session", "the whole reply is in the session"),
    False: ("the text was not kept", "the rest was not kept"),
}


#: Characters that render as nothing but are not format or control characters: the
#: combining grapheme joiner, the Hangul fillers, Mongolian variation selectors and the
#: blank braille pattern (review-H153e NIT-1).
_BLANKS = "\u034f\u115f\u1160\u180b\u180c\u180d\u180f\u2800\u3164\uffa0"
#: A zero-width joiner and non-joiner stay (an emoji sequence, a Persian word), and so do
#: a newline and a tab.
_KEPT_FORMAT = "\n\t\u200c\u200d"


def _hidden_class() -> str:
    """Every format (Cf) and control (Cc) character but :data:`_KEPT_FORMAT`, plus
    :data:`_BLANKS`, as one regex character class of ranges: the bidi controls and marks,
    zero-width spaces, word joiners, invisible operators, the soft hyphen, the BOM, the
    interlinear annotation and musical format characters, and the TAG plane (the "ASCII
    smuggling" alphabet). Planes 0, 1 and 14 hold every one of them."""
    points = [cp for plane in (range(0x0000, 0x20000), range(0xE0000, 0xF0000)) for cp in plane
              if (unicodedata.category(chr(cp)) in ("Cf", "Cc") and chr(cp) not in _KEPT_FORMAT)
              or chr(cp) in _BLANKS]
    ranges, start = [], None
    for index, cp in enumerate(points):
        if start is None:
            start = cp
        if index + 1 == len(points) or points[index + 1] != cp + 1:
            ranges.append(re.escape(chr(start)) + ("" if start == cp else "-" + re.escape(chr(cp))))
            start = None
    return "[" + "".join(ranges) + "]"


#: A subdivision flag emoji (🏴, TAG letters, CANCEL TAG: England, Scotland, Wales) is
#: ordinary text, as heartbeat reads it; any other TAG character hides text.
_FLAG_EMOJI = "\U0001F3F4[\U000E0030-\U000E0039\U000E0061-\U000E007A]{1,8}\U000E007F"
_HIDDEN = re.compile(f"({_FLAG_EMOJI})|{_hidden_class()}")
_SURROGATE = re.compile("[\ud800-\udfff]")


def _visible(text: str) -> str:
    """*text* as the owner will read it: nothing hidden, and a lone surrogate (which no
    transport can encode) as U+FFFD. Linear time: no markup is rendered."""
    return _SURROGATE.sub("\ufffd", _HIDDEN.sub(lambda m: m.group(1) or "", text))


def _record(store, hook_id: str, channel: str, ok: bool, reason: str = "") -> dict:
    """Note a delivery's outcome on the hook (a note that cannot be saved is logged, not
    raised: the delivery happened either way) and answer it."""
    try:
        store.mark_delivered(hook_id, channel, ok, reason)
    except Exception:
        logger.warning("webhook %s: the delivery outcome could not be saved", hook_id, exc_info=True)
    return {"channel": channel, "ok": True} if ok else {"channel": channel, "ok": False, "reason": reason}


async def _deliver(orch, store, hook: dict, text: str, event: str, *, in_session: bool) -> dict:
    """Send a delivery's result where the hook says, and note how it went. Never raises:
    whatever fails is recorded on the hook and answered, so a sender is never told 500
    after its turn ran. *in_session* is whether the whole text is in a session (an
    agent's reply) or kept nowhere (deliver-only text, a workflow's output)."""
    try:
        return await _push(orch, store, hook, text, event, in_session=in_session)
    except Exception as exc:
        logger.warning("webhook %s: the delivery failed", hook.get("id"), exc_info=True)
        return _record(store, hook["id"], store.destination(hook), False, f"the delivery failed: {type(exc).__name__}")


async def _push(orch, store, hook: dict, text: str, event: str, *, in_session: bool) -> dict:
    from agents.core.channels import outbound
    from agents.core.webhooks import DELIVER_LOG, PUSH_CHANNELS, PUSHES, RECEIVER, _event_name

    hook_id = hook["id"]
    # The turn can take minutes: what the owner did meanwhile (switched the hook or the
    # receiver off, deleted the hook, moved it to another channel) decides the push.
    live = store.get(hook_id)
    if live is None:
        return {"channel": store.destination(hook), "ok": False,
                "reason": "the hook was deleted before its delivery: not sent"}
    channel = store.destination(live)
    if channel == DELIVER_LOG:
        if store.delivers_only(hook):
            return _record(store, hook_id, channel, False,
                           "deliver only to the log keeps nothing: the text was dropped")
        return _record(store, hook_id, channel, True)
    if not store.is_enabled(live):
        return _record(store, hook_id, channel, False, "the hook was switched off before its delivery: not sent")
    receiver = await RECEIVER.astate()
    if receiver is not True:
        return _record(store, hook_id, channel, False,
                       "the webhook receiver was switched off before this delivery: not sent" if receiver is False
                       else "the webhook receiver's state cannot be read: not sent")
    kept, rest = _KEPT[in_session]
    if channel in PUSH_CHANNELS and _quiet_hours(orch):
        return _record(store, hook_id, channel, False, f"quiet hours: not pushed; {kept}")
    if not PUSHES.allow(hook_id):
        return _record(store, hook_id, channel, False,
                       f"over this hook's push limit ({PUSHES.limit} an hour): not pushed; {kept}")
    label = _event_name(str(live.get("name") or live.get("target") or "webhook"), 80)
    subject = f"Webhook {label}" + (f" - {_event_name(event, 64)}" if event else "")
    # The text as written: the sender wrote it, or steered the turn that did, so no
    # markup is rendered (a link shows its address) and nothing is rewritten. Rendering
    # it here cost quadratic time on one long line of a 5 MiB body, on the event loop
    # (H153 fourth review); what is left is linear and cut before it is sent.
    body = _visible(str(text or ""))
    room = outbound.MAX_TEXT_CHARS - len(subject) - 2
    if len(body) > room:
        note = f"… (cut: {rest})"
        body = body[:room - len(note)] + note
    result = await outbound.send_to_target(orch, channel, body, subject=subject, source=f"webhook:{hook_id}",
                                           plain=True)
    ok = bool(result.get("ok"))
    return _record(store, hook_id, channel, ok, "" if ok else str(result.get("reason") or "not delivered"))


def _run_order(pipeline) -> list:
    """The pipeline's steps in the order they run (its batches, in turn), or as listed
    when the order cannot be worked out: a pipeline listed out of dependency order still
    ends with the step that ran last."""
    steps = list(getattr(pipeline, "steps", None) or [])
    batches = getattr(pipeline, "execution_batches", None)
    if callable(batches):
        try:
            ordered = [step for batch in batches() for step in batch]
        except Exception:        # a cycle: the engine refused to run it anyway
            return steps
        if len(ordered) == len(steps):
            return ordered
    return steps


def _steps_that_ran(pipeline, result) -> list[str]:
    """The ids of the steps that left an output, in the order they ran."""
    if not isinstance(result, dict):
        return []
    return [step.id for step in _run_order(pipeline)
            if isinstance(getattr(step, "id", None), str) and result.get(step.id) is not None]


def _workflow_output(pipeline, result) -> tuple[str, str]:
    """``(text, "")``, the last step's output, which is what a workflow run hands on; or
    ``("", why)`` when there is none. A run that failed delivers nothing: an earlier
    step's output is not the run's result. A step with no output did not run (the run
    stopped early), so the last step that ran is the one read."""
    from agents.core.webhooks import _event_name

    if not isinstance(result, dict):
        return "", "the workflow returned no result"
    if result.get("_ok") is False:
        errors = result.get("_errors")
        failed = [_event_name(step, 64) for step in errors if isinstance(step, str)] if isinstance(errors, list) else []
        if result.get("_hub_full"):
            # H061: earlier steps ran, so this outcome is kept: a retry would run them again.
            return "", (f"the workflow stopped part-way, no free place at {', '.join(failed)} on a full hub: "
                        "nothing delivered, and a retry with the same key does not run it again")
        return "", "the workflow run failed" + (f" at {', '.join(failed)}" if failed else "") + ": nothing delivered"
    for step in reversed(_run_order(pipeline)):
        out = result.get(getattr(step, "id", None))
        if out is None:
            continue
        if isinstance(out, str) and out.startswith("[error:"):
            return "", "the workflow's last step failed: nothing delivered"
        if isinstance(out, str) and out.strip():
            return out, ""
        return "", "the workflow's last step produced no text"
    return "", "the workflow produced no text"


def _encodable(value):
    """*value* as JSON can carry it: a lone surrogate becomes U+FFFD and a number JSON
    has no spelling for (NaN, an infinity) becomes null. The answer to a sender is
    written after its turn ran and its push went out; it must never fail to encode."""
    if isinstance(value, str):
        return _SURROGATE.sub("\ufffd", value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {_encodable(str(key)): _encodable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encodable(item) for item in value]
    if value is None or isinstance(value, (bool, float)):
        return value
    if isinstance(value, int) and abs(value) < 10 ** 4000:
        return value
    # Anything else JSON cannot carry (a date, bytes, a set, an object, an int past the
    # interpreter's digit limit) is answered as its text (review-H153e NIT-3).
    try:
        return _SURROGATE.sub("\ufffd", str(value))
    except Exception:
        return None


def _answer(content: dict, status_code: int = 200):
    return nocache_json(_encodable(content), status_code=status_code)


def _skipped(store, hook_id: str, event: str, reason: str):
    store.mark_skipped(hook_id, event)
    return nocache_json({"ok": True, "skipped": reason}, status_code=202)


def _filtered(store, hook_id: str, reason: str):
    """H039, H479 — a delivery the payload filter or the transform turned away: answered 202 (the sender does
    not retry), never run, counted as filtered. The sender is told only that it was: the
    rule (the owner's path, op and value) and the part of the sender's own field it echoes
    stay on the hook (``last_filtered_rule``, admin) and in the admin test report."""
    store.mark_filtered(hook_id, reason)
    return nocache_json({"ok": True, "filtered": True}, status_code=202)


#: What ``_classify`` decides about an authenticated delivery of an enabled hook.
RUN, SKIPPED, FILTERED = "run", "skipped", "filtered"
#: What ``_transform`` adds: the script reached no decision, so the sender's retry must run.
FAILED = "failed"


def _payload(raw: bytes):
    """A delivery's body: its JSON, or its text when it is none."""
    try:
        return json.loads(raw) if raw else {}
    except Exception:
        return raw.decode("utf-8", "replace")


async def _transform(store, live: dict, raw: bytes, event: str, text: str) -> tuple[str, str, str]:
    """``(kind, text, reason)`` for a delivery the event list and the rules let through (H479):
    as it was when the hook has no transform, else what its transform made of it."""
    source = store.stored_transform(live)
    if source == "":
        return RUN, text, ""
    if source is None:
        return FAILED, "", "the hook's transform is unreadable: save it again, or remove it"
    try:
        given = await asyncio.to_thread(
            lambda: webhook_transform.delivery_input(event, _payload(raw), text))
        made = await webhook_transform.run(get_orch(), live["id"], source, given)
    except webhook_transform.TransformFailed as exc:
        return FAILED, "", exc.reason
    return (FILTERED, "", made.dropped) if made.dropped else (RUN, made.text, "")


async def _changed_meanwhile(store, live: dict, hook_id: str) -> str:
    """Why a delivery whose transform took its time must not go on now, or ""."""
    from agents.core import estop

    if await _receiver_refusal() is not None:
        return "the webhook receiver was switched off while the transform ran"
    if await asyncio.to_thread(estop.is_engaged):
        return "the emergency stop came on while the transform ran"
    current = store.get(hook_id)
    if current is None or store.settings_of(current) != store.settings_of(live):
        return "the hook was changed while its transform ran"
    return ""


def _transform_failed(store, hook_id: str, channel: str, reason: str):
    """The owner reads why on the hook; the sender is told to try again (a 5xx gives an
    idempotency key back)."""
    _record(store, hook_id, channel, False, reason)
    answer = nocache_json({"ok": False, "error": "the webhook's transform could not run; try again"}, status_code=503)
    answer.headers["Retry-After"] = "30"
    return answer


def _classify(store, live: dict, headers, raw: bytes) -> tuple[str, str, str, str]:
    """``(kind, event, text, reason)`` for a delivery, from the live record: the event
    list (H153), then the payload filter (H039), then the prompt template. *kind* is
    :data:`RUN` with the text the target receives, or :data:`SKIPPED` / :data:`FILTERED`
    with the reason. Pure: nothing is counted or run, so a test delivery reads it too."""
    from agents.core.webhooks import (
        delivery_event, event_subscribed, extract_input, filter_verdict, render_prompt)

    payload = _payload(raw)
    event = delivery_event(headers, payload)
    events = store.stored_events(live)
    if events is None:
        return SKIPPED, event, "", "the hook's event list is unreadable"
    if events and not event:
        return SKIPPED, event, "", "the delivery names no event"
    if events and not event_subscribed(events, event):
        return SKIPPED, event, "", f"event '{event}' is not subscribed"
    rules = store.stored_filter(live)
    if rules is None:
        return FILTERED, event, "", "the hook's filter is unreadable"
    verdict = filter_verdict(rules, payload, event) if rules else ""
    if verdict:
        return FILTERED, event, "", verdict
    if store.destination(live) == DELIVER_REVIEW:
        pull, reason = _pull_request(store, live, payload, event)
        if pull is None:
            return SKIPPED, event, "", reason
        return RUN, event, f"Review {pull.label} at commit {pull.head}: {pull.title}", ""
    template = live.get("prompt") if isinstance(live.get("prompt"), str) else ""
    text = render_prompt(template, payload, event) if template else extract_input(payload)
    if not text.strip() and store.stored_transform(live) == "":     # a transform reads the payload itself
        return SKIPPED, event, "", ("the prompt template rendered nothing" if template
                                    else "the delivery carries no text")
    return RUN, event, text, ""


def _pull_request(store, live: dict, payload, event: str):
    """``(pull request, "")`` when a ``github_review`` hook reviews this delivery, else
    ``(None, why)`` (H648). A record edited by hand into a shape the API refuses (no
    signing secret, no repository) reviews nothing."""
    from agents.core.webhook_review import read_delivery

    problem = store.review_change_problem(live)
    if problem:
        return None, problem
    pull, reason = read_delivery(payload, event, store.review_repo(live))
    if pull is not None and store.was_reviewed(live, pull.key):
        return None, "this commit of the pull request was already reviewed"
    return pull, reason


@router.post("/api/webhooks/{hook_id}")
async def trigger_webhook(hook_id: str, request: Request):
    """Token-authenticated trigger → runs the configured agent/workflow.

    H659: a delivery that carries an ``Idempotency-Key`` is run once per key and hook; a
    retry gets the first delivery's outcome back (not its reply) and nothing runs again."""
    from agents.core import idempotency

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    refusal = idempotency.check_header(request, fallback=DELIVERY_ID_HEADER)
    if refusal is not None:
        return refusal
    # H153 — the receiver switch is read before the body (a refusal reads no body) and
    # again after authentication (a switch that lands mid-body).
    refusal = await _receiver_refusal()
    if refusal is not None:
        return refusal
    store = _get_webhook_store()
    hook = store.get(hook_id)
    if hook is None:
        return nocache_json({"error": "webhook not found"}, status_code=404)

    raw = await _capped_body(request)
    if raw is None:
        return nocache_json({"error": f"the body is larger than {MAX_BODY_BYTES} bytes"}, status_code=413)
    if hook.get("signed"):
        # H16.4: signed sources authenticate via HMAC over the raw body, under Nerva's
        # header or GitHub's own (H648).
        admitted = store.verify_delivery(hook_id, raw, request.headers)
        audit_door(request, "webhook", ok=admitted,   # H512
                   supplied=any(request.headers.get(name) for name in SIGNATURE_HEADERS))
        if not admitted:
            return nocache_json({"error": "invalid or missing signature"}, status_code=401)
    else:
        token = request.headers.get("x-webhook-token") or request.query_params.get("token", "")
        admitted = store.verify(hook_id, token)
        audit_door(request, "webhook", ok=admitted, supplied=bool(token))
        if not admitted:
            return nocache_json({"error": "invalid or missing token"}, status_code=401)
    # H153 — the switch is read from the live record, after authentication: the body
    # read above can take any time, and a switch-off that lands during it must stop
    # this delivery too. A caller without the token or secret learns nothing about
    # it, and a refused delivery is not counted as a call.
    live = store.get(hook_id)
    if live is None:
        return nocache_json({"error": "webhook not found"}, status_code=404)
    refusal = await _receiver_refusal()
    if refusal is not None:
        return refusal
    live = store.get(hook_id)           # the read above awaited: take the record as it is now
    if live is None:
        return nocache_json({"error": "webhook not found"}, status_code=404)
    if not store.is_enabled(live):
        return nocache_json({"error": "webhook disabled"}, status_code=403)

    # H659 — reserved after authentication (a caller without the token or secret cannot
    # burn a key) and before the delivery is counted, run or sent; off the event loop.
    started = await asyncio.to_thread(idempotency.begin, request, f"webhook:{hook_id}", raw,
                                      fallback=DELIVERY_ID_HEADER)
    if started.refusal is not None:
        return started.refusal
    if started.replay is not None:
        return idempotency.replayed(started.replay.ref or {}, started.replay.status_code or 200)
    if store.destination(live) == DELIVER_REVIEW:
        return await _answer_review(_claimed(orch, store, hook, live, hook_id, raw, request, started))
    return await _claimed(orch, store, hook, live, hook_id, raw, request, started)


#: H648 — GitHub gives every delivery an id and sends it again when the owner presses
#: Redeliver. It is the delivery's key when there is no ``Idempotency-Key``.
DELIVERY_ID_HEADER = "X-GitHub-Delivery"

#: How long a review's sender is kept waiting: GitHub gives up after 10 seconds and calls the
#: delivery failed, and a review takes longer. Past it the sender hears that the review is
#: running, and how it ends is on the hook (its last delivery).
REVIEW_ANSWER_SECONDS = 8.0
#: The reviews still running after their sender was answered (a task nobody holds is dropped).
_REVIEWS: set[asyncio.Task] = set()


async def _answer_review(work):
    """Run a review as its own task and answer its sender within :data:`REVIEW_ANSWER_SECONDS`.
    A sender that hangs up does not stop it."""
    task = asyncio.create_task(work)
    _REVIEWS.add(task)
    task.add_done_callback(_review_ended)
    await asyncio.wait({task}, timeout=REVIEW_ANSWER_SECONDS)
    if task.done():
        return task.result()
    return nocache_json({"ok": True, "review": "running"}, status_code=202)


def _review_ended(task: asyncio.Task) -> None:
    _REVIEWS.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("webhook review: a review ended in an error (%s)", type(task.exception()).__name__)


async def _claimed(orch, store, hook: dict, live: dict, hook_id: str, raw: bytes, request: Request, started):
    """Run a delivery under its reservation, then keep its outcome or give the key back."""
    # A turn can outlast the stale window: the claim stays fresh while it runs, so a retry
    # waits for it rather than running a second one beside it.
    from agents.core import idempotency

    kept = started.claim.kept_alive() if started.claim is not None else contextlib.nullcontext()
    try:
        async with kept:
            response = await _run_delivery(orch, store, hook, live, hook_id, raw, request)
    except BaseException:
        if started.claim is not None:
            started.claim.release()     # the delivery did not finish: its retry runs
        raise
    if started.claim is not None:
        # A delivery the hook turned away did nothing: once the owner has changed the event
        # list or the filter, GitHub's Redeliver must read it again (H648).
        turned_away = (request.headers.get(idempotency.HEADER) is None
                       and bool({"skipped", "filtered"} & set(_answer_body(response))))
        if turned_away or _attempt_failed(store, hook, live, response):
            await asyncio.to_thread(started.claim.release)
        else:
            await asyncio.to_thread(started.claim.done, _public_outcome(response), response.status_code)
    return response


def _answer_body(response) -> dict:
    try:
        body = json.loads(response.body)
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


def _attempt_failed(store, hook: dict, live: dict, response) -> bool:
    """Whether a delivery did not do what it was sent for, so its retry must run: a 5xx, an
    agent turn that produced no answer (a failed model call is answered as text, never
    raised), or a deliver-only push that did not go out. A turn that answered is kept even
    when its push failed: a retry would run a second turn."""
    if response.status_code >= 500:
        return True
    body = _answer_body(response)
    if "skipped" in body or "filtered" in body:
        return False
    if store.destination(live) == DELIVER_REVIEW:
        return False                    # a review that failed is answered with a 5xx
    if store.delivers_only(live):
        delivery = body.get("delivery")
        return isinstance(delivery, dict) and delivery.get("ok") is False
    if hook["target_type"] == "agent":
        from agents.core.orchestrator import is_failed_turn_reply

        # A turn the hub ended keeps its key, as a workflow that had run a step does: what it had
        # started can still finish, and a retry would do it a second time.
        return (body.get("response") != TURN_STALLED_REPLY
                and is_failed_turn_reply(hook["target"], body.get("response")))
    return False


def _public_outcome(response) -> dict:
    """What a replayed delivery answers: whether it ran and where, never its reply or steps."""
    body = _answer_body(response)
    return {k: body[k] for k in ("ok", "target", "skipped", "filtered", "error")
            if isinstance(body.get(k), (bool, str))}


def _hub_full(store, hook_id: str, channel: str, target: str):
    """H061: the hub was full and no turn ran. The sender is told to try again; a 5xx gives
    its idempotency key back."""
    _record(store, hook_id, channel, False, "the hub was running as many turns as it may")
    busy = nocache_json({"ok": False, "target": target, "error": "the hub is busy; try again"}, status_code=503)
    busy.headers["Retry-After"] = "30"
    return busy


async def _run_delivery(orch, store, hook: dict, live: dict, hook_id: str, raw: bytes, request: Request):
    """Run one authenticated delivery of an enabled hook, as the route did before H659."""
    # H153 — the event list and the prompt template, H039 — the payload filter, all from
    # the live record. A delivery the list or a rule turns away is answered 202 (the
    # sender does not retry), is never run and is counted as skipped or filtered, not as
    # a call.
    kind, event, text, reason = _classify(store, live, request.headers, raw)
    if kind == SKIPPED:
        return _skipped(store, hook_id, event, reason)
    if kind == FILTERED:
        return _filtered(store, hook_id, reason)
    if store.stored_transform(live) != "":
        # H479 — before the delivery counts as a call: the script may drop it.
        kind, text, reason = await _transform(store, live, raw, event, text)
        reason = await _changed_meanwhile(store, live, hook_id) if kind == RUN else reason
        if kind == FILTERED:
            return _filtered(store, hook_id, reason)
        if reason:
            return _transform_failed(store, hook_id, store.destination(live), reason)
    store.mark_called(hook_id)
    # From here every way out notes the delivery's outcome on the hook, so the detail
    # pane never shows an earlier success for a call that delivered nothing.
    channel = store.destination(live)
    from agents.core.orchestrator import TURN_BUSY_REPLY
    from agents.core.session_access import outside_session, outside_turn

    # TASK-3: wrap external webhook payload text with taint provenance at ingress.
    tainted_text = TaintedStr(text, source=f"webhook:{hook_id}")

    if hook["target_type"] == "agent" and (channel == DELIVER_REVIEW or not store.delivers_only(live)):
        from agents.core import agent_overrides

        if not agent_overrides.is_on(orch, hook["target"], "webhook"):   # H260: no other agent runs it
            _record(store, hook_id, channel, False, f"{hook['target']} is turned off for webhooks: no turn ran")
            return nocache_json({"error": "agent unavailable"}, status_code=503)

    if channel == DELIVER_REVIEW:
        return await _run_review(orch, store, live, hook_id, json.loads(raw), event)

    if store.delivers_only(live):
        # Deliver only: the rendered text goes where the hook says, and no turn runs.
        delivery = await _deliver(orch, store, live, tainted_text, event, in_session=False)
        return _answer({"ok": True, "target": hook["target"], "delivery": delivery})

    if hook["target_type"] == "agent":
        try:
            # H435: the sender is not the owner, so each hook has a conversation of its own, and
            # one next to it for a delivery that comes while another is answered.
            reply = await outside_turn(orch, tainted_text, channel="webhook", who=str(hook_id), beside=True,
                                       agent_override=hook["target"])
        except Exception as exc:
            # The turn did not finish: say so on the hook, and let the sender's retry run it.
            _record(store, hook_id, channel, False, f"the turn failed: {type(exc).__name__}")
            raise
        if reply in (TURN_CAPACITY_REPLY, TURN_BUSY_REPLY):
            return _hub_full(store, hook_id, channel, hook["target"])
        delivery = await _deliver(orch, store, live, reply if isinstance(reply, str) else str(reply), event,
                                  in_session=True)
        if reply == TURN_STALLED_REPLY:
            # The owner hears it where the hook delivers, and the hook and the sender see a failure.
            delivery = _record(store, hook_id, channel, False, "the turn was ended: it made no progress for too long")
            return _answer({"ok": False, "target": hook["target"], "response": reply, "delivery": delivery})
        if nothing_sent(reply):                 # H260: the model set for this agent cannot answer
            delivery = _record(store, hook_id, channel, False, "the model set for the turn could not answer")
            return _answer({"ok": False, "target": hook["target"], "response": reply, "delivery": delivery})
        return _answer({"ok": True, "target": hook["target"], "response": reply, "delivery": delivery})

    # workflow target (requires the workflow engine)
    engine = getattr(orch, "workflow_engine", None)
    if engine is None or not hasattr(engine, "run"):
        _record(store, hook_id, channel, False, "workflow execution is not available on this hub")
        return nocache_json({"error": "workflow execution not available"}, status_code=501)
    from agents.core.routers.workflows import resolve_pipeline
    from agents.core.workflows.engine import never_started
    try:
        pipeline = resolve_pipeline(orch, hook["target"])
    except Exception as exc:
        _record(store, hook_id, channel, False, "the stored workflow is invalid")
        return error_json(exc, 200, "invalid stored pipeline", extra={"ok": False, "target": hook["target"]})
    if pipeline is None:
        _record(store, hook_id, channel, False, "workflow not found")
        return nocache_json({"ok": False, "error": "workflow not found", "target": hook["target"]}, status_code=404)
    # The text came from outside, so every step the workflow runs is an inbound turn.
    # The engine runs its steps through handle_input on the ``workflow`` channel,
    # which alone classifies as internal and trusted; bind_turn_action_origin never
    # downgrades an inbound parent, so this binding is what the kernel sees.
    origin_token = bind_action_origin(INBOUND_ACTION_ORIGIN)
    try:
        # H435: … and runs on the hook's own conversation, never on the one the owner has open.
        async with outside_session(orch, channel="webhook", who=str(hook_id), beside=True, one_turn=False):
            result = await engine.run(pipeline, initial_input=tainted_text)
    except Exception as exc:
        _record(store, hook_id, channel, False, f"the workflow run failed: {type(exc).__name__}")
        return error_json(exc, 200, "workflow run failed", extra={"ok": False, "target": hook["target"]})
    finally:
        reset_action_origin(origin_token)
    if never_started(result):
        return _hub_full(store, hook_id, channel, hook["target"])
    try:
        out, why = _workflow_output(pipeline, result)
    except Exception:
        logger.warning("webhook %s: the workflow's output could not be read", hook_id, exc_info=True)
        out, why = "", "the workflow's output could not be read: nothing delivered"
    delivery = (await _deliver(orch, store, live, out, event, in_session=False) if out
                else _record(store, hook_id, channel, False, why))
    ran_ok = result.get("_ok", True) is not False if isinstance(result, dict) else False
    # The steps that ran, never the run's context: it holds the sender's text and every
    # step's output (what the owner's tools returned), and the sender is not the owner.
    return _answer({"ok": ran_ok, "target": hook["target"], "steps": _steps_that_ran(pipeline, result),
                    "delivery": delivery})


async def _run_review(orch, store, live: dict, hook_id: str, payload, event: str):
    """H648 — review one pull request and leave the review as a draft for the owner. The
    sender hears whether a draft was made, never what it says."""
    from agents.core import webhook_review
    from agents.core.webhooks import RECEIVER

    pull, reason = _pull_request(store, live, payload, event)
    if pull is None:
        return _skipped(store, hook_id, event, reason)
    if not webhook_review.RUNNING.start(hook_id, pull.key):
        response = nocache_json({"error": "this commit of the pull request is being reviewed now"},
                                status_code=503)
        response.headers["Retry-After"] = "60"
        return response
    try:
        # A review of this commit may have ended since the record was read.
        if store.was_reviewed(store.get(hook_id) or {}, pull.key):
            return _skipped(store, hook_id, event, "this commit of the pull request was already reviewed")
        text = await webhook_review.review(orch, live, pull)
        # The review can take minutes: what the owner did meanwhile decides whether it is kept.
        now = store.get(hook_id)
        if now is None:
            raise webhook_review.ReviewFailed("the hook was deleted before its review ended: no draft", 410)
        if (store.destination(now) != DELIVER_REVIEW or not store.is_enabled(now)
                or store.review_repo(now).lower() != pull.repo.lower()):
            raise webhook_review.ReviewFailed("the hook was switched off or changed before its review ended: "
                                              "no draft", 503)
        if await RECEIVER.astate() is not True:
            raise webhook_review.ReviewFailed("the webhook receiver was switched off before this review ended: "
                                              "no draft", 503)
        if not text:
            store.mark_reviewed(hook_id, pull.key)
            delivery = _record(store, hook_id, DELIVER_REVIEW, False,
                               f"{pull.label}: nothing to say about this change, so no draft was made")
            return _answer({"ok": True, "target": live["target"], "delivery": delivery})
        task_id = webhook_review.draft(orch, hook_id, pull, text, live["target"])
        try:
            store.mark_reviewed(hook_id, pull.key)
        except Exception:
            logger.warning("webhook %s: the reviewed commit could not be saved", hook_id, exc_info=True)
        delivery = _record(store, hook_id, DELIVER_REVIEW, True)
        return _answer({"ok": True, "target": live["target"],
                        "delivery": {**delivery, "draft": task_id, "waits_for": "approval"}})
    except webhook_review.ReviewFailed as exc:
        _record(store, hook_id, DELIVER_REVIEW, False, f"{pull.label}: {exc.reason}")
        return nocache_json({"error": exc.reason}, status_code=exc.status)
    except Exception as exc:
        _record(store, hook_id, DELIVER_REVIEW, False, f"{pull.label}: the review failed: {type(exc).__name__}")
        raise
    finally:
        webhook_review.RUNNING.end(hook_id, pull.key)
