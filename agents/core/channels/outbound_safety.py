"""outbound_safety.py — the last gate before text leaves on a chat transport (H069).

The security guard scans and redacts at the *model's* mouth (``security/guardrails.py``).
Text that never passed the model reaches a channel too: a slash command's reply, a job's
output, a tool result echoed in a notice, an exception string, an approval card built
from an action's arguments. Hermes runs a final sanitizer at the transport boundary for
exactly that reason; this module is Nerva's, and every chat adapter's text goes through
it (``ChannelAdapter.send`` is wrapped for every adapter class, ``render.chunk`` runs it
for every chunked transport, and the Telegram adapter runs it on every Bot API text it
posts, cards and in-place edits included).

What it does, in order, and only this:

* **crash-inducing characters** — NUL and the other C0 controls (tab and newline stay,
  CR becomes a newline), DEL, lone UTF-16 surrogates (they make the JSON body of a Bot
  API call unencodable: the send raises and the reply is lost), the noncharacters
  U+FFFE/U+FFFF and the invisible Unicode TAG plane (it carries ASCII nobody sees);
* **cancellation metadata** — a line that is only the execute-code interruption marker
  (``code_interruptions.MARKER``) is internal bookkeeping for the model, never words for
  the person;
* **secrets** — credential-named environment values meeting the minimum length,
  and whatever the installed known-secret redactor masks —
  the orchestrator installs the secret broker's — then every vendor key format the
  :class:`~agents.core.security.scanner.SecretScanner` knows. The scanner's generic
  high-entropy rule is *not* run here: it matches every UUID, session id and commit hash
  a status reply legitimately shows, and the known-value pass covers the hub's own keys.

* **provider errors** — a reply that is only a backend's failure marker (``[Claude API
  error: Error code: 401 - {... 'request_id': ...}]``) becomes one sentence naming the
  provider and the kind of failure (credentials, rate limit, server, unknown model,
  rejected, unreachable). The provider's body, request id and policy text never leave.

Failed credential lookup or redaction withholds the text and returns a fixed safe
notice. Every step is idempotent, so text that crosses two wrapped seams is unchanged
by the second.

**Silence.** An agent that decides a message needs no answer replies with exactly
:data:`SILENCE_TOKEN` (``[SILENT]``, the token Hermes skills already use). The channel
turn sends no model reply; independent system notices may still be delivered. A reply
written in place does not start while the text could still become the token.

**A turn is never invisible.** A channel turn whose model produced no text is answered
with :data:`EMPTY_TURN_REPLY`, and one that failed with an exception with
:data:`FAILED_TURN_REPLY`, instead of leaving the person looking at nothing.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("jarvis.channels.outbound_safety")

#: The reply an agent gives when it chooses to send nothing.
SILENCE_TOKEN = "[SILENT]"  # nosec B105 - a reply marker, not a credential

EMPTY_TURN_REPLY = ("I finished that turn without an answer to send. Send the message again, "
                    "or check /status if this keeps happening.")
FAILED_TURN_REPLY = ("Something went wrong on my side while answering that message, so there is "
                     "no reply. Send it again; if it keeps failing, check /status or the hub log.")

# C0 controls except TAB (\x09) and LF (\x0a); CR is handled first. DEL. Lone surrogates.
# The noncharacters U+FFFE/U+FFFF. The TAG plane (U+E0000–U+E007F).
_CRASH_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff\U000e0000-\U000e007f]")

# Review m1: Unicode format characters (Cf: U+200B, U+2060, U+00AD, U+FEFF, the bidi
# marks…) render as nothing and split a secret past the value match. They are removed
# before matching, except a ZERO WIDTH JOINER between two emoji-range characters (it builds
# one emoji out of several: 👩‍💻), which no ASCII secret can contain.
_ZWJ = "\u200d"


def _format_chars_re() -> re.Pattern:
    from ..security.quarantine import _FORMAT_CHARS

    return re.compile(f"[{_FORMAT_CHARS}]")


_FORMAT_RE: re.Pattern | None = None


def _emoji_side(ch: str) -> bool:
    return bool(ch) and ord(ch) >= 0x2000 and not ch.isalnum()


def _strip_format(text: str) -> str:
    global _FORMAT_RE
    if _FORMAT_RE is None:
        _FORMAT_RE = _format_chars_re()

    def keep_emoji_joiner(match: re.Match) -> str:
        if match.group() != _ZWJ:
            return ""
        at = match.start()
        before = text[at - 1] if at > 0 else ""
        after = text[at + 1] if at + 1 < len(text) else ""
        return _ZWJ if _emoji_side(before) and _emoji_side(after) else ""

    return _FORMAT_RE.sub(keep_emoji_joiner, text)


#: Patterns run on top of the scanner's: formats the scanner does not know.
_EXTRA_PATTERNS: dict[str, str] = {
    # A Discord bot token: base64 user id, a timestamp part, an HMAC part.
    "discord_bot_token": r"\b[MNO][A-Za-z\d_-]{23,27}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,40}\b",  # nosec B105 - a detection pattern
}
#: Scanner rules not run at the transport (see the module docstring). The scanner's
#: ``password_assignment`` is replaced by :data:`_PASSWORD_LITERAL` (review m2): its bare
#: form matched ordinary code a reply quotes (``password = input(``).
_SKIPPED_SCANNER_RULES = frozenset({"high_entropy_secret", "password_assignment"})
_PASSWORD_LITERAL = re.compile(
    r"""(?i:password|passwd|pwd)\s*[=:]\s*(?:(?P<quoted>['"][^\s'"]{4,}['"])|(?P<bare>[^\s'"(){}\[\],;]{6,})(?![\w(.]))""")
# A dotted name (``self.password``, ``os.environ.get``) or a call is code, not a value.
_CODE_VALUE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")


def _mask_password(match: re.Match) -> str:
    bare = match.group("bare")
    if bare is not None and _CODE_VALUE.match(bare):
        return match.group()
    return "[REDACTED:password_assignment]"

_known_redactor: Callable[[str], str] | None = None
_known_draft_end: tuple[Callable[[str], str], Callable[[str], int | None]] | None = None
_known_redactor_lock = threading.RLock()
_patterns: list[tuple[str, re.Pattern]] | None = None


def install_known_secret_redactor(redactor: Callable[[str], str] | None, *,
                                  draft_end: Callable[[str], int | None] | None = None) -> None:
    """Install the callable that masks every secret value the hub stores (the secret
    broker's ``redact``). A reply is shown while it is written only as far as *draft_end*
    (the broker's own) allows; without it, or when it answers None, once it is whole.
    ``None`` uninstalls it."""
    global _known_redactor, _known_draft_end
    with _known_redactor_lock:
        _known_redactor = redactor if callable(redactor) else None
        _known_draft_end = (_known_redactor, draft_end) if _known_redactor and callable(draft_end) else None


def _compiled() -> list[tuple[str, re.Pattern]]:
    global _patterns
    if _patterns is None:
        from ..security.scanner import SecretScanner

        compiled = [(name, pattern) for name, pattern, _threat, _desc in SecretScanner()._compiled
                    if name not in _SKIPPED_SCANNER_RULES]
        compiled += [(name, re.compile(pattern)) for name, pattern in _EXTRA_PATTERNS.items()]
        _patterns = compiled
    return _patterns


_NOT_SECRET_SUFFIXES = ("_PATH", "_DIR", "_FILE", "_URL", "_URI", "_HOME", "_ROOT", "_FOLDER")
_SECRET_SUFFIXES = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "PASS", "_PAT", "CREDENTIAL")
#: Test-only: the credential values of the machine running the test suite (a CI token),
#: which would otherwise change what a test sees. Set by tests/conftest.py, read from
#: nothing else; empty in the hub.
_IGNORE_ENV_VALUES: frozenset[str] = frozenset()


#: What :func:`_env_credentials` last found, and the environment it was found in. Every text the
#: hub stores is checked (H495), and reading a hundred variables' names each time costs more than
#: the check itself.
_env_found: tuple[tuple, list[tuple[str, str]]] | None = None


def _env_credentials() -> list[tuple[str, str]]:
    global _env_found
    from ..env_config import pinned_environment

    # A copy of the raw table compares in microseconds; decoding every variable does not.
    now = (dict(getattr(os.environ, "_data", os.environ)), pinned_environment(), _IGNORE_ENV_VALUES)
    known = _env_found
    if known is None or known[0] != now:
        known = _env_found = (now, _read_env_credentials())
    return list(known[1])


def _read_env_credentials() -> list[tuple[str, str]]:
    from .. import env_alias
    from ..env_config import credential_values
    from ..env_provenance import masked

    def credential(name: str) -> bool:
        bare = name
        for prefix in ("JARVIS_", "NERVA_"):
            if name.startswith(prefix):
                bare = name[len(prefix):]
        # Review m2: masked() is a substring test that also matches a key's PATH, a
        # token endpoint's URL and a folder; their values are not secrets.
        upper = name.upper()
        if (upper.endswith(_NOT_SECRET_SUFFIXES)
                or env_alias.path_typed(name) or bare in env_alias.NOT_CREDENTIALS):
            return False
        # A credential's name ENDS in what it is (``GH_TOKEN``, ``OPENAI_API_KEY``,
        # ``SMTP_PASS``); a name that only contains such a word is a list, an index or a
        # setting (``GIT_CONFIG_KEY_0``, ``…_DISTRUSTED_KEYS``). The hub's own credentials
        # are named exactly (``env_alias.credential``).
        return masked(name) and (upper.endswith(_SECRET_SUFFIXES) or env_alias.credential(name))

    return [(name, value) for name, value in credential_values(credential)
            if value not in _IGNORE_ENV_VALUES]


#: What is sent in place of a text whose credentials could not be masked.
WITHHELD = "A reply could not be checked before sending, so it was withheld."


class Uncheckable(ValueError):
    """The text cannot be kept as it is written: str() of this says why, for the owner."""


def _held_masked(text: str) -> str:
    """*text* with every credential value the hub holds masked, or :class:`Uncheckable`."""
    out = text
    try:
        # Longest first, so a value that contains another is masked whole.
        for name, value in sorted(_env_credentials(), key=lambda item: -len(item[1])):
            if value in out:
                out = out.replace(value, f"[REDACTED:{name}]")
    except Exception as exc:
        logger.warning("outbound credential masking unavailable; reply withheld",
                       exc_info=True)
        raise Uncheckable("the text could not be checked for keys") from exc
    redactor = _known_redactor
    if redactor is not None:
        try:
            masked_text = redactor(out)
        except Exception as exc:
            logger.warning("outbound known-secret redactor failed; reply withheld",
                           exc_info=True)
            raise Uncheckable("the text could not be checked for keys") from exc
        if not isinstance(masked_text, str):
            raise Uncheckable("the text could not be checked for keys")
        out = masked_text
    return out


def _masked(text: str, *, passwords: bool = True) -> str:
    """*text* with every credential value and every known key format masked, or
    :class:`Uncheckable` when that could not be done. *passwords*: ``password=...`` too."""
    out = _held_masked(text)
    for name, pattern in _compiled():
        out = pattern.sub(f"[REDACTED:{name}]", out)
    return _PASSWORD_LITERAL.sub(_mask_password, out) if passwords else out


def redact_secrets(text: str, *, passwords: bool = True) -> str:
    """*text* with every credential value and every known key format masked; the fixed
    :data:`WITHHELD` sentence when that could not be done. *passwords* is off for a caller that
    has read ``password=...`` itself (``security/store_scrub``)."""
    try:
        return _masked(text, passwords=passwords)
    except Uncheckable:
        return WITHHELD


def mask_held(text: str) -> str:
    """*text* with the credential values the hub holds masked, whatever their shape; the fixed
    :data:`WITHHELD` sentence when that could not be done."""
    try:
        return _held_masked(text)
    except Uncheckable:
        return WITHHELD


# A whole reply that is a backend failure marker: "[<Provider> [API] [stream] error[: detail]]".
# The detail may be multiline and may contain JSON/Python arrays or quoted brackets.
# The header is bounded; the envelope walk below is linear in the input length.
_PROVIDER_ERROR_HEAD = re.compile(
    r"\A\s*\[(?P<who>[A-Za-z][\w .()/-]{0,40}?)(?: API)?(?: stream)? error\b")
_STATUS = re.compile(r"(?:Error code|status(?:_code)?|HTTP)\D{0,3}(?P<code>[1-5]\d\d)\b", re.IGNORECASE)
_PROVIDER_KINDS = (
    ((401, 403), "refused the hub's credentials"),
    ((404,), "does not know the requested model"),
    ((429,), "is rate limiting requests"),
)


#: The backends' own failure markers name these; anything else in a marker is not repeated
#: (review M1: "[<secret> error]" would otherwise copy the secret into the sentence).
KNOWN_PROVIDERS = {name.lower(): name for name in (
    "Claude", "Claude API", "Anthropic", "OpenAI", "OpenAI Responses", "OpenRouter", "Gemini",
    "xAI", "xAI Responses", "DeepInfra", "Groq", "Mistral", "Ollama", "Cloud LLM", "VLM",
)}


#: The marker of a compatible backend (``llm.base.ENDPOINT_FAILURE_PREFIX``). It names a
#: profile id, whose own grammar is the only thing this accepts.
_ENDPOINT_ERROR = re.compile(r"\A\s*\[Endpoint error: (?P<id>[a-z0-9][a-z0-9._:-]{0,127})\]\s*\Z")


def _provider_error_parts(text: str) -> tuple[str, str] | None:
    """Return a whole marker's provider and at most 4000 detail characters.

    The first *unquoted, balanced* closing bracket ends the marker. Prose after
    it is not a whole provider failure. The walk never copies the unbounded tail.
    """
    head = _PROVIDER_ERROR_HEAD.match(text or "")
    if head is None:
        return None
    opening = text.find("[", 0, head.end())
    depth = 0
    quote = None
    escaped = False
    for at in range(opening, len(text)):
        ch = text[at]
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        # Apostrophes inside an ordinary word are not string delimiters.
        if ch in {"'", '"'} and (at == 0 or not text[at - 1].isalnum()):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                if any(not text[end].isspace() for end in range(at + 1, len(text))):
                    return None
                return head.group("who"), text[head.end():min(at, head.end() + 4000)]
            if depth < 0:
                return None
    return None


def map_provider_error(text: str) -> str | None:
    """One user-safe sentence for a reply that is only a provider failure marker, or
    None when *text* is not one. Only a known provider's name or an endpoint's id, and
    the status code, are read; the sentence still passes the secret masking."""
    endpoint = _ENDPOINT_ERROR.match(text or "")
    if endpoint is not None:
        named, detail = endpoint.group("id"), ""
        who = f"Your endpoint {named}" if named.startswith("custom:") else f"The model provider {named}"
    else:
        parts = _provider_error_parts(text)
        if parts is None:
            return None
        who, detail = parts
        named = KNOWN_PROVIDERS.get(" ".join(who.split()).lower())
        who = f"The model provider {named}" if named else "The model provider"
    status_match = _STATUS.search(detail)
    status = int(status_match.group("code")) if status_match else None
    what = "could not answer (the request failed or the provider was unreachable)"
    if status is not None:
        what = next((label for codes, label in _PROVIDER_KINDS if status in codes),
                    "had a server error" if status >= 500 else "rejected the request")
        what = f"{what} (HTTP {status})"
    return redact_secrets(f"{who} {what}, so there is no answer. Try again shortly, or check /status.")


def _strip_cancellation(text: str) -> str:
    from ..code_interruptions import MARKER

    if MARKER not in text:
        return text
    return "\n".join(line for line in text.split("\n") if line.strip() != MARKER)


def _printable(text: str) -> str:
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    out = _CRASH_CHARS.sub("", out)
    out = _strip_format(out)
    return _strip_cancellation(out)


def sanitize_document(text: str) -> str:
    """:func:`sanitize_text` for a text that is kept and sent later as somebody's own words
    (a drafted review, H648). A chat reply that cannot be checked is replaced by a notice;
    here a notice would be kept as if it were the text, so this raises
    :class:`Uncheckable` instead."""
    out = _printable(text)
    if _provider_error_parts(out) is not None:
        raise Uncheckable("the text is only a model failure message")
    try:
        return _masked(out)
    except Uncheckable:
        raise
    except Exception as exc:
        logger.warning("outbound key patterns unavailable; text withheld", exc_info=True)
        raise Uncheckable("the text could not be checked for keys") from exc


def sanitize_text(text: str) -> str:
    """The plain-string sanitizer: crash characters, cancellation lines, secrets."""
    if not text:
        return text
    out = _printable(text)
    # Internal cancellation lines are not prose. Remove them before deciding
    # whether the complete visible reply is a provider failure envelope.
    mapped = map_provider_error(out)
    return mapped if mapped is not None else redact_secrets(out)


def sanitize_outbound(message: Any) -> Any:
    """*message* made safe to send, of the same type.

    A ``str`` subclass (an ``EphemeralReply`` with its TTL, a ``FootedReply`` with its
    spoken part) comes back as the same class with every string attribute sanitized too;
    an unchanged message comes back as the very same object. Anything that is not text is
    returned as it is (adapters only ever send text)."""
    if not isinstance(message, str) or not message:
        return message
    try:
        clean = sanitize_text(str.__str__(message))
    except Exception:
        # The gate must not lose the message, and must not send it raw either.
        logger.warning("outbound sanitizer failed; sending a notice instead", exc_info=True)
        return WITHHELD
    attrs = getattr(message, "__dict__", None) or {}
    changed_attrs = {key: sanitize_text(value) if isinstance(value, str) else value
                     for key, value in attrs.items()}
    if clean == message and changed_attrs == attrs:
        return message
    if type(message) is str:
        return clean
    rebuilt = str.__new__(type(message), clean)
    rebuilt.__dict__.update(changed_attrs)
    return rebuilt


def stream_safe_prefix(text: str) -> str:
    """Review M2: the part of a reply still being streamed that may be shown now.

    A secret still arriving is not yet a full match, so a frame of the raw text would show
    its prefix (and the first frame also fires the push notification). Only whole words
    are shown — the run after the last whitespace is held back — and nothing from the word on
    in which a credential value of the environment may have begun. The final text (``finish``)
    is sanitized whole; nothing is lost."""
    if not text:
        return ""
    cut = len(text) if text[-1].isspace() else _last_space(text, len(text))
    try:
        from ..security.secret_broker import draft_end

        end = draft_end(text, [value for _name, value in _env_credentials()])
    except Exception:
        return ""                                   # what may not show is not known
    return text[:cut if cut <= end else _last_space(text, end)].rstrip()


def safe_stream_prefix(text: str) -> str:
    """Sanitize before cutting; never expose a marker or opaque-secret prefix.

    Where a stored value may have begun only the broker that holds it can say: it ends the
    draft there. A redactor that cannot say it has its reply checked whole at finish.
    Bracket-led replies may be provider error markers; hold them until final classification
    too. Ordinary text streams at safe word boundaries.
    """
    with _known_redactor_lock:
        if not text or text.lstrip().startswith("["):
            return ""
        redactor = _known_redactor
        draft_end = _known_draft_end
        if redactor is not None:
            # One broker cannot answer for a different redactor. Keep the identity
            # check and sanitation under the install lock so a concurrent reinstall
            # cannot change the pair mid-prefix.
            if draft_end is None or redactor is not draft_end[0]:
                return ""
            try:
                end = draft_end[1](text)
            except Exception:
                return ""
            if type(end) is not int or not 0 <= end <= len(text):
                return ""
            text = text[:end]
        from ..code_interruptions import MARKER

        last_line = text.rsplit("\n", 1)[-1].strip()
        if last_line and MARKER.startswith(last_line):
            text = text.rsplit("\n", 1)[0] + "\n" if "\n" in text else ""
        return stream_safe_prefix(str(sanitize_outbound(text)))


def _last_space(text: str, end: int) -> int:
    """The index just after the last whitespace character before *end*, or 0."""
    for at in range(min(end, len(text)) - 1, -1, -1):
        if text[at].isspace():
            return at + 1
    return 0


def sanitize_label(label: Any) -> Any:
    """A button label (review M3: a clarify choice is model-authored text) through the gate;
    a label the gate empties becomes ``…`` so the button still renders."""
    if not isinstance(label, str) or not label:
        return label
    return sanitize_text(label) or "…"


def sanitize_markup(markup: Any) -> Any:
    """A Telegram ``reply_markup`` with every inline button's ``text`` through the gate; any
    other shape is returned as it is (the adapter's own checks refuse it)."""
    if not isinstance(markup, dict) or not isinstance(markup.get("inline_keyboard"), list):
        return markup
    rows = []
    for row in markup["inline_keyboard"]:
        if not isinstance(row, list):
            return markup
        rows.append([{**button, "text": sanitize_label(button.get("text"))}
                     if isinstance(button, dict) and "text" in button else button for button in row])
    return {**markup, "inline_keyboard": rows}


def is_silence(message: Any) -> bool:
    """Whether *message* is the agent's choice to send nothing: exactly the token."""
    return isinstance(message, str) and message.strip().upper() == SILENCE_TOKEN


def may_become_silence(partial: Any) -> bool:
    """Whether streamed text so far could still turn out to be the silence token (a reply
    written in place must not start until it cannot)."""
    if not isinstance(partial, str):
        return False
    head = partial.lstrip().upper()
    return bool(head) and len(head) <= len(SILENCE_TOKEN) + 8 and SILENCE_TOKEN.startswith(head.rstrip())


__all__ = [
    "EMPTY_TURN_REPLY", "FAILED_TURN_REPLY", "SILENCE_TOKEN", "install_known_secret_redactor",
    "is_silence", "map_provider_error", "sanitize_label", "sanitize_markup", "stream_safe_prefix", "safe_stream_prefix", "may_become_silence", "redact_secrets", "sanitize_outbound", "sanitize_text",
]
