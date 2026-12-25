"""H363: the repeated part of a Claude request is paid at the cached-input rate, and what Nerva
says it cost is what the provider's own counters come to.

``Anthropic`` below stands in for the provider. It keeps a prompt cache by the published rules
(a prefix ends at a ``cache_control`` mark, any changed byte before it is another prefix, nothing
shorter than the model's minimum is kept) and writes its own invoice at the published prices, so
no figure of Nerva's is compared with itself.
"""
import hashlib
import json

import httpx
import pytest

from agents.core import cost_tracker, settings_db
from agents.core.llm import selection_proof
from tests import test_h374_provider_chain as chain
from tests.test_h374_provider_chain import CLAUDE, claude_stream

hub, booted = chain.hub, chain.booted
RECORD, REPORT = cost_tracker.record, cost_tracker.daily_report
#: USD per million tokens of claude-sonnet-4-6: input, output, cache read, five-minute cache write.
INPUT, OUTPUT, READ, WRITE = 3.0, 15.0, 0.30, 3.75
SMALLEST = 1024
PROOF = "/api/admin/integrations/proof"


class Anthropic:
    """The provider's side of the wire: its cache, its counters and its invoice."""

    def __init__(self):
        self.kept, self.counters, self.calls = set(), [], []
        self.caches, self.silent, self.spoil = True, False, False

    def _count(self, body):
        blocks = [*body.get("tools", [])]
        system = body.get("system") or []
        blocks += [{"type": "text", "text": system}] if isinstance(system, str) else system
        for message in body["messages"]:
            content = message["content"]
            for block in [{"type": "text", "text": content}] if isinstance(content, str) else content:
                blocks.append({**block, "role": message["role"]})
        marks = [index for index, block in enumerate(blocks) if "cache_control" in block]
        assert len(marks) <= 4, "Anthropic refuses a fifth mark"
        digest, sizes, names, total = hashlib.sha256(), [], [], 0
        for block in blocks:
            text = json.dumps({k: v for k, v in block.items() if k != "cache_control"}, sort_keys=True)
            digest.update(text.encode())
            total += len(text) // 4 + 1
            sizes.append(total)
            names.append(digest.hexdigest())
        ends = [i for i in marks if sizes[i] >= SMALLEST] if self.caches else []
        found = max((i for end in ends for i in range(max(0, end - 20), end + 1) if names[i] in self.kept), default=None)
        read = sizes[found] if found is not None else 0
        wrote = max(0, sizes[ends[-1]] - read) if ends else 0
        self.kept |= {names[i] for i in ends}
        if self.spoil:
            self.kept.clear()
        return {"input_tokens": total - read - wrote, "cache_read_input_tokens": read,
                "cache_creation_input_tokens": wrote, "output_tokens": 7}

    def __call__(self, row):
        usage = self._count(row.body)
        self.counters.append(usage)
        text, call = "paid answer", self.calls.pop(0) if self.calls else None
        if self.silent:
            usage = {key: usage[key] for key in ("input_tokens", "output_tokens")}
        if row.stream:
            block, delta = (({"type": "tool_use", "id": call, "name": "stamp", "input": {}},
                             {"type": "input_json_delta", "partial_json": "{}"}) if call else
                            ({"type": "text", "text": ""}, {"type": "text_delta", "text": text}))
            return claude_stream(
                {"type": "message_start", "message": {"usage": {**usage, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": block},
                {"type": "content_block_delta", "index": 0, "delta": delta},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use" if call else "end_turn"},
                 "usage": {"output_tokens": usage["output_tokens"]}},
                {"type": "message_stop"})
        content = [{"type": "tool_use", "id": call, "name": "stamp", "input": {}}] if call else [
            {"type": "text", "text": text}]
        return httpx.Response(200, json={"content": content, "stop_reason": "tool_use" if call else "end_turn",
                                         "usage": usage})

    def invoice(self, *counters):
        return sum(c["input_tokens"] * INPUT + c["output_tokens"] * OUTPUT + c["cache_read_input_tokens"] * READ
                   + c["cache_creation_input_tokens"] * WRITE for c in counters or self.counters) / 1_000_000

    def uncached(self, *counters):
        return sum((c["input_tokens"] + c["cache_read_input_tokens"] + c["cache_creation_input_tokens"]) * INPUT
                   + c["output_tokens"] * OUTPUT for c in counters or self.counters) / 1_000_000


@pytest.fixture
def claude(hub, monkeypatch):  # noqa: F811
    """The provider, with the real daily ledger behind the hub."""
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()
    hub.answers["anthropic"] = provider = Anthropic()
    yield provider
    cost_tracker.reset()


def day():
    """What the daily cost page has for the Claude model today."""
    report = cost_tracker.daily_report()
    row, = [row for row in report["rows"] if row["model"] == CLAUDE]
    assert row["unpriced_calls"] == 0 and report["today_usd"] == pytest.approx(row["cost_usd"])
    return row


def same_as_invoice(row, claude):
    prompts = [c["input_tokens"] + c["cache_read_input_tokens"] + c["cache_creation_input_tokens"]
               for c in claude.counters]
    assert row["cost_usd"] == pytest.approx(claude.invoice(), abs=1e-5)
    assert (row["input_tokens"], row["output_tokens"], row["provider_usage_calls"]) == (
        sum(prompts), sum(c["output_tokens"] for c in claude.counters), row["calls"])
    assert row.get("cache_read_tokens", 0) == sum(c["cache_read_input_tokens"] for c in claude.counters)
    assert row.get("cache_write_tokens", 0) == sum(c["cache_creation_input_tokens"] for c in claude.counters)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_repeated_chat_turn_is_billed_what_the_providers_counters_come_to(hub, claude, path):
    first, second = await hub.ask(path=path), await hub.ask(path=path)
    wrote, read = claude.counters
    assert wrote["cache_creation_input_tokens"] > SMALLEST and wrote["cache_read_input_tokens"] == 0
    assert read["cache_read_input_tokens"] == wrote["cache_creation_input_tokens"]
    assert read["cache_creation_input_tokens"] == 0
    # The receipt under each reply: the first one paid to fill the cache, and says how much.
    for reply, counted in ((first, wrote), (second, read)):
        receipt = reply["reply_usage"]
        assert receipt["cost_basis"] == "price_table"
        assert receipt["estimated_cost_usd"] == pytest.approx(claude.invoice(counted))
        assert receipt["cache_read_tokens"] == counted["cache_read_input_tokens"]
    assert claude.invoice(wrote) > claude.uncached(wrote) and claude.invoice(read) < claude.uncached(read) / 2
    # The daily ledger, which the spending limit reads, has the same amount and the same counts.
    same_as_invoice(day(), claude)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_tool_loop_reads_the_rounds_before_from_the_cache_and_the_ledger_agrees(hub, claude, path):
    effect = []
    hub.tools(effect)
    claude.calls = ["a", "b", "c"]
    assert (await hub.ask(path=path))["said"] == "paid answer" and len(effect) == 3
    assert {row.stream for row in hub.sent} == {path.endswith("stream")}
    one, two, three, four = claude.counters
    # The first round's words are not marked: a plain answer would never read them again.
    assert "cache_control" not in json.dumps(hub.sent[0].body["messages"])
    fixed = one["cache_creation_input_tokens"]
    assert two["cache_read_input_tokens"] == fixed and two["cache_creation_input_tokens"] > 0
    # From then on a round pays in full for nothing it sent before: only the new part is new.
    assert three["cache_read_input_tokens"] == fixed + two["cache_creation_input_tokens"]
    assert four["cache_read_input_tokens"] == three["cache_read_input_tokens"] + three["cache_creation_input_tokens"]
    assert [c["input_tokens"] for c in (two, three, four)] == [0, 0, 0]
    same_as_invoice(day(), claude)


async def test_a_changed_transcript_is_a_miss_and_is_billed_as_one(hub, claude):
    hub.tools([])
    claude.calls, claude.spoil = ["a", "b"], True
    await hub.ask()
    assert [c["cache_read_input_tokens"] for c in claude.counters] == [0, 0, 0]
    row = day()
    same_as_invoice(row, claude)
    assert row["cost_usd"] > claude.uncached() and "cache_read_tokens" not in row


async def test_the_spending_limit_counts_the_discount_and_the_price_of_filling_the_cache(hub, claude):
    await hub.ask()
    await hub.ask()
    # The limit has room for one more request and no more (H370 sets its highest price aside), so
    # the next turn only goes when the two before it count at what they really cost.
    settings_db.put_category("llm", {"daily_cost_cap_usd": claude.uncached()})
    assert "daily cloud limit" in chain.notices(await hub.ask())
    from agents.core.llm import cloud_ledger
    saved = claude.uncached() - claude.invoice()
    assert saved > 0
    settings_db.put_category("llm", {
        "daily_cost_cap_usd": claude.invoice() + cloud_ledger.standing()["short_usd"] + saved / 2})
    hub.sent.clear()
    assert (await hub.ask())["said"] == "paid answer" and hub.wires() == [("anthropic", CLAUDE)]


# ── the owner's check of a repeated call ─────────────────────────────────────────

@pytest.fixture
def page(hub, claude, monkeypatch):
    """The Integrations page's own requests."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic")
    selection_proof._LAST.clear()

    async def call(method, path, **kwargs):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app, client=("127.0.0.1", 43133)),
                                     base_url="http://127.0.0.1:8080") as http:
            return await http.request(method, path, headers={
                "X-Admin-Token": "owner-value", "Origin": "http://127.0.0.1:8080",
                "Sec-Fetch-Site": "same-origin"}, **kwargs)

    yield call
    selection_proof._LAST.clear()


async def check(page, route="anthropic", status=200):
    answer = await page("POST", PROOF, json={"route": route, "cache": True})
    assert answer.status_code == status, answer.text
    return answer.json()["proof"] if status == 200 else answer.json()


async def test_the_check_sends_one_text_twice_and_sets_the_bill_against_the_providers_counters(hub, claude, page):
    proof = await check(page)
    assert (proof["ok"], proof["verdict"], proof["sent"]) == (True, "cached", 2), proof
    first, second = hub.sent
    assert first.body == second.body and "PRIVATE_EARLIER_TURN" not in json.dumps(first.body)
    wrote, read = claude.counters
    assert read["cache_read_input_tokens"] == wrote["cache_creation_input_tokens"] > 4096
    for shown, counted in zip(proof["calls"], claude.counters, strict=True):
        assert (shown["input_tokens"], shown["cache_read_tokens"], shown["cache_write_tokens"],
                shown["output_tokens"]) == (counted["input_tokens"], counted["cache_read_input_tokens"],
                                            counted["cache_creation_input_tokens"], counted["output_tokens"])
        assert shown["metered_usd"] == pytest.approx(claude.invoice(counted))
    assert proof["cost_usd"] == pytest.approx(claude.invoice())
    for figure in (f"{read['cache_read_input_tokens']} of the", f"${claude.invoice():.6f}", f"${claude.uncached():.6f}"):
        assert figure in proof["message"], proof["message"]
    same_as_invoice(day(), claude)
    # The page keeps it, beside the test message's own result, and a second check starts from nothing.
    row, = [row for row in (await page("GET", "/api/admin/integrations")).json()["in_use"] if row["id"] == "anthropic"]
    assert (row["caches"], row["last_cache_check"]["verdict"], row["last_proof"]) == (True, "cached", None)
    assert (await check(page))["verdict"] == "cached"
    assert claude.counters[2]["cache_read_input_tokens"] == 0


async def test_the_check_says_so_when_the_discount_is_not_given_or_cannot_be_seen(hub, claude, page, monkeypatch):
    claude.caches = False
    proof = await check(page)
    assert (proof["ok"], proof["verdict"]) == (False, "not_cached") and "paid in full" in proof["message"], proof
    claude.caches, claude.spoil = True, True
    proof = await check(page)
    assert (proof["ok"], proof["verdict"]) == (False, "read_again") and "read only 0 of them" in proof["message"], proof
    claude.spoil, claude.silent = False, True
    proof = await check(page)
    assert (proof["ok"], proof["verdict"]) == (False, "not_counted"), proof
    claude.silent = False
    # A cost meter that bills the tokens it was told were cached in full is caught.
    monkeypatch.setattr(cost_tracker, "record", lambda *a, requests=(), **kw: RECORD(*a, **kw))
    proof = await check(page)
    assert (proof["ok"], proof["verdict"]) == (False, "other_bill") and "cost meter took" in proof["message"], proof


async def test_a_failed_first_request_ends_the_check_and_an_unmarked_route_is_not_asked(hub, claude, page):
    hub.answers["anthropic"] = 401
    proof = await check(page)
    assert (proof["ok"], proof["verdict"], proof["sent"], proof["calls"]) == (False, "auth", 1, []), proof
    hub.sent.clear()
    refused = await check(page, "local", 409)
    assert refused["error"] == "no_caching" and hub.sent == []
    settings_db.put_category("llm", {"daily_cost_cap_usd": 0.000001})
    await cost_a_little()
    assert (await check(page, status=409))["error"] == "not_allowed" and hub.sent == []


async def cost_a_little():
    cost_tracker.record("steve", 1000, 0, model=CLAUDE, route="claude", endpoint="anthropic")


# ── prices nobody recorded, and rows written before ──────────────────────────────

def test_a_cache_write_at_a_vendor_without_a_known_rate_is_not_called_fully_priced(claude):
    write = ((1000, 0, 0, 800),)
    known = cost_tracker.record("a", 1000, 0, model=CLAUDE, route="claude", endpoint="anthropic", requests=write)
    assert (known["priced"], known["cost_usd"]) == (True, pytest.approx((200 * INPUT + 800 * WRITE) / 1e6))
    other = cost_tracker.record("a", 1000, 0, model="gpt-5", route="cloud", requests=write)
    assert (other["priced"], other["cost_usd"]) == (False, pytest.approx(1000 * 1.25 / 1e6))
    # The owner's own endpoint has one declared rate for every input token.
    named = cost_tracker.record("a", 1000, 0, model="m", route="cloud", endpoint=("custom:x", {"input": 2.0, "output": 4.0}),
                                requests=((1000, 0, 500, 500),))
    assert (named["priced"], named["cost_usd"]) == (True, pytest.approx(0.002))


def test_a_cache_write_without_a_known_rate_holds_the_daily_limit(claude):
    """Tencent TokenPlan answers on the same wire; the model list has no price for what it stores."""
    from types import SimpleNamespace

    from agents.core.llm import cloud_spend

    router = SimpleNamespace(_daily_cost_cap=5)
    settings_db.put_category("llm", {"daily_cost_cap_usd": 5})

    def paid(requests):
        return cost_tracker.record("a", 2000, 0, model="minimax-m4", route="cloud", endpoint="tencent-tokenplan",
                                   requests=requests)["priced"]

    assert paid(((2000, 0, 1500, 0),)) and cloud_spend.blocked(router) == ""
    assert not paid(((2000, 0, 0, 1500),)) and "no known price" in cloud_spend.blocked(router)


def test_a_long_request_is_read_and_written_at_the_prices_of_its_own_size(claude):
    """claude-haiku-4-5's successor asks five times as much above 100,000 tokens."""
    for prompt, paid_in, cached in ((100_000, 0.1, 0.01), (100_001, 0.5, 0.05)):
        call = cost_tracker.record("a", prompt, 0, model="claude-haiku-5-5", route="claude", endpoint="anthropic",
                                   requests=((prompt, 0, 60_000, 40_000),))
        assert call["cost_usd"] == pytest.approx(
            ((prompt - 100_000) * paid_in + 60_000 * cached + 40_000 * paid_in * 1.25) / 1e6), prompt
