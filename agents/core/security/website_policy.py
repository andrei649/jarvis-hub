"""H492 owner website refusals for URL-taking tools.

H645: the same refusal for a terminal command that names a refused website
(:func:`command_refusal`), checked by the terminal runner and its transports.

Matching and bounded shared-file parsing are adapted from pinned Hermes Agent
``tools/website_policy.py`` (Nous Research, MIT); see website_policy.LICENSE.
An enabled policy that cannot be read refuses the request instead of disappearing.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import logging
import os
import re
import stat
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from agents.core import settings_db
from agents.core.env_config import env_str
from agents.core.paths import data_root

logger = logging.getLogger("jarvis.security.website_policy")

_DEFAULT = {"enabled": False, "domains": [], "shared_files": []}
_CACHE_SECONDS = 30.0
_MAX_DOMAINS = 256
_MAX_FILES = 16
_MAX_RULES = 1024
_MAX_FILE_BYTES = 256 * 1024
_MAX_PATH_CHARS = 1024
_RULE_CHARS = re.compile(r"^[a-z0-9*?._!\[\]-]+$")
_cache_lock = threading.Lock()
_refresh_lock = threading.Lock()
_cache_epoch = 0
_cache: dict[str, tuple[float, bool, tuple[str, ...]]] = {}
_known_stores: set[str] = set()
_known_rows: set[str] = set()


class WebsitePolicyError(ValueError):
    """The owner's enabled policy is unavailable or malformed."""


def invalidate_cache() -> None:
    """Discard cached owner rules after a settings write or in an isolated test."""
    global _cache_epoch
    with _cache_lock:
        _cache_epoch += 1
        _cache.clear()


def _rule(raw: str) -> str:
    if type(raw) is not str or not raw.strip() or len(raw) > 1024:
        raise WebsitePolicyError("invalid website rule")
    text = raw.strip().lower()
    if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in text):
        raise WebsitePolicyError("invalid website rule")
    if "://" in text:
        try:
            parsed = urlsplit(text)
            authority = parsed.netloc
        except ValueError as exc:
            raise WebsitePolicyError("invalid website rule") from exc
        if parsed.scheme not in {"http", "https"}:
            raise WebsitePolicyError("invalid website rule")
    else:
        # A bare host is a glob: '?' belongs to the hostname, not a URL query.
        authority = text.removeprefix("//").split("/", 1)[0]
    if not authority or "@" in authority:
        raise WebsitePolicyError("invalid website rule")
    if authority.startswith("[") and ":" in authority.split("]", 1)[0]:
        close = authority.find("]")
        if close < 0:
            raise WebsitePolicyError("invalid website rule")
        host = authority[1:close]
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise WebsitePolicyError("invalid website rule") from exc
        suffix = authority[close + 1:]
        if suffix and (not suffix.startswith(":") or not suffix[1:].isdigit()):
            raise WebsitePolicyError("invalid website rule")
        return str(ipaddress.IPv6Address(host))
    if authority.count(":") > 1:
        try:
            return str(ipaddress.IPv6Address(authority))
        except ValueError as exc:
            raise WebsitePolicyError("invalid website rule") from exc
    host = authority
    if ":" in host:
        host, separator, port = host.rpartition(":")
        if not separator or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise WebsitePolicyError("invalid website rule")
    host = host.rstrip(".")
    if not host or len(host) > 253:
        raise WebsitePolicyError("invalid website rule")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        labels = [label if any(marker in label for marker in "*?[]")
                  else label.encode("idna").decode("ascii")
                  for label in host.split(".")]
    except UnicodeError as exc:
        raise WebsitePolicyError("invalid website rule") from exc
    canonical = ".".join(labels)
    if (not canonical or len(canonical) > 253 or ".." in canonical
            or not _RULE_CHARS.fullmatch(canonical)):
        raise WebsitePolicyError("invalid website rule")
    return canonical


def configuration_problem(value: object) -> str | None:
    """Validate the JSON setting before an admin settings write persists it."""
    if type(value) is not dict or set(value) - set(_DEFAULT):
        return "website_blocklist: expected enabled, domains and shared_files"
    enabled = value.get("enabled", False)
    domains = value.get("domains", [])
    files = value.get("shared_files", [])
    if type(enabled) is not bool or type(domains) is not list or type(files) is not list:
        return "website_blocklist: enabled must be boolean and domains/shared_files must be lists"
    if len(domains) > _MAX_DOMAINS or len(files) > _MAX_FILES:
        return "website_blocklist: too many domains or shared files"
    try:
        for domain in domains:
            _rule(domain)
    except WebsitePolicyError:
        return "website_blocklist: invalid domain rule"
    for file in files:
        if (type(file) is not str or not file.strip() or len(file) > _MAX_PATH_CHARS
                or any(ord(char) < 32 or ord(char) == 127 for char in file)):
            return "website_blocklist: invalid shared file path"
    return None


def _profile_key() -> str:
    return str(settings_db.DB_PATH.absolute()) + "|" + str(data_root().resolve())


def _shared_path(value: str) -> Path:
    candidate = Path(value).expanduser()
    return candidate if candidate.is_absolute() else data_root() / candidate


def _file_rules(filename: str) -> list[str]:
    path = _shared_path(filename)
    if path.is_dir():
        raise WebsitePolicyError("shared website list is not a regular file")
    # O_NONBLOCK and O_CLOEXEC are Unix-only; without NONBLOCK a FIFO would hang the open,
    # so on Windows (no FIFOs) the plain read-only open is the same safe choice.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    try:
        details = os.fstat(fd)
        if not stat.S_ISREG(details.st_mode):
            raise WebsitePolicyError("shared website list is not a regular file")
        if details.st_size > _MAX_FILE_BYTES:
            raise WebsitePolicyError("shared website list exceeds size bound")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(_MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > _MAX_FILE_BYTES:
        raise WebsitePolicyError("shared website list exceeds size bound")
    rules = []
    for line in raw.decode("utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        rules.append(_rule(line))
        if len(rules) > _MAX_RULES:
            raise WebsitePolicyError("shared website list exceeds rule bound")
    return rules


def _owner_rules() -> tuple[bool, tuple[str, ...]]:
    # A fresh profile has no owner policy. Once this process has seen its store,
    # disappearance is unavailable; the guard never re-seeds it on a URL check.
    key = _profile_key()
    try:
        settings_db.DB_PATH.lstat()
    except FileNotFoundError as exc:
        with _cache_lock:
            if key in _known_stores:
                raise WebsitePolicyError("known settings store disappeared") from exc
        return False, ()
    now = time.monotonic()
    with _cache_lock:
        _known_stores.add(key)
        saved = _cache.get(key)
        if saved is not None and now - saved[0] < _CACHE_SECONDS:
            return saved[1], saved[2]
    with _refresh_lock:
        now = time.monotonic()
        with _cache_lock:
            saved = _cache.get(key)
            if saved is not None and now - saved[0] < _CACHE_SECONDS:
                return saved[1], saved[2]
            epoch = _cache_epoch
        found, value = settings_db.read_setting("security", "website_blocklist", readonly=True)
        with _cache_lock:
            if found:
                _known_rows.add(key)
            elif key in _known_rows:
                raise WebsitePolicyError("known website policy row disappeared")
        policy = value if found else _DEFAULT
        problem = configuration_problem(policy)
        if problem:
            raise WebsitePolicyError(problem)
        enabled = policy.get("enabled", False)
        rules: list[str] = []
        if enabled:
            rules.extend(_rule(item) for item in policy.get("domains", []))
            for filename in policy.get("shared_files", []):
                rules.extend(_file_rules(filename))
                if len(rules) > _MAX_RULES:
                    raise WebsitePolicyError("website list exceeds rule bound")
        result = enabled, tuple(dict.fromkeys(rules))
        with _cache_lock:
            if _cache_epoch == epoch:
                _cache[key] = (now, *result)
                if len(_cache) > 16:
                    _cache.pop(next(iter(_cache)))
        return result


def _env_rules() -> tuple[str, ...]:
    rules = []
    # Through env_config, like web_providers._blocked_entries reads the same variable, so the
    # NERVA_ spelling (RB-2) reaches both readers alike.
    for item in env_str("JARVIS_WEB_BLOCKED_DOMAINS", "").split(","):
        if not item.strip():
            continue
        try:
            rules.append(_rule(item.lstrip("*.") if item.startswith("*.") else item))
        except WebsitePolicyError:
            logger.warning("Ignoring unusable legacy website blocklist entry")
    return tuple(dict.fromkeys(rules))


def _host(value: str) -> str:
    try:
        parsed = urlsplit(value if "://" in value else "//" + value)
        host = parsed.hostname or ""
        try:
            return str(ipaddress.ip_address(host))
        except ValueError:
            pass
        return host.encode("idna").decode("ascii").lower().rstrip(".")
    except (ValueError, UnicodeError):
        return ""


def _matches(host: str, rule: str) -> bool:
    if any(marker in rule for marker in "*?["):
        return fnmatch.fnmatchcase(host, rule)
    return host == rule or host.endswith("." + rule)


def website_refusal(value: str | None = None) -> str | None:
    """None, ``website_blocked`` or ``website_policy_unavailable``.

    No target checks only policy readiness, for web search before a query leaves.
    The legacy environment list remains effective even when the JSON row is off.
    """
    try:
        _enabled, owner_rules = _owner_rules()
    except Exception as exc:
        logger.warning("Owner website policy unavailable (%s)", type(exc).__name__)
        return "website_policy_unavailable"
    if value is None:
        return None
    host = _host(value)
    if host and any(_matches(host, rule) for rule in (*owner_rules, *_env_rules())):
        return "website_blocked"
    return None


# H645: a website written on a command line a child process is about to run. Two forms are
# read and nothing else: a ``scheme://host`` URL (any scheme, anywhere in an argument, an
# inline script's string literal or another URL included) and a ``user@host:path``
# scp/rsync/git target (its host may be an IPv6 address in brackets).
_COMMAND_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}://([^\s'\"<>`|;&/?#]*)")
_COMMAND_SCP = re.compile(
    r"(?:^|(?<=[\s'\"=(]))[A-Za-z0-9._-]+@(\[[0-9A-Za-z:.%]+\]|[^\s/:@\\'\"]+):")
# A host name holds letters, digits, '.', '-', '_' and non-ASCII (IDN) characters. Any other
# character ends one: the shell syntax around a URL (')', '$(', '!'), a curl glob's braces and
# comma, '@' and ':'. Each name an authority holds is read on its own.
_HOST_NAME = re.compile(r"[A-Za-z0-9._\-\u0080-\U0010ffff]+")


def _names(authority: str) -> list[str]:
    """The authority whole, then each host name in it, as written and percent-decoded
    (curl decodes a percent-encoded host name before it connects)."""
    readings: list[str] = []
    for spelling in dict.fromkeys((authority, unquote(authority))):
        readings.append(spelling)
        readings.extend(_HOST_NAME.findall(spelling))
    return readings


def _command_hosts(text: str) -> set[str]:
    readings: list[str] = []
    position = 0
    while (match := _COMMAND_URL.search(text, position)) is not None:
        authority = match.group(1)
        # Readings of one URL's authority, all checked: the standard parser's (the host after
        # the last '@'), the authority cut at a backslash, as browsers and some clients read
        # it, and every host name in it. A parser difference or the shell syntax around a URL
        # cannot hide a host.
        readings.append(authority.split("\\", 1)[0])
        readings.extend(_names(authority))
        # One argument can hold a URL after another ('https://a.example,https://b.example/'):
        # the search resumes right after this URL's '://'.
        position = match.start(1)
    for match in _COMMAND_SCP.finditer(text):
        readings.extend(_names(match.group(1)))
    return {host for host in map(_host, dict.fromkeys(readings)) if host}


def _refuses(hosts: set[str], rules: Sequence[str]) -> bool:
    """True when a rule matches one of ``hosts``, decided as :func:`_matches` decides it.

    A rule without a glob marker is looked up in a set for the host and for each parent
    name, so a command that names many hosts costs one pass, not hosts times rules.
    """
    names = frozenset(rule for rule in rules if not any(marker in rule for marker in "*?["))
    globs = [rule for rule in rules if rule not in names]
    for host in hosts:
        if host in names or any(fnmatch.fnmatchcase(host, rule) for rule in globs):
            return True
        dot = host.find(".")
        while dot >= 0:
            if host[dot + 1:] in names:
                return True
            dot = host.find(".", dot + 1)
    return False


def command_refusal(command: str | Sequence[str]) -> str | None:
    """H645: the owner's website refusal for a command a child process is about to run.

    ``None`` when the command line names no website, or only websites the owner allows.
    ``website_blocked`` when it names a refused one; ``website_policy_unavailable`` when
    it names any website while the enabled policy cannot be read. A command that names no
    website never reads the policy.

    Only two forms written on the command line are read: a ``scheme://host`` URL and a
    ``user@host:path`` target. A host written without a scheme (``curl example.com``), the
    host argument of ssh, nc or ping, a ``host:path`` target without a user, and any
    address the shell or the program assembles (quotes, variables, globbing, a file, a
    redirect) are not seen, so this narrows an approved command and is not a network
    boundary. A command that only mentions a refused URL as text is refused all the same.
    """
    parts = [command] if isinstance(command, str) else [str(item) for item in command or ()]
    hosts: set[str] = set()
    for part in parts:
        hosts |= _command_hosts(part)
    if not hosts:
        return None
    try:
        _enabled, owner_rules = _owner_rules()
    except Exception as exc:
        logger.warning("Owner website policy unavailable (%s)", type(exc).__name__)
        return "website_policy_unavailable"
    if _refuses(hosts, (*owner_rules, *_env_rules())):
        return "website_blocked"
    # The URL tools also ask web_providers.blocked_host, which reads a
    # JARVIS_WEB_BLOCKED_DOMAINS address in any spelling (167838211, 0xa010203 and
    # ::ffff:10.1.2.3 are 10.1.2.3); blocked_hosts is its list check for many hosts at once.
    try:
        from agents.core.plugins.web_providers import blocked_hosts

        if blocked_hosts(hosts):
            return "website_blocked"
    except Exception as exc:
        logger.warning("Website block list unavailable (%s)", type(exc).__name__)
        return "website_policy_unavailable"
    return None
