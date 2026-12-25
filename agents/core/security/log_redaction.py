"""
log_redaction.py — H495 (log hop): mask credentials on every log handler we can
reach, and be explicit about the ones we cannot.

Two durable sinks already redacted before they wrote (the sinks that still do not
are named under **Scope** below): the
hash-chained security audit masks findings and runs the preview through
``SecurityAudit._redact_preview`` *before* hashing (AUD-12 / SEC-071), and
``ToolRPC._scrub`` masks every response that crosses to the sandbox. The **log
path had nothing**. ``log_safe`` strips CR/LF (py/log-injection) but not
secrets, and ``ToolRPC._scrub`` only masks values the ``SecretBroker`` already
*knows* — so a ``cat .env`` of a key that was never brokered flowed raw into
``agent.log`` and into the spilled tool-result file.

This module closes that hop with a ``logging.Filter`` that runs
``SecretScanner.redact`` over the rendered message of every record a covered
handler is about to format.

**Scope — what this does and does not cover.** The filter only sees records
that reach a handler it is attached to. ``install_log_redaction_everywhere()``
covers the root handlers *and* every handler owned by any logger in
``logging.Logger.manager``, which is what ``setup_logging()`` calls. What it
cannot cover is a handler created *after* that call: a dependency that runs
``dictConfig`` later, or a process that never calls ``setup_logging()`` at all
(``scripts/coordinator.py`` and ``scripts/nerva_mcp_stdio.py`` call
``logging.basicConfig`` directly and are still uncovered). It also only masks
*credentials* — ``PIIScanner`` (CNP/IBAN/card/email/phone) is not run here, so a
CNP still reaches the log. What is *stored* or *shown* has its own hop, unconditional, with no
switch: ``scrub_record`` at the end of this module and ``store_scrub`` for text nobody
runs (the audit rows, conversations, traces, exports and every list a screen reads),
``store_seal`` for text that must come back exactly (a queued command, a job, a note),
which is encrypted. ``tests/test_h495_store_scrub.py`` walks one credential through a
running hub and finds it in no file and in no list; ``tests/test_h495_secret_canary.py``
does it path by path for the logs, the audit rows, the cards and the exports.

Four design points worth keeping:

**It installs on HANDLERS, never on loggers.** A filter attached to a
``Logger`` only sees records that logger emitted itself — ``logging.Logger.handle``
applies ``self.filter`` and then ``callHandlers`` walks the ancestor chain
calling *handler* filters only. Every module here logs through
``logging.getLogger(__name__)``, i.e. ``jarvis.*`` children, so a root-*logger*
filter would see essentially nothing. Handler filters see every record that
reaches the handler, whatever emitted it.

**Root handlers alone are not enough.** ``callHandlers`` starts at the
*emitting* logger, so any logger that owns handlers formats the record through
them *before* root is reached — and a logger with ``propagate = False`` never
reaches root at all. uvicorn is the live case: ``uvicorn.Config.__init__`` runs
``dictConfig`` over its default ``LOGGING_CONFIG``, which gives ``uvicorn`` and
``uvicorn.access`` their own handlers with ``propagate: False``. A secret in a
query string (an unbrokered key in a callback/redirect URL is exactly the H495
scenario) would land raw in the access log if only root were covered, and no
number of repeat calls against root could ever reach it. Hence
``install_log_redaction_everywhere()``, and hence ``setup_logging()`` runs
*after* the uvicorn config is built (``serve.py`` constructs
``uvicorn.Config`` in ``main()``; ``setup_logging()`` runs later, in the
FastAPI lifespan).

**The enable flag is snapshotted at import.** ``_ENABLED`` is read once, here,
rather than per call. Everything else in ``env_config`` deliberately re-reads
the environment on every call; this is the one place where caching *is* the
property — an agent-authored mid-session write to the ``JARVIS_LOG_REDACTION``
variable must not be able to switch the redactor off underneath the logs that
would record what it did next. (That example is spelled in prose rather than as
the literal subscript expression on purpose: the AUD-14 ratchet in
``tests/test_o26_p2_env_config.py`` greps this file line by line and would count
the code form as a new raw environment read. Pinned by
``test_module_text_trips_no_raw_env_read_ratchet``.)

**A masked record keeps its shape where it can.** Not every formatter reads
the rendered message: uvicorn's ``AccessFormatter`` unpacks ``record.args`` into
exactly five values, so a record flattened to ``msg``/``()`` makes it raise and
the access line is *dropped*. Because ``high_entropy_secret`` matches any UUID,
flattening would delete every access line whose path carries one. So when a
secret is found, the format string and each argument are masked separately and
the tuple is kept, as long as re-rendering them yields text the scanner no
longer objects to. A secret that straddles the boundary between format string
and argument (``logger.info("sk-ant-%s", tail)``, or ``?pwd=`` in a request
path, which ``password_assignment`` joins to the ``HTTP/`` that uvicorn's own
format string puts after it) matches neither piece alone, so the arguments
feeding the join are masked whole instead — the arity survives. Only a straddle
no masking can clean, because the secret is in the format string itself, falls
back to flattening.

**The filter never raises, and says which failure it hit.** An exception out of
``Filter.filter`` propagates through ``Handler.handle`` → ``callHandlers`` →
``Logger._log`` and into the *caller's* ``logger.info(...)`` line. So the
content is dropped rather than emitted unscanned — but the two failures are
reported differently, because they mean different things:

* ``[log-format-error] ...`` — ``record.msg % record.args`` failed. That is a
  *caller* bug (a mismatched format string), nothing to do with the scanner.
  Without a filter, logging prints its own ``--- Logging error ---`` block
  naming the message and the arguments; collapsing that into an anonymous line
  would lose a real diagnostic, and letting it through would print the raw
  arguments. So the format string, the arguments and the exception are kept —
  scanned — and the record is emitted with ``record.name``/``pathname``/
  ``lineno`` intact.
* ``[redaction-unavailable]`` — the scanner itself failed. Nothing about the
  record can be trusted, so everything (message, args, traceback, stack) is
  dropped: fail closed on content, never on control flow.

Known cost, measured, not hidden: ``SecretScanner``'s ``high_entropy_secret``
catch-all (``[A-Za-z0-9+/_-]{32,}`` gated by a Shannon-entropy validator) also
matches canonical UUIDs and 40-char git SHAs, so log lines carrying a
``session_id``/``run_id``/commit will show ``[REDACTED:high_entropy_secret]``
in place of that id. Now that uvicorn's access logger is covered too, that also
applies to request paths: ``/api/run/<uuid>`` logs as
``/api/run/[REDACTED:high_entropy_secret]`` (the class includes ``/``, so the mask can
swallow the path segments around it; only the folders in front of the part in doubt are
kept, and only in a path from the root). That is a real debuggability cost
and it is the price of catching an unknown-vendor key. A path or a dated file name in
plain words stays readable: the validator tells it by its words
(``scanner._where_a_key_starts``). That has a price too, measured in
``scanner.looks_like_high_entropy_secret``: in a long path one random part of 16 letters of
one case is logged as written in about 0.01 % of cases, one of 12 in 0.1 %, one of 8 in 2 %,
and always when it has no more than five letters, four letters and digits or six digits.
A passphrase of plain words joined by ``-`` or ``_`` mostly reads as a name; it is masked
where the text around it says what it is (``password: …``, ``--pass …``, ``-p …``, the login
of an address), not in every way that can be said. The pattern set is **not** narrowed here — a
deployment that cannot pay it turns the filter off wholesale with
``JARVIS_LOG_REDACTION=0`` and accepts the consequence explicitly.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ..env_config import env_flag
from .scanner import SecretScanner

__all__ = [
    "SecretRedactionFilter",
    "install_log_redaction",
    "install_log_redaction_everywhere",
    "uncovered_handler_count",
    "scrub_credentials",
    "scrub_record",
    "REDACTION_UNAVAILABLE",
    "LOG_FORMAT_ERROR",
]

REDACTION_UNAVAILABLE = "[redaction-unavailable]"
LOG_FORMAT_ERROR = "[log-format-error]"

# Stands in for the pattern name when an argument is inert on its own and only
# becomes a secret once the record is rendered, and the scanner cannot say which
# pattern fired. `_mask_joined_args` uses the real name whenever it can.
_STRADDLE_PATTERN_NAME = "straddling_secret"

# Snapshotted at import ON PURPOSE — see the module docstring. Default ON: the
# floor ships enabled and only an operator's boot environment can lower it.
_ENABLED = env_flag("JARVIS_LOG_REDACTION", True)


def set_by_administrator(enabled: bool) -> None:
    """The administrator's pin of ``JARVIS_LOG_REDACTION`` (H498), which the hub's load applies over
    the boot environment. Nothing else moves the switch once this module is imported."""
    global _ENABLED
    _ENABLED = enabled

# Shortest text any built-in SecretScanner pattern can match is 10 chars
# (`pwd:"abcd"` / `pwd=abcdef` via `password_assignment`). Records shorter than
# that cannot contain a built-in secret, so they skip the regex work entirely.
# Pinned by test_shortest_builtin_match_is_not_below_length_floor.
_BUILTIN_MIN_MATCH_LEN = 10

# Flags a pattern may carry and still be safely inlined into the prefilter
# alternation. `re.UNICODE` is implicit for str patterns; `re.IGNORECASE` is
# reproduced with a scoped `(?i:...)`. Anything else would be silently dropped
# by the alternation and could cause a false negative, so it disables the
# prefilter instead.
_PREFILTER_SAFE_FLAGS = re.UNICODE | re.IGNORECASE

_BACKREF = re.compile(r"\\[1-9]")


def _build_prefilter(scanner: SecretScanner) -> re.Pattern | None:
    """One combined regex that matches iff some scanner pattern matches.

    Derived from the scanner's *own* compiled patterns rather than a
    hand-maintained parallel list, so it cannot drift out of sync and cannot
    produce a false negative: if no branch matches, no individual pattern
    matches, and ``redact`` would have been a no-op.

    Returns ``None`` — meaning "always run the full scan" — whenever the
    alternation cannot be built faithfully (a backreference would be renumbered
    inside the union, an unsupported flag would be dropped, the alternation
    fails to compile, or the scanner exposes no compiled patterns). Every
    bail-out costs speed, never coverage.
    """
    compiled = getattr(scanner, "_compiled", None)
    if not compiled:
        return None
    parts: list[str] = []
    for row in compiled:
        try:
            pattern = row[1]
            source = pattern.pattern
            flags = pattern.flags
        except (IndexError, AttributeError):
            return None
        if _BACKREF.search(source):
            return None
        if flags & ~_PREFILTER_SAFE_FLAGS:
            return None
        parts.append(f"(?i:{source})" if flags & re.IGNORECASE else f"(?:{source})")
    try:
        return re.compile("|".join(parts))
    except re.error:
        return None


def _length_floor(scanner: SecretScanner) -> int:
    """The length pre-check, or 0 when it cannot be proven safe.

    ``JARVIS_SCANNER_EXTRA_PATTERNS`` (AUD-18) lets a deployment add its own
    secret formats, and those can match text shorter than any built-in, so the
    floor must be dropped to 0 whenever one is present.

    Extras are detected by SHAPE, not by name. ``SecretScanner.__init__``
    *appends* extras to ``_compiled`` without checking for collisions, so an
    extra named after a built-in (``jwt``, ``slack_token``, …) leaves the set of
    names unchanged — a name-set difference cannot see it, and the floor would
    stay at 10 while the scanner itself happily matched a 5-char deployment
    secret. So every compiled row must correspond one-to-one to a built-in with
    the same regex source: a duplicate name, an unknown name, a changed source,
    a scanner that exposes no ``_compiled`` at all — any of those returns 0 and
    the full scan always runs. Pinned by
    ``test_length_floor_drops_to_zero_when_an_extra_shadows_a_builtin_name``.
    """
    compiled = getattr(scanner, "_compiled", None)
    if not compiled:
        return 0
    builtin = SecretScanner.PATTERNS
    seen: set[str] = set()
    for row in compiled:
        try:
            name = row[0]
            source = row[1].pattern
        except (IndexError, AttributeError, TypeError):
            return 0
        entry = builtin.get(name)
        if entry is None or entry[0] != source or name in seen:
            return 0
        seen.add(name)
    return _BUILTIN_MIN_MATCH_LEN


class SecretRedactionFilter(logging.Filter):
    """Mask credentials in a ``LogRecord`` before any handler formats it.

    Attach to a *handler* (see ``install_log_redaction_everywhere``), not to a
    logger.
    """

    def __init__(self, name: str = "", scanner: SecretScanner | None = None):
        super().__init__(name)
        self._scanner = SecretScanner() if scanner is None else scanner
        self._prefilter = _build_prefilter(self._scanner)
        self._min_len = _length_floor(self._scanner)

    # ── internals ────────────────────────────────────────────────────────────

    def redact_text(self, text: str) -> str:
        """Cheap pre-checks, then the full scan only when something could match."""
        if not text:
            return text
        if self._min_len and len(text) < self._min_len:
            return text
        if self._prefilter is not None and not self._prefilter.search(text):
            return text
        return self._scanner.redact(text)

    def _note_format_error(self, record: logging.LogRecord, exc: BaseException) -> None:
        """`record.msg % record.args` raised — a caller bug, not a scanner one.

        Keep the diagnostic Python would have printed (format string, arguments,
        exception) instead of collapsing to an anonymous line, but run all of it
        through the scanner first so nothing unscanned is emitted. If *that*
        raises, the caller in `filter` falls back to REDACTION_UNAVAILABLE.
        """
        detail = f"{record.msg!r} % {record.args!r} -> {type(exc).__name__}: {exc}"
        record.msg = f"{LOG_FORMAT_ERROR} {self.redact_text(detail)}"
        record.args = ()

    def _mask_joined_args(self, msg: str, args: object, candidate: str) -> object | None:
        """Mask whole arguments until the RENDERED record is scanner-clean.

        A pattern can match ACROSS the join between an argument and a literal
        of the format string, matching neither piece on its own:
        ``password_assignment``'s ``\\s*[=:]\\s*`` jumps the space uvicorn's
        ``'%s - "%s %s HTTP/%s" %d'`` puts between ``full_path`` and
        ``HTTP/``, so ``/login?pwd=`` is inert alone and a match once rendered.
        Masking the pieces separately cannot catch that, and flattening the
        record to ``msg``/``()`` is what DELETES the access line — any
        unauthenticated client would only have to append ``?pwd=`` to erase its
        own entry from the log.

        So the arguments that feed the join are replaced WHOLE: the joined text
        goes clean and the tuple ``AccessFormatter`` unpacks keeps its arity.
        One argument at a time first, so as little of the line is lost as
        possible, then cumulatively for a secret assembled from several. An
        argument whose conversion refuses the mask is put back — which is also
        what keeps uvicorn's ``%d`` status code an int.

        Returns the new args, or None when no masking makes the line clean (the
        secret lies in the format string itself) and the caller must flatten.
        """
        name = _STRADDLE_PATTERN_NAME
        try:                                   # name the line after what it lost
            findings = self._scanner.scan(candidate).findings
        except Exception:                      # a scanner need only offer redact
            findings = []
        if findings:
            name = getattr(findings[0], "pattern_name", "") or name
        mask = f"[REDACTED:{name}]"
        is_map = isinstance(args, dict)
        keys = list(args) if is_map else list(range(len(args)))
        for cumulative in (False, True):
            trial = dict(args) if is_map else list(args)
            for key in keys:
                original = trial[key]
                trial[key] = mask
                rendered = trial if is_map else tuple(trial)
                try:
                    joined = msg % rendered
                except Exception:
                    trial[key] = original      # e.g. this mask under a `%d`
                    continue
                if self.redact_text(joined) == joined:
                    return rendered
                if not cumulative:
                    trial[key] = original
        return None

    def _redact_in_place(self, record: logging.LogRecord) -> bool:
        """Mask the secret while KEEPING ``record.args``, or report that it cannot.

        Some formatters read ``record.args`` structurally rather than the
        rendered message: uvicorn's ``AccessFormatter`` unpacks exactly five
        args, so a record flattened to ``msg``/``()`` makes it raise and the
        access line is DROPPED. Since ``high_entropy_secret`` matches any UUID,
        flattening would silently delete every access line whose path carries
        one — a redaction that eats the log is not a win.

        When the secret sits wholly inside the format string or inside an
        individual argument, masking each piece separately keeps the shape and
        the ``%``-formatting still works (a literal ``%`` inside an *argument*
        is never re-interpreted; only ``msg`` is the format string). This is
        only accepted when re-rendering the masked pieces yields text the
        scanner no longer objects to — a secret straddling the boundary
        (``logger.info("sk-ant-%s", tail)``) is not caught this way. The
        straddle is then taken to ``_mask_joined_args``, which masks whole
        arguments instead of flattening; only a straddle no masking can clean
        (the secret is in the format string itself) returns False and lets the
        caller flatten: correctness beats shape.
        """
        args = record.args
        if not args:
            return False
        try:
            msg = record.msg
            new_msg = self.redact_text(msg) if isinstance(msg, str) else msg
            if isinstance(args, dict):
                new_args: object = {
                    k: (self.redact_text(v) if isinstance(v, str) else v)
                    for k, v in args.items()
                }
            elif isinstance(args, tuple):
                new_args = tuple(
                    self.redact_text(a) if isinstance(a, str) else a for a in args
                )
            else:
                return False
            candidate = new_msg % new_args
            if self.redact_text(candidate) != candidate:
                masked = self._mask_joined_args(new_msg, new_args, candidate)
                if masked is None:
                    return False
                new_args = masked
        except Exception:
            return False
        record.msg = new_msg
        record.args = new_args
        return True

    def _apply(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception as exc:
            self._note_format_error(record, exc)
        else:
            redacted = self.redact_text(message)
            if redacted != message and not self._redact_in_place(record):
                # Fallback: assign the *rendered* text and drop the args.
                # Leaving `args` in place alongside a rendered `msg` would make
                # `getMessage()` re-apply `%`-formatting to a payload that may
                # now contain a literal `%`, which raises inside the formatter.
                # `()` is falsy, so `getMessage()` returns msg as-is.
                record.msg = redacted
                record.args = ()

        # A traceback is a log sink too — `logger.exception(...)` on an error
        # whose text embeds a token leaks it through `Formatter.formatException`.
        # Render it here (the formatter caches and reuses `exc_text`) so the
        # redacted copy is the one that reaches disk.
        if record.exc_info and not record.exc_text and isinstance(record.exc_info, tuple):
            record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
        if record.exc_text:
            record.exc_text = self.redact_text(record.exc_text)
        if record.stack_info:
            record.stack_info = self.redact_text(record.stack_info)

    # ── logging.Filter ───────────────────────────────────────────────────────

    def filter(self, record: logging.LogRecord) -> bool:
        # Module global, not a constructor snapshot, so a test can patch it;
        # it is only ever assigned from the environment at import time.
        if not _ENABLED:
            return True
        try:
            self._apply(record)
        except Exception:
            # Never propagate: a raising filter takes down the caller's log
            # call. The scanner itself failed, so nothing here can be trusted —
            # drop the whole record's content rather than emit text that was not
            # successfully scanned.
            try:
                record.msg = REDACTION_UNAVAILABLE
                record.args = ()
                record.exc_info = None
                record.exc_text = None
                record.stack_info = None
            except Exception:  # nosec B110 — a logging.Filter that raises takes
                # down the caller's log call, and the scanner has already failed
                # by the time we get here: there is nothing left to try and
                # nothing safe to emit. Deliberately the only silent swallow in
                # this module; the install-time one below is counted and warned.
                pass
        return True


#: Handlers the last install could not attach the filter to. Each one still
#: writes records the scanner never sees, so this is a coverage figure an
#: operator can read back — a security control that degrades quietly is worse
#: than one that fails loudly.
_UNCOVERED_HANDLERS = 0


def uncovered_handler_count() -> int:
    """Handlers the most recent install call failed to cover (0 when clean)."""
    return _UNCOVERED_HANDLERS


def _report_refused(refused: int) -> None:
    """Record and announce handlers that refused the filter.

    Announced through ``logging`` on purpose: the handler that refused is the
    one place the message might not reach, and every other handler in the
    process will carry it.
    """
    global _UNCOVERED_HANDLERS
    _UNCOVERED_HANDLERS = refused
    if refused:
        logging.getLogger(__name__).warning(
            "Log secret-redaction filter could not be attached to %d handler(s); "
            "records written through them are NOT redacted",
            refused,
        )


def _cover(
    logger: logging.Logger, factory: Callable[[], SecretRedactionFilter]
) -> tuple[int, int]:
    """Attach the shared filter to every handler *logger* owns.

    Returns ``(covered, refused)``. One uncooperative handler must not stop the
    others being covered — but a handler this fails on goes on writing records
    the scanner never saw, which is a hole in a security control. It is counted
    and reported by the installer rather than skipped in silence.
    """
    added = refused = 0
    for handler in list(getattr(logger, "handlers", ()) or ()):
        try:
            existing = getattr(handler, "filters", ()) or ()
            if any(isinstance(f, SecretRedactionFilter) for f in existing):
                continue
            handler.addFilter(factory())
            added += 1
        except Exception:
            refused += 1
    return added, refused


def _shared_factory() -> Callable[[], SecretRedactionFilter]:
    """One filter instance per install call, built only if a handler needs it."""
    holder: list[SecretRedactionFilter] = []

    def factory() -> SecretRedactionFilter:
        if not holder:
            holder.append(SecretRedactionFilter())
        return holder[0]

    return factory


def _managed_loggers() -> Iterable[logging.Logger]:
    """Every real ``Logger`` the logging module knows about (PlaceHolders skipped).

    An empty result is indistinguishable from a successful walk over a process
    that owns no other loggers, so a walk that *fails* says so rather than
    quietly degrading the install to root-only — which is precisely the case
    where every non-propagating logger goes on writing unscanned.
    """
    try:
        registry = list(logging.Logger.manager.loggerDict.values())
    except Exception:
        logging.getLogger(__name__).warning(
            "Could not enumerate the logger registry; only the root handlers are "
            "covered, so records from a non-propagating logger are NOT redacted",
            exc_info=True,
        )
        return ()
    return [obj for obj in registry if isinstance(obj, logging.Logger)]


def install_log_redaction(root: logging.Logger | None = None) -> int:
    """Attach one ``SecretRedactionFilter`` to every handler on *root*.

    Covers only the handlers *root* itself owns. For the process-wide install
    use ``install_log_redaction_everywhere()`` — a logger that owns handlers
    formats records through them before root is ever consulted, and one with
    ``propagate = False`` never consults root at all.

    Idempotent — a handler that already carries one is skipped, so repeated
    ``setup_logging()`` calls (lifespan + tests) never stack filters. Returns
    the number of handlers newly covered. A no-op when redaction is disabled.
    """
    if not _ENABLED:
        return 0
    target = logging.getLogger() if root is None else root
    added, refused = _cover(target, _shared_factory())
    _report_refused(refused)
    return added


def install_log_redaction_everywhere() -> int:
    """Cover the root handlers **and** every other logger's own handlers.

    ``logging.Logger.callHandlers`` walks from the *emitting* logger upwards, so
    a logger that owns handlers formats the record through them before root is
    reached, and a logger with ``propagate = False`` — uvicorn's ``uvicorn`` and
    ``uvicorn.access``, installed by ``dictConfig`` from inside the dependency —
    never reaches root at all. Root-only coverage leaves those writing raw, and
    no repeat call against root can ever fix it.

    Still only covers handlers that exist *now*: a dependency that reconfigures
    logging after this runs is not reached. ``setup_logging()`` is called from
    the FastAPI lifespan, i.e. after ``serve.py`` has built its
    ``uvicorn.Config`` (which is what applies uvicorn's ``LOGGING_CONFIG``), so
    the production server's access log is covered. Idempotent; returns the
    number of handlers newly covered; a no-op when redaction is disabled.
    """
    if not _ENABLED:
        return 0
    factory = _shared_factory()
    added, refused = _cover(logging.getLogger(), factory)
    for logger in _managed_loggers():
        covered, missed = _cover(logger, factory)
        added += covered
        refused += missed
    _report_refused(refused)
    return added


# ── H495, the audit-row hop ──────────────────────────────────────────────────
#
# The two tamper-evident stores hash what they store, so a credential written into a row
# can never be edited out again. Both run this scrub before the hash: ``security/audit.py``
# on a row's action and preview (the findings were already stored as markers only), the
# signed intent log in ``security/anchor.py`` on every field of an entry.
#
# It is not the log filter's scan. That one includes the scanner's high-entropy rule and
# pays for it with every UUID, commit hash and long file path. A log line survives that;
# a stored row does not: an audit row is *about* the path it names, and
# ``verify/evidence`` finds its anchor by a row hash kept in the row's metadata. So a row
# gets the precise masks only, each already in service somewhere else:
#
# * whatever the hub holds — the credential-named values of its environment (12 characters
#   or more) and whatever the installed known-secret redactor (the secret broker's, which
#   the orchestrator installs in ``start_channels``) masks, of any shape;
# * every vendor key format and literal password assignment the transport gate masks
#   (``channels/outbound_safety.redact_secrets`` does both of these);
# * a value a *name* makes a credential. In text: the log catalogue's named query
#   parameters, body keys, headers and cookies, without its CNP and IBAN rules. In a
#   metadata object: the value of a mapping key ``_credential_field`` names (below);
# * a PEM private-key block, whole (the scanner's own rule masks the BEGIN line and
#   leaves the body to the high-entropy rule).
#
# Text that is kept gets more than that: ``store_scrub.scrub_stored_text`` runs this scrub and
# then masks ``NAME=value``, ``--password …``, the password in a URL, a credential written in
# base64 or split by invisible characters. Both audit stores and every other store of the hub
# run that one; :func:`scrub_credentials` alone is what ``credential_boundary`` asks whether a
# request carries a key. A name masks some values that are not credentials:
# an id in a credential-named query parameter (``?session_id=<uuid>``) and a word after a
# credential name (``api_key: missing``). There is no switch; ``JARVIS_LOG_REDACTION`` is
# the log filter's alone.

#: What the transport gate answers when it could not check a text (its own sentence,
#: pinned by ``test_the_gates_own_withheld_notice_is_stored_as_the_marker``).
_GATE_WITHHELD = "A reply could not be checked before sending, so it was withheld."
_PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)")
_FIELD_MASK = "[REDACTED:secret_field]"
#: Mapping keys whose value is a credential, on top of the log catalogue's
#: ``SECRET_KEYS`` and ``SECRET_HEADERS``. Compared lower-case, ``-`` read as ``_``.
_EXTRA_CREDENTIAL_FIELDS = ("password", "passwd", "pwd", "authorization", "proxy_authorization",
                            "cookie", "set_cookie")
#: A mapping key that ends in one of these names a credential too, compared the same way:
#: ``token``, ``bot_token``, ``GITHUB_TOKEN``, ``accessToken``, ``OPENAI_API_KEY``,
#: ``db_passwd``, ``passphrase``. ``token_count`` and ``secret_names`` do not end in one.
_CREDENTIAL_FIELD_ENDINGS = ("token", "secret", "api_key", "apikey", "password", "passwd", "passphrase",
                             "private_key", "privatekey")
#: ``API_KEY_PROD`` and ``password_2`` are read without their last part.
_STAGE = re.compile(r"_(?:prod|production|dev|test|staging|live|old|new|primary|secondary|[0-9]{1,2})\Z")
#: ``{"name": "API_KEY", "value": ...}``: the keys that hold a name, and those that hold its value.
_NAME_KEYS = ("name", "key", "header", "env", "variable")
_VALUE_KEYS = ("value", "val")
#: A name beside another name, as in ``["CF-Access-Client-Secret", "X-Edge"]``.
_ONLY_NAME = re.compile(r"[A-Za-z]+(?:[-_][A-Za-z]+)*")
_OPTION = re.compile(r"--?[A-Za-z][\w-]*(?:=|\Z)")
_MAX_DEPTH = 32
_named_rules: Any = None
_credential_fields: frozenset[str] | None = None


def _withheld(what: str) -> str:
    logging.getLogger(__name__).warning(
        "Could not mask a stored %s; it is withheld, not stored unchecked",
        what, exc_info=True)
    return REDACTION_UNAVAILABLE


def scrub_credentials(text: str, *, passwords: bool = True) -> str:
    """*text* as an audit row may store it: credentials masked, identifiers kept.

    Never raises and never returns text it could not check: any failure answers
    ``[redaction-unavailable]``. Idempotent. A non-string is returned as it is. *passwords* is
    off for ``store_scrub``, which has its own rule for ``password=...``.
    """
    global _named_rules
    if not isinstance(text, str) or not text:
        return text
    try:
        from ..channels.outbound_safety import redact_secrets

        if _named_rules is None:
            from ..log_catalogue import CatalogueScanner  # it imports this module: late on purpose

            _named_rules = CatalogueScanner(identifiers=False)
        out = redact_secrets(_PEM_BLOCK.sub("[REDACTED:private_key]", text), passwords=passwords)
        if out == _GATE_WITHHELD and text != _GATE_WITHHELD:
            return REDACTION_UNAVAILABLE  # the gate could not check it, and logged why
        return _named_rules.redact(out)
    except Exception:
        return _withheld("text")


def _credential_field(name: Any) -> bool:
    global _credential_fields
    if not isinstance(name, str):
        return False
    if _credential_fields is None:
        from ..log_catalogue import SECRET_HEADERS, SECRET_KEYS

        _credential_fields = frozenset(
            field.replace("-", "_") for field in (*SECRET_KEYS, *SECRET_HEADERS, *_EXTRA_CREDENTIAL_FIELDS))
    name = _STAGE.sub("", name.strip().lower().replace("-", "_"))
    return name in _credential_fields or name.endswith(_CREDENTIAL_FIELD_ENDINGS)


def _unset(value: Any) -> bool:
    return (value is None or isinstance(value, bool)
            or (isinstance(value, (str, list, tuple, dict)) and not value))


def _named_members(keys: Sequence[Any], held: Sequence[Any]) -> list[bool]:
    """Which members of an object hold a credential because of a name: their own key's, or, in
    ``{"name": "API_KEY", "value": ...}``, the one beside them."""
    beside = any(isinstance(key, str) and key.lower() in _NAME_KEYS and _credential_field(item)
                 for key, item in zip(keys, held, strict=True))
    return [_credential_field(key) or (beside and isinstance(key, str) and key.lower() in _VALUE_KEYS)
            for key in keys]


def _named_items(value: Sequence[Any]) -> list[bool]:
    """Which items of a list hold a credential because of the item before them: ``["--api-key", X]``,
    ``["Authorization", X]``, and what the same command would hold on one line
    (``["curl", "-u", "user:X"]``)."""
    out = [False] * len(value)
    for at in range(len(value) - 1):
        if (isinstance(value[at + 1], str) and value[at + 1] and isinstance(value[at], str)
                and (value[at].startswith("-") or len(value) == 2 and not _ONLY_NAME.fullmatch(value[at + 1]))
                and _credential_field(value[at].lstrip("-"))):
            out[at + 1] = True
    if (1 < len(value) <= 400 and all(isinstance(item, str) for item in value)
            and any(_OPTION.match(item) for item in value)):
        from .store_scrub import _plain_places

        line, starts = " ".join(value), [0]
        for item in value:
            starts.append(starts[-1] + len(item) + 1)
        for place in _plain_places(line):
            for at, item in enumerate(value):
                # An item that shows it by itself ("--password=X") is masked in part, as a text.
                if place.start < starts[at] + len(item) and place.end > starts[at] and not _plain_places(item):
                    out[at] = True
    return out


def _texts(value: Any, depth: int, open_ids: set[int], out: list[str]) -> None:
    """Every text in *value*, keys included, into *out*, as far as :func:`_scrub_value` walks it."""
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, (Mapping, list, tuple)) and depth < _MAX_DEPTH and id(value) not in open_ids:
        open_ids.add(id(value))
        for item in (part for member in value.items() for part in member) if isinstance(value, Mapping) else value:
            _texts(item, depth + 1, open_ids, out)
        open_ids.discard(id(value))


def _scrub_value(value: Any, depth: int, open_ids: set[int], shown: Mapping[str, str]) -> Any:
    """*shown*: each text in the record, masked."""
    if isinstance(value, str):
        return shown[value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if not isinstance(value, (Mapping, list, tuple)):
        return value  # not JSON: the stores refuse to serialise it, as they did before
    if depth >= _MAX_DEPTH or id(value) in open_ids:
        return REDACTION_UNAVAILABLE  # too deep, or it contains itself: not walked, not kept
    open_ids.add(id(value))
    try:
        if isinstance(value, Mapping):
            members = list(value.items())
            keys, held = [key for key, _ in members], [item for _, item in members]
            names = [shown[key] if isinstance(key, str) else key for key in keys]
            if any(name == REDACTION_UNAVAILABLE != key for name, key in zip(names, keys, strict=True)):
                return REDACTION_UNAVAILABLE  # a key that could not be checked: the object goes
            return {name: _FIELD_MASK if masked and not _unset(item) else _scrub_value(item, depth + 1, open_ids, shown)
                    for name, item, masked in zip(names, held, _named_members(keys, held), strict=True)}
        items = [_FIELD_MASK if masked and not _unset(item) else _scrub_value(item, depth + 1, open_ids, shown)
                 for item, masked in zip(value, _named_items(value), strict=True)]
        return items if isinstance(value, list) else tuple(items)
    finally:
        open_ids.discard(id(value))


def scrub_record(value: Any) -> Any:
    """``store_scrub.scrub_stored_text`` over what a store holds: one string, or the
    dicts, lists and tuples of a metadata object, to any depth.

    A mapping key that names a credential has its whole value masked, whatever the value
    looks like, unless it is empty, ``None`` or a boolean. Its name, lower-cased with
    ``-`` read as ``_``, is one of the log catalogue's ``SECRET_KEYS`` or
    ``SECRET_HEADERS``, or ``password``, ``passwd``, ``pwd``, ``authorization``,
    ``proxy_authorization``, ``cookie`` or ``set_cookie``, or it ends in ``token``,
    ``secret``, ``api_key``, ``apikey``, ``password``, ``passwd``, ``passphrase``,
    ``private_key`` or ``privatekey`` (so ``bot_token`` and ``env.OPENAI_API_KEY`` are
    masked, ``token_count`` and ``secret_names`` are not). So is the value beside such a name
    (``{"name": "API_KEY", "value": ...}``, ``["Authorization", ...]``) and the argument an
    option in a list of arguments makes one. Any other value is scrubbed as text. Numbers, booleans and ``None`` pass through, and so does any other object:
    the stores refuse to serialise those, as they always did. Never raises: a value that
    cannot be walked is withheld whole.
    """
    from .store_scrub import shown_each  # it imports this module: late on purpose

    try:
        found: list[str] = []
        _texts(value, 0, set(), found)
        texts = list(dict.fromkeys(found))
        return _scrub_value(value, 0, set(), dict(zip(texts, shown_each(texts), strict=True)))
    except Exception:
        return _withheld("record")
