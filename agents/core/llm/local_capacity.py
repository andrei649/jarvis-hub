"""H382 — does a local model fit the memory that is free now, and what did loading it change.

Before LM Studio or Ollama is told to load a model, the memory of this computer is measured
(the graphics card's and the ordinary one, free now, not the total) and set against what the
model takes: what it was seen to take here, else the size of its file. A model that cannot fit
is not loaded; the answer names the loaded models that would have to go first, and unloads them
only when the owner asked for that. After a load or an unload the server's own list and the
memory are read again, so "loaded" means the server lists it, and the figures are measured.

What cannot be measured is said, never assumed: a server on another computer, a server that
gives no size, a card that does not answer. Such a load goes on as it always did.

The size of the file is the least a model takes; its context comes on top. So a load is refused
only for certain, and the model manager, which has to choose by itself, adds a margin.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from . import local_fitness, local_keys
from .howard_model import tagged

logger = logging.getLogger("jarvis.llm.local_capacity")

#: Room for a model's context when only the size of its file is known.
FILE_MARGIN = 1.2
_MB = 2**20
_WAIT_SECONDS = 0.25
_TRIES = 20
#: The part of an unloaded model's memory that has to be free again before the next decision.
_GIVEN_BACK = 0.8
Unload = Callable[[str], Awaitable[bool]]


def gib(size: float) -> str:
    return f"{size / 2**30:.1f} GiB"


# ── the memory of this computer ──────────────────────────────────────────────────

@dataclass(frozen=True)
class Memory:
    """Bytes, measured now. None: not measured."""

    card: str = "none"                  # nvidia | amd | apple | none | unknown, or "stated" by the owner
    card_total: int | None = None
    card_free: int | None = None
    ram_total: int | None = None
    ram_free: int | None = None         # what a model may take: the system keeps its share
    ram_available: int | None = None    # what the system reports

    @property
    def room(self) -> int | None:
        """What a model can take now, card and ordinary memory together."""
        if self.ram_free is None or self.card == "unknown":
            return None
        if self.card in ("apple", "none"):          # Apple's card uses the same memory
            return self.ram_free
        free = self.card_total if self.card_free is None else self.card_free
        return None if free is None else free + self.ram_free

    @property
    def available(self) -> int | None:
        if self.ram_available is None or self.card == "unknown":
            return None
        if self.card in ("apple", "none"):
            return self.ram_available
        return None if self.card_free is None else self.card_free + self.ram_available

    def words(self) -> str:
        if self.card in ("apple", "none") or self.card_free is None:
            return f"{gib(self.ram_free or 0)} of memory"
        return f"{gib(self.card_free)} on the graphics card and {gib(self.ram_free or 0)} of ordinary memory"

    def public(self) -> dict:
        return {"card": self.card, "card_total_bytes": self.card_total, "card_free_bytes": self.card_free,
                "memory_total_bytes": self.ram_total, "memory_free_bytes": self.ram_free, "room_bytes": self.room}


def read_memory() -> Memory:
    """Measure now. It runs the card's own tool, so call it off the event loop."""
    from agents.core import hardware
    from agents.core.env_config import env_int

    gpu = hardware.detect_gpu(force=True)
    kind = str(gpu.get("kind") or "none")
    several = "vram_all_cards_mb" in gpu            # one model can be spread over every card
    total = gpu.get("vram_all_cards_mb" if several else "vram_total_mb") if gpu.get("measured") else None
    used = gpu.get("vram_used_all_cards_mb" if several else "vram_used_mb") if gpu.get("measured") else None
    if kind != "apple" and (stated := env_int("JARVIS_VRAM_TOTAL_MB", 0, minimum=1)):
        kind, total = kind if total else "stated", stated
    out = Memory(kind, total * _MB if total else None,
                 max(0, total - used) * _MB if total and used is not None else None)
    try:
        import psutil

        ram = psutil.virtual_memory()
    except Exception:  # noqa: BLE001 — not measured
        logger.warning("the free memory of this computer could not be read", exc_info=True)
        return out
    keep = ram.total * (1 - local_fitness.RAM_SHARE)
    return replace(out, ram_total=int(ram.total), ram_available=int(ram.available),
                   ram_free=max(0, int(ram.available - keep)))


# ── what is loaded, and what a model takes ───────────────────────────────────────

@dataclass(frozen=True)
class Held:
    """One loaded model. ``size`` is what the server says it takes, or its file's size."""

    server: str
    model: str
    size: int | None = None


@dataclass(frozen=True)
class Look:
    """One measurement: the memory, and what the two servers hold in it."""

    server: str
    memory: Memory = field(default_factory=Memory)
    loaded: tuple[Held, ...] | None = ()        # of this server; None when it does not say
    elsewhere: tuple[Held, ...] = ()            # of the other one, in the same memory
    listed: frozenset[str] = frozenset()
    why_not: str = ""                           # why nothing can be measured

    def holds(self, model: str) -> bool | None:
        if self.loaded is None:
            return None
        return any(_same(self.server, held.model, model) for held in self.loaded)

    def lists(self, model: str) -> bool:
        """Whether exactly *model* is still loaded; another copy of it is another model here."""
        return any(self.exactly(held, model) for held in self.loaded or ())

    def exactly(self, held: Held, model: str) -> bool:
        return held.model == model or self.server == "ollama" and _same("ollama", held.model, model)

    def size_loaded(self, model: str) -> int | None:
        return next((held.size for held in self.loaded or () if _same(self.server, held.model, model)), None)


def _same(server: str, held: str, model: str) -> bool:
    if server == "ollama":
        return tagged(held) == tagged(model)
    # LM Studio calls a second copy of a model "name:2".
    return held == model or (held.startswith(f"{model}:") and held[len(model) + 1:].isdigit())


#: (server, address, model, build) -> bytes a load was seen to take in this process.
_seen: dict[tuple[str, str, str, str], int] = {}


async def look(server: str) -> Look:
    """Measure the memory and read what both servers hold in it, now."""
    from .local_model_inventory import hub_server_facts, hub_server_urls

    urls = hub_server_urls()
    if not local_fitness.on_this_computer(urls[server]):
        return Look(server, loaded=None, why_not=f"{local_keys.LABELS[server]} runs on another computer, "
                    "whose memory Nerva cannot measure")
    raw, memory = await asyncio.gather(hub_server_facts(force_refresh=True), asyncio.to_thread(read_memory))

    def held(name: str) -> tuple[Held, ...] | None:
        facts = raw.get(name) or {}
        if not facts.get("residency_ok"):
            return None
        cloud, taken = facts.get("cloud_ids") or (), facts.get("loaded_bytes") or {}
        details = facts.get("details") or {}
        return tuple(Held(name, model, taken.get(model) or (details.get(model) or {}).get("size_bytes"))
                     for model in sorted(facts.get("resident_ids") or ()) if model not in cloud)

    other = "ollama" if server == "lm-studio" else "lm-studio"
    here, there = held(server), (held(other) if local_fitness.on_this_computer(urls[other]) else ()) or ()
    if memory.card_total and memory.card_free is None and memory.card != "apple":
        # The card's own tool gives no figure: what the servers say they hold is the best there is.
        memory = replace(memory, card_free=max(0, memory.card_total - sum(row.size or 0 for row in (*(here or ()), *there))))
    why_not = ("the free memory of this computer could not be measured" if memory.room is None else
               f"{local_keys.LABELS[server]} does not say which models are loaded" if here is None else "")
    return Look(server, memory, here, there, frozenset((raw.get(server) or {}).get("catalog_ids") or ()), why_not)


async def size_of(server: str, model: str) -> tuple[int | None, str]:
    """``(bytes, "measured" | "file" | "")``: what *model* takes once loaded, as well as it is known."""
    facts = await local_fitness.read_facts(server, model)
    if facts is None:
        return None, ""
    record = local_fitness.records().get(local_fitness._key(server, facts.origin, model))
    if record and not local_fitness.stale_reasons(record, facts) and (used := record["memory"].get("used_bytes")):
        return used, "measured"
    if used := _seen.get((server, facts.origin, facts.model, facts.build)):
        return used, "measured"
    return (facts.size_bytes, "file") if facts.size_bytes else (None, "")


# ── the decision ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Plan:
    """What a load of ``model`` would meet: ``loaded`` (it is there), ``fits``, ``no_room`` (it
    fits once ``unload`` is gone), ``too_large`` or ``unknown``."""

    verdict: str
    model: str
    seen: Look
    need: int | None = None
    need_from: str = ""
    unload: tuple[Held, ...] = ()
    reason: str = ""

    @property
    def refused(self) -> bool:
        return self.verdict in ("no_room", "too_large")


def _enough(shortage: int, held: tuple[Held, ...], last: str) -> tuple[Held, ...]:
    """The fewest loaded models that give back *shortage* bytes; the model *last* only when the
    others do not suffice."""
    rows = sorted((row for row in held if row.size), key=lambda row: row.size or 0)
    for pool in ([row for row in rows if row.model != last], rows):
        if sum(row.size or 0 for row in pool) < shortage:
            continue
        one = next((row for row in pool if (row.size or 0) >= shortage), None)
        if one is not None:                     # the smallest that is enough by itself
            return (one,)
        chosen: tuple[Held, ...] = ()
        for row in reversed(pool):              # the largest first: the fewest of them
            chosen += (row,)
            shortage -= row.size or 0
            if shortage <= 0:
                return tuple(sorted(chosen, key=lambda row: row.model == last))
    return tuple(rows)


def decide(seen: Look, model: str, need: int | None, need_from: str, *, in_use: str = "", listed_as: str = "") -> Plan:
    if seen.lists(listed_as) if listed_as else seen.holds(model):
        return Plan("loaded", model, seen, seen.size_loaded(model) or need, need_from)
    room = seen.memory.room
    if seen.why_not or room is None:
        return Plan("unknown", model, seen, need, need_from, reason=seen.why_not)
    if not need:
        return Plan("unknown", model, seen, reason=f"{local_keys.LABELS[seen.server]} does not say how large {model} is")
    if need <= room:
        return Plan("fits", model, seen, need, need_from)
    source = "it took that much here" if need_from == "measured" else "the size of its file"
    text = f"{model} needs {gib(need)} ({source}); free now: {seen.memory.words()}"
    held = seen.loaded or ()
    if need <= room + sum(row.size or 0 for row in held):
        out = _enough(need - room, held, in_use)
        names = " and ".join(f"{row.model} ({gib(row.size or 0)})" for row in out)
        return Plan("no_room", model, seen, need, need_from, out, f"{text}. Unload {names} first")
    if need <= room + sum(row.size or 0 for row in (*held, *seen.elsewhere)):
        names = " and ".join(f"{row.model} ({gib(row.size or 0)})" for row in seen.elsewhere)
        return Plan("too_large", model, seen, need, need_from, reason=f"{text}. "
                    f"{local_keys.LABELS[seen.elsewhere[0].server]} holds {names}: unload it there first")
    card = (". If this computer has a graphics card that Nerva cannot read, set NERVA_VRAM_TOTAL_MB to its memory"
            if seen.memory.card == "none" else "")
    return Plan("too_large", model, seen, need, need_from, reason=f"{text}. That is not enough even with no other model loaded. "
                f"Choose a smaller model or a smaller quantization{card}")


# ── loading and unloading ────────────────────────────────────────────────────────

@dataclass
class Load:
    """One load between its two measurements."""

    plan: Plan | None
    unloaded: list[str] = field(default_factory=list)

    @property
    def already(self) -> bool:
        return self.plan is not None and self.plan.verdict == "loaded"

    @property
    def refused(self) -> bool:
        return self.plan is not None and self.plan.refused

    def refusal(self) -> dict:
        plan = self.plan
        gone = f". Unloaded already: {', '.join(self.unloaded)}" if self.unloaded else ""
        return {"reason": plan.reason + gone, "unload": [row.model for row in plan.unload],
                "unloaded": list(self.unloaded), "capacity": _facts(plan, plan.seen)}


def _facts(plan: Plan | None, before: Look, after: Look | None = None, took: int | None = None) -> dict:
    return {"known": not (after or before).why_not, "why_not": (after or before).why_not,
            "needed_bytes": plan.need if plan else None, "needed_from": plan.need_from if plan else "",
            "before": before.memory.public(), "after": after.memory.public() if after else None, "changed_bytes": took}


def _changed(before: Look, after: Look) -> int | None:
    """How many bytes fewer are free after than before."""
    was, now = before.memory.available, after.memory.available
    return None if was is None or now is None else was - now


class LocalCapacity:
    """The measuring half of the two controllers. One load or unload at a time, so that two of
    them never count on the same free memory."""

    def __init__(self, *, wait: float = _WAIT_SECONDS) -> None:
        self.lock = asyncio.Lock()
        self._wait = wait

    async def plan(self, server: str, model: str, *, in_use: str = "", again: bool = False,
                   listed_as: str = "") -> Plan:
        """*again*: the model was loaded a moment ago (H515). It may take what it had, also of the
        ordinary memory that a new load leaves to the system; what is not free it cannot have.
        *listed_as*: it is there only when the server lists exactly this name; another copy is not it."""
        seen = await look(server)
        if again:
            seen = replace(seen, memory=replace(seen.memory, ram_free=seen.memory.ram_available))
        need, source = await size_of(server, model) if not seen.why_not else (None, "")
        return decide(seen, model, need, source, in_use=in_use, listed_as=listed_as)

    async def before_load(self, server: str, model: str, *, unload: Unload | None = None, in_use: str = "",
                          again: bool = False, listed_as: str = "") -> Load:
        """Measure, and with *unload* (the owner asked for it) make the room that is missing."""
        try:
            load = Load(await self.plan(server, model, in_use=in_use, again=again, listed_as=listed_as))
            while unload is not None and load.plan.verdict == "no_room":
                victim, before = load.plan.unload[0].model, load.plan.seen
                if not await unload(victim):
                    break
                load.unloaded.append(victim)
                await self._gone(server, (victim,), before)
                now = await self.plan(server, model, in_use=in_use, again=again, listed_as=listed_as)
                if now.verdict == "no_room" and any(row.model == victim for row in now.unload):
                    load.plan = replace(now, reason=f"{local_keys.LABELS[server]} still holds {victim} after it was "
                                        "told to unload it")
                    break
                load.plan = now
            return load
        except Exception:  # noqa: BLE001 — a measurement that fails must not stop a load
            logger.warning("the memory for %s could not be checked", model, exc_info=True)
            return Load(None)

    async def after_load(self, server: str, load: Load, *, listed_as: str = "") -> dict:
        """``{"resident", "detail", "capacity"}``: what the server and the memory say now.
        *listed_as*: the name it was loaded under, when that is not its own."""
        if load.plan is None:
            return {"resident": None, "detail": "Loaded. The memory it takes could not be measured.", "capacity": None}
        before, model = load.plan.seen, load.plan.model
        try:
            after = await self._until(server, lambda seen: seen.holds(listed_as or model) is not False)
            took = after.size_loaded(model) if server == "ollama" else None
            changed = _changed(before, after)
            if server != "ollama" and load.plan.need_from == "file" and changed is not None \
                    and load.plan.need * 0.8 <= changed <= load.plan.need * 4:
                took = changed              # LM Studio does not say it: the memory that went does
            if took and (facts := await local_fitness.read_facts(server, model)) is not None:
                _seen[(server, facts.origin, facts.model, facts.build)] = took
        except Exception:  # noqa: BLE001 — loaded, and not measured
            logger.warning("the memory %s takes could not be measured", model, exc_info=True)
            return {"resident": None, "detail": "Loaded. The memory it takes could not be measured.", "capacity": None}
        gone = f"Unloaded for it: {', '.join(load.unloaded)}. " if load.unloaded else ""
        return {"resident": after.holds(listed_as or model), "unloaded": list(load.unloaded),
                "capacity": _facts(load.plan, before, after, changed),
                "detail": f"{gone}Loaded. " + (f"It takes {gib(took)}. " if took else "")
                          + (f"{after.why_not}." if after.why_not else f"Free now: {after.memory.words()}.")}

    async def before_unload(self, server: str) -> Look | None:
        try:
            return await look(server)
        except Exception:  # noqa: BLE001 — the unload goes on, unmeasured
            logger.warning("the memory could not be measured before an unload", exc_info=True)
            return None

    async def after_unload(self, server: str, before: Look | None, models: tuple[str, ...]) -> dict:
        """The same for an unload. No *models* means all of them."""
        if before is None:
            return {"resident": None, "detail": "Unloaded.", "capacity": None}
        try:
            after = await self._gone(server, models, before)
        except Exception:  # noqa: BLE001 — unloaded, and not measured
            logger.warning("the memory could not be measured after an unload", exc_info=True)
            return {"resident": None, "detail": "Unloaded.", "capacity": None}
        still = (None if after.loaded is None else any(after.lists(model) for model in models) if models
                 else bool(after.loaded))
        changed = _changed(before, after)
        back = f"{gib(-changed)} came back. " if changed is not None and changed < 0 else ""
        return {"resident": still, "capacity": _facts(None, before, after, changed),
                "detail": f"Unloaded. {back}" + (f"{after.why_not}." if after.why_not
                                                 else f"Free now: {after.memory.words()}.")}

    async def _gone(self, server: str, models: tuple[str, ...], before: Look) -> Look:
        """Look until *models* (none: all) are off the list and most of their memory is free: a
        server takes a model off its list a moment before the card has the memory back, and a
        reading in between would cost the owner another model."""
        held = sum(row.size or 0 for row in before.loaded or ()
                   if not models or any(before.exactly(row, model) for model in models))

        def done(seen: Look) -> bool:
            if any(seen.lists(model) for model in models) if models else seen.loaded:
                return False
            changed = _changed(before, seen)
            return not held or changed is None or -changed >= held * _GIVEN_BACK

        return await self._until(server, done)

    async def _until(self, server: str, done: Callable[[Look], bool]) -> Look:
        """Look until *done*, for some seconds at most: a server answers a little before its list does."""
        seen = await look(server)
        for _ in range(_TRIES):
            if done(seen):
                break
            await asyncio.sleep(self._wait)
            seen = await look(server)
        return seen


__all__ = ["FILE_MARGIN", "Held", "Load", "LocalCapacity", "Look", "Memory", "Plan", "decide", "gib", "look",
           "read_memory", "size_of"]
