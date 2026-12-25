"""Prove on a real device that a connected Spotify account plays, pauses and, once disconnected,
is refused (H601). Spotify answers a player request before the device has done it, so each step
reads the player back and believes only that."""

import asyncio

from ..connector_failures import ConnectorFailure
from .oauth import NotAuthenticated

#: How often, and how many times, the player is read before a step counts as not done.
WAIT = 0.5
READS = 12


def _failed(exc: Exception) -> dict:
    if isinstance(exc, ConnectorFailure):
        said = exc.public()
        return {"ok": False, "reason": said.get("reason") or said["class"], "why": said["next_step"]}
    return {"ok": False, "reason": "not_connected", "why": "Spotify is not connected: connect it first."}


def _device(row: dict) -> dict:
    return {"id": str(row.get("id") or ""), "name": str(row.get("name") or "")[:120],
            "type": str(row.get("type") or "")[:40], "active": bool(row.get("is_active"))}


async def devices(plugin) -> dict:
    """The devices this account can play on now. One that takes no commands is left out."""
    try:
        found = await plugin.get_devices()
    except (ConnectorFailure, NotAuthenticated) as exc:
        return _failed(exc)
    return {"ok": True, "devices": [_device(row) for row in found if row.get("id") and not row.get("is_restricted")]}


async def _here(plugin, device_id: str) -> dict:
    """The one device the check may touch, or why there is none."""
    listed = await devices(plugin)
    if not listed["ok"]:
        return listed
    chosen = next((row for row in listed["devices"] if row["id"] == device_id), None)
    if chosen is None:
        return {"ok": False, "reason": "device_not_found",
                "why": "Spotify does not list that device now. Open Spotify on it, then try again."}
    return {"ok": True, "device": chosen}


async def play(plugin, device_id: str, words: str) -> dict:
    """Play the best match for *words* on the device, and wait until its position moves there."""
    here = await _here(plugin, device_id)
    if not here["ok"]:
        return here
    sent = False
    try:
        found = await plugin.search(words, limit=1)
        if not found:
            return {"ok": False, "reason": "nothing_found", "why": "Spotify found nothing for those words."}
        sent = True
        await plugin.play(device_id, found[0]["uri"])
        start = None
        for _ in range(READS):
            now = await plugin.get_playback()
            if now["is_playing"] and now["device_id"] == device_id:
                if start is not None and now["progress_ms"] > start:
                    return {"ok": True, **here, "track": now["track"], "artist": now["artist"]}
                start = now["progress_ms"]
            await asyncio.sleep(WAIT)
    except (ConnectorFailure, NotAuthenticated) as exc:
        return {**_failed(exc), "may_play": sent}
    return {"ok": False, "reason": "not_confirmed", "may_play": True,
            "why": "Spotify took the request, but does not report that the device plays."}


async def pause(plugin, device_id: str) -> dict:
    """Pause the device, and wait until Spotify reports that it is silent."""
    try:
        now = await plugin.get_playback()
        if not (now["is_playing"] and now["device_id"] == device_id):
            return {"ok": False, "reason": "not_playing", "why": "The device is not playing, so there is nothing to pause."}
        await plugin.pause(device_id)
        for _ in range(READS):
            if not (await plugin.get_playback())["is_playing"]:
                return {"ok": True}
            await asyncio.sleep(WAIT)
    except (ConnectorFailure, NotAuthenticated) as exc:
        return _failed(exc)
    return {"ok": False, "reason": "not_confirmed", "why": "Spotify took the request, but still reports that it plays."}


async def refused(plugin) -> dict:
    """After a disconnect: a play has to end here, before any request leaves for Spotify."""
    before = plugin.player_requests
    try:
        await plugin.play()
    except NotAuthenticated:
        sent = plugin.player_requests - before
        return {"ok": sent == 0, "requests": sent}
    except ConnectorFailure as exc:
        return {**_failed(exc), "requests": plugin.player_requests - before}
    await plugin.pause()
    return {"ok": False, "reason": "still_connected", "requests": plugin.player_requests - before,
            "why": "Spotify still plays: this account is connected."}
