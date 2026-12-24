"""H493: which text a local process would be given is a key, by its name or its form.

The credential boundary asks this in two places: before it starts a local MCP server (its
environment and the arguments of its command), and when it collects the values that a
script or a command may not spell out. A value is a key when one of these holds:

* the name it stands behind says so (``SERVICE_API_KEY=…``, ``--token …``, an
  ``Authorization:`` header, ``?api_key=…`` in an address, ``{"apiKey": "…"}``). A name that
  *ends* in what it is (``…_KEY``, ``…_TOKEN``, ``…_PASSWORD``) is taken at its word; one that only
  contains such a word (``REPO_AUTH``) counts when the value mixes letters and digits, and not
  when the name goes on to say something else (``AUTH_TYPE``, ``SESSION_TITLE_MODEL``,
  ``CLIENT_ID``). A key of a table (``SORT_KEY``) or a ``SESSION`` may be an ordinary word, so
  only a long mixed value counts there;
* it is the password in ``scheme://user:password@host``, or the long random part of an address
  that is itself the secret (a webhook).

A path, a plain address, a switch, a count and a ``${PLACEHOLDER}`` are not keys. What is known
only by a vendor's format, or because the hub holds it, is the caller's check. A key behind a
one-letter option or no name at all has nothing here to be recognised by.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from urllib.parse import parse_qsl, unquote, urlsplit

#: The shortest value taken for a key where its name is taken at its word, elsewhere, and where
#: the name may as well stand before an ordinary word.
MIN_NAMED, MIN_KNOWN, MIN_LONG = 4, 8, 16

#: Name parts, on top of ``SECRET_ENV_SUBSTRINGS``, that say a variable is a credential.
_CREDENTIAL_WORDS = frozenset({"PASS", "PAT", "PWD", "PW", "PASSPHRASE", "CRED", "CREDS", "COOKIE",
                               "SESSION", "PRIVATE", "SIGNING", "JWT", "BEARER"})
_KEY_ENDINGS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "PASS", "_PAT", "CREDENTIAL", "PASSPHRASE",
                "_PWD", "_PW", "_JWT", "_BEARER")
#: Words that only contain one of those.
_FALSE_FRIENDS = re.compile(r"AUTHOR(?!I)|KEYBOARD|KEYWORD|KEYCLOAK|TOKENIZ[A-Z]*|MONKEY|TURKEY|HOTKEY")
#: A last word that says the value is something else about the credential.
_DESCRIBED = frozenset({
    "PATH", "DIR", "FILE", "FOLDER", "ROOT", "HOME", "URL", "URI", "ENDPOINT", "HOST", "PORT", "ADDRESS",
    "DOMAIN", "ISSUER", "TYPE", "MODE", "METHOD", "SCHEME", "FORMAT", "ALGORITHM", "ALG", "MODEL", "NAME",
    "TITLE", "VERSION", "BACKEND", "PROVIDER", "REGION", "SCOPE", "SCOPES", "LANGUAGE", "LANG",
    "PREFIX", "SUFFIX", "AUDIENCE", "LABEL", "USER", "USERNAME", "EMAIL"})
#: Names of a thing that everybody may read. Not every ``…_ID``: a session's or a Vault role's is a key.
_PUBLIC_ID = re.compile(r"(?:\A|_)(?:CLIENT|KEY|APP|TENANT|USER|ACCOUNT|PROJECT|ORG|TEAM)_ID\Z")
#: Names that are as often an ordinary word (a column, a tmux session) as a key.
_MAYBE_A_WORD = re.compile(r"(?:\A|_)(?:SORT|PARTITION|CACHE|PRIMARY|FOREIGN|ROUTING|GROUP|INDEX|ROW|UNIQUE)_KEY\Z"
                           r"|(?:\A|_)SESSION(?:_ID)?\Z")
#: Name parts that make a number a setting (``MAX_TOKENS=4096``), not a key.
_COUNT_WORDS = frozenset({"TOKENS", "LIMIT", "TTL", "COUNT", "TIMEOUT", "MAX", "MIN", "SIZE", "KEEP"})
#: An option that begins so mostly takes no value (``--require-token server.py``): what follows
#: is a key only when it looks like one.
_SWITCH_WORDS = frozenset({"NO", "REQUIRE", "ENABLE", "DISABLE", "ALLOW", "USE", "SKIP", "WITH", "WITHOUT"})

_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+")
#: The same for a search in a text. It starts only where a run of scheme characters starts: from every
#: letter of a long run it took quadratic time, 19 seconds for 100,000 letters, on the hub's event loop.
_URLS = re.compile(r"(?<![A-Za-z0-9+.-])[0-9+.-]*([A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+)")
_USERINFO = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://([^/@\s:]*)(?::(?!\d{1,5}/)([^@\s]+))?@")
_ASSIGNED = re.compile(r"-*([A-Za-z_][\w.-]{0,63})=(.+)\Z", re.DOTALL)
_HEADER = re.compile(r"([A-Za-z][\w-]{0,63})\s*:\s*(?!//)(\S.*)\Z", re.DOTALL)
_OPTION = re.compile(r"--?([A-Za-z][\w.-]{0,63})\Z")
_SCHEME = re.compile(r"(?i)(?:bearer|basic|token|digest|key|apikey|api-key|bot|hmac)\s+(\S.*)\Z", re.DOTALL)
_BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+([^\s\"',;]{8,})")
#: ``$ecret99`` is a password, so a bare name counts only in capitals.
_PLACEHOLDER = re.compile(r"\$\{[\w.:-]{1,80}\}|\$[A-Z_][A-Z0-9_]*|%[A-Z_][A-Z0-9_]*%|\{\{[\w.: -]{1,80}\}\}|<[A-Za-z _-]{1,40}>")
_FILE_NAME = re.compile(r"[\w.@-]+\.(?:py|[cm]?[jt]s|json|ya?ml|toml|ini|conf|cfg|env|txt|pem|key|crt|cer|p12)\Z",
                        re.IGNORECASE)
#: A title in an address, ``Team-Handbook-2024-<the page's number>``: words and numbers, each its own piece.
_PAGE_NAME = re.compile(r"(?:[A-Za-z]+|\d+)(?:-(?:[A-Za-z]+|\d+)){2,}(?:-[0-9a-f]{32})?")
_DOCUMENT = re.compile(r"https://(?:docs|drive)\.google\.com/[a-z]+/(?:d|folders)/[\w-]+(?:[/?#]|\Z)")
_HAS_OPTION = re.compile(r"(?:\A|\s)--?[A-Za-z][\w.-]*\s+\S")
_MAX_NESTING = 6


def without_placeholders(text: str) -> str:
    """*text* with ``${NAME}`` and an address parameter too short to be a key taken out."""
    return re.sub(r"([?&;][\w.-]{1,64}=)[^&#\s]{1,7}(?=[&#\s]|\Z)", r"\1", _PLACEHOLDER.sub("", text))


# ── by name ──────────────────────────────────────────────────────────────────


def _words(name: str) -> str:
    """``--apiKey`` and ``api-key`` as ``API_KEY``, without the words that only sound alike."""
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name).strip("-"))
    return _FALSE_FRIENDS.sub("", re.sub(r"[^A-Za-z0-9]+", "_", split).upper())


def _hub_says(name: str) -> bool | None:
    """For one of the hub's own variables, whether it holds a credential: the hub's list
    answers, not the sound of the name. None for any other name."""
    from agents.core import env_alias
    from agents.core.env_config import HUB_ENV_SUFFIXES

    key = env_alias.canonical(str(name))
    own = key.startswith("JARVIS_") and key[len("JARVIS_"):] in HUB_ENV_SUFFIXES
    return env_alias.credential(key) if own else None


def credential_named(name: str) -> bool:
    """The variable's name says it holds a credential."""
    from agents.core.environments import SECRET_ENV_SUBSTRINGS

    said = _hub_says(name)
    if said is not None:
        return said
    words = _words(name)
    return any(part in words for part in SECRET_ENV_SUBSTRINGS) or not _CREDENTIAL_WORDS.isdisjoint(
        words.split("_"))


def plain_setting(name: str, value: str) -> bool:
    """A value that is no key whatever its variable is called: blank, a switch, a count."""
    word = value.strip().lower()
    return (word in ("", "true", "false", "yes", "no", "on", "off", "none")
            or (word.isdigit() and not _COUNT_WORDS.isdisjoint(_words(name).split("_"))))


def _mixed(text: str) -> bool:
    return bool(re.search(r"\d", text) and re.search(r"[A-Za-z]", text))


def _random(text: str) -> bool:
    """Letters of both cases and digits that keep changing places, as in base64. The names of
    folders (``/opt/MyCompanyApp2024/key``) keep to one kind for a while."""
    kinds = [("a" if c.islower() else "A" if c.isupper() else "1") for c in text if c.isalnum()]
    changes = sum(a != b for a, b in zip(kinds, kinds[1:], strict=False))
    return len(set(kinds)) == 3 and changes >= 0.45 * (len(kinds) - 1)


def _is_path(text: str) -> bool:
    """A file's place. A key may begin with ``/`` too (base64 does), so one long random
    piece after it is no path, nor are several that only a random text has."""
    if re.match(r"~/|~\Z|\.{1,2}(?:/|\Z)|\.[^/]*/|[A-Za-z]:[\\/]|\\\\", text) or _FILE_NAME.match(text):
        return True
    if (not text.startswith("/") or "+" in text or text.endswith("=")
            or (len(text) >= 20 and re.fullmatch(r"[A-Za-z0-9/]+", text) and _random(text))):
        return False
    return "/" in text[1:] or _FILE_NAME.match(text[1:]) is not None or not (len(text) >= 16 and _mixed(text))


def is_key(name: str, value: str, *, min_named: int = MIN_NAMED) -> bool:
    """The value behind *name* is itself a key (not merely something that contains one)."""
    text = value.strip()
    if (plain_setting(name, text) or not credential_named(name) or _PLACEHOLDER.fullmatch(text)
            or _is_path(text) or _URL.match(text)):
        return False
    words = _words(name)
    if _PUBLIC_ID.search(words):
        return False
    if _MAYBE_A_WORD.search(words):
        return len(text) >= MIN_LONG and _mixed(text)
    if words.endswith(_KEY_ENDINGS) or f"_{words}".endswith(_KEY_ENDINGS):
        return len(text) >= min_named
    return words.rsplit("_", 1)[-1] not in _DESCRIBED and len(text) >= MIN_KNOWN and _mixed(text)


# ── by form ──────────────────────────────────────────────────────────────────


def _in_address(url: str, *, webhook: bool) -> Iterator[tuple[str, str]]:
    """What of an address is a key: its password, a named parameter, its random part."""
    login = _USERINFO.match(url)
    if login:
        user, word = login.group(1), login.group(2)
        if word and not _PLACEHOLDER.fullmatch(word):
            yield "", unquote(word)
        elif not word and len(user) >= 16 and _mixed(user):
            yield "", unquote(user)      # https://<token>@host
    try:
        parts = urlsplit(url)
        named = parse_qsl(parts.query) + parse_qsl(parts.fragment.rpartition("?")[2])
    except ValueError:
        return
    for name, value in named:
        if is_key(name, value) or (name.lower() in ("sig", "signature") and len(value) >= MIN_KNOWN):
            yield name, value
    pieces = parts.path.split("/")
    if _DOCUMENT.match(url):
        pieces = pieces[:3] + pieces[4:]                  # the document's own name, which its address shows
    for piece in pieces:
        # Letters of both cases with digits: a commit, a UUID and a page's name are not.
        if (len(piece) >= 24 and _mixed(piece) and piece != piece.lower() and piece != piece.upper()
                and not _PAGE_NAME.fullmatch(piece)
                and re.fullmatch(r"[\w=+-]+", unquote(piece))) or (webhook and len(piece) >= 16 and _mixed(piece)):
            yield "", unquote(piece)


def _in_json(found: object, depth: int, name: str = "") -> Iterator[tuple[str, str]]:
    """The keys in a JSON value that stands behind *name*, those of a list and numbers included."""
    if isinstance(found, dict):
        for inner, value in found.items():
            if depth < _MAX_NESTING:
                yield from _in_json(value, depth + 1, str(inner))
    elif isinstance(found, list):
        for value in found:
            if depth < _MAX_NESTING:
                yield from _in_json(value, depth + 1, name)
        words = [value for value in found if isinstance(value, str)]
        if any(_OPTION.match(word) for word in words):      # {"args": ["--api-key", "…"]}
            yield from keys_in_arguments(words, depth=1)
    elif isinstance(found, (str, int, float)) and not isinstance(found, bool):
        yield from keys_behind(name, str(found), depth=depth)


def keys_in_text(text: str, *, webhook: bool = False, depth: int = 0) -> Iterator[tuple[str, str]]:
    """``(name, key)`` for each key a free text carries by its form. The name may be empty."""
    if depth > _MAX_NESTING:
        return
    for url in _URLS.findall(text):
        yield from _in_address(url, webhook=webhook)
    for word in _BEARER.findall(text):
        if (_mixed(word) or len(word) >= 20) and not _PLACEHOLDER.search(word):
            yield "Authorization", word
    header = _HEADER.match(text)
    if header:
        name, value = header.groups()
        scheme = _SCHEME.match(value)
        value = scheme.group(1).strip() if scheme else value.strip()
        if len(value) >= MIN_KNOWN and not _PLACEHOLDER.fullmatch(value) and (
                is_key(name, value) or (scheme and credential_named(name))):
            yield name, value
    assigned = _ASSIGNED.match(text)
    if assigned:
        yield from keys_behind(*assigned.groups(), depth=depth + 1)
    if text.lstrip()[:1] in ("{", "["):
        try:
            found = json.loads(text)
        except (ValueError, RecursionError):
            return
        yield from _in_json(found, depth)


def keys_behind(name: str, value: str, *, depth: int = 0) -> Iterator[tuple[str, str]]:
    """The keys in one named value: the value itself, or what it carries."""
    if is_key(name, value):
        scheme = _SCHEME.match(value.strip())
        yield name, scheme.group(1).strip() if scheme else value.strip()
    yield from keys_in_text(value, webhook="WEBHOOK" in name.upper(), depth=depth)
    if depth == 0 and _HAS_OPTION.search(value):          # SERVER_ARGS="--port 9 --api-key …"
        yield from keys_in_arguments([part.strip("\"'") for part in value.split()], depth=1)


def keys_in_arguments(argv: Iterable[str], *, depth: int = 0) -> Iterator[tuple[str, str]]:
    """``(name, key)`` for each key on a command line, the value after an option included."""
    arguments = [str(part) for part in argv]
    for at, argument in enumerate(arguments):
        yield from keys_in_text(argument)
        if depth == 0 and re.search(r"[\s,]", argument):
            # ``sh -c "API_KEY=… server"``, ``--env A=1,API_KEY=…``
            yield from keys_in_arguments([part.strip("\"'") for part in re.split(r"[\s,]+", argument)], depth=1)
        option = _OPTION.match(argument)
        if option is None or at + 1 == len(arguments):
            continue
        name, value = option.group(1), arguments[at + 1]
        # What follows may be the next option, or an argument of its own after a switch.
        apart = value.startswith("--") or _words(name).split("_")[0] in _SWITCH_WORDS
        if re.fullmatch(r"-[A-Za-z]", value) or (apart and not (
                _mixed(value) and len(value) >= MIN_KNOWN and re.fullmatch(r"[\w+/-]+=*", value))):
            continue
        if is_key(name, value):
            yield name, value.strip()
        elif name.lower() in ("u", "user", "userpass", "basic"):
            user, colon, word = value.partition(":")
            if (colon and "/" not in value and is_key("PASSWORD", word, min_named=MIN_KNOWN)
                    and not (user.isdigit() and word.isdigit())):        # ``1000:1000`` is a user and a group
                yield name, word


__all__ = ["MIN_KNOWN", "MIN_NAMED", "credential_named", "is_key", "keys_behind", "keys_in_arguments",
           "keys_in_text", "plain_setting", "without_placeholders"]
