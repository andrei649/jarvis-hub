"""wake_setup.py — the wake word models, setting one up, and whether this computer is ready (H602).

**Models.** ``wake_models/hey_jarvis.tflite`` comes with Nerva and hears "Hey Jarvis" on its own. For any other word
there is one optional download, named in ``wake_models/models.json`` with the size and SHA-256 of each file. It is
fetched only when the owner presses *set up*, never at a start and never because a word was typed. What arrives is
compared before it is put in its place, and again whenever it is used, so a file somebody brings by hand into
``<data>/voice/wake/whisper-base`` is as good as a downloaded one. The owner's own microWakeWord models
(``<name>.tflite`` with its ``<name>.json``) go into ``<data>/voice/wake``.

**Readiness.** :func:`readiness` says what is there and what is missing, with one way out for each. It asks this
computer only: no address is contacted, no microphone is opened and no speech model is loaded.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agents.core.paths import data_path

from . import client_config, listening, mic, mic_environment

logger = logging.getLogger("jarvis.voice.wake_setup")

HERE = Path(__file__).with_name("wake_models")
SHOWN_DIR = "<data>/voice/wake"
#: An unusual connection still ends: the largest file is 145 MB.
DOWNLOAD_SECONDS = 1800
MAX_OWN_MODELS = 16
MAX_CONFIG_BYTES = 64 * 1024
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\Z")


class SetupRefused(Exception):
    """Setting a model up did not work: a code and a sentence for the owner."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def manifest() -> dict[str, Any]:
    return json.loads((HERE / "models.json").read_text(encoding="utf-8"))


def folder() -> Path:
    return data_path("voice", "wake")


def bundled() -> tuple[str, bytes, float, int]:
    """The model that comes with Nerva: what to say, its bytes, and when it counts as heard."""
    row = manifest()["bundled"]
    data = (HERE / row["file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise SetupRefused("changed", "The wake word model that comes with Nerva is not the file it was tested with. "
                                      "Install Nerva again.")
    return row["say"], data, float(row["cutoff"]), int(row["window"])


def _runs(path: Path) -> bool:
    """Whether *path* is a model Nerva can run. Looked at once, while the file is the same."""
    from . import micro_wake

    info = path.stat()
    key = (str(path), info.st_mtime_ns, info.st_size)
    if key not in _RUNS:
        try:
            if info.st_size > micro_wake.MAX_MODEL_BYTES:
                raise micro_wake.ModelError("too large")
            micro_wake.MicroModel(path.read_bytes())
            good = True
        except micro_wake.ModelError as exc:
            logger.warning("the wake word model %s cannot be used: %s", path.name, exc)
            good = False
        if len(_RUNS) > 64:
            _RUNS.clear()
        _RUNS[key] = good
    return _RUNS[key]


def own_models() -> list[tuple[str, Path, float, int, bool]]:
    """The owner's microWakeWord models: what to say, the file, when it counts as heard, and whether it can be used."""
    found = []
    try:
        configs = sorted(folder().glob("*.json"))[:MAX_OWN_MODELS]
    except OSError:
        return []
    for config in configs:
        try:
            if config.stat().st_size > MAX_CONFIG_BYTES:
                continue
            doc = json.loads(config.read_text(encoding="utf-8"))
            say, micro, name = str(doc["wake_word"]), doc["micro"], str(doc.get("model") or f"{config.stem}.tflite")
            model = config.with_name(name)
            cutoff, window = float(micro["probability_cutoff"]), int(micro["sliding_window_size"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        if not (_MODEL_NAME.fullmatch(name) and client_config.fold(say) and len(say) <= client_config.MAX_PHRASE_LEN
                and 0 < cutoff < 1 and 1 <= window <= 100):
            continue
        try:
            found.append((say, model, cutoff, window, _runs(model)))
        except OSError:                                 # the description without its model
            continue
    return found


# ── the optional download ────────────────────────────────────────────────────────

_LOCK = threading.Lock()
#: How the download of a model goes: ``{"state": "downloading" | "failed", "done": bytes, …}``.
_JOBS: dict[str, dict[str, Any]] = {}
#: The digest of a file that was read once, while the file is the same: path, time and size.
_DIGESTS: dict[tuple[str, int, int], str] = {}
_RUNS: dict[tuple[str, int, int], bool] = {}


def _row(model_id: str) -> dict[str, Any]:
    row = next((row for row in manifest()["setup"] if row["id"] == model_id), None)
    if row is None:
        raise SetupRefused("unknown_model", "Nerva knows no wake word model of that name.")
    return row


def _digest(path: Path) -> str:
    info = path.stat()
    key = (str(path), info.st_mtime_ns, info.st_size)
    if key not in _DIGESTS:
        digest = hashlib.sha256()
        with path.open("rb") as file:
            while piece := file.read(1 << 20):
                digest.update(piece)
        if len(_DIGESTS) > 64:
            _DIGESTS.clear()
        _DIGESTS[key] = digest.hexdigest()
    return _DIGESTS[key]


def _as_pinned(row: dict[str, Any], where: Path) -> str:
    """``ready``, ``absent`` or ``changed``: whether every file of *row* in *where* is the pinned one."""
    try:
        for file in row["files"]:
            path = where / file["name"]
            if not path.is_file():
                return "absent"
            if path.stat().st_size != file["bytes"] or _digest(path) != file["sha256"]:
                return "changed"
    except OSError:
        return "absent"
    return "ready"


def model_folder(model_id: str) -> Path | None:
    """Where a model that was set up lies, when every file of it is the pinned one. Reads it whole once."""
    row = _row(model_id)
    where = folder() / row["folder"]
    return where if _as_pinned(row, where) == "ready" else None


def _state(row: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        job = dict(_JOBS.get(row["id"]) or {})
    size = sum(file["bytes"] for file in row["files"])
    shown = {key: row[key] for key in ("id", "title", "about", "source", "licence")}
    out = {**shown, "bytes": size, "folder": f"{SHOWN_DIR}/{row['folder']}", "files": [file["name"] for file in row["files"]]}
    if job.get("state") == "downloading":
        return {**out, "state": "downloading", "done": job["done"]}
    state = _as_pinned(row, folder() / row["folder"])
    if state != "ready" and job.get("state") == "failed":
        return {**out, "state": "failed", "message": job["message"]}
    return {**out, "state": state}


def states() -> list[dict[str, Any]]:
    """Each model that can be set up, and how it stands."""
    return [_state(row) for row in manifest()["setup"]]


def _refuse_unless_allowed(address: str) -> None:
    from agents.core.security import child_network

    host = urlsplit(address).hostname or ""
    if child_network.must_hold("wake-model"):         # the owner's network lists
        reason = child_network.destination_refusal(host)
        if reason is not None:
            raise SetupRefused("network_refused", child_network.refusal_message(host, reason))


def begin(model_id: str, *, done=None) -> dict[str, Any]:
    """Start the download of *model_id* beside the hub. *done* is called in its thread when it is in its place."""
    row = _row(model_id)
    _refuse_unless_allowed(row["source"])
    with _LOCK:
        if (_JOBS.get(model_id) or {}).get("state") == "downloading":
            raise SetupRefused("busy", "This model is being downloaded already.")
        _JOBS[model_id] = {"state": "downloading", "done": 0}
    threading.Thread(target=_run, args=(row, done), name=f"wake-model-{model_id}", daemon=True).start()
    return _state(row)


def _run(row: dict[str, Any], done) -> None:
    try:
        _fetch(row)
    except SetupRefused as refused:
        failed = refused.message
    except OSError as exc:
        logger.warning("the wake word model was not stored (%s)", type(exc).__name__)
        failed = f"The files could not be stored ({type(exc).__name__})."
    except Exception as exc:  # noqa: BLE001 — a thread that ends silently would say "downloading" for ever
        logger.warning("the wake word model was not set up", exc_info=True)
        failed = f"It did not work ({type(exc).__name__}). The hub log says why."
    else:
        with _LOCK:
            _JOBS.pop(row["id"], None)
        logger.info("The wake word model %s is set up", row["id"])
        if done is not None:
            try:
                done()
            except Exception:  # noqa: BLE001 — the model is there; the next start uses it
                logger.warning("the wake word listener was not told of its model", exc_info=True)
        return
    with _LOCK:
        _JOBS[row["id"]] = {"state": "failed", "message": failed}


def _fetch(row: dict[str, Any]) -> None:
    """Every file of *row*, each as pinned, or nothing: they are gathered beside their place and moved there last."""
    final = folder() / row["folder"]
    new = final.with_name(f".{final.name}.new")
    old = final.with_name(f".{final.name}.old")
    until = time.monotonic() + DOWNLOAD_SECONDS
    final.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(final.parent).free < 2 * sum(file["bytes"] for file in row["files"]):
        raise SetupRefused("no_space", "There is not enough free space on the disk of Nerva's data.")
    try:
        for left in (new, old):
            shutil.rmtree(left, ignore_errors=True)
        new.mkdir()
        for file in row["files"]:
            _download(row, file, new / file["name"], until)
        if final.exists():
            os.replace(final, old)
        try:
            os.replace(new, final)
        except OSError:
            if old.exists():
                os.replace(old, final)
            raise
    finally:
        for left in (new, old):
            shutil.rmtree(left, ignore_errors=True)


def _address(row: dict[str, Any], file: dict[str, Any]) -> str:
    return f"{row['source']}/resolve/{row['revision']}/{file['name']}"


def _download(row: dict[str, Any], file: dict[str, Any], target: Path, until: float) -> None:
    from agents.core import outbound

    digest, size = hashlib.sha256(), 0
    try:
        with outbound.download(_address(row, file), "download:wake-word-model") as body, target.open("wb") as out:
            for piece in body:
                size += len(piece)
                if size > file["bytes"]:
                    break
                if time.monotonic() > until:
                    raise SetupRefused("timed_out", "The download took too long. Try again.")
                digest.update(piece)
                out.write(piece)
                with _LOCK:
                    _JOBS[row["id"]]["done"] += len(piece)
    except (SetupRefused, OSError):
        raise
    except Exception as exc:  # noqa: BLE001 — httpx's and the way out's own errors, by their name
        logger.warning("the wake word model was not downloaded (%s)", type(exc).__name__)
        raise SetupRefused("download_failed", f"The download did not work ({type(exc).__name__}). Check the connection and "
                                              "try again, or copy the files by hand.") from exc
    if size != file["bytes"] or digest.hexdigest() != file["sha256"]:
        raise SetupRefused("changed", f"{file['name']} is not the file Nerva was tested with, so nothing was kept.")


def remove(model_id: str) -> bool:
    """Delete a model that was set up. False when there was none."""
    row = _row(model_id)
    with _LOCK:
        if (_JOBS.get(model_id) or {}).get("state") == "downloading":
            raise SetupRefused("busy", "This model is being downloaded. Wait until it is done.")
        _JOBS.pop(model_id, None)
        where = folder() / row["folder"]
        if not where.is_dir():
            return False
        for file in row["files"]:                 # only what is its own: the folder is the owner's
            (where / file["name"]).unlink(missing_ok=True)
        try:
            where.rmdir()
        except OSError:
            logger.info("the folder of the wake word model holds other files and stays")
        return True


# ── is it ready? ─────────────────────────────────────────────────────────────────


def _check(name: str, ok: bool, says: str, fix: str = "", reason: str = "") -> dict[str, Any]:
    return {"id": name, "ok": ok, "says": says, "fix": "" if ok else fix, "reason": None if ok else (reason or name)}


def _speech() -> dict[str, Any]:
    """Whether what is said after the wake word can be understood without the internet."""
    from agents.core.settings_db import get_value

    from . import local_providers, stt

    if not local_providers.stt_available(bool(stt.HAS_WHISPER)):
        return _check("speech", False, "Nothing here turns speech into text.",
                      "Install faster-whisper (pip install faster-whisper), or set a command in Settings, Voice.", "no_engine")
    if not stt.HAS_WHISPER or local_providers.stt_mode() in ("command", "server"):
        return _check("speech", True, "Your own speech program writes down what you say.")
    size = str(get_value("voice", "stt_model_size", "medium"))
    if os.path.isdir(size):
        return _check("speech", True, "Your own speech model is on this computer.")
    try:
        from faster_whisper.utils import download_model

        download_model(size, local_files_only=True)
    except Exception:  # noqa: BLE001 — not in the cache, or a version without that function
        return _check("speech", False, f"The speech model {size} is not on this computer yet.",
                      "The first recording downloads it, so make one while this computer is online.", "model_not_here")
    return _check("speech", True, f"The speech model {size} is on this computer.")


def _microphone() -> dict[str, Any]:
    environment = mic_environment.check()
    return _check("microphone", environment.ok, "This computer has a microphone." if environment.ok
                  else "This computer cannot record.", environment.message, environment.reason)


def _allowed() -> dict[str, Any]:
    allowed = "host" in mic.allowed_kinds()
    return _check("allowed", allowed, "You allow this computer to listen." if allowed
                  else "You have not allowed this computer to listen.",
                  "Add host to who may open a microphone (Settings, Channels, Voice).", "not_consented")


def readiness(channel: Any = None) -> dict[str, Any]:
    """Whether a wake word can start a conversation at this computer. Blocking: it asks the sound system and reads the
    model files; call it off the event loop. *channel* is the running voice channel, if there is one."""
    from agents.core.settings_db import get_value

    from . import wake_ears

    detector = getattr(getattr(channel, "pipeline", None), "detector", None)
    known = detector.models() if detector is not None else ()
    words = [row.view() for row in wake_ears.plan(get_value("general", "wake_words", ["jarvis", "hub"]), known)]
    hears = any(row["heard"] for row in words)
    on = channel is not None and bool(getattr(channel, "_running", False))
    holder = mic.ARBITER.holder(mic.HOST_DEVICE)
    other = holder["surface"] if holder and holder["surface"] != "host:hub" else None
    checks = [
        _check("channel", on, "The voice channel is on." if on else "The voice channel is off.",
               "Turn it on (Settings, Channels, Voice).", "off"),
        _allowed(), _microphone(),
        _check("words", hears, "At least one of your wake words can be heard." if hears
               else "None of your wake words can be heard.", "Set up the model below, or use the word jarvis.", "no_wake_word"),
        _speech(),
        _check("free", other is None, "Nobody else has the microphone." if other is None
               else f"The microphone is used by {other}.", "Stop it there first.", "mic_busy"),
    ]
    opened = listening.STATE.held(listening.HUB)
    stopped = bool(getattr(channel, "stopped_by_owner", False))
    return {"ready": all(row["ok"] for row in checks), "listening": opened, "stopped": stopped and not opened,
            "words": words, "checks": checks, "models": states()}


__all__ = ["SetupRefused", "begin", "bundled", "manifest", "model_folder", "own_models", "readiness", "remove", "states"]
