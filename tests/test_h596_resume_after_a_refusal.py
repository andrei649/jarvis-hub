"""H596: a tool has already acted when the provider refuses the next request of the same turn.

An account that is out of credit, over its limit or not accepted hands the request on to the next account, and the
turn ends as if nothing had happened: the tool acted once. An outage asks no other account, and says so. No account
learns another one's name or key.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tests.key_pool_world import MODELS, key, world  # noqa: F401

PROVIDERS = ("anthropic", "gemini", "deepseek")


def tool_call(provider: str) -> dict:
    """The provider's first answer: it wants the tool."""
    if provider == "anthropic":
        return {"content": [{"type": "tool_use", "id": "call_1", "name": "pay", "input": {"value": "7"}}], "stop_reason": "tool_use"}
    if provider == "gemini":
        return {"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "pay", "args": {"value": "7"}}}]},
                                "finishReason": "STOP"}]}
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "pay", "arguments": '{"value": "7"}'}}]}}]}


class Turn:
    """One turn of the tool loop with two accounts, where the first one stops answering once the tool has acted."""

    def __init__(self, world, provider: str, refusal) -> None:  # noqa: F811
        from agents.core.agent_runtime import AgentToolRuntime
        from agents.core.tool_rpc import ToolRPCServer

        self.world, self.provider, self.paid = world, provider, []
        self.one, self.two = key("first", provider), key("second", provider)
        if provider not in ("anthropic", "gemini"):
            world.choose(provider)
        world.start()
        extra = {"acknowledge_training": True} if provider == "gemini" else {}
        self.ids = [world.add(provider, value, **extra) for value in (self.one, self.two)]
        server = ToolRPCServer()

        async def pay(args):
            self.paid.append(args["value"])
            world.wire.fail[self.one] = refusal
            return {"paid": args["value"]}

        server.register_tool("pay", pay, gated=False, input_schema={
            "type": "object", "properties": {"value": {"type": "string"}}})
        plain = world.wire._body
        world.wire._body = lambda request: {"json": tool_call(provider)} if not self.paid else plain(request)
        self.reply = str(asyncio.run(AgentToolRuntime(server, enabled=lambda: True).run(
            agent_id="athena", backend=world.backend(provider), model=MODELS[provider], prompt="pay seven")))


@pytest.mark.parametrize("status,reason", [(401, "rejected"), (402, "billing"), (429, "rate_limit")])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_refusal_after_the_tool_acted_goes_on_with_the_next_account(world, provider, status, reason):  # noqa: F811
    turn = Turn(world, provider, status)
    assert turn.paid == ["7"] and "hi" in turn.reply
    assert world.wire.keys == [turn.one, turn.one, turn.two]
    refused, resent = world.wire.sent[1:]
    assert (refused.url, json.loads(refused.content)) == (resent.url, json.loads(resent.content))   # the same request
    assert turn.one not in f"{resent.url}{resent.headers}{resent.content}{turn.reply}"
    row = next(r for r in world.pool(provider)["profiles"] if r["key_id"] == turn.ids[0])
    assert (row["state"], row["reason"]) != ("ready", "") and row["reason"] == reason
    # The next question starts on the account that works.
    world.ask(provider)
    assert world.wire.keys[-1] == turn.two


@pytest.mark.parametrize("outage", [503, httpx.ConnectError])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_an_outage_after_the_tool_acted_asks_no_other_account_and_acts_no_second_time(world, provider, outage):  # noqa: F811
    turn = Turn(world, provider, outage)
    assert turn.paid == ["7"] and turn.two not in world.wire.keys
    assert "hi" not in turn.reply.split() and turn.one not in turn.reply and turn.two not in turn.reply
    # The same account answers again when the outage is over; it was not put to rest.
    world.wire.fail.clear()
    world.ask(provider)
    assert world.wire.keys[-1] == turn.one
