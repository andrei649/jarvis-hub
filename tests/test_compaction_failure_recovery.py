"""D43 and the micro-compaction page, through real turns: a summary service that is down, and
a long conversation whose older replies are folded while the user's own words stay.

The turns are ``handle_input`` on a real orchestrator with its real history on disk. The fakes
are the model (``FakeBackend.generate``) and the HTTP transport under the cloud adapter.
"""
import json
import re

import pytest

from agents.core.compaction_hold import FAILURE_PAUSE, SummaryHold
from agents.core.memory import persistence
from tests.test_h379_background_routes import hub, store  # noqa: F401

SUMMARISER = "You compress conversation context. Output only the summary."


def _prose(tag, chars=1100):
    return f"{tag} " + "plain words of a long day " * (chars // 26)


def _pieces(text):
    """Which saved messages *text* carries, one entry per time it carries them."""
    return re.findall(r"(?:ASK|REPLY)-\d+", text)


def _marks(text, name):
    return sorted({int(n) for n in re.findall(rf"{name}-(\d+)", text)})


def _long_reply(n):
    return _prose(f"REPLY-{n}") + f"END-{n}"


def _whole(text):
    """The long replies that *text* carries from the first word to the last. Without tiktoken's word list tokens are
    counted in another way, a summary has more room, and then it can keep the end of a reply; that is not a whole one."""
    return [n for n in range(1, 14) if _long_reply(n) in text]


class _Talk:
    """The conversation, and what each model request of a turn carried."""

    def __init__(self, hub, answer=lambda n: _prose(f"REPLY-{n}")):  # noqa: F811
        self.hub, self.n, self.local, self.prompts, self.up = hub, 0, [], [], True
        self.said = []

        async def generate(model, prompt, system="", max_tokens=1024, temperature=0.7):
            if system == SUMMARISER:
                self.local.append(prompt)
                if not self.up:
                    raise RuntimeError("HTTP 503 from the local server")
                return "Local summary"
            if prompt.startswith("First message (JSON string"):
                return "A title"
            self.prompts.append(prompt)
            return answer(self.n)

        hub.local.generate = generate

    @property
    def summary_requests(self):
        """Every request for a summary since the last look: cloud bodies, then local prompts."""
        seen = [json.dumps(body) for _, body in self.hub.wire] + self.local
        self.hub.wire.clear()
        self.local.clear()
        return seen

    async def turn(self, text=None, **kw):
        self.n += 1
        text = text or _prose(f"ASK-{self.n}")
        reply = await self.hub.turn(text, **kw)
        self.said += [("user", text), ("assistant", reply)]
        return self.prompts[-1].split("Context:\n", 1)[-1].split("\n\nUser: ", 1)[0]

    def saved(self):
        rows = persistence.read_snapshot_for_rewind("conv-1")[0]["turns"]
        return [(row["role"], row["content"]) for row in rows]


async def test_a_summary_service_that_fails_keeps_the_last_good_summary_and_catches_up_once(hub):  # noqa: F811
    """D43. Every route answers with a server error for several turns, then works again."""
    now = [1000.0]
    hub.orch._summary_holds = SummaryHold(clock=lambda: now[0])
    hub.choose("compression")                                    # the owner's cloud first, then the local model
    hub.reply = "Historical context: GOOD-SUMMARY"
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_summarizer=True, compression_max_tokens=1500)
    await hub.orch.memory.new_session("conv-1")
    talk = _Talk(hub)
    read = []                                                    # what the good summaries were made from
    for _ in range(4):
        await talk.turn()
    for request in talk.summary_requests:
        read += _pieces(request)
    assert read and hub.orch._ctx_summary_cache["conv-1"]["summary"] == hub.reply
    good = dict(hub.orch._ctx_summary_cache["conv-1"])

    hub.status, talk.up = 500, False
    for step in range(4):
        shown = await talk.turn()
        asked = talk.summary_requests
        assert len(asked) == (2 if step == 0 else 0), "one try of each route, then a pause"
        assert "GOOD-SUMMARY" in shown and len(shown) // 4 <= 1500
        assert hub.orch._ctx_summary_cache["conv-1"] == good

    hub.status, talk.up = 200, True
    hub.reply = "Historical context: CAUGHT-UP"
    await talk.turn()
    assert talk.summary_requests == [], "still inside the pause"
    now[0] += FAILURE_PAUSE
    shown = await talk.turn()
    asked = talk.summary_requests
    assert len(asked) == 1, "one request catches up"
    assert "GOOD-SUMMARY" in asked[0], "and builds on the last good summary"
    read += _pieces(asked[0])
    assert "CAUGHT-UP" in shown and len(shown) // 4 <= 1500

    shown = await talk.turn()
    asked = talk.summary_requests
    assert len(asked) == 1 and "CAUGHT-UP" in asked[0] and "CAUGHT-UP" in shown
    read += _pieces(asked[0])
    # From the first message a summary read to the current one: each was read by exactly one
    # good summary, also those that had left the window during the outage, or is in the prompt.
    assert len(read) == len(set(read)), "nothing was summarised twice"
    in_prompt = {piece for piece in _pieces(shown) if int(piece.split("-")[1]) < talk.n}
    assert not in_prompt & set(read)
    said = [piece for _, text in talk.said[:-2] for piece in _pieces(text)]
    assert set(said[said.index(read[0]):]) == in_prompt | set(read)
    assert talk.saved() == talk.said, "the saved conversation never changed"


async def test_a_conversation_whose_first_summary_failed_is_read_from_its_start_later(hub):  # noqa: F811
    now = [0.0]
    hub.orch._summary_holds = SummaryHold(clock=lambda: now[0])
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_summarizer=True, compression_max_tokens=1500)
    await hub.orch.memory.new_session("conv-1")
    talk = _Talk(hub)
    talk.up = False
    for _ in range(6):
        await talk.turn()
    failed = talk.summary_requests
    assert len(failed) == 1 and "conv-1" not in hub.orch._ctx_summary_cache
    talk.up = True
    now[0] += FAILURE_PAUSE
    shown = await talk.turn()
    asked = talk.summary_requests
    assert len(asked) == 1 and "Local summary" in shown
    said = [piece for _, text in talk.said[:-2] for piece in _pieces(text)]
    first = said.index(_pieces(failed[0])[0])
    assert set(said[first:]) <= set(_pieces(asked[0])) | set(_pieces(shown))


@pytest.mark.parametrize("by_model", [False, True])
async def test_a_long_conversation_folds_older_replies_and_keeps_the_users_words_and_the_recent_turns(
        hub, by_model):  # noqa: F811
    """The micro-compaction page, with ``memory.compression_micro_compact`` on."""
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_micro_compact=True, compression_summarizer=by_model,
           compression_max_tokens=2000)
    await hub.orch.memory.new_session("conv-1")
    talk = _Talk(hub, answer=_long_reply)
    asks = [f"ASK-{n}: move the {n} o'clock call. " + "Mind the detail near the end of this. " * 6 + f"LAST-{n}"
            for n in range(1, 11)]
    for text in asks:
        shown = await talk.turn(text)
    # Before the tenth request, exchange 9 is recent and exchanges 1 to 8 are older.
    assert all(text in shown for text in asks[:9]), "every message of the user, word for word"
    assert _whole(shown) == [9], "only the recent reply is whole"
    assert len(shown) // 4 < 2000
    assert shown.index(asks[0]) < shown.index(asks[7]) < shown.index(asks[8])
    if by_model:
        assert "Local summary" in shown
    else:
        assert _marks(shown, "REPLY")[0] < 9, "older replies are there in short"
    assert talk.saved() == talk.said


async def test_older_user_messages_beyond_the_limit_are_cut_and_counted_not_silently_dropped(hub):  # noqa: F811
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_micro_compact=True, compression_max_tokens=1200)
    await hub.orch.memory.new_session("conv-1")
    talk = _Talk(hub, answer=lambda n: f"REPLY-{n}")
    for n in range(12):
        shown = await talk.turn(f"ASK-{n} " + "w " * 550 + f"LAST-{n}")
    assert len(shown) // 4 <= 1200
    whole, begun = _marks(shown, "LAST"), _marks(shown, "ASK")
    assert whole[-1] == 10 and 9 in whole, "the newest messages stay whole"
    assert len(begun) > len(whole) and shown.count("[message shortened]") == len(begun) - len(whole)
    left_out = 11 - len(begun)
    assert left_out > 0 and f"[{left_out} older user messages left out for length]" in shown


@pytest.mark.parametrize("case", ["switched on late", "a message never answered"])
async def test_a_rolling_view_catches_up_with_the_older_turns_it_has_not_folded(hub, case):  # noqa: F811
    """The setting is switched on in a conversation that is already long, or the hub stopped
    once before it answered: the next reply folds everything older, not one exchange of it."""
    late = case == "switched on late"
    hub.orch.memory.conversation.persist = True
    hub.on(context_compression=True, compression_micro_compact=not late, compression_max_tokens=2000)
    await hub.orch.memory.new_session("conv-1")
    talk = _Talk(hub, answer=_long_reply)
    asks = [f"ASK-{n}: move the {n} o'clock call. LAST-{n}" for n in range(1, 13)]
    for n, text in enumerate(asks, 1):
        if n == 9 and late:
            hub.on(context_compression=True, compression_micro_compact=True, compression_max_tokens=2000)
        elif n == 6 and not late:
            await hub.orch.memory.add_turn("conv-1", "user", "Is anyone there, LOST-1?")
        shown = await talk.turn(text)
        if n >= 10:
            assert all(earlier in shown for earlier in asks[:n - 1]), "the user's messages, word for word"
            assert late or shown.count("LOST-1") == 1
            assert n - 1 in _whole(shown) and 1 not in _whole(shown)
            assert len(shown) // 4 < 2000
