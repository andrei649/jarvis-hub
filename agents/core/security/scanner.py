"""
scanner.py — Pure-Python PII and secret regex scanners.

Port of OpenJarvis's Rust-based scanners to pure Python.

This is a Romania-first personal system (family data on the LAN via Frigga,
banking with Raiffeisen/ING/Libra via Gecko), so the PII scanner detects
Romanian identifiers — **CNP** (national ID) and **IBAN** — alongside the
generic email / US patterns. Those two carry a checksum, so a regex match is
confirmed by its control digit (CNP) or ISO 7064 mod-97 (IBAN) before it is
reported: this keeps false positives near zero on arbitrary 13-digit numbers
or IBAN-shaped strings.
"""

import hashlib
import json
import logging
import math
import os
import re
from functools import lru_cache
from typing import Callable

from .plain_words import KNOWN_WORDS, LIKELIER, PICTURE_PREFIXES
from .types import ScanFinding, ScanResult, ThreatLevel

logger = logging.getLogger("jarvis.scanner")

_EXTRA_PATTERNS_ENV = "JARVIS_SCANNER_EXTRA_PATTERNS"
SCANNER_RULESET_VERSION = "2026-12-28.1"


def _extra_patterns_from_env(env=None) -> dict:
    """User-supplied extra redaction patterns from ``JARVIS_SCANNER_EXTRA_PATTERNS``
    — a JSON object ``{name: regex}``. A missing/blank/non-JSON/non-object value
    yields ``{}`` so a bad config can never break scanning (AUD-18)."""
    raw = (os.environ if env is None else env).get(_EXTRA_PATTERNS_ENV, "")
    if not str(raw).strip():
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if str(k) and str(v)}


# ── Generic secret heuristics ─────────────────────────────────────────────────
# A long, high-entropy base64-ish run is almost certainly a credential, not
# prose. We only consider runs of "secret-shaped" characters (base64 / base64url
# / hex) and require both length and entropy thresholds so English text — which
# is low-entropy and rarely produces 32-char unbroken alphanumeric runs — is not
# flagged. Mirrors the precision bar set by the CNP/IBAN checksum validators.
_HIGH_ENTROPY_RUN = re.compile(r"[A-Za-z0-9+/_-]{32,}")
# Minimum Shannon entropy (bits/char) for a run to count as a secret. Random
# base64 tends toward ~5–6 bits/char; English words sit well below ~3.5.
_MIN_ENTROPY_BITS = 3.6

# A path, a branch or a dated file name is a long run of the same characters, and masked it left
# the owner a request to approve that did not say which file. See _where_a_key_starts.
#
# The evidence that a part of a run is a word is counted in fifths of a bit (see plain_words.py for the
# table), against what it takes: more for a longer text, which would be a better key.
_BIT = 5
_TAKES_A_LETTER = 4
_TAKES_MORE = 2        # besides, for each letter after the eighth
_KNOWN = 12            # a listed word, whatever its letters
_ALTERNATES = 3        # for each letter of panorama: passwords made to be pronounced look like that
_CAPITALISED = 20      # Skoda: a random key hardly ever has its only capital in front
_SLACK = 25            # how much may be missing in one place, over any number of neighbours
_SLACK_AFTER = 4       # the same after a part such as "password" or "recovery-codes"
_LONGEST_WORD = 24
# What a text that is no word takes, for each of its characters: with the slack above, one such part
# passes when it has five letters, six digits, or four characters of both cases, and no more.
_DIGIT, _LETTER, _MIXED_LETTER = 4, 5, 6
_GLUED = 10            # an unknown word with a number or another word at its end
_SHORT_HASH = 20
_PICTURE = 12          # the number of DSC01234
_MOST_DIGITS = 10      # outside dates, in a whole run
_ALTERNATING = re.compile(r"[^aeiouy]?(?:[aeiouy][^aeiouy]){3,}[aeiouy]?")
# iCloud, MainActivity, PDFViewer
_JOINED = re.compile(r"(?:[A-Z]{2,8}|[a-z]{1,19})?(?:[A-Z][a-z]{1,19}){1,5}[A-Z]{0,3}")
_JOINED_WORDS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+")
_NUMBERED = re.compile(r"([A-Za-z]+)(\d{1,6})")
_MEASURE = re.compile(r"(\d{1,4})([A-Za-z]+)")
_PLAIN_NUMBER = re.compile(r"\d{3,4}x\d{3,4}|[Ss]\d\d?[Ee]\d\d?")  # 1920x1080, S02E05
_HASH = re.compile(r"(?!\d+$)[0-9a-f]{6,7}")
_YEAR = re.compile(r"19[5-9]\d|20[0-4]\d")
# 2026-12-24, 20261224_101112, 20261224T101112_123456Z
_DATE = re.compile(
    r"(?<![A-Za-z0-9])(?:19|20)\d\d([_-]?)(?:0[1-9]|1[0-2])\1(?:0[1-9]|[12]\d|3[01])"
    r"(?:[T_-]?(?:[01]\d|2[0-3])([_-]?)[0-5]\d(?:\2[0-5]\d(?:[_-]?\d{3}(?:\d{3})?)?)?Z?)?(?![A-Za-z0-9])")
_LONGEST_NAME = 4096  # a path is no longer on Linux, and the time to judge one stays small

_SECRET_WORDS = (
    r"(?:key|token|passw(?:or)?d|pwd|passphrase|passcode|passkey|secret|credential|licen[cs]e"  # nosec B105 - detection regex, not a secret
    r"|recovery|mnemonic|parol[a\u0103]|psk)s?")
_NAMES_A_SECRET = re.compile(_SECRET_WORDS + r"$|codes$", re.IGNORECASE)
# Between such a word and its value: quotes, escaped or not, brackets, Markdown marks, arrows. Not "/",
# "." or "~", which begin a path.
_MARKS = " \t\r\n\"'`\\*_:=<>[](){}|,;%-\u2013\u2014\u2192"
_MOST_MARKS = 16
# --key VALUE, "password": "VALUE", {\"token\": \"VALUE\"}, KEY == VALUE, **Password** -> VALUE, password (old): VALUE
_ENDS_IN_SECRET = re.compile(
    r"(?:" + _SECRET_WORDS + r"|(?<=[_-])(?:pass|pw|auth)|requirepass|masterauth)(?:\s*\([^()\n]{0,40})?$", re.IGNORECASE)
# the password for the old laptop is VALUE, parola mea este VALUE, key_id=VALUE, dbPass: VALUE
_SAYS_WHAT_FOLLOWS = re.compile(r"\b(?:is|was|are|este|e|era)(?:\s+(?:still|now|just|again|acum|tot))?$", re.IGNORECASE)
_NAMES_WHAT_FOLLOWS = re.compile(
    r"(?:" + _SECRET_WORDS + r"|pass|(?<![A-Za-z])(?:pw|pin)|auth|chei[ae]?|seed|recuperare)(?![a-z])", re.IGNORECASE)
_OPTION_FOR_A_SECRET = re.compile(
    # -p VALUE, as sshpass, docker login and unzip take it (mkdir -p takes a folder); -k and -a of two others
    r"""(?P<p>(?<!mkdir)\s-[pP]\s*["']?)$|\b(?:redis-cli|openssl)\b[^\n]{0,80}\s-[akK]\s*["']?$"""
    # curl -u name:VALUE, smbclient -U name%VALUE
    r"""|\s(?:-[uU]|--(?:proxy-)?user)[\s=]*["']?[^\s:"'%]+[:%]$""")
# Programs that take the password as a word of its own, or behind an option no other rule knows.
_PROGRAM_FOR_A_SECRET = re.compile(
    r"\b(?:(?:vault\s+(?:login|operator\s+unseal)|bw\s+unlock)(?:\s+-[\w-]+(?:=\S+)?){0,4}|bw\s+login\s+\S+|rclone\s+obscure"
    r"|ansible-vault\s+encrypt_string|wpa_passphrase\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)"
    r"|htpasswd\b[^\n|;&]{0,80}\s-[A-Za-z]*b[A-Za-z]*\s[^\n|;&]*?|convertto-securestring(?:\s+-string)?"
    r"|(?:ldap[a-z]+\b[^\n|;&]{0,80}\s-[wsa]|ssh-keygen\b[^\n|;&]{0,80}\s(?-i:-N)|security\b[^\n|;&]{0,80}\s-w"
    r"|(?:keytool|jarsigner)\b[^\n|;&]{0,80}\s-[a-z]*(?:store|key)pass)"
    r"|(?:cryptsetup|passwd|gpg|docker|podman|sudo|su|vault|bw|keepassxc-cli|pass)\b[^\n|;&]{0,80}<<<)\s*[\"']?$", re.IGNORECASE)
# The same words, and code, with up to 40 characters of the same line in between
_VALUE_LATER = re.compile(
    r"(?:" + _SECRET_WORDS + r"""|pass|recuperare|(?<![A-Za-z])(?:cod(?:e|es|ul)?|chei[ae]?))\b[^\n]{0,39}[\s"'`=:(]$""", re.IGNORECASE)
_LOOK_BACK = 120
# https://name:VALUE@host, https://VALUE@host
_IN_A_LOGIN = re.compile(r"://[^\s/@]*$"), re.compile(r"[^\s/@]{0,80}@")
# mysqldump -pVALUE
_GLUED_TO_ITS_OPTION = re.compile(r"-[pP][^/]+")
# echo VALUE | docker login --password-stdin
_READ_AS_A_PASSWORD = re.compile(
    r"""["']?\s*\|[^\n|]{0,120}?(?:password-stdin|passphrase-fd|passwd|sudo\s[^\n|]{0,40}?-S\b"""
    r"""|\bcryptsetup\b|\b(?:docker|podman)\s+secret\s+create\b|\bpass\s+insert\b|\bkeepassxc-cli\b)""")
# echo VALUE > pass.txt, printf VALUE | tee -a ~/.vault-password
_KEPT_AS_A_PASSWORD = re.compile(
    r"""["']?\s*(?:>{1,2}|\|\s*tee(?:\s+-a)?\s)\s*["']?[^\s"'|;&]{0,120}?"""
    r"""(?:(?<!com)(?<!by)pass(?:word|phrase|code|wd)?s?|(?<![A-Za-z])(?:pin|pwd?|secrets?|keys?|tokens?)|parol[a\u0103])(?![A-Za-z])""", re.IGNORECASE)


#: The ID of a conversation as the hub writes it, not as a part of a longer word.
_SESSION_ID = re.compile(r"(?<![A-Za-z0-9_-])session_[0-9a-f]{32}(?![A-Za-z0-9_-])")


def shannon_entropy(value: str) -> float:
    """Shannon entropy of `value` in bits per character (0 for empty)."""
    if not value:
        return 0.0
    n = len(value)
    shares = [value.count(ch) / n for ch in set(value)]
    return -sum(share * math.log2(share) for share in shares)


def _missing(text: str) -> int:
    """What *text* takes when it is no word at all, below zero: the more characters, the more."""
    mixed = not text.isdigit() and text[1:] != text[1:].lower() and text != text.upper()
    return -sum(_DIGIT if ch.isdigit() else _MIXED_LETTER if mixed else _LETTER for ch in text)


def _number(digits: str) -> int:
    return 0 if _YEAR.fullmatch(digits) else _missing(digits)


def _word(text: str) -> int:
    """The evidence that the letters *text* are one word, over what a text of that length takes."""
    word = text.lower()
    if word in KNOWN_WORDS or any(
            word[:cut] in KNOWN_WORDS and word[cut:] in KNOWN_WORDS for cut in range(3, len(word) - 2)):
        return _KNOWN
    evidence = (_BIT * sum(LIKELIER[pair] for pair in map(str.__add__, "^" + word, word))
                - _TAKES_A_LETTER * len(word) - _TAKES_MORE * max(0, len(word) - 8))
    if len(word) >= 8 and _ALTERNATING.fullmatch(word):
        evidence -= _ALTERNATES * len(word)
    if len(word) > 3 and text[0].isupper() and text[1:].islower():
        evidence += _CAPITALISED
    return evidence if len(word) <= _LONGEST_WORD else min(evidence, _missing(text))


@lru_cache(maxsize=8192)
def _evidence(part: str) -> tuple[int, ...]:
    """The evidence for a name in one part between ``/``, ``-`` and ``_``, for each piece it is made of.

    Above zero for a word, zero for a year, below zero for a number, a mark such as ``h604`` and
    letters that are no word. :func:`_where_a_key_starts` adds it up over the neighbours.
    """
    if part.lower() in KNOWN_WORDS or part.lower() in PICTURE_PREFIXES:
        return (_KNOWN,)
    if part.isdigit():
        return (_number(part),)
    if part.isalpha():
        words = [part]
        if not (part.islower() or part.isupper() or part[1:].islower()):
            words = _JOINED_WORDS.findall(part)
            if not _JOINED.fullmatch(part) or len(part) < 3 * len(words):
                return (_missing(part),)
        found = tuple(map(_word, words))
        # One doubtful word makes the part doubtful, whatever it is joined to.
        if min(found) >= 0:
            return found
        return (sum(min(0, piece) for piece in found) - (_GLUED if len(words) > 1 else 0),)
    if _PLAIN_NUMBER.fullmatch(part):
        return (-_BIT,)
    if numbered := _NUMBERED.fullmatch(part):
        word, digits = numbered.groups()
        if word.lower() in PICTURE_PREFIXES:
            return (-_PICTURE,)
        short = len(digits) <= 2 or _YEAR.fullmatch(digits)
        # An unknown word with a long number is how first passwords are made (Kak66932, Jili4066, Wenjon2145).
        if len(digits) <= 4 and (word.lower() in KNOWN_WORDS or (len(word) >= 4 and short)):
            return (_word(word.lower()) - (0 if word.lower() in KNOWN_WORDS else _GLUED), _number(digits))
        if len(word) <= 2 and _YEAR.fullmatch(digits):
            return (_missing(word),)
    if (measure := _MEASURE.fullmatch(part)) and measure.group(2).lower() in KNOWN_WORDS:
        return (_missing(measure.group(1)), 0)
    return (-_SHORT_HASH if _HASH.fullmatch(part) else _missing(part),)


def _where_a_key_starts(run: str) -> int | None:
    """None when *run* is a path or a name in plain words, such as ``/home/ana/2026-12/invoices-paid``.

    Else where the folder or the name begins that holds what may be a key, 0 when that is not clear.

    The evidence of the parts is added up from left to right, starting again wherever it is above zero,
    so neighbours are judged together: short random groups make one key, whatever joins them, until a word
    stands between them. More than ``_SLACK`` may not be missing anywhere, and after a part such as ``keys`` or ``password`` hardly
    anything. Three neighbours of one length that are not listed words have to do better still, ten digits
    outside dates are the most, and a third of the letters at least stand in small-letter words.
    """
    if len(run) > _LONGEST_NAME:
        return 0
    evidence = since = count = digits = at = 0
    row: list[tuple[int, int, int]] = []        # the last neighbours of one length: length, evidence, where
    slack = _SLACK
    for segment in run.split("/"):
        start, at = at, at + len(segment) + 1
        if "19" in segment or "20" in segment:
            segment = _DATE.sub("2000", segment)
        for part in segment.replace("_", "-").split("-"):
            if not part:
                continue
            found = _evidence(part)
            count += 1
            digits += 0 if _YEAR.fullmatch(part) else sum(map(str.isdigit, part))
            for piece in found:
                alone = evidence == 0
                if alone:
                    since = start
                evidence = min(0, evidence + piece)
                # A short part between plain ones is no key, however little it looks like a word.
                if evidence < -slack and not (alone and slack == _SLACK and _missing(part) >= -slack):
                    return since
            if len(part) < 4 or part.lower() in KNOWN_WORDS:
                row = []
            else:
                row = [*(row[-2:] if row and row[0][0] == len(part) else ()), (len(part), sum(found), start)]
                if len(row) == 3 and sum(item[1] for item in row) < 2 * _BIT:
                    return row[0][2]
            if slack == _SLACK and _NAMES_A_SECRET.search(part):
                slack, evidence = _SLACK_AFTER, 0
    small = [len(word) for word in re.findall(r"[a-z]{3,}", run)]
    if (count < 3 or digits > _MOST_DIGITS or max(small, default=0) < 5
            or 3 * sum(small) < sum(map(str.isalpha, run))):
        return 0
    return None


def _shown_of(run: str) -> str:
    """The folders of the path *run* before the one that may hold a key, or nothing.

    They say which file a line is about. Only a path from the root has any, and what is shown has to
    read as a name by itself.
    """
    start = (_where_a_key_starts(run) or 0) if run.startswith("/") else 0
    folders = run[:start]
    return "" if _is_random(folders) and _where_a_key_starts(folders) is not None else folders


def _is_random(run: str) -> bool:
    """The entropy and the mix of characters that a generated key has; a path can have them too."""
    if shannon_entropy(run) < _MIN_ENTROPY_BITS:
        return False
    # Require character-class diversity typical of generated tokens; a run
    # that is purely one class (all lowercase letters) is more likely an
    # identifier/slug than a key.
    return sum(any(map(kind, run)) for kind in (str.isdigit, str.isupper, str.islower)) >= 2


def looks_like_high_entropy_secret(value: str) -> bool:
    """True if `value` contains a long, high-entropy secret-shaped token.

    Precision-first: requires a ≥32-char base64/hex-ish run *and* a Shannon
    entropy above ~3.6 bits/char, plus a digit-or-mixed-case signal so that
    long all-lowercase identifiers (e.g. a hyphen-free German compound word or
    a 32-char slug) don't trip it. English prose, with its low per-character
    entropy and word boundaries, stays clean, and so does a path or a dated file
    name made of plain words (:func:`_where_a_key_starts`).

    What the exception for names costs, measured on 20000 random keys or more of each shape that the
    rule caught before (``tests/test_security_scanner.py`` holds the shapes and their limits). One
    random part in a longer path passes for a word or a number:

    * always: up to five letters of one case, up to four letters and digits, up to six digits; nearly
      always: a short hash of six or seven hex characters, five small letters and digits;
    * letters of one case: 8 % at 6 letters, 4 % at 7, 2 % at 8, 0.6 % at 10, 0.1 % at 12, 0.01 % at 16;
    * letters of one case with digits: 3 % at 6 characters, 1 % at 7, 0.3 % at 8, under 0.01 % at 12;
    * both cases: 2.4 % at 6, 0.3 % at 8, 0.05 % at 12; with digits 1.1 %, 0.14 % and under 0.01 %;
    * small letters with a capital in front: 15 % at 6, 9 % at 8, 3 % at 10;
    * a first password of one to three syllables and four or five digits: about 1 % or less, one that ends
      in a year, but 3 % for three letters and four digits (Mar2145 is a word); with two digits 12 %
      (Wenjon21) to 40 % (Kovit21);
    * eight letters made to be pronounced, which no table of letters tells from a word: 20 to 34 %, and 57
      to 68 % with a capital in front.

    Groups are judged together, whatever joins them. Three or more of four random characters or longer pass
    in 0.2 % or less (an Apple password too), three with shorter ones in 1 to 2 %; with a capital in front
    of each group three pass in up to 2 % and two in 18 to 30 %. Groups made to be pronounced pass far more
    often, two of five letters in half of the cases, three of three in 39 %. Two groups: 3.5 % for
    4-4 letters, 2.4 % for 5-5, 3 % and 0.5 % with digits, 1.8 % for 4-4 digits, 0.15 % for a 5-5 hex
    code, 6 % for four letters and four digits, 12 % for 3-3 letters. A plain word between two groups
    parts them: two numbers of four digits then always pass. Behind a part such as ``password`` or
    ``recovery-codes``: a number only when it is a year, 8 random letters in 0.3 %, 8 made to be pronounced
    in 3 %, with a capital in front in 20 %.

    A passphrase of five words joined by ``-`` or ``_`` passes mostly, in 45 to 99 cases of a hundred: it cannot
    be told from a name, only by what stands around it (:func:`_is_a_stated_value`).

    The other side, still masked: of this repository's paths under a home folder 1.7 % (46.7 % before),
    of 210 invented personal and home-server paths 8 % (all but one before), of the system and library
    paths of one Linux machine about 30 % (63 % before), most often for a name whose letters are uncommon.
    """
    return any(_is_random(run) and _where_a_key_starts(run) is not None for run in _HIGH_ENTROPY_RUN.findall(value))


def _is_named_as_a_secret(before: str) -> bool:
    """Whether the text *before* a value ends by calling it a key or a password."""
    # b'VALUE' and u'VALUE', as Python writes them
    said = re.sub(r"\b[bru](?=[\"']$)", "", before).rstrip(_MARKS)
    marks = before[len(said):]
    if len(marks) > _MOST_MARKS:
        return False
    if _ENDS_IN_SECRET.search(said):
        return True
    says = any(mark in marks for mark in (":", "=", "->", "\u2192")) or _SAYS_WHAT_FOLLOWS.search(said)
    return bool(says and _NAMES_WHAT_FOLLOWS.search(said[-60:].rsplit("\n", 1)[-1]))


def _is_a_stated_value(text: str, start: int, run: str) -> bool:
    """Whether *run*, at *start* of *text*, is the value of something that *text* calls a key or a password.

    Such a value stays a secret even when it reads as a name (``--key Vessel-Plywood-Anthem4-Crinkle-Dove``),
    also in the login of an address and glued to ``-p``. A path from the root is the place of a key and not
    its value.
    """
    if not _is_random(run):
        return False
    before, after = text[max(0, start - _LOOK_BACK):start], text[start + len(run):start + len(run) + 160]
    # The two slashes of an address without a name before the value belong to the run.
    login, host = _IN_A_LOGIN
    slashes = 2 if run.startswith("//") else 0
    if login.search(before + run[:slashes]) and "/" not in run[slashes:] and host.match(after):
        return True
    if run.startswith("/"):
        return False
    if _GLUED_TO_ITS_OPTION.fullmatch(run) and (not before or before[-1] in " \t\n\"'"):
        return True
    if _is_named_as_a_secret(before):
        return True
    option = _OPTION_FOR_A_SECRET.search(before)
    if option and not ("/" in run and option.group("p")):
        return True
    return "/" not in run and bool(_READ_AS_A_PASSWORD.match(after) or _KEPT_AS_A_PASSWORD.match(after)
                                   or _PROGRAM_FOR_A_SECRET.search(before))


def states_a_secret(text: str) -> bool:
    """Whether typed *text* gives a long random or worded value after a word such as key, code or password."""
    return any(_is_random(m.group()) and not m.group().startswith("/")
               and _VALUE_LATER.search(text[max(0, m.start() - _LOOK_BACK):m.start()])
               for m in _HIGH_ENTROPY_RUN.finditer(text))


def mask_stated(text: str) -> str:
    """*text* without the values that stand up to 40 characters after a word such as key, code or password.

    For a request to approve, where a value shown is a value sent to a phone. A run with a ``/`` is a file
    here: a passphrase has none, and a key with one is masked for its letters.
    """
    def mask(found: re.Match) -> str:
        run = found.group()
        stated = "/" not in run and _is_random(run) and _VALUE_LATER.search(
            text[max(0, found.start() - _LOOK_BACK):found.start()])
        return "[REDACTED:stated_secret]" if stated else run

    return _HIGH_ENTROPY_RUN.sub(mask, text)


# ── Romanian identifier validators ────────────────────────────────────────────
# CNP control-digit constant (the 13th digit is derived from the first 12).
_CNP_KEY = (2, 7, 9, 1, 4, 6, 3, 5, 8, 2, 7, 9)


def is_valid_cnp(value: str) -> bool:
    """True if `value` is a structurally valid Romanian CNP (Cod Numeric Personal).

    Checks the embedded birth month/day for plausibility and verifies the
    official control digit, so random 13-digit runs are not flagged.
    """
    if len(value) != 13 or not value.isdigit():
        return False
    digits = [int(c) for c in value]
    month = digits[3] * 10 + digits[4]
    day = digits[5] * 10 + digits[6]
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    total = sum(d * k for d, k in zip(digits[:12], _CNP_KEY))
    control = total % 11
    if control == 10:
        control = 1
    return control == digits[12]


def is_valid_iban(value: str) -> bool:
    """True if `value` passes the ISO 7064 mod-97 IBAN checksum."""
    v = value.replace(" ", "").upper()
    if len(v) < 5:
        return False
    rearranged = v[4:] + v[:4]
    digits: list[str] = []
    for ch in rearranged:
        if ch.isdigit():
            digits.append(ch)
        elif "A" <= ch <= "Z":
            digits.append(str(ord(ch) - 55))  # A=10 … Z=35
        else:
            return False
    return int("".join(digits)) % 97 == 1


class BaseScanner:
    scanner_id: str = "base"

    def fingerprint(self) -> str:
        material = {
            "id": self.scanner_id,
            "version": SCANNER_RULESET_VERSION,
            "patterns": [
                {
                    "name": name,
                    "pattern": pattern.pattern,
                    "flags": pattern.flags,
                    "threat": threat.value,
                    "description": description,
                }
                for name, pattern, threat, description in self._compiled
            ],
        }
        raw = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def scan(self, text: str) -> ScanResult:
        raise NotImplementedError

    def redact(self, text: str) -> str:
        raise NotImplementedError


class SecretScanner(BaseScanner):
    scanner_id = "secrets"

    PATTERNS: dict[str, tuple[str, ThreatLevel, str]] = {
        # OpenAI keys are ≥40 chars. The negative lookahead keeps this from
        # pre-empting the more specific `sk-ant-` (Anthropic) format; Stripe
        # uses an underscore (`sk_`) so it can't collide here.
        "openai_key": (r"sk-(?!ant-)[A-Za-z0-9_-]{40,}", ThreatLevel.CRITICAL, "OpenAI API key"),
        "anthropic_key": (r"sk-ant-[A-Za-z0-9_-]{20,}", ThreatLevel.CRITICAL, "Anthropic API key"),
        "aws_access_key": (r"(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[0-9A-Z]{16}", ThreatLevel.CRITICAL, "AWS access key"),
        "github_token": (r"(?:ghp|gho|ghs|ghr|github_pat)_[A-Za-z0-9_]{36,}", ThreatLevel.CRITICAL, "GitHub token"),
        # A personal, deploy, runner, job or other GitLab token (`glpat-`, `gldt-`, `glrt-`, …).
        "gitlab_token": (r"gl(?:pat|dt|rt|rtr|cbt|ptt|ft|imt|agent|soat|ffct|oas)-[A-Za-z0-9_-]{20,}", ThreatLevel.CRITICAL, "GitLab token"),
        "huggingface_token": (r"hf_[A-Za-z0-9]{34,}", ThreatLevel.CRITICAL, "Hugging Face token"),
        "npm_token": (r"npm_[A-Za-z0-9]{36,}", ThreatLevel.CRITICAL, "npm token"),
        "nvidia_key": (r"nvapi-[A-Za-z0-9_-]{40,}", ThreatLevel.CRITICAL, "NVIDIA API key"),
        # Quoted or bare assignment; the bare form requires a credential-ish
        # value (no whitespace, ≥6 chars) so `password = ` placeholders or short
        # words rarely fire.
        "password_assignment": (r"""(?i:password|passwd|pwd)\s*[=:]\s*(?:['"]([^\s'"]{4,})['"]|([^\s'"]{6,}))""", ThreatLevel.HIGH, "Password assignment"),
        # Require a credential-bearing URL: scheme://user:pass@host. Bare
        # `scheme://host/path` (no embedded creds) is no longer flagged.
        "db_connection_string": (r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s:/@]+:[^\s:/@]+@[^\s/]+", ThreatLevel.HIGH, "Database connection string"),
        # The sign-in of a web address, a proxy's above all (H281): https://name:VALUE@host. Not a
        # placeholder such as name:password@ or name:API_KEY@ in a line that explains how to write one,
        # and not a list that goes on behind a port of this computer (http://localhost:3000,me@example.com).
        "url_login": (r"""(?<=://)(?!(?i:localhost|127(?:\.\d{1,3}){3}):\d{1,5}[,;])[^\s:/@"'<>{}$*]{0,80}:"""
                      r"""(?!(?i:(?:my|your|the|user|db|api|auth|access)?[-_]?(?:pass|passwd|password|parola|secret|token|key))@)"""
                      r"""[^\s:/@"'<>{}$*]{6,200}@(?=[^\s/@])""",
                      ThreatLevel.HIGH, "Sign-in in a web address"),
        "private_key": (r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", ThreatLevel.CRITICAL, "Private key"),
        "slack_token": (r"xox[bpors]-[A-Za-z0-9\-]{10,}", ThreatLevel.HIGH, "Slack token"),
        "stripe_key": (r"(?:sk|pk|rk)_(?:test|live)_[A-Za-z0-9]{20,}", ThreatLevel.CRITICAL, "Stripe key"),
        # GCP service-account JSON key: the `"type": "service_account"` marker
        # paired with a `"private_key"` field (order-independent, whitespace
        # tolerant) is a near-unique signature.
        "gcp_service_account": (r'"type"\s*:\s*"service_account"[\s\S]{0,400}?"private_key"\s*:', ThreatLevel.CRITICAL, "GCP service-account key"),
        "azure_storage_key": (r"AccountKey=[A-Za-z0-9+/]{86}==", ThreatLevel.CRITICAL, "Azure storage account key"),
        "generic_api_key": (r"""(?i:api_key|secret_key|auth_token)\s*[=:]\s*['"]([^'"]{8,})['"]""", ThreatLevel.HIGH, "Generic API key/secret"),
        "jwt": (r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", ThreatLevel.HIGH, "JWT"),
        "bearer_token": (r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}", ThreatLevel.HIGH, "Bearer token"),
        # Telegram bot token (`<bot_id>:<35-char auth>`) — this system's primary
        # control channel runs on one (`TELEGRAM_BOT_TOKEN`), so a leak in an
        # echoed/ingested message would hand over the bot. The numeric id + colon
        # + exactly-35 base64url chars is a near-unique shape; the trailing
        # negative lookahead pins the auth length so a longer run can't slip past.
        "telegram_bot_token": (r"(?:\b|(?<=/bot))\d{6,12}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])", ThreatLevel.CRITICAL, "Telegram bot token"),
        # Google API key (`AIza` + 35 chars) — the format of this system's
        # `GEMINI_API_KEY`. The `AIza` prefix never occurs in prose, so it is
        # case-sensitive (below) and effectively zero-false-positive.
        "google_api_key": (r"AIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])", ThreatLevel.CRITICAL, "Google API key"),
        # Generic catch-all for long, high-entropy tokens that don't match a
        # known vendor format. Gated by the entropy validator below to keep
        # false positives near zero.
        "high_entropy_secret": (r"[A-Za-z0-9+/_-]{32,}", ThreatLevel.HIGH, "High-entropy secret"),
    }

    # Pattern names whose regex must be matched case-sensitively. Key formats
    # (OpenAI/Anthropic/AWS/Stripe/Azure) carry meaningful case, so IGNORECASE
    # would broaden them and let `SK-…` style prose tokens false-positive.
    CASE_SENSITIVE = frozenset({
        "openai_key", "anthropic_key", "aws_access_key", "github_token",
        "stripe_key", "azure_storage_key", "google_api_key", "high_entropy_secret",
        "gitlab_token", "huggingface_token", "npm_token", "nvidia_key",
    })

    # Patterns whose regex matches must additionally pass a heuristic validator
    # to count as findings — mirrors PIIScanner's checksum gating.
    VALIDATORS: dict[str, Callable[[str], bool]] = {
        "high_entropy_secret": looks_like_high_entropy_secret,
    }

    def __init__(self, extra_patterns: dict | None = None):
        #: Whether the hub gave an ID in the form ``session_<32 hex digits>`` to a conversation of its own
        #: (``session_transcript.reader_scanner``). Such an ID stays readable where the text does not call it
        #: a key or a password. With None, as in the log, it is masked like any long random text.
        self.own_ids: Callable[[str], bool] | None = None
        self._compiled: list[tuple[str, re.Pattern, ThreatLevel, str]] = []
        for name, (pattern, threat, desc) in self.PATTERNS.items():
            flags = 0 if name in self.CASE_SENSITIVE else re.IGNORECASE
            try:
                self._compiled.append((name, re.compile(pattern, flags), threat, desc))
            except re.error:
                pass
        # AUD-18 (opt-in): user-supplied extra redaction patterns so a deployment
        # can scrub its own secret formats. The constructor arg wins (tests); else
        # read JARVIS_SCANNER_EXTRA_PATTERNS (JSON {name: regex}). Compiled
        # IGNORECASE at HIGH threat; an invalid regex is skipped so a bad pattern
        # can't break scanning. No config → no change (default path unaffected).
        extras = extra_patterns if extra_patterns is not None else _extra_patterns_from_env()
        for name, pattern in extras.items():
            try:
                self._compiled.append((str(name), re.compile(str(pattern), re.IGNORECASE),
                                       ThreatLevel.HIGH, f"custom pattern: {name}"))
            except re.error:
                logger.debug("ignoring invalid custom scanner pattern %r", name)

    def _counts(self, validator: Callable[[str], bool], match: re.Match) -> bool:
        run = match.group()
        if _is_a_stated_value(match.string, match.start(), run):
            return True
        if not validator(run):
            return False
        if self.own_ids is None:
            return True
        rest = _SESSION_ID.sub(lambda found: "conversation" if self.own_ids(found.group()) else found.group(), run)
        return rest == run or validator(rest)

    def _masked(self, name: str, validator: Callable[[str], bool], match: re.Match) -> str:
        if not self._counts(validator, match):
            return match.group()
        stated = _is_a_stated_value(match.string, match.start(), match.group())
        return ("" if stated else _shown_of(match.group())) + f"[REDACTED:{name}]"

    def scan(self, text: str) -> ScanResult:
        result = ScanResult()
        for name, pattern, threat, desc in self._compiled:
            validator = self.VALIDATORS.get(name)
            for match in pattern.finditer(text):
                if validator and not self._counts(validator, match):
                    continue
                result.findings.append(ScanFinding(
                    pattern_name=name,
                    matched_text=match.group(),
                    threat_level=threat,
                    start=match.start(),
                    end=match.end(),
                    description=desc,
                ))
        return result

    def redact(self, text: str) -> str:
        for name, pattern, threat, desc in self._compiled:
            validator = self.VALIDATORS.get(name)
            if validator:
                text = pattern.sub(lambda m, _n=name, _v=validator: self._masked(_n, _v, m), text)
            else:
                text = pattern.sub(f"[REDACTED:{name}]", text)
        return text


class PIIScanner(BaseScanner):
    scanner_id = "pii"

    PATTERNS: dict[str, tuple[str, ThreatLevel, str]] = {
        "email": (r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", ThreatLevel.MEDIUM, "Email address"),
        "us_ssn": (r"\b\d{3}-\d{2}-\d{4}\b", ThreatLevel.CRITICAL, "US Social Security Number"),
        "credit_card_visa": (r"\b4\d{3}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b", ThreatLevel.CRITICAL, "Visa credit card"),
        "credit_card_mastercard": (r"\b5[1-5]\d{2}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b", ThreatLevel.CRITICAL, "Mastercard credit card"),
        "credit_card_amex": (r"\b3[47]\d{2}[\s-]?\d{6}[\s-]?\d{5}\b", ThreatLevel.CRITICAL, "Amex credit card"),
        "us_phone": (r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b", ThreatLevel.MEDIUM, "US phone number"),
        # Romania-specific (this is a RO-first system).
        "ro_cnp": (r"\b[1-9]\d{12}\b", ThreatLevel.CRITICAL, "Romanian CNP (national ID)"),
        "ro_iban": (r"\b[Rr][Oo]\d{2}[A-Za-z]{4}[A-Za-z0-9]{16}\b", ThreatLevel.HIGH, "Romanian IBAN"),
        "ro_phone": (r"(?<![\d+])(?:(?:\+|00)40|0)7\d{8}(?!\d)", ThreatLevel.MEDIUM, "Romanian mobile number"),
    }

    # Patterns whose regex matches must additionally pass a checksum/structural
    # validator to count as findings — keeps false positives near zero.
    VALIDATORS: dict[str, Callable[[str], bool]] = {
        "ro_cnp": is_valid_cnp,
        "ro_iban": is_valid_iban,
    }

    def __init__(self):
        self._compiled: list[tuple[str, re.Pattern, ThreatLevel, str]] = []
        for name, (pattern, threat, desc) in self.PATTERNS.items():
            try:
                self._compiled.append((name, re.compile(pattern), threat, desc))
            except re.error:
                pass

    def scan(self, text: str) -> ScanResult:
        result = ScanResult()
        for name, pattern, threat, desc in self._compiled:
            validator = self.VALIDATORS.get(name)
            for match in pattern.finditer(text):
                if validator and not validator(match.group()):
                    continue
                result.findings.append(ScanFinding(
                    pattern_name=name,
                    matched_text=match.group(),
                    threat_level=threat,
                    start=match.start(),
                    end=match.end(),
                    description=desc,
                ))
        return result

    def redact(self, text: str) -> str:
        for name, pattern, threat, desc in self._compiled:
            validator = self.VALIDATORS.get(name)
            if validator:
                # Only redact matches that pass the validator; leave the rest
                # untouched (a non-CNP 13-digit number stays as-is).
                text = pattern.sub(
                    lambda m, _n=name, _v=validator: (
                        f"[REDACTED:{_n}]" if _v(m.group()) else m.group()
                    ),
                    text,
                )
            else:
                text = pattern.sub(f"[REDACTED:{name}]", text)
        return text
