"""declared_env.py — variables a saved MCP server entry declares in the clear (H502).

``mcp.servers`` can be written without the MCP page: ``nerva config set``, the settings route,
a restored backup, a hand edit. Such an entry may carry ``env: {NAME: value}``, the usual form
in other programs. The hub keeps a server's values in its encrypted store and only their names
in the entry (``secret_env``), and it used to leave such a block out without a word: the server
started without its key, and the next save erased the key from the settings.

Now a declared variable has two ends, and both come before the server is started:

* **moved** — at start the hub stores each value it may keep under the server's own name in the
  encrypted store, names it in ``secret_env`` and takes it out of the settings
  (:func:`settle`). The store is written, and read back, before the settings lose the value.
* **refused** — what cannot be moved (a name a server may not set, a value that is no plain
  text, another value already stored, a store that cannot be written) stays in the entry as it
  was, the server is not started (``env_not_delivered``), and :func:`why_held` says which
  variable and why. The owner types it under the server's keys, or removes it there.

An ``env`` with an ``origin`` is the catalog's own list of plain settings and is handed over as
it is. The values never reach a log line, an audit row or an answer; the names do.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("jarvis.mcp.declared_env")

REASON = "env_not_delivered"
#: The one row of a declaration that is no list of names (``env: "KEY=value"``).
WHOLE = "env"
_REFERENCE = re.compile(r"\$\{[^}]*\}|^%[^%\s]+%$|^\$[A-Za-z_]\w*$")

UNREADABLE = "it is not a list of names with one text value each"
_REMOTE = "a remote server has no environment; its key goes in a header"
_WAITING = "it waits for the hub's next start, which moves it to the encrypted store"
_OTHER = "another value is stored for it"
_STORE = "the encrypted store could not be written"
MANAGED = "the administrator's configuration declares it, and Nerva does not change that file"


def declared(row: dict) -> Any:
    """The variables *row* declares that the loader may not hand over as they are; None: none."""
    env = row.get("env")
    if env is None or env == {}:
        return None
    origin = row.get("origin")
    if (isinstance(origin, dict) and origin and isinstance(env, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
        return None                                  # the catalog's own plain settings
    return env


def _text(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)                            # PORT: 8080
    return value if isinstance(value, str) else None


def _problem(name: Any, value: Any) -> str | None:
    """Why this variable cannot be kept for a server, whatever the server; None: it can."""
    from agents.core.env_config import names_secret
    from agents.core.mcp.catalog import ENV_NAME_RE, _write_refused
    from agents.core.mcp.manage import MAX_SECRET_CHARS
    from agents.core.secret_refs import HOLDS_THE_VALUE

    if not isinstance(name, str) or not ENV_NAME_RE.match(name):
        return "that is not the name of a variable"
    if _write_refused(name):
        return "that variable may not be set for a server"
    text = _text(value)
    if text is None or not text.strip() or any(c in text for c in "\r\n\x00"):
        return "its value is not one line of text"
    if len(text) > MAX_SECRET_CHARS:
        return f"its value is longer than {MAX_SECRET_CHARS} characters"
    if names_secret(text):
        return HOLDS_THE_VALUE
    if _REFERENCE.search(text):
        return "its value names another variable, which Nerva does not fill in"
    return None


def names(env: Any) -> list[str]:
    return [str(name)[:128] for name in env] if isinstance(env, dict) and env else [WHOLE]


def why_held(srv: Any) -> list[dict[str, str]]:
    """``{"name", "why"}`` for each variable that keeps *srv* from starting."""
    env = getattr(srv, "declared_env", None)
    if env is None:
        return []
    if not isinstance(env, dict):
        return [{"name": WHOLE, "why": UNREADABLE}]
    said = getattr(srv, "declared_why", None) or {}
    remote = srv.transport != "stdio"
    return [{"name": str(name)[:128],
             "why": _REMOTE if remote else said.get(name) or _problem(name, value) or _WAITING}
            for name, value in env.items()]


def without(env: Any, answered: set[str]) -> Any:
    """What is left of *env* once the owner typed or removed *answered*; None: nothing."""
    if not isinstance(env, dict):
        return None if WHOLE in answered else env
    return {name: value for name, value in env.items() if name not in answered} or None


def _move_row(row: dict) -> tuple[dict, list[str], dict[str, str]]:
    """``(row, names moved, {name: why it stays})`` for one entry that declares variables."""
    from agents.core.mcp.catalog import NAME_RE, read_secret, store_secrets
    from agents.core.mcp.http_transport import TRANSPORT_STDIO, normalize_transport
    from agents.core.mcp.manage import MAX_SECRETS

    env, server = row["env"], row.get("name")
    if not isinstance(env, dict) or normalize_transport(row.get("transport", "stdio")) != TRANSPORT_STDIO:
        return row, [], {}
    if not isinstance(server, str) or not NAME_RE.fullmatch(server):
        return row, [], dict.fromkeys(env, "keys are kept for a server named with letters, digits, - and _ "
                                           "only: remove this one and add it again under such a name")
    held = row.get("secret_env")
    held = [n for n in held if isinstance(n, str)] if isinstance(held, list) else []
    ready: dict[str, str] = {}
    stays: dict[str, str] = {}
    for name, value in env.items():
        text = _text(value)
        if _problem(name, value) is not None:
            continue                                 # why_held says it from the value itself
        if (stored := read_secret(server, name)) and stored != text:
            # Named in this row or not: an old copy of the settings names no key it did not have yet.
            stays[name] = _OTHER
        elif len({*held, *ready, name}) > MAX_SECRETS:
            stays[name] = f"at most {MAX_SECRETS} keys for one server"
        else:
            ready[name] = text
    if ready:
        try:
            store_secrets(server, ready)
            unread = [name for name, text in ready.items() if read_secret(server, name) != text]
        except Exception as exc:
            logger.warning("MCP server %s: its declared variables stay in the settings (type=%s)",
                           server, type(exc).__name__)
            unread = list(ready)
        for name in unread:
            stays[name] = _STORE
            ready.pop(name)
    if not ready:
        return row, [], stays
    left = {name: value for name, value in env.items() if name not in ready}
    moved = {key: value for key, value in row.items() if key != "env"}
    moved["secret_env"] = list(dict.fromkeys([*held, *ready]))
    if left:
        moved["env"] = left
    return moved, sorted(ready), stays


def settle(rows: list, *, save: Callable[[list], Any], audit: Any = None) -> tuple[list, dict[str, dict[str, str]]]:
    """Move what the saved *rows* declare in the clear. Answers the rows to load and, per
    server, why a variable stays where it is. Does nothing for a list that declares none."""
    from agents.core.managed_scope import ANY, ManagedRefused, check_setting_write

    waiting = [n for n, row in enumerate(rows) if isinstance(row, dict) and declared(row) is not None]
    if not waiting:
        return rows, {}
    out, why, moved = list(rows), {}, {}
    try:
        check_setting_write("mcp", "servers", ANY)
    except ManagedRefused:
        for n in waiting:
            if isinstance(rows[n]["env"], dict):
                why[str(rows[n].get("name"))] = dict.fromkeys(rows[n]["env"], MANAGED)
        return rows, why
    for n in waiting:
        out[n], done, stays = _move_row(rows[n])
        label = str(rows[n].get("name"))
        if stays:
            why[label] = stays
        if done:
            moved[label] = done
    if moved:
        try:
            save(out)
        except Exception as exc:
            # The store has the values and the settings still do: the next start tries again.
            logger.warning("MCP servers: moved variables are still in the settings too (type=%s)",
                           type(exc).__name__)
        for label, done in moved.items():
            logger.info("MCP server %s: %d declared variable(s) moved to the encrypted store", label, len(done))
            if callable(getattr(audit, "record", None)):
                try:
                    audit.record(actor="hub", action="mcp.env_moved", cause="mcp.boot",
                                 why=f"variables declared in the settings for the MCP server {label} are now "
                                     "kept in the encrypted store",
                                 metadata={"server": label, "names": done})
                except Exception:
                    logger.warning("MCP mcp.env_moved intent projection failed", exc_info=True)
    return out, why
