# Independent outbound MCP consent proof

H554 was exercised against the official Python MCP SDK `mcp==1.22.0`, running as
a separate local server over stdio and loopback Streamable HTTP. The HTTP
trial runs twice, once with event streams and once with JSON responses.
Nerva's real `MCPServer.connect()` and
`MCPServer.call_tool()` performed the `initialize`, `tools/list`, and
`tools/call` exchanges. The SDK selected protocol `2025-06-18`. No Nerva
transport or policy method was replaced in this test.

The SDK server records each incoming tool request before argument validation
and dispatch. It flushes and syncs its own file. The test checks receipts during
the run and again after shutdown. Successful reads at both ends establish that
each connection worked. Each run produced exactly seven receipts containing
only allowed markers. No
account, external service or real charge is involved.

| Case | Nerva result | SDK receipt |
| --- | --- | --- |
| Read control | Tool response | `read` and `end` |
| Write without consent | `consent_required` | None |
| One-use consent | First call succeeds. Second returns `consent_required` | `once` only |
| Session expires | First instance succeeds. Changed `session_instance` returns `consent_required` | `session` only |
| Revoke | Call before revocation succeeds. Next returns `consent_required` | `before-revoke` only |
| Spend ceiling | Two $0.25 calls succeed. Third exceeds the $0.50 chat ceiling | `budget-one`, `budget-two` only |

Here **expires** means the session grant stops matching after a session instance
change. A grant has no time limit of its own. The budget uses configured synthetic prices.

## Turn it on for your own server

It is off until you turn it on, and a new server starts at **read-only tools**.

- On the MCP page press **add a server**, or **edit or test** beside a saved one. Set **Trust** to
  **all tools** and tick **Ask before each tool that can make changes**.
- In a terminal: `nerva mcp add NAME --command "…" --trust full --ask-before-changes`, or
  `nerva mcp edit NAME --ask-before-changes`. `nerva mcp list` says which servers ask.

Each tool that can make changes then has **Allow once**, **Allow session** and **Revoke** in the server's list
of tools on the page. Press **Allow once** before you accept the approval card, otherwise the call is
refused with `consent_required`. The server itself says which of its tools only read data, and those are not
asked about. At read-only trust all other tools are refused, with or without the switch.

Raising the trust, choosing other tools, any other edit and a restart leave the switch as it is. To turn
it off, untick it or run `nerva mcp edit NAME --no-ask-before-changes`. If the saved server list holds
something unreadable there, such as `"yes"`, the server asks. Every edit that changes something ends what you
had allowed.

## From the approval card to the server

`tests/test_h554_independent_hub.py` starts where a chat starts: the model calls a
write-capable tool, the hub queues a card, the owner answers through the HTTP route, and the
worker runs what was approved. The server needs both the card's approval and the owner's
runtime consent, and each conversation may spend $0.50. It runs against the same SDK server on
all three transports, and against a small standard-library server that needs no SDK. The last
three rows of the table run over HTTP with JSON replies and against the standard-library server.

With the Action Kernel on (`JARVIS_ACTION_KERNEL=1`) such a call is judged as a change on that server
(`mcp.mutating`), once when the model asks and once more when the approved card runs. The kernel is told
the server, its tool and the authority the card is bound to: the tool's definition, the address or
command, and your grant. A stop of that one server (`mcp:<server>`) pressed after your approval holds the
call back; `tests/test_h321_mcp_authority.py` runs both against the standard-library server.

| The owner | Nerva result | Receipt |
| --- | --- | --- |
| Approves two cards and allows the tool once | One card runs. The other fails with `consent_required` | One `once` |
| Refuses the card | It stays refused, also while a session grant exists. Accepting it later returns 409 | None |
| Answers after the time limit for requests | The card is `expired`. Accepting it returns 409 | None |
| Allows the tool for one conversation | That conversation's card runs. Another conversation's approved card fails | `session` only |
| Approves a card over the conversation's ceiling | `spend_limit_exceeded`. Another conversation still has its own budget | `own-budget` only |
| Revokes the consent after approving the card | `consent_required` | None |
| Deletes the conversation; another starts under its id | The old card and a new one fail with `consent_required` | None |
| Approves a write whose reply is lost | `mcp_write_outcome_unknown`. Nerva does not send it again | One `lost-write` |
| Revokes the server after approving the card, then reconnects it | The card fails, also with a new grant | None |

The conversation's next turn is told that a refused call failed, and that the result of a write
without a reply is unknown.

An approved card counts for the conversation that asked for it: its consent is looked up there
and its cost is added there. The hub reads that conversation from its own record of the turn that
queued the card. The card's link to that turn is signed. A card has no conversation if it came from elsewhere than the owner's web or
Telegram chat, such as a scheduled job, or if the hub was already tracking 256 cards of that
chat, or 64 of that turn. It never uses the consent or the budget of the chat the worker happens to run in: it can use only an **Allow once** given without a conversation id, and its
cost counts toward one shared total with the same ceiling. **Allow once** without a conversation
id covers one call from any conversation. Allowing a tool for an id that no conversation has
is refused with `session_not_found`, and so is a `session_instance` that is not the conversation's
current one. Grants and spend totals are held in memory: a hub restart
ends every grant and starts every total at zero.

## Run it

The CI job `mcp-independent-peer` runs these trials and the
[catalog trials](mcp-catalog-change.md) on every pull request and every push to `main`. It installs the SDK
from `tests/fixtures/mcp_sdk_peer/requirements.lock`, with hashes, into its own interpreter.

Run the proof yourself with an isolated SDK interpreter. The production Nerva
environment needs no new dependency. Run these commands in a disposable PowerShell session with the project test
environment active. Close the shell afterwards to discard the test settings.

```powershell
$scratch = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
py -3.12 -m venv (Join-Path $scratch 'sdk-venv')
$sdkPython = Join-Path $scratch 'sdk-venv/Scripts/python.exe'
& $sdkPython -m pip install --require-hashes -r tests/fixtures/mcp_sdk_peer/requirements.lock
$env:NERVA_MCP_SDK_PYTHON = $sdkPython
$env:JARVIS_HOME = Join-Path $scratch 'nerva-home'
$env:JARVIS_USER_HOME = Join-Path $scratch 'user-home'
$env:HOME = $env:JARVIS_USER_HOME
$env:USERPROFILE = $env:JARVIS_USER_HOME
$env:JARVIS_TESTING = '1'
$env:PYTHON_DOTENV_DISABLED = '1'
python -m pytest tests/test_h554_independent_hub.py tests/test_h554_independent_mcp.py -q -p no:cacheprovider
```

With `NERVA_MCP_SDK_PYTHON` unset, pytest skips the trials that need the SDK. The
HTTP fixture binds a temporary loopback port and enables the HTTP client for
that test only. Other H554 tests cover an Action Kernel denial and an approval
queue that cannot take the card. In the hub trial the model's call is made
directly, without a language model; the next section has one. Hostile server isolation, remote TLS and live paid providers remain
outside the trial.

## The same rules through a running hub, after a restart

`tests/test_sw04_trust_rehearsal.py` starts the hub a person runs, on a throwaway
profile, with a model and a small standard-library MCP server on the same machine.
It needs no SDK and runs with the other tests. The server writes each `tools/call`
it receives to its own file.

A server with trust `full` and `require_tool_consent` needs two answers from the
owner for each write that the model asks for in a chat: the approval card, and
**Allow once** on the MCP page. The card alone sends nothing: the task ends with
`consent_required`.

| Step | Server's file |
| --- | --- |
| The model reads | The read |
| The model asks for a write. The owner rejects the card | No new line |
| The model asks for another write. The owner accepts the card and allows the tool once | That write |
| The owner allows one more call, then revokes it. The hub starts again | No new line |
| The model asks for both writes again. The owner accepts both cards and one left from before the restart | No new line |

Consent is kept in memory. After a restart the MCP page counts no permission, also
none that was given and not used.
