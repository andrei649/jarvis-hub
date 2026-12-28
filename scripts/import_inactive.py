"""MCP servers and schedules of another assistant, brought over so that nothing starts (SW-02, H642).

``nerva import apply --only mcp,schedules`` reads the servers of Hermes, Claude Code, Codex and
OpenClaw (``import_sources.servers_of``) and Hermes' ``cron/jobs.json``, and writes Nerva's own two
stores:

* **A server** joins ``mcp.servers`` marked ``imported``: the hub loads and lists it, and
  connects it only when the owner says so (``MCPManager.start`` passes it over). Its variables
  arrive as names without values, its headers not at all, its trust tier is read-only, its
  requests to Nerva are off, and none of its tools is offered until the owner chooses them.
* **A schedule** joins the job store paused, in the write that creates it, with
  ``deliver: []``. The place it delivered to is part of the reason it is paused.

Whatever has no place in Nerva is named in the report, never with its value. A definition that
holds a key where it cannot be taken out, or runs a file of the other installation, stays there
and the report says why. A second run finds what the first one wrote.

The hub keeps its server list in memory and writes it back, so the profile's hub must be
stopped: :func:`exclusive` holds its lock for the length of the import.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

SECTIONS: tuple[str, ...] = ("mcp", "schedules")
SOURCE = "hermes"                      # the one whose schedules are read
#: The file that a report names when the servers in it cannot be read.
SERVER_FILES = {"hermes": "config.yaml", "claude-code": ".claude.json", "codex": "config.toml",
                "openclaw": "openclaw.json"}
MAX_ITEMS = 500
MAX_SERVERS = 128                      # what ``mcp.saved_reload`` reads
_MAX_FILE_BYTES = 1024 * 1024
_MAX_COMMAND = 4096
_MAX_DESTINATION = 300
_MIN_KNOWN = 6                         # a shorter value would be found in ordinary words

UNREADABLE_NAME = "an unreadable name"


class Refused(ValueError):
    """Why nothing at all was imported, in one sentence for a person."""


# ── what may never be written or printed ─────────────────────────────────────

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,79}")
_DIGEST = re.compile(r"(?:@|sha(?:256|512)[:-])[0-9a-fA-F]{40,128}\b")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _opaque(text: str) -> bool:
    """Whether *text* has a long run of letters and digits, as a key in an address has. The
    digest a package or an image is pinned to is not one."""
    text = _DIGEST.sub("", text)
    return bool(_UUID.search(text)) or any(
        re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run) for run in re.findall(r"[A-Za-z0-9]{16,}", text))


class Keys:
    """The keys this Hermes profile is known to hold, and the forms any key is known by."""

    def __init__(self, values: Iterable[str] = ()) -> None:
        self._known: set[str] = set()
        for value in values:
            self.add(value)

    def add(self, value: Any) -> None:
        from agents.core.security.credential_boundary import _forms

        text = _text(value)
        if len(text) >= _MIN_KNOWN:
            self._known.update(_forms(text))
        scheme, _, rest = text.partition(" ")
        if rest and scheme.lower() in ("bearer", "basic", "token"):
            self.add(rest)

    def also(self, other: Keys) -> None:
        """Know the keys of *other* too."""
        self._known |= other._known

    def in_text(self, text: str) -> bool:
        from agents.core.security.key_recognition import keys_in_text
        from agents.core.settings_db import _looks_like_credential

        return (any(known in text for known in self._known) or _looks_like_credential(text)
                or next(keys_in_text(text), None) is not None)

    def name(self, value: Any) -> str:
        """*value* as a name to print: a key typed in the place of a name is not one."""
        text = str(value)
        return text if _NAME.fullmatch(text) and not self.in_text(text) and not _opaque(text) else UNREADABLE_NAME

    def label(self, value: Any, limit: int = 80) -> str:
        """*value* as one printable line, or "" when it holds a key."""
        text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
        if self.in_text(text):
            return ""
        return text if len(text) <= limit else text[:limit - 1] + "…"


# ── reading the other installation ───────────────────────────────────────────


def _read(root: Path, relative: str, limit: int = _MAX_FILE_BYTES) -> str | None:
    """The text of one plain file under *root*, None when it is not there."""
    from scripts.nerva_import import _plain_file, _preview_bytes

    kind = _plain_file(root, relative, max_bytes=limit)
    if kind == "missing":
        return None
    if kind != "file":
        raise ValueError(f"{relative} is {kind.replace('_', ' ')}")
    try:
        return bytes(_preview_bytes(root, relative, limit)).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{relative} is not UTF-8 text") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"{relative} could not be read") from exc


def _config(root: Path) -> dict:
    import yaml

    text = _read(root, "config.yaml")
    try:
        found = yaml.safe_load(text) if text is not None else None
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ValueError("config.yaml could not be read as YAML") from exc
    if found is not None and not isinstance(found, dict):
        raise ValueError("config.yaml is not a list of settings by name")
    return found or {}


def _jobs(root: Path) -> list:
    text = _read(root, "cron/jobs.json")
    if text is None:
        return []
    try:
        found = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("cron/jobs.json could not be read as JSON") from exc
    found = found.get("jobs") if isinstance(found, dict) else found
    if not isinstance(found, list):
        raise ValueError("cron/jobs.json holds no list of jobs")
    return found


def _text(value: Any) -> str:
    """A plain value as text. Anything else is "": a nested YAML value can be endless as text."""
    return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _set(value: Any) -> bool:
    return value not in (None, "", [], {}, False)


def _named_values(root: Path, config: dict) -> Iterator[tuple[str, str]]:
    """Each plain value of ``.env`` and ``config.yaml`` with the name it stands behind."""
    from scripts.nerva_import import _ENV_LINE_RE, _strip_quotes

    with contextlib.suppress(ValueError):
        for line in (_read(root, ".env") or "").splitlines():
            if found := _ENV_LINE_RE.match(line):
                yield found.group(1), _strip_quotes(found.group(2))
    waiting: list[tuple[str, Any]] = [("", config)]
    seen: set[int] = set()                 # a YAML value can repeat, or hold, itself
    while waiting:
        name, value = waiting.pop()
        if not isinstance(value, (dict, list)):
            yield name, _text(value)
        elif id(value) not in seen:
            seen.add(id(value))
            waiting += [(str(k), v) for k, v in value.items()] if isinstance(value, dict) else [(name, v) for v in value]


def keys_of(source: Any) -> Keys:
    """:func:`known_keys` of an install whose own files may be unreadable."""
    from scripts import import_sources

    config, servers = {}, []
    try:
        config, servers = import_sources.servers_of(source)
    except ValueError:
        if source.source == SOURCE:
            with contextlib.suppress(ValueError):
                config = _config(source.root)
    return known_keys(source, config, servers)


def known_keys(source: Any, config: dict, servers: Iterable[tuple[Any, Any]]) -> Keys:
    """The keys in the installation's own files and every value its servers were given."""
    from agents.core.security.key_recognition import MIN_KNOWN, credential_named, is_key
    from scripts.nerva_import import collect_tokens

    keys = Keys(token.value for token in collect_tokens(source))
    for name, value in _named_values(source.root, config):
        if is_key(name, value, min_named=MIN_KNOWN):       # not the word in ``api_key: ollama``
            keys.add(value)
    for _name, server in list(servers)[:MAX_ITEMS]:
        if not isinstance(server, dict):
            continue
        headers, env, oauth = (server.get(field) if isinstance(server.get(field), dict) else {}
                               for field in ("headers", "env", "oauth"))
        for value in (*headers.values(), oauth.get("client_secret") or "",
                      *(v for k, v in env.items() if credential_named(str(k)))):
            keys.add(value)
        with contextlib.suppress(ValueError):
            url = urlsplit(_text(server.get("url")))
            for _param, value in parse_qsl(url.query):
                keys.add(value)
            keys.add(unquote(url.password or ""))
    return keys


def _row(name: str, status: str, reason: str = "", dropped: Iterable[str] = (), **more: Any) -> dict:
    return {"name": name, "status": status, "reason": reason,
            "not_carried_over": list(dict.fromkeys(dropped)), **more}


# ── MCP servers ──────────────────────────────────────────────────────────────

_SERVER_OPTIONS = ("timeout", "connect_timeout", "keepalive_interval", "idle_timeout_seconds",
                   "max_lifetime_seconds", "supports_parallel_tool_calls", "ssl_verify", "client_cert",
                   "client_key", "lazy_connect")


class _Stays(Exception):
    """One definition is not imported; the text says why and holds no value."""


def _address(raw: Any, keys: Keys, dropped: list[str]) -> str:
    from agents.core.mcp.http_transport import validate_mcp_url
    from agents.core.security.key_recognition import is_key

    try:
        parts = urlsplit(_text(raw))
        host = parts.netloc.rpartition("@")[2]
        named = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise _Stays("its address is not a usable web address") from None
    if parts.netloc != host:
        dropped.append("url sign-in")
    dropped += [f"url parameter {keys.name(name)}" for name, _value in named]
    if parts.query and not named:
        dropped.append("url query")
    if parts.fragment:
        dropped.append("url fragment")
    address = urlunsplit((parts.scheme, host, parts.path, "", ""))
    if validate_mcp_url(address) or len(address) > _MAX_COMMAND:
        raise _Stays("its address is not a usable web address")
    if "$" in unquote(address):
        raise _Stays("its address names a variable, which Nerva does not fill in")
    named_key = any(is_key(*piece.partition("=")[::2]) for piece in re.split(r"[/;,]", unquote(parts.path)))
    if named_key or _opaque(unquote(address)) or keys.in_text(address) or keys.in_text(unquote(address)):
        raise _Stays("its address looks like it holds a key; add the server by hand")
    return address


def _given_as_key(argv: list[str]) -> bool:
    """Whether an option whose name says it takes a key is given a plain word: ``--credentials
    swordfish``. The word alone would not show it."""
    from agents.core.security.key_recognition import credential_named, plain_setting

    for at, part in enumerate(argv):
        option, equals, value = part.partition("=")
        if not equals:
            value = argv[at + 1] if at + 1 < len(argv) else ""
        if (option.startswith("-") and credential_named(option) and not plain_setting(option, value)
                and not value.startswith("-") and not re.search(r"[/\\]", value)):
            return True
    return False


def _command(server: dict, keys: Keys) -> str:
    from agents.core.security.credential_boundary import argument_keys

    args = server.get("args")
    args = [] if args is None else args
    if not isinstance(server.get("command"), str) or not isinstance(args, list) or not all(
            isinstance(arg, (str, int, float)) and not isinstance(arg, bool) for arg in args):
        raise _Stays("its command cannot be read")
    argv = [server["command"].strip(), *map(str, args)]
    if any("${" in part for part in argv):
        raise _Stays("its command names a variable, which Nerva does not fill in")
    if argument_keys(argv) or _given_as_key(argv) or any(keys.in_text(part) or _opaque(part) for part in argv):
        raise _Stays("its command line looks like it holds a key; add the server by hand")
    command = shlex.join(argv)
    if len(command) > _MAX_COMMAND:
        raise _Stays(f"its command line is longer than {_MAX_COMMAND} characters")
    return command


def _variables(server: dict, keys: Keys, dropped: list[str]) -> list[str]:
    """The variables' names. The values stay where they are."""
    from agents.core.mcp.catalog import ENV_NAME_RE, _write_refused
    from agents.core.mcp.manage import MAX_SECRETS

    env = server.get("env")
    if not isinstance(env, dict):
        if _set(env):
            dropped.append("env")
        return []
    names = []
    for raw in env:
        name = keys.name(raw)
        if name == UNREADABLE_NAME or not ENV_NAME_RE.match(name) or _write_refused(name) or len(names) >= MAX_SECRETS:
            dropped.append(f"env.{name}")
            continue
        names.append(name)
        dropped.append(f"the value of env.{name}")
    return names


def _tool_filter(server: dict, keys: Keys, dropped: list[str]) -> dict[str, list[str]]:
    from agents.core.mcp.client import tool_patterns_over_bounds

    tools = server.get("tools")
    if tools is None:
        return {}
    if not isinstance(tools, dict):
        raise _Stays("the choice of its tools cannot be read")
    out = {}
    for field, ours in (("include", "tools_allow"), ("exclude", "tools_deny")):
        patterns = tools.get(field)
        patterns = [patterns] if isinstance(patterns, str) else patterns
        if patterns is None:
            continue
        # Read in part, a filter would show a tool that was hidden there.
        if (not isinstance(patterns, list) or not all(isinstance(p, str) and p.strip() for p in patterns)
                or tool_patterns_over_bounds(patterns) or any(keys.in_text(p) for p in patterns)):
            raise _Stays("the choice of its tools cannot be read")
        out[ours] = patterns
    dropped += [f"tools.{keys.name(field)}" for field in tools if field not in ("include", "exclude")]
    return out


def server_row(raw_name: Any, server: Any, keys: Keys, source: str = SOURCE) -> tuple[dict, list[str]]:
    """One server of *source* as a row of ``mcp.servers``, and what of it did not come along."""
    from agents.core.mcp.catalog import NAME_RE
    from agents.core.mcp.client import MCPServer, operational_options
    from agents.core.mcp.http_transport import (
        TRANSPORT_STDIO,
        TRANSPORT_STREAMABLE_HTTP,
        normalize_transport,
    )

    if keys.name(raw_name) == UNREADABLE_NAME and (keys.in_text(str(raw_name)) or _opaque(str(raw_name))):
        raise _Stays("its name looks like a key")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(raw_name)).strip("-")
    if not NAME_RE.match(name):
        raise _Stays("its name is not one Nerva can use: letters, digits, - and _, at most 64")
    if not isinstance(server, dict):
        raise _Stays("it is not a server's settings")
    dropped: list[str] = [] if name == raw_name else ["the spelling of its name"]
    remote = _set(server.get("url"))
    asked = server.get("transport")
    transport = normalize_transport(_text(asked).lower()) if _set(asked) else (
        TRANSPORT_STREAMABLE_HTTP if remote else TRANSPORT_STDIO)
    if transport != (TRANSPORT_STREAMABLE_HTTP if remote else TRANSPORT_STDIO):
        raise _Stays("Nerva does not speak its transport")
    row: dict[str, Any] = {"name": name, "transport": transport, "command": None, "url": None, "cwd": None,
                           "trust": "read-only", "imported": source, "tools_selected": [],
                           "sampling": "off", "elicitation": False}
    used = {"url" if remote else "command", "enabled", "transport", "env", "tools", *_SERVER_OPTIONS}
    if remote:
        row["url"] = _address(server["url"], keys, dropped)
        used |= {"headers", "auth", "oauth"}
        headers = server.get("headers")
        if isinstance(headers, dict):
            dropped += [f"headers.{keys.name(header)}" for header in headers]
        elif _set(headers):
            dropped.append("headers")
        if server.get("auth") == "oauth":
            row["auth"] = "oauth"
        elif _set(server.get("auth")):
            dropped.append("auth")
        pins = server.get("oauth")
        if isinstance(pins, dict):
            kept = {field: pins[field].strip() for field in ("client_id", "scope")
                    if row.get("auth") == "oauth" and isinstance(pins.get(field), str) and pins[field].strip()
                    and len(pins[field]) <= 2048 and pins[field].isprintable() and not keys.in_text(pins[field])}
            row.update({"oauth": kept} if kept else {})
            dropped += [f"oauth.{keys.name(field)}" for field in pins if field not in kept]
        elif _set(pins):
            dropped.append("oauth")
        dropped += [f"env.{keys.name(k)}" for k in server["env"]] if isinstance(server.get("env"), dict) else []
    else:
        row["command"] = _command(server, keys)
        used.add("args")
        cwd = server.get("cwd")
        if isinstance(cwd, str) and Path(cwd).is_absolute() and len(cwd) <= _MAX_COMMAND and not (
                keys.in_text(cwd) or _opaque(cwd)):
            row["cwd"] = cwd
            used.add("cwd")
        if names := _variables(server, keys, dropped):
            row["secret_env"] = names
    row.update(_tool_filter(server, keys, dropped))
    for option in _SERVER_OPTIONS:
        if server.get(option) is None:
            continue
        given = {option: server[option]}
        # The key's path means nothing without its certificate.
        if option == "client_key" and "client_cert" in row:
            given["client_cert"] = server["client_cert"]
        found, refused = operational_options(given, strict=True)
        tls = option in ("ssl_verify", "client_cert", "client_key")
        if refused or (tls and (not remote or keys.in_text(json.dumps(server[option], default=str)))):
            dropped.append(option)
        else:
            row.update(found)
    dropped += [keys.name(field) for field in server if field not in used and _set(server[field])]
    live = MCPServer(name=name, transport=transport, command=row["command"], url=row["url"], cwd=row["cwd"],
                     secret_env=row.get("secret_env"))
    if not remote and live._command_argv() is None:
        raise _Stays("its command line is empty, or holds a shell character (; & | < > ` or a new line)")
    if live.config_findings():
        raise _Stays("its command has a shape that Nerva refuses to start")
    return row, dropped


def _same_target(ours: dict, theirs: dict) -> bool:
    return all((ours.get(field) or None) == (theirs.get(field) or None) for field in ("transport", "command", "url"))


def _left_keys(data_root: Path) -> set[str]:
    """The names of servers the encrypted store still holds something for. A server without a
    definition has none; one that came back under such a name would be handed them."""
    from agents.core.mcp.catalog import _server_of
    from agents.core.secrets import SecretStore

    path = data_root / "security" / "secrets.enc"
    if not path.exists():
        return set()
    try:
        return {server for name in SecretStore(path=path).names() if (server := _server_of(name))}
    except Exception as exc:  # noqa: BLE001 (what it holds is unknown, so no name is safe to use)
        raise ValueError("Nerva's encrypted store could not be read, so no server was added") from exc


class ServerImport:
    def __init__(self, data_root: Path, *, write: Callable[[list], list[str]] | None) -> None:
        self.data_root = data_root
        self.write = write

    def saved(self) -> list:
        from agents.core import settings_db

        if self.write is None and not settings_db.DB_PATH.exists():
            return []
        found, rows = settings_db.read_raw_setting("mcp", "servers", readonly=self.write is None)
        if found and not isinstance(rows, list):
            raise ValueError("Nerva's own list of MCP servers cannot be read; nothing was added to it")
        return list(rows or []) if found else []

    def classify(self, saved: list, servers: Iterable[tuple[Any, Any]], keys: Keys,
                 source: str = SOURCE) -> Iterator[tuple[dict, dict | None]]:
        """Each server as a line of the report and, for a new one, its row of ``mcp.servers``.
        *saved* is Nerva's own list. Nothing is written."""
        by_name = {row["name"]: row for row in saved if isinstance(row, dict) and isinstance(row.get("name"), str)}
        fresh: set[str] = set()
        held = None
        for place, (raw_name, server) in enumerate(servers, start=1):
            label = keys.label(raw_name) or f"server {place}"
            try:
                if place > MAX_ITEMS:
                    raise _Stays(f"only the first {MAX_ITEMS} are read")
                row, dropped = server_row(raw_name, server, keys, source)
                name = row["name"]
                if there := by_name.get(name):
                    same = _same_target(there, row)
                    why = "" if same else ("another server of this name comes before it" if name in fresh else
                                           "Nerva has another server of this name; it was not changed")
                    yield _row(name, "already_there" if same else "conflict", why, dropped), None
                    continue
                if len(saved) + len(fresh) >= MAX_SERVERS:
                    raise _Stays(f"Nerva holds {MAX_SERVERS} servers already")
                if held is None:
                    held = _left_keys(self.data_root)
                if name in held:
                    raise _Stays("Nerva's encrypted store still holds keys for an earlier server of this name; add a server "
                                 "of that name in the MCP panel and remove it, which deletes them, then import again")
            except _Stays as exc:
                yield _row(label, "left_out", str(exc)), None
                continue
            by_name[name] = row
            fresh.add(name)
            yield _row(name, "would_import", "", dropped), row

    def run(self, servers: Iterable[tuple[Any, Any]], keys: Keys, source: str = SOURCE) -> list[dict]:
        from agents.core.mcp.client import new_grant_id

        saved = self.saved()
        out, fresh = [], []
        for line, row in self.classify(saved, servers, keys, source):
            if row is not None and self.write is not None:
                line["status"] = "imported"
                # H150: a name used before starts clean, whatever was approved for it.
                fresh.append({**row, "grant_id": new_grant_id()})
            out.append(line)
        if fresh and self.write is not None and (problems := self.write([*saved, *fresh])):
            for line in out:
                if line["status"] == "imported":
                    line.update(status="failed", reason="; ".join(problems))
        return out


# ── schedules ────────────────────────────────────────────────────────────────

#: Fields that say how a job went, not what it is.
_JOB_HISTORY = frozenset({"created_at", "updated_at", "next_run_at", "last_run_at", "last_status", "last_error",
                          "last_delivery_error", "failure_streak", "monitor_state", "provider_snapshot",
                          "model_snapshot", "paused_at", "paused_reason", "state"})
_JOB_USED = frozenset({"id", "name", "prompt", "schedule", "schedule_display", "repeat", "enabled", "deliver",
                       "origin", "context_from", "reasoning_effort", "enabled_toolsets", "skill", "skills"})
_JOB_FILES = ("script", "monitor_script", "monitor_url", "workdir", "no_agent")
_DAYS = {name: str(at) for at, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}
_MONTHS = {name: str(at) for at, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


def _numbers(field: str, names: dict[str, str]) -> str:
    return re.sub(r"[A-Za-z]+", lambda m: names.get(m.group().lower(), m.group()), field)


def _weekdays(field: str) -> str:
    """A cron weekday field that means the same days in Nerva, whose scheduler counts from
    Monday: a range over Sunday or a step is written out."""
    field = _numbers(field, _DAYS)
    if field in ("*", "?"):
        return "*"
    if re.fullmatch(r"[1-6](?:-[1-6])?(?:,[1-6](?:-[1-6])?)*", field):
        return field
    days: set[int] = set()
    for part in field.split(","):
        match = re.fullmatch(r"(\*|\d)(?:-(\d))?(?:/(\d))?", part)
        if match is None or match.group(3) == "0":
            raise _Stays("its weekdays cannot be read")
        first, last, step = match.groups()
        low, high = (0, 6) if first == "*" else (int(first), int(last or (6 if step else first)))
        if low > 7 or high > 7:
            raise _Stays("its weekdays cannot be read")
        days.update(day % 7 for day in range(low, (high if low <= high else high + 7) + 1, int(step or 1)))
    return "*" if len(days) == 7 else ",".join(map(str, sorted(days)))


def _moment(value: Any, zone: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=zone)


def _schedule_text(job: dict, their_zone: Any, zone: Any, notes: list[str]) -> str:
    """The job's schedule in words Nerva reads the same way, or :class:`_Stays`. *their_zone* is
    None for a Hermes that named none: it went by its computer's clock."""
    schedule = job.get("schedule")
    if str(their_zone) != str(zone) and not (isinstance(schedule, dict) and schedule.get("kind") in ("once", "interval")):
        notes.append(f"Its times were in {their_zone or 'the clock of the computer it was on'}; here they are in {zone}.")
    their_zone = their_zone or zone
    if isinstance(schedule, str):
        return schedule.strip()
    if not isinstance(schedule, dict):
        raise _Stays("it has no schedule")
    kind = schedule.get("kind")
    if kind == "once":
        at = _moment(schedule.get("run_at"), their_zone)
        if at is None:
            raise _Stays("the time it runs once cannot be read")
        return at.isoformat(timespec="seconds")
    if kind == "interval":
        minutes = schedule.get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1:
            raise _Stays("how often it runs cannot be read")
        if minutes == 1440:                # once a day, at the time of day it kept there
            for field in ("next_run_at", "last_run_at", "created_at"):
                if at := _moment(job.get(field) or "", their_zone):
                    at = at.astimezone(zone)
                    return f"{at.minute} {at.hour} * * *"
        return f"every {minutes // 60} hours" if minutes % 60 == 0 else f"every {minutes} minutes"
    if kind != "cron" or not isinstance(schedule.get("expr"), str):
        raise _Stays("its schedule cannot be read")
    fields = schedule["expr"].split()
    if len(fields) != 5:
        raise _Stays("its schedule is not a cron expression of five fields")
    minute, hour, day, month, weekday = fields
    weekday, day = _weekdays(weekday), "*" if day == "?" else day
    if day != "*" and weekday != "*":
        notes.append("There it ran on its day of the month and also on its weekday; here it runs only when both are true.")
    return " ".join((minute, hour, day, _numbers(month, _MONTHS), weekday))


def _destination(job: dict, keys: Keys) -> str:
    """Where the job delivered there, as text for a person. A list of places, a chat's own
    address when it answered where it was made."""
    given = job.get("deliver")
    given = given.split(",") if isinstance(given, str) else given if isinstance(given, list) else [given]
    places = []
    for item in (item for item in given if _set(item.strip() if isinstance(item, str) else item)):
        place, origin = _text(item), job.get("origin")
        parts = [place]
        if place == "origin" and isinstance(origin, dict):
            parts = [_text(origin[field]) for field in ("platform", "chat_id", "thread_id") if _set(origin.get(field))]
            place = f"the chat it was made in ({':'.join(parts)})" if parts else place
        if "" in parts:
            return "a place that is not written as plain text, so it is not shown"
        places.append(place)
    text = ", ".join(places)
    if not text or text == "local":
        return "nowhere (its output stayed in files)"
    shown = keys.label(text, _MAX_DESTINATION)
    if not shown or any(_opaque(place) for place in places):
        return "a place whose address looks like it holds a key, so it is not shown"
    return shown


def _repeat(job: dict, once: bool) -> int | None:
    repeat = job.get("repeat")
    times, done = (repeat.get("times"), repeat.get("completed")) if isinstance(repeat, dict) else (repeat, 0)
    if times in (None, "", 0) or once:
        return None
    if not isinstance(times, int) or isinstance(times, bool):
        raise _Stays("how many times it runs cannot be read")
    left = times - (done if isinstance(done, int) else 0)
    if left < 1:
        raise _Stays("it ran as often as it was asked to")
    return left


def job_fields(job: Any, keys: Keys, *, zone: Any, their_zone: str = "") -> tuple[dict, list[str], str]:
    """One Hermes job as the arguments of ``JobStore.create``, what of it did not come along,
    and where it delivered. Raises :class:`_Stays` for a job that has no place here."""
    from agents.core.autonomy.jobs import (
        MAX_NAME,
        resolve_schedule,
        validate_action,
        validate_options,
    )
    from agents.core.autonomy.jobs_guard import guard_job
    from agents.core.autonomy.nl_schedule import PASSED
    from agents.core.job_toolsets import validate as validate_toolsets
    from agents.core.llm.reasoning_effort import LADDER

    if not isinstance(job, dict):
        raise _Stays("it is not a job's settings")
    files = [field for field in _JOB_FILES if _set(job.get(field))]
    if files:
        raise _Stays("it runs or watches something of the other installation: " + ", ".join(files))
    dropped: list[str] = []
    notes: list[str] = []
    name = " ".join(str(job.get("name") or "").split()) or "Imported job"
    prompt = job.get("prompt")
    if keys.in_text(name) or keys.in_text(str(prompt or "")):
        raise _Stays("its text looks like it holds a key")
    if len(name) > MAX_NAME:
        name = name[:MAX_NAME - 1] + "…"
        dropped.append("the end of its name")
    action = {"type": "ask", "prompt": prompt}
    options: dict[str, Any] = {"deliver": []}
    context = job.get("context_from")
    context = [context] if isinstance(context, str) else context if isinstance(context, list) else []
    if any(str(item).lower() == "self" for item in context):
        options["continuity"] = True
    if any(str(item).lower() != "self" for item in context):
        dropped.append("context_from")
    if job.get("reasoning_effort") in LADDER:
        options["reasoning_effort"] = job["reasoning_effort"]
    elif _set(job.get("reasoning_effort")):
        dropped.append("reasoning_effort")
    if _set(job.get("enabled_toolsets")):
        try:
            validate_toolsets(job["enabled_toolsets"])
            options["enabled_toolsets"] = job["enabled_toolsets"]
        except ValueError:                 # half a list would give another set of tools
            dropped.append("enabled_toolsets")
    dropped += [field for field in ("skills", "skill") if _set(job.get(field))][:1]
    dropped += [keys.name(field) for field in job
                if field not in _JOB_USED and field not in _JOB_HISTORY and _set(job[field])]
    their_place: Any = None
    if their_zone:
        from zoneinfo import ZoneInfo

        try:
            their_place = ZoneInfo(their_zone)
        except (ValueError, OSError, LookupError):
            their_place = None             # not a time zone: the hours are read as they stand
    schedule = _schedule_text(job, their_place, zone, notes)
    try:
        cron, _said = resolve_schedule(schedule, zone=zone)
        once = cron.startswith("@at ")
        if (repeat := _repeat(job, once)) is not None:
            options["repeat"] = repeat
        options = validate_options(options)
        if problems := validate_action(action, options):
            raise ValueError("; ".join(problems))
        guard_job(dict(action), options)
    except ValueError as exc:
        why = keys.label(exc, 300) or "Nerva refuses it"
        raise _Stays(f"it runs once, and {why}" if why.endswith(PASSED) else why) from None
    destination = _destination(job, keys)
    reason = [f"Imported from Hermes and paused. There it delivered to: {destination}.",
              "Here it delivers nowhere: choose where, read what it does, then resume it.", *notes]
    if named := [field for field in dropped if field != "the end of its name"]:
        reason.append(f"Not carried over: {', '.join(named)[:600]}.")
    return ({"name": name, "schedule_text": schedule, "action": action, "options": options,
             "paused_reason": " ".join(reason)}, dropped, destination)


def _identity(job: dict) -> str:
    """The same for the same Hermes job in every copy of its profile. ASCII, as a create key is."""
    known = job.get("id") or [job.get("name"), job.get("prompt"), job.get("schedule")]
    return f"import:{SOURCE}:" + hashlib.sha256(
        json.dumps(known, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _content(fields: dict) -> str:
    kept = {key: fields[key] for key in ("name", "schedule_text", "action", "options")}
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode("utf-8")).hexdigest()


class _JobRecords:
    """What the job store says about earlier imports, read without creating or changing it."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _all(self, query: str, values: tuple = ()) -> list[tuple]:
        if not self.path.is_file():
            return []
        try:
            with contextlib.closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True,
                                                    timeout=5)) as conn:
                return conn.execute(query, values).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []
            raise ValueError("Nerva's job store cannot be read") from exc

    def receipt(self, create_key: str) -> dict | None:
        from agents.core.paths import profile_name

        rows = self._all("SELECT payload_hash, job_id FROM job_create_keys WHERE profile=? AND key_hash=?",
                         (profile_name() or "default", hashlib.sha256(create_key.encode("ascii")).hexdigest()))
        return {"payload_hash": rows[0][0], "job_id": rows[0][1]} if rows else None

    def has(self, job_id: str) -> bool:
        return bool(self._all("SELECT 1 FROM jobs WHERE id=?", (job_id,)))

    def count(self) -> int:
        return (self._all("SELECT COUNT(*) FROM jobs") or [(0,)])[0][0]


def import_jobs(jobs: list, keys: Keys, data_root: Path, *, zone: Any, their_zone: str, apply: bool) -> list[dict]:
    from agents.core.autonomy.jobs import MAX_JOBS, JobStore

    path = data_root / "autonomy" / "jobs.db"
    records = _JobRecords(path)
    store = JobStore(path) if apply and jobs else None
    out: list[dict] = []
    seen: set[str] = set()
    added = 0
    try:
        for place, job in enumerate(jobs, start=1):
            label = (keys.label(job.get("name") or "") if isinstance(job, dict) else "") or f"job {place}"
            try:
                if place > MAX_ITEMS:
                    raise _Stays(f"only the first {MAX_ITEMS} are read")
                fields, dropped, destination = job_fields(job, keys, zone=zone, their_zone=their_zone)
                key, content = _identity(job), _content(fields)
                if key in seen:
                    raise _Stays("another job in the file has the same id")
                seen.add(key)
                receipt = store.create_receipt(key) if store else records.receipt(key)
                there = receipt is not None and (store.get(receipt["job_id"]) is not None if store
                                                 else records.has(receipt["job_id"]))
                if there:
                    changed = receipt["payload_hash"] != content
                    out.append(_row(label, "already_there", "it changed in Hermes since; the imported one was not changed"
                                    if changed else "", dropped, delivered_to=destination))
                    continue
                if store is None:
                    if records.count() + added >= MAX_JOBS:
                        raise _Stays(f"the store holds {MAX_JOBS} jobs; delete one first")
                else:
                    if receipt is not None:       # the owner deleted it since and asks for it again
                        store.forget_create(key, receipt["job_id"])
                    try:
                        store.create(**fields, create_key=key, payload_hash=content)
                    except ValueError as exc:
                        raise _Stays(keys.label(exc, 300) or "Nerva refuses it") from None
                added += 1
            except _Stays as exc:
                out.append(_row(label, "left_out", str(exc)))
                continue
            out.append(_row(label, "imported" if store else "would_import", "", dropped, delivered_to=destination))
    finally:
        if store is not None:
            store.close()
    return out


# ── both ─────────────────────────────────────────────────────────────────────


def _zone(readonly: bool) -> Any:
    """The hub's own time zone. A plan reads it without creating the settings store."""
    from zoneinfo import ZoneInfo

    from agents.core import settings_db
    from agents.core.autonomy import schedule_timezone as zones

    if not readonly:
        return zones.app_schedule_timezone()
    found, value = (settings_db.read_raw_setting("general", "timezone", readonly=True)
                    if settings_db.DB_PATH.exists() else (False, None))
    name = value if found and isinstance(value, str) else zones.APP_TIMEZONE_DEFAULT
    return ZoneInfo(zones._ZONE_ALIASES.get(name, name))


def wanted(sections: Iterable[str]) -> list[str]:
    return [name for name in SECTIONS if name in sections]


def _check_store(data_root: Path) -> None:
    from agents.core import settings_db

    if settings_db.DB_PATH.absolute() != (data_root / "settings.db").absolute():
        raise Refused("this process has the settings of another folder open; run the import on its own, as `nerva "
                      "import`, for the profile you mean")


@contextlib.contextmanager
def exclusive(data_root: Path, sections: Iterable[str]) -> Iterator[None]:
    """Hold the profile for an import of these sections, or :class:`Refused` before anything
    is written: its hub runs, a stop is engaged, or the settings open here are another one's."""
    if not wanted(sections):
        yield
        return
    from agents.core import estop, install_identity
    from agents.core.security.capability import KillSwitch

    _check_store(data_root)
    if estop.is_engaged():
        raise Refused("the emergency stop is engaged, so nothing was imported; `nerva estop resume` lifts it")
    kill = KillSwitch(data_root / "kill_switch.json")
    if any(kill.is_halted(scope) for scope in ("mcp", "jobs", "import")):
        raise Refused("the kill switch is engaged, so nothing was imported; release it first")
    data_root.mkdir(parents=True, exist_ok=True)
    hold = install_identity.exclusive_root(data_root)
    try:
        hold.__enter__()
    except RuntimeError as exc:
        if not isinstance(exc, install_identity.HubAlreadyRunning):
            raise Refused(f"this profile's folder could not be held for the import: {exc}") from None
        raise Refused("the hub of this profile is running, and it would write its own list over the imported servers. "
                      "Stop it, then run the same command; nothing was imported") from None
    try:
        yield
    finally:
        hold.__exit__(None, None, None)


def _write_servers(rows: list) -> list[str]:
    """``nerva config set``'s own guarded write: the administrator's pins, the checks, the
    lock every writer waits for and the audit log. The lines that say why not, or []."""
    from types import SimpleNamespace

    from agents.cli.nerva import _write_setting
    from agents.core import settings_db

    if errors := settings_db.validate_category("mcp", {"servers": rows}):
        return errors
    return _write_setting(settings_db, "mcp.servers", "mcp", "servers", rows, SimpleNamespace())


def run(source: Any, data_root: Path, sections: Iterable[str], *, apply: bool) -> dict[str, list[dict]]:
    """The rows of the report for *sections* of one detected install. A plan writes nothing."""
    from scripts import import_sources

    chosen = wanted(sections)
    _check_store(data_root)
    out: dict[str, list[dict]] = {}
    unreadable, config, servers = "", {}, []
    try:
        config, servers = import_sources.servers_of(source)
    except ValueError as exc:
        unreadable = str(exc)
        if source.source == SOURCE:            # its schedules can still be read
            with contextlib.suppress(ValueError):
                config = _config(source.root)
    keys = known_keys(source, config, servers)
    if "mcp" in chosen:
        try:
            if unreadable:
                raise ValueError(unreadable)
            out["mcp"] = ServerImport(data_root, write=_write_servers if apply else None).run(servers, keys, source.source)
        except ValueError as exc:
            out["mcp"] = [_row(SERVER_FILES[source.source], "failed", str(exc))]
    if "schedules" in chosen and source.source != SOURCE:
        out["schedules"] = [_row(f"of {source.source}", "left_out", "only a Hermes folder is read for these")]
    elif "schedules" in chosen:
        zone_name = config.get("timezone")
        try:
            out["schedules"] = import_jobs(_jobs(source.root), keys, data_root, zone=_zone(not apply), apply=apply,
                                           their_zone=zone_name if isinstance(zone_name, str) else "")
        except ValueError as exc:
            out["schedules"] = [_row("cron/jobs.json", "failed", str(exc))]
    return out


_SAID = {"would_import": "would be imported", "imported": "imported", "already_there": "already in Nerva",
         "conflict": "not imported", "left_out": "not imported", "failed": "not imported"}


def report_lines(reports: list[dict]) -> list[str]:
    """What a person has to know about each server and schedule, a line for each."""
    out = []
    active = {"mcp": "not connected", "schedules": "paused, delivers nowhere"}
    for section, noun in (("mcp", "MCP server"), ("schedules", "schedule")):
        for row in (row for report in reports for row in report["sections"].get(section) or []):
            said = _SAID[row["status"]] + (f", {active[section]}" if row["status"] == "imported" else "")
            out.append(f"  {noun} {row['name']}: {said}" + (f" ({row['reason']})" if row["reason"] else ""))
            if row.get("delivered_to"):
                out.append(f"    delivered there to: {row['delivered_to']}")
            if row["not_carried_over"]:
                out.append(f"    not carried over: {', '.join(row['not_carried_over'])}")
    return out


def failed(reports: list[dict]) -> bool:
    return any(row["status"] == "failed" for report in reports for name in SECTIONS
               for row in report["sections"].get(name) or [])


def left_line(reports: list[dict]) -> str:
    """One line on the servers and schedules of an install when the person named neither, or ""."""
    counts = {name: sum(report.get("inactive_left_behind", {}).get(name, 0) for report in reports) for name in SECTIONS}
    found = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((counts["mcp"], "MCP server"),
                                                                   (counts["schedules"], "schedule")) if n]
    if not found:
        return ""
    return (f"  ({' and '.join(found)} left behind. To bring them over switched off, stop the hub and run the same "
            "command with --only mcp,schedules)")


def count(source: Any) -> dict[str, int]:
    """How many servers and schedules an install has, for :func:`left_line`."""
    from scripts import import_sources

    out = dict.fromkeys(SECTIONS, 0)
    with contextlib.suppress(ValueError):
        out["mcp"] = len(import_sources.servers_of(source)[1])
    if source.source == SOURCE:
        with contextlib.suppress(ValueError):
            out["schedules"] = len(_jobs(source.root))
    return out


__all__ = ["SECTIONS", "Keys", "Refused", "count", "exclusive", "failed", "keys_of", "left_line", "report_lines", "run", "wanted"]
