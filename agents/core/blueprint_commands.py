"""``/blueprint`` and ``/suggestions``: ready-made automations from a chat (H458, H074).

Both are owner commands. ``/blueprint <name>`` alone schedules nothing: it answers with the
filled-in line to send, and in the owner's own conversation it also asks for each value.
The answers come as ``/blueprint set <field> <value>``, never as the next message: an
ordinary message must not end up in a schedule, and one sent twice must not fill a second
field. ``/blueprint done`` proposes the result; only ``/suggestions accept`` schedules it.

``/suggestions`` shows what waits for the owner: the starters, what they filled in, and what
an agent proposed (a new job, or a change, run or removal of one), each whole. A proposal is decided by its id,
which names exactly the content that was shown.

Every value goes through the catalog's own validation, so a line is accepted or refused for
the same reason as the desktop form.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import owner_language
from .autonomy.approval_contract import _exact, _masked, one_line
from .autonomy.jobs import BLUEPRINTS, blueprint_catalog, instantiate_blueprint
from .autonomy.jobs_blueprints import parse_slash, prefilled
from .autonomy.jobs_proposals import OWNER, OWNER_CHANNEL
from .autonomy.jobs_routes import answers_in, origin_of

UNAVAILABLE = "Scheduled jobs are not available on this hub."


def _exact_args(ctx: Any) -> str:
    """The arguments as they were sent. ``ctx.args`` reads a phone's dash as ``--``, which
    is right for a flag and would change the words of a reminder."""
    match = re.match(r"\s*/(?:nerva(?:@\w+)?\s+/?)?blueprint(?:@\w+)?(?:\s+(.*))?\Z", ctx.raw_text,
                     re.DOTALL | re.IGNORECASE)
    return (match.group(1) or "").strip() if match else ctx.args


def _name(word: str) -> str:
    return word.strip().lower().replace("-", "_")


def _does(action: dict) -> str:
    """What a run does, in full: this is what the owner accepts."""
    kind = action.get("type")
    if kind == "remind":
        return f"Sends you this message: {action['message']}"
    if kind == "ask":
        return f"Asks {action.get('agent') or 'jarvis'}: {action['prompt']}"
    if kind != "brief":
        return f"Runs {json.dumps(action, ensure_ascii=False, sort_keys=True)}"
    return "Prepares the morning brief" if action.get("kind") == "morning" else "Prepares the evening review"


def _scheduled(job: Any, name: str, confirmation: str, where: str = "") -> str:
    """The reply that says a job was made, in the language of its confirmation (H284)."""
    if owner_language.of(job.schedule_text) != owner_language.ROMANIAN:
        return f"Scheduled {job.id}: {name}, {confirmation}. {_does(job.action)}\n{where}/jobs lists it."
    action = job.action
    does = {"remind": f"Îți trimite mesajul: {action.get('message')}",
            "ask": f"Îl întreabă pe {action.get('agent') or 'jarvis'}: {action.get('prompt')}",
            "brief": ("Pregătește rezumatul de dimineață" if action.get("kind") == "morning" else "Pregătește bilanțul zilei"),
            }.get(str(action.get("type")), f"Rulează {json.dumps(action, ensure_ascii=False, sort_keys=True)}")
    return f"Programat {job.id}: {name}, {confirmation}. {does}\n{where}/jobs o arată în listă."


def _schedule_words(rest: str) -> str:
    """The schedule in the arguments of a /blueprint line, "" when they cannot be read."""
    try:
        return str(parse_slash(rest).get("schedule_text") or "")
    except ValueError:
        return ""


def _field_line(field: dict) -> str:
    kind = field["type"]
    if kind == "enum":
        options = field["options"]
        accepts = f"{', '.join(options[:-1])} or {options[-1]}"
    elif kind == "weekdays":
        accepts = f"{','.join(field['options'])}, daily, weekdays or weekends"
    else:
        accepts = {"time": "HH:MM, 24-hour", "number": "a number"}.get(
            kind, f"text, up to {field.get('max_length', 500)} characters")
    return f"{field['key']}: {field['label']} ({accepts}{'; required' if field.get('required') else ''})"


def blueprint_command(ctx: Any) -> str:
    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return UNAVAILABLE
    word, rest = (*_exact_args(ctx).split(None, 1), "", "")[:2]
    if not word:
        lines = [f"{item['id']}: {item['title']}, {item['schedule_text']}" for item in blueprint_catalog()]
        return "\n".join(["Ready-made automations. /blueprint <name> shows the line that schedules one:", *lines])
    if word.lower() in _STEPS:
        return _exactly(ctx, _step(ctx, runner, word.lower(), rest))
    blueprint = _name(word)
    if blueprint not in BLUEPRINTS:
        return f"Unknown blueprint {word[:40]!r}. /blueprint lists them."
    if not rest:
        entry = next(item for item in blueprint_catalog() if item["id"] == blueprint)
        return "\n".join([
            f"{entry['title']}. {entry['description']}", "Nothing is scheduled yet. Send this line, changed as you like:",
            "```", entry["slash"], "```",
            *[_field_line(field) for field in entry["fields"]],
            f"Or open the form in the app: {entry['link']}", *_begin(ctx, runner, blueprint)])
    try:
        params = parse_slash(rest)
        gap = _gap(runner, blueprint, params) if _may_fill(ctx) else None
        if gap:
            runner.store.proposals.save_draft(_session(ctx), blueprint, params)
            return _exactly(ctx, f"Nothing was scheduled: blueprint needs a {gap}. The rest is kept.\n"
                                 + _asks(blueprint, params))
        name, schedule_text, action = instantiate_blueprint(blueprint, params)
        job, _first_run, confirmation = runner.arm(name=name, schedule_text=schedule_text, action=action,
                                                   blueprint=blueprint, origin=origin_of(ctx.principal, ctx.orch))
    except ValueError as exc:
        words = _schedule_words(rest)
        if owner_language.of(words) == owner_language.ROMANIAN and hasattr(exc, "romanian"):
            return (f"Nu am programat nimic: {owner_language.reason(exc, words).rstrip('.')}. "
                    f"/blueprint {blueprint} arată linia de trimis.")
        return f"Nothing was scheduled: {str(exc).rstrip('.')}. /blueprint {blueprint} shows the line to send."
    return _scheduled(job, name, confirmation, answers_in(
        runner, job, romanian=owner_language.of(job.schedule_text) == owner_language.ROMANIAN))


# ── filling one in, a field at a time ────────────────────────────────────────

_STEPS = ("set", "done", "cancel")
_NO_DRAFT = "No blueprint is being filled in here. /blueprint lists them, and /blueprint <name> starts one."


def _exactly(ctx: Any, text: str) -> str:
    """*text* as it has to be sent for its words to stay as they are on every surface."""
    from .approval_commands import literal
    from .commands import mark_reply_literal

    mark_reply_literal()
    return literal(ctx, text)


def _session(ctx: Any) -> str:
    return str(getattr(ctx.orch, "session_id", None) or "")


def _may_fill(ctx: Any) -> bool:
    """A blueprint is filled in, and a proposal shown and decided, in the owner's own
    conversation: both repeat what was said in another one."""
    return ctx.principal.scope == "dm" and bool(_session(ctx))


def _nobody_sent_it(ctx: Any) -> str | None:
    """Why this turn may not decide, or None: a wakeup or a scheduled instruction has the
    owner's name, but the owner did not read anything."""
    from .session_runtime import turn_is_the_hubs_own

    if turn_is_the_hubs_own():
        return "Only a message you send yourself can decide this. Nothing changed."
    return None


def _blanks(blueprint: str, params: dict) -> list[str]:
    return [key for key, value in prefilled(BLUEPRINTS[blueprint], params).items() if not value]


def _gap(runner: Any, blueprint: str, params: dict) -> str | None:
    """The first value the owner still has to give, when what they gave is right."""
    given = {key: value for key, value in params.items() if key in BLUEPRINTS[blueprint]["params"]}
    if given != params or any(not value.strip() for value in params.values()):
        return None
    missing = _blanks(blueprint, params)
    if not missing:
        return None
    _checked(runner, blueprint, params)
    return missing[0]


def _checked(runner: Any, blueprint: str, params: dict) -> dict:
    """What the answers so far would propose, with a stand-in for each one still missing."""
    return runner.check_proposal(blueprint, {**dict.fromkeys(_blanks(blueprint, params), "x"), **params}, agent=OWNER)


def _asks(blueprint: str, params: dict) -> str:
    """Where the draft stands and what to send next."""
    fields = {field["key"]: field for field in BLUEPRINTS[blueprint]["fields"]}
    values = prefilled(BLUEPRINTS[blueprint], params)
    lines = [f"{key}: {_exact(value)}" for key, value in values.items() if value]
    missing = _blanks(blueprint, params)
    if missing:
        return "\n".join([*lines, f"Still needed: {_field_line(fields[missing[0]])}",
                          f"/blueprint set {missing[0]} <{fields[missing[0]]['label'].lower()}>"])
    key = next(iter(values))
    return "\n".join([*lines, f"Change one with /blueprint set <field> <value>, such as /blueprint set {key} {values[key]}",
                      "/blueprint done shows the finished automation for you to accept.",
                      "/blueprint cancel drops it."])


def _begin(ctx: Any, runner: Any, blueprint: str) -> list[str]:
    if not _may_fill(ctx) or _nobody_sent_it(ctx):
        return []
    runner.store.proposals.save_draft(_session(ctx), blueprint, {})
    return ["", "Or answer here, one value at a time:", _asks(blueprint, {})]


def _step(ctx: Any, runner: Any, step: str, rest: str) -> str:
    refused = _nobody_sent_it(ctx)
    if refused:
        return refused
    if not _may_fill(ctx):
        return "Fill a blueprint in in your direct conversation with Nerva. Nothing changed."
    store, session = runner.store.proposals, _session(ctx)
    draft = store.draft(session)
    if draft is None:
        return _NO_DRAFT
    blueprint, params = draft["blueprint"], draft["params"]
    if draft["expired"] or blueprint not in BLUEPRINTS:
        return f"The answers for {blueprint} were left for over an hour and are gone. /blueprint {blueprint} starts again."
    if step == "cancel":
        store.drop_draft(session)
        return f"Dropped {blueprint}. Nothing was scheduled."
    if step == "set":
        return _set(runner, session, blueprint, params, rest)
    missing = _blanks(blueprint, params)
    if missing:
        return f"Nothing is proposed yet.\n{_asks(blueprint, params)}"
    try:
        _checked(runner, blueprint, params)
        proposal = runner.propose(blueprint, params, agent=OWNER)
    except ValueError as exc:
        return f"Nothing is proposed yet: {exc}.\n{_asks(blueprint, params)}"
    store.drop_draft(session)
    return f"Nothing is scheduled until you accept it.\n{_proposal(runner, proposal)}"


def _set(runner: Any, session: str, blueprint: str, params: dict, rest: str) -> str:
    word, value = (*rest.split(None, 1), "", "")[:2]
    key, takes = word.lower(), BLUEPRINTS[blueprint]["params"]
    if key not in takes:
        return f"{blueprint} takes {', '.join(takes)}. Send /blueprint set <field> <value>. Nothing changed."
    if not value.strip():
        return f"Send the value after the field: /blueprint set {key} <value>. Nothing changed."
    # The schedule is one's own words, or the time and the days: the last one said wins.
    other = {"schedule_text": ("time", "days"), "time": ("schedule_text",), "days": ("schedule_text",)}.get(key, ())
    changed = {**{name: old for name, old in params.items() if name not in other}, key: value.strip()}
    try:
        _checked(runner, blueprint, changed)
    except ValueError as exc:
        return f"That value was not kept: {exc}.\n{_asks(blueprint, params)}"
    runner.store.proposals.save_draft(session, blueprint, changed)
    return f"Nothing is scheduled yet.\n{_asks(blueprint, changed)}"


# ── what waits for the owner ─────────────────────────────────────────────────

#: Proposals shown at once; the next ones after a decision.
_SHOWN = 8
_REFERENCE = re.compile(r"(?:change-)?[a-f0-9]{8,32}")


def _reference(proposal: dict) -> str:
    return proposal["id"][:len("change-") + 8 if "operation" in proposal else 8]


def _results(runner: Any, proposal: dict) -> str:
    if proposal.get("deliver") != OWNER_CHANNEL:
        return "Result: stays in Scheduled jobs in the app"
    return "\n".join(f"Result: {place['label']}" + ("" if place["ready"] else f" (not ready: {place['reason']})")
                     for place in runner.owner_targets())


def _exact_action(action: dict) -> str:
    if action.get("type") not in ("remind", "ask", "brief"):
        return f"Runs {_exact(json.dumps(action, ensure_ascii=False, sort_keys=True))}"
    return _does({key: _exact(value) if isinstance(value, str) and key != "kind" else value
                  for key, value in action.items()})


#: What accepting a request does, and what the answer to it says, for one that changes no field.
_EFFECT = {
    "pause": "Its automatic starts stop. Work already queued or running goes on.",
    "resume": "Its automatic starts resume on this schedule. The failure count starts again from zero.",
    "remove": "The job, its saved results and its notes are removed. This cannot be undone.",
    "run": "It runs once now. The schedule does not change.",
}
_DID = {"edit": "Changed", "pause": "Paused", "resume": "Resumed", "remove": "Removed", "run": "Run requested for"}


def _job_as_it_is(before: dict, zone: str) -> list[str]:
    """All that the owner decides by when a request names a job and changes no field of it."""
    action, delivery = before["action"], before["delivery"]
    shown = {"type", "message", "prompt", "agent", "kind"} if action.get("type") in ("remind", "ask", "brief") else action
    settings = {**{key: value for key, value in action.items() if key not in shown}, **before["options"]}
    result = ("goes where the job's own settings send it" if delivery is None
              else ", ".join(map(_exact, delivery)) or "stays in Scheduled jobs in the app")
    return [f"Schedule: {_exact(before['schedule_text'])} ({zone})", _exact_action(action),
            *([f"Settings: {_exact(json.dumps(settings, ensure_ascii=False, sort_keys=True))}"] if settings else []),
            *([f"Paused: {_exact(before['paused_reason'])}"] if before["paused_reason"] else []),
            f"Result: {result}"]


def _proposal(runner: Any, proposal: dict) -> str:
    """One proposal whole: this is what the owner decides by."""
    ref, by = _reference(proposal), "you" if proposal["agent"] == OWNER else one_line(proposal["agent"], 80)
    name, schedule, zone = _exact(proposal["name"]), _exact(proposal["schedule_text"]), proposal["timezone"]
    if "operation" not in proposal:
        lines = [f"{ref}: {name}, {schedule} ({zone}), proposed by {by}", _exact_action(proposal["action"]),
                 _results(runner, proposal)]
    else:
        before = proposal["before"]
        lines = [f"{ref}: {proposal['operation']} job {proposal['job_id']} ({_exact(before['name'])}), proposed by {by}"]
        if proposal["operation"] in _EFFECT:
            lines += [*(_job_as_it_is(before, zone) if proposal["operation"] != "pause" else []),
                      _EFFECT[proposal["operation"]]]
        else:
            lines += [f"{label}: {_exact(before[key])} -> {_exact(proposal[key])}"
                      for label, key in (("Name", "name"), ("Schedule", "schedule_text"), ("Fires at", "cron"))
                      if before[key] != proposal[key]]
            if before["action"] != proposal["action"]:
                lines += [f"Now: {_exact_action(before['action'])}", f"After: {_exact_action(proposal['action'])}"]
            lines.append(f"Time zone: {zone}. Where the result goes does not change.")
    text = "\n".join(lines)
    if _masked(text) != text and proposal["agent"] != OWNER:
        accept = "It cannot be accepted here: part of it looks secret and is not shown. Review it in the app, under Scheduled jobs."
    else:
        accept = f"/suggestions accept {ref}"
    return f"{text}\n{accept}\n/suggestions dismiss {ref}"


def _suggestion(row: dict) -> str:
    target = "".join(f"Result: {place['label']}" + ("" if place["ready"] else f" (not ready: {place['reason']})") + "\n"
                     for place in row["delivery"])
    # Each on its own line: the text of a reminder must not run into where it goes.
    return (f"{row['key']}: {row['name']}, {row['schedule_text']} ({row['timezone']})\n{_does(row['action'])}\n{target}"
            f"/suggestions accept {row['key']}\n/suggestions dismiss {row['key']}")


def suggestions_command(ctx: Any) -> str:
    from .approval_commands import literal

    return literal(ctx, _suggestions(ctx))


def _suggestions(ctx: Any) -> str:
    from .autonomy.jobs_suggestions import SuggestionConflict

    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return UNAVAILABLE
    words = ctx.args.split()
    if not words:
        rows = runner.suggestions()
        waiting = runner.store.proposals.list()
        lines = (["Suggested automations. Nothing runs until you accept one.", *map(_suggestion, rows)] if rows
                 else [] if waiting else ["No suggestions are waiting. /blueprint lists every ready-made automation."])
        if waiting and not _may_fill(ctx):
            lines.append(f"{len(waiting)} proposed automation(s) wait for you. Send /suggestions in your direct "
                         "conversation with Nerva to read them.")
        elif waiting:
            _note_quotes(waiting)
            lines += ["Proposed automations. Nothing changes until you accept one.",
                      *(_proposal(runner, proposal) for proposal in waiting[:_SHOWN])]
            if len(waiting) > _SHOWN:
                lines.append(f"{len(waiting) - _SHOWN} more wait. Decide on these first, or see them all in the app.")
        return "\n\n".join(lines)
    if len(words) != 2 or words[0].lower() not in ("accept", "dismiss"):
        return "Usage: /suggestions, /suggestions accept <name> or /suggestions dismiss <name>. Nothing changed."
    refused = _nobody_sent_it(ctx)
    if refused:
        return refused
    if _REFERENCE.fullmatch(words[1].lower()):
        return _decide(ctx, runner, words[0].lower(), words[1].lower())
    key = _name(words[1])
    try:
        if words[0].lower() == "dismiss":
            runner.store.suggestions.dismiss(key)
            return (f"Dismissed {key}; it will not be suggested again. "
                    f"/blueprint {runner.store.suggestions.row(key)['blueprint']} still sets it up.")
        shown = runner.store.suggestions.view(key)
        job, replayed, confirmation = runner.accept_suggestion(key, shown["revision"] if shown else "",
                                                                 origin=origin_of(ctx.principal, ctx.orch))
    except KeyError:
        return f"No suggestion is called {words[1][:40]!r}. /suggestions lists them."
    except ValueError as exc:
        return str(exc) if isinstance(exc, SuggestionConflict) else f"Nothing was scheduled: {exc}"
    if replayed:
        return f"Already scheduled as {job.id}: {job.schedule_text} ({job.cron}). Nothing new was created."
    return _scheduled(job, job.name, confirmation)


def _note_quotes(proposals: list[dict]) -> None:
    from .commands import note_outside_words

    if any(proposal["agent"] != OWNER for proposal in proposals):
        note_outside_words()


def _decide(ctx: Any, runner: Any, decision: str, reference: str) -> str:
    """Accept or dismiss the one proposal *reference* names. A repeated accept answers with
    the job it made; it never makes a second one."""
    from .autonomy.jobs import JobCreateReplay
    from .autonomy.jobs_proposals import ProposalConflict

    if not _may_fill(ctx):
        return "Decide on a proposed automation in your direct conversation with Nerva. Nothing changed."
    store = runner.store.proposals
    found = store.match(reference)
    if len(found) > 1:
        return f"{reference} names {len(found)} proposals. Send more of the id. Nothing changed."
    if not found:
        return _decided(runner, decision, reference)
    proposal = found[0]
    _note_quotes(found)
    if decision == "dismiss":
        if not store.dismiss(proposal["id"]):
            return _decided(runner, decision, reference)
        return (f"Dismissed {reference}. The job is unchanged." if "operation" in proposal
                else f"Dismissed {reference}. Nothing was scheduled.")
    if f"/suggestions accept {_reference(proposal)}" not in _proposal(runner, proposal).splitlines():
        return "Part of it looks secret, so it was not shown here whole. Review it in the app, under Scheduled jobs. Nothing changed."
    try:
        if "operation" in proposal:
            return _changed(*runner.apply_change(proposal["id"], proposal["operation"]), was=proposal)
        job, _first_run, confirmation = runner.accept_proposal(proposal["id"], origin=origin_of(ctx.principal, ctx.orch))
    except JobCreateReplay as exc:
        return _already(runner, exc.receipt)
    except KeyError:
        return _decided(runner, decision, reference)
    except ProposalConflict as exc:     # says itself what was and was not done
        return str(exc)
    except ValueError as exc:
        return f"Nothing changed: {exc}"
    return f"Scheduled {job.id}: {_exact(job.name)}, {confirmation}. {_exact_action(job.action)}\n/jobs lists it."


def _changed(job: Any, operation: str, replayed: bool, *, was: dict | None = None) -> str:
    """The answer to an accepted request. A removed job is named from the request, if it is still known."""
    did = _DID[operation]
    if job is not None:
        which = f"{job.id} ({_exact(job.name)})"
    else:
        which = f"{was['job_id']} ({_exact(was['before']['name'])})" if was else "the job"
    if replayed:
        already = "Already asked to run" if operation == "run" else f"Already {did.lower()}"
        return f"{already}: {which}. Nothing new was done."
    after = {"pause": lambda: f" Resume it in the app, or with `nerva jobs resume {job.id}`.",
             "resume": lambda: f" It runs {_exact(job.schedule_text)}.",
             "run": lambda: " /jobs shows how it went.",
             "remove": lambda: ""}.get(
        operation, lambda: f" It runs {_exact(job.schedule_text)}." + (" It is still paused." if job.paused_reason else ""))
    return f"{did} {which}.{after()}"


def _already(runner: Any, receipt: dict) -> str:
    job = runner.store.get(receipt["job_id"])
    if job is None:
        return "You accepted this before and its job was deleted. Nothing was scheduled."
    if receipt["state"] != "complete":
        # Another accept may be setting it up at this moment, or one was cut off: the receipt says the same.
        return (f"This is already accepted, as {job.id}. Its setup is not confirmed yet: it is still under way, or it "
                "was interrupted. Nothing new was created. Check it in Scheduled jobs.")
    return f"Already scheduled as {job.id}: {_exact(job.schedule_text)} ({job.cron}). Nothing new was created."


def _decided(runner: Any, decision: str, reference: str) -> str:
    """The answer when no such proposal waits: what became of it, as far as it is known."""
    from .autonomy.jobs import JobCreateReplay
    from .autonomy.jobs_proposals import ProposalConflict

    settled = runner.store.proposals.settled(reference)
    if len(settled) != 1:
        return f"No proposal {reference} is waiting. /suggestions lists them. Nothing changed."
    proposal_id, operation = settled[0]
    if decision == "dismiss":
        return ("You accepted this before. Pause or delete its job instead. Nothing changed." if operation is None
                else "You accepted this before. Nothing changed now.")
    try:
        if operation is not None:
            return _changed(*runner.apply_change(proposal_id, operation))
        runner.accept_proposal(proposal_id)
    except JobCreateReplay as exc:
        return _already(runner, exc.receipt)
    except KeyError:
        pass
    except ProposalConflict as exc:
        return str(exc)
    except ValueError as exc:
        return f"Nothing changed: {exc}"
    return f"No proposal {reference} is waiting. /suggestions lists them. Nothing changed."
