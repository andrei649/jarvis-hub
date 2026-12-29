"""
model_manager.py — H22.5 LRU-evicting residency manager for local model slots.

The hybrid router decides *which* local model a request wants (fast VRAM slot vs.
deep DDR5 slot); the backends (LM Studio / Ollama) load on demand and evict on
their own TTL. Under back-to-back fast→deep→fast traffic on a single GPU this can
thrash (load deep while fast is still resident → near-OOM → slow reload). This
manager mirrors ComfyUI's `model_management.free_memory()` + an LRU policy: it
tracks resident local models with last-used timestamps and **explicitly evicts
the LRU model before loading another**, keeping a VRAM headroom reserve — and it
never evicts the model serving an in-flight request (ref-counting).

Design constraints (H22.5):
  - **Kill-switch.** `JARVIS_MODEL_MANAGER` defaults OFF (GPU-unvalidated). When
    off, `ensure_resident()` is an immediate no-op. The manager is *best-effort*:
    it never raises into the caller — on any failure it falls through to today's
    behavior (the backend's own JIT load).
  - **Injectable controller.** load/unload go through a small controller protocol
    so the logic is unit-tested offline with fakes (no GPU / LM Studio / network).
    The default adapter wraps `LMStudioController`; for Ollama, eviction is a
    `keep_alive: 0` request and load is the H22.2 warm-up.
  - **Measured headroom (H382).** With a `capacity` (the hub gives it one) the free
    memory is read before each load and after each eviction, the loaded models and
    their sizes are the server's own list, models loaded outside Nerva included, and
    a model's size is what it was seen to take here, else its file plus a margin.
  - **Coarse headroom** is what decides when that cannot be measured (the server is on
    another computer, or does not say what is loaded): total VRAM is *probed*
    (`core/hardware.py`, DRA-44) with `JARVIS_VRAM_TOTAL_MB` as the override and the
    24GB constant as the last resort, and the per-model sizes are static hints.
    `JARVIS_VRAM_RESERVE_MB` is kept free on the card in both.

Each public state mutation is guarded by an asyncio lock. Callers that need
protection across loading and generation enter `using()` first, then await
`ensure_resident()` inside it. A standalone ensure call is not an atomic lease.
Without a `capacity`, confirmed entries represent controller acknowledgments, not
measured hardware residency.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

logger = logging.getLogger("jarvis.llm.model_manager")

# Coarse, static defaults (MB). The real card is a 24GB GPU; reserve ~2GB of
# headroom so a load never tips into OOM. Both are env-overridable.
DEFAULT_VRAM_TOTAL_MB = 24_576
DEFAULT_VRAM_RESERVE_MB = 2_048
# Fallback size hint for a model we have no estimate for. Deliberately large so
# an unknown model is treated as "needs room" rather than "fits for free".
DEFAULT_MODEL_SIZE_MB = 8_192
# How long the last reading of the server's list serves a model that was in it.
_READING_SECONDS = 10.0


def _manager_enabled() -> bool:
    """`JARVIS_MODEL_MANAGER` kill-switch. Default OFF (unset / 0 / false)."""
    from agents.core.env_config import env_flag
    return env_flag("JARVIS_MODEL_MANAGER")


@dataclass(frozen=True)
class ControllerAck:
    """Exact controller acknowledgment, not a hardware residency measurement."""

    action: str
    model_id: str


class ModelController(Protocol):
    """Minimal load/unload surface the manager drives. Async, best-effort.

    Implementations must never need a real GPU to be *callable* — the default
    adapter delegates to LMStudioController, but tests inject a fake. Return
    value must be a matching ControllerAck; other results are unconfirmed.
    Raising is tolerated (logged, swallowed); cancellation propagates.
    """

    async def load(self, model_id: str) -> ControllerAck | None: ...
    async def unload(self, model_id: str) -> ControllerAck | None: ...


class LMStudioControllerAdapter:
    """Adapts an `LMStudioController` to the `ModelController` protocol.

    `load` → `controller.load_model(model_id)`; `unload` →
    `controller.unload_model(model_id)`. The controller already carries its own
    kill-switch. Only a successful exact-identity acknowledgment is accepted. For an Ollama backend,
    pass an adapter whose `unload` issues a `keep_alive: 0` request instead.
    """

    def __init__(self, controller, *, agent: str = "jarvis"):
        self._controller = controller
        self._agent = agent

    async def load(self, model_id: str):
        return self._ack(await self._controller.load_model(model_id, agent=self._agent), "load", model_id)

    async def unload(self, model_id: str):
        return self._ack(await self._controller.unload_model(model_id, agent=self._agent), "unload", model_id)

    @staticmethod
    def _ack(result, action: str, model_id: str) -> ControllerAck | None:
        # Partial-name resolution must not be mistaken for exact model identity.
        if (isinstance(result, dict) and result.get("status") == "ok"
                and result.get("kind") == "lmstudio_control"
                and result.get("action") == f"{action}_model"
                and result.get("model") == model_id
                and type(result.get("exit_code")) is int and result["exit_code"] == 0):
            return ControllerAck(action, model_id)
        return None


class LocalServerAdapter:
    """The controller of the server that answers the chats now: LM Studio's or Ollama's (H382).

    The hub's own two controllers, so every load and unload keeps their switch, permission,
    contract and measurement."""

    def __init__(self, router, controllers, *, agent: str = "jarvis"):
        self._router = router
        self._controllers = controllers
        self._agent = agent

    @property
    def server(self) -> str:
        name = getattr(self._router, "local_backend_name", "none")
        return name if name in self._controllers else ""

    async def load(self, model_id: str):
        return await self._told("load", model_id)

    async def unload(self, model_id: str):
        return await self._told("unload", model_id)

    async def _told(self, action: str, model_id: str) -> ControllerAck | None:
        if not (server := self.server):
            return None
        told = getattr(self._controllers[server], f"{action}_model")
        # An answer is waiting for this: it keeps the route and the model it was given.
        in_use = getattr(self._router, "active_model", None)
        result = await told(model_id, agent=self._agent, **({"refresh": False} if server == "ollama" else {}))
        if in_use and self._router.active_model != in_use:
            self._router.set_active_model(in_use)
        if server == "lm-studio":
            return LMStudioControllerAdapter._ack(result, action, model_id)
        ok = (isinstance(result, dict) and result.get("status") == "ok" and result.get("provider") == "ollama"
              and result.get("action") == f"{action}_model" and result.get("model") == model_id)
        return ControllerAck(action, model_id) if ok else None


class OllamaControllerAdapter:
    """Adapts an Ollama server to the `ModelController` protocol.

    Ollama has no explicit "unload" verb; instead residency is controlled per
    request via `keep_alive`:

      - **load** mirrors `OllamaBackend.warm_up`: POST `/api/generate` with an
        empty prompt (loads the weights without generating) and `keep_alive: -1`
        so the model is pinned resident and doesn't unload between turns.
      - **unload (evict)** is the same endpoint with `keep_alive: 0`, which tells
        Ollama to drop the model from memory immediately after the (no-op) call.

    The HTTP client is **injectable** so the adapter is unit-tested offline with a
    fake that records calls — no Ollama server, no network. Any client whose
    `post(url, json=...)` is awaitable works (httpx.AsyncClient is the default in
    production, constructed by the caller). Best-effort: a failing request is
    logged and swallowed so the manager falls through to today's JIT behavior.
    """

    def __init__(self, client, *, generate_path: str = "/api/generate"):
        self._client = client
        self._generate_path = generate_path

    async def load(self, model_id: str):
        # Warm-up: empty prompt loads weights without generating; keep_alive=-1
        # pins it resident. Identical contract to OllamaBackend.warm_up.
        return await self._post(model_id, keep_alive=-1)

    async def unload(self, model_id: str):
        # keep_alive=0 → Ollama evicts the model from memory right away.
        return await self._post(model_id, keep_alive=0)

    async def _post(self, model_id: str, *, keep_alive: int):
        try:
            response = await self._client.post(
                self._generate_path,
                json={
                    "model": model_id,
                    "prompt": "",
                    "keep_alive": keep_alive,
                    "stream": False,
                },
            )
            response.raise_for_status()
            body = response.json()
            action = "unload" if keep_alive == 0 else "load"
            if (isinstance(body, dict) and "error" not in body
                    and body.get("model") == model_id and body.get("done") is True
                    and body.get("response") == ""
                    and (body.get("done_reason") == "unload" if action == "unload"
                         else ("done_reason" not in body or body["done_reason"] == "load"))):
                return ControllerAck(action, model_id)
            return None
        except Exception:
            logger.warning(
                "ollama_control: keep_alive=%d request for %s failed",
                keep_alive, model_id, exc_info=True,
            )
            return None


class _Resident:
    """Bookkeeping for one resident model: last-used ts, ref-count, size hint."""

    __slots__ = ("model_id", "last_used", "refs", "size_mb")

    def __init__(self, model_id: str, size_mb: int, now: float):
        self.model_id = model_id
        self.last_used = now
        self.refs = 0
        self.size_mb = size_mb


class ModelManager:
    """LRU-evicting residency tracker for the local model slots.

    Typical use (best-effort, default-off via the kill-switch):

        async with manager.using(model_id):
            await manager.ensure_resident(model_id)
            await backend.generate(model=model_id, ...)

    `using()` ref-counts the model through loading and generation so it can't
    be evicted by a concurrent `ensure_resident()` between those steps.
    """

    def __init__(
        self,
        controller: Optional[ModelController] = None,
        *,
        vram_total_mb: Optional[int] = None,
        vram_reserve_mb: Optional[int] = None,
        size_hints: Optional[dict[str, int]] = None,
        default_size_mb: int = DEFAULT_MODEL_SIZE_MB,
        enabled: Optional[bool] = None,
        clock: Callable[[], float] = time.monotonic,
        capacity=None,
    ):
        self._controller = controller
        # H382: a local_capacity.LocalCapacity; its presence turns the measured path on.
        self._capacity = capacity
        self._read_at: float | None = None
        from agents.core.env_config import env_int
        # DRA-44 — precedence: explicit arg > JARVIS_VRAM_TOTAL_MB > the detected
        # card > the 24GB constant. env_int() returns its `default` on unset/blank/
        # non-numeric, so the detected value slots in as that default with no extra
        # branching. The probe is best-effort and cached in hardware.py: this runs on
        # the orchestrator boot path and must never raise.
        detected = None
        try:
            from agents.core import hardware
            detected = hardware.detected_vram_total_mb()
        except Exception:  # pragma: no cover - probe failures are not fatal
            logger.debug("VRAM detection unavailable", exc_info=True)
        self.vram_total_mb = (
            vram_total_mb if vram_total_mb is not None
            else env_int("JARVIS_VRAM_TOTAL_MB", detected or DEFAULT_VRAM_TOTAL_MB, minimum=0)
        )
        self.vram_reserve_mb = (
            vram_reserve_mb if vram_reserve_mb is not None
            else env_int("JARVIS_VRAM_RESERVE_MB", DEFAULT_VRAM_RESERVE_MB, minimum=0)
        )
        self._size_hints = dict(size_hints or {})
        self._default_size_mb = default_size_mb
        # Resolve the kill-switch once at construction unless overridden. The
        # caller may pass enabled=True/False explicitly (tests); otherwise the
        # env var decides, default OFF.
        self._enabled = _manager_enabled() if enabled is None else bool(enabled)
        self._clock = clock
        self._residents: dict[str, _Resident] = {}
        self._active_refs: dict[str, int] = {}
        self._lock = asyncio.Lock()

    # ── introspection ───────────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def resident_models(self) -> list[str]:
        """Resident model ids, LRU-first (oldest last_used at index 0)."""
        return [r.model_id for r in sorted(self._residents.values(), key=lambda r: r.last_used)]

    def is_resident(self, model_id: str) -> bool:
        return model_id in self._residents

    def used_mb(self) -> int:
        """Sum of size hints for all resident models."""
        return sum(r.size_mb for r in self._residents.values())

    def _size_of(self, model_id: str) -> int:
        return self._size_hints.get(model_id, self._default_size_mb)

    def _headroom_ok(self, incoming_mb: int) -> bool:
        """True if loading `incoming_mb` keeps us within total − reserve."""
        budget = self.vram_total_mb - self.vram_reserve_mb
        return self.used_mb() + incoming_mb <= budget

    # ── core API ────────────────────────────────────────────────────
    async def ensure_resident(self, model_id: str) -> None:
        """Make `model_id` resident, evicting LRU models for headroom first.

        No-op (returns immediately) when the kill-switch is off or `model_id`
        is falsy. Best-effort: any controller failure is logged and swallowed so
        the caller falls through to the backend's own JIT load. Never raises.
        """
        if not self._enabled or not model_id:
            return
        from .gpu_handoff import until_free

        await until_free()                      # H515: a picture has the card; nothing is loaded beside it
        try:
            async with self._lock:
                if self._capacity is not None and await self._ensure_measured(model_id):
                    return
                now = self._clock()
                resident = self._residents.get(model_id)
                if resident is not None:
                    resident.last_used = now  # touch: already hot
                    return

                incoming = self._size_of(model_id)
                # Evict LRU models (never ref'd / in-flight) until there's room.
                while not self._headroom_ok(incoming):
                    victim = self._pick_lru_evictable()
                    if victim is None:
                        # Everything resident is pinned in-flight (or nothing is
                        # resident yet but the model is simply too big for the
                        # budget). Stop trying to free; attempt the load anyway —
                        # the backend may overcommit or fail on its own.
                        logger.warning(
                            "model_manager: no evictable model to make room for %s "
                            "(used=%dMB, incoming=%dMB, budget=%dMB) — loading anyway",
                            model_id, self.used_mb(), incoming,
                            self.vram_total_mb - self.vram_reserve_mb,
                        )
                        break
                    if not await self._evict(victim):
                        return

                await self._load(model_id, incoming, now)
        except Exception:
            # Best-effort: never let residency management break a request.
            logger.warning("model_manager: ensure_resident(%s) failed", model_id, exc_info=True)

    async def _ensure_measured(self, model_id: str) -> bool:
        """The same, decided by what is measured. False when it cannot be, so the static budget decides."""
        from .local_capacity import FILE_MARGIN, look, size_of

        server = getattr(self._controller, "server", "")
        now = self._clock()
        held = self._resident_of(server, model_id)
        if not server:
            return False
        if held is not None and self._read_at is not None and now - self._read_at < _READING_SECONDS:
            held.last_used = now
            return True
        seen = await look(server)
        if seen.why_not or seen.loaded is None:
            return False
        self._take_in(seen, now)
        if (held := self._resident_of(server, model_id)) is not None:
            held.last_used = now
            return True
        need, source = await size_of(server, model_id)
        if not need:
            return False
        need = need if source == "measured" else int(need * FILE_MARGIN)
        while not self._fits(seen.memory, need):
            victim = self._pick_lru_evictable()
            if victim is None:
                logger.warning("model_manager: %s needs %d MB and nothing that is loaded can go; the server decides",
                               model_id, need >> 20)
                break
            if not await self._evict(victim):
                return True
            seen = await look(server)
            if seen.why_not or seen.loaded is None:
                return True                 # it was measurable a moment ago: do not guess now
            self._take_in(seen, now)
        await self._load(model_id, need >> 20, now)
        return True

    def _fits(self, memory, need: int) -> bool:
        """A model the card can hold must fit on the card, less the reserve; a larger one, and any
        model without a card, in all the memory a model may take."""
        reserve = self.vram_reserve_mb << 20
        if memory.card_total and memory.card != "apple" and need <= memory.card_total - reserve:
            return need + reserve <= (memory.card_free or 0)
        return memory.room is None or need <= memory.room

    def _take_in(self, seen, now: float) -> None:
        """The server's list is the truth: what it no longer holds is forgotten, and what was
        loaded outside Nerva counts, as used longest ago."""
        from .local_capacity import _same

        before = self._residents
        self._residents = {}
        for row in seen.loaded:
            old = next((old for name, old in before.items() if _same(seen.server, row.model, name)), None)
            entry = _Resident(row.model, (row.size or self._default_size_mb << 20) >> 20,
                              old.last_used if old else float("-inf"))
            entry.refs = sum(refs for name, refs in self._active_refs.items() if _same(seen.server, row.model, name))
            self._residents[row.model] = entry
        self._read_at = now

    def _resident_of(self, server: str, model_id: str) -> Optional["_Resident"]:
        from .local_capacity import _same

        return next((row for name, row in self._residents.items() if _same(server, name, model_id)), None)

    def using(self, model_id: str) -> "_ResidencyRef":
        """Async context manager that pins `model_id` for an in-flight request.

        While held, the model's ref-count is > 0 so `ensure_resident()` will
        never evict it. A no-op when the kill-switch is off. Entering does NOT
        load the model — call `ensure_resident()` inside this context if you
        need it resident. `using()` protects whatever is (or becomes) resident
        under that id.
        """
        return _ResidencyRef(self, model_id)

    async def acquire(self, model_id: str) -> None:
        """Increment the in-flight ref-count for `model_id` (no-op when off)."""
        if not self._enabled or not model_id:
            return
        async with self._lock:
            self._active_refs[model_id] = self._active_refs.get(model_id, 0) + 1
            resident = self._residents.get(model_id)
            if resident is not None:
                resident.refs = self._active_refs[model_id]
                resident.last_used = self._clock()

    async def release(self, model_id: str) -> None:
        """Release active protection without manufacturing confirmed residency."""
        if not self._enabled or not model_id:
            return
        async with self._lock:
            refs = max(0, self._active_refs.get(model_id, 0) - 1)
            if refs:
                self._active_refs[model_id] = refs
            else:
                self._active_refs.pop(model_id, None)
            resident = self._residents.get(model_id)
            if resident is not None:
                resident.refs = refs
                resident.last_used = self._clock()

    def lost(self, models: list[str]) -> None:
        """*models* are not loaded any more, by somebody else's hand (H515)."""
        for model_id in models:
            self._residents.pop(model_id, None)
        self._read_at = None

    # ── helpers ─────────────────────────────────────────────────────
    def _pick_lru_evictable(self) -> Optional[_Resident]:
        """Least-recently-used resident with no in-flight refs, or None."""
        candidates = [r for r in self._residents.values() if r.refs == 0]
        if not candidates:
            return None
        return min(candidates, key=lambda r: r.last_used)

    async def _evict(self, resident: _Resident) -> bool:
        """Retain accounting unless the exact unload is acknowledged."""
        if self._controller is None:
            return False
        ack = await self._controller.unload(resident.model_id)
        if not isinstance(ack, ControllerAck) or ack != ControllerAck("unload", resident.model_id):
            logger.warning("model_manager: unload unconfirmed for %s", resident.model_id)
            return False
        self._residents.pop(resident.model_id, None)
        return True

    async def _load(self, model_id: str, size_mb: int, now: float) -> None:
        """Publish confirmed tracking only after an exact load acknowledgment."""
        if self._controller is None:
            return
        ack = await self._controller.load(model_id)
        if not isinstance(ack, ControllerAck) or ack != ControllerAck("load", model_id):
            logger.warning("model_manager: load unconfirmed for %s", model_id)
            return
        resident = _Resident(model_id, size_mb, now)
        resident.refs = self._active_refs.get(model_id, 0)
        self._residents[model_id] = resident


class _ResidencyRef:
    """Async context manager returned by `ModelManager.using()`."""

    def __init__(self, manager: ModelManager, model_id: str):
        self._manager = manager
        self._model_id = model_id

    async def __aenter__(self) -> "_ResidencyRef":
        await self._manager.acquire(self._model_id)
        return self

    async def __aexit__(self, *exc) -> bool:
        await self._manager.release(self._model_id)
        return False
