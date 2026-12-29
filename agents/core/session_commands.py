"""H064: the conversation-lifecycle commands every chat door shares.

``/new``, ``/topic new``, ``/undo``, ``/retry``, ``/branch``, ``/open`` and ``/compress``
change which stored session a conversation is on. This module reads such a command
(:func:`parse`), decides what the next session holds (:func:`prepare`) and says where the
conversation stands afterwards (:func:`state_line`). Moving the conversation there belongs
to the door: ``Orchestrator._direct_session_command`` for the web and the CLI,
``ChannelSessionLifecycle.change`` for a chat channel.

Two rules hold for all of them. The session a command starts from is never edited: what is
kept is copied into a new session, so every change can be taken back with ``/open``. And a
command that cannot be done whole says so and leaves the conversation where it was.

``/topic`` and ``/insights`` only read the conversation; their handlers are here. ``/save`` is
in ``session_save``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import own_messages, turn_status
from .owner_language import known, say
from .turn_status import COMPACTION

logger = logging.getLogger("jarvis.session_commands")

MAX_UNDO = 20
MAX_KEEP = 40
DEFAULT_KEEP = 4
MAX_ECHO_CHARS = 1_500
MAX_INSIGHT_DAYS = 30
DEFAULT_INSIGHT_DAYS = 7
_UNCHANGED = "Nothing changed."
#: How ``channels.media_reader`` and ``sticker_reader`` introduce what they saw in a picture.
_MACHINE_READ = "A local vision model described"

#: Why a conversation left the clean list (H443) that mean someone else's words are in it.
_OUTSIDE = frozenset({"inbound", "observed", "guest", "foreign_import", "undecidable"})
#: Commands whose answer is a model turn, so ``/retry`` may send them again.
_MODEL_COMMANDS = frozenset({"plan", "bundle"})

#: The chat route (``session.build_session_key``) and generation a channel turn runs on.
channel_route: ContextVar[tuple[str, int] | None] = ContextVar("h064_channel_route", default=None)
#: What a ``/retry`` on a channel says beside the reply it runs, before the state it leaves.
retry_lead: ContextVar[str | None] = ContextVar("h064_retry_lead", default=None)


class ChangeRefused(ValueError):
    """The command cannot be done; the message is the whole answer and nothing changed.
    *outcome* tells a ``/compress`` with nothing to do and one that was cut short from one
    that is refused (H412)."""

    def __init__(self, message: str, outcome: str = "refused") -> None:
        super().__init__(message)
        self.outcome = outcome

    @property
    def reply(self) -> str:
        return str(self)


@dataclass(frozen=True)
class SessionChange:
    kind: str            # new | reset | topic | undo | retry | branch | open | compress | revise
    count: int = 0       # /undo N, /branch --through N, /compress --keep N
    text: str = ""       # a title, or what /open names; for revise the new words
    exchange: str = ""   # revise (H194): the mark of the question, which only a page can name


@dataclass
class Prepared:
    """What the next session holds and what the owner is told about it."""

    turns: list[dict] = field(default_factory=list)
    lead: str = ""
    #: Taken from a source, however little of it is kept: it stays in the source's project.
    #: ``/new`` and ``/topic new`` are not a copy of anything.
    copied: bool = True
    echo: str = ""
    retry: str | None = None
    title: str = ""
    branch_from: dict | None = None
    #: A branch keeps every message as it is stored, those the chat no longer loads included;
    #: ``complete`` is whether none of them is known to be lost (H195).
    exact: bool = False
    complete: bool = True
    #: The conversation goes on in the new session, so its loop and plan mode go with it.
    #: A branch leaves the original in use: it takes a copy of plan mode and of the model
    #: choices, and no loop.
    continues: bool = True
    #: H390: how the summary that ``/compress`` puts first was made.
    lineage: dict | None = None


@dataclass(frozen=True)
class RetryTurn:
    """A web or CLI ``/retry`` that switched sessions: *text* is still to be run there."""

    session_id: str
    text: str
    lead: str


# ── reading the command ──────────────────────────────────────────────────────


def _words(text: str) -> tuple[str, str] | None:
    from .commands import _COMMAND_RE, normalise_args

    match = _COMMAND_RE.fullmatch(text.strip()) if isinstance(text, str) else None
    return (match.group(1).lower(), normalise_args((match.group(2) or "").strip())) if match else None


def _title(raw: str) -> str:
    from .session_titles import human_title

    if not raw:
        return ""
    title = human_title(raw)
    if not title:
        raise ChangeRefused(say(f"A title must be one line of 1 to 100 characters. {_UNCHANGED}",
            f"Un titlu are un singur rând, cu 1 până la 100 de caractere. {known(_UNCHANGED)}"))
    return title


def _number(raw: str, high: int, usage: str) -> int:
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 4 and 1 <= int(raw) <= high):
        raise ChangeRefused(say(f"Use {usage}, with a number from 1 to {high}. {_UNCHANGED}",
            f"Folosește {usage}, cu un număr de la 1 la {high}. {known(_UNCHANGED)}"))
    return int(raw)


def compress_options(args: str) -> tuple[bool, int]:
    """``(preview, exchanges kept word for word)`` from what follows ``/compress``."""
    usage = "/compress [--preview] [--keep N]"
    preview, keep, words = False, DEFAULT_KEEP, args.replace("=", " ").split()
    while words:
        word = words.pop(0).lower()
        if word == "--preview":
            preview = True
        elif word == "--keep" and words:
            keep = _number(words.pop(0), MAX_KEEP, usage)
        else:
            raise ChangeRefused(f"Use {usage}. {known(_UNCHANGED)}")
    return preview, keep


def parse(text: str) -> SessionChange | None:
    """The session change *text* asks for, or None when it asks for none (another command,
    a message, ``/topic`` and ``/compress --preview``, which only read). Reading a command
    grants no authority: the door still judges who sent it."""
    parsed = _words(text)
    if parsed is None:
        return None
    name, args = parsed
    if name in {"new", "reset"}:
        return SessionChange(name, text=_title(args))
    if name == "topic":
        first, _, rest = args.partition(" ")
        if not args:
            return None
        if first.lower() != "new":
            raise ChangeRefused(say(f"Use /topic to see this topic's conversation or /topic new [title]. {_UNCHANGED}",
                "Folosește /topic ca să vezi conversația acestui subiect sau /topic new [titlu]. "
                f"{known(_UNCHANGED)}"))
        return SessionChange("topic", text=_title(rest.strip()))
    if name == "undo":
        return SessionChange("undo", _number(args, MAX_UNDO, "/undo [N]") if args else 1)
    if name == "retry":
        if args:
            raise ChangeRefused(say(f"/retry takes no arguments; it sends your last message again. {_UNCHANGED}",
                f"/retry nu primește argumente; trimite din nou ultimul tău mesaj. {known(_UNCHANGED)}"))
        return SessionChange("retry")
    if name == "branch":
        through = re.match(r"--through(?:=|\s+)(\S+)\s*(.*)\Z", args, re.DOTALL)
        if through is None and args.startswith("--"):
            raise ChangeRefused(say(f"Use /branch [--through N] [title]. {_UNCHANGED}",
                f"Folosește /branch [--through N] [titlu]. {known(_UNCHANGED)}"))
        count, title = ((_number(through.group(1), 9_999, "/branch --through N"), through.group(2))
                        if through else (0, args))
        return SessionChange("branch", count, _title(title))
    if name == "open":
        if not args:
            raise ChangeRefused(say(f"Use /open <title or ID>; /sessions lists recent conversations. {_UNCHANGED}",
                f"Folosește /open <titlu sau ID>; /sessions arată conversațiile recente. {known(_UNCHANGED)}"))
        return SessionChange("open", text=args)
    if name == "compress":
        preview, keep = compress_options(args)
        return None if preview else SessionChange("compress", keep)
    return None


def asks_first(change: SessionChange | None) -> str:
    """The question before *change* (an ``/undo``; anything else starts anew), where the owner wants one."""
    if change is None or change.kind != "undo":
        return "Start a new conversation? Your existing conversation stays saved."
    return f"Undo the last {change.count} exchanges?" if change.count > 1 else "Undo the last exchange?"


def is_retry(text: str) -> bool:
    parsed = _words(text)
    return parsed is not None and parsed[0] == "retry"


# ── what counts as an exchange ───────────────────────────────────────────────


def _is_command(orch, turns: list[dict], at: int) -> bool:
    """Whether the user row *at* was a hub command, not something said to the assistant.

    The hub signs its own answers (``agent_id="commands"``), so a ``/plan`` or a skill the
    model answered is an exchange. A row with no answer yet, such as the command that is
    running now, is judged by its name."""
    content = str(turns[at].get("content") or "")
    if not content.lstrip().startswith("/"):
        return False
    if at + 1 < len(turns) and turns[at + 1].get("role") == "assistant":
        return turns[at + 1].get("agent_id") == "commands"
    registry = getattr(orch, "commands", None)
    parsed = registry.parse(content) if registry is not None else None
    return bool(parsed) and parsed[0] not in _MODEL_COMMANDS and registry.get(parsed[0]) is not None


def exchanges(orch, turns: list[dict]) -> list[int]:
    """Where each exchange begins: the user rows, without the hub commands between them.
    Every count and every cut uses this, so ``/status`` never takes the place of a message."""
    return [at for at, turn in enumerate(turns) if turn.get("role") == "user" and not _is_command(orch, turns, at)]


def messages(orch, turns: list[dict]) -> int:
    """How many rows of *turns* belong to the conversation: not a command, its answer or a
    notice the hub wrote (a paused loop), which it signs as it signs its answers."""
    said, held = set(exchanges(orch, turns)), 0
    for at, turn in enumerate(turns):
        if turn.get("role") == "user":
            held += at in said
        else:
            held += turn.get("agent_id") != "commands" or at - 1 in said
    return held


# ── saying where the conversation is ─────────────────────────────────────────


async def state_line(orch, sid: str | None) -> str:
    """One line on a session: its id, its name and how much is in it. Never raises: the
    change it reports on has already happened."""
    if not sid:
        return say("Session: none.",
            "Conversație: niciuna.")
    parts = [say(f"Session: {sid}.", f"Conversație: {sid}.")]
    try:
        named = getattr(getattr(orch, "checkpoints", None), "session_title", None)
        title = (await asyncio.to_thread(named, sid))["title"] if callable(named) else ""
        parts.append(say(f"Title: {title}.", f"Titlu: {title}.") if title else say("No title yet.",
            "Încă fără titlu."))
        turns = await orch.memory.get_history(sid)
        held = messages(orch, turns)
        parts.append(f"{_count(len(exchanges(orch, turns)), 'exchange')}, {_count(held, 'message')}."
                     if held else say("No messages yet.",
                         "Încă fără mesaje."))
    except Exception:
        logger.debug("a session's state could not be read", exc_info=True)
        parts.append(say("Its details could not be read.",
            "Detaliile ei nu au putut fi citite."))
    return " ".join(parts)


async def note_retry(orch, sid: str | None, lead: str) -> None:
    """Say beside a retried turn's reply what was sent and where that leaves the
    conversation. Called when the turn is over, so the new answer is counted."""
    from .turn_notices import record_turn_notice

    record_turn_notice("session.retry", f"{lead} {await state_line(orch, sid)}")


async def report(orch, sid: str, prepared: Prepared) -> str:
    """The answer to a finished change: what was done, the state, and any prompt taken back."""
    if prepared.lineage is not None:
        turn_status.say(COMPACTION, turn_status.DONE, _headline(prepared.lead),
                        outcome="fallback" if prepared.lineage.get("fallback") else "compacted")
    text = f"{prepared.lead} {await state_line(orch, sid)}"
    return say(f"{text}\nRemoved prompt, to edit and send again:\n{prepared.echo}",
        f"{text}\nMesajul scos, ca să-l modifici și să-l trimiți din nou:\n{prepared.echo}") if prepared.echo else text


def _echo(content: str, notes: str = "") -> str:
    from .context_refs import MARKER

    words = str(content or "").removeprefix(notes).split(MARKER, 1)[0].strip()
    return words if len(words) <= MAX_ECHO_CHARS else words[:MAX_ECHO_CHARS].rstrip() + "…"


# ── deciding what the next session holds ─────────────────────────────────────


def imported(orch, sid: str) -> bool:
    """Whether *sid* carries another tool's history. A plain copy would drop the mark that
    keeps such text fenced, so those go through the reviewed desktop copy. Unknown is yes."""
    if sid in (getattr(getattr(getattr(orch, "memory", None), "conversation", None), "foreign_origins", None) or {}):
        return True
    checkpoints = getattr(orch, "checkpoints", None)
    if checkpoints is None:
        return False
    from .foreign_history import ForeignHistoryRefused, status

    try:
        return status(checkpoints, sid).tainted
    except ForeignHistoryRefused:
        return True


def outside_words(orch, sid: str) -> bool:
    """Whether someone other than the owner at their own hub may have written into *sid*
    (a channel, a group, an import). Unknown is yes."""
    from .learning.memory_proposals import TRUST_UNCLEAN

    try:
        reason = _left_clean_list(orch, sid)
        return reason in _OUTSIDE or (reason is None and orch.session_trust(sid) == TRUST_UNCLEAN)
    except Exception:
        logger.warning("a conversation's origin could not be read; treated as outside text", exc_info=True)
        return True


def _left_clean_list(orch, sid: str) -> str | None:
    store = getattr(orch, "memory_proposals", None)
    return store.revoked_reason(sid) if store is not None else None


def reopens(orch, sid: str, *, generation: bool, opened: bool) -> bool:
    """Whether a private chat may switch to *sid*: one of its own (*generation*), one it
    has *opened* before, or any other of the owner's.

    The chat's own words mark a conversation as ``inbound``, so that reason alone is no
    news in the first two. Anyone else's words are, whenever they came: they are recorded
    apart (``own_messages``), because the trust ledger may keep the earlier reason."""
    if own_messages.others(getattr(orch, "checkpoints", None), sid) or imported(orch, sid):
        return False
    if generation:
        return True
    return _left_clean_list(orch, sid) not in _OUTSIDE - {"inbound"} if opened else not outside_words(orch, sid)


def _sent_since(turns: list[dict], cut: int) -> list[dict]:
    """What Nerva sent on its own (a reminder, a job's result) since *cut*: it answers no message, so
    it belongs to none of the exchanges that are taken back (H062). A conversation whose answers say
    nothing about who gave them is an old one: there the first reply to a message is its answer."""
    def answers(turn: dict) -> bool:
        return bool(turn.get("agent_id") or turn.get("exchange"))

    said = [turn for turn in turns if turn.get("role") == "assistant"]
    old = not any(answers(turn) for turn in said)
    sent, open_question = [], False
    for turn in turns[cut:]:
        if turn.get("role") == "user":
            open_question = True
        elif turn.get("role") == "assistant" and not answers(turn):
            if old and open_question:
                open_question = False
            else:
                sent.append(turn)
    return sent


def undone(turns: list[dict], users: list[int], change: SessionChange, notes: str = "") -> Prepared:
    """The conversation without its last N exchanges, and the first prompt taken back
    (as it was typed: without the session *notes* the web puts in front of a message)."""
    if not users:
        raise ChangeRefused(say("There is no conversation to undo; nothing changed.",
            "Nu este nicio conversație de anulat; nu s-a schimbat nimic."))
    count = min(change.count or 1, len(users))
    cut = users[-count]
    what = say("the last exchange",
        "ultimul schimb de mesaje") if count == 1 else say(f"the last {count} exchanges",
        f"ultimele {count} schimburi de mesaje")
    sent = _sent_since(turns, cut)
    return Prepared([*turns[:cut], *sent], say(f"Removed {what}. Earlier conversation is preserved.",
        f"Am scos {what}. Conversația de dinainte este păstrată.")
                    + (say(" What Nerva sent on its own since then stays.",
                        " Ce a trimis Nerva de la sine de atunci rămâne.") if sent else ""),
                    echo=_echo(turns[cut]["content"], notes))


def _prepare_retry(orch, source: str, turns: list[dict], users: list[int]) -> Prepared:
    from .context_refs import MARKER, has_references

    if not users:
        raise ChangeRefused(say(f"There is no message here to send again. {_UNCHANGED}",
            f"Nu este aici niciun mesaj de trimis din nou. {known(_UNCHANGED)}"))
    cut = users[-1]
    exchange = turns[cut:next((i for i in range(cut + 1, len(turns)) if turns[i].get("role") == "user"), len(turns))]
    text = str(turns[cut]["content"])
    if not own_messages.holds(getattr(orch, "checkpoints", None), source, text):
        # A guest, a group member or an import may have written it: never run as the owner's.
        raise ChangeRefused(say("The last message here is not one you sent from your own account to this conversation. "
                            f"Send it again yourself. {_UNCHANGED}",
            "Ultimul mesaj de aici nu este unul trimis de tine, din contul tău, în conversația aceasta. "
            f"Trimite-l tu din nou. {known(_UNCHANGED)}"))
    # The stored row holds the words, not the picture, file or reviewed source beside them:
    # sent again alone they would ask a different question.
    if (any(turn.get("media") for turn in exchange) or MARKER in text or has_references(text)
            or _MACHINE_READ in text
            or any(turns[cut].get(name) for name in ("history_source", "board_sources", "workshop_source"))):
        raise ChangeRefused(say("Your last message came with an image, a file, a page or a saved source that is not "
                            f"kept with it. Send it again with the attachment. {_UNCHANGED}",
            "Ultimul tău mesaj a venit cu o imagine, un fișier, o pagină sau o sursă salvată care nu se "
            f"păstrează cu el. Trimite-l din nou cu atașamentul. {known(_UNCHANGED)}"))
    return Prepared([*turns[:cut], *_sent_since(turns, cut)],
                    say("Sent your last message again; the earlier reply stays in the previous session.",
                        "Am trimis din nou ultimul tău mesaj; răspunsul de dinainte rămâne în conversația anterioară."), retry=text)


def _prepare_branch(orch, source: str, turns: list[dict], users: list[int], change: SessionChange) -> Prepared:
    if not messages(orch, turns):
        raise ChangeRefused(say(f"There is nothing in this conversation to copy yet. {_UNCHANGED}",
            f"Nu este încă nimic de copiat în conversația aceasta. {known(_UNCHANGED)}"))
    count = change.count or len(users)
    if count > len(users):
        raise ChangeRefused(say(f"This conversation has {_count(len(users), 'exchange')}, not {count}. {_UNCHANGED}",
            f"Conversația aceasta are {_count(len(users), 'exchange')}, nu {count}. {known(_UNCHANGED)}"))
    kept = turns[:users[count]] if change.count and count < len(users) else turns
    what = say("this conversation",
        "conversația aceasta") if len(kept) == len(turns) else say(f"the first {count} of {len(users)} exchanges",
        f"primele {count} din {len(users)} schimburi de mesaje")
    return Prepared(kept, say(f"Copied {what} into a new one and switched to it. The original ({source}) is unchanged.",
        f"Am copiat {what} într-una nouă și am trecut la ea. Originalul ({source}) este neschimbat."),
                    title=change.text, continues=False, exact=True,
                    branch_from={"session_id": source, "source": "native", "through_turn": len(kept) - 1})


def _split_for_compress(users: list[int], keep: int) -> int:
    """Index of the first turn kept word for word; 0 when nothing is old enough."""
    return users[-keep] if len(users) > keep else 0


async def _prepare_compress(orch, source: str, turns: list[dict], users: list[int],
                            change: SessionChange) -> Prepared:
    """The conversation with a summary in place of its older messages. Every end of it is
    named in the first words of the answer: compressed, compressed with a fallback, nothing to
    do, aborted, refused."""
    from .compaction_lineage import FALLBACKS
    from .context_compressor import ContextCompressor, lineage_row

    cut = _split_for_compress(users, change.count)
    if not cut:
        raise ChangeRefused(say(f"Nothing to compress: this conversation has {_count(len(users), 'exchange')} and the "
                            f"last {change.count} are kept word for word. {_UNCHANGED}",
            f"Nimic de comprimat: conversația aceasta are {_count(len(users), 'exchange')}, iar ultimele "
            f"{change.count} se păstrează cuvânt cu cuvânt. {known(_UNCHANGED)}"), "no_op")
    older, kept = _count(messages(orch, turns[:cut]), "message"), _count(change.count, "exchange")
    turn_status.say(COMPACTION, "started", say(f"Compressing this conversation: a summary replaces the older {older}, "
                                           f"the last {kept} stay word for word",
        f"Se comprimă conversația: un rezumat ia locul mesajelor vechi ({older}), iar ultimele ({kept}) "
        "rămân cuvânt cu cuvânt"))
    build = getattr(orch, "_compression_summarizer", None)

    # Strictly local or nothing: the summariser reads the raw conversation, and with no
    # local model the compressor falls back to its own digest.
    make = build() if callable(build) else None
    from .orchestrator import _checkpoint_comes_first, _precompress_checkpoint

    checkpoint = _precompress_checkpoint(orch, source) if _checkpoint_comes_first(orch) else None    # H427
    compressor = ContextCompressor(
        summarizer=make, max_tokens=0,
        keep_recent=len(turns) - cut, structured=make is not None, untrusted_history=True,
        checkpoint=checkpoint,
    )
    result = await compressor.compress(turns)
    if result.get("checkpoint_aborted"):
        why = str(result["checkpoint_aborted"]).split(": ", 1)[-1].rstrip(".")
        raise ChangeRefused(say("Compression aborted: the older messages have to be kept before they are summarised, "
                            f"and that did not work: {why}. {_UNCHANGED}",
            "Comprimare abandonată: mesajele vechi trebuie păstrate înainte de a fi rezumate, iar asta nu a "
            f"mers: {why}. {known(_UNCHANGED)}"), "aborted")
    if not result["compressed"]:
        what = (say("the summary model gave no summary, and a fixed digest",
                    "modelul de rezumat nu a dat niciun rezumat, iar un extras fix") if result.get("summary_failed")
                else say("a summary", "un rezumat"))
        raise ChangeRefused(say(f"Compression refused: {what} would be no shorter than the messages it replaces. "
                            f"{_UNCHANGED}",
            f"Comprimare refuzată: {what} nu ar fi mai scurt decât mesajele pe care le înlocuiește. "
            f"{known(_UNCHANGED)}"))
    # H390: the compressor says who wrote the text. An answer that held nothing usable is no summary.
    answered = result.get("summary_method") == "model"
    tier = str(getattr(make, "tier", "") or "")
    model = say("the cloud model you chose for summaries",
        "modelul din cloud ales de tine pentru rezumate") if tier == "cloud-auxiliary" else say("the local model",
        "modelul local")
    text = result["summary"]
    if not text.startswith("[summary of earlier conversation]"):
        text = "[summary of earlier conversation]\n" + text
    summary = {"role": "assistant", "content": text, "agent_id": "summary"}
    before = str(turns[0].get("content") or "") if turns[0].get("agent_id") == "summary" else ""
    lineage = lineage_row(
        session_id=source, summary=text, evicted=messages(orch, turns[:cut]), images_dropped=0, tier="summarize",
        prior_summary=before,
        method="model" if answered else "digest", written_by=tier if answered else "",
        fallback="" if answered else str(result.get("summary_fallback") or "no_model"))
    before_tokens = sum(compressor.estimate_tokens(str(turn.get("content") or "")) for turn in turns)
    size = f", about {before_tokens:,} → {int(result['tokens']):,} tokens"
    if answered:
        lead = say(f"Compressed{size}: summarised the older {older} with {model}",
            f"Comprimată{size}: am rezumat mesajele vechi ({older}) cu {model}")
    else:
        why = known(FALLBACKS.get(lineage["fallback"], FALLBACKS["no_model"]))
        lead = say(f"Compressed with a fallback{size}. {why}, "
                   f"so a fixed digest stands for the older {older}. Details can be missing from it. Nerva",
                   f"Comprimată cu o rezervă{size}. {why}, așa că un extras fix ține locul mesajelor vechi ({older}). "
                   "Pot lipsi detalii din el. Nerva")
    turn_status.say(COMPACTION, "saving", say("Saving the shorter conversation; the full one stays saved",
        "Se salvează conversația mai scurtă; cea întreagă rămâne salvată"))
    return Prepared([summary, *turns[cut:]],
                    say(f"{lead}{' and' if answered else ''} kept the last {kept} word for word. "
                        "The full conversation is still saved.",
                        f"{lead}{' și' if answered else ''} a păstrat cuvânt cu cuvânt ultimele ({kept}). "
                        "Conversația întreagă este tot salvată."),
                    lineage=lineage)


async def compress_preview(orch, sid: str, keep: int) -> str:
    """What ``/compress --keep N`` would do to *sid* now."""
    turns = await orch.memory.get_history(sid)
    users = exchanges(orch, turns)
    cut = _split_for_compress(users, keep)
    if not cut:
        return say(f"/compress --keep {keep} has nothing to summarise yet; {_count(len(users), 'exchange')} here.",
            f"/compress --keep {keep} nu are încă ce rezuma; aici sunt {_count(len(users), 'exchange')}.")
    size = sum(len(str(turn.get("content") or "")) for turn in turns[:cut]) // 4
    return (say(f"/compress --keep {keep} would summarise the older {_count(messages(orch, turns[:cut]), 'message')} "
            f"(about {size:,} tokens) in a new session and keep the last {_count(keep, 'exchange')} word for word.",
        f"/compress --keep {keep} ar rezuma mesajele vechi "
        f"({_count(messages(orch, turns[:cut]), 'message')}, cam {size:,} de jetoane) într-o conversație "
        f"nouă și ar păstra ultimele ({_count(keep, 'exchange')}) cuvânt cu cuvânt."))


async def prepare(orch, source: str, change: SessionChange) -> Prepared:
    """What the session after *change* holds; ChangeRefused when it cannot be done."""
    try:
        return await _prepare(orch, source, change)
    except ChangeRefused as exc:
        if change.kind == "compress":
            turn_status.say(COMPACTION, turn_status.DONE, _headline(exc.reply), outcome=exc.outcome)
        raise


def refusal(change: SessionChange, why: str) -> str:
    """*why* a conversation cannot be changed; for ``/compress`` with the first words that say so."""
    return say(f"Compression refused: {why[0].lower()}{why[1:]}",
        f"Comprimare refuzată: {why[0].lower()}{why[1:]}") if change.kind == "compress" else why


def not_done(change: SessionChange, otherwise: str) -> str:
    """The answer when *change* could not be saved and the chat stays where it was: *otherwise*,
    unless it was a ``/compress``, which names its end like any other of its ends."""
    if change.kind != "compress":
        return otherwise
    reply = say(f"Compression aborted: the shorter conversation could not be made or saved. {_UNCHANGED}",
        "Comprimare abandonată: conversația mai scurtă nu a putut fi făcută sau salvată. "
        f"{known(_UNCHANGED)}")
    turn_status.say(COMPACTION, turn_status.DONE, _headline(reply), outcome="aborted")
    return reply


def _headline(reply: str) -> str:
    """The first sentence of a ``/compress`` answer, for its last status line."""
    return reply.split(". ", 1)[0].rstrip(".")


async def _prepare(orch, source: str, change: SessionChange) -> Prepared:
    if change.kind in {"new", "reset", "topic"}:
        return Prepared(lead=say("Started a new conversation. Your previous conversation is still saved.",
            "Am început o conversație nouă. Cea de dinainte este tot salvată."),
                        title=change.text, copied=False)
    if await asyncio.to_thread(imported, orch, source):
        raise ChangeRefused(refusal(change, say("This conversation holds history imported from another tool. "
                                            f"Review and copy it from Sessions on the desktop. {_UNCHANGED}",
            "Conversația aceasta conține istoric importat din alt program. Revizuiește-o și copiaz-o din "
            f"pagina Conversații. {known(_UNCHANGED)}")))
    reader = orch.memory.get_history
    turns = await (reader(source, include_board_sources=True) if change.kind in {"retry", "branch", "revise"}
                   else reader(source))
    if change.kind in {"branch", "revise"}:
        from .session_transcript import read_whole

        instance = getattr(orch.memory.conversation, "instances", {}).get(source)
        turns, _first, complete = await asyncio.to_thread(read_whole, orch, source, instance, turns)
        if change.kind == "revise":
            from .session_revision import prepare as prepare_revision

            return prepare_revision(orch, source, turns, exchanges(orch, turns), change, complete=complete)
        prepared = _prepare_branch(orch, source, turns, exchanges(orch, turns), change)
        prepared.complete = complete
        if not complete:
            prepared.lead += say(" Some of its oldest messages were already missing there.",
                " Câteva dintre cele mai vechi mesaje ale ei lipseau deja.")
        return prepared
    users = exchanges(orch, turns)
    if change.kind == "undo":
        notes = getattr(orch, "notes", None)
        prepared = undone(turns, users, change, notes.context_for(source) if notes is not None else "")
    elif change.kind == "retry":
        prepared = _prepare_retry(orch, source, turns, users)
    else:
        prepared = await _prepare_compress(orch, source, turns, users, change)
    earlier = await asyncio.to_thread(_not_loaded, orch, source, turns)
    if earlier:
        prepared.lead += (say(f" The {_count(earlier, 'oldest message')} of this long conversation "
                          f"{'is' if earlier == 1 else 'are'} not in the new session; the original ({source}) keeps "
                          f"{'it' if earlier == 1 else 'them'}.",
            f" În conversația nouă nu intră {_count(earlier, 'oldest message')} de la începutul acestei "
            f"conversații lungi; originalul ({source}) le păstrează."))
    return prepared


def _not_loaded(orch, source: str, turns: list[dict]) -> int:
    """H640 — how many messages of *source* come before those a session change works on."""
    from .memory import earlier_turns, persistence

    instance = getattr(orch.memory.conversation, "instances", {}).get(source)
    earlier_turns.settle_one(getattr(orch, "checkpoints", None), source, instance)
    _turns, first, _complete = earlier_turns.joined(
        persistence.memory_dir(), {"session_id": source, "instance_id": instance, "turns": turns})
    return first


async def fill(orch, source: str, target: str, prepared: Prepared) -> None:
    """Write *prepared* into the new, empty session *target* and give it its name."""
    from .session_copy import carry_identity, copy_exactly, copy_turns

    if prepared.copied and not (prepared.exact and await copy_exactly(
            orch, source, target, prepared.turns, complete=prepared.complete)):
        await copy_turns(orch, source, target, prepared.turns)
    checkpoints = getattr(orch, "checkpoints", None)
    if prepared.title:
        prepared.lead += await asyncio.to_thread(_name, checkpoints, target, prepared.title)
    if prepared.copied:
        await asyncio.to_thread(carry_identity, checkpoints, source, target, branch_from=prepared.branch_from,
                                emptied=not messages(orch, prepared.turns))
    if prepared.lineage is not None:
        from .compaction_lineage import record_command

        first = next(iter(await orch.memory.get_history(target)), {})
        prepared.lead += await record_command(orch, target, prepared.lineage, str(first.get("content") or ""))


async def discard(orch, sid: str) -> None:
    """Remove a copy that was never switched to, so its id is free for the next try. Only
    ever called on a session this change created itself."""
    from .memory.persistence import delete_memory

    try:
        await orch.memory.conversation.clear(sid)
        await asyncio.to_thread(delete_memory, sid)
        await asyncio.to_thread(orch.checkpoints.delete_session_rows, sid)
    except Exception:
        logger.warning("an unused conversation copy could not be removed", exc_info=True)


def _name(checkpoints, sid: str, title: str) -> str:
    """Name a new session; "" when done, else the sentence that says it was not."""
    from .session_titles import TitleRefused

    try:
        if checkpoints is not None and checkpoints.rename_session(sid, title):
            return ""
        why = say("the session store is unavailable",
            "conversațiile salvate nu sunt disponibile")
    except TitleRefused as exc:
        why = (say("another conversation already goes by that name",
            "altă conversație are deja numele acesta") if exc.reason == "title_taken"
               else say("that name is reserved",
                   "numele acesta este rezervat"))
    return say(f" The title was not set: {why}.",
        f" Titlul nu a fost pus: {why}.")


def follow(source: str, target: str, prepared: Prepared, *, channel: str | None = None) -> None:
    """Take the conversation's loop, plan mode and model choices along to its new session."""
    if prepared.continues:
        from .session_loops import migrate_session

        migrate_session(source, target, **({"channel": channel} if channel else {}))
        return
    from .kernel import plan_mode

    # The original stays in plan mode; a copy of it must not be a way out.
    store = plan_mode.default_store()
    if store.is_active(source):
        store.enter(target, owner=True, by="branch")
    from .session_runtime import carry_choices

    # H076: the copy answers with the same model; a choice for one message stays behind.
    carry_choices(source, target, keep=True, once=False)


def open_refusal(exc) -> str:
    """The answer for a ``/open`` that named no one conversation."""
    if exc.reason == "ambiguous_selector":
        rows = "\n".join(f"{row['id']}  {row['title']}".rstrip() for row in exc.candidates)
        return say(f"More than one conversation matches; use an ID. {_UNCHANGED}\n{rows}",
            f"Se potrivesc mai multe conversații; folosește un ID. {known(_UNCHANGED)}\n{rows}")
    if exc.reason == "session_not_found":
        return say(f"No saved conversation matches that; /sessions lists recent ones. {_UNCHANGED}",
            "Nu se potrivește nicio conversație salvată; /sessions le arată pe cele recente. "
            f"{known(_UNCHANGED)}")
    if exc.reason == "store_unavailable":
        return say(f"The session store is unavailable. {_UNCHANGED}",
            f"Conversațiile salvate nu sunt disponibile. {known(_UNCHANGED)}")
    return say(f"That is not a conversation title or ID. {_UNCHANGED}",
        f"Acela nu este un titlu sau un ID de conversație. {known(_UNCHANGED)}")


async def find(orch, selector: str) -> tuple[str, str | None]:
    """``(session, instance)`` of the one conversation *selector* names."""
    from .acp import sessions as acp_sessions
    from .session_selectors import SessionSelectionError, resolve_with_instance

    try:
        sid, instance = await asyncio.to_thread(resolve_with_instance, getattr(orch, "checkpoints", None), selector)
    except SessionSelectionError as exc:
        raise ChangeRefused(open_refusal(exc)) from exc
    if acp_sessions.is_editor_conversation(sid):
        raise ChangeRefused(say(f"That conversation belongs to an editor; open it there. {_UNCHANGED}",
            f"Conversația aceea este a unui editor; deschide-o acolo. {known(_UNCHANGED)}"))
    return sid, instance


async def load(orch, sid: str, instance: str | None) -> None:
    """Bring a saved conversation's messages into memory, or refuse without switching."""
    from .foreign_history import ForeignHistoryRefused
    from .memory.manager import RewindRefused
    from .session_continuation import ContinuationRefused, current_instance

    try:
        loaded = await orch.memory.resume_session(sid)
    except (ContinuationRefused, ForeignHistoryRefused, RewindRefused) as exc:
        raise ChangeRefused(say(f"That conversation's messages could not be read. {_UNCHANGED}",
            f"Mesajele acelei conversații nu au putut fi citite. {known(_UNCHANGED)}")) from exc
    if not loaded or current_instance(orch.checkpoints, sid) != instance:
        raise ChangeRefused(say(f"That conversation's messages could not be read. {_UNCHANGED}",
            f"Mesajele acelei conversații nu au putut fi citite. {known(_UNCHANGED)}"))


# ── the commands that only read ──────────────────────────────────────────────


async def topic_command(ctx) -> str:
    """``/topic``: which conversation this chat or topic is on, and the ones before it."""
    orch, sid = ctx.orch, getattr(ctx.orch, "session_id", None)
    route = channel_route.get()
    if route is None:
        return (say("This conversation keeps its own history. /topic new [title] starts another.\n",
            "Conversația aceasta își ține istoricul ei. /topic new [titlu] începe alta.\n")
                + await state_line(orch, sid))
    from .channels.session_reset import generation_key

    base, generation = route
    lines = [say("This topic keeps its own conversation, apart from every other topic and chat. "
             "/topic new [title] starts another here.",
        "Subiectul acesta își ține conversația lui, separat de orice alt subiect și de orice altă "
        "conversație. /topic new [titlu] începe alta aici."), await state_line(orch, sid)]
    checkpoints = getattr(orch, "checkpoints", None)
    earlier = []
    for number in range(generation, max(-1, generation - 6), -1):
        key = generation_key(base, number)
        if key != sid and checkpoints is not None and checkpoints.session_row(key) is not None:
            earlier.append(f"{key}  {checkpoints.session_title(key)['title']}".rstrip())
    if earlier:
        lines += [say("Earlier here (/open <title or ID> goes back):",
            "Mai devreme aici (/open <titlu sau ID> se întoarce la una):"), *earlier]
    return "\n".join(lines)


#: One and more of what these answers count, in Romanian.
_COUNTED = {"exchange": ("schimb de mesaje", "schimburi de mesaje"), "message": ("mesaj", "mesaje"),
            "oldest message": ("cel mai vechi mesaj", "cele mai vechi mesaje"), "model call": ("apel la model", "apeluri la model"),
            "call": ("apel", "apeluri"), "day": ("zi", "zile"), "conversation": ("conversație", "conversații")}


def _count(value: int, word: str) -> str:
    one, more = _COUNTED[word]
    of = "de " if value and (value % 100 == 0 or value % 100 > 19) else ""      # 25 de mesaje
    return say(f"{value:,} {word}{'' if value == 1 else 's'}",
               f"{value:,}".replace(",", ".") + f" {one if value == 1 else of + more}")


def session_usage_line(sid: str | None) -> str:
    """What this conversation used so far, as the hub's own ledger has it."""
    from . import cost_tracker

    row = cost_tracker.session_usage(sid) if sid else None
    if row is None:
        return say("This conversation: no model use recorded yet.",
            "Conversația aceasta: încă nu s-a folosit niciun model.")
    asked = row.get("requests", row["calls"])        # H236: an answer that used tools asked its model several times
    purposes = ", ".join(f"{name} {slot.get('requests', slot['calls'])}" for name, slot in sorted(row["purposes"].items()))
    cut, unpriced = row.get("unmeasured_calls") or 0, row.get("unpriced_calls") or 0
    more = ((say(f" {_count(cut, 'call')} more {'was' if cut == 1 else 'were'} stopped or failed, so nobody counted "
                 f"{'its' if cut == 1 else 'their'} tokens.",
                 f" În plus, {_count(cut, 'call')} fără cifre, pentru că {'a fost oprit sau a eșuat' if cut == 1 else 'au fost oprite sau au eșuat'}.")
             if cut else "")
            + (say(f" The price of {_count(unpriced, 'call')} is not known and is not in the sum.",
                   f" Prețul pentru {_count(unpriced, 'call')} nu este cunoscut și nu intră în sumă.") if unpriced else ""))
    return (say(f"This conversation: {_count(asked, 'model call')}, {row['input_tokens']:,} tokens in, "
            f"{row['output_tokens']:,} out, about ${row['cost_usd']:.4f}",
        f"Conversația aceasta: {_count(asked, 'model call')}, {row['input_tokens']:,} jetoane "
        f"trimise, {row['output_tokens']:,} primite, aproximativ ${row['cost_usd']:.4f}") + (f" ({purposes})." if purposes else ".") + more)


def _insights(orch, days: int) -> list[str]:
    from datetime import UTC, datetime, timedelta

    from . import cost_tracker

    now = datetime.now(UTC)
    since = now - timedelta(days=days)
    sessions = messages = 0
    longest: tuple[int, str, str] | None = None
    for row in orch.checkpoints.get_sessions(limit=5_000):
        try:
            when = datetime.fromisoformat(row.get("ended_at") or row.get("started_at") or "")
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None or when < since:
            continue
        count = int(row.get("turn_count") or 0)
        sessions, messages = sessions + 1, messages + count
        if longest is None or count > longest[0]:
            longest = (count, row["id"], orch.checkpoints.session_title(row["id"])["title"])
    models: dict[str, int] = {}
    calls = tokens_in = tokens_out = unpriced = 0
    for back in range(days):
        for row in cost_tracker.daily_report((now - timedelta(days=back)).date().isoformat())["rows"]:
            calls, unpriced = calls + row["calls"], unpriced + row["unpriced_calls"]
            tokens_in, tokens_out = tokens_in + row["input_tokens"], tokens_out + row["output_tokens"]
            models[row["model"]] = models.get(row["model"], 0) + row["calls"]
    lines = [say(f"Last {_count(days, 'day')}: {_count(sessions, 'conversation')}, {_count(messages, 'message')}, "
             f"{_count(calls, 'model call')}, {tokens_in:,} tokens in, {tokens_out:,} out.",
        f"Ultimele {_count(days, 'day')}: {_count(sessions, 'conversation')}, "
        f"{_count(messages, 'message')}, {_count(calls, 'model call')}, {tokens_in:,} jetoane trimise, "
        f"{tokens_out:,} primite.")]
    if longest and longest[0]:
        name, held = longest[2] or longest[1], _count(longest[0], "message")
        lines.append(say(f"Longest: {name} with {held}.", f"Cea mai lungă: {name}, cu {held}."))
    if models:
        top = sorted(models.items(), key=lambda item: (-item[1], item[0]))[:3]
        lines.append(say("Most used: ",
            "Cele mai folosite: ") + ", ".join(f"{name} ({count})" for name, count in top) + ".")
    if unpriced:
        lines.append(say(f"{_count(unpriced, 'call')} ran on a model with no known price.",
            f"{_count(unpriced, 'call')} fără un preț cunoscut al modelului."))
    return lines


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_WEEKDAYS_RO = ("lunea", "marțea", "miercurea", "joia", "vinerea", "sâmbăta", "duminica")
#: What ``observability.monitoring`` keeps, by its names there.
_RECORDS_RO = {
    "cost_ledger": "registrul costurilor", "tool_outcomes": "cum s-au încheiat apelurile de unelte",
    "size_comparison": "estimările de jetoane față de numărătoarea furnizorilor",
    "run_history": "rulările agenților", "network_ledger": "conexiunile de rețea", "tool_trail": "evenimentele uneltelor",
    "traces": "urmele tururilor", "trace_history": "istoricul tururilor", "trace_export": "trimiterea urmelor la un colector", "computer_watch": "supravegherea memoriei și a discurilor", "hub_parts": "părțile hubului",
}


def _measured(found: dict) -> list[str]:
    """H417: the cost, the tools and the busiest time of a period, as short lines."""
    lines = []
    if found["usage"] is not None:
        lines.append(say(f"Estimated cost: ${found['usage']['cost_usd']:,.4f}.",
            f"Cost estimat: ${found['usage']['cost_usd']:,.4f}."))
    tools, activity = found["tools"], found["activity"]
    if tools is None:
        lines.append(say("The saved chats could not be read, so tools and activity are not shown.",
            "Conversațiile salvate nu au putut fi citite, așa că uneltele și activitatea nu se arată."))
    elif tools["calls"]:
        top = ", ".join(f"{row['tool']} ({row['calls']:,})" for row in tools["top"][:3])
        used = ("" if tools["complete"] else say("at least ", "cel puțin ")) + _count(tools["calls"], "call")
        lines.append(say(f"Tools: {used}, mostly {top}.", f"Unelte: {used}, mai ales {top}."))
    ended = found["tool_outcomes"]
    if ended is None:
        lines.append(say("How tool calls ended could not be read.",
            "Nu s-a putut citi cum s-au încheiat apelurile de unelte."))
    elif ended["calls"]:
        worst = [row for row in ended["by_tool"] if row["failed"]]
        worst.sort(key=lambda row: (-row["failed"], row["tool"]))
        of = say("of", "din")
        named = ", ".join(f"{row['tool']} ({row['failed']:,} {of} {row['calls']:,})" for row in worst[:3])
        lines.append(say("Tool calls that failed: ", "Apeluri de unelte eșuate: ")
                     + f"{ended['failed']:,} {of} {ended['calls']:,}" + (f": {named}." if named else "."))
    if activity is not None and sum(activity["by_hour"]):
        day = max(range(7), key=activity["by_weekday"].__getitem__)
        hour = max(range(24), key=activity["by_hour"].__getitem__)
        hours = (f"{hour:02}:00", f"{(hour + 1) % 24:02}:00", activity["timezone"])
        lines.append(say("Most messages came in on a {} and between {} and {} ({}).".format(_WEEKDAYS[day], *hours),
                         "Cele mai multe mesaje au venit {}, între {} și {} ({}).".format(_WEEKDAYS_RO[day], *hours)))
    bad = [row["name"] for row in found["monitoring"]["records"] if row["status"] == "degraded"]
    if bad:
        lines.append(say(f"The hub's own measuring needs a look: {', '.join(name.replace('_', ' ') for name in bad)} (`nerva monitoring status`).",
            f"Măsurarea proprie a hubului trebuie verificată: {', '.join(_RECORDS_RO.get(name, name.replace('_', ' ')) for name in bad)} "
            "(`nerva monitoring status`)."))
    return lines


async def insights_command(ctx) -> str:
    """``/insights``: totals from the hub's own records; no model reads anything."""
    raw = (ctx.args or "").strip()
    try:
        days = _number(raw, MAX_INSIGHT_DAYS, "/insights [days]") if raw else DEFAULT_INSIGHT_DAYS
        from .observability.usage_insights import insights

        lines = await asyncio.to_thread(_insights, ctx.orch, days)
        lines += _measured(await insights(ctx.orch, days))
    except ChangeRefused as exc:
        return exc.reply
    except Exception:
        logger.warning("insights unavailable", exc_info=True)
        return say("The hub's usage records could not be read.",
            "Înregistrările de folosire ale hub-ului nu au putut fi citite.")
    sid = getattr(ctx.orch, "session_id", None)
    return "\n".join([*lines, session_usage_line(sid), await state_line(ctx.orch, sid)])
