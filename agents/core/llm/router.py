"""
router.py — Auto-detect which LLM backend is available.
Tries LM Studio first (GPU), falls back to Ollama (CPU).
"""

import asyncio
import logging
import ssl
import time
from typing import Optional

import httpx

from agents.core.outbound import client_options

from . import local_keys
from .base import LLMBackend, OllamaBackend
from .moe_routing import is_reasoning_model
from .reasoning_effort import declare_lmstudio_options

logger = logging.getLogger("jarvis.llm.router")

#: For a probe of a plain-http address, which never starts TLS. Loading the certificate store
#: costs tens of milliseconds per client and three probes run on every start. It trusts nobody,
#: so a TLS connection made with it by mistake fails; it never goes unverified.
_TRUSTS_NOBODY = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

#: How long a message waits for each model server when none was known to run.
LOOK_SECONDS = 2.0


class LLMRouter:
    """Auto-detect and route to the best available LLM backend."""

    def __init__(self):
        self._backend: LLMBackend = None
        self._backend_name: str = "none"
        # Name of the model actually loaded in the live backend (auto-detected in
        # detect()). None until detected / when no backend is up.
        self._detected_model: Optional[str] = None
        # O26-P0.5 (F5): every model id the live backend reported as servable,
        # refreshed by the same fetches that detect the active model. Routing
        # decisions that name a SPECIFIC model (the deep slot) consult this so
        # a one-model box is never routed to a model that isn't there.
        self._served_models: set = set()
        # Whether that list was read (an empty one then means: no model) since detect().
        self._served_models_known = False
        # The model put in use since detect(), checked against the live inventory by whoever
        # did so: it can be newer than the list above.
        self._activated_model: Optional[str] = None
        # /admin → llm.backend_type / llm.lm_studio_url / llm.ollama_url. Resolved
        # from settings before detect() (subclasses set these); defaults preserve
        # the original hardcoded behavior.
        self.backend_type: str = "auto"           # auto | lm-studio | ollama
        self.lm_studio_url: str = "http://localhost:1234"
        self.ollama_url: str = "http://localhost:11434"
        # H382: the addresses whose server answered the last probe by asking for a (valid) key.
        self.key_refused: set[str] = set()
        # When the availability flags below were last actually MEASURED. `detect()`
        # runs at boot and on an admin reconnect — never on a timer — so everything
        # it sets goes stale silently. Readiness/status surfaces report this age so
        # a stale measurement is labelled stale instead of read as a live check
        # (`/readyz` used to publish the configured backend NAME inside a dict called
        # `checks`, which a monitor reads as "the LLM check passed").
        # Wall clock for display, monotonic for the age — a clock adjustment must
        # not make a measurement look fresher than it is.
        self._probed_at: Optional[float] = None
        self._probed_at_monotonic: Optional[float] = None

    def _mark_probed(self) -> None:
        """Stamp the availability flags as measured *now*."""
        self._probed_at = time.time()
        self._probed_at_monotonic = time.monotonic()

    def probe_age_seconds(self) -> Optional[float]:
        """Seconds since the availability flags were measured, or None if never."""
        if self._probed_at_monotonic is None:
            return None
        return max(0.0, time.monotonic() - self._probed_at_monotonic)

    async def detect(self):
        """Try LM Studio (GPU) first, fall back to Ollama.

        On success, also capture the model actually loaded in the backend so the
        system uses the real loaded model rather than a hard-coded name.

        Honors `backend_type` (/admin): "lm-studio"/"ollama" pin a single backend;
        "auto" (default) probes LM Studio then Ollama. URLs come from `lm_studio_url`
        / `ollama_url`."""
        from .backend_factory import construct_backend

        await self._replace_backend(self._backend)      # BUG-7: the prior backend's pool is not leaked
        self._backend = None
        self._detected_model = None
        self._served_models.clear()
        self._served_models_known = False
        self._activated_model = None
        lm_url = (self.lm_studio_url or "http://localhost:1234").rstrip("/")
        ol_url = (self.ollama_url or "http://localhost:11434").rstrip("/")
        bt = self.backend_type or "auto"
        if bt in ("auto", "lm-studio") and await self._check(f"{lm_url}/v1/models"):
            self._backend = construct_backend("lm-studio", base_url=lm_url)
            self._backend_name = "lm-studio"
            self._detected_model = await self._fetch_loaded_model(
                f"{lm_url}/v1/models", "lmstudio")
            logger.info("LLM backend online: lm-studio (%s), loaded model=%s",
                        lm_url, self._detected_model or "unknown")
            self._mark_probed()
            return
        if bt in ("auto", "ollama") and await self._check(f"{ol_url}/api/tags"):
            self._backend = construct_backend("ollama", base_url=ol_url)
            self._backend_name = "ollama"
            self._detected_model = await self._fetch_loaded_model(
                f"{ol_url}/api/tags", "ollama")
            logger.info("LLM backend online: ollama (%s), loaded model=%s",
                        ol_url, self._detected_model or "unknown")
            self._mark_probed()
            return
        self._backend_name = "none"
        self._mark_probed()
        logger.warning("No LLM backend detected (backend_type=%s) — start LM Studio (%s) or Ollama (%s)",
                       bt, lm_url, ol_url)

    async def refresh_availability(self) -> bool:
        """Re-probe the local backends; re-detect only if the picture changed.

        `detect()` runs once, at orchestrator startup. Anything that comes up
        afterwards stayed invisible for the life of the process — observed in a
        real session as Ollama being down at boot and answering on :11434 from
        11:38, with Howard still falling back for the remaining two hours because
        nothing ever looked again.

        Cheap on the common path: two GETs on a 3s budget, and one that reads the
        server's model list again (a model can come or go while it stays up). A
        full `detect()` (which builds the backend's connection pool anew, so it is
        not free) only happens when a backend actually appeared or disappeared.

        Returns True when a re-detect was performed.
        """
        lm_url = (self.lm_studio_url or "http://localhost:1234").rstrip("/")
        ol_url = (self.ollama_url or "http://localhost:11434").rstrip("/")

        lm_up = await self._check(f"{lm_url}/v1/models")
        ol_up = await self._check(f"{ol_url}/api/tags")

        if not self._availability_changed(lm_up, ol_up):
            # The model in use stays the one in use; a read that fails leaves the last list.
            before, put_in_use = self._served_models, self._activated_model
            if self._backend_name == "lm-studio":
                await self._fetch_loaded_model(f"{lm_url}/v1/models", "lmstudio")
            elif self._backend_name == "ollama":
                await self._fetch_loaded_model(f"{ol_url}/api/tags", "ollama")
            if self._served_models is not before and self._activated_model == put_in_use:
                self._activated_model = None        # the new list is the newer evidence
            return False

        logger.info(
            "Local LLM availability changed (lm-studio=%s, ollama=%s) — re-detecting",
            lm_up, ol_up,
        )
        await self.detect()
        return True

    async def look_again(self) -> bool:
        """For a message that no model can take: ask once, briefly, whether a model server runs by now.

        The scheduled pass comes every five minutes, and "start LM Studio, then try again" is an
        advice for the next one. Messages that arrive together share one look. True when the router
        works with another server, or another model, than before."""
        look = getattr(self, "_look", None)
        if look is None or look.done():
            look = self._look = asyncio.create_task(self._look_once())
        return await asyncio.shield(look)

    async def _look_once(self) -> bool:
        async def answers(url: str) -> bool:
            try:
                return await asyncio.wait_for(self._check(url), LOOK_SECONDS)
            except TimeoutError:
                return False

        lm_url = (self.lm_studio_url or "http://localhost:1234").rstrip("/")
        ol_url = (self.ollama_url or "http://localhost:11434").rstrip("/")
        if not any(await asyncio.gather(answers(f"{lm_url}/v1/models"), answers(f"{ol_url}/api/tags"))):
            return False
        if await self.refresh_availability():
            return True
        if self._backend is not None and self._detected_model is None and self._served_models:
            await self.detect()              # the server ran before, and has its first model now
            return True
        return False

    def _availability_changed(self, lm_up: bool, ol_up: bool) -> bool:
        """Whether the observed backends disagree with what detect() settled on.

        Mirrors `detect()`'s own preference order so the two cannot drift: with
        `backend_type` on "auto", LM Studio wins, then Ollama, then nothing.
        """
        bt = self.backend_type or "auto"
        if bt in ("auto", "lm-studio") and lm_up:
            expected = "lm-studio"
        elif bt in ("auto", "ollama") and ol_up:
            expected = "ollama"
        else:
            expected = "none"
        return expected != (self._backend_name or "none")

    async def _check(self, url: str) -> bool:
        origin = local_keys.origin_of(url)
        try:
            plain = url.lower().startswith("http://")
            async with httpx.AsyncClient(timeout=3.0, event_hooks={"request": [local_keys.authorize]}, **client_options(
                    verify=_TRUSTS_NOBODY if plain else None, base_url=url)) as c:
                resp = await c.get(url)
            if resp.status_code in (401, 403):
                if origin not in self.key_refused:
                    logger.warning("the model server at %s answers, but %s", origin,
                                   "it does not accept the key it was given" if local_keys.key_for(url)
                                   else "it asks for a key and has none (Integrations, or nerva config set)")
                self.key_refused.add(origin)
            else:
                self.key_refused.discard(origin)
            return resp.status_code == 200
        except Exception:
            self.key_refused.discard(origin)
            return False

    @staticmethod
    async def _read_reasoning_options(client: httpx.AsyncClient, base_url: str) -> None:
        """H415 — which reasoning levels each LM Studio model takes. An older server has no such
        list: then nothing is known, and no effort is sent. Never raises."""
        try:
            response = await client.get(f"{base_url}/api/v1/models")
            if response.status_code == 200:
                declare_lmstudio_options(base_url, response.json().get("models"))
        except Exception:  # noqa: BLE001 - the model list above is what matters
            logger.debug("LM Studio reasoning options not read", exc_info=True)

    async def _fetch_loaded_model(self, url: str, kind: str) -> Optional[str]:
        """Return the first model id loaded in the live backend, or None.

        LM Studio: GET /v1/models -> {"data": [{"id": ...}]}
        Ollama:    GET /api/tags  -> {"models": [{"name": ...}]}
        """
        backend = self._backend
        try:
            async with httpx.AsyncClient(timeout=3.0, event_hooks={"request": [local_keys.authorize]},
                                         **client_options(base_url=url)) as c:
                resp = await c.get(url)
                if resp.status_code != 200:
                    return None
                data = resp.json()
                if kind == "lmstudio":
                    items = data.get("data") or []
                    self._served_models = {
                        i.get("id") for i in items if i.get("id")}  # O26-P0.5
                    self._served_models_known = True
                    await self._read_reasoning_options(c, url.removesuffix("/v1/models"))
                    return items[0].get("id") if items else None
                items = data.get("models") or []
                if isinstance(backend, OllamaBackend):
                    # Keep alias metadata on the backend that requested this catalog.
                    backend.reasoning_models = {
                        item["name"] for item in items
                        if isinstance(item.get("name"), str)
                        and isinstance(item.get("details"), dict)
                        and is_reasoning_model(item["details"].get("family"))
                    }
                self._served_models = {
                    i.get("name") for i in items if i.get("name")}  # O26-P0.5
                self._served_models_known = True
                return items[0].get("name") if items else None
        except Exception:
            return None

    @property
    def backend(self) -> LLMBackend:
        if self._backend is None:
            raise RuntimeError("No LLM backend available. Start LM Studio or Ollama.")
        return self._backend

    @property
    def local_backend(self) -> LLMBackend:
        """The detected LOCAL backend only — fail-closed, never a cloud fallback.

        Unlike ``backend`` (which HybridRouter overrides to prefer cloud when
        keys are configured), this accessor is the strict-local contract used by
        privacy-sensitive paths (e.g. the H20 background review, which embeds
        raw conversation content): no local backend ⇒ RuntimeError ⇒ the caller
        skips, nothing egresses."""
        if self._backend is None:
            raise RuntimeError("No local LLM backend available (strict-local path).")
        return self._backend

    @property
    def local_backend_name(self) -> str:
        """The detected local backend's own name (``lm-studio`` / ``ollama``), ``none``
        without one — never a composite: ``HybridRouter.name`` joins every available
        backend with ``+``, so a check for a local server reads this (H277)."""
        return self._backend_name if self._backend is not None else "none"

    @property
    def name(self) -> str:
        return self._backend_name

    @property
    def active_model(self) -> Optional[str]:
        """Name of the local model currently selected as active, if any."""
        return self._detected_model

    def set_active_model(self, model: str) -> None:
        """Override the active local model name on the live router.

        Subclasses that track a separate `_local_model` should override this to
        keep their routing state in sync."""
        self._detected_model = model
        self._activated_model = model

    async def refresh_active_model(self) -> Optional[str]:
        """Re-fetch the model currently loaded in the live backend and adopt it.

        Called after a model is loaded/unloaded (e.g. via LMStudioController) so
        routing and the runtime state agents report reflect the real loaded
        model immediately, without a restart. No-op if no backend is up."""
        if self._backend is None:
            return None
        if self._backend_name == "lm-studio":
            lm_url = (self.lm_studio_url or "http://localhost:1234").rstrip("/")
            model = await self._fetch_loaded_model(f"{lm_url}/v1/models", "lmstudio")
        elif self._backend_name == "ollama":
            ol_url = (self.ollama_url or "http://localhost:11434").rstrip("/")
            model = await self._fetch_loaded_model(f"{ol_url}/api/tags", "ollama")
        else:
            model = None
        if model:
            self.set_active_model(model)
            logger.info("Active model refreshed: %s", model)
        return model

    async def warm_up(self) -> bool:
        """Preload the detected local model so the first turn skips cold-load.

        Sends a minimal generation (and, on Ollama, pins the model resident) to
        the live local backend for the model auto-detected in detect(). Cloud
        backends need no warming. Best-effort: returns False (never raises) when
        no local backend/model is up, so it is safe to fire-and-forget at
        startup."""
        if self._backend is None or not self._detected_model:
            return False
        try:
            ok = await self._backend.warm_up(self._detected_model)
            if ok:
                logger.info("Warmed up local model: %s", self._detected_model)
            else:
                logger.debug("Warm-up of %s did not complete", self._detected_model)
            return ok
        except Exception:
            return False

    async def aclose(self) -> None:
        """Close the active backend's HTTP client pool (BUG-7), and those of the replaced ones."""
        from .auxiliary_routes import close_retired

        await self._close_backend(self._backend)
        self._backend = None
        await close_retired(self)

    async def _replace_backend(self, backend) -> None:
        """Take *backend* out of use: a reply that is being written over it goes on to its end, and its
        connections are closed once they were idle for a while (``auxiliary_routes.retire``)."""
        from .auxiliary_routes import retire
        from .data_handling import note_replaced

        if backend is not None:
            note_replaced(self, backend)
        if backend is not None and not retire(self, backend):
            await self._close_backend(backend)

    @staticmethod
    async def _close_backend(backend) -> None:
        if backend is None:
            return
        closer = getattr(backend, "aclose", None) or getattr(backend, "close", None)
        if closer:
            try:
                await closer()
            except Exception:
                # Best-effort close — the backend is being discarded anyway.
                logger.debug("a model client did not close cleanly", exc_info=True)
