"""store_scrub.py: what a store may keep of a text, and what a screen may show of a record (H495).

``log_redaction.scrub_credentials`` masks what has a vendor's shape, what the hub holds and what
the log catalogue names. The text a store keeps is wider than a log line: the output of
``cat .env``, a command with ``--password``, a link with a user and password in it. So a store
runs :func:`scrub_stored_text`, which adds what only its *name* or its *place* makes a credential:

* ``SERVICE_PASSWORD=...``, ``export GH_TOKEN="..."``, ``db_password: ...`` (a value that reads as
  code, as a variable or as a placeholder stays: ``$TOKEN``, ``os.environ["X"]``, ``<your key>``);
* ``"password": "..."``, ``{"name": "API_KEY", "value": "..."}``, ``<password>...</password>``;
* ``--api-key VALUE`` and ``curl -u user:VALUE``; the password in ``scheme://user:VALUE@host``;
* a credential split by invisible characters or terminal colour codes, one written in base64, and
  a credential the hub's environment holds, written percent-encoded, JSON-escaped or in base64.

A text that *is* JSON is read as JSON: each string in it is checked as the text it stands for,
whatever its escapes, and the rest stays byte for byte. A JSON text inside another text is found
by rules that accept escaped quotes. :func:`find_credentials` says where the credentials are;
``store_seal`` encrypts just those places.

``log_redaction.scrub_record`` does it to every text in a record and masks what a
credential-named key holds. Neither raises, neither answers raw text it could not check, and no setting turns them
off. They are for text nobody runs: a store that must keep a text exactly encrypts what they would
mask (``store_seal.py``).
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
from typing import Any, NamedTuple

from .log_redaction import (
    _FIELD_MASK,
    REDACTION_UNAVAILABLE,
    _credential_field,
    _named_items,
    _named_members,
    _unset,
    _withheld,
    scrub_credentials,
)

#: A part a store encrypted (``store_seal``). Outside that store it is a credential.
SEALED = re.compile(r"\[sealed(?:-json)?:(?P<mark>[0-9a-f]{16}):(?P<token>[A-Za-z0-9_:=-]{16,})\]")
#: What stands where a credential was.
MASK = re.compile(r"\[REDACTED:[^\]\s]{1,120}\]|\[redaction-unavailable\]")

# ── a credential by its name or its place ────────────────────────────────────

#: A quote, with the backslashes a JSON text (or two, one in the other) puts before it.
_Q = r"\\*+[\"']"
_FIRST_Q = r"(?<!\\)" + _Q           # where a rule starts: a long run of backslashes is tried once
#: Where a word starts, also right after a line break that is written as "\\n".
_B = r"(?:\b|(?<=\\[nrt]))"
_START = r"(?:(?<![\w-])|(?<=\\[nrt]))"
#: Between two arguments of a command, on one line or in the JSON of a list.
_GAP = r"(?:[ \t]+|\\*[\"'],\s*\\*[\"'])"
#: Not a value: already masked, a variable, a placeholder.
_NO_VALUE = (r"(?!\[REDACTED|\[redaction-|\[sealed|\$(?:[{(]|env:|\w+(?![^\s\"'`,;:)\]}&|<>/\\.]))|%[A-Za-z_]+%"
             r"|<[^<>\r\n]{0,60}>|\{\{|\*{3}|\.{3})")
#: Up to the next quote like the group *q*. A run of backslashes is taken whole, with what it escapes.
_UP_TO = r"(?:(?!(?P={q}))(?:\\++[^\r\n]?|[^\\\r\n]))+"
_BARE = r"(?:\\++(?![nrtu\"'])|[\"'](?=[A-Za-z0-9_-])|[^\s\"'`\\<>|])"
_VALUE = (rf"(?:(?P<q>{_Q}){_NO_VALUE}(?P<quoted>{_UP_TO.format(q='q')})(?P=q)"
          rf"|(?P<open>{_Q}){_NO_VALUE}(?P<cut>(?:(?!\\+[nr])[^\r\n])+)"          # cut off before its closing quote
          rf"|(?![\"']){_NO_VALUE}(?P<bare>{_BARE}+))")
#: What Markdown puts before a value: bold, or a code mark around one word.
_MARK = r"(?:\*\*)?+(?:`(?=[^`\s]{4,200}`))?+"
_SEP = rf"(?:\\*[\"']\]|\*\*|`)?[ \t]*(?:=>|:=|={{1,3}}|:(?!:|(?:\\*/){{2}}))(?:\*\*)?+[ \t]*+{_MARK}"
_NAMES = (r"(?:token|secret|password|passwd|pwd|passphrase|passcode|parola|api[ _-]?key|private[_-]?key"
          r"|secret[ _-]?key|access[ _-]?key|account[ _-]?key|credentials?)")

# SERVICE_PASSWORD=..., PROVIDER_KEY: ... The look-behind is on capitals only, so the name is
# found after an escaped line break too ("...\nPROVIDER_KEY=" inside a JSON text). KEY, PASS, PWD
# and PAT end ordinary words (COMPASS), so they stand alone, after "_" or after a usual start.
_CAPITALS = (r"(?:(?:[A-Z][A-Z0-9_]*)?(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|PASSCODE|APIKEY|CREDENTIALS?)"
             r"|(?:[A-Z][A-Z0-9_]*_|DB|PG|SMTP|MAIL|FTP|SSH|USER|ADMIN|ROOT|LOGIN|MYSQL|API|AUTH|ACCESS|SECRET|PRIVATE)?"
             r"(?:KEY|PASS|PWD|PAT))"
             r"(?:_(?:PROD|PRODUCTION|DEV|TEST|STAGING|LIVE|OLD|NEW|PRIMARY|SECONDARY)|_?[0-9]{1,2})?(?![A-Za-z0-9_])")
_ENV = re.compile(rf"(?P<keep>(?<![A-Z0-9_])(?P<name>{_CAPITALS})(?P<sep>{_SEP})){_VALUE}")
_NAMED = re.compile(rf"(?P<keep>(?:(?P<said>password|passwd|pwd)|{_NAMES}|{_B}(?-i:[Pp]ass)|{_B}pw){_SEP}){_VALUE}", re.I)
# the password is VALUE, my API key is VALUE, a .netrc's "password VALUE", "parola wifi: VALUE"
_SAID = re.compile(
    rf"(?P<keep>{_B}(?:parola[ \t]+(?:(?:de|la|pentru)[ \t]+){{0,2}}[\w-]{{1,30}}[ \t]*:[ \t]*|(?:password|passphrase|passwd|passcode|parola)[ \t]+(?:(?:is|este)\b[ \t]*:?[ \t]*)?"
    r"|(?:api[ _-]?key|access[ _-]?(?:key|token)|secret(?:[ _-]?key)?|token|pass|cheia(?: api)?)[ \t]+(?:is|este)\b[ \t]*:?[ \t]*))"
    rf"(?P<mark>{_MARK}){_VALUE}", re.I)
# mysql -pVALUE, sshpass -p VALUE, docker login -p VALUE, redis-cli -a VALUE, openssl -passin pass:VALUE
_SHORT_FLAG = re.compile(
    rf"(?P<keep>{_B}(?:(?:mysql[a-z]*|mariadb[a-z-]*)\b[^\r\n|;&]{{0,200}}?[ \t]-p"
    rf"|sshpass{_GAP}(?:-[a-z]{_GAP})?-p(?:{_GAP})?"
    r"|(?:docker|podman|helm|oc|az)\b[^\r\n|;&]{0,80}?[ \t]login\b[^\r\n|;&]{0,200}?[ \t]-p[ \t]+"
    r"|redis-cli\b[^\r\n|;&]{0,200}?[ \t]-a[ \t]+"
    rf"|-pass(?:in|out)?[ \t]+{_Q}?pass:)){_VALUE}")
# echo VALUE | sudo -S
_TO_SUDO = re.compile(
    rf"(?P<keep>{_B}(?:echo|printf)[ \t]+(?:-[neE]+[ \t]+|{_Q}?%s(?:\\+n)?{_Q}?[ \t]+)?){_VALUE}"
    r"(?=[ \t]*\|[ \t]*sudo[ \t]+(?:-[^\s|;&]+[ \t]+(?:[^\s|;&-][^\s|;&]*[ \t]+)?){0,8}(?:-[A-Za-z]*S|--stdin)\b)")
# set -x GH_TOKEN VALUE, setx GH_TOKEN VALUE
_SET = re.compile(rf"(?P<keep>{_B}set(?:x|[ \t]+-[A-Za-z]+)?[ \t]+{_CAPITALS}[ \t]+){_VALUE}")
_FIELD = r"[A-Za-z0-9_.\- ]{0,60}?(?:token|secret|pass(?:word|wd|phrase|code)?|pwd|key|authorization|cookie)"
_JSON_FIELD = re.compile(
    rf"(?P<keep>(?P<k>{_FIRST_Q})(?P<name>{_FIELD})(?P=k)\s*(?::|=>)\s*)"
    rf"(?:(?P<q>{_Q}){_NO_VALUE}(?P<value>{_UP_TO.format(q='q')})|(?P<number>[0-9]{{4,}})(?![\w.]))", re.I)
# {"name": "API_KEY", "value": "VALUE"} cut out of its JSON text
_NAME_VALUE = re.compile(
    rf"(?P<keep>(?P<k>{_FIRST_Q})(?:name|key|header|env|variable)(?P=k)\s*:\s*(?P=k)(?P<name>[^\"'\\\r\n]{{1,80}})(?P=k)\s*,\s*"
    rf"(?P=k)value(?P=k)\s*:\s*)(?P<q>{_Q}){_NO_VALUE}(?P<value>{_UP_TO.format(q='q')})", re.I)
# "--api-key", "VALUE" in the JSON of a command's arguments, "Authorization", "VALUE" in a header list
_PAIR = re.compile(
    rf"(?P<keep>(?P<k>{_FIRST_Q})(?:--?[a-z0-9-]{{0,40}}{_NAMES}|(?:proxy-)?authorization|x-api-key)(?P=k)\s*,\s*)"
    rf"(?P<q>{_Q}){_NO_VALUE}{_UP_TO.format(q='q')}", re.I)
_XML = re.compile(
    rf"(?P<keep><(?:[A-Za-z][\w-]*:)?(?P<name>{_FIELD})(?:\s[^<>]{{0,200}})?>){_NO_VALUE}(?P<value>[^<>\r\n]{{4,}})(?=<\\*/)", re.I)
_FLAG = re.compile(rf"(?P<keep>{_START}--?[a-z0-9-]{{0,40}}(?:{_NAMES}|pass)(?:=|[ \t]+)){_NO_VALUE}(?!-){_VALUE}", re.I)
_USER_FLAG = (rf"(?P<keep>(?:{_START}(?:-u|--user|--proxy-user)(?:=|{_GAP})|{_B}curl\b[^\r\n|;&]{{0,300}}?[ \t]-u"
              r"|\bhttps?\b[^\r\n|;&]{0,200}?[ \t](?:-a|--auth)[ \t]+)")
_BASIC = re.compile(rf"{_USER_FLAG}(?P<user>{_Q}?[^\s\"':\\]+{_Q}?):){_VALUE}")
_BASIC_QUOTED = re.compile(
    rf"{_USER_FLAG}(?P<q>{_Q})(?P<user>[^\s\"':\\]+):){_NO_VALUE}(?P<quoted>{_UP_TO.format(q='q')})")
_USERINFO = re.compile(rf"(?P<keep>\b[a-z][a-z0-9+.-]{{1,20}}:(?:\\*/){{2}}[^\s/?#:@\"'\\]*:){_NO_VALUE}[^\s/?#@\"']+(?=@)", re.I)
_BEARER = re.compile(rf"(?P<keep>{_B}bearer[ \t]+)(?=[A-Za-z._~+/=-]{{0,60}}[0-9])[A-Za-z0-9._~+/=-]{{16,}}", re.I)
_CHEAP = re.compile(r"bearer|sudo|key|token|secret|pass|pwd|\bpw\b|pat(?:_|\b)|credential|parola|cheia|authorization|cookie|://|:\\"
                    r"|-u|-p|-a\b|--user|--proxy|--auth", re.I)

#: ``os.environ[``, ``get(x)``, ``self.password``; a dotted name with a digit in it is a value.
_CODE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*[(\[](?:.*[)\]])?[,;]?|[A-Za-z_]+(?:\.[A-Za-z_]+)+|[(\[{].*"
                   r"|(?:os|self|cls|this|process|env|config|cfg|settings|options|opts|args|request|req|ctx|app)(?:\.\w+)+", re.I)
_WORDS = frozenset(("none", "null", "true", "false", "str", "string", "int", "bytes", "text", "required", "optional",
                    "missing", "invalid", "expired", "unset", "empty"))
#: Characters a word of a sentence or of code does not have and a password often does.
_ODD = re.compile(r"[0-9!@#$%^&*~?]")
_WORKING_DIR = re.compile(r"(?:^|[^A-Za-z0-9_])pwd=\Z", re.I)
_FOLDER = re.compile(r"/|~|[A-Za-z]:")
#: Programs whose -u is not a name and a password.
_OTHER_USER = re.compile(r"\b(?:docker|podman|nerdctl|kubectl|sudo|su|runuser|install|chown|crictl|git|rsync|scp|svn|ps)\b", re.I)
_CLIENT = re.compile(r"\b(?:curl|wget|https?|ftp)\b", re.I)

_ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
#: The same characters, and the invisible ones, as a JSON text writes them.
_ESCAPED_HIDDEN = re.compile(
    r"(?<!\\)\\+(?:u001b|x1b|033|e(?=\[))(?:\[[0-9;?]*[ -/]*[@-~])?|(?<!\\)\\+u(?:00(?:0[0-8bcef]|1[0-9a-f]|7f|ad)|200[b-f]|202[a-e]|206[0-9a-f]|feff)", re.I)
_B64 = re.compile(r"(?:(?<![A-Za-z0-9+/_=\\-])|(?<=\\[nrt]))[A-Za-z0-9+/_-]{28,8192}={0,2}(?![A-Za-z0-9+/_-])")


def _is_value(value: str, *, plain_words: bool) -> bool:
    """*plain_words*: whether a bare value of letters alone is a value (after a name in capitals
    or a flag) or, after ``token:`` in a sentence, a word."""
    if len(value) < 4 or value.lower() in _WORDS or _CODE.fullmatch(value):
        return False
    return plain_words or (len(value) >= 6 and _ODD.search(value) is not None)


def _mask_value(match: re.Match, *, plain_words: bool, least: int | None = None) -> str:
    """*least*: a bare value of letters alone counts from this many on."""
    keep, quoted = match.group("keep") + (match.groupdict().get("mark") or ""), match.group("quoted")
    if quoted is not None:
        if len(quoted) < 4 or quoted.lower() in _WORDS:
            return match.group()
        return f"{keep}{match.group('q')}{_FIELD_MASK}{match.group('q')}"
    if match.group("cut") is not None:
        if not _is_value(match.group("cut").strip(), plain_words=plain_words):
            return match.group()
        return f"{keep}{match.group('open')}{_FIELD_MASK}"
    bare = match.group("bare")
    if _WORKING_DIR.search(match.string[max(0, match.start() - 1):match.end("keep")]) and _FOLDER.match(bare):
        return match.group()
    value = bare.rstrip(",;)]}")
    if "**" in keep[-3:]:
        value = value.rstrip("*,;)]}.")          # the end of the bold text
    plain_words = plain_words or (least is not None and len(value) >= least)
    if _CODE.fullmatch(bare) or not _is_value(value, plain_words=plain_words):
        return match.group()
    return f"{keep}{_FIELD_MASK}{bare[len(value):]}"


def _mask_env(match: re.Match) -> str:
    name, value = match.group("name"), match.group("quoted") or match.group("cut") or match.group("bare")
    if name == "PWD" and _FOLDER.match(value):
        return match.group()                     # the working directory, in what `env` prints
    if name.endswith("KEY") and match.group("bare") and len(value.rstrip(",;)]}")) < 16 and not _ODD.search(value):
        return match.group()                     # SORT_KEY=name
    said = ":" in match.group("sep") and "_" not in name            # "TOKEN: ERC20", "PASS: test_1"
    if said and name == "PASS" and not match.group("quoted"):
        return match.group()
    return _mask_value(match, plain_words=not said)


def _mask_field(match: re.Match) -> str:
    if not _credential_field(match.group("name")) and match.group("name").strip().lower() != "pass":
        return match.group()
    return f"{match.group('keep')}{match.groupdict().get('q') or ''}{_FIELD_MASK}"


def _mask_basic(match: re.Match) -> str:
    """The password after ``-u user:``. ``docker run -u 1000:1000`` names a user and a group."""
    groups = match.groupdict()
    value = groups["quoted"] or groups.get("cut") or groups.get("bare") or ""
    line = re.split(r"[\r\n|;&]", match.string[max(0, match.start() - 400):match.end("user")])[-1]
    if not _CLIENT.search(line) and (_OTHER_USER.search(line) or value.isdigit() or not _is_value(value, plain_words=False)):
        return match.group()
    if groups.get("q") and "bare" not in groups:             # -u "user:VALUE": its closing quote is not in the match
        return f"{match.group('keep')}{_FIELD_MASK}"
    mark = groups["q"] or ""
    return f"{match.group('keep')}{mark or groups.get('open') or ''}{_FIELD_MASK}{mark}"


def _named(text: str) -> str:
    if not _CHEAP.search(text):
        return text
    text = _USERINFO.sub(lambda m: f"{m.group('keep')}{_FIELD_MASK}", text)
    text = _JSON_FIELD.sub(_mask_field, text)
    text = _NAME_VALUE.sub(_mask_field, text)
    text = _BEARER.sub(lambda m: f"{m.group('keep')}{_FIELD_MASK}", text)
    text = _XML.sub(_mask_field, text)
    text = _PAIR.sub(lambda m: f"{m.group('keep')}{m.group('q')}{_FIELD_MASK}", text)
    text = _ENV.sub(_mask_env, text)
    text = _NAMED.sub(lambda m: _mask_value(m, plain_words=False, least=6 if m.group("said") else None), text)
    text = _SAID.sub(lambda m: _mask_value(m, plain_words=False), text)
    text = _SHORT_FLAG.sub(lambda m: _mask_value(m, plain_words=True), text)
    text = _TO_SUDO.sub(lambda m: _mask_value(m, plain_words=True), text)
    text = _SET.sub(lambda m: _mask_value(m, plain_words=True), text)
    text = _FLAG.sub(lambda m: _mask_value(m, plain_words=True), text)
    return _BASIC.sub(_mask_basic, _BASIC_QUOTED.sub(_mask_basic, text))


# ── a credential written another way ─────────────────────────────────────────


@lru_cache(maxsize=64)
def _encoded_forms(value: str) -> tuple[str, ...]:
    from .credential_boundary import _forms

    return tuple(form for form in _forms(value) if form != value and len(form) >= 12)


def _mask_encoded(text: str) -> str:
    from ..channels.outbound_safety import _env_credentials

    for name, value in _env_credentials():
        for form in _encoded_forms(value):
            if form in text:
                text = text.replace(form, f"[REDACTED:{name}]")
    return text


def _mask_base64(match: re.Match) -> str:
    run = match.group()
    body = run.rstrip("=").replace("-", "+").replace("_", "/")
    try:
        plain = base64.b64decode(body + "=" * (-len(body) % 4), validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        return run
    if not plain.isprintable() and not all(ch.isprintable() or ch in "\r\n\t" for ch in plain):
        return run
    return run if _named(scrub_credentials(plain)) == plain else "[REDACTED:encoded]"


def _masked(text: str) -> str:
    from ..channels.outbound_safety import WITHHELD, mask_held

    # What the hub holds first, whole. Then by name: that keeps the name, and takes the whole value
    # where a vendor's shape is a part of it. It replaces the transport gate's own password rule.
    held = mask_held(text)
    if held == WITHHELD != text:
        return REDACTION_UNAVAILABLE
    out = scrub_credentials(_named(held), passwords=False)
    if out == REDACTION_UNAVAILABLE:
        return out
    return _B64.sub(_mask_base64, _mask_encoded(out))


def can_check() -> bool:
    """Whether a text can be told from a credential now: the scanners run, and what the hub holds can be read."""
    return scrub_stored_text("ordinary words") == "ordinary words"


def _read_plain(text: str) -> tuple[str, bool]:
    """*text* masked by rules that read it as it is written, JSON or not, and whether something
    was found only without its hidden characters (the answer then lacks all of them)."""
    out = _masked(SEALED.sub("[REDACTED:sealed]", text) if "[sealed" in text else text)
    if out == REDACTION_UNAVAILABLE:
        return out, False
    from .quarantine import strip_format_chars

    joined = strip_format_chars(_ANSI.sub("", out))
    if "\\" in joined:
        joined = _ESCAPED_HIDDEN.sub("", joined)
    if joined != out:
        whole = _masked(joined)
        if whole != joined:
            return whole, True
    return out, False


def _scrub_plain(text: str) -> str:
    return _read_plain(text)[0]


# ── where the credentials are ────────────────────────────────────────────────


class Place(NamedTuple):
    """One credential in a text: ``text[start:end]``, and the mask that is shown there. *quote* is
    set where a whole JSON value that is not a string goes (``"password": 4471``, or an object):
    what is put there needs these quotes around it to stay JSON."""

    start: int
    end: int
    mask: str
    quote: str = ""


class _TooDeep(ValueError):
    """A JSON text nested deeper than it is walked."""


class _Members(list):
    """A JSON object as its pairs, in the order they are written, repeated names included."""


_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*+"|[{}\[\]]|[^\s{}\[\],:"]++')
_UNIT = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.|[\s\S]")


def pair_up(text: str, shown: str) -> list[tuple[str, str]] | None:
    """*text* as ``(plain, credential)`` pairs, by where *shown*, its masked form, has masks.
    None when the two do not line up."""
    literals = MASK.split(shown)
    if not text.startswith(literals[0]) or len(literals) < 2:
        return None
    out, plain, at = [], literals[0], len(literals[0])
    for number, literal in enumerate(literals[1:], 1):
        last = number == len(literals) - 1
        end = (len(text) - len(literal) if last and text.endswith(literal) else
               -1 if last else text.find(literal, at + 1))
        if end <= at:
            return None
        out.append((plain, text[at:end]))
        plain, at = literal, end + len(literal)
    return [*out, (plain, "")]


def _plain_places(text: str, shown: str | None = None) -> list[Place]:
    """*shown*: *text* masked, when the caller has it already."""
    shown = _scrub_plain(text) if shown is None else shown
    if shown == text:
        return []
    pairs = pair_up(text, shown)
    if pairs is None:                       # it was split by hidden characters: all of it
        return [Place(0, len(text), "[REDACTED:hidden]")]
    found, at = [], 0
    for (plain, secret), mask in zip(pairs, MASK.findall(shown), strict=False):
        at += len(plain)
        if secret != mask:
            found.append(Place(at, at + len(secret), mask))
        at += len(secret)
    return found


def _like_json(text: str) -> bool:
    return text.lstrip()[:1] in ("{", "[", '"')


class _Walk:
    """The strings of a JSON text with where each is written, and the values a name makes a
    credential. ``json.loads`` has read the text, so the tokens and *value* go in step."""

    def __init__(self, text: str) -> None:
        self.tokens = _TOKEN.finditer(text)
        self.strings: list[tuple[int, str]] = []            # where the text after the quote starts, the string
        self.named: list[Place] = []

    def _string(self, value: str) -> tuple[int, int]:
        token = next(self.tokens)
        self.strings.append((token.start() + 1, value))
        return token.span()

    def walk(self, value: Any, depth: int = 0) -> tuple[int, int]:
        if depth > 200:
            raise _TooDeep
        if isinstance(value, str):
            return self._string(value)
        start, end = next(self.tokens).span()
        if not isinstance(value, list):
            return start, end
        if isinstance(value, _Members):
            named = _named_members([key for key, _ in value], [item for _, item in value])
            for (key, item), masked in zip(value, named, strict=True):
                self._string(key)
                self._item(item, masked, depth)
        else:
            for item, masked in zip(value, _named_items(value), strict=True):
                self._item(item, masked, depth)
        return start, next(self.tokens).end()

    def _item(self, item: Any, masked: bool, depth: int) -> None:
        kept, found = len(self.strings), len(self.named)
        start, end = self.walk(item, depth + 1)
        if masked and not _unset(item):
            del self.strings[kept:], self.named[found:]      # it goes whole
            self.named.append(Place(start + 1, end - 1, _FIELD_MASK) if isinstance(item, str)
                              else Place(start, end, _FIELD_MASK, '"'))


def _json_walk(text: str) -> _Walk | None:
    """The strings and the named values of a JSON text; None for any other text."""
    if not _like_json(text):
        return None
    try:
        value = json.loads(text, object_pairs_hook=_Members, parse_int=float)
    except RecursionError:
        raise _TooDeep from None
    except ValueError:
        return None
    walk = _Walk(text)
    try:
        walk.walk(value)
    except RecursionError:
        raise _TooDeep from None
    walk.named = [place for place in walk.named if text[place.start:place.end] != place.mask]
    return walk


def _json_places(text: str) -> list[Place] | None:
    """:func:`find_credentials` for a JSON text; None for any other."""
    walk = _json_walk(text)
    if walk is None:
        return None
    found = walk.named
    masked = shown_each([string for _, string in walk.strings])
    for (start, string), shown in zip(walk.strings, masked, strict=True):
        if shown == string:
            continue
        # Where each character of the string is written: "\n" and "\u00e9" are one each.
        written, here = [start], start
        while len(written) <= len(string):
            here = _UNIT.match(text, here).end()  # type: ignore[union-attr]
            written.append(here)
        places = _json_places(string)
        for place in _plain_places(string, shown) if places is None else places:
            quote = json.dumps(place.quote)[1:-1] if place.quote else ""
            found.append(Place(written[place.start], written[place.end], place.mask, quote))
    return sorted(found)


def find_credentials(text: str) -> list[Place]:
    """Where *text* holds a credential, in order. Raises what a scanner raises, and
    :class:`ValueError` for a JSON text that is nested too deep to be walked."""
    found = _json_places(text)
    return _plain_places(text) if found is None else found


#: Between two texts that are read together. No rule reaches over the line breaks and matches it.
_BETWEEN = "\n\u2042\n"


def shown_each(texts: Sequence[str]) -> list[str]:
    """:func:`scrub_stored_text` of each of *texts*. They are read together: one by one, a thousand
    short texts would read the hub's own keys a thousand times."""
    out = list(texts)
    together = []
    for at, text in enumerate(texts):
        if _like_json(text):
            out[at] = scrub_stored_text(text)
        elif text:
            together.append(at)

    def read(some: list[int]) -> None:
        if not some:
            return
        if len(some) == 1:
            out[some[0]] = scrub_stored_text(texts[some[0]])
            return
        whole = _BETWEEN.join(texts[at] for at in some)
        try:
            shown, hidden = _read_plain(whole)
        except Exception:
            shown, hidden = "", True        # one by one, so that one text is withheld and not all
        if shown == whole:
            return
        parts = shown.split(_BETWEEN)
        if not hidden and len(parts) == len(some):
            for at, part in zip(some, parts, strict=True):
                out[at] = part
            return
        read(some[:len(some) // 2])          # a credential of several lines, or a hidden one
        read(some[len(some) // 2:])

    read(together)
    return out


def holds_credential(texts: Iterable[str]) -> bool:
    """Whether :func:`scrub_stored_text` changes one of *texts*. Their strings are read together, those of
    several JSON texts too: a store asks once for a batch of rows, not once for each."""
    together: dict[str, None] = {}
    for text in dict.fromkeys(texts):
        try:
            walk = _json_walk(text)
        except Exception:                   # shown_each reads it by itself, and withholds it when it cannot
            walk = None
        if walk is None:
            together[text] = None
        elif walk.named:
            return True
        else:
            together.update(dict.fromkeys(string for _, string in walk.strings))
    read = list(together)
    return shown_each(read) != read


def replace_places(text: str, places: Sequence[Place], put: Callable[[str, Place], str]) -> str:
    """*text* with ``put(credential, place)`` in each of *places*."""
    out, at = [], 0
    for place in places:
        out += [text[at:place.start], put(text[place.start:place.end], place)]
        at = place.end
    return "".join([*out, text[at:]])


def scrub_stored_text(text: str) -> str:
    """*text* as a store may keep it. A JSON text stays JSON, and what is not masked in it stays
    as it is written. A non-string is returned as it is."""
    if not isinstance(text, str) or not text:
        return text
    try:
        try:
            found = _json_places(text)
        except _TooDeep:
            found = None
        if found is None:
            return _scrub_plain(text)
        return replace_places(text, found, lambda _was, place: f"{place.quote}{place.mask}{place.quote}")
    except Exception:
        return _withheld("text")
