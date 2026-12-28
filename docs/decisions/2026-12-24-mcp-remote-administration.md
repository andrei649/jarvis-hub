# Decision: Nerva is not administered over MCP (H651)

**Date:** 2026-12-24 · **Status:** decided with the contract of H651, not built; the owner can reopen it ·
**Revisit when:** one owner runs several hubs and the desktop's Gateways page is not enough for them.

## What Hermes offers

Hermes Cloud has an MCP server through which an assistant creates, starts, stops and configures remote agent
instances in natural language.

## What was decided

The contract of H651 keeps MCP in both directions and leaves this part out: "Skip the cloud-instance-management MCP
entirely: Nerva has no fleet to manage and building the MCP surface first would put the cart before that decision."
This page records it apart from the rest, as the audit of 2026-12-08 asked, and what it means for a program
that connects:

1. **No tool administers the hub.** A program is offered `ask_<agent>`. With the two environment switches it can
   also read four things and save a memory. An owner token (`mcp:owner`, only from `POST /api/mcp/token`) can
   also list conversations and answer reversible approval cards. None of these changes a setting, a server, a
   token, a key, an agent, an update or the emergency stop.
2. **Nor does a question.** A program with an ordinary token speaks as a guest, so `/pause`, `/model`,
   `/restart` and the other owner commands are refused when they come as the text of a question, and so is a
   plain request to start, load or unload a local model. A program
   that is handed the owner's own credential or an owner token speaks as the owner, as anyone holding it does;
   neither the page nor `nerva mcp inbound` hands one out. The same holds for any program on the hub's computer
   once the owner stops asking for a token of its own on a hub that has no owner token.
3. **It cannot let itself in.** The switch, the agents offered and the tokens are changed only with the
   owner's credential, on the MCP page, with `nerva mcp inbound` or in the settings.

*2026-12-28 (H558, H559):* two narrower kinds of token exist now, and the page and `nerva mcp inbound` do make them:
`mcp:read` opens the four reads alone, `mcp:events` tells that a card waits or a conversation went on. Neither asks an
agent, answers a card or changes anything, so the three points above stand.

## Why

- There is one owner and mostly one hub. Several hubs are started and updated from the desktop's Gateways page,
  where a person presses the button and sees which hub it is ([GATEWAYS.md](../GATEWAYS.md)).
- The programs that connect mostly run a cloud model that reads web pages and files. An instruction hidden
  in one of those must not be able to stop, reconfigure or open a hub.

## What would change it

A named need, with an answer to: which acts, on which hub, and how the owner approves each one. Such a tool
would go through the Action Kernel and the approval queue as every other change does.

Tested in `tests/test_h651_mcp_independent_clients.py`.
