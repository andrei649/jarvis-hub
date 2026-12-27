"""clip_tool.py — ``text_to_speech``: the model makes a sound clip and hands it to the owner (H524).

``speak`` says something in a room now. This makes a file: the text is spoken with the chosen voice, kept with
the other generated media (``<data>/media/generated``, kind ``audio`` in the media catalog) and returned as a
``MEDIA:`` line. In the reply that line becomes a voice note on Telegram and a player in the console.

* **Who.** The owner's turns, and the hub's own work (a scheduled question). A guest is never offered it.
* **On this computer it runs at once.** Piper, Kokoro, an XTTS or a speech server on this computer: nothing
  leaves, and the only effect is a file in the hub's own folder.
* **Anywhere else the owner is asked first.** A voice of Edge, ElevenLabs, Fish Audio, a server elsewhere or a
  TTS command (the hub cannot see where that sends the text) files a card that holds the exact text, the voice
  and where the text goes. The approved run speaks with that voice, sends the text to nobody else and is
  refused when the voice would now go somewhere else. Nobody is asked while no owner is in the turn, for one of
  the agents that stay local, or while ``voice.local_only`` or the strict-local switch is on.
* **Whose voice.** ``TTSEngine`` asks for the consent of H525 on this way too. Without it a stock voice of this
  computer speaks and the answer says so.
* **How much.** The text has the limit of a spoken reply and is refused past it, never cut. The newest
  :data:`MAX_CLIPS` clips and :data:`MAX_BYTES` stay; the oldest go first.

A clip made after an approval is told in the conversation that asked (:class:`Clips`, sent by
``session_background``), since the turn that asked is over by then. That holds over a restart too.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from agents.core.channels.spoken_reply import MAX_AUDIO_BYTES, MAX_SPOKEN_CHARS, clip_engine
from agents.core.persistence import JsonStore
from agents.core.tool_rpc import ToolRPCValidationError
from agents.core.voice import openai_speech, voice_capability
from agents.core.voice.voice_capability import AUTO, on_this_machine

logger = logging.getLogger("jarvis.voice.clip_tool")

TOOL = "text_to_speech"
KIND = f"toolrpc.{TOOL}"
#: The languages ``TTSEngine.VOICE_MAP`` has a voice for (a test pins it, as for ``speak``).
LANGS = ("en", "en-us", "ro")
MAX_VOICE_CHARS = 120
MAX_CLIPS = 500
MAX_BYTES = 512 * 1024 * 1024
#: The longest one clip may take, whatever engine speaks it.
CLIP_SECONDS = 180.0
RISK_TIER = 2
FOLDER = "media/generated"
#: The payload field that names, on the card, where the text goes. The approved run checks it.
SENT_TO = "text_is_sent_to"

_MIME = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac"}
#: The engine a clip's file name gives (``response_<engine>_…``) → its row in ``voice_capability.BACKENDS``.
_ENGINES = {"eleven": "elevenlabs"}
_VOICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()+/,:-]*")

SAYS = {
    "invalid_text": "text must be a string",
    "text_too_long": f"at most {MAX_SPOKEN_CHARS} characters make one clip; ask for a shorter one, or for several",
    "nothing_to_say": "nothing is left to say once code, links and emoji are taken out",
    "invalid_voice": "a voice is a name such as auto, kokoro:af_heart, piper:en_US-amy-low or openai",
    "unsupported_lang": "lang is one of " + ", ".join(LANGS),
    "unexpected_argument": "text_to_speech takes text, voice and lang",
}

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "maxLength": MAX_SPOKEN_CHARS,
                 "description": "What the clip says: plain prose. Code, links and emoji are not read out."},
        "voice": {"type": "string", "maxLength": MAX_VOICE_CHARS,
                  "description": "Leave out for the owner's voice. Else auto (the first voice of this computer), "
                                 "piper:<model>, kokoro:<voice>, openai:<voice> (the owner's speech server) or "
                                 "an Edge voice such as ro-RO-EmilNeural."},
        "lang": {"type": "string", "enum": list(LANGS), "description": "The language of the text."},
    },
    "required": ["text"],
    "additionalProperties": False,
}
DESCRIPTION = (
    "Make a sound clip of a text: a voice note or an audio file for the owner. The answer's media line, alone on a "
    "line of your reply, sends it. A voice of this computer speaks at once; with a cloud voice the owner is asked "
    "first, and the clip follows after the approval.")


def _refuse(reason: str, detail: str, **more: Any) -> dict[str, Any]:
    return {"ok": False, "reason": reason, "detail": detail, **more}


def _invalid(reason: str) -> ToolRPCValidationError:
    return ToolRPCValidationError(reason, detail=SAYS[reason])


def _language(text: str, voice: str | None, lang: str | None) -> tuple[str | None, str | None]:
    """``(the language to ask for, the voice that is a hint of it)``. A text with Romanian words is Romanian also
    when the model did not say so: without a word the first voice of this computer would read it as English."""
    from agents.core.settings_db import get_value

    from .kokoro_local import speaks
    from .speech_text import voice_lang

    hint = voice or str(get_value("voice", "tts_voice", AUTO) or "")
    named = voice_lang(hint)
    if lang is None and (named is None or (voice is None and named != "ro")) and not speaks(text, "en"):
        lang = "ro"
    return lang, hint


def preflight(args: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments as they will be spoken: what the card shows is what the engine gets."""
    from .speech_text import for_speech, speech_lang

    if set(args) - {"text", "voice", "lang"}:
        raise _invalid("unexpected_argument")
    text, voice, lang = args.get("text"), args.get("voice"), args.get("lang")
    if not isinstance(text, str):
        raise _invalid("invalid_text")
    if len(text) > MAX_SPOKEN_CHARS:
        raise _invalid("text_too_long")
    if lang is not None and lang not in LANGS:
        raise _invalid("unsupported_lang")
    if voice is not None and (not isinstance(voice, str) or len(voice) > MAX_VOICE_CHARS
                              or not _VOICE.fullmatch(voice.strip())):
        raise _invalid("invalid_voice")
    voice = voice.strip() if voice is not None else None
    lang, hint = _language(text, voice, lang)
    said, spoken_in = text, speech_lang(lang, hint)
    for _ in range(20):                     # until nothing changes any more: the engine reads it once again
        before, said = said, for_speech(said, lang=spoken_in)
        if said == before:
            break
    clean: dict[str, Any] = {"text": said}
    if not clean["text"]:
        raise _invalid("nothing_to_say")
    if len(clean["text"]) > MAX_SPOKEN_CHARS:       # a symbol said as a word is longer
        raise _invalid("text_too_long")
    if voice is not None:
        clean["voice"] = voice
    if lang is not None:
        clean["lang"] = lang
    return clean


def sent_to(backend: str | None) -> str:
    """Who gets the text of a voice of *backend*, in the words of the card."""
    if backend == "openai":
        return openai_speech.label(openai_speech.server())
    if backend == "xtts":
        from urllib.parse import urlsplit

        return f"your XTTS server at {urlsplit(voice_capability.xtts_url()).hostname or 'an unknown address'}"
    return {"edge": "Microsoft Edge voices (cloud)", "elevenlabs": "ElevenLabs (cloud)", "fish": "Fish Audio (cloud)",
            "command": "your TTS command (the hub cannot see where it sends the text)",
            "provider": "your TTS command (the hub cannot see where it sends the text)"}.get(backend or "", "")


def _set_up(backend: str | None, voice: str) -> bool:
    """Whether a voice that leaves this computer can answer at all, so no card is filed that can only fail."""
    from agents.core.env_config import env_str

    from . import local_providers, tts

    if backend == "edge":
        return bool(tts.HAS_EDGE)
    if backend in ("command", "provider"):
        named = voice.partition(":")[2].strip() if backend == "provider" else None
        return bool(local_providers.command_ready("tts", verify_content=False, provider_id=named).ok)
    if backend == "openai":
        return openai_speech.available()
    if backend == "xtts":
        return True
    return bool(env_str({"elevenlabs": "ELEVENLABS_API_KEY", "fish": "FISH_AUDIO_API_KEY"}.get(backend or "", "")))


# ── the kept clips ───────────────────────────────────────────────────────────────────


def _folder() -> Path:
    from agents.core.paths import data_root

    folder = Path(data_root()).resolve() / "media" / "generated"
    folder.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise OSError("the folder of the generated media is a link")
    return folder


def keep(data: bytes, suffix: str, text: str, *, backend: str, cloud: bool) -> dict[str, Any]:
    """Write one clip and its catalog row; ``{id, name, mime, seconds}``. Blocking."""
    from agents.core.channels.audio_container import duration_seconds
    from agents.core.media_catalog import MediaCatalog

    folder = _folder()
    ident = "md-" + uuid.uuid4().hex[:12]
    path = folder / f"{ident}{suffix}"
    digest = hashlib.sha256(data).hexdigest()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        catalog = MediaCatalog(folder.parent / "catalog.json")
        catalog.add(kind="audio", prompt=text, path=str(path), now=time.time(), backend=backend, cloud=cloud,
                    record_id=ident, sha256=digest, meta={"tool": TOOL, "bytes": len(data)})
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    try:
        _make_room(catalog, folder)
    except (OSError, ValueError):
        logger.warning("the oldest sound clips could not be removed", exc_info=True)
    seconds = duration_seconds(data)
    return {"id": ident, "name": path.name, "mime": _MIME[suffix], "bytes": len(data),
            "seconds": round(seconds, 1) if seconds is not None else None}


def _make_room(catalog: Any, folder: Path) -> None:
    """Remove the oldest clips of this tool past the limits; no other media and no other file."""
    mine = [row for row in catalog.all() if row.get("kind") == "audio" and (row.get("meta") or {}).get("tool") == TOOL]
    mine.sort(key=lambda row: row.get("created_at", 0), reverse=True)
    total = 0
    for place, row in enumerate(mine, start=1):
        total += int((row.get("meta") or {}).get("bytes") or 0)
        if place <= MAX_CLIPS and total <= MAX_BYTES:
            continue
        path = Path(str(row.get("path") or ""))
        if path.parent == folder and path.stem == row.get("id"):
            path.unlink(missing_ok=True)
        catalog.remove(row["id"])


# ── what an approved clip still has to tell ──────────────────────────────────────────


class Clips(JsonStore):
    """The clips asked for on a card, and those made and not told yet, with the conversation of each. Kept in a file,
    so a restart between the question and the approval still brings the clip to the chat that asked."""

    MAX_ASKED = 200

    def __init__(self, path: Path | None = None) -> None:
        super().__init__(path)

    def _serialize(self) -> dict[str, Any]:
        return {"asked": self._asked, "made": self._made}

    def _deserialize(self, raw: Any) -> None:
        def rows(part: str) -> dict[str, dict]:
            found = raw.get(part) if isinstance(raw, dict) else None
            return {key: row for key, row in found.items() if isinstance(row, dict)} if isinstance(found, dict) else {}

        self._asked, self._made = rows("asked"), rows("made")

    def _kept(self) -> None:
        try:
            self._save()
        except Exception:       # noqa: BLE001 — the card or the clip stands; only a restart would lose the way back
            logger.warning("where a sound clip was asked for could not be written down", exc_info=True)

    def asked(self, card: int, origin: dict | None) -> bool:
        """Note who gets the clip of *card*; False when no conversation asked for it."""
        if origin is None:
            return False
        with self._lock:
            self._asked[str(card)] = dict(origin)
            while len(self._asked) > self.MAX_ASKED:
                self._asked.pop(next(iter(self._asked)))
            self._kept()
        return True

    def made(self, card: int, **clip: Any) -> None:
        """The first word on *card* counts; a card that nobody waits for is told nowhere."""
        with self._lock:
            origin = self._asked.pop(str(card), None)
            if origin is not None:
                self._made[str(card)] = {**clip, "card": card, "origin": origin, "at": time.time()}
                self._kept()

    def untold(self) -> list[dict]:
        with self._lock:
            return list(self._made.values())

    def told(self, card: int) -> bool:
        """Mark one told; False when it already was."""
        with self._lock:
            found = self._made.pop(str(card), None) is not None
            if found:
                self._kept()
            return found


# ── the tool ─────────────────────────────────────────────────────────────────────────


class ClipTool:
    """``approved_task`` returns the durable row the trusted executor is running and ``execution_check`` whether the
    owner really accepted it; ``authorizer`` is the bound Action Kernel; ``enqueue`` the governed intake a card is
    raised through; ``clips`` what an approval still tells."""

    def __init__(self, *, approved_task: Callable[[], Any], execution_check: Callable[[Any], bool],
                 authorizer: Callable | None, enqueue: Callable[..., int] | None, clips: Clips) -> None:
        self._approved_task = approved_task
        self._execution_check = execution_check
        self._authorizer = authorizer
        self._enqueue = enqueue
        self._clips = clips

    async def execute(self, args: Mapping[str, Any]) -> dict[str, Any]:
        from agents.core.channels.outbound_safety import redact_secrets

        if await asyncio.to_thread(redact_secrets, args["text"]) != args["text"]:
            return _refuse("text_holds_a_secret", "the text holds something that looks like a key; it is not spoken")
        task = self._approved_task()
        if getattr(task, "kind", None) == KIND:
            return await self._run_card(task, args)
        return await self._asked_for(args)

    # ── in the turn ──

    async def _asked_for(self, args: Mapping[str, Any]) -> dict[str, Any]:
        posture = _posture()
        if posture.principal == "guest":
            return _refuse("owner_only", "only the owner's own turns make sound clips")
        engine = await asyncio.to_thread(_engine)
        voice, lang = engine._voice_for(args.get("voice"), args.get("lang")), args.get("lang")
        found, consent = await asyncio.to_thread(engine._classified, voice)
        if found.backend is None and voice.lower() != AUTO and args.get("voice"):
            return _refuse("unknown_voice", f"no engine here has a voice called {voice}; leave voice out for the owner's")
        notice = "" if consent.allowed else consent.message or ""
        stays = await asyncio.to_thread(_must_stay)
        leaves = consent.allowed and found.backend is not None and not on_this_machine(found.backend)
        if leaves and not stays:
            # The card names the voice itself, not a word that stands for one in the settings.
            exact = voice if found.backend == "xtts" else found.voice
            return await self._ask(args, exact, str(found.backend), notice, posture)
        clip = await self._make(engine, args["text"], voice, lang, away=())
        if clip is not None:
            if leaves:
                notice = f"{voice} was not used: {stays}."
            return self._answer(await asyncio.to_thread(self._kept, clip, args["text"]), notice)
        why = engine.last_refusal or "no voice of this computer answered"
        if stays:
            return _refuse("no_local_voice", f"{why}, and {stays}. Install Piper with a model for the language "
                                             "(docs/VOICE.md).", **_noted(notice))
        edge = engine._safe_default_voice(lang)
        return await self._ask(args, edge, "edge", f"{notice} {why}, so {edge} would speak.".strip(), posture)

    async def _ask(self, args: Mapping[str, Any], voice: str, backend: str, notice: str, posture: Any) -> dict[str, Any]:
        """File the card for a voice that leaves this computer, with the exact voice and who gets the text."""
        if posture.principal != "owner":
            return _refuse("needs_the_owner", f"{voice} sends the text to {sent_to(backend)}, which needs the owner's "
                                              "approval, and nobody is in this turn to ask. Use a voice of this computer.")
        if not await asyncio.to_thread(_set_up, backend, voice):
            return _refuse("voice_not_set_up", f"{notice} {voice} is not set up on this hub. Install Piper with a model, or "
                                               "set up the voice first (docs/VOICE.md).".strip())
        asked = {**args, "voice": voice}
        try:
            task_id, comes_here = self._file(asked, sent_to(backend))
        except ToolRPCValidationError as exc:
            return _refuse(exc.reason, "the request could not be filed; nothing was sent")
        return {"ok": False, "reason": "approval_required", "task_id": task_id, "voice": voice,
                "text_is_sent_to": sent_to(backend), **_noted(notice),
                "detail": "The owner has to approve this clip first. " + (
                    "It arrives in this conversation afterwards" if comes_here
                    else f"It is kept in {FOLDER} of the hub's data folder afterwards, and its card names the file")
                + "; do not write a media line for it now."}

    def _file(self, asked: dict[str, Any], destination: str) -> tuple[int, bool]:
        """The one ``toolrpc.text_to_speech`` row, shown to the kernel as it is filed (as ``speak`` does), and
        whether its clip comes back to the conversation of this turn."""
        from agents.core.action_origin import current_action_origin
        from agents.core.approval_outcomes import tool_approval_scope
        from agents.core.kernel import Action, Decision, Verdict
        from agents.core.security.taint import mark_if_untrusted
        from agents.core.subagents import conversation_origin, delegated_title
        from agents.core.tool_rpc import current_tool_actor
        from agents.core.turn_approvals import record_pending_approval
        from agents.core.turn_outcome import record_tool_queued

        if not callable(self._enqueue):
            raise ToolRPCValidationError("approval_queue_unavailable")
        if not callable(self._authorizer):
            raise ToolRPCValidationError("kernel_unavailable")
        agent, origin = current_tool_actor() or "jarvis", current_action_origin()
        payload = mark_if_untrusted({"tool": TOOL, "args": asked, "target": TOOL, SENT_TO: destination}, origin)
        title = delegated_title(f"Make a sound clip with {asked['voice']}: the text is sent to {destination}")
        decision = self._authorizer(Action(kind=KIND, agent=agent, title=title, payload=payload, origin=origin))
        if not isinstance(decision, Decision) or decision.verdict not in {Verdict.GRANT, Verdict.QUEUE}:
            raise ToolRPCValidationError("kernel_denied")
        try:
            with tool_approval_scope(TOOL):
                task_id = self._enqueue(agent, KIND, title, payload=payload, risk_tier=RISK_TIER,
                                        autonomy_level="ask", origin=origin)
        except Exception:
            logger.warning("the request for a sound clip could not be filed", exc_info=True)
            raise ToolRPCValidationError("enqueue_failed") from None
        record_pending_approval(task_id)
        if type(task_id) is int and task_id > 0:
            record_tool_queued()
            return task_id, self._clips.asked(task_id, conversation_origin())
        return task_id, False

    # ── after the approval ──

    async def _run_card(self, task: Any, args: Mapping[str, Any]) -> dict[str, Any]:
        if self._execution_check(task) is not True:
            return _refuse("approval_required", "this clip was not approved by the owner")
        engine = await asyncio.to_thread(_engine)
        voice = args.get("voice") or ""
        found, consent = await asyncio.to_thread(engine._classified, voice)
        if not consent.allowed or found.backend is None:
            return _refuse("voice_consent_required", consent.message or f"{voice} is not a voice of this hub")
        if on_this_machine(found.backend):
            away: tuple[str, ...] = ()
        elif sent_to(found.backend) != (getattr(task, "payload", None) or {}).get(SENT_TO):
            return _refuse("destination_changed", "that voice would send the text somewhere else than the card said; ask again")
        elif (stays := await asyncio.to_thread(_must_stay, getattr(task, "agent", ""))):
            return _refuse("stays_on_this_computer", f"the text was not sent: {stays}")
        else:
            away = (found.backend,)
        clip = await self._make(engine, args["text"], voice, args.get("lang"), away=away)
        if clip is None:
            return _refuse("tts_failed", f"{voice} did not answer with a sound clip")
        kept = await asyncio.to_thread(self._kept, clip, args["text"])
        used = clip[2]
        notice = "" if _same_engine(used, found.backend) else f"{voice} did not answer; {_said_by(used)} spoke instead."
        self._clips.made(getattr(task, "id", 0), path=f"{FOLDER}/{kept['name']}", backend=kept["backend"], notice=notice)
        return self._answer(kept, notice)

    # ── one clip ──

    async def _make(self, engine: Any, text: str, voice: str, lang: str | None, *,
                    away: tuple[str, ...]) -> tuple[bytes, str, str] | None:
        """``(the sound, its suffix, the engine that spoke)``, or None."""
        from .local_providers import sniff_audio
        from .tts import take_clip

        try:
            async with asyncio.timeout(CLIP_SECONDS):
                path = await engine.speak(text, voice=voice, lang=lang, away=away)
        except TimeoutError:
            logger.warning("a sound clip took longer than %s seconds; it was given up", int(CLIP_SECONDS))
            return None
        if not path:
            return None
        data = await take_clip(path)
        suffix = sniff_audio(data[:16])
        if suffix is None or len(data) > MAX_AUDIO_BYTES:
            logger.warning("the engine wrote %d bytes that cannot be kept as a sound clip", len(data))
            return None
        used = clip_engine(Path(path))
        return data, suffix, _ENGINES.get(used, used)

    @staticmethod
    def _kept(clip: tuple[bytes, str, str], text: str) -> dict[str, Any]:
        data, suffix, used = clip
        here = on_this_machine(used)
        return {**keep(data, suffix, text, backend=_said_by(used), cloud=not here), "backend": _said_by(used), "local": here}

    @staticmethod
    def _answer(kept: Mapping[str, Any], notice: str) -> dict[str, Any]:
        return {"ok": True, "artifact_id": kept["id"], "media": f"MEDIA: {FOLDER}/{kept['name']}", "mime": kept["mime"],
                "bytes": kept["bytes"], "seconds": kept["seconds"], "backend": kept["backend"], "local": kept["local"],
                **_noted(notice), "detail": "Write the media line alone on a line of your reply to send the clip."}


def _noted(notice: str) -> dict[str, str]:
    return {"notice": notice} if notice else {}


def _same_engine(used: str, asked: str | None) -> bool:
    return used == asked or (used == "command" and asked == "provider")


def _said_by(engine: str) -> str:
    if engine in ("piper", "kokoro"):
        return f"{engine} (this computer)"
    return sent_to(engine) or engine


def _engine() -> Any:
    from agents.core.channels.spoken_reply import _load_engine

    return _load_engine()


def _posture() -> Any:
    from agents.core.action_origin import current_action_origin
    from agents.core.orchestrator import current_principal
    from agents.core.tool_profiles import classify_turn

    return classify_turn(current_principal(), current_action_origin())


def _must_stay(agent: str | None = None) -> str:
    """Why the text of this turn may not leave this computer, or ""."""
    from agents.core.llm.local_turn import strict_local
    from agents.core.memory.local_hold import is_local_only
    from agents.core.tool_rpc import current_tool_actor

    from .local_providers import local_only

    who = agent if agent is not None else current_tool_actor()
    if is_local_only(who):
        return f"what {who} says stays on this computer"
    if strict_local():
        return "the strict-local switch keeps this on this computer"
    return "voice.local_only keeps speech on this computer" if local_only() else ""


ROLLBACK_STEPS = f"The clip is one file of <data>/{FOLDER} and one row of the media catalog; delete both to undo it."


def outcome(ran: dict[str, Any], clips: Clips, card: int) -> dict[str, Any]:
    """What an approved run says of itself: a clip that was not made is ``failed`` on its card, never ``ok``, and the
    conversation that asked is told why."""
    result = ran.get("result")
    if ran.get("status") == "ok" and isinstance(result, Mapping) and result.get("ok") is True:
        return ran
    if ran.get("status") == "ok":
        result = result if isinstance(result, Mapping) else {}
        ran = {"status": "failed", "tool": TOOL, "reason": result.get("reason") or "invalid_result",
               **({"detail": result["detail"]} if result.get("detail") else {})}
    clips.made(card, path="", backend="", notice=str(ran.get("detail") or ran.get("reason") or "it failed").rstrip("."))
    return ran


def register_clip_tool(server: Any, *, approved_task: Callable[[], Any], execution_check: Callable[[Any], bool],
                       authorizer: Callable | None, enqueue: Callable[..., int] | None, clips: Clips) -> str:
    from agents.core.capability_manifests import RollbackContract

    tool = ClipTool(approved_task=approved_task, execution_check=execution_check, authorizer=authorizer, enqueue=enqueue, clips=clips)
    server.register_tool(
        TOOL, tool.execute, gated=False, description=DESCRIPTION, input_schema=INPUT_SCHEMA,
        capability_id=f"tool:{TOOL}", preflight=preflight, parallel_safe=True,
        max_result_bytes=4_000, risk="reversible", rollback=RollbackContract("compensate", ROLLBACK_STEPS))
    return TOOL


__all__ = ["CLIP_SECONDS", "ClipTool", "Clips", "DESCRIPTION", "INPUT_SCHEMA", "KIND", "LANGS", "MAX_BYTES", "MAX_CLIPS",
           "SENT_TO", "TOOL", "keep", "outcome", "preflight", "register_clip_tool", "sent_to"]
