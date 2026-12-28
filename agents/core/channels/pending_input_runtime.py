"""H067 gateway/model clarification binding, before conversation turn leases.

This runtime supports Telegram, authenticated HTTP and the hub's own microphone. `nerva chat`
answers through the HTTP poll binding (GET /chat/pending, POST /chat/pending/{id}/answer), the
same one the HUD's non-streaming turn uses (H226). A turn that began at the microphone is asked
aloud there and answered with the next words, without a wake word (H316). Any other channel is
refused, and an HTTP client that gives no sign of showing a question is waited for once and briefly.

Secret entry (H226): ``request_secret`` asks the owner of an HTTP poll turn to store
one named secret. The value never crosses this runtime, the turn or the answer route:
the owner's client stores it through the admin-guarded secret broker route
(POST /api/secrets/broker) and then answers the prompt with the marker ``"stored"``,
which resolves only if the broker really holds the name. No chat channel can carry it.
Hermes reference59b2aeef6c7a; see licenses/hermes-pending-input-MIT.txt.
"""

from __future__ import annotations

import asyncio
import contextvars
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain

from ..capability_manifests import RollbackContract
from ..native_human_wait import native_human_wait_window
from ..turn_runtime import note_turn_progress
from ..voice.client_config import is_stop_phrase
from .clarify_protocol import _normalize_questions
from .ephemeral import EphemeralReply
from .outbound_safety import sanitize_outbound
from .pending_input import SECRET_STORED, PendingInputs, parse_clarify, parse_confirmation
from .pending_input_cards import NativePromptCards
from .send_result import confirmed
from .session import SessionSource, build_session_key


@dataclass
class _Binding:
    runtime: ChannelPendingRuntime
    source: SessionSource
    delivery: dict
    active: bool = True
    http_send: object = None
    http_current: object = None
    http_poll: bool = False
    http_owner: object = None
    shows: bool = True                # the client shows questions, as far as the request tells
    unread: bool = False              # it left one unread or unanswered: this turn asks no more
    microphone: object = None
    #: H226: the prompts beside a question that this client says it answers while the turn waits.
    answers: frozenset = frozenset()

    def owner_now(self) -> bool:
        """The turn's credential is still the owner's (re-evaluated, never cached)."""
        try:
            return callable(self.http_owner) and self.http_owner() is True
        except Exception:
            return False


_CURRENT = contextvars.ContextVar("channel_pending_input", default=None)
#: H316: what a turn spoken at the hub is asked through: ``ask(text)`` says it and answers the
#: next words (None when it could not be said, "" when nobody spoke), ``live()`` while it may, and
#: ``end_conversation()`` ends the turn because the answer was a stop phrase (H532).
_MICROPHONE = contextvars.ContextVar("channel_pending_microphone", default=None)
#: How long a poll turn waits for its client to read a question. One that polls does it within
#: seconds; one that never does must not hold the conversation for the whole answer time.
UNREAD_SECONDS = 30.0
#: The same for a client that streams its turn and never said that it shows questions: an older
#: page or the phone app drops the event, and the person there would wait for nothing.
UNSHOWN_SECONDS = 60.0
#: The longest a question asked aloud waits, whatever the answer time of a chat is.
SPOKEN_SECONDS = 120.0
#: H226: what only the owner's own terminal answers while its turn waits: the card of an action
#: the turn asked for, and the yes to a change of the conversation.
OWNER_PROMPTS = frozenset({"approval", "confirmation"})
ENABLED_SETTING = "channels.pending_inputs_enabled"
UNAVAILABLE = {"ok": False, "reason": "clarify_context_unavailable"}
SECRET_UNAVAILABLE = {"ok": False, "reason": "secret_prompt_unavailable_here"}
#: request_secret only asks for an environment-style key name (``WEATHER_API_KEY``).
#: Every name a system component keeps in the broker (``a2a.peer.<id>`` …) is lower-case or
#: dotted, so it can never be asked for; on top of that the name must be declared by an
#: owner-vouched skill and pass the code-environment rules (_declared_secret_name).
_SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,127}\Z")


def _without_recommendation(label):
    label = label.strip()
    suffix = "(Recommended)"
    return label[: -len(suffix)].strip() if label.casefold().endswith(suffix.casefold()) else label


_SPOKEN_NUMBERS = {word: str(number) for number, words in enumerate((
    "one first unu una prima primul întâi intai",
    "two second doi două doua",
    "three third trei treia treilea",
    "four fourth patru patra patrulea",
), 1) for word in words.split()}
_SPOKEN_PLACES = frozenset({"first", "second", "third", "fourth", "prima", "primul", "întâi", "intai", "treia", "treilea",
                            "patra", "patrulea"})
_SPOKEN_FILLER = frozenset({"the", "a", "al", "option", "number", "answer", "choice", "opțiunea", "optiunea", "varianta",
                            "numărul", "numarul"})
_SPOKEN_CANCEL = frozenset({"cancel", "never mind", "nevermind", "anulează", "anuleaza", "renunță", "renunta"})


def _spoken_choice(part: str, choices) -> str | None:
    """The choice that *part* names by its label or its number, as people say one."""
    names, said = [_without_recommendation(choice) for choice in choices], part.casefold().split()
    for name in names:
        if name.casefold().split() == said:
            return name
    words = [word for word in said if word not in _SPOKEN_FILLER]
    if len(words) == 2 and words[1] in {"one", "unu", "una"}:      # "the second one"
        words.pop()
    if len(words) != 1:
        return None
    number = _SPOKEN_NUMBERS.get(words[0], words[0])
    if len(said) == 1 and number.isdecimal() and words[0] not in _SPOKEN_PLACES:
        # "two", asked "2 people or 4 people?", is no place in the list: it is the choice that
        # speaks of two, and where none or several do, the word itself.
        numbers = [{_SPOKEN_NUMBERS.get(word, word) for word in re.findall(r"\w+", name.casefold())
                    if word not in _SPOKEN_PLACES} for name in names]
        if any(word.isdecimal() for name in numbers for word in name):
            holding = [name for name, own in zip(names, numbers, strict=True) if number in own]
            return holding[0] if len(holding) == 1 else None
    chosen = parse_clarify(number, choices)
    return chosen.value if chosen.status == "resolved" else None


def spoken_answer(words: str, choices, multi_select: bool):
    """What was said, as an answer: the choice or choices it names, else the words themselves."""
    said = words.strip().strip(".!?,;: ").strip()
    if not choices:
        return said
    whole = _spoken_choice(said, choices)
    if whole is not None:
        return [whole] if multi_select else whole
    if multi_select:
        parts = [part.strip(" .") for part in re.split(r",|\s(?:and|și|si|&)\s", said) if part.strip(" .")]
        named = [_spoken_choice(part, choices) for part in parts]
        if named and all(name is not None for name in named):
            return list(dict.fromkeys(named))
    return said


@contextmanager
def spoken_at(microphone):
    """The turn inside was spoken at the hub's own microphone. Only the voice channel says so."""
    token = _MICROPHONE.set(microphone)
    try:
        yield
    finally:
        _MICROPHONE.reset(token)


def pending_key(source: SessionSource):
    if (
        source.silent
        or source.local_only
        or not source.sender
        or not source.thread_id
        or not source.channel
    ):
        return None
    return str(source.channel), build_session_key(source), str(source.sender)


class ChannelPendingRuntime:
    def __init__(self, orch):
        self.orch = orch
        self.inputs = PendingInputs()
        self.closed = False
        self._delivered: dict[str, _Binding] = {}
        self._offered: dict[str, _Binding] = {}
        self._http_acks: dict[str, asyncio.Future] = {}
        self._card_tokens: dict[str, str] = {}
        self._card_generations: dict[str, object] = {}
        self.cards = NativePromptCards(self.inputs, self._card_eligible)

    def _card_eligible(self, prompt):
        binding = self._delivered.get(prompt.id) or self._offered.get(prompt.id)
        if (binding is None or not binding.active
                or binding.source.channel not in {"telegram", "web"}
                or pending_key(binding.source) != prompt.key or not self._allowed(binding.source)):
            return False
        if prompt.id in self._card_generations:
            adapter = (getattr(self.orch, "channels", None) or {}).get(binding.source.channel)
            if (not getattr(adapter, "_running", False)
                    or self._card_generations[prompt.id]
                    is not getattr(adapter, "_pending_callback_generation", None)):
                return False
        if prompt.kind in OWNER_PROMPTS and binding.source.channel == "web":
            return binding.http_poll and prompt.kind in binding.answers and binding.owner_now()
        if prompt.kind == "secret":
            # Only the owner's own HTTP poll turn (a terminal, or any client that
            # polls) may be asked for a secret; no chat channel ever carries one.
            return binding.source.channel == "web" and binding.http_poll and binding.owner_now()
        return (prompt.kind != "confirmation" or self.orch._channel_principal(
            binding.source.channel, binding.source.sender, binding.delivery.get("chat_id")).admin)

    async def _deliver(self, prompt, binding, text):
        """Bind native callbacks only after a strict transport receipt; else use text."""
        if binding.source.channel == "web":
            if binding.http_poll:
                self._offered[prompt.id] = binding
                ack = asyncio.get_running_loop().create_future()
                self._http_acks[prompt.id] = ack
                give_up = time.monotonic() + UNREAD_SECONDS
                while not ack.done():
                    if time.monotonic() >= give_up:
                        binding.unread = True
                        return False
                    candidate = self.inputs.pending(prompt.key, prompt.kind)
                    if (candidate is None or candidate.id != prompt.id
                            or not binding.active or not self._allowed(binding.source)):
                        return False
                    await asyncio.wait({ack}, timeout=0.5)
                return not ack.cancelled() and ack.result() is True
            if prompt.kind != "clarify":
                return False  # The HUD's event stream renders questions only.
            sent = await binding.http_send({
                "type": "clarify", "id": prompt.id, "question": prompt.question,
                "choices": list(prompt.choices or ()), "multi_select": prompt.multi_select,
            })
            if sent is True and binding.active and self._allowed(binding.source):
                self._delivered[prompt.id] = binding
                return True
            return False
        if binding.source.channel != "telegram":
            return False
        from .manager import CardAttempt

        attempt = CardAttempt()
        send_card = getattr(self.orch.channel_manager, "send_pending_card", None)
        offer = None
        if callable(send_card):
            self._offered[prompt.id] = binding
            adapter = (getattr(self.orch, "channels", None) or {}).get("telegram")
            generation = getattr(adapter, "_pending_callback_generation", None)
            try:
                offer = self.cards.register(prompt)
                # An alternate/uninstrumented manager cannot prove a missing
                # receipt was never sent. The real manager replaces this
                # conservative state with its captured transport outcome.
                attempt.disposition = "unknown"
                receipt = await send_card("telegram", text, offer.markup,
                                          attempt=attempt, **binding.delivery)
                if (generation is not None and generation
                        is getattr(adapter, "_pending_callback_generation", None)):
                    self._card_generations[prompt.id] = generation
                    if self.cards.bind(offer.token, binding.delivery.get("chat_id"), receipt,
                                       binding.delivery.get("message_thread_id")):
                        self._card_tokens[prompt.id] = offer.token
                        self._delivered[prompt.id] = binding
                        return True
            except Exception:
                self._card_generations.pop(prompt.id, None)
            finally:
                self._offered.pop(prompt.id, None)
                if offer is not None and prompt.id not in self._card_tokens:
                    self.cards.discard(offer.token)
                    self._card_generations.pop(prompt.id, None)
        if attempt.disposition in {"sent", "partial", "unknown"}:
            return False
        if not binding.active or not self._allowed(binding.source):
            return False
        try:
            sent = await self.orch.channel_manager.send(
                "telegram", EphemeralReply(text, 0), **binding.delivery, voice=False, plain=True)
        except Exception:
            return False
        if not confirmed(sent) or not binding.active or not self._allowed(binding.source):
            return False
        self._delivered[prompt.id] = binding
        return True

    async def _note_unanswered(self, prompt, binding):
        if self.inputs.out_of_time(prompt):
            from .pending_owner import note_prompt

            await note_prompt(self.orch, prompt.kind, "expired", session=binding.source.thread_id)

    def _retire(self, prompt):
        self._delivered.pop(prompt.id, None)
        self._offered.pop(prompt.id, None)
        ack = self._http_acks.pop(prompt.id, None)
        if ack is not None and not ack.done():
            ack.cancel()
        token = self._card_tokens.pop(prompt.id, None)
        if token is not None:
            self.cards.discard(token)
        self._card_generations.pop(prompt.id, None)
        self.inputs.cancel_prompt(prompt.id, prompt.key)

    def enabled(self):
        return not self.closed and self.orch.get_setting(ENABLED_SETTING, False) is True

    def _allowed(self, source):
        if source.channel == "voice":
            binding = _CURRENT.get()
            return (self.enabled() and binding is not None and binding.runtime is self and binding.active
                    and binding.source == source and binding.microphone is not None
                    and binding.microphone.live() is True)
        if not self.enabled() or pending_key(source) is None:
            return False
        if source.channel == "web":
            # Only bind_http creates this capability; channel payloads cannot
            # provide callbacks or impersonate an HTTP credential/session.
            candidates = chain((_CURRENT.get(),), self._delivered.values(), self._offered.values())
            for binding in candidates:
                if (binding is not None and binding.runtime is self and binding.active
                        and binding.source == source and (callable(binding.http_send) or binding.http_poll)
                        and callable(binding.http_current)):
                    try:
                        return binding.http_current() is True
                    except Exception:
                        return False
            return False
        adapter = (getattr(self.orch, "channels", None) or {}).get(source.channel)
        if adapter is None:
            return False
        pairing = getattr(adapter, "_pairing", None) or getattr(adapter, "pairing", None)
        if pairing is None:
            return source.channel == "telegram"  # Preserve direct Telegram's legacy posture.
        try:
            return pairing.is_allowed(source.channel, str(source.sender)) is True
        except Exception:
            return False

    @contextmanager
    def bind_http(self, actor, session_id, send, current, *, poll=False, owner=None, shows=True, answers=()):
        if (not isinstance(actor, str) or len(actor) != 64
                or not isinstance(session_id, str) or not session_id
                or (not callable(send) and not (poll is True and send is None))
                or not callable(current)):
            raise ValueError("verified HTTP clarification binding required")
        source = SessionSource(channel="web", sender=actor, thread_id=session_id,
                               explicit_session_id=session_id, chat_type="private")
        binding = _Binding(self, source, {}, http_send=send, http_current=current, http_poll=poll is True,
                           http_owner=owner if callable(owner) else None, shows=shows is True,
                           answers=frozenset(answers) & OWNER_PROMPTS)
        token = _CURRENT.set(binding)
        try:
            yield
        finally:
            binding.active = False
            _CURRENT.reset(token)

    def http_questions(self, actor, *, session_id=None, offset=0, limit=20, answers=()):
        """Only poll bindings owned by this current credential can be exposed. An approval or a
        confirmation (H226) is listed only for a client that says it answers those."""
        questions = []
        for prompt_id, binding in {**self._offered, **self._delivered}.items():
            if (not binding.http_poll or binding.source.sender != actor
                    or (session_id is not None and binding.source.thread_id != session_id)
                    or not binding.active or not self._allowed(binding.source)):
                continue
            prompt = self._live_prompt(binding, prompt_id)
            if prompt is None:
                continue
            if prompt.kind in OWNER_PROMPTS and prompt.kind not in answers:
                continue
            shown = {"id": prompt.id, "session_id": binding.source.thread_id, "kind": prompt.kind,
                     "expires_in": self.inputs.seconds_left(prompt)}
            if prompt.kind != "clarify":
                if not self._card_eligible(prompt):
                    continue
                questions.append({**shown, "question": prompt.question,
                                  **({"name": prompt.secret_name} if prompt.kind == "secret" else {}),
                                  **({"task_id": prompt.task_id} if prompt.kind == "approval" else {}),
                                  **({"command": prompt.command} if prompt.kind == "confirmation" else {})})
                continue
            questions.append({**shown,
                              "question": prompt.question, "choices": list(prompt.choices or ()),
                              "multi_select": prompt.multi_select})
        return questions[offset:offset + limit], len(questions) > offset + limit

    def _live_prompt(self, binding, prompt_id):
        """The live prompt *prompt_id* if it is the oldest of its kind on *binding*."""
        active = self.inputs._active.get(prompt_id)
        if active is None or (active.kind == "confirmation" and binding.source.channel != "web"):
            return None
        prompt = self.inputs.pending(pending_key(binding.source), active.kind)
        return prompt if prompt is not None and prompt.id == prompt_id else None

    def http_prompt(self, prompt_id):
        """``(kind, conversation)`` of a delivered prompt, for the record of how it ended."""
        binding, prompt = self._delivered.get(prompt_id), self.inputs._active.get(prompt_id)
        return (prompt.kind, binding.source.thread_id) if binding is not None and prompt is not None else None

    def http_waiting(self, prompt_id) -> bool:
        """Whether a streamed question is still open, so a replayed page may show it again."""
        binding = self._delivered.get(prompt_id) or self._offered.get(prompt_id)
        return binding is not None and binding.active and self._live_prompt(binding, prompt_id) is not None

    def acknowledge_http(self, prompt_id, actor):
        """A response's completed send acknowledges this exact live offer."""
        binding = self._offered.get(prompt_id)
        if (binding is None or not binding.http_poll or binding.source.sender != actor
                or not binding.active or not self._allowed(binding.source)):
            return
        prompt = self._live_prompt(binding, prompt_id)
        ack = self._http_acks.get(prompt_id)
        if prompt is None or ack is None or ack.done():
            return
        self._delivered[prompt_id] = binding
        ack.set_result(True)

    def answer_http(self, prompt_id, actor, value, *, other=False, cancel=False, owner=False):
        binding = self._delivered.get(prompt_id)
        if (binding is None or binding.source.channel != "web"
                or binding.source.sender != actor):
            return "unavailable"
        key = pending_key(binding.source)
        prompt = self._live_prompt(binding, prompt_id)
        if prompt is None:
            return "unavailable"
        if not self._card_eligible(prompt):
            self.inputs.cancel_prompt(prompt.id, key)
            return "unavailable"
        if prompt.kind == "secret":
            # The answering request must itself be the owner's, not only the turn's.
            if owner is not True:
                return "unavailable"
            if cancel:
                return "resolved" if self.inputs.cancel_prompt(prompt.id, key) else "unavailable"
            if other or value != SECRET_STORED or not self._secret_stored(prompt.secret_name):
                return "invalid"
            return "resolved" if self.inputs.resolve(prompt.id, key, SECRET_STORED) else "invalid"
        if prompt.kind in OWNER_PROMPTS:
            if owner is not True:
                return "unavailable"
            if prompt.kind == "confirmation" and (cancel or value == "once"):
                return "resolved" if self.inputs.resolve(prompt.id, key, "cancel" if cancel else "once") else "unavailable"
            if not cancel:
                return "invalid"            # a card is decided by its own route, never by an answer here
        if cancel:
            return "resolved" if self.inputs.cancel_prompt(prompt.id, key) else "unavailable"
        if other and (not isinstance(value, str) or not value.strip() or len(value) > 16384
                      or not self.inputs.mark_other(prompt.id, key)):
            return "invalid"
        return "resolved" if self.inputs.resolve(prompt.id, key, value) else "invalid"

    @contextmanager
    def bind(self, source, delivery):
        # Only trusted transport routing metadata crosses into the tool callback.
        fields = {
            "telegram": ("chat_id", "message_thread_id"),
        }.get(source.channel, ())
        metadata = {
            key: delivery[key] for key in fields if key in delivery
        }
        binding = _Binding(self, source, metadata,
                           microphone=_MICROPHONE.get() if source.channel == "voice" else None)
        token = _CURRENT.set(binding)
        try:
            yield
        finally:
            binding.active = False
            _CURRENT.reset(token)

    def intercept(self, source, text, *, pending_only=False):
        if source.channel == "web":
            return None  # HTTP answers must cross answer_http's actor binding.
        key = pending_key(source)
        if key is None:
            return None
        if not self._allowed(source):
            self.inputs.cancel(key)
            return None
        prompt = self.inputs.pending(key)
        if prompt is None or prompt.id not in self._delivered:
            return None
        binding = self._delivered[prompt.id]
        if not binding.active:
            self.inputs.cancel(key)
            return None
        if prompt.kind == "clarify" and text.strip().casefold() in {"/cancel", "!cancel"}:
            # Cancelling this exact delivered wait is not a new model turn.
            # Resolve it before the transport queues commands behind its waiter.
            return "" if self.inputs.cancel_prompt(prompt.id, key) else None
        if prompt.kind == "confirmation" and parse_confirmation(text) is None:
            return None
        if prompt.kind == "clarify" and pending_only and parse_clarify(
            text, prompt.choices, prompt.multi_select, prompt.awaiting_text
        ).status in {"prose", "fallthrough"}:
            # A new-turn message must pass rate admission before cancelling the
            # waiting question. The early transport hook has no model fallback.
            return None
        result = self.inputs.intercept(key, text)
        if result.status == "consumed":
            return ""
        if result.status == "retry":
            return EphemeralReply(
                "Choose a listed option by number or label; the question is still waiting."
            )
        return None

    async def command(self, source, text, delivery):
        from .session_command_runtime import SessionCommandRuntime

        return await SessionCommandRuntime(self).handle(source, text, delivery)

    async def confirmation(self, command, question):
        binding = _CURRENT.get()
        if (binding is None or binding.runtime is not self or not binding.active
                or not self._allowed(binding.source)):
            return None
        prompt = self.inputs.register_confirmation(pending_key(binding.source), command, question)
        waiter = asyncio.create_task(self.inputs.wait(prompt), name="channel-command-confirmation")
        try:
            sent = await self._deliver(prompt, binding, question +
                "\nApprove Once: /approve | Always Approve: /always | Cancel: /cancel")
            if not sent:
                return None
            while not waiter.done():
                if (not binding.active or not self._allowed(binding.source)
                        or not self._card_eligible(prompt)
                        or not self.orch._channel_principal(
                            binding.source.channel, binding.source.sender,
                            binding.delivery.get("chat_id")).admin):
                    return None
                note_turn_progress()      # waiting for the owner is not a stalled turn (H061)
                await asyncio.wait({waiter}, timeout=0.5)
            answer = await waiter
            return answer.choice if answer and self._card_eligible(prompt) else None
        finally:
            self._retire(prompt)
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    async def clarify(self, args):
        if isinstance(args, dict) and "questions" in args:
            # Donor normalization runs for the whole batch before any prompt.
            normalized, error = _normalize_questions(args["questions"])
            if error:
                return {"ok": False, "reason": "invalid_clarify_args"}
            if normalized:
                if any(len(entry["question"]) > 4096
                       or (entry["id"] is not None and len(entry["id"]) > 256)
                       or any(len(c) > 16384 for c in entry["choices"] or ())
                       for entry in normalized):
                    return {"ok": False, "reason": "invalid_clarify_args"}
                responses = [{**({"id": entry["id"]} if entry["id"] else {}),
                              "question": entry["question"],
                              "choices_offered": entry["choices_offered"],
                              "user_response": ""} for entry in normalized]
                result = {"ok": True, "responses": responses}
                for entry, response in zip(normalized, responses, strict=True):
                    answer = await self._clarify_one(entry)
                    if not answer.get("ok"):
                        result.update(timed_out=True, notice=answer.get("reason", "clarify_unavailable"))
                        break
                    response["user_response"] = answer["user_response"]
                return result
        return await self._clarify_one(args)

    async def _clarify_one(self, args):
        binding = _CURRENT.get()
        if (
            binding is None
            or binding.runtime is not self
            or not binding.active
            or binding.source.channel not in {"telegram", "web", "voice"}
            or binding.unread
            or (binding.source.channel == "web"
                and ((not callable(binding.http_send) and not binding.http_poll)
                     or not callable(binding.http_current)))
            or not self._allowed(binding.source)
        ):
            return dict(UNAVAILABLE)
        if (
            not isinstance(args, dict)
            or not isinstance(args.get("question"), str)
            or type(args.get("multi_select", False)) is not bool
        ):
            return {"ok": False, "reason": "invalid_clarify_args"}
        choices = args.get("choices")
        if choices is not None:
            if not isinstance(choices, list) or any(
                not isinstance(choice, str) for choice in choices
            ):
                return {"ok": False, "reason": "invalid_clarify_args"}
            choices = [choice.strip() for choice in choices]
            if any(not _without_recommendation(choice) for choice in choices):
                return {"ok": False, "reason": "invalid_clarify_args"}
            if len(choices) >= 2 and not choices[0].casefold().endswith("(recommended)"):
                choices[0] += " (Recommended)"
        if binding.source.channel == "voice":
            return await self._ask_aloud(binding, args["question"], choices, args.get("multi_select", False))
        longest = self.orch.get_setting("agents.clarify_timeout_seconds", 3600)
        if not binding.shows:
            longest = min(longest, UNSHOWN_SECONDS) if longest and longest > 0 else UNSHOWN_SECONDS
        try:
            prompt = self.inputs.register_clarify(
                pending_key(binding.source),
                args["question"],
                choices,
                multi_select=args.get("multi_select", False),
                timeout_seconds=longest,
            )
        except (TypeError, ValueError, OverflowError, RuntimeError):
            return {"ok": False, "reason": "invalid_clarify_args"}
        waiter = asyncio.create_task(self.inputs.wait(prompt), name="channel-clarify-answer")
        text = prompt.question
        if prompt.choices:
            text += "\n" + "\n".join(
                f"{index}. {choice}" for index, choice in enumerate(prompt.choices, 1)
            )
            text += (
                "\nReply with numbers separated by commas or spaces, or option labels."
                if prompt.multi_select
                else "\nReply with an option number or label."
            )
        else:
            text += "\nType your answer."

        def current():
            candidate = self.inputs.pending(prompt.key, "clarify")
            return (
                binding.active
                and self._allowed(binding.source)
                and (binding.source.channel == "telegram" or self._card_eligible(prompt))
                and self._delivered.get(prompt.id) is binding
                and candidate is not None
                and candidate.id == prompt.id
            )

        try:
            sent = await self._deliver(prompt, binding, text)
            if sent is not True:
                return {"ok": False, "reason": "prompt_delivery_failed"}
            # A stopped or detached request cannot gain a new delivery binding.
            if (not binding.active or not self._allowed(binding.source)
                    or (binding.source.channel != "telegram" and not self._card_eligible(prompt))):
                return {"ok": False, "reason": "prompt_binding_lost"}
            self._delivered[prompt.id] = binding
            deadline = prompt.deadline or (time.monotonic() + 1_000_000_000)
            with native_human_wait_window(deadline=deadline, current=current):
                while not waiter.done():
                    if (not binding.active or not self._allowed(binding.source)
                            or (binding.source.channel != "telegram" and not self._card_eligible(prompt))):
                        return {"ok": False, "reason": "prompt_binding_lost"}
                    note_turn_progress()
                    await asyncio.wait({waiter}, timeout=0.5)
                answer = await waiter
            if answer is None:
                binding.unread = not binding.shows
                await self._note_unanswered(prompt, binding)
                return {"ok": False, "reason": "clarify_cancelled_or_timed_out"}
            return {
                "ok": True,
                "user_response": answer.value,
                "choices_offered": [
                    _without_recommendation(choice) for choice in prompt.choices or ()
                ],
                "multi_select": prompt.multi_select,
            }
        finally:
            self._retire(prompt)
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    async def _ask_aloud(self, binding, question, choices, multi_select):
        """The question of a turn that was spoken at the hub, asked and answered there (H316)."""
        longest = self.orch.get_setting("agents.clarify_timeout_seconds", 3600)
        try:
            prompt = self.inputs.register_clarify(
                ("voice", "microphone", "speaker"), question, choices, multi_select=multi_select,
                timeout_seconds=min(longest, SPOKEN_SECONDS) if longest and longest > 0 else SPOKEN_SECONDS)
        except (TypeError, ValueError, OverflowError, RuntimeError):
            return {"ok": False, "reason": "invalid_clarify_args"}
        text = "\n".join([prompt.question, *(f"{number}. {choice}"
                                             for number, choice in enumerate(prompt.choices or (), 1))])
        waiter = asyncio.create_task(self.inputs.wait(prompt), name="spoken-clarify-answer")
        asking = asyncio.create_task(binding.microphone.ask(str(sanitize_outbound(text))), name="spoken-clarify")
        try:
            with native_human_wait_window(deadline=prompt.deadline, current=lambda: self._allowed(binding.source)):
                while not waiter.done() and not asking.done():
                    if not self._allowed(binding.source):
                        return {"ok": False, "reason": "prompt_binding_lost"}
                    note_turn_progress()
                    await asyncio.wait({waiter, asking}, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
            if asking.done() and (asking.exception() is not None or asking.result() is None):
                return {"ok": False, "reason": "prompt_delivery_failed"}
            words = asking.result() if asking.done() else ""
            answer = spoken_answer(words, prompt.choices, prompt.multi_select)
            offered = [_without_recommendation(choice) for choice in prompt.choices or ()]
            if isinstance(answer, str) and answer not in offered and is_stop_phrase(words):
                await binding.microphone.end_conversation()
                return {"ok": False, "reason": "clarify_cancelled_or_timed_out"}
            if not answer or waiter.done() or (isinstance(answer, str) and answer not in offered
                                               and answer.casefold() in _SPOKEN_CANCEL):
                return {"ok": False, "reason": "clarify_cancelled_or_timed_out"}
            return {"ok": True, "user_response": answer, "choices_offered": offered,
                    "multi_select": prompt.multi_select}
        finally:
            self.inputs.cancel_prompt(prompt.id, prompt.key)
            for task in (waiter, asking):
                task.cancel()
            await asyncio.gather(waiter, asking, return_exceptions=True)

    def _secret_stored(self, name):
        broker = getattr(self.orch, "secret_broker", None)
        has = getattr(broker, "has", None)
        try:
            return callable(has) and has(name) is True
        except Exception:
            return False

    def _secret_available(self, name):
        """Held in the broker's store OR in an external vault source: a typed copy must
        never shadow a vault-held secret (review G4 m1)."""
        if self._secret_stored(name):
            return True
        broker = getattr(self.orch, "secret_broker", None)
        lookup = getattr(broker, "_safe_get", None)
        try:
            return callable(lookup) and lookup(name, external=True) is not None
        except Exception:
            return True  # unknown: do not ask the owner to overwrite it

    def _declared_secret_name(self, name):
        """A key an owner-vouched loaded skill declares as required, passable to code
        under the code-environment rules (no provider, control or hub credential name, and
        none that decides what a program loads or launches: H270)."""
        from ..code_env import grantable

        if not _SECRET_NAME.match(name) or not grantable(name):
            return False
        loader = getattr(self.orch, "skills", None)
        try:
            skills = dict(getattr(loader, "skills", {}) or {})
        except Exception:
            return False
        def declares(skill):
            try:
                return (getattr(skill, "owner_vouched", False) is True
                        and name in tuple(getattr(skill, "required_env", ()) or ()))
            except Exception:
                return False  # a skill that cannot be read declares nothing

        return any(declares(skill) for skill in skills.values())

    async def request_secret(self, args):
        """Ask the owner of this HTTP poll turn to store one named secret (H226).

        Returns the handle only. The value goes from the owner's client to the secret
        broker route and never reaches the turn, this runtime or the transcript."""
        if (not isinstance(args, dict) or not isinstance(args.get("name"), str)
                or not isinstance(args.get("reason", ""), str)):
            return {"ok": False, "reason": "invalid_secret_args"}
        name, why = args["name"].strip(), args.get("reason", "").strip()
        if not _SECRET_NAME.match(name) or len(why) > 1024:
            return {"ok": False, "reason": "invalid_secret_args"}
        # Review G4 M1: a turn that has read untrusted content (a page, an MCP result, a
        # tainted memory, an earlier answer) or that arrived from an untrusted channel
        # may not ask for a secret: the request itself could be dictated by that content.
        from ..web_tools import _turn_is_tainted

        if _turn_is_tainted():
            return {"ok": False, "reason": "secret_request_refused_tainted_turn"}
        if not self._declared_secret_name(name):
            return {"ok": False, "reason": "secret_name_not_declared"}
        binding = _CURRENT.get()
        if (binding is None or binding.runtime is not self or not binding.active
                or binding.source.channel != "web" or not binding.http_poll
                or not callable(binding.http_current) or not self._allowed(binding.source)
                or not binding.owner_now()):
            return dict(SECRET_UNAVAILABLE)
        reference = f"{{{{secret:{name}}}}}"
        if self._secret_available(name):
            # Only reachable for a declared skill key: the same answer a fresh store gives.
            return {"ok": True, "name": name, "reference": reference, "stored": True}
        from ..managed_scope import ManagedRefused, check_env_write

        try:
            check_env_write(name)
        except ManagedRefused:
            return {"ok": False, "reason": "secret_write_managed"}
        except Exception:
            return {"ok": False, "reason": "secret_write_managed"}
        try:
            prompt = self.inputs.register_secret(
                pending_key(binding.source), name,
                why or f"The current task needs the secret {name}.",
                timeout_seconds=self.orch.get_setting("agents.clarify_timeout_seconds", 3600) or 3600)
        except (TypeError, ValueError, OverflowError, RuntimeError):
            return {"ok": False, "reason": "invalid_secret_args"}
        waiter = asyncio.create_task(self.inputs.wait(prompt), name="http-secret-entry")

        def current():
            candidate = self.inputs.pending(prompt.key, "secret")
            return (binding.active and self._allowed(binding.source) and self._card_eligible(prompt)
                    and self._delivered.get(prompt.id) is binding
                    and candidate is not None and candidate.id == prompt.id)

        try:
            if await self._deliver(prompt, binding, prompt.question) is not True:
                return {"ok": False, "reason": "prompt_delivery_failed"}
            if not binding.active or not self._card_eligible(prompt):
                return {"ok": False, "reason": "prompt_binding_lost"}
            self._delivered[prompt.id] = binding
            with native_human_wait_window(deadline=prompt.deadline, current=current):
                while not waiter.done():
                    if (not binding.active or not self._allowed(binding.source)
                            or not self._card_eligible(prompt)):
                        return {"ok": False, "reason": "prompt_binding_lost"}
                    note_turn_progress()
                    await asyncio.wait({waiter}, timeout=0.5)
                answer = await waiter
            if answer is None or not self._secret_stored(name):
                await self._note_unanswered(prompt, binding)
                return {"ok": False, "reason": "secret_not_provided"}
            return {"ok": True, "name": name, "reference": reference, "stored": True}
        finally:
            self._retire(prompt)
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    def close(self):
        self.closed = True
        for ack in self._http_acks.values():
            if not ack.done():
                ack.cancel()
        self._http_acks.clear()
        self._delivered.clear()
        self._offered.clear()
        self._card_tokens.clear()
        self._card_generations.clear()
        self.cards.close()
        return self.inputs.close()


def register_clarify_tool(server, orch):
    """Both tools stay registered; the owner's switch decides at each message and each call
    whether the model has them, so it needs no restart (H316)."""
    def switched_on():
        return orch.get_setting(ENABLED_SETTING, False) is True

    async def clarify(args):
        # A same-instance channel restart retires the old runtime. Resolve at
        # call time so a registered tool cannot retain its closed prompt store.
        runtime = orch._pending_input_service()
        return await runtime.clarify(args) if runtime is not None else dict(UNAVAILABLE)

    server.register_tool(
        "clarify",
        clarify,
        gated=False,
        untrusted_output=True,
        # H399 — an interactive wait on the user: the rest of the step must not run
        # around (or ahead of) the answer it is waiting for.
        parallel_safe=False,
        visible=switched_on,
        description="Ask this conversation's user a clarification and wait for their reply.",
        input_schema={
            "type": "object",
            "properties": {
                "question": {"type": "string", "minLength": 1, "maxLength": 4096},
                "choices": {
                    "type": "array",
                    "maxItems": 4,
                    "items": {"type": "string", "minLength": 1, "maxLength": 16384},
                },
                "multi_select": {"type": "boolean"},
                "questions": {
                    "type": "array", "maxItems": 5,
                    "items": {"anyOf": [{"type": "string", "maxLength": 4096},
                                         {"type": "object"}]},
                },
            },
            "anyOf": [{"required": ["question"]}, {"required": ["questions"]}],
            "additionalProperties": False,
        },
        capability_id="tool:clarify",
        max_result_bytes=65536,
        # H325 — it asks the turn's own user and waits; it writes nothing the owner keeps.
        risk="read_only",
        rollback=RollbackContract(
            mode="none",
            description=("It sends this conversation's own user one question and waits for the "
                         "answer; it writes no state the owner keeps, so there is nothing to "
                         "roll back."),
        ),
    )

    async def request_secret(args):
        runtime = orch._pending_input_service()
        return await runtime.request_secret(args) if runtime is not None else dict(SECRET_UNAVAILABLE)

    server.register_tool(
        "request_secret",
        request_secret,
        gated=False,
        # The result is a name and a handle, never a value; it is still the owner's
        # answer arriving mid-turn, so it is read as data, like clarify's.
        untrusted_output=True,
        parallel_safe=False,
        visible=switched_on,
        description=("Ask the owner, in their terminal, to store a missing API key that an "
                     "installed skill declares as required (an upper-case environment-style name). "
                     "Refused once the turn has read untrusted content. Returns its "
                     "{{secret:NAME}} handle, never the value."),
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "pattern": r"^[A-Z][A-Z0-9_]{1,127}$"},
                "reason": {"type": "string", "maxLength": 1024},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        capability_id="tool:request_secret",
        max_result_bytes=4096,
        # H325 — the tool writes nothing; the owner stores the value through the
        # admin-guarded broker route, outside the turn.
        risk="read_only",
        rollback=RollbackContract(
            mode="none",
            description=("It asks the owner to store a secret and waits; the owner's own "
                         "client writes the secret through the broker route, so the tool "
                         "itself writes nothing to roll back."),
        ),
    )
    return True
