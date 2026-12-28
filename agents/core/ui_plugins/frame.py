"""H211 - the sealed frame a UI plugin is shown in, and the proof that it is sealed.

Three documents, one in the other:

1. **the page** (Nerva's, ``panels/ui-plugin-frame.tsx``) draws the bar that says whose box this is;
2. **the shell** (:func:`shell`, ours, fixed) exists for one header: its policy lets the frame inside
   it load the plugin's page and nothing else. A sandboxed frame may always navigate *itself*, and
   that address could carry what it read; the policy of the document around it is what stops that;
3. **the plugin's page** (:func:`page`, written here) loads Nerva's script first, then the scripts of
   the package. ``sandbox allow-scripts`` gives it an origin of its own that is nobody's: no cookie,
   no storage, no reach into the documents around it, no popup, form, download or dialog. Its policy
   lets it load the files of its own package and connect to nothing. ``trusted-types 'none'`` ends
   ``eval``, workers and frames built from text, through which it could get a second window where
   the first script (which takes WebRTC away) never ran.

The page talks to Nerva over one MessageChannel; what may be said there is in the page's own module.

A frame has no sign-in: an origin that is nobody's sends no credential. So opening one, which is the
owner's act, gives a **ticket**: 32 random bytes in the address, for one package, for a few minutes.
It opens the files the owner has reviewed and nothing else, and it ends when the plugin is turned
off, removed or updated, in safe mode, and on the emergency stop.
"""

from __future__ import annotations

import base64
import hashlib
import html
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import store
from .package import MEDIA_TYPES, Package, PluginRefused, suffix

SDK_NAME = "nerva-plugin-sdk.js"
PREFIX = "/ui-plugins/frame"
#: Every file is loaded when the frame opens; a plugin opened again gets another ticket.
TICKET_SECONDS = 300
MAX_TICKETS = 16
#: ``scheme://host[:port][/prefix]`` as the page itself sees it: a proxy may have changed the Host the
#: hub sees. It ends up in a policy, so nothing that could end a source or a directive is in it.
_BASE = re.compile(r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::[0-9]{1,5})?(?:/[A-Za-z0-9_~.-]{1,64}){0,8}\Z")
_TICKET = re.compile(r"[A-Za-z0-9_-]{43}\Z")

#: The shell's one script: it holds the frame, and hands the page's channel to it once. A second load
#: means the plugin's page went somewhere or started again; the channel is not given twice.
_SHELL_SCRIPT = """
(function () {
  var port = null, loads = 0, frame = document.createElement('iframe');
  function hand() { if (port && loads === 1) { frame.contentWindow.postMessage('nerva', '*', [port]); port = null; } }
  window.addEventListener('message', function (event) {
    if (event.source !== window.parent || event.origin !== location.origin || port || loads > 1 || !event.ports[0]) return;
    port = event.ports[0]; hand();
  });
  frame.addEventListener('load', function () {
    loads += 1;
    if (loads === 1) hand(); else { frame.remove(); window.parent.postMessage('nerva-plugin-left', location.origin); }
  });
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.setAttribute('referrerpolicy', 'no-referrer');
  frame.title = document.title;
  frame.src = 'page';
  document.body.appendChild(frame);
})();
"""
_SHELL_STYLE = "html,body{margin:0;height:100%;overflow:hidden}iframe{display:block;border:0;width:100%;height:100%}"


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


@dataclass(frozen=True)
class Frame:
    plugin: str
    package: Package
    base: str
    made: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class Answer:
    body: bytes
    media_type: str
    policy: str


_TICKETS: dict[str, Frame] = {}
_LOCK = threading.Lock()


def halted() -> str:
    """Why no plugin is shown now, or ``""``."""
    from agents.core import estop, safe_mode

    return "emergency_stop" if estop.is_engaged() else "safe_mode" if safe_mode.enabled() else ""


_HALTED = {"emergency_stop": "the emergency stop is on; no plugin is shown until you resume",
           "safe_mode": "the hub runs in safe mode, which leaves plugins out"}


def _usable(ident: str) -> dict:
    if reason := halted():
        raise PluginRefused(reason, _HALTED[reason])
    row = store.installed(ident)
    if not row["enabled"]:
        raise PluginRefused("turned_off", "this plugin is turned off")
    return row


def open_frame(ident: str, base: str) -> dict:
    """The owner opens an installed plugin: a ticket for its files as they were approved."""
    if not _BASE.fullmatch(base) or "/../" in f"{base}/" or "/./" in f"{base}/":
        raise PluginRefused("address_not_usable", "open Nerva at localhost, an IPv4 address or a name; a plugin cannot be "
                                                  "sealed at the address this page is on")
    row = _usable(ident)
    package = store.load(row["digest"])
    ticket = secrets.token_urlsafe(32)
    with _LOCK:
        _TICKETS[ticket] = Frame(ident, package, base)
        for old in sorted(_TICKETS, key=lambda key: _TICKETS[key].made)[:-MAX_TICKETS]:
            del _TICKETS[old]
    return {"path": f"{PREFIX}/{ticket}/shell", "package_sha256": package.digest,
            "granted": [name for name in row.get("asks") or [] if store.granted(row, name)]}


def close_frames(ident: str) -> None:
    with _LOCK:
        for key in [key for key, frame in _TICKETS.items() if frame.plugin == ident]:
            del _TICKETS[key]


def _frame(ticket: str) -> Frame | None:
    if not _TICKET.fullmatch(ticket):
        return None
    with _LOCK:
        frame = _TICKETS.get(ticket)
        if frame is None:
            return None
        if time.monotonic() - frame.made > TICKET_SECONDS:
            del _TICKETS[ticket]
            return None
    try:
        row = _usable(frame.plugin)
    except PluginRefused:
        return None
    return frame if row["digest"] == frame.package.digest else None


def shell_policy(own: str) -> str:
    return (f"default-src 'none'; script-src {_hash(_SHELL_SCRIPT)}; style-src {_hash(_SHELL_STYLE)}; "
            f"frame-src {own}page; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


def page_policy(own: str) -> str:
    return (f"sandbox allow-scripts; default-src 'none'; script-src {own}{SDK_NAME} {own}files/; style-src {own}files/; "
            f"img-src {own}files/; connect-src 'none'; frame-src 'none'; worker-src 'none'; object-src 'none'; "
            "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; "
            "require-trusted-types-for 'script'; trusted-types 'none'")


def is_open(ticket: str) -> bool:
    """Whether *ticket* is that of a frame that is open now."""
    return _frame(ticket) is not None


def serve(ticket: str, what: str) -> Answer | None:
    """What a frame with this ticket may load, or None: every reason looks the same from outside."""
    frame = _frame(ticket)
    if frame is None:
        return None
    own, manifest = f"{frame.base}{PREFIX}/{ticket}/", frame.package.manifest
    title = html.escape(f"Plugin {manifest.name}", quote=True)
    if what == "shell":
        text = (f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{title}</title><style>{_SHELL_STYLE}</style>"
                f"</head><body><script>{_SHELL_SCRIPT}</script></body></html>")
        return Answer(text.encode("utf-8"), "text/html; charset=utf-8", shell_policy(own))
    if what == "page":
        styles = "".join(f'<link rel="stylesheet" href="files/{path}">' for path in manifest.styles)
        scripts = "".join(f'<script src="{path}"></script>' for path in (SDK_NAME, *(f"files/{p}" for p in manifest.scripts)))
        text = (f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{title}</title>"
                f"<meta name=\"viewport\" content=\"width=device-width\">{styles}</head>"
                f"<body><main id=\"plugin\"></main>{scripts}</body></html>")
        return Answer(text.encode("utf-8"), "text/html; charset=utf-8", page_policy(own))
    if what == SDK_NAME:
        return Answer(Path(__file__).with_name(SDK_NAME).read_bytes(), MEDIA_TYPES[".js"], page_policy(own))
    path = what.removeprefix("files/")
    if path == what or path not in frame.package.files:
        return None
    return Answer(frame.package.files[path], MEDIA_TYPES[suffix(path)], page_policy(own))


def read(orch, ident: str, name: str) -> object:
    """One fact for an open plugin, if the owner approved it and has not turned it off."""
    row = _usable(ident)
    if not store.granted(row, name):
        raise PluginRefused("not_granted", "this plugin may not read that")
    if name == "hub.status":
        return {"ready": orch is not None, "agents": len(getattr(orch, "agents", None) or {})}
    if name == "chats.today":
        return {"count": _chats_today(orch)}
    raise PluginRefused("not_granted", "the page answers that itself")


def _chats_today(orch) -> int | None:
    from datetime import UTC, datetime, timedelta

    counter = getattr(getattr(orch, "checkpoints", None), "active_session_count", None)
    return counter((datetime.now(UTC) - timedelta(days=1)).isoformat()) if callable(counter) else None


__all__ = ["MAX_TICKETS", "PREFIX", "SDK_NAME", "TICKET_SECONDS", "Answer", "close_frames", "halted", "open_frame", "page_policy",
           "read", "serve", "shell_policy"]
