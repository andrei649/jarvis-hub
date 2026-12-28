"""H515 — one graphics card, two users: the chat model gives it up for a picture and gets it back.

A picture made on this computer needs memory that the loaded language model holds. Around one
approved picture (``image_generation_runtime``):

1. The picture waits until no local model is answering, and then until one that the hub is loading
   is loaded. An answer is never cut off, and one that waits goes before the next picture. After
   :data:`BUSY_SECONDS` of either the picture is refused.
2. From then on an answer from LM Studio or Ollama on this computer waits (:func:`attend`, on
   every model client). It goes ahead once half of its turn's own time has gone, or after
   :data:`LONGEST_WAIT`: the server then loads the model beside the picture, as without this.
3. What the two servers list as loaded is written to ``media/gpu_handoff.json`` and unloaded,
   each confirmed by the server's own list. A model that will not go stops the picture before
   anything is sent, and its approval is not used up.
4. After the picture, however it ended, the image program is told to free its memory and the
   models are loaded again with the context they had. A hub that was killed in between does
   this at its next start.

Loads and unloads go through the hub's two controllers, with their switch, permission and
contract. What this cannot do is said in the receipt and the picture is made as before: control is
switched off, ``lms`` is not installed, or a server does not say what it holds. An embedding model
is small and stays. Another program, or a second hub, that uses the same server is not seen here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import local_fitness, local_keys

logger = logging.getLogger("jarvis.llm.gpu_handoff")

SETTING = "gpu_handoff"
#: How long a picture waits for running answers, and at most how long an answer waits for a picture.
BUSY_SECONDS = 120.0
LONGEST_WAIT = 240.0
#: How long a job that may still be running in the image program is waited for before the reload.
DRAIN_SECONDS = 120.0
#: How long the reload waits for the image program's memory to come back.
ROOM_SECONDS = 20.0
_STEP = 0.1
_NAME = re.compile(r"[A-Za-z0-9._/:@\-]{1,200}")
_OLDEST_RECORD = 86_400.0


class NotHandedOver(RuntimeError):
    """The picture was not started. ``reason`` is the code the task keeps."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


# ── who has the card ─────────────────────────────────────────────────────────────
# Model clients run on the hub's loop, on the loops of background threads and in tests on one loop
# each, so this is a lock and counters that waiters look at again, not an asyncio primitive.

@dataclass
class _Card:
    lock: threading.Lock = field(default_factory=threading.Lock)
    answering: dict[str, int] = field(default_factory=dict)      # origin -> requests under way
    waiting: int = 0                                             # answers held back by a picture
    picture: object | None = None
    origins: frozenset[str] = frozenset()                        # of the servers the picture took it from


_card = _Card()
_own_change: ContextVar[bool] = ContextVar("gpu_handoff_own_change", default=False)


def busy_reason() -> str:
    """Why a model may not be loaded or unloaded by hand now, or ""."""
    if _card.picture is None or _own_change.get():
        return ""
    return "a picture is being made on this computer and has the graphics card; try again when it is done"


async def until_free() -> None:
    """Wait like an answer does. Whoever comes back loads a model or asks one."""
    await _wait_for_turn("")


def _asks_a_model_here(request: Any) -> str:
    """The origin of the server on this computer that *request* asks for an answer, or ""."""
    from ..turn_usage import _generation_request, _wire_model
    from .howard_model import cloud_name

    url = str(request.url)
    if not _generation_request(request) or not local_fitness.on_this_computer(url) or cloud_name(_wire_model(request) or ""):
        return ""                                       # the last: Ollama here passes it on to its cloud
    return local_keys.origin_of(url)


async def _wait_for_turn(origin: str) -> None:
    """Wait while a picture has the card, then count one answer of *origin* as under way."""
    from ..turn_notices import record_turn_notice
    from ..turn_runtime import note_turn_progress
    from .turn_retry import turn_seconds_left

    started, waits, limit = time.monotonic(), False, LONGEST_WAIT
    try:
        while True:
            with _card.lock:
                gone = time.monotonic() - started
                if _card.picture is None or gone >= limit or origin and origin not in _card.origins:
                    if waits:
                        _card.waiting -= 1
                        waits = False
                    if origin:
                        _card.answering[origin] = _card.answering.get(origin, 0) + 1
                    break
                if not waits:
                    waits = True
                    _card.waiting += 1
                    if (left := turn_seconds_left()) is not None:
                        limit = min(limit, left / 2)
            note_turn_progress()                # waiting for the card is not a stalled turn
            await asyncio.sleep(_STEP)
    finally:
        if waits:
            with _card.lock:
                _card.waiting -= 1
    if gone >= 1:
        record_turn_notice("waited_for_picture", f"This answer waited {gone:.0f} seconds: the graphics card was "
                           "making a picture.")


def _answered(origin: str):
    """What ends one answer that was counted. It counts once, however often it is called."""
    left = [True]

    def leave() -> None:
        with _card.lock:
            if left and left.pop():
                if (count := _card.answering.get(origin, 0) - 1) > 0:
                    _card.answering[origin] = count
                else:
                    _card.answering.pop(origin, None)
    return leave


def attend(client) -> None:
    """Make *client* wait for the card before a request that a model on this computer answers,
    and count the request until its answer is read to the end. Everything else passes unchanged."""
    send = client.send

    async def attended(request, *, stream: bool = False, **options):
        if not (origin := _asks_a_model_here(request)):
            return await send(request, stream=stream, **options)
        await _wait_for_turn(origin)
        leave = _answered(origin)
        try:
            response = await send(request, stream=stream, **options)
        except BaseException:
            leave()
            raise
        if not stream:
            leave()
            return response
        close = response.aclose

        async def aclose() -> None:
            try:
                await close()
            finally:
                leave()

        response.aclose = aclose
        return response

    client.send = attended


# ── what is loaded ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Loaded:
    """One loaded language model, with what it takes to load it as it was."""

    server: str                 # "lm-studio" | "ollama"
    model: str                  # the name the server lists it under
    key: str = ""               # LM Studio: the model behind a name of its own
    context: int = 0            # tokens; 0 when the server does not say
    expires: str = ""           # Ollama: when it would have gone by itself


async def loaded_now() -> tuple[list[Loaded], set[str], list[str]]:
    """``(models, servers that answered, why a server cannot take part)``, read now."""
    from .local_model_inventory import hub_server_facts, hub_server_urls

    urls = hub_server_urls()
    raw = await hub_server_facts(force_refresh=True)
    models, servers, why = [], set(), []
    for server, label in local_keys.LABELS.items():
        facts = raw.get(server) or {}
        if not local_fitness.on_this_computer(urls[server]) or not (facts.get("catalog_ok") or facts.get("residency_ok")):
            continue                                    # another computer's memory, or not running
        if not facts.get("residency_ok"):
            why.append(f"{label} does not say which models are loaded")
            continue
        servers.add(server)
        details, stay = facts.get("details") or {}, (*(facts.get("cloud_ids") or ()), *(facts.get("embedding_ids") or ()))
        for model in sorted(facts.get("resident_ids") or ()):
            if model not in stay and _NAME.fullmatch(model):
                models.append(Loaded(server, model, (facts.get("loaded_from") or {}).get(model, model),
                                     (details.get(model) or {}).get("context_tokens") or 0,
                                     (facts.get("expires") or {}).get(model, "")))
    return models, servers, why


def _keep_alive(expires: str) -> int:
    """Seconds an Ollama model may stay once it is loaded again: what it had left, -1 for always."""
    try:
        when = datetime.fromisoformat(expires)
        left = (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp() - time.time()
    except (ValueError, OverflowError):
        return -1
    return -1 if left > 86_400 * 365 else max(60, int(left))


# ── the handoff ──────────────────────────────────────────────────────────────────

def record_path() -> Path:
    from ..paths import data_path

    return data_path("media", "gpu_handoff.json")


#: Reloads that go on after the picture's task was cancelled; a task nobody holds can vanish.
_going_on: set[asyncio.Task] = set()


class GpuHandoff:
    """``async with GpuHandoff(...)`` around one picture. ``receipt`` says what happened.

    *program* is the image program, or None when it cannot be told anything: ``answers()``,
    ``release()`` and ``settled(seconds)``, see ``media_backends.comfyui``."""

    def __init__(self, router, controllers: dict[str, Any], *, program=None, job: str = ""):
        self._router = router
        self._controllers = controllers
        self._program = program
        self._job = job
        self._has_card = False
        self._gone: list[Loaded] = []
        self._telling: asyncio.Task | None = None
        self._giving_back: asyncio.Task | None = None
        self._started = 0.0
        self.receipt: dict[str, Any] = {}

    async def __aenter__(self) -> GpuHandoff:
        self._started = time.monotonic()
        _models, servers, why = await loaded_now()
        if not servers:
            self.receipt = {"state": "not_coordinated", "why": "; ".join(why)} if why else {}
            return self
        await self._take_the_card()
        try:
            await self._unload(why)
        except BaseException as exc:
            await self._finish(wait=not isinstance(exc, asyncio.CancelledError))
            raise
        return self

    async def __aexit__(self, _kind, exc, _trace) -> bool:
        if self._has_card:
            await self._finish(wait=not isinstance(exc, asyncio.CancelledError))
        return False

    async def _take_the_card(self) -> None:
        from .local_model_inventory import hub_server_urls

        origins = frozenset(local_keys.origin_of(url) for url in hub_server_urls().values())
        until = time.monotonic() + BUSY_SECONDS
        while True:
            with _card.lock:
                if (_card.picture is None and not _card.waiting
                        and not any(_card.answering.get(origin) for origin in origins)):
                    _card.picture, _card.origins, self._has_card = self, origins, True
                    return
                if _card.picture is not None:                # another picture ends by itself; its time is not counted
                    until = time.monotonic() + BUSY_SECONDS
            if time.monotonic() >= until:
                raise NotHandedOver("gpu_busy")
            await asyncio.sleep(_STEP)

    async def _until_loaded(self) -> None:
        """A load that somebody asked for before the picture had the card goes on; let it end, so
        that its model is seen and unloaded too. A new one is refused meanwhile (:func:`busy_reason`)."""
        try:
            async with asyncio.timeout(BUSY_SECONDS):
                for controller in self._controllers.values():
                    if (capacity := getattr(controller, "capacity", None)) is not None:
                        async with capacity.lock:
                            pass
        except TimeoutError:
            raise NotHandedOver("gpu_busy") from None

    async def _unload(self, why: list[str]) -> None:
        await self._until_loaded()
        models, _servers, _why = await loaded_now()          # again: an answer may have loaded one meanwhile
        if models and self._program is not None:
            await self._program.answers()                    # before a model goes for nothing
        self.receipt = {"state": "restored", "unloaded": [], "restored": [], "not_restored": [], "why": "; ".join(why)}
        in_use = getattr(self._router, "active_model", None)
        models.sort(key=lambda row: row.model != in_use)     # the model that chats use comes back first
        if models:
            await asyncio.to_thread(self._write, models)
        for row in models:
            self._gone.append(row)                           # it may be going whatever is answered: put back what is not there
            # A task of its own: the server goes on with the unload when the picture is cancelled.
            self._telling = asyncio.create_task(self._tell("unload", row))
            told = await asyncio.shield(self._telling)
            if told.get("status") == "ok":
                self.receipt["unloaded"].append(row.model)
            elif told.get("status") in ("disabled", "blocked") or told.get("program_missing"):
                del self._gone[-1]
                note = f"{row.model} stayed loaded: {str(told.get('reason') or 'its server cannot be controlled')[:200]}"
                self.receipt["why"] = "; ".join(filter(None, (self.receipt["why"], note)))
            else:
                logger.warning("the picture was not started: %s did not unload (%s)", row.model, told.get("reason"))
                raise NotHandedOver("gpu_unload_failed")
        if models and not self._gone:                        # nothing to give back, so nobody has to wait
            self.receipt["state"] = "not_coordinated"
            await asyncio.to_thread(record_path().unlink, missing_ok=True)
            self._leave_the_card()

    def _leave_the_card(self) -> None:
        self._has_card = False
        with _card.lock:
            if _card.picture is self:
                _card.picture = None

    async def _tell(self, action: str, row: Loaded) -> dict:
        """One load or unload, as the hub's own controller of that server does it. The model that
        chats use stays the chosen one: a server without it would have the router choose another."""
        controller, in_use = self._controllers[row.server], getattr(self._router, "active_model", None)
        options: dict[str, Any] = {}
        name = row.model
        if row.server == "ollama":
            options["refresh"] = False                       # looking again closes the client of a running answer
            if action == "load":
                options.update(context=row.context, again=True, keep_alive=_keep_alive(row.expires))
        elif action == "load":
            name = row.key or row.model
            options.update(context=row.context, again=True, identifier="" if name == row.model else row.model)
        token = _own_change.set(True)
        try:
            return await getattr(controller, f"{action}_model")(name, agent="jarvis", **options)
        except Exception as exc:  # noqa: BLE001 — the answer is "it did not work", with why
            logger.warning("a model could not be told to %s for a picture", action, exc_info=True)
            return {"status": "failed", "reason": type(exc).__name__}
        finally:
            _own_change.reset(token)
            if in_use and self._router.active_model != in_use:
                self._router.set_active_model(in_use)

    # ── back ──────────────────────────────────────────────────────────────────────

    async def _finish(self, *, wait: bool = True) -> None:
        """Give everything back. It is not cut short with the task it runs for: a picture that
        was cancelled still leaves the chat model loaded, and its cancellation is not held up."""
        task = self._giving_back = asyncio.create_task(self._give_back())
        _going_on.add(task)
        task.add_done_callback(_going_on.discard)
        if wait:
            await asyncio.shield(task)

    async def given_back(self) -> None:
        """Wait for what a cancelled picture gives back meanwhile (:meth:`_finish`)."""
        if self._giving_back is not None:
            await asyncio.shield(self._giving_back)

    async def _give_back(self) -> None:
        try:
            if self._telling is not None:
                await asyncio.wait([self._telling])
            if self._program is not None:
                await self._program.settled(DRAIN_SECONDS)
                await self._program.release()
            if self._gone:
                await self._reload()
            await asyncio.to_thread(record_path().unlink, missing_ok=True)
        except Exception:  # noqa: BLE001 — the picture's own outcome stands; the receipt says what is missing
            logger.warning("the models a picture unloaded could not all be loaded again", exc_info=True)
            self.receipt["state"] = "not_restored"
        finally:
            self.receipt["ms"] = int((time.monotonic() - self._started) * 1000)
            self._leave_the_card()

    async def _reload(self) -> None:
        why: dict[Loaded, str] = {}
        until = time.monotonic() + ROOM_SECONDS
        for row in self._gone:
            while True:
                told = await self._tell("load", row)
                # The image program lets go of its memory a moment after it was told to.
                if told.get("status") != "no_room" or time.monotonic() >= until:
                    break
                await asyncio.sleep(_STEP * 5)
            if told.get("status") != "ok":
                why[row] = str(told.get("reason") or "the server did not confirm it")[:300]
        listed, servers, _why = await loaded_now()
        there = {(row.server, row.model) for row in listed}
        for row in self._gone:
            back = (row.server, row.model) in there if row.server in servers else row not in why
            if back:
                self.receipt["restored"].append(row.model)
            else:
                self.receipt["not_restored"].append({"model": row.model, "reason": why.get(row, "the server does not list it")})
        self.receipt["state"] = "not_restored" if self.receipt["not_restored"] else "restored"
        lost = getattr(getattr(self._router, "model_manager", None), "lost", None)
        if callable(lost):
            lost([row["model"] for row in self.receipt["not_restored"]])
        if self.receipt["not_restored"]:
            logger.warning("not loaded again after a picture: %s", self.receipt["not_restored"])

    def _write(self, models: list[Loaded]) -> None:
        from ..persistence import atomic_write_json

        atomic_write_json(record_path(), {
            "version": 1, "job": self._job, "at": time.time(),
            "program": getattr(self._program, "address", ""), "models": [asdict(row) for row in models]})


def _controllers(orch) -> tuple[Any, dict[str, Any]] | None:
    router = getattr(orch, "llm_router", None)
    controllers = {"lm-studio": getattr(orch, "lmstudio", None), "ollama": getattr(orch, "ollama", None)}
    return None if router is None or None in controllers.values() else (router, controllers)


def for_picture(orch, *, program=None, job: str = "") -> GpuHandoff | None:
    """The handoff for one picture, or None when the owner switched it off or this hub has no
    local model servers."""
    from .. import settings_db

    found = _controllers(orch)
    if found is None or settings_db.get_value("llm", SETTING, True) is False:
        return None
    return GpuHandoff(*found, program=program, job=job)


async def finish_interrupted(orch) -> dict | None:
    """At start: load again what a picture unloaded before the hub was stopped in the middle.
    One attempt, and the record goes, whatever came of it. Only when a model answers all the time
    (:data:`BUSY_SECONDS`) is it left for the next start."""
    path = record_path()
    if not path.exists() or (found := _controllers(orch)) is None:
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        rows = [Loaded(**row) for row in saved["models"]]
        if (saved["version"] != 1 or time.time() - saved["at"] > _OLDEST_RECORD
                or any(row.server not in local_keys.LABELS or not all(map(_NAME.fullmatch, (row.model, row.key)))
                       or type(row.context) is not int for row in rows)):
            raise ValueError("record")
        program = _program_at(saved.get("program") or "")
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("the record of an unfinished picture could not be used; no model was loaded for it")
        path.unlink(missing_ok=True)
        return None
    handoff = GpuHandoff(*found, program=program, job=str(saved.get("job") or ""))
    handoff._started = time.monotonic()
    listed, servers, _why = await loaded_now()
    there = {(row.server, row.model) for row in listed}
    handoff._gone = [row for row in rows if row.server in servers and (row.server, row.model) not in there]
    handoff.receipt = {"state": "restored", "unloaded": [row.model for row in handoff._gone], "restored": [],
                       "not_restored": [], "why": "the hub was stopped while a picture was being made"}
    if not handoff._gone:
        path.unlink(missing_ok=True)
        return handoff.receipt
    await handoff._take_the_card()
    await handoff._finish()
    logger.info("loaded again after an unfinished picture: %s", ", ".join(handoff.receipt["restored"]) or "nothing")
    return handoff.receipt


def _program_at(address: str):
    if not address:
        return None
    from ..media_backends.comfyui import ComfyUIBackend, ComfyUIConfig
    from ..media_backends.registry import local_endpoint
    from ..paths import data_path

    return ComfyUIBackend(ComfyUIConfig(local_endpoint(address), "unused.safetensors", data_path("media", "generated")),
                          unfinished=True)


# ── in words ─────────────────────────────────────────────────────────────────────

_REFUSED = {
    "gpu_busy": "Not started: a local model was still answering or being loaded after two minutes. Propose the picture again.",
    "gpu_unload_failed": "Not started: the chat model did not unload, so the picture had no room. Unload it yourself, "
                         "or switch off “Unload the chat model for a picture” in the settings, and propose it again.",
    "image_program_unavailable": "Not started: the image program does not answer. Start it and propose the picture again.",
}
#: The reasons after which certainly nothing was sent to the image program.
NOT_STARTED = frozenset(_REFUSED)


def words(reason: str, receipt: Any) -> str:
    """One or two sentences for the owner from a task's stored result, or ""."""
    said = [_REFUSED[reason]] if reason in _REFUSED else []
    if isinstance(receipt, dict):
        def names(key: str) -> str:
            rows = [row.get("model") if isinstance(row, dict) else row for row in receipt.get(key) or ()]
            return ", ".join(row for row in rows if isinstance(row, str) and _NAME.fullmatch(row))

        if gone := names("not_restored"):
            said.append(f"Not loaded again: {gone}. The server loads it with the next message, or load it under Models.")
        elif back := names("restored"):
            said.append(f"Unloaded for this and loaded again: {back}.")
        if receipt.get("state") == "not_coordinated":
            said.append("The chat model kept its memory: " + str(receipt.get("why") or "its server cannot be controlled")[:400] + ".")
    return " ".join(said)


__all__ = ["GpuHandoff", "Loaded", "NOT_STARTED", "NotHandedOver", "attend", "busy_reason", "finish_interrupted",
           "for_picture", "loaded_now", "record_path", "until_free", "words"]
