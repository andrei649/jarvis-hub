"""Where each of Hermes's 37 hook events is in Nerva (H567).

Every name of ``VALID_HOOKS`` (Hermes v2026.8.31, ``hermes_cli/plugins.py``) has one row: the
Nerva event that carries the same moment, or no event and the reason. What a hook may do with
an event is that event's class and its ``verbs`` (``store.EVENTS``), never Hermes's: there a hook
may let a sender in, add to a prompt or rewrite a result, here none can.

``docs/HOOKS.md`` shows this table, ``nerva hooks events`` prints it, and a definition that
names a Hermes event is told the Nerva one.
"""

from __future__ import annotations

from .store import EVENTS

_REWRITES = ("it rewrites what it is given by a model, a tool or a program, and in Nerva a hook may replace only the "
             "words of a person, before anything is done with them")
_STREAM = ("the words of an answer while it is written go to built-in plugins alone (stream_access in their manifest), "
           "not to a program started for every piece; turn.completed tells when the answer is there")
_BOARD = ("it is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and "
          "task.blocked tell what became of a card")

#: ``{Hermes name: (Nerva event or None, what differs, or why there is none)}``.
UPSTREAM_EVENTS: dict[str, tuple[str | None, str]] = {
    "pre_tool_call": ("tool.before", "it may block a call; it cannot approve one or change its arguments"),
    "post_tool_call": ("tool.after", "the tool's name and status, not its arguments or result"),
    "pre_verify": ("verify.before_stop", "it may hold an answer over changed code"),
    "pre_llm_call": ("message.received", "it only watches: nothing it prints is added to the prompt"),
    "post_llm_call": ("turn.completed", "how the turn ended, not what was said"),
    "pre_api_request": ("model.requested", "which model is asked, not the request"),
    "post_api_request": ("model.completed", "how long it took, not the answer"),
    "api_request_error": ("model.failed", "the kind of failure; the retry goes on as it would without a hook"),
    "on_session_start": ("session.started", ""),
    "on_session_end": ("session.ended", ""),
    "on_session_finalize": ("session.ended", "a conversation ends once, when another one takes its place"),
    "on_session_reset": ("session.reset", "with both ids"),
    "pre_command": ("command.before", "it may stop a command, answer for it, or replace its words where they are only "
                                      "text; command.completed tells how it ended"),
    "pre_gateway_dispatch": ("message.before", "it may drop a message or replace its text; it cannot let anybody in: who "
                                               "may write to Nerva is decided by pairing and the channel's list"),
    "pre_approval_request": ("approval.requested", "it only watches; the smart approval's requests. approval.waiting tells of every request "
                                                   "that waits in the inbox"),
    "post_approval_response": ("approval.decided", "it only watches; the smart approval's decisions"),
    "subagent_start": ("subagent.started", "the ids, not the task"),
    "subagent_stop": ("subagent.stopped", "how it ended, not what it answered"),
    "kanban_task_claimed": ("task.claimed", "changes the hub makes; not those of a command run beside it"),
    "kanban_task_completed": ("task.completed", "changes the hub makes; not those of a command run beside it"),
    "kanban_task_blocked": ("task.blocked", "changes the hub makes; not those of a command run beside it"),
    "on_kanban_task_updated": (None, _BOARD),
    "on_kanban_worker_spawned": (None, _BOARD),
    "on_kanban_worker_exited": (None, _BOARD),
    "on_kanban_worker_stale_claim": (None, _BOARD),
    "on_kanban_dispatch_tick": (None, _BOARD),
    "on_stream_start": (None, _STREAM),
    "on_stream_delta": (None, _STREAM),
    "on_stream_end": (None, _STREAM),
    "on_interim_message": (None, _STREAM),
    "gateway_platform_event": ("reaction.changed", "reactions only; an edited message comes as a message, and who joins "
                                                   "a chat is not handed on"),
    "pre_transcription": (None, "speech is made into text before a turn begins; message.received tells of the message "
                                "that came of it"),
    "on_skill_lifecycle": (None, "a change to a skill is a card or a row on the Skills page, not an event"),
    "transform_tool_result": (None, _REWRITES),
    "transform_terminal_output": (None, _REWRITES),
    "transform_llm_output": (None, _REWRITES),
    "transform_api_error_classification": (None, _REWRITES),
}


def rows() -> list[dict]:
    """The map as the route, the terminal and the documents show it."""
    return [{"hermes": name, "event": event, "effect": EVENTS[event]["effect"] if event else None, "note": note}
            for name, (event, note) in UPSTREAM_EVENTS.items()]


def hint(name: object) -> str | None:
    """What to say to somebody who names a Hermes event; None for any other word."""
    if not isinstance(name, str) or name not in UPSTREAM_EVENTS:
        return None
    event, note = UPSTREAM_EVENTS[name]
    if event is None:
        return f"Hermes's {name} has no event here: {note}"
    return f"Hermes's {name} is {event} here" + (f": {note}" if note else "")


__all__ = ["UPSTREAM_EVENTS", "hint", "rows"]
