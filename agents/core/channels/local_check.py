"""local_check.py — try the channels that need no token: the browser and the hub's own voice (H118).

Each check says how the channel stands and, when something is missing, what to install or change.
None of them records, plays or sends anything out of the hub.
"""

from __future__ import annotations

from typing import Any

from ..voice import mic, mic_environment
from ..voice.wake_word import HAS_OWW, HAS_PYAUDIO

NAMES = {"web": "browser", "voice": "voice"}
_PROBE = "Nerva channel test"
_OFF = "The {name} channel is off. Turn it on, then test again."


def _found(kind: str, detail: str) -> dict[str, Any]:
    return {"ok": kind == "ok", "kind": kind, "via": "local", "detail": detail, "bot": None}


async def check_web(adapter: Any) -> dict[str, Any]:
    """Send a message through the running channel to a window of the check's own, and read it back."""
    if adapter is None or not getattr(adapter, "_running", False):
        return _found("off", _OFF.format(name=NAMES["web"]))
    others = len(adapter.clients)
    window = adapter.connect()
    try:
        sent = await adapter.send(_PROBE, client_id=window)
        queue = adapter.clients[window].queue
        arrived = bool(sent) and not queue.empty() and queue.get_nowait().get("content") == _PROBE
    finally:
        await adapter.disconnect(window)
    if not arrived:
        return _found("not_delivered", "A test message did not come back through the channel. Turn it off and on again.")
    listening = (f"{others} {'window listens' if others == 1 else 'windows listen'} for Nerva's own messages now."
                 if others else "No window listens for Nerva's own messages now, so one sent there reaches nobody.")
    return _found("ok", f"A test message went through the channel and back. {listening}")


def _listens(words: list[str], models: list[str]) -> tuple[bool, str]:
    """A wake word is heard only when an installed model carries its name (``WakeWordDetector._matched``)."""
    deaf = [word for word in words if models and not any(word in name for name in models)]
    if len(deaf) == len(words):
        return False, (f"This computer listens, but it knows none of the wake words ({', '.join(words)}). It knows: "
                       f"{', '.join(models)}. Save a word of one of these as a wake word and press connect now.")
    unknown = f" No model here knows: {', '.join(deaf)}." if deaf else ""
    return True, f"This computer listens for: {', '.join(word for word in words if word not in deaf)}.{unknown}"


def _microphone(adapter: Any) -> tuple[bool, str]:
    """Whether the hub's own microphone is as the owner wants it, and a sentence on it."""
    if "host" not in mic.allowed_kinds():
        return True, ("The microphone of this computer stays closed: host is not in the list of who may open one. "
                      "A browser and a phone use their own.")
    if not (HAS_OWW and HAS_PYAUDIO):
        steps = [] if HAS_OWW else ["Install openwakeword (pip install openwakeword)."]
        if not HAS_PYAUDIO:              # H532: which part of recording is missing, and what helps on this system
            steps.append(mic_environment.check().message)
        return False, " ".join(["This computer may listen for the wake word, but it cannot.", *filter(None, steps), "Restart Nerva afterwards."])
    detector = getattr(getattr(adapter, "pipeline", None), "detector", None)
    if getattr(detector, "running", False):
        return _listens(adapter.wake_words, detector.models())
    holder = mic.ARBITER.holder(mic.HOST_DEVICE)
    if holder and holder["surface"] != adapter.SURFACE:
        return False, f"The microphone of this computer is held by {holder['surface']}. Stop it there first."
    environment = mic_environment.check()
    if not environment.ok:
        return False, f"This computer may listen for the wake word, but it cannot. {environment.message}"
    return False, ("This computer may listen for the wake word, but does not yet. Press connect now; if it stays so, "
                   "check that a microphone is plugged in.")


def check_voice(adapter: Any, engines: dict[str, Any]) -> dict[str, Any]:
    """*engines* is what ``GET /api/voice/capabilities`` answers."""
    if adapter is None or not getattr(adapter, "_running", False):
        return _found("off", _OFF.format(name=NAMES["voice"]))
    problems = []
    if not engines.get("stt"):
        problems.append("Nothing here turns speech into text: "
                        + (str(engines["stt_error"]) if engines.get("stt_error") else "install faster-whisper")
                        + ", or set a command in Settings, Voice.")
    if not engines.get("tts"):
        problems.append("Nothing here speaks: install a Piper or Kokoro voice, or change the voice in Settings, Voice.")
    ready, microphone = _microphone(adapter)
    if problems:
        return _found("no_engine", " ".join([*problems, microphone]))
    heard = (engines.get("providers") or {}).get("stt") or "a command of yours"
    return _found("ok" if ready else "microphone",
                  f"Speech is understood by {heard} and Nerva can answer aloud. {microphone} Nothing was recorded or played.")


_SAID = {
    "resumed": (True, "The {name} channel is on. No restart is needed."),
    "stopped": (True, "The {name} channel is off, and stays off after a restart."),
    "stop_unconfirmed": (False, "The {name} channel did not close in time. Press the switch again in a moment."),
    "safe_mode": (False, "The hub runs in safe mode, which starts no channel. Restart it without safe mode."),
    "shutdown": (False, "The hub is stopping."),
    "owner_changed": (False, "The channel was replaced meanwhile. Try again."),
}


def verdict(channel_id: str, status: str, health: dict | None = None) -> tuple[bool, str]:
    """How turning a channel on or off went, in one sentence. *health* is the channel's, after it."""
    if channel_id == "voice" and status == "resumed" and (health or {}).get("state") == "retrying":
        return False, ("The voice channel is on, but the microphone of this computer cannot be opened. "
                       "Check that one is plugged in; Nerva keeps trying.")
    ok, words = _SAID.get(status, (False, "The {name} channel did not start. Check the hub's log."))
    return ok, words.format(name=NAMES.get(channel_id, "Telegram"))


__all__ = ["NAMES", "check_voice", "check_web", "verdict"]
