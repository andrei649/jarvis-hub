"""Mid-turn prompts for `nerva chat` (H226): clarify questions, secret entry, approvals.

Nothing here is a second mechanism. While `POST /chat` runs, the turn's clarify and
secret prompts wait in the hub's pending-input runtime, bound to the credential that
started the turn; this module finds them with ``GET /chat/pending`` and answers them
with ``POST /chat/pending/{id}/answer``, the routes the HUD's non-streaming turn uses.

* A clarify answer is the owner's typed text. The hub hands it to the turn through the
  clarify tool, which is registered ``untrusted_output``: the loop fences it as data and
  raises the turn's taint, exactly as for a HUD answer. An answer that looks like a key
  or token is not sent: a secret never travels as an answer.
* A secret is read with ``getpass`` (never echoed), sent only to the admin-guarded
  secret broker route (``POST /api/secrets/broker``, the HUD's Secrets panel route),
  and never to the turn: the pending prompt is answered with the marker ``"stored"``,
  which the hub accepts only once the broker holds the name. The value is never
  printed, logged, written to the usage receipt or put in the conversation.
* An action that needs a yes is an approval card. While the turn that asked for it waits,
  the card is shown here and decided through ``POST /autonomy/tasks/{id}/decision``
  (admin-guarded), the route the HUD's decision inbox and `nerva approvals` use, and the
  turn goes on with what came of it. Enter leaves it queued. There is no local bypass and
  no batch accept.
* A ``sudo`` command is such a card too. With the yes, the owner may type the password
  (never echoed) for that one command: ``POST /autonomy/tasks/{id}/sudo-password`` holds it
  in the hub's memory for two minutes at most, and it is used once.
* A yes before ``/new``, ``/reset`` or ``/undo`` is asked here when the owner switched that on.

Each prompt says how long it is waited for. A line typed after that is not used as an answer.

Every string the model or the hub wrote is untrusted on the terminal (G4 review M2/M3):
it is stripped of control, format (bidi, zero-width), separator, surrogate and
private-use characters, and every line of it is drawn behind a fixed gutter (``│``), so
it can never pose as a line Nerva itself prints. Nerva's own lines start at column 0.

Only an interactive terminal is asked: with stdin piped (a script), nothing is read.
"""

from __future__ import annotations

import getpass
import inspect
import json
import re
import select
import threading
import time
import unicodedata
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .client import HubError, carries_secrets

#: How often the pending list is read while the turn runs.
POLL_SECONDS = 0.5
#: How long a turn that may wait on the owner is allowed to take: the hub's clarify
#: window is an hour by default, plus the turn on either side of it.
TURN_TIMEOUT_SECONDS = 75 * 60.0
#: How often a long turn says it is still running.
STILL_WAITING_SECONDS = 60.0
_MAX_ATTEMPTS = 3
_CANCEL = {"/cancel", "!cancel", "/skip"}
GUTTER = "  │ "
_SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,127}\Z")
#: Common key and token shapes. Not exhaustive: the hub's own scanner runs as well.
_KEY_SHAPES = re.compile(
    r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{6,}|\bgh[pousr]_[A-Za-z0-9]{10,}|\bxox[abpr]-[A-Za-z0-9-]{8,}"
    r"|\bAKIA[0-9A-Z]{12,}|\bAIza[0-9A-Za-z_-]{20,}|\bglpat-[A-Za-z0-9_-]{10,}|\beyJ[A-Za-z0-9_-]{10,}\."
)


def card_safe(text: Any) -> str:
    """One line with no control, format, separator, surrogate or private-use character
    (the rule of agents.core.subagents.card_safe, kept here so the CLI imports no hub
    module): no ANSI, no bidi override, no zero-width mark, whitespace collapsed."""
    kept = []
    for char in str("" if text is None else text):
        kept.append(" " if unicodedata.category(char) in _UNSAFE_CATEGORIES else char)
    return " ".join("".join(kept).split())


#: card_safe's rule: control (C0/C1), format (bidi, zero-width, BOM), line/paragraph
#: separator, surrogate and private-use characters.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})


def terminal_unsafe(text: Any) -> bool:
    """Whether *text* holds a character card_safe would remove — for a hub string that
    must be drawn exactly or not at all (a completion candidate the hub must resolve)."""
    return any(unicodedata.category(char) in _UNSAFE_CATEGORIES for char in str("" if text is None else text))


def _bounded(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _cut(text: str, width: int) -> str:
    """*text*, or its start and how much of it is not shown: what a yes covers is never cut in silence."""
    if len(text) <= width:
        return text
    return f"{text[:width]}… ({len(text) - width} more characters not shown; the Decision Inbox shows it whole)"


def untrusted_lines(text: Any, *, width: int = 300, max_lines: int = 12) -> list[str]:
    """Model-written text as gutter lines: each source line made card-safe, bounded."""
    raw = str("" if text is None else text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [_bounded(card_safe(line), width) for line in raw.split("\n")]
    lines = [line for line in lines if line] or [""]
    if len(lines) > max_lines:
        lines = lines[: max_lines - 1] + ["…"]
    return [GUTTER + line for line in lines]


def looks_like_secret(text: str) -> bool:
    """Whether a typed text looks like a key or token (never sent as an answer).

    A long value after a word such as key, code or password counts also when it reads as a name:
    a passphrase in plain words does.
    """
    if _KEY_SHAPES.search(text):
        return True
    try:
        from agents.core.security.scanner import SecretScanner, states_a_secret

        if states_a_secret(text):
            return True
        return bool(SecretScanner().scan(text).findings)
    except Exception:
        return False


def _say(ctx, text: str = "") -> None:
    try:
        ctx.err.write(text + "\n")
        ctx.err.flush()
    except (AttributeError, OSError, ValueError, UnicodeEncodeError):
        pass


#: What :func:`_readline` answers once the hub no longer waits: the time has passed, or somebody
#: answered on another surface.
OVER = object()
#: How often a terminal that waits for a line looks whether the prompt still stands.
_LOOK_SECONDS = 2.0


def _until(question: dict) -> float | None:
    """When the hub stops waiting for *question*, on this machine's clock; None: it says no time."""
    left = question.get("expires_in")
    return time.monotonic() + left if type(left) in (int, float) and left >= 0 else None


def _duration(seconds: float) -> str:
    whole = max(0, int(seconds))
    if whole < 90:
        return f"{whole} seconds"
    return f"{round(whole / 60)} minutes" if whole < 5400 else f"{round(whole / 3600)} hours"


def _say_window(ctx, until: float | None, then: str) -> None:
    if until is not None and until > time.monotonic():
        _say(ctx, f"Waits {_duration(until - time.monotonic())} for you; {then}.")


def _still_waits(client, question: dict) -> Callable[[], bool]:
    """Whether the hub still waits for *question*; a hub that does not say is taken to."""
    def look() -> bool:
        try:
            listed = _pending(client, None, strict=True)
        except (HubError, _PollRefused):
            return True
        return listed is None or any(row.get("id") == question.get("id") for row in listed)

    return look


def _say_over(ctx, until: float | None, then: str) -> None:
    _say(ctx)
    late = until is not None and time.monotonic() >= until
    _say(ctx, f"{'time is up' if late else 'this no longer waits: it was answered elsewhere, or its turn ended'}; {then}")


def _line_in_time(ctx, until: float, still: Callable[[], bool]) -> bool:
    """Whether a line can be read while the prompt stands. Where the terminal cannot be watched (Windows, a
    test's text), the read is simply started, and the hub refuses an answer that comes late."""
    try:
        handle = ctx.inp.fileno()
        while (left := until - time.monotonic()) > 0:
            if select.select([handle], [], [], min(left, _LOOK_SECONDS))[0]:
                return True
            if not still():
                return False
        return False
    except (AttributeError, OSError, ValueError, TypeError):
        return True


def _readline(ctx, prompt: str, until: float | None = None, still: Callable[[], bool] = lambda: True) -> Any:
    """One line from the terminal, None at end of input, or OVER."""
    try:
        ctx.err.write(prompt)
        ctx.err.flush()
    except (AttributeError, OSError, ValueError):
        pass
    if until is not None and not _line_in_time(ctx, until, still):
        return OVER
    try:
        line = ctx.inp.readline()
    except (OSError, ValueError):
        return None
    if not line:
        return None
    return line.rstrip("\r\n")


def _bare(label: str) -> str:
    stripped = label.strip()
    suffix = "(recommended)"
    return stripped[: -len(suffix)].strip() if stripped.casefold().endswith(suffix) else stripped


def _is_choice(text: str, choices: list[str], multi: bool) -> bool:
    """Whether *text* names offered choices (numbers or labels); else it is an own answer."""
    tokens = [t.strip() for t in (text.split(",") if multi and "," in text else
                                  text.split() if multi and all(p.isdigit() for p in text.split())
                                  else [text])]
    if not tokens or not all(tokens):
        return False
    labels = [_bare(c).casefold() for c in choices]
    for token in tokens:
        if token.isdigit():
            if not 1 <= int(token) <= len(choices):
                return False
        elif _bare(token).casefold() not in labels:
            return False
    return True


def _post(client, path: str, body: Any) -> tuple[int, Any]:
    try:
        return 200, client.post(path, body)
    except HubError as exc:
        return exc.status, exc.reason


#: The hub, or the way to it, was away: nothing is known about what was sent (0: no answer at all).
_AWAY = frozenset({0, 502, 503, 504})
#: What :func:`_answer_clarify` and :func:`_answer_secret` answer then. The question may still wait.
UNREACHED = "unreached"


def _origin_line(question: dict, session_id: str | None) -> str:
    asked_in = card_safe(question.get("session_id", ""))[:128]
    if session_id is None and asked_in:
        return f"  (asked by the turn in conversation {asked_in})"
    return ""


def _unreached(ctx, what: str) -> str:
    _say(ctx, f"the hub cannot be reached; {what} may not have arrived")
    return UNREACHED


def _answer_clarify(ctx, client, question: dict, session_id: str | None = None) -> str:
    prompt_id = str(question.get("id", ""))
    choices = [str(c) for c in (question.get("choices") or []) if isinstance(c, str)][:4]
    multi = question.get("multi_select") is True
    _say(ctx)
    _say(ctx, "? The turn asks a question (its words, between the bars):")
    origin = _origin_line(question, session_id)
    if origin:
        _say(ctx, origin)
    for line in untrusted_lines(question.get("question", "")):
        _say(ctx, line)
    for index, choice in enumerate(choices, 1):
        _say(ctx, f"{GUTTER}{index}. {_bounded(card_safe(choice), 300)}")
    if choices:
        how = ("numbers or labels separated by commas" if multi else "a number or a label")
        _say(ctx, f"Answer with {how}, or type your own answer. /cancel declines.")
    else:
        _say(ctx, "Type your answer. /cancel declines.")
    _say(ctx, "Never type a password or key here: Nerva asks for secrets only with its own "
              "'Nerva needs the key' prompt, which does not show what you type.")
    until = _until(question)
    _say_window(ctx, until, "then the turn goes on without an answer")
    path = f"/chat/pending/{quote(prompt_id, safe='')}/answer"
    for _ in range(_MAX_ATTEMPTS):
        text = _readline(ctx, "answer> ", until, _still_waits(client, question))
        if text is OVER:
            _say_over(ctx, until, "nothing is sent from here")
            return "gone"
        if text is None or text.strip().casefold() in _CANCEL:
            status, _ = _post(client, path, {"cancel": True})
            if status in _AWAY:
                return _unreached(ctx, "your answer")
            _say(ctx, "declined; the turn continues without an answer")
            return "cancelled" if status == 200 else "gone"
        text = text.strip()
        if not text:
            continue
        if looks_like_secret(text):
            _say(ctx, "not sent: that looks like a key or token, and an answer goes into the "
                      "conversation. Type something else, or /cancel")
            continue
        body: dict[str, Any]
        if not choices or _is_choice(text, choices, multi):
            body = {"answer": text}
        else:
            body = {"answer": text, "other": True}
        status, _ = _post(client, path, body)
        if status == 200:
            return "answered"
        if status == 404:
            _say(ctx, "this question is no longer waiting (answered elsewhere, or timed out)")
            return "gone"
        if status in (401, 403):
            _say(ctx, "this terminal's credential cannot answer this question")
            return "refused"
        if status in _AWAY:
            return _unreached(ctx, "your answer")
        _say(ctx, "not accepted; try again")
    _post(client, path, {"cancel": True})
    _say(ctx, "no usable answer; declined")
    return "cancelled"


def _answer_secret(ctx, client, question: dict, read_secret: Callable[[str], str],
                   session_id: str | None = None) -> str:
    prompt_id = str(question.get("id", ""))
    raw_name = question.get("name", "")
    path = f"/chat/pending/{quote(prompt_id, safe='')}/answer"
    if not isinstance(raw_name, str) or not _SECRET_NAME.match(raw_name):
        _post(client, path, {"cancel": True})
        _say(ctx, "declined a secret request with an invalid name")
        return "cancelled"
    name = raw_name
    _say(ctx)
    _say(ctx, f"! Nerva needs the key {name} for a skill you installed.")
    origin = _origin_line(question, session_id)
    if origin:
        _say(ctx, origin)
    reason = _bounded(card_safe(question.get("question", "")), 300)
    if reason:
        _say(ctx, "  the turn says (its words, not Nerva's):")
        _say(ctx, GUTTER + reason)
    base = getattr(client, "base_url", "")
    if not carries_secrets(str(base)):
        _post(client, path, {"cancel": True})
        _say(ctx, "declined: the hub is reached over plain http on another machine, so a "
                  "secret is not sent from here — store it on the hub's machine "
                  "(the HUD's Secrets panel), then ask again")
        return "cancelled"
    _say(ctx, f"Type the value of {name}. It is not shown, goes only to the hub's secret "
              "store, and the conversation sees the name, never the value. Never type a "
              "Nerva token here. An empty line declines.")
    _say_window(ctx, _until(question), "then the turn goes on without it")
    try:
        value = read_secret(f"{name}: ")
    except (EOFError, KeyboardInterrupt, OSError):
        value = ""
    if not value:
        _post(client, path, {"cancel": True})
        _say(ctx, "declined; nothing was stored")
        return "cancelled"
    try:
        status, said = _post(client, "/api/secrets/broker", {"name": name, "value": value})
    finally:
        value = ""  # noqa: F841 — drop the only local reference as soon as it is sent
    if status in _AWAY and said != "secret broker not available":      # that one is the hub's own refusal
        return _unreached(ctx, f"the value of {name}")
    if status != 200:
        _post(client, path, {"cancel": True})
        if status in (401, 403):
            _say(ctx, "not stored: only the owner can store a secret (this terminal has no "
                      "admin credential)")
        elif status == 409:
            _say(ctx, "not stored: your administrator manages this configuration")
        else:
            _say(ctx, f"not stored: the hub refused (HTTP {status})")
        return "refused"
    status, _ = _post(client, path, {"answer": "stored"})
    if status == 200:
        _say(ctx, f"stored {name}; the turn continues")
        return "answered"
    if status in _AWAY:
        return _unreached(ctx, f"{name} is stored, but the word of it")
    _say(ctx, f"stored {name}, but the question was no longer waiting")
    return "gone"


def _answer_confirmation(ctx, client, question: dict, session_id: str | None = None) -> str:
    """A yes or a no to one change of the conversation. Anything but a yes is a no."""
    path = f"/chat/pending/{quote(str(question.get('id', '')), safe='')}/answer"
    until = _until(question)
    _say(ctx)
    _say(ctx, f"! {_bounded(card_safe(question.get('question', '')), 300)}")
    origin = _origin_line(question, session_id)
    if origin:
        _say(ctx, origin)
    _say_window(ctx, until, "then nothing changes")
    text = _readline(ctx, "[y]es, or Enter for no> ", until, _still_waits(client, question))
    if text is OVER:
        _say_over(ctx, until, "nothing is sent from here")
        return "gone"
    agreed = isinstance(text, str) and text.strip().casefold() in {"y", "yes"}
    status, _ = _post(client, path, {"answer": "once"} if agreed else {"cancel": True})
    if status == 200:
        return "answered" if agreed else "cancelled"
    if status in _AWAY:
        return _unreached(ctx, "your answer")
    _say(ctx, "this question is no longer waiting; nothing changed")
    return "gone"


def _answer_approval(ctx, client, question: dict, read_secret: Callable[[str], str],
                     session_id: str | None = None) -> str:
    """The card of an action the waiting turn asked for. The card's own route decides it; the turn
    sees that and goes on. Left alone, it stays queued and the turn is let go."""
    path = f"/chat/pending/{quote(str(question.get('id', '')), safe='')}/answer"
    task_id = question.get("task_id")
    if type(task_id) is not int or task_id <= 0:
        return "gone"
    until, unsettled = _until(question), []
    if until is not None and time.monotonic() >= until:
        return "gone"
    origin = _origin_line(question, session_id)
    if origin:
        _say(ctx, origin)
    decided = decide_queued(ctx, [task_id], unsettled=unsettled, until=until, read_secret=read_secret,
                            still=_still_waits(client, question))
    if unsettled:
        return UNREACHED
    if decided.get(task_id) in ("accept", "reject"):
        _say(ctx, "the turn goes on" if until is None or time.monotonic() < until
             else "the turn had already ended; the hub acts on your decision by itself")
        return "answered"
    if until is not None and time.monotonic() >= until:
        return "gone"
    status, _ = _post(client, path, {"cancel": True})
    return "cancelled" if status == 200 else UNREACHED if status in _AWAY else "gone"


def answer_question(ctx, client, question: dict, read_secret: Callable[[str], str],
                    session_id: str | None = None) -> str:
    """Ask the person at this terminal what the waiting turn asks, by its kind."""
    kind = question.get("kind")
    if kind == "secret":
        return _answer_secret(ctx, client, question, read_secret, session_id)
    if kind == "approval":
        return _answer_approval(ctx, client, question, read_secret, session_id)
    if kind == "confirmation":
        return _answer_confirmation(ctx, client, question, session_id)
    return _answer_clarify(ctx, client, question, session_id)


class _PollRefused(Exception):
    pass


def _pending(client, session_id: str | None, *, strict: bool = False) -> list[dict] | None:
    """The live questions; None on an older hub without the routes. A refusal (401,
    403, 429) is raised so the owner sees it instead of a silent wait. With *strict*, so is
    a hub that is out of reach, which otherwise reads as no question."""
    path = "/chat/pending" + (f"?session_id={quote(session_id, safe='')}" if session_id else "")
    try:
        reply = client.get(path)
    except HubError as exc:
        if exc.status in (404, 405):
            return None
        if exc.status in (401, 403, 429):
            raise _PollRefused(exc.status) from None
        if strict:
            raise
        return []
    questions = reply.get("questions") if isinstance(reply, dict) else None
    return [q for q in questions if isinstance(q, dict)] if isinstance(questions, list) else []


def _post_turn(client, body: dict) -> Any:
    post = client.post
    try:
        accepts_timeout = "timeout" in inspect.signature(post).parameters
    except (TypeError, ValueError):
        accepts_timeout = False
    if accepts_timeout:
        return post("/chat", body, timeout=TURN_TIMEOUT_SECONDS)
    return post("/chat", body)


def run_turn(ctx, body: dict, *, read_secret: Callable[[str], str] | None = None,
             cards: set[int] | None = None) -> Any:
    """``POST /chat`` while answering the turn's questions on this terminal. *cards* receives the
    approval cards that were shown here on the way: they are not shown again after the turn."""
    client = ctx.client()
    reader = read_secret or (lambda prompt: getpass.getpass(prompt, stream=ctx.err))
    box: dict[str, Any] = {}

    def turn() -> None:
        try:
            box["reply"] = _post_turn(client, body)
        except BaseException as exc:  # handed to the caller's thread unchanged
            box["error"] = exc

    worker = threading.Thread(target=turn, name="nerva-chat-turn", daemon=True)
    worker.start()
    seen: set[str] = set()
    polling = True
    backoff_until = 0.0
    started = last_note = time.monotonic()
    session_id = body.get("session_id") if isinstance(body.get("session_id"), str) else None
    while True:
        worker.join(POLL_SECONDS)
        if not worker.is_alive():
            break
        now = time.monotonic()
        if now - last_note >= STILL_WAITING_SECONDS:
            last_note = now
            _say(ctx, f"… still waiting for the turn ({int((now - started) // 60)} min; Ctrl-C stops waiting)")
        if not polling or now < backoff_until:
            continue
        try:
            questions = _pending(client, session_id)
        except _PollRefused as refused:
            status = refused.args[0]
            if status == 429:
                _say(ctx, "the hub is rate-limiting this terminal; questions are checked again in 10 s")
                backoff_until = now + 10.0
            else:
                _say(ctx, f"this terminal cannot read the turn's questions (HTTP {status}); "
                          "they will wait until they time out")
                polling = False
            continue
        if questions is None:
            polling = False  # an older hub without the pending routes
            continue
        for question in questions:
            prompt_id = str(question.get("id", ""))
            if not prompt_id or prompt_id in seen:
                continue
            seen.add(prompt_id)
            result = answer_question(ctx, client, question, reader, session_id)
            if cards is not None and result != UNREACHED and type(question.get("task_id")) is int:
                cards.add(question["task_id"])
            if result == UNREACHED:
                seen.discard(prompt_id)      # asked again once the hub lists it again
    if "error" in box:
        raise box["error"]
    return box.get("reply")


#: The longest command a card can hold is 4000 characters: it is drawn whole, whatever it says.
_WHOLE = 5000


def _payload_summary(payload: dict) -> list[str]:
    args = payload.get("args")
    if payload.get("tool") == "terminal_run" and isinstance(args, dict) and isinstance(args.get("command"), str):
        from agents.core.child_terminal import folder_inside

        inside = folder_inside(payload, args.get("cwd"))
        rest = {("folder in it" if key == "cwd" and inside is not None else key):
                (inside if key == "cwd" and inside is not None else value)
                for key, value in args.items() if key != "command" and value is not None}
        return ["command:", *untrusted_lines(args["command"], width=_WHOLE, max_lines=_WHOLE),
                *(line for key, value in sorted(rest.items())
                  for line in (f"{card_safe(key)}:", GUTTER + _bounded(card_safe(value), 1100)))]
    for key in ("command", "cmd", "argv", "path", "url"):
        if key in payload:
            value = payload[key]
            shown = " ".join(str(v) for v in value) if isinstance(value, list) else value
            return [f"{key}:", GUTTER + _cut(card_safe(shown), 600)]
    try:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(payload)
    return ["payload:", GUTTER + _cut(card_safe(text), 600)] if payload else []


def message_lines(task: dict) -> list[str]:
    """Where a card that sends a written message sends it, and the whole text (H062)."""
    from agents.core.autonomy.dry_run import outgoing_message

    message = outgoing_message(task)
    if message is None:
        return []
    to, text = message
    return ["to:", GUTTER + card_safe(to), "message:", *untrusted_lines(text, width=5000, max_lines=5000)]


def script_lines(task: dict) -> list[str]:
    """All that a card to run a skill's own script approves (H342)."""
    from agents.core.autonomy.dry_run import script_request

    # Each text is plain ASCII already (a quoted string), so it is shown as it is, uncut.
    return [line for name, text in script_request(task) or () for line in (f"{name}:", GUTTER + text)]


def agent_lines(task: dict) -> list[str]:
    """All that a card to start somebody else's agent approves (H421)."""
    from agents.core.autonomy.dry_run import agent_request

    rows = agent_request(task)
    if rows is None:
        return []
    return [*(line for name, text in rows[:-1] for line in (f"{name}:", GUTTER + card_safe(text))),
            "task:", *untrusted_lines(rows[-1][1], width=5000, max_lines=5000)]


def code_lines(task: dict) -> list[str]:
    """All that a card to run code the model wrote approves (H305), the code last."""
    from agents.core.autonomy.dry_run import code_request

    rows = code_request(task)
    if rows is None:
        return []
    return [*(line for name, text in rows[:-1] for line in (f"{name}:", GUTTER + card_safe(text))),
            "code:", *(GUTTER + "".join(" " if unicodedata.category(char) in _UNSAFE_CATEGORIES else char
                                        for char in line.expandtabs(4)) for line in rows[-1][1].split("\n"))]


def clip_lines(task: dict) -> list[str]:
    """All that the card of a sound clip approves (H524): who gets the text, the voice and the whole text."""
    from agents.core.autonomy.dry_run import clip_request

    rows = clip_request(task)
    if rows is None:
        return []
    return [*(line for name, text in rows[:-1] for line in (f"{name}:", GUTTER + card_safe(text))),
            "text:", *untrusted_lines(rows[-1][1], width=5000, max_lines=5000)]


def browser_lines(task: dict) -> list[str]:
    """Every step of a browser plan, whole (H246): its card asks the owner to read them all."""
    from agents.core.autonomy.dry_run import browser_request

    return [line for name, text in browser_request(task) or () for line in (f"{name}:", GUTTER + card_safe(text))]


def hook_lines(task: dict) -> list[str]:
    """All that a hook's card approves: when it runs, the exact command, and each file with its digest (H021)."""
    payload = task.get("payload") if task.get("kind") == "hooks.define" else None
    view = payload.get("preview") if isinstance(payload, dict) else None
    if not isinstance(view, dict):
        return []
    files = [f"{row.get('path')} · {row.get('size')} bytes · sha256 {row.get('sha256')}"
             for row in view.get("files") or [] if isinstance(row, dict)]
    rows = [("what", view.get("action")), ("runs on", f"{view.get('event')}: {view.get('event_doc')}"),
            ({"command.before": "for commands", "message.before": "for channels"}.get(view.get("event"), "for tools"),
             view.get("matcher")), ("command", view.get("command")),
            *(("file it runs", row) for row in files), ("time limit", f"{view.get('timeout_s')} seconds"),
            ("takes the place of", view.get("replaces")), ("effect", view.get("effect"))]
    return [line for name, value in rows if value for line in (f"{name}:", GUTTER + card_safe(value))]


def media_lines(task: dict) -> list[str]:
    """All that a media card approves: what plays or stops, on which device, and how; or the pictures
    and clips that become one video."""
    from types import SimpleNamespace

    from agents.core.creative import render_job
    from agents.core.media_approval import card_lines

    shown = SimpleNamespace(**{key: task.get(key) for key in ("kind", "title", "payload")})
    rows = render_job.card_lines(shown) or card_lines(shown)
    return [line for name, value in rows for line in (f"{name}:", GUTTER + card_safe(value))]


def privacy_lines(task: dict) -> list[str]:
    """What the hub says this request keeps about people."""
    payload = task.get("payload")
    text = payload.get("privacy_note") if isinstance(payload, dict) else None
    return ["privacy:", GUTTER + _bounded(card_safe(text), 600)] if text else []


def undo_lines(task: Any) -> list[str]:
    """What of this change can be taken back, for a request that keeps the file as it was."""
    from agents.core.autonomy.file_undo import kept_line

    text = kept_line(task) if isinstance(task, dict) else ""
    return ["undo: " + _bounded(card_safe(text), 400)] if text else []


def risk_lines(task: Any) -> list[str]:
    """What the hub says the command on this card risks (H481), or nothing."""
    risk = task.get("command_risk") if isinstance(task, dict) else None
    if not isinstance(risk, dict) or not isinstance(risk.get("summary"), str):
        return []
    return ["risk: " + _bounded(card_safe(risk["summary"]), 600)]


def place_lines(task: Any) -> list[str]:
    """Where a sub-agent's command is held to: its own copy of the project, and the branch (H402)."""
    from agents.core.child_terminal import CARD, card_facts

    where = card_facts(task.get("payload")) if isinstance(task, dict) else None
    if where is None:
        return []
    return ["runs in: " + card_safe(where[0]), "branch: " + card_safe(where[1]), CARD]


def terminal_lines(task: Any) -> list[str]:
    """What the card of a line typed in one of the owner's terminals adds: whether typing is allowed (H138)."""
    from agents.core.environments.terminal_sessions import card_facts

    facts = card_facts(task.get("payload")) if isinstance(task, dict) else None
    return [] if facts is None else ["terminal: " + card_safe(facts[0]), "typed input: " + facts[1]]


def render_card(ctx, task: dict) -> None:
    """One approval card. Nerva's own words at column 0; hub and model text card-safe."""
    from agents.core.autonomy.file_undo import undo_label

    flag = undo_label(task, "reversible", "IRREVERSIBLE")
    tier = card_safe(task.get("tier_name") or task.get("risk_tier", "?"))[:20]
    _say(ctx)
    _say(ctx, f"! approval #{card_safe(task.get('id', '?'))[:20]}  tier {tier}  {flag}  "
              f"kind {card_safe(task.get('kind', '?'))[:80]}")
    _say(ctx, "title:")
    _say(ctx, GUTTER + _bounded(card_safe(task.get("title", "")), 400))
    payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
    for line in (*risk_lines(task), *place_lines(task), *terminal_lines(task), *(message_lines(task) or script_lines(task) or agent_lines(task) or code_lines(task) or clip_lines(task)
                                      or browser_lines(task) or hook_lines(task) or media_lines(task)
                                      or _payload_summary(payload))):
        _say(ctx, line)
    for line in privacy_lines(task):
        _say(ctx, line)
    origin = card_safe(task.get("origin", ""))[:40]
    if origin:
        tainted = origin in {"inbound", "recall:untrusted"} or "untrusted" in origin
        _say(ctx, f"origin: {origin}" + ("  (asked by a turn that read untrusted content)" if tainted else ""))
    mode = task.get("approval_mode")
    if isinstance(mode, dict) and mode.get("mode"):
        _say(ctx, f"approval mode: {card_safe(mode.get('mode'))[:20]}")
    for line in expiry_lines(task):
        _say(ctx, line)
    if task.get("consent_offer"):
        _say(ctx, "a reusable consent is offered for this card: decide it with `nerva approvals consent`")
    rollback = task.get("rollback")
    if isinstance(rollback, dict) and rollback.get("description"):
        _say(ctx, "rollback:")
        _say(ctx, GUTTER + _bounded(card_safe(rollback.get("description")), 300))


def expiry_lines(task: Any) -> list[str]:
    """Until when the card may be answered, when it has a time limit."""
    until = task.get("approval_deadline_at") if isinstance(task, dict) else None
    if not until:
        return []
    from .owner_time import shown

    return [f"expires: {card_safe(shown(until))[:40]}; unanswered, it does not run"]


def give_sudo_password(ctx, client, task_id: int, read_secret: Callable[[str], str]) -> None:
    """Offer to hand over the `sudo` password for the command about to be approved (H226)."""
    if not carries_secrets(str(getattr(client, "base_url", ""))):
        _say(ctx, "sudo may ask for a password, and the hub is reached over plain http on another machine: "
                  "none is sent from here")
        return
    _say(ctx, "The command runs `sudo`. If it needs your password on the hub's computer, type it now: it is not "
              "shown, goes to the system's own sudo for this one command, and is kept for two minutes at most. "
              "Enter: approve without one.")
    try:
        value = read_secret("sudo password: ")
    except (EOFError, KeyboardInterrupt, OSError):
        value = ""
    if not value:
        return
    try:
        status, _ = _post(client, f"/autonomy/tasks/{task_id}/sudo-password", {"password": value})
    finally:
        value = ""  # noqa: F841 — drop the only local reference as soon as it is sent
    if status != 200:
        _say(ctx, "the password was not taken; without one the command may fail")


def decide_queued(ctx, pending_ids: list[Any], *, listed_at: str = "/autonomy/approvals",
                  unsettled: list[int] | None = None, until: float | None = None,
                  read_secret: Callable[[str], str] | None = None,
                  still: Callable[[], bool] = lambda: True) -> dict[int, str]:
    """Show each approval card this turn queued and decide it here, one at a time. *listed_at* is
    where the hub lists the cards. *unsettled* receives those the hub was out of reach for: their
    cards were not shown, or nothing says whether the decision arrived. *until*: when the turn that
    waits for the card goes on without it (H226)."""
    ids = [i for i in pending_ids if type(i) is int and i > 0]
    if not ids:
        return {}
    client = ctx.client()
    try:
        listing = client.get(listed_at)
    except HubError as exc:
        if exc.status in (401, 403):
            _say(ctx, "approvals need the owner's admin credential; they stay queued — "
                      "the owner decides them with `nerva approvals` or the HUD")
        elif exc.status in _AWAY:
            _say(ctx, f"the hub cannot be reached to show {len(ids)} approval(s); "
                      "`nerva approvals` lists what still waits")
            if unsettled is not None:
                unsettled.extend(ids)
        return {}
    cards = {t.get("id"): t for t in ((listing or {}).get("pending") or []) if isinstance(t, dict)}
    decided: dict[int, str] = {}
    actions = {"a": "accept", "accept": "accept", "r": "reject", "reject": "reject",
               "d": "defer", "defer": "defer"}
    for index, task_id in enumerate(ids):
        task = cards.get(task_id)
        if task is None or (unsettled is not None and task.get("status") == "deferred"):
            if unsettled is not None:            # a chat that stays open names what became of it
                _say(ctx, f"#{task_id} no longer waits for a decision: it was decided or put off, or its time ran out")
            continue
        render_card(ctx, task)
        _say_window(ctx, until, "then the turn ends and the card stays queued")
        choice = None
        for _ in range(_MAX_ATTEMPTS):
            text = _readline(ctx, "[a]ccept, [r]eject, [d]efer, or Enter to leave it queued> ", until, still)
            if text is OVER:
                _say_over(ctx, until, "nothing was decided here")
                break
            if text is None or not text.strip():
                break
            choice = actions.get(text.strip().casefold())
            if choice is not None:
                break
            _say(ctx, "type a, r or d")
        if text is OVER:
            continue
        if choice is None:
            _say(ctx, f"#{task_id} stays queued — `nerva approvals`")
            continue
        if choice == "accept" and task.get("sudo_password") is True and read_secret is not None:
            give_sudo_password(ctx, client, task_id, read_secret)
        status, reply = _post(client, f"/autonomy/tasks/{task_id}/decision", {"action": choice})
        if status == 200:
            state = (reply or {}).get("task", {}).get("status", "done") if isinstance(reply, dict) else "done"
            _say(ctx, f"#{task_id} {choice}ed → {card_safe(state)[:40]}")
            decided[task_id] = choice
        elif status in (401, 403):
            _say(ctx, f"#{task_id} not decided: only the owner can; it stays queued")
        elif status in _AWAY:
            more = f"{len(ids) - index - 1} more approval(s) not shown. " if ids[index + 1:] else ""
            _say(ctx, f"#{task_id}: the hub cannot be reached; your decision may not have arrived. {more}"
                      "`nerva approvals` lists what still waits")
            if unsettled is not None:
                unsettled.extend(ids[index:])
            break                                # nor would the next card get there
        elif status == 409:
            why = f": {card_safe(reply)[:200]}" if isinstance(reply, str) and reply else ""
            _say(ctx, f"#{task_id} not decided{why}. It may have expired or been answered elsewhere; "
                      "`nerva approvals` lists what still waits")
        else:
            _say(ctx, f"#{task_id} not decided (HTTP {status}); it stays queued")
    return decided

#: The earlier private name, kept for callers that used it.
_render_card = render_card
