# Using MCP with Nerva

MCP is a common way for programs to offer tools to each other. Nerva uses it in both directions:

- **Out:** you connect a tool server (files, a tracker, a calendar), and an agent can call its tools in a chat.
- **In:** you let another program, such as an editor or a desktop assistant, put questions to Nerva's agents.

This page says when to use it and takes you through both. Every field, refusal and limit is in
[MCP_CATALOG.md](MCP_CATALOG.md).

## When to use it

| You want | Use |
| --- | --- |
| Tools of a service that has an MCP server | Connect that server (this page) |
| A written procedure the agent follows | A skill ([SKILL_AUTHORING.md](SKILL_AUTHORING.md)) |
| Something Nerva already does: web search, mail, calendar, files | Nothing; a second way to do it only makes the model choose |
| Your editor to talk to Nerva as its agent | [ACP_EDITORS.md](ACP_EDITORS.md) |
| Another program to ask Nerva's agents a question | [Let other programs ask Nerva](#let-other-programs-ask-nerva) |
| A program that tells you when a card waits | [Follow approvals](#follow-approvals-and-answer-them-from-an-editor) |
| A chat app that speaks the OpenAI API to use Nerva | [OPENAI_COMPATIBLE_API.md](OPENAI_COMPATIBLE_API.md) |

An agent can only call tools while the tool loop is on, which it is not on a fresh install:
`nerva config set llm.tool_loop_enabled on`. The model must be able to call tools.

## Connect a server, and choose its tools at once

Take a server from the catalog (`nerva mcp catalog`, then `nerva mcp install NAME`), or add your own:

```sh
nerva mcp add NAME --command "PROGRAM ARGUMENTS"     # a program on the hub's computer
nerva mcp add NAME --url https://host/mcp            # a remote one; the hub needs JARVIS_MCP_HTTP_CLIENT=1
```

Both start or call the server once, list its tools and ask which ones to take. Nothing is saved before you
choose. On the desktop it is Connect → **MCP servers** → **add a server**.

**Take few tools.** Each one you take is described to the model in every prompt. That costs tokens and makes it
choose worse. The list shows the cost of each. What you did not take stays hidden, also when the server adds
more later. `nerva mcp choose NAME` changes the choice.

A new server is at **read-only** trust: only tools the server marks as read-only can be called. The server says so
itself, so connect servers you trust.

### Servers from a file

A computer you set up from files can carry its server list in the administrator's `config.yaml`, under
`mcp: servers:` ([CONFIGURATION.md](CONFIGURATION.md)). That list then holds as it is: the page and `nerva mcp`
refuse to change it. Without that file, `nerva config set mcp.servers '[…]'` writes the same list, without a look at
the tools first; `/reload_mcp` in a chat loads it. Keys never go in either; they are typed with `--secret`.

## Four patterns

1. **Read something on this computer.** A local server, read-only trust, two or three tools. It needs no account.
   The [tutorial](#tutorial-a-server-of-your-own-from-start-to-finish) is this one.
2. **Use an online service with a sign-in.** Install it from the catalog and press **sign in** (or
   `nerva mcp login NAME`). Nerva keeps the sign-in and sends it to that server only.
3. **Use a service with a key.** Give the key by name with `--secret NAME`; you are asked for its value. A local
   server is not handed a real key as it is. [MCP_CATALOG.md](MCP_CATALOG.md#installing), step 3, has the two ways to
   let it use one.
4. **Let it change things, with your word each time.** `--trust full` lets the tools that make changes be called,
   and each such call waits for your approval. Add `--ask-before-changes` and it also needs **Allow once** or
   **Allow session** on the MCP page first ([how that works](mcp-independent-consent.md#turn-it-on-for-your-own-server)).

## Tutorial: a server of your own, from start to finish

Save this as `notes_server.py`. It offers the text files of one folder, and needs only Python.

```python
import json
import sys
from pathlib import Path

folder = Path(sys.argv[1])
text = {"type": "object", "properties": {"name": {"type": "string"}, "text": {"type": "string"}}}
TOOLS = [
    {"name": "list_notes", "description": "Names of the notes.", "inputSchema": {"type": "object"},
     "annotations": {"readOnlyHint": True}},
    {"name": "read_note", "description": "One note, by name.", "inputSchema": text,
     "annotations": {"readOnlyHint": True}},
    {"name": "add_note", "description": "Writes a new note.", "inputSchema": text},
]


def call(tool, given):
    if tool == "list_notes":
        return "\n".join(sorted(path.name for path in folder.glob("*.txt")))
    note = folder / Path(given["name"]).name          # a name, never a path out of the folder
    if tool == "read_note":
        return note.read_text(encoding="utf-8")
    with note.open("x", encoding="utf-8") as new:     # "x": never over a note that is there
        new.write(given["text"])
    return f"wrote {note.name}"


for line in sys.stdin:
    asked = json.loads(line)
    if "id" not in asked:
        continue
    method, given = asked["method"], asked.get("params") or {}
    reply = {"jsonrpc": "2.0", "id": asked["id"], "result": {}}
    if method == "initialize":
        reply["result"] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                           "serverInfo": {"name": "notes", "version": "1"}}
    elif method == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            said, failed = call(given["name"], given.get("arguments") or {}), False
        except (OSError, KeyError) as problem:
            said, failed = str(problem), True
        reply["result"] = {"content": [{"type": "text", "text": said}], "isError": failed}
    print(json.dumps(reply), flush=True)
```

Make a folder with a note or two in it. Then, with your own full paths (on Windows `py` in place of `python3`):

```sh
nerva mcp add notes --command "python3 /path/to/notes_server.py /path/to/notes" --tools list_notes,read_note
nerva mcp test notes
nerva mcp list
```

`add` shows three tools and takes two. Ask in a chat: *Which notes do I have, and what does the first one say?* The
answer comes from your files, and the tool calls are shown with it.

Now let it write, but only when you say so:

```sh
nerva mcp choose notes --tools list_notes,read_note,add_note --trust full
nerva mcp edit notes --ask-before-changes
```

Ask it to write a note. An approval card waits for you. Press **Allow once** for `add_note` on the MCP page, then
accept the card. The second try needs both again.

When you are done:

```sh
nerva mcp remove notes
nerva mcp list
```

The program is stopped, its keys are deleted, and no chat is offered its tools any more. The notes stay.

## Let other programs ask Nerva

Off until you turn it on. On the desktop: **MCP Servers** → **Let other programs ask Nerva**. In a terminal:

```sh
nerva mcp inbound on --agents jarvis     # or --all-agents
nerva mcp inbound token my-editor        # prints what to type into that program
nerva mcp inbound                        # on or off, which agents, who holds a token
nerva mcp inbound revoke ID              # out from its next request on
nerva mcp inbound off                    # everybody out
```

`token` prints two forms with the token in them. A program that takes an address uses the first. One that only starts
commands, such as Claude Desktop, runs `scripts/nerva_mcp_stdio.py` on the hub's own computer with the second. The
hub keeps no copy of the token. It lasts 30 days, or `--days` up to 90.

**What it gets.** One tool for each agent, `ask_jarvis` and so on, which answers a question. It speaks as a guest: it has a
conversation of its own, does not read yours, and commands such as `/pause` or `/model` are refused. There is
no tool to change settings, servers, tokens or approvals, and none is planned
([decision](decisions/2026-12-24-mcp-remote-administration.md)).

**Where the answer goes.** To that program, which may send it to a cloud model. For that reason `frigga`, `ultron` and
`howard`, which work on this machine only, are not offered until you name them yourself.

**A token belongs to one address.** Made at `http://127.0.0.1:8080`, it is refused at `http://localhost:8080`. Use the
address that was printed with it.

**From another computer** a program can ask once the hub can be reached there ([PHONE_ACCESS.md](PHONE_ACCESS.md)). Make its
token at the address it will use: open the MCP page there, or set `NERVA_HUB_URL` to it for the command. Never send a
token over plain `http` outside your own network.

**A token for less.** `--may events` makes one for a program that only watches, and `--may read` one that reads the
four things below. Neither can ask an agent. On the MCP page, choose it beside the program's name.

Two settings of the hub's environment add tools: `JARVIS_MCP_ROUTE_TOOLS=1` lets these programs also read the hub's status,
dashboard, memory search and code index, and `JARVIS_MCP_MUTATING_TOOLS=1` on top of it lets them save to memory. Leave
both off unless you need them: the first shows your memory to every program with a token, except one that may only
hear of events.

### Follow approvals and answer them from an editor

With `JARVIS_MCP_ROUTE_TOOLS=1` a program can be told what happens in Nerva without asking for it all the time. There
are two kinds of token for it:

- `nerva mcp inbound token my-status-bar --may events` hears that a card waits, was postponed or was answered, and that
  a conversation of yours went on. It gets numbers, states and times, and no title or text.
- An owner token also lists your conversations and cards. With `JARVIS_MCP_MUTATING_TOOLS=1` it answers cards too, all but
  approving one that cannot be undone. Whoever holds it speaks as you, so the page and the command do not make one. You make
  it with your admin token: `POST /api/mcp/token` with `{"subject": "my editor", "scopes": ["mcp:owner"], "ttl": 2592000}`.
  It lasts 30 days at most.

The program does this:

1. `events_poll` without a cursor gives the current `cursor`. Then it reads `approvals_list` once.
2. `events_wait` with that cursor is answered when something happens, or after `timeout_s` (25 seconds, at most 300) with
   no events. The answer has the next cursor. A card that waits a second time is announced a second time. `events_poll` with a cursor is the same without the wait.
3. After a lost connection or a restart of Nerva it goes on with the last cursor it kept, and gets every event since. If some
   of them are no longer kept (the last 20,000 are), or the hub was restored from a backup or erased, the answer says
   `reset: true`: the program reads its lists again and goes on with the cursor that came with it.
4. It answers a card with `approval_respond` and a `request_id` of its own, a new one for each answer. When the reply is
   lost, it sends the same call again. The card is answered once, and the reply says `replayed: true`.

One client may leave four waiting calls open; a fifth ends its oldest. The stdio command lets other calls through while one
waits.

## When something is wrong

`nerva mcp list` names what keeps each server down, and `nerva mcp logs NAME` shows its last failures.

| You see | Why | Do |
| --- | --- | --- |
| The server is connected and the agent never uses it | The tool loop is off, the model cannot call tools, or the tool was not taken | `nerva config set llm.tool_loop_enabled on`; `nerva mcp choose NAME` |
| The agent picks the wrong tool, or answers slowly | Too many tools | `nerva mcp choose NAME` and take fewer |
| A tool is listed as blocked or refused | It can make changes and the server is at read-only trust | `nerva mcp choose NAME --trust full`, if you want that |
| `consent_required` after you accepted a card | The server asks before each change | Press **Allow once** on the MCP page before you accept the card |
| `configuration: …` and the server ends at once | Wrong command, missing program, relative path | Run the command yourself; use full paths |
| `raw_credential_refused` | The program would hold a real key | [MCP_CATALOG.md](MCP_CATALOG.md#installing), step 3 |
| `auth: …` | A sign-in or key ran out or was refused | `nerva mcp login NAME`, or `nerva mcp edit NAME --secret API_KEY` |
| `outage: …` | The server does not answer | Nothing; Nerva tries again by itself |
| A remote server is not even tried | The hub may not call out over HTTP | Set `JARVIS_MCP_HTTP_CLIENT=1` for the hub and restart it |
| Tools were there and are gone after an update of the server | It changed them, or you changed its address | `nerva mcp refresh NAME`, then `nerva mcp choose NAME` |
| Another program is told **403** by Nerva | Nerva does not answer other programs | `nerva mcp inbound on` |
| Another program is told **401** by Nerva | Its token is missing, revoked, ran out, or was made for another address | `nerva mcp inbound token NAME` |
| `outside what this token was made for` in the other program | It is a token for reading or for events | Make one without `--may` |
| Another program sees no agent, or too few | They are not offered | `nerva mcp inbound on --agents A,B` |
| `rate limited` in the other program | More than 20 questions in a minute, or 200 in an hour | Wait as long as it says |

`tests/test_h651_mcp_guide.py` runs the tutorial's file and commands as they stand here.
`tests/test_h558_client_scopes.py` shows what each kind of token opens and what a program finds after a restart.
`tests/test_h651_mcp_independent_clients.py` connects a server and programs that are not Nerva's, the official MCP SDK
among them, to a hub as you run it.
