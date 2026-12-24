"""
pairing.py — H12.19 Inbound sender pairing / approval (anti-abuse).

Today an unknown sender on a chat channel is silently dropped against a static
``allowed_users`` list. This adds a *governed pairing flow* — the human-sender
mirror of the H16.2 A2A peer allowlist:

* **On by default (Hermes absorption 5b).** A stranger who finds the bot is held
  until the owner pairs them. ``JARVIS_CHANNEL_PAIRING=0`` switches the gate off and
  ``is_allowed`` then returns True for everyone — at which point the boot guard
  (``boot_guards.assert_guarded_channels``) demands a per-channel allowlist or an
  explicit ``JARVIS_CHANNEL_OPEN=1`` acknowledgement before a chat bot may start.
* **Known senders pass.** An approved ``(channel, sender_id)`` is allowed through
  immediately.
* **Unknown senders are held, not run.** First contact from an unknown sender
  creates a *pending* request the owner approves / rejects / blocks out-of-band —
  exactly like the A2A inbox / H6.2 decision queue. Nothing the unknown sender
  says reaches the orchestrator until approved. Only a direct message opens a
  request: in a group the gateway asks ``is_allowed`` alone, so an unpaired
  member is held with nothing recorded (``Gateway._room_admission``, H059). The
  sender is told once per attempt window that the message waits for the owner
  (:class:`HeldReply`); with ``channels.unknown_dm`` set to ``ignore`` nothing is
  told and nothing is filed.
* **Optional pairing code.** The owner can set a rotating code; a sender that
  presents it is auto-approved (self-service) without an owner tap.
* **Deeplink pairing (the 60-second path).** The owner mints a single-use,
  short-lived token and opens ``https://t.me/<bot>?start=<token>`` on their phone;
  Telegram delivers ``/start <token>`` and the first sender to redeem it is
  approved. This is the activation lever — copying a code between two devices is
  where people give up — and it is safe because the token is **one-use**, expires
  in minutes, is compared in constant time, and is never logged. A link that could
  pair twice would pair whoever saw the screen after the owner did.
* **The owner's own ids pass.** A channel allowlist (``TELEGRAM_ALLOWED_USER_IDS``)
  names the owner; those senders are allowed without a pairing record, so an
  install that upgrades with an allowlist is not locked out of its own bot. The
  boot guard treats the allowlist as an equivalent guard, and this is what makes
  that true at runtime. (Hermes absorption 5b)
* **Anti-abuse.** Pairing attempts are rate-limited per ``(channel, sender)``, the
  pending list is bounded, and wrong pairing-code guesses are throttled *globally*
  — sender ids on a webhook or an HTTP request are attacker-chosen, so a
  per-sender bucket alone never binds on a code brute-force. (Hermes absorption 5b)
* **Five wrong codes close code checks for an hour.** Those limits are rates, and
  a rate refills; this is a lockout, and waiting does not refill it. It is
  consulted *before* a code is compared, so while it holds the right code is
  refused exactly like a wrong one, and it is written to the store, so a restart
  resets neither the count nor the hour. The owner is never behind it: approving
  by hand and pairing links keep working, and setting a new code ends it. See
  ``_MAX_CODE_FAILURES``. (H497)
* **Neither credential is written down.** The pairing code and every outstanding
  deeplink token are kept as a *salted digest only* — the code under its own salt,
  each link keyed by an opaque id with the token's digest inside the entry.
  Verifying is a hash-then-``compare_digest``, so it stays constant-time and the
  deeplink failure reasons stay indistinguishable.

  **What that is worth, credential by credential.** A deeplink token is 192 bits
  from ``token_urlsafe(24)``: its digest is not recoverable, full stop. The
  pairing code is whatever the owner typed, and a digest of a low-entropy secret
  is a *work factor*, never a wall — the first cut of this module claimed the
  store "holds nothing that can pair anybody", and a four-digit code was
  recovered from it by exhausting 10,000 candidates in 0.006 s, then used to
  pair. The code is therefore stretched (PBKDF2-HMAC-SHA256, see
  ``_CODE_ROUNDS``), which multiplies that cost by the round count rather than
  removing it: a four-digit code becomes minutes instead of milliseconds, and an
  eight-character code from a mixed alphabet becomes infeasible. Nothing here
  enforces a floor on what the owner types, and generating the code for them —
  the row's own prescription, eight characters from a 32-character unambiguous
  alphabet — is not implemented. A file
  written by an earlier release still carries them in the clear; it is accepted
  once on open and rewritten hashed, keeping each link's channel and expiry so an
  upgrade never locks the owner out or resurrects a spent link. (H497)

File-backed (JSON at ``data_path("sender_pairing.json")`` — ``memory_logs/`` in a
plain checkout, ``$JARVIS_HOME`` when the data root is relocated), pure-Python,
offline-testable.

**One instance per process.** The file is read once, at construction, and every save
writes the whole in-memory state back. A second ``SenderPairing`` over the same file
is therefore not a second view of the store but a second store: a link spent through
one is still outstanding in the other, and the other's next save — any save; a
stranger knocking is enough — puts the spent link back on disk, where a third
instance redeems it again. That is precisely the "pair twice" the deeplink promise
above forbids, and it once happened in production: the Telegram adapter built a
throwaway ``SenderPairing()`` per ``/start <token>`` while the orchestrator held the
long-lived one. The orchestrator's ``sender_pairing`` is the one instance — the
gateway gates on it, the pairing router mints and revokes on it, and every adapter
that redeems a link is handed it at construction (``TelegramChannel(pairing=...)``).
An adapter without one refuses to pair rather than opening its own.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import secrets
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Optional

from agents.core.paths import data_path
from agents.core.security.auth_audit import submit_auth_event

from ..persistence import JsonStore

logger = logging.getLogger(__name__)

DEFAULT_PATH = data_path("sender_pairing.json")

ALLOWED = "allowed"
PENDING = "pending"
BLOCKED = "blocked"
UNKNOWN = "unknown"

_MAX_PENDING = 200          # bound the pending inbox (anti-flood)
_ATTEMPT_WINDOW = 600.0     # rate-limit window for pairing attempts (10 min)
_MAX_ATTEMPTS = 5           # attempts allowed per (channel, sender) per window
# New requests filed store-wide per window. The pending inbox drops its oldest request when
# it is full, and the per-sender bucket does not bind someone who writes from many ids (or
# names many channels), so without this a short burst pushes real requests out. (H059)
_MAX_NEW_REQUESTS = 50
# Wrong pairing-code guesses tolerated store-wide per window, whatever the sender id
# says. The per-sender bucket is keyed on an id the caller chooses, so on its own it
# never binds; this one does. A code is meant for one or two devices in the next few
# minutes, so the bound can be small. (Hermes absorption 5b)
_MAX_CODE_GUESSES_PER_WINDOW = 10
# Five wrong codes close code checks for an hour (H497). The two limits above are
# RATES, and a rate refills: ten guesses every ten minutes is 1,440 a day, a
# four-digit code is gone inside a week, and the budget lives in memory, so a
# restart hands out a fresh window. This is a different shape. Every fifth wrong
# code, however slowly the five arrive, closes code checks for a full hour, and the
# count and the deadline are written to the store, so neither patience nor a
# restart resets them. Store-wide for the reason the budget is: the sender id and
# the channel are whatever the caller writes. It does not replace the budget: that
# one counts every presented code, right or wrong, and still bounds how often a
# stranger can make the KDF run.
_MAX_CODE_FAILURES = 5
_CODE_LOCKOUT_SECONDS = 3600.0

# Deeplink tokens. Short by design: the link is meant to be tapped in the next
# minute, on a phone the owner is holding. A longer window buys nothing and keeps
# a working credential alive in a chat log or a screenshot.
DEEPLINK_TTL_SECONDS = 300.0
_MAX_DEEPLINKS = 20         # bound outstanding links; minting a new one is cheap
# 32 bytes of urlsafe randomness. Telegram's `start` payload allows 64 chars, and
# guessing this is not a threat model anyone needs to worry about.
_DEEPLINK_BYTES = 24

# At-rest hashing for both credentials (H497). 128 bits of per-credential salt, so
# two installs with the same pairing code do not share a digest and a precomputed
# table buys nothing.
#
# The two credentials are hashed DIFFERENTLY, and the reason is the threat, not the
# convenience. A deeplink token is plain SHA-256 on purpose: ``redeem_deeplink``
# hashes the candidate once per OUTSTANDING LINK, so a deliberately slow hash there
# hands any stranger who can send `/start junk` a CPU lever — and at 192 bits of
# entropy there is nothing for stretching to buy.
#
# The pairing code is stretched, because none of that applies to it. It is verified
# once per attempt in ``_code_matches``, not once per link; it is whatever the owner
# typed; and the first cut of this module defended leaving it unstretched by
# pointing at the store-wide guess budget, which is an ONLINE control held in
# memory. That budget has no bearing on an attacker who has READ THE FILE, which is
# exactly the threat at-rest hashing answers — and against that attacker a 4-digit
# code fell in 0.006 s. Stretching does not make a weak code strong; it charges the
# attacker the round count for every candidate, which is the only thing a KDF can
# honestly promise.
_SALT_BYTES = 16
#: PBKDF2-HMAC-SHA256 rounds for the pairing code. ~90 ms per attempt here, which a
#: human typing a code never notices and which the store-wide guess budget bounds
#: anyway. Stored WITH each digest rather than read from here at verify time, so
#: raising it later cannot lock an owner out of a code hashed under the old count.
_CODE_ROUNDS = 240_000
#: Written into a stretched record so an unstretched one is recognisable and can be
#: upgraded in place the next time the owner successfully pairs.
_CODE_KDF = "pbkdf2-sha256"
# Opaque handle for a deeplink entry. It replaces the raw token as the dict key and
# is deliberately meaningless: it is not derived from the token, so the file reveals
# nothing about it, not even a digest that could be matched across stores.
_LINK_ID_BYTES = 8


def _new_salt() -> str:
    return secrets.token_hex(_SALT_BYTES)


def _digest(salt: str, value: str) -> str:
    """The stored form of a credential: hex SHA-256 over ``salt + value``.

    Encoded with ``surrogatepass`` so this function is *total*. A lone surrogate
    is not valid UTF-8 but ``json.loads`` produces one happily (from a ``\\ud800``
    escape), so such a string arrives from two directions: a hand-edited or
    corrupted store file, which the migration below hashes on open, and the body
    of ``POST /api/channels/pairing/request``, which is the one pairing route a
    stranger is meant to reach. A plain ``.encode()`` raises ``UnicodeEncodeError``
    on both — turning a bad file into a boot failure (breaking ``JsonStore``'s
    "a bad file never crashes startup" contract) and turning a four-byte request
    body into a 500. ``surrogatepass`` is WTF-8 and stays injective, so hashing
    those strings instead of raising collides nothing. (H497)
    """
    return hashlib.sha256(f"{salt}{value}".encode(errors="surrogatepass")).hexdigest()


def _stretch(salt: str, value: str, rounds: int) -> str:
    """PBKDF2-HMAC-SHA256 over ``salt + value``.

    Same ``surrogatepass`` encoding as :func:`_digest`, and for the same reason:
    this runs on a body a stranger controls, so it has to be total.
    """
    return hashlib.pbkdf2_hmac(
        "sha256", value.encode(errors="surrogatepass"),
        salt.encode(errors="surrogatepass"), rounds,
    ).hex()


def _hash_code(value: str, *, salt: Optional[str] = None, rounds: int = _CODE_ROUNDS) -> dict:
    """The stored form of the PAIRING CODE: a stretched, self-describing record.

    ``kdf`` and ``rounds`` ride along with the digest instead of being read from
    the module at verify time, so raising ``_CODE_ROUNDS`` later cannot lock an
    owner out of a code hashed under the old count.
    """
    chosen = _new_salt() if salt is None else salt
    return {"salt": chosen, "hash": _stretch(chosen, value, rounds),
            "kdf": _CODE_KDF, "rounds": int(rounds)}


def _code_record_matches(entry: object, candidate: str) -> bool:
    """True when *candidate* matches a code record, stretched or not.

    An unstretched record is a store written by the first cut of this slice. It
    still verifies — the digest cannot be re-derived without the plaintext — and
    :meth:`SenderPairing._code_matches` upgrades it in place on the next
    successful pair, which is the one moment the plaintext is in hand.
    """
    if not isinstance(entry, Mapping) or not candidate:
        return False
    salt, stored = entry.get("salt"), entry.get("hash")
    if not isinstance(salt, str) or not isinstance(stored, str) or not salt or not stored:
        return False
    if entry.get("kdf") == _CODE_KDF:
        rounds = entry.get("rounds")
        if not isinstance(rounds, int) or rounds < 1:
            return False      # a record we cannot reproduce is not a match
        return hmac.compare_digest(stored, _stretch(salt, candidate, rounds))
    if entry.get("kdf"):
        return False          # a KDF this build does not implement: fail closed
    return hmac.compare_digest(stored, _digest(salt, candidate))


def _code_needs_upgrade(entry: object) -> bool:
    """True for a record hashed before the code was stretched, or under fewer rounds."""
    if not isinstance(entry, Mapping):
        return False
    if entry.get("kdf") != _CODE_KDF:
        return True
    rounds = entry.get("rounds")
    return not isinstance(rounds, int) or rounds < _CODE_ROUNDS


def _read_code_lockout(stored: object) -> tuple[int, float]:
    """``(wrong codes on record, locked-until)`` from a store file (H497).

    Anything unreadable is read as "none". The file is the owner's, a bad one never
    stops the hub from starting, and whoever can edit it can add themselves to
    ``senders`` outright. The count is capped one short of the limit rather than
    trusted: a count at or past it with no deadline would refuse every check and
    leave nothing that could fail a fifth time and start the hour.
    """
    if not isinstance(stored, Mapping):
        return 0, 0.0
    failures, until = stored.get("failures"), stored.get("until")
    count = failures if type(failures) is int and failures > 0 else 0
    try:
        deadline = float(until) if type(until) in (int, float) else 0.0
    except OverflowError:       # JSON carries integers no float can hold
        deadline = 0.0
    if not math.isfinite(deadline) or deadline < 0:
        deadline = 0.0
    return min(count, _MAX_CODE_FAILURES - 1), deadline


def _hash_secret(value: str, *, salt: Optional[str] = None) -> dict:
    """``{"salt", "hash"}`` for *value* — the only shape that ever reaches disk."""
    chosen = _new_salt() if salt is None else salt
    return {"salt": chosen, "hash": _digest(chosen, value)}


def _secret_matches(entry: object, candidate: str) -> bool:
    """True when *candidate* hashes to the digest in *entry*, in constant time.

    The candidate is hashed first and only the two fixed-length hex digests are
    compared, so neither the length nor any prefix of the stored credential leaks
    through the comparison — the property the raw-string compare had, kept.
    """
    if not isinstance(entry, Mapping) or not candidate:
        return False
    salt, stored = entry.get("salt"), entry.get("hash")
    if not isinstance(salt, str) or not isinstance(stored, str) or not salt or not stored:
        return False
    return hmac.compare_digest(stored, _digest(salt, candidate))


def _install_id() -> str:
    """H689 — this install's id ('' when it is unavailable)."""
    from agents.core.install_identity import install_id

    return install_id() or ""


def _fresh_link_id(existing: Mapping) -> str:
    """An opaque, unused key for a deeplink entry."""
    while True:
        link_id = secrets.token_hex(_LINK_ID_BYTES)
        if link_id not in existing:
            return link_id


#: The inbound pairing gate. Default-on: unset means "hold strangers".
PAIRING_ENV = "JARVIS_CHANNEL_PAIRING"
#: The operator's written acknowledgement that a chat bot answers any sender.
CHANNEL_OPEN_ENV = "JARVIS_CHANNEL_OPEN"


def pairing_enabled() -> bool:
    """Pairing is an inbound gate — on unless explicitly switched off (Hermes absorption 5b).

    Default-deny: a stranger who finds the bot is held until the owner pairs them
    from the HUD or with a deeplink. A fresh install therefore answers nobody it does
    not know, which is the only posture a front door reachable from a public chat
    network can safely ship with. ``JARVIS_CHANNEL_PAIRING=0`` turns the gate off,
    and then ``boot_guards.assert_guarded_channels`` demands a per-channel allowlist
    or an explicit ``JARVIS_CHANNEL_OPEN=1`` acknowledgement before a bot may start,
    so switching pairing off can never quietly open the bot to everyone. Unset,
    empty and unrecognized spellings resolve to *on* (``env_flag`` semantics); the
    parse-critical boot guard refuses a typo outright rather than guessing.
    """
    from agents.core.env_config import env_flag
    return env_flag(PAIRING_ENV, True)


def channel_open_acknowledged() -> bool:
    """True when the operator has written down that an open bot is intended.

    Off unless explicitly set: this is the acknowledgement, never a default. It is
    read only by the boot guard, which prints a ``[SECURITY]`` line when honouring
    it; the pairing gate itself never consults it. (Hermes absorption 5b)
    """
    from agents.core.env_config import env_flag
    return env_flag(CHANNEL_OPEN_ENV)


#: Channels that carry a per-channel allowlist of the owner's own sender ids, and the
#: env var that holds it. Read by the runtime gate and by the boot guard, so the two
#: cannot disagree about which channels have one. (Hermes absorption 5b)
CHANNEL_ALLOWLIST_ENVS: dict[str, str] = {
    "telegram": "TELEGRAM_ALLOWED_USER_IDS",
}


def parse_sender_allowlist(raw: object) -> tuple[str, ...]:
    """The usable ids in a comma-separated allowlist, as strings (Hermes absorption 5b).

    The same tiny parse the web app applies: integers only, blanks and non-numeric
    entries dropped, so a typo in one id narrows the list rather than widening it or
    taking the bot down. Ids come back as the canonical string of the integer, which
    is what channels thread as ``sender``. Only ids leave here, never a value that
    was not one.
    """
    ids: list[str] = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(str(int(part)))
        except ValueError:
            continue
    return tuple(ids)


def allowlisted_sender_ids(
    channel: str, environ: "Mapping[str, str] | None" = None,
) -> frozenset[str]:
    """The owner's own ids for *channel*, or an empty set when it has no allowlist."""
    env_name = CHANNEL_ALLOWLIST_ENVS.get(str(channel or ""))
    if env_name is None:
        return frozenset()
    env = os.environ if environ is None else environ
    return frozenset(parse_sender_allowlist(env.get(env_name)))


def sender_allowlisted(
    channel: str, sender_id: str, environ: "Mapping[str, str] | None" = None,
) -> bool:
    """True when the channel's allowlist names this sender (Hermes absorption 5b).

    The allowlist is the owner's own ids, written down by the operator; it composes
    with pairing rather than being overridden by it, so an owner who set it before
    pairing became the default is still able to reach their own bot. It never widens
    anything by itself: an unset or empty allowlist names nobody.
    """
    return str(sender_id) in allowlisted_sender_ids(channel, environ)


class HeldReply(str):
    """The hold notice a direct sender should be sent (H059).

    A route's answer is normally delivered by the turn itself, so an adapter drops the
    returned string. A held message has no turn: this type marks the one string the adapter
    has to deliver. ``gate_inbound`` asks for it only on the first contact in an attempt
    window, so a burst earns one notice.
    """


def unknown_dm_ignored() -> bool:
    """The owner's ``channels.unknown_dm``: anything but ``pair`` is the silent choice."""
    try:
        from ..settings_db import get_value

        return str(get_value("channels", "unknown_dm", "pair")).strip().lower() != "pair"
    except Exception:
        logger.warning("Unknown-sender behaviour unreadable; staying silent", exc_info=True)
        return True


def _audit_code(reason: str, client: str = "") -> None:
    """H512: a pairing code or link that was compared (``credential`` or ``invalid``), refused
    unread (``throttled``) or made for another channel or hub (``refused``). A messenger
    gives no address, so *client* is known only for the HTTP route; the sender's id is not
    written."""
    ok = reason == "credential"
    submit_auth_event("auth_success" if ok else "auth_failure", tier="user", reason=reason,
                      client=client, surface="pairing", merge=not ok)


def _key(channel: str, sender_id: str) -> str:
    return f"{channel}:{sender_id}"


class SenderPairing(JsonStore):
    """Per-``(channel, sender)`` allow/pending/block state + an optional code."""

    def __init__(self, path: "str | Path | None" = DEFAULT_PATH) -> None:
        super().__init__(path)
        # A store written before H497 carries the code and the deeplink tokens in
        # the clear. ``_deserialize`` has already hashed them in memory; push that
        # back so the plaintext stops existing on disk on the first open, rather
        # than whenever the next write happens to come.
        if self._migrated and self._rewrite_hashed():
            self._migrated = False

    def _rewrite_hashed(self) -> bool:
        """Persist the migrated (hashed) state. False when the write failed.

        Best-effort on purpose: nothing about this one-time upgrade may stop the
        process from booting, and the in-memory state is already hashed either way
        — the gate behaves identically, the plaintext simply survives on disk until
        a later save succeeds. Every failure is swallowed, not just ``OSError``: a
        read-only or full data directory raises that, but the same store can also
        hold a value that ``json.dumps``/UTF-8 refuses (a sender name with a lone
        surrogate, say), and a file that merely *cannot be rewritten* must read the
        same as one that can — ``JsonStore``'s "a bad file never crashes startup"
        contract, kept through the migration too.
        """
        try:
            with self._lock:
                self._save()
        except Exception:
            return False
        return True

    def _serialize(self):
        # Shallow copies (one C-level ``dict()`` each, atomic under the GIL): the
        # JSON encoder walks what it is given in Python, and a writer that inserts
        # a sender meanwhile must not make the save raise "dictionary changed size
        # during iteration". Records are replaced, never edited in place, so a
        # shallow copy is a consistent snapshot. (H154 review)
        return {
            "senders": dict(self._senders), "code": self._code_hash,
            "attempts": dict(self._attempts), "deeplinks": dict(self._deeplinks),
            # A count and a deadline, never a guess: a wrong code is very often most
            # of the right one. (H497)
            "code_lockout": {"failures": self._code_failures,
                             "until": self._code_locked_until},
        }

    def _deserialize(self, raw) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self._senders = raw.get("senders", {})
        self._attempts = raw.get("attempts", {})
        # Set before the two loaders: either may flip it when it finds plaintext.
        self._migrated = False
        self._code_hash = self._load_code(raw.get("code"))
        self._deeplinks = self._load_deeplinks(raw.get("deeplinks"))
        # Wrong-code guesses store-wide, in memory only: a restart clears it, and a
        # restart is not something a guesser can cause. Persisting would add a write
        # per guess — exactly the load a flood is trying to create.
        self._code_guesses: list[float] = []
        # The lockout is the part that does survive a restart (H497), and it can
        # afford to: it writes once per COMPARED wrong code, and it is what stops the
        # comparing — five writes, then none for the hour, however hard the flood.
        self._code_failures, self._code_locked_until = _read_code_lockout(
            raw.get("code_lockout"))
        # Code checks admitted and not yet settled. In memory only: a check cannot
        # outlive the process that started it.
        self._code_checks_in_flight = 0

    def _load_code(self, stored: object) -> Optional[dict]:
        """The code's digest from disk, migrating a pre-H497 plaintext code.

        The KDF fields are carried through rather than rebuilt. Reconstructing the
        record as ``{"salt", "hash"}`` alone drops ``kdf``/``rounds``, and a
        stretched digest then reads as an unstretched one on the next boot — the
        owner's code stops verifying at all, which is worse than the weakness the
        stretching was added for.
        """
        if isinstance(stored, Mapping):
            salt, digest = stored.get("salt"), stored.get("hash")
            if isinstance(salt, str) and isinstance(digest, str) and salt and digest:
                record = {"salt": salt, "hash": digest}
                kdf, rounds = stored.get("kdf"), stored.get("rounds")
                if isinstance(kdf, str) and kdf:
                    record["kdf"] = kdf
                if isinstance(rounds, int):
                    record["rounds"] = rounds
                return record
            return None  # a half-written digest can never match; treat it as no code
        if isinstance(stored, str) and stored.strip():
            # Pre-H497 file. Accept it once — an upgrade must not silently retire a
            # code the owner has already handed out — and mark the store for rewrite.
            self._migrated = True
            return _hash_code(stored.strip())
        return None

    def _load_deeplinks(self, stored: object) -> dict:
        """Outstanding links from disk, migrating pre-H497 raw-token keys.

        A pre-H497 entry *is* keyed by its token, so the token is recoverable here
        and only here: it is rehashed under a fresh opaque id and the entry keeps
        its channel, ``created_at`` and ``expires_at``. Its original expiry remains
        visible, but H689 refuses redemption without the hub ID that binds a link
        to the install; the owner must mint a new identity-bound link.

        "Legacy" is decided by the *absence of both* digest fields, not by the
        digest being unusable. Since H497 a dict key is an opaque id rather than a
        token, so "no digest means the key is the token" is only sound for an entry
        that predates the change entirely. An entry carrying one of the two fields
        is a post-H497 entry with a broken digest: it is dropped, exactly as
        ``_load_code`` drops a half-written code digest. Re-migrating it would hash
        its id and hand the id — which is printed in the file — the power to pair,
        putting a usable credential back in the clear.
        """
        if not isinstance(stored, Mapping):
            return {}
        links: dict = {}
        for key, raw_entry in stored.items():
            if not isinstance(raw_entry, Mapping):
                continue
            entry = dict(raw_entry)
            salt, digest = entry.get("salt"), entry.get("hash")
            if isinstance(salt, str) and isinstance(digest, str) and salt and digest:
                links[str(key)] = entry
                continue
            if "salt" in entry or "hash" in entry:
                continue  # a digest that can never match is no link (see above)
            entry.update(_hash_secret(str(key)))
            links[_fresh_link_id(links)] = entry
            self._migrated = True
        return links

    # ── pairing code (optional self-service) ──────────────────────────────────

    def set_code(self, code: Optional[str]) -> None:
        """Set/rotate the pairing code; ``None``/empty clears it (no self-pair).

        Only a salted digest is kept, in memory and on disk (H497). The code the
        owner typed is never written down, so whoever reads the store file cannot
        pair with what they find — and clearing the code clears the digest too.
        """
        cleaned = (code or "").strip() or None
        self._code_hash = _hash_code(cleaned) if cleaned else None
        with self._lock:
            # A new code is a new secret: wrong guesses at the old one say nothing
            # about it. This is also the owner's way out of a lockout, and reaching
            # it takes the admin route. (H497)
            self._code_failures, self._code_locked_until = 0, 0.0
            self._save()

    def has_code(self) -> bool:
        return self._code_hash is not None

    def _code_matches(self, code: Optional[str]) -> bool:
        """Verify the pairing code, upgrading an unstretched record as it goes.

        A successful match is the only moment the plaintext is in hand, so it is
        the only moment a record hashed by the first cut of this slice — or under
        a lower round count — can be rewritten. A failed match leaves the record
        exactly as it was: nothing about the stored form may depend on what a
        stranger guessed.
        """
        if not self._code_hash or not code:
            return False
        candidate = str(code).strip()
        if not _code_record_matches(self._code_hash, candidate):
            return False
        if _code_needs_upgrade(self._code_hash):
            self._code_hash = _hash_code(candidate)
            with self._lock:
                self._save()
        return True

    # ── five wrong codes close code checks for an hour (H497) ─────────────────

    def _check_code(self, code: Optional[str], client: str = "") -> bool:
        """The code check, behind the lockout: True only for the right code, checked
        while code checks are open.

        The lockout is consulted BEFORE the compare, never after it. While it holds,
        a presented code is not looked at, so the right code is refused exactly like
        a wrong one: a code that is already out there cannot be guessed past the
        lockout, and guessing through the hour teaches nothing and costs no KDF. The
        refusal is the reply a wrong code has always had — the sender is held for the
        owner, who can still approve by hand — because a reply that said "locked"
        would tell a guesser when guessing is worth resuming. Pairing links are a
        different credential (192 random bits) and are not behind this.

        A check takes one of the ``_MAX_CODE_FAILURES`` places before it compares and
        gives it back when it settles, so attempts in flight at the same moment share
        the five instead of each finding the door open (check-then-act). Every caller
        runs on the event loop today, where checks cannot overlap; the compare is
        tens of milliseconds of KDF, the first thing anyone would move to a worker
        thread, and the lockout has to bind on the day someone does.
        """
        if not self._code_hash or not code:
            return False
        if not self._admit_code_check():
            _audit_code("throttled", client)
            return False
        matched = False
        try:
            matched = self._code_matches(code)
        finally:
            # In a ``finally`` so a compare that raises still gives its place back,
            # counted as wrong: nothing leaves here uncounted but the right code.
            self._settle_code_check(matched)
            _audit_code("credential" if matched else "invalid", client)
        return matched

    def _admit_code_check(self) -> bool:
        """Take a place for one code check. False while locked, and while every place
        left before the lockout is held by a check that is still being compared."""
        with self._lock:
            if self._code_lock_left(time.time()) > 0:
                return False
            if self._code_failures + self._code_checks_in_flight >= _MAX_CODE_FAILURES:
                return False
            self._code_checks_in_flight += 1
            return True

    def _settle_code_check(self, matched: bool) -> None:
        """Give the place back and count the outcome. The fifth wrong code locks.

        The count does not decay: five wrong codes a day apart lock exactly like five
        in a second, which is what makes this a lockout and not one more rate. The
        right code clears it — whoever presented it holds the code, and slips made
        on the way there must not wait in the count to lock the next person out.
        Written to the store here, at the moment it is decided, not left to whatever
        the caller saves next.
        """
        locked = False
        with self._lock:
            self._code_checks_in_flight -= 1
            if matched:
                changed = self._code_failures != 0
                self._code_failures = 0
            else:
                changed = True
                self._code_failures += 1
                if self._code_failures >= _MAX_CODE_FAILURES:
                    self._code_locked_until = time.time() + _CODE_LOCKOUT_SECONDS
                    self._code_failures = 0     # the hour is the penalty; then a clean count
                    locked = True
            if changed:
                self._save()
        if locked:
            # Counts only: the code is never logged, and a sender id is attacker-chosen.
            logger.warning(
                "Pairing code checks are locked for %d minutes after %d wrong codes. "
                "Every presented code is ignored until then; approve senders by hand "
                "or set a new code.", int(_CODE_LOCKOUT_SECONDS // 60), _MAX_CODE_FAILURES)

    def _code_lock_left(self, now: float) -> float:
        """Seconds of lockout left at *now*, 0.0 when code checks are open. Caller
        holds the lock.

        The deadline is wall-clock time, kept in a file. One further away than a
        whole lockout was not set by the clock being read now — the clock was
        stepped back, or the file edited — and is cut back to one lockout from now:
        never less than an honest deadline would leave, and never a door stranded
        for as long as a clock was wrong.
        """
        left = self._code_locked_until - now
        if left <= 0:
            return 0.0
        if left > _CODE_LOCKOUT_SECONDS:
            self._code_locked_until = now + _CODE_LOCKOUT_SECONDS
            return _CODE_LOCKOUT_SECONDS
        return left

    def code_lockout_remaining(self) -> float:
        """Seconds until a presented code is looked at again; 0.0 while checks are open."""
        with self._lock:
            return self._code_lock_left(time.time())

    # ── state queries ─────────────────────────────────────────────────────────

    def status(self, channel: str, sender_id: str) -> str:
        rec = self._senders.get(_key(channel, sender_id))
        return rec["status"] if rec else UNKNOWN

    def is_allowed(self, channel: str, sender_id: str) -> bool:
        """Gate used by channels/gateway. When pairing is disabled, allow all.

        The channel's allowlist (the owner's own ids) passes too, without a pairing
        record — see ``sender_allowlisted``. (Hermes absorption 5b)
        """
        if not pairing_enabled():
            return True
        if sender_allowlisted(channel, sender_id):
            return True
        return self.status(channel, sender_id) == ALLOWED

    # ── inbound first-contact ─────────────────────────────────────────────────

    def _recent_attempts(self, key: str) -> int:
        now = time.time()
        return sum(now - t < _ATTEMPT_WINDOW for t in self._attempts.get(key, []))

    def _record_attempt(self, key: str) -> int:
        now = time.time()
        hits = [t for t in self._attempts.get(key, []) if now - t < _ATTEMPT_WINDOW]
        hits.append(now)
        self._attempts[key] = hits
        # Garbage-collect dead keys: sender ids are attacker-chosen on webhook
        # channels, so without this the anti-flood map (and its JSON file) grows
        # one entry per fake sender forever — the anti-abuse layer becomes the
        # abuse vector. Sweep stale/empty keys once the map gets large.
        if len(self._attempts) > 1000:
            self._attempts = {
                k: fresh
                for k, v in self._attempts.items()
                if (fresh := [t for t in v if now - t < _ATTEMPT_WINDOW])
            }
        return len(hits)

    def _set(self, channel: str, sender_id: str, status: str, name: str = "") -> dict:
        key = _key(channel, sender_id)
        existing = self._senders.get(key, {})
        rec = {
            "channel": channel,
            "sender_id": sender_id,
            "name": name or existing.get("name", "") or sender_id,
            "status": status,
            "created_at": existing.get("created_at", time.time()),
            "updated_at": time.time(),
        }
        self._senders[key] = rec
        return rec

    def request(self, channel: str, sender_id: str, code: Optional[str] = None,
                name: str = "", *, client: str = "") -> dict:
        """Inbound first-contact from a sender. Records intent; NEVER executes.

        Returns ``{"status": …, "allowed": bool}``. A blocked sender or an
        already-allowed sender short-circuits. A correct code auto-approves;
        otherwise a (bounded, rate-limited) pending request is created. *client* is
        the address the audit names, when the caller knows one.
        """
        if not channel or not sender_id:
            raise ValueError("channel and sender_id are required")
        key = _key(channel, sender_id)
        current = self.status(channel, sender_id)

        if current == BLOCKED:
            return {"status": BLOCKED, "allowed": False}
        if current == ALLOWED:
            return {"status": ALLOWED, "allowed": True}

        # Past the store-wide budget a new sender leaves no trace: no request, no attempt, no
        # file write. One who presents a code goes on, so a right code still pairs.
        if current != PENDING and not code and self._new_request_budget_spent():
            return {"status": "rate_limited", "allowed": False}

        # Rate-limit pairing attempts (anti-abuse) — applies to unknown/pending. A sender
        # already over the limit costs nothing more: no longer list, no file write. (H059)
        guessing = bool(code and self._code_hash)
        if self._recent_attempts(key) > _MAX_ATTEMPTS:
            if guessing:
                _audit_code("throttled", client)
            return {"status": "rate_limited", "allowed": False}
        attempts = self._record_attempt(key)
        if attempts > _MAX_ATTEMPTS:
            if guessing:
                _audit_code("throttled", client)
            with self._lock:
                self._save()
            return {"status": "rate_limited", "allowed": False}

        # A presented code is checked against a store-wide guess budget first: the
        # per-sender bucket above is keyed on an id the caller chose, so it would let
        # a guesser rotate ids and try the code five times per fresh id forever. Once
        # the budget is spent, code checks stop for the window and the sender is held
        # like anyone else — the owner can still approve them by hand.
        if guessing and self._code_guess_budget_spent():
            _audit_code("throttled", client)
            with self._lock:
                self._save()
            return {"status": "rate_limited", "allowed": False}
        # A correct code is self-service approval (no owner tap needed) — unless five
        # wrong ones have closed code checks for the hour, in which case the code is
        # not looked at and the sender is held like anyone else. (H497)
        if self._check_code(code, client):
            self._set(channel, sender_id, ALLOWED, name)
            with self._lock:
                self._save()
            return {"status": ALLOWED, "allowed": True, "paired_by": "code"}

        # Otherwise hold for owner approval (idempotent; bounded inbox).
        filed = current == PENDING or not self._new_request_budget_spent()
        if filed and current != PENDING:
            self._evict_if_full()
            self._set(channel, sender_id, PENDING, name)
        with self._lock:
            self._save()
        return {"status": PENDING if filed else "rate_limited", "allowed": False}

    def _new_request_budget_spent(self) -> bool:
        """Whether this window's new requests are all filed. Counted from the requests that
        wait, so it survives a restart, and one the owner decides frees its place."""
        now = time.time()
        return sum(r.get("status") == PENDING and now - r.get("created_at", 0) < _ATTEMPT_WINDOW
                   for r in self._senders.values()) >= _MAX_NEW_REQUESTS

    def _code_guess_budget_spent(self) -> bool:
        """Record one code guess; True when the store-wide window is already full.

        Every presented code counts, right or wrong: deciding *after* the compare
        would tell a guesser something about the compare. (Hermes absorption 5b)
        """
        now = time.time()
        fresh = [t for t in self._code_guesses if now - t < _ATTEMPT_WINDOW]
        if len(fresh) >= _MAX_CODE_GUESSES_PER_WINDOW:
            self._code_guesses = fresh
            return True
        fresh.append(now)
        self._code_guesses = fresh
        return False

    def _evict_if_full(self) -> None:
        pend = [(k, r) for k, r in self._senders.items() if r.get("status") == PENDING]
        if len(pend) >= _MAX_PENDING:
            pend.sort(key=lambda kv: kv[1].get("created_at", 0))
            for k, _ in pend[: len(pend) - _MAX_PENDING + 1]:
                del self._senders[k]

    # ── owner decisions ───────────────────────────────────────────────────────

    def approve(self, channel: str, sender_id: str, name: str = "") -> dict:
        """Approve a sender — now allowed through. (Owner action.)"""
        rec = self._set(channel, sender_id, ALLOWED, name)
        with self._lock:
            self._save()
        return rec

    def reject(self, channel: str, sender_id: str) -> bool:
        """Drop a pending request without blocking (sender may try again)."""
        key = _key(channel, sender_id)
        if self._senders.get(key, {}).get("status") == PENDING:
            del self._senders[key]
            with self._lock:
                self._save()
            return True
        return False

    def block(self, channel: str, sender_id: str, name: str = "") -> dict:
        """Block a sender — future contact is dropped silently. (Owner action.)"""
        rec = self._set(channel, sender_id, BLOCKED, name)
        with self._lock:
            self._save()
        return rec

    def unpair(self, channel: str, sender_id: str) -> bool:
        """Revoke any state for a sender (approved or blocked → unknown)."""
        key = _key(channel, sender_id)
        if key in self._senders:
            del self._senders[key]
            with self._lock:
                self._save()
            return True
        return False

    def clear_pending(self) -> int:
        """Drop every pending request at once (H154). Returns how many went.

        A bulk ``reject``: approved and blocked senders are untouched, and a
        cleared sender is not blocked — it may ask again. The owner's answer to a
        flooded inbox.

        The flood counters (``_attempts``) are kept on purpose: clearing is not an
        amnesty, so a sender that spent its attempts is still rate-limited after.

        The route calls this on the event loop, like every other writer (none of
        which take ``_lock`` around ``_senders``). The walk is still over a
        snapshot, the delete tolerant and ``_serialize`` copies, so a caller on
        another thread cannot
        hit "dictionary changed size during iteration" mid-flood.
        """
        with self._lock:
            snapshot = list(self._senders.items())
            dead = [k for k, r in snapshot if r.get("status") == PENDING]
            for key in dead:
                self._senders.pop(key, None)
            if dead:
                self._save()
        return len(dead)

    def decide(self, channel: str, sender_id: str, action: str, name: str = "") -> dict:
        """Convenience dispatcher for the management endpoint."""
        action = (action or "").lower()
        if action == "approve":
            return self.approve(channel, sender_id, name)
        if action == "block":
            return self.block(channel, sender_id, name)
        if action == "reject":
            return {"rejected": self.reject(channel, sender_id)}
        if action == "unpair":
            return {"unpaired": self.unpair(channel, sender_id)}
        raise ValueError(f"unknown action: {action}")

    # ── listing ───────────────────────────────────────────────────────────────

    def list_senders(self, status: Optional[str] = None) -> list[dict]:
        items = [dict(r) for r in self._senders.values()
                 if status is None or r.get("status") == status]
        return sorted(items, key=lambda r: r.get("updated_at", 0), reverse=True)

    def summary(self) -> dict:
        counts = {ALLOWED: 0, PENDING: 0, BLOCKED: 0}
        for r in self._senders.values():
            counts[r.get("status")] = counts.get(r.get("status"), 0) + 1
        return {"enabled": pairing_enabled(), "has_code": self.has_code(),
                "deeplinks_outstanding": self.outstanding_deeplinks(), **counts,
                # Whole seconds until a presented code is looked at again; 0 = open.
                # Owner-only (the list route is admin-guarded): a locked-out reply
                # itself never says so. After the counts, so that no status found in
                # a store file can stand in for it. (H497)
                "code_locked_for_s": math.ceil(self.code_lockout_remaining())}

    # ── deeplink pairing (the 60-second path) ─────────────────────────────────

    def mint_deeplink(
        self, channel: str = "telegram", *, now: Optional[float] = None,
        ttl: float = DEEPLINK_TTL_SECONDS,
    ) -> dict:
        """Mint one single-use pairing token. The caller builds the URL.

        Returns ``{"token", "channel", "expires_at", "ttl"}``. The token is the
        credential: it is returned exactly once, to an admin-guarded caller, and
        the store keeps only what it needs to redeem it — which since H497 is a
        salted digest under an opaque id, never the token itself.
        """
        from agents.core.install_identity import InstallIdentityUnavailable

        hub = _install_id()
        if not hub:
            raise InstallIdentityUnavailable()
        moment = time.time() if now is None else float(now)
        token = secrets.token_urlsafe(_DEEPLINK_BYTES)
        with self._lock:
            self._expire_deeplinks(moment)
            if len(self._deeplinks) >= _MAX_DEEPLINKS:
                # Drop the oldest rather than refusing: minting is the owner's
                # deliberate act, and a full table is a stale table.
                oldest = min(
                    self._deeplinks,
                    key=lambda k: float(self._deeplinks[k].get("created_at", 0.0)),
                )
                self._deeplinks.pop(oldest, None)
            self._deeplinks[_fresh_link_id(self._deeplinks)] = {
                "channel": str(channel or "telegram"),
                "hub": hub,                    # H689: never an unbound portable link
                "created_at": moment,
                "expires_at": moment + max(1.0, float(ttl)),
                **_hash_secret(token),
            }
            self._save()
        return {
            "token": token,
            "channel": channel,
            "expires_at": moment + max(1.0, float(ttl)),
            "ttl": max(1.0, float(ttl)),
        }

    def redeem_deeplink(
        self, token: Optional[str], channel: str, sender_id: str, *,
        name: str = "", now: Optional[float] = None,
    ) -> dict:
        """Spend a deeplink token and approve this sender. One use, ever.

        The token is hashed and compared in constant time against each outstanding
        entry's digest (H497) and the entry is removed the moment it matches —
        before the sender is approved — so two redemptions racing each other
        resolve to exactly one winner. A token for a different channel is refused
        rather than honoured: a link minted for one channel must not pair an account
        on another.
        """
        candidate = str(token or "").strip()
        moment = time.time() if now is None else float(now)
        if not candidate:
            return {"ok": False, "reason": "no_token"}
        with self._lock:
            self._expire_deeplinks(moment)
            matched = None
            for link_id, stored in list(self._deeplinks.items()):
                if _secret_matches(stored, candidate):
                    matched = link_id
                    break
            if matched is None:
                # Wrong, already spent, or expired all look the same from outside,
                # on purpose: distinguishing them tells a guesser which it was.
                _audit_code("invalid")
                return {"ok": False, "reason": "invalid_or_expired_token"}
            entry = self._deeplinks.pop(matched)
            self._save()
        if entry.get("channel") and entry["channel"] != channel:
            _audit_code("refused")
            return {"ok": False, "reason": "wrong_channel"}
        hub = _install_id()
        if not entry.get("hub") or not hub or entry["hub"] != hub:
            _audit_code("refused")
            return {"ok": False, "reason": "other_install"}
        record = self.approve(channel, sender_id, name=name)
        _audit_code("credential")
        return {"ok": True, "status": ALLOWED, "channel": channel,
                "sender_id": sender_id, "record": record}

    def _expire_deeplinks(self, now: float) -> int:
        """Drop expired tokens. Caller holds the lock."""
        dead = [t for t, e in self._deeplinks.items() if float(e.get("expires_at", 0)) <= now]
        for token in dead:
            self._deeplinks.pop(token, None)
        return len(dead)

    def outstanding_deeplinks(self, *, now: Optional[float] = None) -> int:
        """How many links are live. The tokens themselves are never returned."""
        moment = time.time() if now is None else float(now)
        return sum(
            1 for e in self._deeplinks.values()
            if float(e.get("expires_at", 0)) > moment
        )

    def revoke_deeplinks(self) -> int:
        """Invalidate every outstanding link. Returns how many were dropped."""
        with self._lock:
            count = len(self._deeplinks)
            self._deeplinks = {}
            self._save()
        return count

    # ── gateway helper ────────────────────────────────────────────────────────

    def gate_inbound(self, channel: str, sender_id: str, code: Optional[str] = None,
                     name: str = "") -> dict:
        """Resolve an inbound message into an allow/hold decision for the gateway.

        Disabled, an allowlisted sender (the owner's own id, see
        ``sender_allowlisted``) or a known-allowed sender → ``allowed=True`` (route
        normally). Otherwise record the attempt and return a friendly hold message;
        ``tell`` says whether the sender should be sent it now (first contact in the
        attempt window). An owner who chose to ignore unknown senders gets neither.
        """
        if not pairing_enabled() or self.status(channel, sender_id) == ALLOWED:
            return {"allowed": True, "status": ALLOWED if sender_id else UNKNOWN}
        if sender_id and sender_allowlisted(channel, sender_id):
            return {"allowed": True, "status": ALLOWED, "allowlisted": True}
        if not code and unknown_dm_ignored():
            return {"allowed": False, "status": "ignored", "message": ""}
        first = not self._recent_attempts(_key(channel, sender_id))
        result = self.request(channel, sender_id, code=code, name=name)
        if result["allowed"]:
            return result
        msgs = {
            BLOCKED: "",  # blocked senders get no reply (silent drop)
            PENDING: "Thanks — your message is awaiting approval by the owner.",
            "rate_limited": "Too many attempts. Please wait before trying again.",
        }
        result["message"] = msgs.get(result["status"], "")
        result["tell"] = first and result["status"] == PENDING
        return result
