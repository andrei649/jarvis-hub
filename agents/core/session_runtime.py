"""H076 — the owner's runtime choices: which model answers, how hard it thinks, in which voice.

Hermes lets a chat pick its model, reasoning effort and personality for one message or for
the whole conversation, and a gateway channel carry its own model and system prompt. This
module is Nerva's version of that. It holds:

- :class:`RuntimeChoiceStore` — what ``/model``, ``/reasoning`` and ``/personality --once``
  recorded: for one conversation, for its next message only, or for the whole hub.
- ``llm.channel_overrides`` — an owner setting: per channel (or per chat, ``telegram:42``)
  a model, a reasoning effort, a personality, instructions and example messages, skills that
  hold for every message there and how much is shown beside an answer (H114:
  :mod:`.channels.profile` says what the last two do and shows what is in force).
- ``llm.agent_overrides`` (H260, :mod:`agent_overrides`) — one agent's own model and on/off
  switch, for every surface or for one; :func:`choice_for` weighs it for each agent.
- :class:`TurnRuntime` — what is in force for one turn. ``Orchestrator`` resolves it once,
  after commands and before the first model call, and binds it for the turn; the router and
  the prompt builder read it from there, so every agent of the turn sees the same answer.

- :func:`message_model_scope` — the model sent with one web message (H364: ``ChatRequest.model``
  and ``provider``, ``nerva chat --model``). It is never saved.

Precedence, narrowest first: the model sent with the message, the next-message choice, the
conversation's own, the chat's (a
forum topic's entry over its chat's), the agent's own on this surface, the channel's, the
agent's own, the hub-wide one, then Nerva's own routing.

**What a choice cannot do.** It selects among routes the hub already permits:

- ``frigga``, ``ultron`` and ``howard`` answer locally whatever was chosen, and so does any
  agent whose policy is ``local``. ``howard`` always keeps his own model. A reply one of the
  three took part in is written by the chosen model when that is local, else by the hub's own
  local one (``Agent.synthesize``).
- A cloud model needs the admin setting ``llm.chat_cloud_models`` (off by default), a
  ``llm.cloud_fallback`` that is not ``never``, no ``JARVIS_STRICT_LOCAL``, the provider's
  own setup, and room under the daily spend cap. Each is read again on every turn. The
  data-handling consent and the per-message history consent apply unchanged. No command
  writes ``llm.cloud_fallback``, and a hub-wide choice is always a local model.
- A chosen route that cannot answer **refuses the turn** and names what is missing
  (:class:`~agents.core.llm.hybrid_router.RuntimeChoiceRefused`). It is never answered by
  another model instead: a person who chose a local model for a private question must not
  have it answered by a cloud one because the local server was down.
- When the saved choices cannot be read, nobody can say which conversations were pinned to a
  local model, so every conversation is held to local routes until ``/model reset``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
import threading
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.core.paths import data_path

from .persistence import JsonStore

logger = logging.getLogger("jarvis.session_runtime")

LOCAL_PROVIDERS = ("lm-studio", "ollama")
PROVIDER_ALIASES = {"lmstudio": "lm-studio", "lm-studio": "lm-studio", "ollama": "ollama",
                    "gemini": "gemini", "google": "gemini", "anthropic": "anthropic",
                    "claude": "anthropic", "nous-portal": "nous-portal"}
PROVIDER_LABELS = {"lm-studio": "LM Studio", "ollama": "Ollama", "gemini": "Gemini",
                   "anthropic": "Anthropic", "nous-portal": "Nous Portal"}
#: H385: the owner's own portal account. It is no hub-wide provider: only a choice uses it.
PORTAL = "nous-portal"

#: The provider part of a Mixture-of-Agents preset chosen as a model (H375): ``moa:council``.
COMMITTEE = "moa"

CHANNEL_SETTING = "llm.channel_overrides"
CLOUD_SETTING = "llm.chat_cloud_models"
STAMPS_SETTING = "memory.message_timestamps"

#: The narrowest source first; the text says it to the owner.
SOURCES = {"message": "sent with this message", "once": "for this message only", "session": "set for this conversation",
           "topic": "set for this topic", "chat": "set for this chat", "agent_channel": "set for this agent here",
           "channel": "set for this channel", "agent": "set for this agent",
           "global": "the hub-wide choice",
           "policy": "Nerva's own routing"}

#: Turns the hub runs for itself. A conversation's choice is not theirs; one started inside
#: a turn keeps the turn's.
INTERNAL_CHANNELS = frozenset({"reflection", "autonomy", "learning_review", "subagent",
                               "arena", "eval"})

MAX_SESSIONS = 2_000
MAX_CHANNELS = 64
MAX_INSTRUCTIONS = 4_000
MAX_PREFILL = 8
MAX_PREFILL_CHARS = 2_000
MAX_THINKING_CHARS = 2_000

_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}")
_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_CHAT_RE = re.compile(r"[A-Za-z0-9_.@+:-]{1,128}")
_FIELDS = frozenset({"provider", "model", "reasoning", "personality", "system_prompt", "prefill", "streaming",
                     "skills", "verbosity"})

UNREADABLE = ("The saved model choices could not be read, so conversations stay on local models. "
              "Send /model reset to set the damaged file aside and start a new one.")
CHANNELS_INVALID = (f"The setting {CHANNEL_SETTING} is not valid, so conversations stay on local "
                    "models until it is corrected.")


class RuntimeChoiceError(ValueError):
    """A choice that cannot be recorded; the message says why, for the owner."""


# ── the saved choices ────────────────────────────────────────────────────────


def _clean_model(value: object) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    provider, model = value.get("provider"), value.get("model")
    if (isinstance(provider, str) and _PROVIDER_RE.fullmatch(provider)
            and isinstance(model, str) and _MODEL_RE.fullmatch(model)):
        return {"provider": provider, "model": model}
    return None


def _clean_choice(raw: object, *, once: bool = False) -> dict[str, Any]:
    """The valid fields of one stored choice."""
    from .cognition import personality_presets as presets
    from .llm.reasoning_effort import LADDER

    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    model = _clean_model(raw.get("model"))
    if model:
        out["model"] = model
    if raw.get("reasoning") in LADDER:
        out["reasoning"] = raw["reasoning"]
    if once:
        name = raw.get("personality")
        if isinstance(name, str) and (name == presets.NONE or presets.valid_name(name)):
            out["personality"] = name
    elif raw.get("show_thinking") is True:
        out["show_thinking"] = True
    return out


def stays_local(provider: str, model: str) -> bool:
    """Whether this chosen model runs on servers this hub calls local; of a committee, all of them."""
    if provider != COMMITTEE:
        return provider in LOCAL_PROVIDERS
    from .llm.moa import get_preset

    preset = get_preset(model)
    return preset is not None and preset.is_pure_local


def ollamas_cloud(router: Any, provider: str, model: str) -> bool:
    """Whether Ollama hands *model* on to its own cloud. The name's tag says it, or for a model
    saved under another name what Ollama last listed; the server itself is on this machine."""
    from .llm.howard_model import cloud_name, tagged

    if provider != "ollama":
        return False
    listed = getattr(router, "_ollama_installed", None)
    return cloud_name(model) or listed is not None and tagged(model) in listed.cloud


def _key(session: object) -> str:
    key = "" if session is None else str(session).strip()
    if not key or len(key) > 256:
        raise RuntimeChoiceError("There is no conversation here to set this for.")
    return key


@dataclass(eq=False)
class OnceClaim:
    """A next-message choice in use by the turn it was made for."""

    key: str
    row: dict[str, Any]


class RuntimeChoiceStore(JsonStore):
    """``{"global": {...}, "sessions": {id: {...}}, "once": {id: {...}}}``.

    A change that cannot be saved is taken back, so a reply that said "nothing changed" is
    true after a restart as well. A next-message choice stays in the file until its message
    is answered: a hub that stops in between starts again with the choice still made."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._global: dict[str, Any] = {}
        self._sessions: dict[str, dict] = {}
        self._once: dict[str, dict] = {}
        self._claims: list[OnceClaim] = []
        #: The file is there and holds something else than this store's JSON.
        self.unreadable = False
        super().__init__(path if path is not None else data_path("runtime_choices.json"))

    def _load(self) -> None:
        import json

        raw: Any = {}
        try:
            if self.path is not None and self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.unreadable = not self._readable(raw)
        except (OSError, ValueError):
            self.unreadable = True
        if self.unreadable:
            logger.error("the saved model choices cannot be read; conversations are held to local models")
        self._deserialize({} if self.unreadable else raw)

    @staticmethod
    def _readable(raw: object) -> bool:
        """A model pin that does not parse is a damaged file, never an absent pin."""
        if not isinstance(raw, dict):
            return False
        groups = [raw.get("sessions", {}), raw.get("once", {})]
        if not isinstance(raw.get("global", {}), dict) or not all(isinstance(g, dict) for g in groups):
            return False
        rows = [raw.get("global", {}), *(row for group in groups for row in group.values())]
        return all(isinstance(row, dict) and ("model" not in row or _clean_model(row["model"]))
                   for row in rows)

    def _serialize(self) -> dict:
        once = {claim.key: claim.row for claim in self._claims if claim.row}
        for key, row in self._once.items():
            once[key] = {**once.get(key, {}), **row}
        return {"global": self._global, "sessions": self._sessions, "once": once}

    def _deserialize(self, raw) -> None:
        self._global = _clean_choice(raw.get("global"))
        self._sessions = {str(k): row for k, v in (raw.get("sessions") or {}).items()
                          if (row := _clean_choice(v))}
        self._once = {str(k): row for k, v in (raw.get("once") or {}).items()
                      if (row := _clean_choice(v, once=True))}

    @contextlib.contextmanager
    def _change(self) -> Iterator[None]:
        import copy

        with self._lock:
            if self.unreadable:
                raise RuntimeChoiceError(UNREADABLE)
            before = copy.deepcopy((self._global, self._sessions, self._once))
            claims = [(claim, claim.key, dict(claim.row)) for claim in self._claims]
            try:
                yield
                self._save()
            except BaseException:
                self._global, self._sessions, self._once = before
                self._claims = [claim for claim, _key, _row in claims]
                for claim, key, row in claims:
                    claim.key, claim.row = key, row
                raise

    def get(self, layer: str, session: object = None) -> dict[str, Any]:
        with self._lock:
            if layer == "global":
                return dict(self._global)
            table = self._sessions if layer == "session" else self._once
            return dict(table.get(str(session or ""), {}))

    def update(self, layer: str, session: object, **fields: Any) -> None:
        """Set each field, or remove it when its value is None."""
        with self._change():
            if layer == "global":
                row, table, key = dict(self._global), None, ""
            else:
                table = self._sessions if layer == "session" else self._once
                key = _key(session)
                row = dict(table.get(key, {}))
                for claim in self._claims if layer == "once" else ():
                    if claim.key == key:   # the owner's newer word on these holds
                        claim.row = {k: v for k, v in claim.row.items() if k not in fields}
                if key not in table and len(table) >= MAX_SESSIONS:
                    # Dropping the oldest would silently unpin a conversation.
                    raise RuntimeChoiceError(
                        f"{MAX_SESSIONS:,} conversations already hold a choice of their own. "
                        "Send /model default in one you no longer use.")
            for name, value in fields.items():
                row.pop(name, None)
                if value is not None:
                    row[name] = value
            clean = _clean_choice(row, once=layer == "once")
            if set(clean) != {k for k, v in row.items() if v is not False}:
                raise RuntimeChoiceError("That choice is not valid.")
            if table is None:
                self._global = clean
            elif clean:
                table[key] = clean
            else:
                table.pop(key, None)

    def claim_once(self, session: object) -> OnceClaim | None:
        """The next-message choice, for the turn that starts now: two turns never both have
        it. The turn gives it to :meth:`settle_once` when it ends."""
        with self._lock:
            row = self._once.pop(str(session or ""), None)
            if row is None:
                return None
            claim = OnceClaim(str(session or ""), row)
            self._claims.append(claim)
            return claim

    def settle_once(self, claim: OnceClaim, *, used: bool) -> None:
        """Drop a choice whose message was answered, or keep it for the next one. What the
        owner set, cleared or moved meanwhile holds."""
        with self._lock:
            if claim not in self._claims:
                return   # its conversation was deleted, or the choices started over
            self._claims.remove(claim)
            if used:
                self._save()
            elif row := {**claim.row, **self._once.get(claim.key, {})}:
                self._once[claim.key] = row   # the file still holds it

    def forget(self, session: object) -> bool:
        key = str(session or "")
        with self._lock:
            if (key not in self._sessions and key not in self._once
                    and all(claim.key != key for claim in self._claims)):
                return False
        with self._change():
            self._sessions.pop(key, None)
            self._once.pop(key, None)
            self._claims = [claim for claim in self._claims if claim.key != key]
        return True

    def naming(self, provider: str) -> dict[str, list[str]]:
        """The conversations whose own choice, or next-message choice, is a model at *provider*."""
        with self._lock:
            once = {claim.key: claim.row for claim in self._claims} | self._once
            return {layer: [key for key, row in table.items() if (row.get("model") or {}).get("provider") == provider]
                    for layer, table in (("session", self._sessions), ("once", once))}

    def forget_provider(self, provider: str) -> dict[str, list[str]]:
        """Take every model at *provider* out of the choices; what else a choice holds stays, and a
        next-message choice a running turn holds does not come back. Returns :meth:`naming` of before."""
        found = self.naming(provider)
        if any(found.values()):
            with self._change():
                for table in (self._sessions, self._once):
                    for key in found["session"] + found["once"]:
                        if (table.get(key, {}).get("model") or {}).get("provider") == provider:
                            row = {name: value for name, value in table.pop(key).items() if name != "model"}
                            if row:
                                table[key] = row
                for claim in self._claims:
                    if (claim.row.get("model") or {}).get("provider") == provider:
                        claim.row = {name: value for name, value in claim.row.items() if name != "model"}
        return found

    def migrate(self, old: object, new: object, *, keep: bool = False, once: bool = True) -> bool:
        """A conversation that continues under a new id keeps its choices; with *keep* the
        old id, which is still in use, keeps them too. The next-message choice is for one
        message, so it is never copied: it goes to the new id, or without *once* stays with
        the old one. The move holds in this process even when it cannot be saved: a
        conversation pinned to a local model does not lose its pin to a full disk."""
        old_key, new_key = _key(old), _key(new)
        with self._lock:
            tables = (self._sessions, self._once) if once else (self._sessions,)
            moving = [c for c in self._claims if c.key == old_key] if once else []
            if not moving and all(old_key not in table for table in tables):
                return False
            if self.unreadable:
                raise RuntimeChoiceError(UNREADABLE)
            for table in tables:
                copied = keep and table is self._sessions
                row = table.get(old_key) if copied else table.pop(old_key, None)
                if row is not None:
                    table.setdefault(new_key, dict(row))
            for claim in moving:
                claim.key = new_key
            self._save()
        return True

    def start_over(self) -> str:
        """Set a damaged file aside (kept, never deleted) and begin an empty one."""
        from datetime import datetime

        with self._lock:
            kept = ""
            if self.path is not None and self.path.exists():
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                aside = self.path.with_name(f"{self.path.stem}.damaged-{stamp}.json")
                self.path.replace(aside)
                kept = aside.name
            self._deserialize({})
            self._claims = []
            self._save()
            self.unreadable = False
            return kept


_default: RuntimeChoiceStore | None = None
_default_lock = threading.Lock()


def default_store() -> RuntimeChoiceStore:
    global _default
    if _default is None:
        with _default_lock:
            if _default is None:
                _default = RuntimeChoiceStore()
    return _default


def use_store(store: RuntimeChoiceStore | None) -> None:
    """Swap the process-wide store (tests; ``None`` reads it from disk on next use)."""
    global _default
    with _default_lock:
        _default = store


def carry_choices(old: object, new: object, *, keep: bool = False, once: bool = True) -> None:
    """The conversation *old* continues as *new*: its model, effort and personality follow.
    With *keep* the old one goes on too and holds them as well, except the next-message
    choice: that moves, or without *once* stays. Never raises; a choice that could not
    follow is logged."""
    from .cognition import personality_presets

    for move in (lambda: default_store().migrate(old, new, keep=keep, once=once),
                 lambda: personality_presets.default_store().migrate(old, new, keep=keep)):
        try:
            move()
        except (OSError, ValueError):
            logger.warning("a conversation's choices could not follow it to its new id", exc_info=True)


# ── the owner's per-channel setting ──────────────────────────────────────────


def _owner_text(value: object, what: str, limit: int) -> str:
    from .agent import _scan_soul_body

    if not isinstance(value, str) or not value.strip():
        raise RuntimeChoiceError(f"{what} must be text")
    if len(value) > limit:
        raise RuntimeChoiceError(f"{what} is over {limit:,} characters")
    body, flags, blocked = _scan_soul_body(value.strip(), what, kind="channel instructions")
    if blocked or flags:
        raise RuntimeChoiceError(f"{what} reads like a prompt injection and was not accepted")
    return body.strip()


def _channel_entry(name: str, raw: object) -> dict[str, Any]:
    from .cognition import personality_presets as presets
    from .llm.reasoning_effort import LADDER

    if not isinstance(raw, dict):
        raise RuntimeChoiceError(f"{name}: expected an object")
    unknown = sorted(str(k)[:32] for k in raw if k not in _FIELDS)
    if unknown:
        raise RuntimeChoiceError(f"{name}: unknown field {unknown[0]!r}")
    entry: dict[str, Any] = {}
    if "model" in raw or "provider" in raw:
        provider = raw.get("provider")
        model = _clean_model({**raw, "provider": PROVIDER_ALIASES.get(str(provider).lower(), provider)})
        if model is None:
            raise RuntimeChoiceError(f"{name}: model and provider go together, each a plain identifier")
        entry["model"] = model
    if "reasoning" in raw:
        if raw["reasoning"] not in LADDER:
            raise RuntimeChoiceError(f"{name}: reasoning is one of {', '.join(LADDER)}")
        entry["reasoning"] = raw["reasoning"]
    if "personality" in raw:
        preset = raw["personality"]
        if not isinstance(preset, str) or not (preset == presets.NONE or presets.valid_name(preset)):
            raise RuntimeChoiceError(f"{name}: personality is a preset name or none")
        entry["personality"] = preset
    if "system_prompt" in raw:
        entry["system_prompt"] = _owner_text(raw["system_prompt"], f"{name}: system_prompt",
                                             MAX_INSTRUCTIONS)
    if "prefill" in raw:
        rows = raw["prefill"]
        if not isinstance(rows, list) or len(rows) > MAX_PREFILL:
            raise RuntimeChoiceError(f"{name}: prefill is a list of at most {MAX_PREFILL} messages")
        prefill = []
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {"role", "content"}
                    or row["role"] not in ("user", "assistant")):
                raise RuntimeChoiceError(f"{name}: each prefill message has a role (user or "
                                         "assistant) and a content")
            prefill.append((row["role"], _owner_text(row["content"], f"{name}: prefill",
                                                     MAX_PREFILL_CHARS)))
        entry["prefill"] = tuple(prefill)
    if "streaming" in raw:
        if type(raw["streaming"]) is not bool:
            raise RuntimeChoiceError(f"{name}: streaming is true or false")
        entry["streaming"] = raw["streaming"]
    from .channels import profile

    try:
        entry.update(profile.parse_fields(name.partition(":")[0], raw))
    except profile.ProfileError as exc:
        raise RuntimeChoiceError(f"{name}: {exc}") from None
    return entry


def parse_channel_overrides(value: object) -> dict[str, dict[str, Any]]:
    """The whole table, or :class:`RuntimeChoiceError` naming the first thing wrong."""
    from .tool_profiles import valid_channel

    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise RuntimeChoiceError("expected an object keyed by channel name")
    if len(value) > MAX_CHANNELS:
        raise RuntimeChoiceError(f"at most {MAX_CHANNELS} channels or chats")
    table = {}
    for name, raw in value.items():
        channel, separator, chat = str(name).partition(":")
        if not valid_channel(channel) or (separator and not _CHAT_RE.fullmatch(chat)):
            raise RuntimeChoiceError(f"{str(name)[:80]!r} is not a channel name or channel:chat")
        table[str(name)] = _channel_entry(str(name), raw)
    return table


def table_of(orch: Any) -> dict[str, dict[str, Any]]:
    """The whole table as a turn reads it; :class:`RuntimeChoiceError` when it is not valid."""
    return parse_channel_overrides(_setting(orch, CHANNEL_SETTING, {}))


def layers(table: dict[str, dict[str, Any]], channel: str, chat: str | None = None,
           thread: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    """What is set for this topic, its chat and its channel, the narrowest first."""
    rows = [("channel", table.get(channel, {}))]
    if chat:
        rows.insert(0, ("chat", table.get(f"{channel}:{chat}", {})))
        if thread:
            rows.insert(0, ("topic", table.get(f"{channel}:{chat}:{thread}", {})))
    return rows


def _chat_entry(table: dict[str, dict[str, Any]], channel: str, chat: str | None,
                thread: str | None) -> dict[str, Any]:
    """What is set for this chat, with its forum topic's own fields over it."""
    here = dict(table.get(f"{channel}:{chat}", {})) if chat else {}
    if chat and thread:
        here.update(table.get(f"{channel}:{chat}:{thread}", {}))
    return here


def streams_replies(orch: Any, *, channel: str, chat: str | None = None, thread: str | None = None) -> bool:
    """Whether a reply here is written in place as it is produced (:func:`.channels.profile.in_place`)."""
    from .channels import profile

    return profile.in_place(orch, channel, chat, thread)[0]


def configuration_problem(value: object) -> str | None:
    """The settings screen's check of ``llm.channel_overrides``."""
    try:
        parse_channel_overrides(value)
    except RuntimeChoiceError as exc:
        return f"channel_overrides: {exc}"
    return None


# ── what is in force for one turn ────────────────────────────────────────────


@dataclass(eq=False)
class _MessageModel:
    choice: dict[str, str]
    open: bool = True


_message_model: ContextVar[_MessageModel | None] = ContextVar("session_runtime_message_model", default=None)


@contextlib.contextmanager
def message_model_scope(choice: dict[str, str] | None) -> Iterator[None]:
    """H364: *choice* (``{"provider", "model"}``, already checked by
    ``runtime_commands.choose_for_message``) answers the message handled inside, and nothing
    after it: work the message leaves behind finds the scope closed."""
    if choice is None:
        yield
        return
    asked = _MessageModel(dict(choice))
    token = _message_model.set(asked)
    try:
        yield
    finally:
        asked.open = False
        _message_model.reset(token)


def _sent_with_message() -> dict[str, Any]:
    asked = _message_model.get()
    turn = _turn.get()
    if turn is not None and turn.asked:             # /moa: this message names who answers it
        return {"model": turn.asked}
    # A turn the hub starts by itself is not the message the model was sent with.
    return {"model": asked.choice} if asked is not None and asked.open and not turn_is_the_hubs_own() else {}


@dataclass
class TurnRuntime:
    """One turn's resolved choices. The fields do not change while the turn runs; only the
    bookkeeping (``open``, ``answered``, ``thinking``) does, so tasks the turn started see
    its end. Once closed it selects nothing: work that outlives the turn follows the hub's
    routing again, and the router's own rules."""

    provider: str = ""
    model: str = ""
    model_source: str = "policy"
    cloud_allowed: bool = False
    #: Why this turn may use local routes only, or "".
    hold: str = ""
    reasoning: str | None = None
    reasoning_source: str = "policy"
    show_thinking: bool = False
    once_personality: str | None = None
    channel_personality: str | None = None
    #: Which of the topic, the chat and the channel says so.
    personality_place: str = "channel"
    #: The skills that hold for every message here (H114), and those each agent's prompt holds.
    skills: tuple[str, ...] = ()
    skills_read: dict[str, tuple[str, ...]] = field(default_factory=dict)
    verbosity: str = ""
    channel: str = ""
    session: str = ""
    #: The agent whose own setting chose the model (H260), or "".
    agent: str = ""
    instructions: str = ""
    prefill: tuple[tuple[str, str], ...] = ()
    stamps: bool = False
    pending: dict[str, Any] = field(default_factory=dict)
    open: bool = True
    #: Nothing runs with it: somebody asks what a message would run with (:func:`peek`).
    looking: bool = False
    #: An agent of this turn (not a sub-agent it started) answered through a model.
    answered: bool = False
    thinking: list[str] = field(default_factory=list)

    @property
    def local(self) -> bool:
        return stays_local(self.provider, self.model)

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}" if self.model else ""


_frame: ContextVar[TurnRuntime | None] = ContextVar("session_runtime_turn", default=None)


def current() -> TurnRuntime | None:
    """The turn's frame while the turn runs. A scheduled job's own pin always wins."""
    frame = _frame.get()
    if frame is None or not frame.open:
        return None
    from .llm import job_selection, request_context

    if job_selection.pinned() or request_context.job_reasoning_active():
        return None
    return frame


#: Where the work is asked for (a channel name, ``job``, ``subagent``, …), or "": an agent's
#: own settings (H260) can differ by surface. Work a turn starts keeps the turn's.
_surface: ContextVar[str] = ContextVar("session_runtime_surface", default="")


def surface() -> str:
    return _surface.get()


@contextlib.contextmanager
def surface_scope(name: str) -> Iterator[None]:
    token = _surface.set(str(name or ""))
    try:
        yield
    finally:
        _surface.reset(token)


#: Where a reply of the web chat is read when that is not the chat's own page: ``cli`` (a terminal shows
#: its text as it stands), ``voice`` (a page that speaks it) or ``openai_api`` (another program), else "".
#: It grants and refuses nothing: such a turn is a turn of the chat like the desktop's.
_read_as: ContextVar[str] = ContextVar("session_runtime_read_as", default="")


def read_as() -> str:
    return _read_as.get()


def in_terminal() -> bool:
    return _read_as.get() == "cli"


@contextlib.contextmanager
def read_as_scope(where: str) -> Iterator[None]:
    token = _read_as.set(where)
    try:
        yield
    finally:
        _read_as.reset(token)


def presentation(channel: str) -> str:
    """The surface a reply of this turn is written for: *channel*, or where the web chat's is read.
    "" for a sub-agent, whose reply is read by the agent that asked and shown nowhere."""
    if surface() == "subagent":
        return ""
    return (channel == "web" and read_as()) or channel


def choice_for(router: Any, agent_id: str) -> TurnRuntime | None:
    """The frame whose model *agent_id* is to use now, or None for Nerva's own routing: the
    turn's choice, or the agent's own setting where that is narrower (H260). A scheduled
    job's model wins over both."""
    from . import agent_overrides
    from .llm import job_selection

    if job_selection.pinned():
        return None
    frame = current()
    turn = frame if frame is not None and frame.model else None
    if turn is not None and turn.model_source in ("message", "once", "session", "chat"):
        return turn
    own, source = agent_overrides.model_of(router, agent_id, surface())
    if own is None or (source == "agent" and turn is not None and turn.model_source == "channel"):
        return turn
    allowed = frame.cloud_allowed if frame is not None else getattr(router, "agent_cloud_allowed", False) is True
    return dataclasses.replace(frame or TurnRuntime(channel=surface()), cloud_allowed=allowed, agent=agent_id,
                               provider=own["provider"], model=own["model"], model_source=source)


def chosen_model() -> str:
    """The model this turn was set to use, or ""."""
    frame = current()
    return frame.model if frame is not None else ""


def chosen_window(frame: TurnRuntime | None = None) -> dict[str, int]:
    """``{model: tokens}`` for the cloud model of *frame* (this turn's when not given), as the
    hub's model list has it; empty when it has none or no cloud model is chosen."""
    from .llm import model_catalog

    frame = frame or current()
    if frame is None or not frame.model:
        return {}
    size = model_catalog.window(frame.provider, frame.model.removeprefix("google/") if frame.provider == "gemini"
                                else frame.model)
    return {frame.model: size} if size else {}


def _setting(orch: Any, key: str, default: Any) -> Any:
    getter = getattr(orch, "get_setting", None)
    if not callable(getter) or not hasattr(orch, "_runtime_settings"):
        return default   # no settings loaded: no channel choices, and no cloud allowed
    return getter(key, default)


def resolve(orch: Any, *, channel: str, chat: str | None, session: object,
            once: dict[str, Any] | None = None, thread: str | None = None) -> TurnRuntime:
    """What a turn of *session* on *channel* runs with. *once* is its one-turn choice; a forum
    topic (*thread*) inherits from its chat what it does not set, and a chat from its channel."""
    store = default_store()
    own, hub_wide, once = store.get("session", session), store.get("global"), dict(once or {})
    frame = TurnRuntime(channel=channel, session=str(session or ""),
                        cloud_allowed=_setting(orch, CLOUD_SETTING, False) is True,
                        stamps=_setting(orch, STAMPS_SETTING, False) is True,
                        show_thinking=own.get("show_thinking", False),
                        once_personality=once.get("personality"), pending=once)
    if store.unreadable:
        frame.hold = UNREADABLE
    entry: dict[str, Any] = {}
    chat_model: dict[str, Any] = {}
    try:
        table = parse_channel_overrides(_setting(orch, CHANNEL_SETTING, {}))
        here = _chat_entry(table, channel, chat, thread)
        entry = {**table.get(channel, {}), **here}
        frame.personality_place = next((place for place, row in layers(table, channel, chat, thread)
                                        if "personality" in row), "channel")
        chat_model = {"model": here["model"]} if "model" in here else {}
    except RuntimeChoiceError as exc:
        # The settings screen refuses such a value; only a store edited by hand holds one.
        logger.error("%s is not valid: %s", CHANNEL_SETTING, exc)
        frame.hold = frame.hold or CHANNELS_INVALID
    for source, layer in (("message", _sent_with_message()), ("once", once), ("session", own), ("chat", chat_model), ("channel", entry),
                          ("global", hub_wide)):
        if layer.get("model") and not frame.model:
            frame.provider, frame.model = layer["model"]["provider"], layer["model"]["model"]
            frame.model_source = source
        if layer.get("reasoning") and frame.reasoning is None:
            frame.reasoning, frame.reasoning_source = layer["reasoning"], source
    frame.channel_personality = entry.get("personality")
    frame.verbosity = entry.get("verbosity", "")
    from . import safe_mode

    if entry.get("system_prompt") or entry.get("prefill") or entry.get("skills"):
        if safe_mode.enabled():
            safe_mode.note("personality_overlays")
        else:
            frame.skills = entry.get("skills", ())
            frame.instructions = entry.get("system_prompt", "")
            frame.prefill = entry.get("prefill", ())
    return frame


@contextlib.contextmanager
def peek(orch: Any, *, channel: str, session: object, chat: str | None = None,
         once: bool = True, thread: str | None = None) -> Iterator[TurnRuntime]:
    """Bind what the next message here would run with, without using up a one-turn choice.
    Without *once*: what the messages after that one would."""
    frame = resolve(orch, channel=channel, chat=chat, session=session, thread=thread,
                    once=default_store().get("once", session) if once else None)
    frame.looking = True
    token = _frame.set(frame)
    try:
        with surface_scope(channel):
            yield frame
    finally:
        frame.open = False
        _frame.reset(token)


_hub_started: ContextVar[bool] = ContextVar("session_runtime_hub_started", default=False)


@contextlib.contextmanager
def hub_started() -> Iterator[None]:
    """A turn the hub runs in the owner's name (a /loop wakeup, a scheduled instruction, /bg).
    It is not the owner's next message, so it leaves a next-message choice alone."""
    token = _hub_started.set(True)
    try:
        yield
    finally:
        _hub_started.reset(token)


def turn_is_the_hubs_own() -> bool:
    """Whether the hub started the turn running now by itself (see :func:`hub_started`): it has
    the owner's name, but nobody sent it."""
    return _hub_started.get()


class _Turn:
    """The outer scope of one ``handle_input``; ``begin`` fills it once a model is needed."""

    def __init__(self) -> None:
        self.frame: TurnRuntime | None = None
        self.claim: OnceClaim | None = None
        #: The turn ended with a reply that is not a failure or a refusal.
        self.replied = False
        #: The model a command of this message chose for it (:func:`ask_with`).
        self.asked: dict[str, str] | None = None


_turn: ContextVar[_Turn | None] = ContextVar("session_runtime_scope", default=None)


@contextlib.contextmanager
def turn_scope(channel: str = "") -> Iterator[_Turn]:
    """One turn on *channel*. Its next-message choice is used up only by an answer: a turn that was
    refused, failed, timed out or was stopped leaves the choice for the message sent again,
    which would otherwise go wherever the routing policy sends it."""
    turn, outer = _Turn(), _frame.get()
    token = _turn.set(turn)
    try:
        with surface_scope(channel or surface()):
            yield turn
    finally:
        _turn.reset(token)
        frame = turn.frame
        if turn.claim is not None:
            _settle(turn.claim, used=turn.replied and frame is not None and frame.answered)
        if frame is not None:
            frame.open = False
            _frame.set(outer)
            _show_thinking(frame)


def ask_with(choice: dict[str, str]) -> bool:
    """*choice* answers the message now handled, and nothing after it. False outside a turn, or
    once the turn has settled who answers it."""
    turn = _turn.get()
    if turn is None or turn.frame is not None:
        return False
    turn.asked = dict(choice)
    return True


def takes_the_choice(router: Any, agent_id: str, choice: dict[str, str] | None = None) -> bool:
    """Whether *agent_id* would answer with *choice*, or with the model a command of this message
    chose: howard has his own, athena uses cloud models alone, so no committee, and an agent that
    works only on this machine takes no choice that leaves it."""
    from .llm.hybrid_router import CLOUD_ONLY_AGENTS

    turn = _turn.get()
    choice = choice or (turn.asked if turn is not None else None)
    if not choice:
        return True
    if agent_id == "howard" or agent_id in CLOUD_ONLY_AGENTS and choice["provider"] == COMMITTEE:
        return False
    return not _kept_here(router, agent_id) or stays_local(**choice) and not ollamas_cloud(router, **choice)


def _kept_here(router: Any, agent_id: str) -> bool:
    from .llm.hybrid_router import LOCAL_ONLY_AGENTS, POLICY_LOCAL

    policy = getattr(router, "get_agent_policy", None)
    return agent_id in LOCAL_ONLY_AGENTS or callable(policy) and policy(agent_id) == POLICY_LOCAL


def committee_agent(router: Any, agents: list[str], *, called: bool) -> str | None:
    """The one agent of *agents* that answers with the preset chosen for this message or conversation
    (H599): its advisors are asked once, and no other model writes over the marks in its reply. None
    without such a choice, and when one of *agents* works only on this machine and the preset does
    not: they then answer as beside any chosen model. *called*: the owner named the agent."""
    frame = current()
    if frame is None or frame.provider != COMMITTEE:
        return None
    choice = {"provider": frame.provider, "model": frame.model}
    takers = [agent for agent in agents if takes_the_choice(router, agent, choice)]
    if any(agent != "howard" and agent not in takers and _kept_here(router, agent) for agent in agents):
        return None
    if takers:
        return takers[0]
    return None if called or "howard" in agents and frame.model_source != "message" else "jarvis"


def _settle(claim: OnceClaim, *, used: bool) -> None:
    try:
        default_store().settle_once(claim, used=used)
    except OSError:
        logger.warning("a used one-message choice is still in its file; a restart would use it once more",
                       exc_info=True)


def use_up_once(session: object) -> None:
    """A message answered outside ``handle_input`` (a picture) was this conversation's next."""
    claim = default_store().claim_once(session)
    if claim is not None:
        _settle(claim, used=True)


def note_answer(text: object, session: object, call: ModelCall) -> None:
    """An agent's own reply came back from its model."""
    from .llm.base import is_backend_failure_reply

    frame = _frame.get()
    if (frame is not None and not call.stopped
            and str(session or "default") == frame.session and isinstance(text, str)
            and text.strip() and not is_backend_failure_reply(text.lstrip())):
        frame.answered = True


def note_stopped() -> None:
    """The tool loop ended this call with a sentence of its own, not the model's answer."""
    call = _answering.get()
    if call is not None:
        call.stopped = True


def note_no_answer() -> None:
    """The turn's agents answered but their answers never became a reply."""
    frame = _frame.get()
    if frame is not None:
        frame.answered = False


def begin(orch: Any, *, channel: str, chat: str | None, session: object, owner: bool,
          private: bool = True, agent: str | None = None, thread: str | None = None) -> None:
    """Resolve and bind this turn's choices, just before its first model call.

    Raises ``RuntimeChoiceRefused`` when the chosen route cannot answer, before anything of
    the message has been sent anywhere. Only a message the owner sent uses a one-turn choice,
    and the model's thinking is shown only to the owner where nobody else reads (*private*)."""
    from .llm import job_selection, request_context
    from .llm.hybrid_router import HybridRouter

    turn = _turn.get()
    if (turn is None or turn.frame is not None or channel in INTERNAL_CHANNELS
            or job_selection.pinned() or request_context.job_reasoning_active()):
        return
    if owner and not turn_is_the_hubs_own():
        turn.claim = default_store().claim_once(session)
    frame = resolve(orch, channel=channel, chat=chat, session=session, thread=thread,
                    once=turn.claim.row if turn.claim else None)
    frame.show_thinking = frame.show_thinking and owner and private
    turn.frame = frame
    _frame.set(frame)
    router = getattr(orch, "llm_router", None)
    if not isinstance(router, HybridRouter):
        if frame.model:
            refuse(frame, "this hub's model router cannot take a chosen model")
        return
    choice = choice_for(router, agent or "jarvis")
    if choice is not None and (choice.local and not ollamas_cloud(router, choice.provider, choice.model)
                               or not (agent and _kept_here(router, agent))):
        chosen_route(router, choice, agent or "jarvis")


def _show_thinking(frame: TurnRuntime) -> None:
    text = "\n\n".join(part for part in frame.thinking if part).strip()
    if not text:
        return
    from .turn_notices import record_turn_notice

    if len(text) > MAX_THINKING_CHARS:
        text = text[:MAX_THINKING_CHARS].rstrip() + " … (cut)"
    record_turn_notice("model_thinking", f"Thinking: {text}")


# ── the route a choice asks for ──────────────────────────────────────────────


def refuse(frame: TurnRuntime, why: str):
    from .llm.hybrid_router import RuntimeChoiceRefused

    if frame.model:
        raise RuntimeChoiceRefused(
            f"⚠️ Nothing was sent: {why}. This message was set to use {frame.label} "
            f"({SOURCES[frame.model_source]}), and no other model answers in its place. "
            f"{_way_back(frame)}")
    raise RuntimeChoiceRefused(f"⚠️ Nothing was sent: {why}")


def _way_back(frame: TurnRuntime) -> str:
    if frame.model_source == "message":
        return "Send it with another model, or without one to use this conversation's own."
    if frame.model_source in ("agent", "agent_channel"):
        where = f" --surface {frame.channel}" if frame.model_source == "agent_channel" else ""
        return (f"Change it in Agents → {frame.agent} → Settings, or with "
                f"`nerva agents config {frame.agent}{where} --model inherit`.")
    if frame.model_source in ("channel", "chat"):
        return f"Change it in Admin → Settings → {CHANNEL_SETTING}."
    if frame.model_source == "global":
        return "Send /model default --global to clear it."
    return "Send /model default to follow Nerva's own routing again."


def cloud_problem(router: Any, provider: str, model: str, *, allowed: bool) -> str | None:
    """Why this hub does not send a chosen model's messages to *provider*, or None."""
    from .env_config import env_flag
    from .llm import cloud_spend

    name = PROVIDER_LABELS.get(provider, provider)
    if env_flag("JARVIS_STRICT_LOCAL", False):
        return "this hub is strictly local (JARVIS_STRICT_LOCAL)"
    if not allowed:
        return f"chat may not choose a cloud model while the admin setting {CLOUD_SETTING} is off"
    if getattr(router, "_cloud_fallback_mode", "never") == "never":
        return "the admin setting llm.cloud_fallback is never"
    compatible = getattr(router, "_compatible_provider_id", "") or ""
    if provider == PORTAL:
        from .llm import nous_portal

        if problem := nous_portal.problem(model):
            return problem
    elif provider == "gemini":
        if compatible:
            return f"the hub's cloud provider is {compatible}, not Gemini"
        if getattr(router, "_gemini_backend", None) is None:
            return "Gemini is not set up on this hub"
    elif provider == "anthropic":
        if not getattr(router, "_claude_available", False) or getattr(router, "_claude_backend", None) is None:
            return "Anthropic is not set up on this hub"
    elif (provider == compatible and getattr(router, "_compatible_backend", None) is None
            and (refusal := getattr(router, "_routing_refusal", ""))):
        return refusal                                    # H583: its routing constraints
    elif provider != compatible or getattr(router, "_compatible_backend", None) is None:
        return f"{name} is not set up as this hub's cloud provider"
    elif provider != "openrouter" and model != getattr(router, "_compatible_model", ""):
        return f"{name} is set up for {getattr(router, '_compatible_model', '') or 'no model'}"
    spent = cloud_spend.request_refusal(router)
    return str(spent).rstrip(".") if spent else None


def cloud_member(router: Any, spec: str) -> tuple[str, str]:
    """``(provider, model)`` a cloud member of a Mixture-of-Agents preset stands for on this hub."""
    prefix, _, model = spec.partition(":")
    provider, slot = {"gemini": ("gemini", "_gemini_model"), "claude": ("anthropic", "_claude_model"),
                      "anthropic": ("anthropic", "_claude_model")}.get(
                          prefix.lower(), (getattr(router, "_compatible_provider_id", "") or "compatible", "_compatible_model"))
    return provider, model or str(getattr(router, slot, "") or "")


def committee_problem(router: Any, name: str, *, allowed: bool) -> str | None:
    """Why the preset *name* cannot answer a chat message now, or None. A cloud member is held to
    the same switch and limits as that model chosen alone."""
    from .llm import moa
    from .llm.hybrid_router import LocalBackendUnavailableError

    preset = moa.get_preset(name)
    if preset is None:
        return f"there is no Mixture-of-Agents preset named {name[:64]}"
    for spec in dict.fromkeys((*preset.proposers, preset.aggregator)):
        if not moa._spec_is_local_only(spec):
            problem = cloud_problem(router, *cloud_member(router, spec), allowed=allowed)
            if problem:
                return f"its member {spec} cannot be asked: {problem}"
        try:
            moa.resolve_member_spec(router, spec)
        except LocalBackendUnavailableError as exc:
            return str(exc)
    return None


def _committee_route(router: Any, frame: TurnRuntime, agent: str) -> tuple[Any, str, str]:
    from .llm.hybrid_router import LocalBackendUnavailableError, ModelNotApprovedError
    from .llm.moa import MoAConfigError

    if problem := committee_problem(router, frame.model, allowed=frame.cloud_allowed):
        refuse(frame, problem)
    try:
        return router.resolve_moa_preset(agent, frame.label)
    except (LocalBackendUnavailableError, ModelNotApprovedError, MoAConfigError) as exc:
        refuse(frame, str(exc))


def chosen_route(router: Any, frame: TurnRuntime, agent: str = "jarvis") -> tuple[Any, str, str]:
    """``(backend, model, route)`` for the frame's model, or a refusal. Never another route."""
    if frame.provider == COMMITTEE:
        return _committee_route(router, frame, agent)
    if frame.local:
        name = PROVIDER_LABELS[frame.provider]
        if ollamas_cloud(router, frame.provider, frame.model):
            _hold_to_the_cloud_rules(frame)
        main = getattr(router, "_backend", None)
        if (getattr(router, "_local_available", False) and main is not None
                and getattr(router, "_backend_name", "") == frame.provider):
            return main, frame.model, "local"
        if (frame.provider == "ollama" and getattr(router, "_ollama_available", False)
                and getattr(router, "_ollama_backend", None) is not None):
            return router._ollama_backend, frame.model, "local-ollama"
        refuse(frame, f"{name} is not running, or this hub is not connected to it")
    problem = cloud_problem(router, frame.provider, frame.model, allowed=frame.cloud_allowed)
    if problem:
        refuse(frame, problem)
    if frame.provider == "gemini":
        return router._gemini_backend, frame.model.removeprefix("google/"), "cloud"
    if frame.provider == "anthropic":
        return router._claude_backend, frame.model, "claude"
    if frame.provider == PORTAL:
        from .llm.nous_portal import PortalError
        from .llm.nous_portal_backend import backend_for

        try:
            return backend_for(router, frame.model), frame.model, "cloud-compatible"
        except PortalError as exc:                  # withdrawn since the check above
            refuse(frame, str(exc))
    return router._compatible_backend, frame.model, "cloud-compatible"


def _hold_to_the_cloud_rules(frame: TurnRuntime) -> None:
    """The message leaves this machine through Ollama, so what the owner allowed is asked at each
    message and not only when the model was chosen."""
    from .env_config import env_flag

    said = f"Ollama runs {frame.model} in its own cloud, not on this machine"
    if env_flag("JARVIS_STRICT_LOCAL", False):
        refuse(frame, f"{said}, and this hub is strictly local (JARVIS_STRICT_LOCAL)")
    if not frame.cloud_allowed:
        refuse(frame, f"{said}, and the admin setting {CLOUD_SETTING} is off")
    if frame.hold:
        refuse(frame, frame.hold)


def route_for(router: Any, agent_id: str) -> tuple[Any, str, str] | None:
    """The route this turn's choice gives *agent_id*, or None: the router's own policy."""
    from .llm.hybrid_router import CLOUD_ONLY_AGENTS, POLICY_LOCAL
    from .turn_notices import record_turn_notice

    frame = choice_for(router, agent_id)
    if frame is None:
        return None
    if agent_id == "howard":
        if frame.label != f"ollama:{router.get_howard_model()}":
            record_turn_notice("own_model_howard", "howard always works with his own local model, so "
                                                   f"{frame.label} was not used for his part.")
        return None
    if frame.local and agent_id in CLOUD_ONLY_AGENTS:
        refuse(frame, f"{agent_id} answers only through a cloud model")
    if ((not frame.local or ollamas_cloud(router, frame.provider, frame.model))
            and router.get_agent_policy(agent_id) == POLICY_LOCAL):
        record_turn_notice(f"local_only_{agent_id}", f"{agent_id} answers only on this machine, so "
                                                     f"{frame.label} was not used for its part.")
        return None
    route = chosen_route(router, frame, agent_id)
    if frame.provider == COMMITTEE:                 # each member was held to the agent's list
        return route
    if (router._models_strict() or frame.agent) and not router.is_model_approved(agent_id, route[1]):
        refuse(frame, f"{agent_id} is not approved to use that model")
    return route


def local_route_for(router: Any, agent_id: str) -> tuple[Any, str, str] | None:
    """:func:`route_for` where the text must stay on this machine (a reply frigga, ultron or
    howard took part in): the chosen route when it is a local one, else None."""
    frame = choice_for(router, agent_id)
    if frame is None:
        return None
    if frame.local and not ollamas_cloud(router, frame.provider, frame.model):
        return route_for(router, agent_id)
    from .turn_notices import record_turn_notice

    record_turn_notice("reply_written_locally", "An agent that works only on this machine took part, so "
                                                f"a local model wrote the reply, not {frame.label}.")
    return None


def hold_local(why: str) -> None:
    """The rest of this turn uses local routes only, or is refused with *why*."""
    frame = _frame.get()
    if frame is not None and not frame.hold:
        frame.hold = why


def check_hold(router: Any, route: str) -> None:
    """While the choices cannot be read, or the turn is held (:func:`hold_local`), only local
    routes are used."""
    from . import agent_overrides
    from .llm import job_selection

    if route.startswith(("local", "ollama")):
        return
    frame = current()
    if frame is not None and frame.hold:
        refuse(frame, frame.hold)
    if not job_selection.pinned() and agent_overrides.table_of(router) is None:
        refuse(TurnRuntime(), agent_overrides.INVALID)


# ── what the prompt and the history show ─────────────────────────────────────


def instructions_block() -> str:
    """The channel's instructions and example messages for this turn, or "". They are part
    of the prompt only: no message, summary or transcript holds them."""
    frame = current()
    if frame is None or not (frame.instructions or frame.prefill):
        return ""
    lines = [f"[CHANNEL INSTRUCTIONS: the owner's, for {frame.channel}. The identity, the rules and "
             "the contract in the system prompt still apply.]"]
    if frame.instructions:
        lines.append(frame.instructions)
    if frame.prefill:
        lines.append("Example messages, for tone and format; they were not said in this conversation:")
        lines += [f"{role}: {content}" for role, content in frame.prefill]
    lines.append("[END CHANNEL INSTRUCTIONS]")
    return "\n".join(lines)


def skills_set_for(agent: str) -> tuple[str, ...]:
    """The skills of this place that *agent*'s prompt of this turn holds (H114)."""
    frame = _frame.get()
    return frame.skills_read.get(agent, ()) if frame is not None and frame.open else ()


def _human_time(value: object) -> str:
    from datetime import datetime

    from . import owner_clock

    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        return ""
    return f"{moment.astimezone(owner_clock.zone()):%a %d %b %Y %H:%M}"


def message_stamp(turn: dict) -> str:
    """``" · Mon 21 Dec 2026 14:05"`` for a history line, or "" when times are off."""
    frame = current()
    if frame is None or not frame.stamps:
        return ""
    when = _human_time(turn.get("timestamp"))
    return f" · {when}" if when else ""


def sent_line() -> str:
    """When the current message was sent, for the prompt."""
    frame = current()
    if frame is None or not frame.stamps:
        return ""
    from datetime import UTC, datetime

    return f"This message was sent: {_human_time(datetime.now(UTC))}"


def without_current(history: str, text: str) -> str | None:
    """*history* without its last entry when that is the current message carrying a time;
    None when it is not (the caller's plain comparison applies)."""
    match = re.search(r"(?:\A|\n)\[user · [^\]\r\n]{1,40}\]: " + re.escape(text) + r"\Z", history)
    return history[:match.start()] if match else None


def note_thinking(text: object) -> None:
    """A model's own reasoning: a step of the turn, and beside the reply when the owner asked."""
    frame, call = current(), _answering.get()
    if call is None or not call.own or not isinstance(text, str) or not text.strip():
        return
    from .turn_events import note_thought

    note_thought(text)              # H194: its place among the turn's steps, for the owner's desktop
    if (frame is not None and frame.show_thinking
            and sum(map(len, frame.thinking)) <= MAX_THINKING_CHARS):
        frame.thinking.append(text.strip())


@dataclass(eq=False)
class ModelCall:
    """One agent's reply in the making."""

    own: bool = True
    #: The tool loop stopped it: what came back is the loop's sentence, not the model's.
    stopped: bool = False


_answering: ContextVar[ModelCall | None] = ContextVar("session_runtime_answering", default=None)


@contextlib.contextmanager
def answering(own: bool = True) -> Iterator[ModelCall]:
    """The agent's own reply. A helper call (a summary, a title) says *own* is false: its
    reasoning is not shown as the reply's."""
    call = ModelCall(own)
    token = _answering.set(call)
    try:
        yield call
    finally:
        _answering.reset(token)
