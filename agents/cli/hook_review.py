"""H021 — ``nerva hooks review``: decide the hooks that wait, one after another, from the terminal.

The reference product has ``--accept-hooks``, which approves every hook nobody has seen. Nerva has
no such switch: a hook is a program that runs on every matching event, so each one is allowed by a
person who was shown it. This gives the useful half, several hooks in one sitting without the HUD.
Each waiting card is printed whole (when it runs, the exact command, every file with its digest) and
gets its own answer; Enter leaves it waiting. The answers go through the same decision route as the
inbox, so a file that changed since the card was made is refused there too.
"""

from __future__ import annotations

import argparse
from typing import Any

from .chat_prompts import card_safe, decide_queued

#: Only the hooks' cards, so a full inbox hides none, with the ones the owner postponed.
CARDS = "/autonomy/approvals?kind=hooks.define&postponed=true"

ANSWERS = {"accept": "allowed: the hub switches it on within a minute, unless its files changed since the card was made",
           "reject": "not allowed", None: "still waits, and does not run"}
ELSEWHERE = "answered elsewhere meanwhile: `nerva hooks list` shows its state"


def _waiting_cards(client: Any) -> set:
    return {task.get("id") for task in (client.get(CARDS) or {}).get("pending") or []}


def run(ns: argparse.Namespace, ctx: Any) -> int:
    client = ctx.client()
    # The card of a hook that was removed since, or asked for again, is not one to answer.
    asked = {row.get("task_id"): row for row in (client.get("/api/hooks") or {}).get("hooks") or [] if row.get("pending_card")}
    cards = _waiting_cards(client)
    waiting = {ident: row for ident, row in asked.items() if type(ident) is int and ident in cards}
    if not waiting:
        ctx.say("no hook waits for your approval")
        return 0
    if not getattr(ctx.inp, "isatty", lambda: False)():
        ctx.err.write(f"{len(waiting)} hook(s) wait. Each needs its own answer from a person at a terminal, "
                      "so nothing was approved.\n")
        return 1
    decided = decide_queued(ctx, list(waiting), listed_at=CARDS)
    # One left without an answer here may have been accepted in the HUD while this one asked.
    unanswered = set(waiting) - set(decided)
    elsewhere = unanswered - _waiting_cards(client) if unanswered else set()
    for ident, row in waiting.items():
        answer = decided.get(ident) if decided.get(ident) in ANSWERS else None
        ctx.say(f"{card_safe(row.get('id'))}  {card_safe(row.get('event'))}  "
                f"{ELSEWHERE if ident in elsewhere else ANSWERS[answer]}")
    return 0 if unanswered <= elsewhere and "defer" not in decided.values() else 1
