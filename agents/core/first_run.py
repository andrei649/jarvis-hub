"""first_run.py — what the first-run window and ``nerva setup`` show beside the model (H630, H007).

Three things, each read from the hub as it runs: the first task and whether a model really did
it, the optional integrations with the state each is in, and the receipt of the settings that
choosing a product posture changed. The routes are in ``routers/onboarding.py``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from agents.core import product_posture

#: The task offered first: it needs a model and nothing else, and its result can be judged at a
#: glance. The note is made up; the person may put one of their own in its place.
TASK_ASK = "Summarise this note in one sentence, then list what I still have to do."
TASK_NOTE = ("The bookshelf arrives on Thursday between 9 and 12. The old one has to be out of the room before "
             "that. The screws are missing, so buy a pack of 4 mm ones. Ask the neighbour to lend the drill.")

#: Where an integration is set up, when it is not the Integrations page.
_PAGES = {"telegram": "/v2/console/channels-config", "iot-control": "/v2/console/settings",
          "balance": "/v2/console/settings", "crm-sync": "/v2/console/settings"}
_INTEGRATIONS = "/v2/console/integrations"
#: The ones most people ask for come first; the window folds the rest away.
_FIRST = ("cloud-model", "telegram", "gmail", "google-calendar", "spotify")


def can_answer(row: Mapping[str, Any]) -> bool:
    """Whether a row of the local model list is a model on this computer that answers a message."""
    return row.get("available") is True and not row.get("cloud") and not row.get("embedding")


def loads_on_use(inventory: Mapping[str, Any], provider: str | None, model: str | None) -> bool:
    """Whether the model's server lists it as one that can be asked: then the first message loads
    it. Ollama loads whatever it holds; LM Studio lists only what it would load."""
    return any(row.get("provider") == provider and row.get("id") == model and can_answer(row)
               for row in inventory.get("models") or [] if isinstance(row, Mapping))


def first_task(*, ready: bool, reason: str | None) -> dict[str, Any]:
    return {"key": "first_task", "title": "Your first task: summarise a short note", "kind": "chat",
            "path": "/chat", "ask": TASK_ASK, "note": TASK_NOTE, "ready": ready, "reason": reason}


async def model_replied(orch: Any, session_id: str) -> bool:
    """Whether *session_id* holds a reply that a model of this hub wrote. A failed turn, a command's
    answer and an imported conversation carry no model call of this hub."""
    memory = getattr(orch, "memory", None)
    if memory is None:
        return False
    return any(turn.get("role") == "assistant" and turn.get("model_calls") and not turn.get("foreign_origin")
               for turn in await memory.get_history(session_id))


def optional_integrations(records: Iterable[Any], *, telegram: tuple[bool, str | None],
                          cloud_model: bool) -> list[dict[str, Any]]:
    """Every integration that needs an account, a key or a bridge of the owner's, and its state:

    * ``connected``: it answered (only the Telegram bot is watched all the time);
    * ``set_up``: what it needs is there; nobody has asked it yet;
    * ``disconnected``: something is missing, refused or switched off, and ``reason`` says what.

    The verdict is the capability registry's, never a key being present. No value is returned.
    Web search is left out: it works without an account, and has its own line in the first outcomes.
    """
    from agents.core.plugin_gate import BUILTIN_PLUGINS
    from agents.core.plugins.honesty import NEEDS_AN_ACCOUNT

    rows = [_row("cloud-model", "A cloud model provider", "set_up" if cloud_model else "disconnected",
                 None if cloud_model else "no provider key; a model on this computer needs none")]
    for record in records:
        name = str(record.id).removeprefix("plugin:")
        if record.kind != "plugin" or name not in NEEDS_AN_ACCOUNT:
            continue
        if name == "telegram":
            state, reason = ("connected", None) if telegram[0] else ("disconnected", telegram[1])
        elif record.state == "seam":
            state, reason = "disconnected", "turned off"
        else:
            state, reason = _state(record.detail)
        rows.append(_row(name, BUILTIN_PLUGINS[name].name, state, reason))
    return sorted(rows, key=lambda row: (_FIRST.index(row["id"]) if row["id"] in _FIRST else len(_FIRST), row["name"]))


def _state(detail: Mapping[str, Any]) -> tuple[str, str | None]:
    verdict = detail.get("honesty") or {}
    if verdict.get("status") == "live" and not detail.get("degraded"):
        return "set_up", None
    needs = [str(item) for item in verdict.get("needs") or []]
    return "disconnected", "needs " + "; ".join(needs) if needs else str(verdict.get("reason") or "not set up")


def _row(ident: str, name: str, state: str, reason: str | None) -> dict[str, Any]:
    return {"id": ident, "name": name, "state": state, "reason": reason, "page": _PAGES.get(ident, _INTEGRATIONS)}


def receipt(before: Mapping[str, Any], after: Mapping[str, Any], name: str,
            pinned: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Every setting a posture may change: its value before and now, and what decides it."""
    applies, held = product_posture.POSTURES[name]["applies"], frozenset(pinned)
    rows = []
    for key in ("product.posture", *sorted(product_posture.FORCED_NAMES)):
        was, now = before.get(key), after.get(key)
        if key in held:
            source = "managed"
        elif key == "product.posture":
            source = "chosen"
        else:
            source = f"product.posture:{name}" if key in applies and now == applies[key] else "settings"
        rows.append({"name": key, "before": was, "after": now, "changed": was != now, "source": source})
    return rows


def receipt_line(name: str, rows: Iterable[Mapping[str, Any]]) -> str:
    """The receipt as the audit log keeps it: every setting, also one that did not move."""
    return f"first run: posture {name}; " + ", ".join(
        f"{row['name']}={row['after']}" + (f" (was {row['before']})" if row["changed"] else "") for row in rows)
