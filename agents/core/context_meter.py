"""The context meter (H412): what fills the model's window for this conversation.

``/context``, ``GET /api/sessions/{id}/context`` and the HUD meter all read this one
function, and it reads the **same policy object the compaction loop uses**
(``Orchestrator._compaction_model`` / ``_compaction_policy``, ``context_compressor``):
the window, the soft tier (images go first) and the hard tier (older text is
summarised). A meter that re-derived its own thresholds would report a state the
compressor does not share. ``last_compaction`` is the newest one the audit log has for this
conversation (H390, ``compaction_lineage``). ``capacity`` says where the window comes from: a
size nobody reported is an estimate and is called one (H673, ``llm.effective_window.Capacity``).

The next request is split by category, in tokens:

* ``system`` — the routed agent's soul, the shared identity contract, the host facts and
  the per-turn scaffold (``prompt_size``, the same pieces ``nerva prompt-size`` costs);
* ``tools`` — every tool schema the model is offered, one row per tool;
* ``skills`` — the skills index and any skills the session carries;
* ``memory`` — the living core-memory block the next turn would send;
* ``history`` — the conversation's stored turns, costed as the compressor costs them;
* ``attachments`` — images in the history and ``@file`` attachments
  (``--- Attached Context ---`` blocks), which the history figure leaves out.

The categories add up to ``used``; ``free`` is what is left of the window. Every figure
is an estimate from the runtime's own estimator, and the payload says so; the exact size
of a request is the one the provider reports back (H673), shown as ``measured`` when
there is one. ``comparison`` (H048) says how far off the estimate is: the last request of this
conversation, estimated and counted, and the range over the model's last requests
(``token_calibration``). ``quality`` (H646) is the answer to "it got forgetful": how many of the details said here
the last request still had, and how much of it began like the request before
(``context_quality``, ``prompt_prefix``). Read-only: nothing here compacts, writes or calls a model.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .llm.effective_window import Capacity

logger = logging.getLogger("jarvis.context_meter")

CATEGORIES = ("system", "tools", "skills", "memory", "history", "attachments")
GRID_CELLS = 100
_SYSTEM = {"identity", "host-detected", "environment-hint", "turn-scaffold"}


class MeterUnavailable(RuntimeError):
    """The meter cannot be computed for this conversation; the message says why."""


def _estimate(text: str) -> int:
    from .llm.tokenizer import estimate_tokens

    return estimate_tokens(text) if text else 0


def _fixed_floor(orch: Any, agent: str) -> dict[str, list[dict]]:
    """The per-call floor by category, from ``prompt_size`` (no backend, no request)."""
    from .prompt_size import (
        environment_hint_component,
        host_detected_component,
        identity_component,
        scaffold_component,
        skills_index_component,
        skills_loaded_component,
        soul_components,
        tool_schema_components,
    )

    root = Path(__file__).resolve().parent.parent          # …/agents
    rows: dict[str, list[dict]] = {name: [] for name in CATEGORIES}
    souls = soul_components(root)
    soul = next((c for c in souls if c.name == f"soul:{agent}"), None)
    if soul is None and souls:
        soul = max(souls, key=lambda c: c.tokens)          # worst realistic case
    pieces = [soul] if soul is not None else []
    pieces += [identity_component(root), host_detected_component(), environment_hint_component(),
               scaffold_component()]
    for piece in pieces:
        if piece is not None and piece.tokens:
            rows["system"].append(piece.as_dict())
    server = getattr(orch, "tool_rpc", None)
    try:
        specs = server.tools() if server is not None else []
    except Exception:  # noqa: BLE001
        specs = []
    rows["tools"] = [c.as_dict() for c in tool_schema_components(specs) if c.tokens]
    from .skills.project_skills import turn_view

    loader = turn_view(getattr(orch, "skills", None))
    index = ""
    try:
        index = loader.prompt_index(agent) if callable(getattr(loader, "prompt_index", None)) else ""
    except Exception:  # noqa: BLE001
        index = ""
    rows["skills"] = [c.as_dict() for c in (skills_index_component(index or ""),
                                            skills_loaded_component("")) if c.tokens]
    return rows


def _history_rows(turns: list[dict]) -> tuple[int, int, int, int]:
    """``(history_tokens, attachment_tokens, images, attached_blocks)``."""
    from .context_compressor import IMAGE_TOKEN_COST, _has_image
    from .context_refs import MARKER

    history = attachments = images = blocks = 0
    for turn in turns:
        content = str(turn.get("content", "") or "")
        if _has_image(turn):
            images += 1
            attachments += IMAGE_TOKEN_COST
            if content.startswith("data:image/"):
                content = ""
        if MARKER in content:
            head, _, attached = content.partition(MARKER)
            blocks += 1
            attachments += _estimate(MARKER + attached)
            content = head
        history += _estimate(content)
    return history, attachments, images, blocks


@contextlib.contextmanager
def as_a_message_of(orch: Any, principal: Any, session_id: str) -> Iterator[None]:
    """Measure as *principal*'s next message in *session_id* would run. Which tools a turn is offered depends on who
    speaks and where, so without this a page counts fewer than ``/context`` in the chat (H236)."""
    from .orchestrator import (
        _active_session,
        _session_is_shared,
        bind_turn_principal,
        reset_turn_principal,
    )

    speaker, session = bind_turn_principal(principal), _active_session.set(session_id)
    shared = _session_is_shared.set(session_id == orch._session_id_default)
    try:
        yield
    finally:
        _session_is_shared.reset(shared)
        _active_session.reset(session)
        reset_turn_principal(speaker)


async def breakdown(orch: Any, session_id: str, *, agent: str = "jarvis") -> dict:
    """The meter for *session_id*: categories, window, tiers and a 100-cell grid."""
    from .session_runtime import choice_for

    choice = choice_for(getattr(orch, "llm_router", None), agent)   # H076, H260: as its next message would
    model = choice.model if choice else orch._compaction_model()
    policy = orch._compaction_policy()
    capacity = await _capacity(orch, choice, agent, model, policy)
    window = capacity.tokens
    policy = replace(policy, per_model={model: window}, output_reserve=0)
    floor = await asyncio.to_thread(_fixed_floor, orch, agent)
    memory_text = ""
    block = getattr(orch, "_living_core_memory_block", None)
    if callable(block):
        try:
            memory_text = await asyncio.to_thread(block, freeze=False)
        except Exception:  # noqa: BLE001
            memory_text = ""
    memory = getattr(orch, "memory", None)
    try:
        turns = await memory.get_history(session_id) if memory is not None else []
    except Exception as exc:  # noqa: BLE001 — e.g. UnverifiedRewind: the history is not readable
        from .memory.conversation import UnverifiedRewind
        from .memory.manager import RewindRefused

        if isinstance(exc, (UnverifiedRewind, RewindRefused)):
            raise MeterUnavailable("this conversation's history cannot be verified, so it is not measured") from exc
        raise
    turns = [t for t in (turns or []) if isinstance(t, dict)]
    history, attachments, images, blocks = _history_rows(turns)
    tokens = {
        "system": sum(r["tokens"] for r in floor["system"]),
        "tools": sum(r["tokens"] for r in floor["tools"]),
        "skills": sum(r["tokens"] for r in floor["skills"]),
        "memory": _estimate(memory_text),
        "history": history,
        "attachments": attachments,
    }
    used = sum(tokens.values())
    free = max(0, window - used)
    soft, hard = int(policy.soft * window), int(min(0.85, policy.hard) * window)
    tier = policy.tier(history + attachments, model)
    categories = []
    for name in CATEGORIES:
        detail = floor.get(name) or []
        row = {"name": name, "tokens": tokens[name],
               "share": round(tokens[name] / window, 4) if window else 0.0}
        if detail:
            row["items"] = sorted(detail, key=lambda r: (-r["tokens"], r["name"]))
        categories.append(row)
    categories[CATEGORIES.index("history")]["turns"] = len(turns)
    categories[CATEGORIES.index("attachments")]["images"] = images
    categories[CATEGORIES.index("attachments")]["attached_blocks"] = blocks
    # The provider's own count of this conversation's last request (H673), when one
    # reported it and no turn has been dropped from under it since.
    from . import compaction_lineage, token_calibration

    measured = None
    row = (getattr(orch, "__dict__", {}).get("_context_measured_by_session") or {}).get(str(session_id))
    if isinstance(row, tuple) and len(row) == 2 and int(row[1]) <= len(turns):
        measured = int(row[0])
    return {
        "session_id": session_id,
        "model": model,
        "window": window,
        "capacity": capacity.as_dict(),
        "used": used,
        "free": free,
        "percent": round(100.0 * used / window, 1) if window else 0.0,
        "categories": categories,
        "thresholds": {"soft": soft, "hard": hard, "soft_ratio": policy.soft,
                       "hard_ratio": min(0.85, policy.hard)},
        "compaction_tier": tier,
        "last_compaction": await asyncio.to_thread(compaction_lineage.last, getattr(orch, "audit", None), session_id),
        "quality": await _quality(orch, session_id, turns),
        "engine": _engine(orch),
        "grid": grid(tokens, window),
        "measured": measured if isinstance(measured, int) and measured > 0 else None,
        "comparison": await asyncio.to_thread(token_calibration.comparison, str(session_id), model, used),
        "estimated": True,
        "note": ("Estimates from the runtime's own token estimator; the provider's own count of "
                 "the last request is 'measured' when it reported one."),
    }


async def _capacity(orch: Any, choice: Any, agent: str, model: str, policy: Any) -> Capacity:
    """What the model of the next message reads at once. Its own server is asked where the hub
    has one; without an answer the figure is the estimate the compaction plans with."""
    from .llm.effective_window import Capacity, read_window, table_source
    from .session_runtime import chosen_window, route_for

    found = None
    try:
        router = getattr(orch, "llm_router", None)
        route = route_for(router, agent) if choice else None
        backend, name = route[:2] if route else (getattr(router, "_backend", None), model)
        window = await read_window(backend, name)
        found = window.capacity(name) if window.valid else None
    except Exception:  # noqa: BLE001 — e.g. a chosen model that cannot be used now
        logger.debug("the model's window could not be read", exc_info=True)
    if found is not None and found.source not in ("list", "family", "default"):
        return found
    listed = chosen_window(choice).get(model) if choice else None
    planned = int(listed or policy.window(model))
    if found is not None and found.tokens == planned:
        return found
    return Capacity(planned, "list" if listed or model in policy.per_model else table_source(model))


def _engine(orch: Any) -> dict:
    """The engine the next request uses (H434), and what it does with an older message."""
    from . import context_engines

    read = getattr(orch, "get_setting", None)
    name = context_engines.chosen(orch) if callable(read) else context_engines.DEFAULT
    return {"name": name, "does": context_engines.does(name),
            "on": bool(read("memory.context_compression", False)) if callable(read) else False}


async def _quality(orch: Any, session_id: str, turns: list[dict]) -> dict | None:
    """H646: what the last request still had of this conversation (``context_quality``). None when
    it could not be worked out; the meter stands without it."""
    from . import context_quality

    engine = _engine(orch)
    read = getattr(orch, "get_setting", None)
    window = read("memory.context_window", 6) if callable(read) else 6
    try:
        return await asyncio.to_thread(
            context_quality.report, str(session_id), turns, window=int(window),
            compressing=engine["on"], engine=engine["name"] if engine["on"] else "", older=engine["does"])
    except Exception:  # noqa: BLE001
        logger.debug("what the last request kept could not be worked out", exc_info=True)
        return None


def _older(meter: dict) -> str | None:
    """What an engine other than the default one does with an older message."""
    engine = meter.get("engine") or {}
    return engine.get("does") if engine.get("name") not in (None, "summary") else None


def grid(tokens: dict[str, int], window: int, cells: int = GRID_CELLS) -> list[str]:
    """*cells* cells, each the category that fills it (``free`` for the rest). Every
    category with any tokens gets at least one cell, largest remainders first, so the
    grid always sums to *cells*."""
    if window <= 0:
        return ["free"] * cells
    shares = {name: tokens.get(name, 0) * cells / window for name in CATEGORIES}
    counts = {name: int(share) for name, share in shares.items()}
    for name in CATEGORIES:
        if tokens.get(name, 0) > 0 and counts[name] == 0:
            counts[name] = 1
    total = sum(counts.values())
    if total > cells:                                   # over the window: scale down
        scale = cells / total
        counts = {name: max(1 if tokens.get(name, 0) else 0, int(c * scale)) for name, c in counts.items()}
        while sum(counts.values()) > cells:
            biggest = max(counts, key=lambda n: counts[n])
            counts[biggest] -= 1
    else:
        spare = min(cells - total, int(round(sum(shares.values()))) - total)
        for name in sorted(CATEGORIES, key=lambda n: -(shares[n] - int(shares[n]))):
            if spare <= 0:
                break
            if tokens.get(name, 0):
                counts[name] += 1
                spare -= 1
    out: list[str] = []
    for name in CATEGORIES:
        out.extend([name] * counts[name])
    return (out + ["free"] * cells)[:cells]


_GLYPH = {"system": "S", "tools": "T", "skills": "K", "memory": "M", "history": "H",
          "attachments": "A", "free": "·"}


def render(meter: dict, *, expand: bool = False) -> str:
    """The ``/context`` text: a 10×10 glyph grid and a usage table."""
    rows = meter["grid"]
    lines = [f"Context: {meter['used']:,} of {meter['window']:,} tokens ({meter['percent']}%) "
             f"— model {meter['model'] or 'default'}, estimated"]
    lines += [f"The model reads {meter['window']:,} tokens at once ({meter['capacity']['words']})."]
    for start in range(0, len(rows), 10):
        lines.append("  " + " ".join(_GLYPH.get(c, "?") for c in rows[start:start + 10]))
    lines.append("  S system · T tools · K skills · M memory · H history · A attachments · · free")
    lines.append("")
    lines.append(f"{'category':<12}{'tokens':>10}{'of window':>11}")
    for row in meter["categories"]:
        extra = ""
        if row["name"] == "history":
            extra = f"  ({row.get('turns', 0)} turns)"
        elif row["name"] == "attachments" and (row.get("images") or row.get("attached_blocks")):
            extra = f"  ({row.get('images', 0)} images, {row.get('attached_blocks', 0)} @file blocks)"
        lines.append(f"{row['name']:<12}{row['tokens']:>10,}{row['share'] * 100:>10.1f}%{extra}")
        if expand and row.get("items"):
            for item in row["items"][:15]:
                lines.append(f"    {item['name'][:36]:<36}{item['tokens']:>8,}")
    lines.append(f"{'free':<12}{meter['free']:>10,}")
    t = meter["thresholds"]
    lines.append("")
    older = _older(meter)
    then = f"from {t['hard']:,} older messages {older}" if older else f"older text is summarised at {t['hard']:,}"
    lines.append(f"Compaction: images go at {t['soft']:,} tokens ({t['soft_ratio']:.0%}), {then} "
                 f"({t['hard_ratio']:.0%}); this conversation is at tier '{meter['compaction_tier']}'.")
    if meter.get("last_compaction"):
        lines.append(f"Last compaction: {meter['last_compaction']['words']}")
    if meter.get("quality"):
        lines.extend(meter["quality"]["lines"])
    if meter.get("measured"):
        lines.append(f"The provider measured the last request at {meter['measured']:,} tokens.")
    if meter.get("comparison"):
        lines.extend(meter["comparison"]["lines"])
    if not expand:
        lines.append("/context all lists every tool and skill row.")
    return "\n".join(lines)


def compress_report(meter: dict) -> str:
    """``/compress --preview``: what compaction does for this conversation now — never a rewrite.

    Nerva compacts on the turn, inside the request it builds (the policy above), and
    never edits the stored conversation. So the preview reports, from the
    same policy, which of the three outcomes the next turn will take: nothing (below the
    soft tier), drop images (soft), or summarise older text (hard)."""
    tier = meter["compaction_tier"]
    t = meter["thresholds"]
    history = next(r for r in meter["categories"] if r["name"] == "history")["tokens"]
    attachments = next(r for r in meter["categories"] if r["name"] == "attachments")["tokens"]
    load = history + attachments
    head = (f"History and attachments: {load:,} tokens of a {meter['window']:,}-token window "
            f"({meter['capacity']['words']}).")
    if tier == "none":
        return (f"{head}\nNo-op: below the soft tier ({t['soft']:,} tokens), so nothing is dropped or "
                "summarised; the next request sends this conversation unchanged. The stored "
                "conversation was not changed.")
    if tier == "images":
        return (f"{head}\nAbove the soft tier ({t['soft']:,}): the next request drops images from older "
                "turns first (the text that described them stays); no text is summarised yet. The "
                "stored conversation was not changed.")
    if older := _older(meter):
        return (f"{head}\nAbove the hard tier ({t['hard']:,}): the next request drops older images, and older "
                f"messages {older}; the first and the latest ones are kept. The stored conversation was not changed.")
    return (f"{head}\nAbove the hard tier ({t['hard']:,}): the next request drops older images and "
            "summarises the older text, keeping the first and the latest turns verbatim; if the "
            "summariser fails it falls back to a deterministic digest. The stored conversation "
            "was not changed.")
