"""quickbar.py — 0.64 Floating Bar + Global Hotkey (offline command-service core).

The desktop floating bar is two parts: a tiny host overlay (OS-level global hotkey +
always-on-top window — owner-gated, lives in the Tauri host) and the **command service**
that decides what a typed line *means*. This module is that service: pure, synchronous,
offline, deterministic. The host hands it the raw line from the bar and gets back a
**plan** — it never performs the action itself, so nothing here can fire an irreversible
side effect (agent requests still route through the orchestrator + Action Kernel).

Grammar the bar understands, in precedence order:

1. **Slash lines** — ``/status`` is a chat command, ``/artifacts`` a real HUD destination,
   ``/friday …`` an agent. The caller hands in what the *chat* makes of the line
   (``command_resolution.resolve``, H231), so a command name, an alias or a typo reads the same in
   both places. A name that is a command and a page is ``ambiguous``: both are named, neither is
   picked. The pages are grounded in the frontend's own grammar (``app.tsx`` number-key modes + the
   center tabs), so a plan can never point at a view that doesn't exist.
2. **Verb navigation** — ``open artifacts`` / ``go to memory`` / ``show cognition`` — the
   same destinations via natural phrasing (the bar's ergonomics).
3. **Direct agent summon** — ``@friday …`` or ``friday: …`` addresses one cabinet agent.
   Only names in the router's roster are honored; ``@nobody`` is *unresolved*, never
   guessed into a real agent.
4. **Natural query** — anything else. The bar attaches a lightweight ``route_hint`` (which
   agent will likely answer) computed from the router's shared ``INTENT_RULES`` so there is
   a single source of truth and no duplicated keyword table. The hint is a *preview only*;
   authoritative routing still happens in the orchestrator's ``IntentRouter`` on submit.

Honest by construction: an input that matches no destination, agent, or trigger comes back
as ``unresolved`` (or a hint-less ``query``) — the bar surfaces that rather than inventing a
target. Bounded: input is length-capped and the recall history has a fixed maximum.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from typing import Any

# Single source of truth for routing — reuse the intent router's data instead of
# duplicating the agent list or the keyword→agent table here.
from agents.core.fuzzy_match import rank
from agents.core.router import INTENT_RULES, IntentRouter

# Cabinet agents that can be directly summoned (@name / "name:"), roster-order preserved.
AGENTS: tuple[str, ...] = tuple(IntentRouter.ROUTING_TABLE)
_AGENT_ORDER: dict[str, int] = {a: i for i, a in enumerate(AGENTS)}

# HUD destinations, grounded in app.tsx: number-key modes and the center tabs. A navigate
# plan carries `mode` and/or `tab` verbatim so the host sets exactly these.
HUD_MODES: tuple[str, ...] = (
    "cockpit", "agents", "trust", "memory", "autonomy",
    "build", "observe", "interop", "chat", "comms",
)
CENTER_TABS: tuple[str, ...] = ("conversation", "cognition", "artifacts")

# command word → navigate plan fields. Center tabs open in the cockpit; a couple of
# friendly aliases point at the same real destinations.
_NAV: dict[str, dict] = {}
for _m in HUD_MODES:
    _NAV[_m] = {"mode": _m}
for _t in CENTER_TABS:
    _NAV[_t] = {"mode": "cockpit", "tab": _t}
_NAV["artifact"] = {"mode": "cockpit", "tab": "artifacts"}   # singular alias
_NAV["home"] = {"mode": "cockpit"}

_WORD_RE = re.compile(r"[a-z0-9]+")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_VERB_NAV = ("open", "go to", "goto", "show", "jump to", "switch to")
_MAX_LEN = 2000
_MAX_HISTORY = 50
#: How many pages with a name close to a mistyped one are offered, after the commands.
_CLOSE_PAGES = 2


def _route_hint(text: str) -> dict:
    """Lightweight agent hint from the shared ``INTENT_RULES`` (single-token + phrase
    triggers). A *preview* for the bar only — the orchestrator's async ``IntentRouter`` is
    still authoritative on submit. No trigger matched → no hint (honest, never a guess)."""
    low = text.lower()
    tokens = set(_WORD_RE.findall(low))
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for agents, surfaces, weight in INTENT_RULES.values():
        primary = agents[0]
        for surface in surfaces:
            hit = (surface in low) if " " in surface else (surface in tokens)
            if hit:
                scores[primary] = scores.get(primary, 0.0) + weight
                matched.setdefault(primary, []).append(surface)
    if not scores:
        return {"agent": None, "matched": []}
    best = max(scores, key=lambda a: (scores[a], -_AGENT_ORDER.get(a, len(AGENTS))))
    return {"agent": best, "matched": matched[best]}


def _nav_plan(key: str, raw: str) -> dict | None:
    dest = _NAV.get(key)
    if dest is None:
        return None
    return {"kind": "navigate", **dest, "input": raw}


def _command_plan(choice: Any, line: str) -> dict:
    """A chat command as a plan: ``line`` is what would be sent in the chat."""
    return {"kind": "command", "name": choice.name, "command": choice.command, "origin": choice.origin,
            "description": choice.about, "usage": choice.usage, "tier": choice.tier, "line": line}


def _page_choice(key: str) -> dict:
    dest = _NAV[key]
    return {"kind": "navigate", **dest, "command": f"open {key}",
            "description": f"go to {dest.get('tab', dest['mode'])}"}


def _slash_plan(raw: str, resolve_command: Callable[[str], Any] | None) -> dict:
    name = _NAME_RE.match(raw[1:].lower())
    key = name.group(0) if name else ""
    rest = raw[1 + len(key):].strip()
    help_plan = {"kind": "help", "commands": help_commands(), "input": raw}
    if key in ("help", ""):
        return help_plan
    found = resolve_command(raw) if resolve_command is not None else None
    if found is not None and found.status == "exact" and found.name == "help":
        return help_plan
    meanings: list[dict] = []
    if found is not None and found.status == "exact":
        meanings.append(_command_plan(found.choice, raw))
    # A page takes no words after its name: with some, a command of that name is what was meant.
    if key in _NAV and not (rest and found is not None and found.status != "unknown"):
        meanings.append(_page_choice(key))
    if key in _AGENT_ORDER:
        meanings.append({"kind": "summon", "agent": key, "text": rest, "command": f"@{key}",
                         "description": f"ask {key}"})
    if len(meanings) > 1:
        return {"kind": "ambiguous", "reason": f"/{key} has more than one meaning", "choices": meanings, "input": raw}
    if key in _NAV and meanings and meanings[0]["kind"] == "navigate":
        return _nav_plan(key, raw)
    if key in _AGENT_ORDER and meanings and meanings[0]["kind"] == "summon":     # "/friday what's up"
        return {"kind": "summon", "agent": key, "text": rest, "input": raw}
    if meanings:
        return {**meanings[0], "input": raw}
    if found is not None and found.status == "refused":
        return {"kind": "unresolved", "reason": found.reason, "choices": [], "input": raw}
    named = found.name if found is not None else key        # "/nerva foo" is about /foo, as in the chat
    choices = [_command_plan(choice, f"{choice.command} {found.args}".strip())
               for choice in (found.suggestions if found is not None else ())]
    choices += [_page_choice(page) for page in rank(named, [(page, "") for page in _NAV], limit=_CLOSE_PAGES)]
    return {"kind": "unresolved", "reason": f"unknown command /{named}", "choices": choices, "input": raw}


def parse_command(text: str, resolve_command: Callable[[str], Any] | None = None) -> dict:
    """Resolve one bar line into a plan. Never performs the action — returns intent only.

    Plan ``kind`` is one of: ``empty`` · ``help`` · ``navigate`` · ``command`` · ``summon`` ·
    ``query`` · ``ambiguous`` · ``unresolved``. Every plan echoes the (length-capped) ``input``; the
    last two carry ``choices``, commands first. *resolve_command* is what the chat makes of a slash
    line (a ``command_resolution.Resolution``); without it only pages and agents are known.
    """
    raw = (text or "").strip()[:_MAX_LEN]
    if not raw:
        return {"kind": "empty", "input": ""}
    low = raw.lower()

    # 1 — slash: "/status", "/artifacts", "/help", "/friday hello"
    if raw.startswith("/"):
        return _slash_plan(raw, resolve_command)

    # 2 — direct agent summon: "@friday …" or "friday: …"
    m = re.match(r"^@([a-z][a-z0-9_]*)\b[:,]?\s*(.*)$", low, re.S)
    if m:
        name = m.group(1)
        text_after = raw[m.start(2):].strip() if m.group(2) else ""
        if name in _AGENT_ORDER:
            return {"kind": "summon", "agent": name, "text": text_after, "input": raw}
        return {"kind": "unresolved", "reason": f"unknown agent @{name}", "input": raw}
    m = re.match(r"^([a-z][a-z0-9_]*)[ \t]*[:,][ \t]*(\S.*)$", low, re.S)
    if m and m.group(1) in _AGENT_ORDER:
        text_after = raw[m.start(2):].strip()
        return {"kind": "summon", "agent": m.group(1), "text": text_after, "input": raw}

    # 3 — verb navigation: "open artifacts", "go to memory", "show cognition"
    for verb in _VERB_NAV:
        if low.startswith(verb + " "):
            target = low[len(verb) + 1:].strip()
            key = (_WORD_RE.match(target).group(0) if _WORD_RE.match(target) else "")
            nav = _nav_plan(key, raw)
            if nav is not None:
                return nav
            break                                    # a verb we know, target we don't

    # 4 — natural query, with a best-effort routing hint
    hint = _route_hint(raw)
    return {"kind": "query", "text": raw, "route_hint": hint["agent"],
            "matched": hint["matched"], "input": raw}


def help_commands() -> list[dict]:
    """The command menu the bar shows for ``/help`` — grounded in the real destinations."""
    nav = [{"command": f"/{k}", "does": f"go to {v.get('tab', v.get('mode'))}"}
           for k, v in _NAV.items() if k in HUD_MODES or k in CENTER_TABS]
    return [
        {"command": "@<agent>: …", "does": f"summon one of {', '.join(AGENTS[:6])}…"},
        {"command": "open <view>", "does": "jump to a HUD destination"},
        {"command": "<anything else>", "does": "ask — routed to the best agent"},
        *nav,
    ]


class CommandBar:
    """Stateful bar helper: resolves lines and keeps a bounded recall history.

    ``resolve`` records only *actionable* lines (navigate/summon/query) into the history
    so the bar's up-arrow recall skips ``/help`` and empty entries. History is capped.
    """

    def __init__(self, *, max_history: int = _MAX_HISTORY) -> None:
        self._history: deque[str] = deque(maxlen=int(max_history))

    def resolve(self, text: str) -> dict:
        plan = parse_command(text)
        if plan["kind"] in ("navigate", "summon", "query"):
            self._history.appendleft(plan["input"])
        return plan

    def history(self) -> list[str]:
        """Most-recent-first, deduped preserving order (bounded by ``max_history``)."""
        seen: set[str] = set()
        out: list[str] = []
        for item in self._history:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    def clear_history(self) -> None:
        self._history.clear()
