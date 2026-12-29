"""H244: what identifies an agent at a glance — its picture, its folder, what it is for, how
many skills it can use and what the registry says of it.

The picture is one the owner gives it: a PNG, JPEG or WebP. It is decoded and written again as a
small PNG, so what is kept is its pixels and nothing the file carried beside them (a place, a
camera, a second payload), and nothing but a picture can be served from here. It lives in the
profile's data under the agent's id: a rename, a retirement and a restore keep it, and a backup
holds it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import re
import tempfile
from pathlib import Path
from typing import Any

FORMATS = ("PNG", "JPEG", "WEBP")
MAX_BYTES = 4 * 1024 * 1024              #: the file the owner chooses
MAX_PIXELS = 40_000_000                  #: refused before it is decoded
SIDE = 256                               #: the longer side of what is kept
_AGENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_DATA_URL = re.compile(r"data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=\s]+)\Z")


class PictureRefused(ValueError):
    """The picture cannot be kept; the message says why, for the owner."""


def _file(agent: str) -> Path:
    from .paths import data_path

    if not _AGENT.match(agent):
        raise PictureRefused("that is not an agent's id")
    return Path(data_path("agent_pictures", f"{agent}.png"))


def from_data_url(text: str) -> bytes:
    """The bytes of a ``data:image/…;base64,…`` address, as a page reads a chosen file."""
    if len(text) > MAX_BYTES * 2:
        raise PictureRefused(f"choose a picture under {MAX_BYTES // 1024 // 1024} MB")
    found = _DATA_URL.match(text)
    if found is None:
        raise PictureRefused("choose a PNG, JPEG or WebP picture")
    try:
        return base64.b64decode("".join(found[1].split()), validate=True)
    except binascii.Error as exc:
        raise PictureRefused("the picture arrived incomplete; choose it again") from exc


def _small(data: bytes) -> bytes:
    from PIL import Image, ImageOps

    if len(data) > MAX_BYTES:
        raise PictureRefused(f"choose a picture under {MAX_BYTES // 1024 // 1024} MB")
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as source:
            if source.width * source.height > MAX_PIXELS:
                raise PictureRefused("the picture has too many pixels; choose a smaller one")
            picture = ImageOps.exif_transpose(source).convert("RGBA")
    except PictureRefused:
        raise
    except Exception as exc:  # noqa: BLE001 — whatever the decoder cannot read is not a picture
        raise PictureRefused("that file is not a PNG, JPEG or WebP picture") from exc
    picture.thumbnail((SIDE, SIDE))
    clean = Image.new("RGBA", picture.size)          # a new image: no field of the file comes along
    clean.paste(picture)
    out = io.BytesIO()
    clean.save(out, "PNG", optimize=True)
    return out.getvalue()


def keep(agent: str, data: bytes) -> str:
    """Make *data* the picture of *agent*; returns the digest pages know it by."""
    target, small = _file(agent), _small(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".picture-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(small)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return _digest(small)


def remove(agent: str) -> bool:
    """Take the picture away; whether there was one."""
    target = _file(agent)
    there = target.is_file()
    target.unlink(missing_ok=True)
    return there


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _read(agent: str) -> bytes | None:
    try:
        return _file(agent).read_bytes()
    except (OSError, PictureRefused):
        return None


def picture(agent: str) -> dict[str, str] | None:
    """``{digest, data_url}`` of the picture of *agent*, or None when it has none."""
    data = _read(agent)
    if data is None:
        return None
    return {"digest": _digest(data), "data_url": "data:image/png;base64," + base64.b64encode(data).decode("ascii")}


def _saved_role(orch: Any, agent: str) -> str:
    from .agent_overrides import table_of

    saved = (table_of(orch) or {}).get(agent) or {}
    return saved.get("role") or ""


def description(orch: Any, agent: str, role: str = "") -> str:
    """What *agent* is for, in a few words.

    A persona without a description of its own is described by its role: *role* when the caller
    lists the agent with one, else the role the owner saved, else the persona's archetype."""
    from .agent import soul_path_for
    from .soul_edit import archetype_in, description_in

    try:
        text = soul_path_for(agent).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
    return description_in(text) or role or _saved_role(orch, agent) or archetype_in(text)


def _said(ask: Any, agent: str) -> str | None:
    try:
        said = ask(agent)
    except Exception:  # noqa: BLE001 — a card says the rest of what the hub knows
        return None
    return said if type(said) is str else None


def _policy(ask: Any, agent: str) -> str | None:
    """A model policy that the hub knows; any other word of a router is not passed on to a page."""
    said = _said(ask, agent)
    return said if said in ("local", "cloud", "claude", "auto") else None


def registry_facts(orch: Any, agent: str) -> dict[str, Any]:
    """``channel``, ``heartbeat`` and ``plugins`` as the registry holds them; ``heartbeat_file``, what
    the agent's HEARTBEAT file says, for the scheduler follows that instead; and ``policy``, the
    model policy that the router keeps to: the registry's, or the stricter one of an agent that may
    not leave this computer. A fact that the hub does not have is None."""
    row = (getattr(getattr(orch, "config", None), "agents", None) or {}).get(agent)
    live = (getattr(orch, "agents", None) or {}).get(agent)
    held = vars(row) if row is not None else getattr(live, "config", None) or {}
    beat, plugins = held.get("heartbeat"), held.get("plugins")
    return {"channel": str(held["channel"]) if held.get("channel") else None,
            "heartbeat": "no" if beat is False else str(beat) if beat and beat is not True else None,
            "heartbeat_file": _said(getattr(getattr(orch, "heartbeat_scheduler", None), "file_schedule", None), agent),
            "policy": _policy(getattr(getattr(orch, "llm_router", None), "get_agent_policy", None), agent),
            "plugins": [str(name) for name in plugins] if isinstance(plugins, list) else None}


def card(orch: Any, agent: str, role: str = "") -> dict[str, Any]:
    """``path`` (the folder of the persona in use), ``description`` (:func:`description`), ``skill_count``,
    ``picture`` (its digest, so a page asks for the picture only when it changed; None without one)
    and what the registry says (:func:`registry_facts`)."""
    from .agent import soul_path_for

    skills = getattr(orch, "skills", None)
    mine = getattr(skills, "get_skills_for_agent", None)
    data = _read(agent)
    return {"path": str(soul_path_for(agent).parent), "description": description(orch, agent, role),
            "skill_count": len(mine(agent)) if callable(mine) else 0,
            "picture": _digest(data) if data is not None else None, **registry_facts(orch, agent)}
