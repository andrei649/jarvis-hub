# Nerva in your editor (Agent Client Protocol)

`nerva acp` makes Nerva the coding agent of an editor that speaks the
[Agent Client Protocol](https://agentclientprotocol.com) (ACP): Neovim, Emacs, Zed, JetBrains
IDEs, and any other ACP client. The editor launches the command and talks JSON-RPC to it over
stdin/stdout. Neovim and Emacs have been [tried with the real programs](#what-was-tried).
Rows: G11 / H542, H543, H544, H545, H056.

## What it is (and is not)

- **The same Nerva.** Every prompt runs as an ordinary hub turn (`POST /chat/stream`): the
  same router, agents, Action Kernel, tool loop, memory and signed audit as the HUD. The
  `nerva acp` process has no agent loop of its own.
- **One conversation per editor thread.** Each `session/new` opens a hub conversation of its
  own (`acp_…`). The HUD's current conversation is never switched.
- **Bound to the editor's folder.** The thread's file tools and project files
  (`AGENTS.md`, `CLAUDE.md`, …) resolve inside the folder the editor opened, exactly like a
  `/worktree new` session. The folder must lie inside the hub's file roots
  (`JARVIS_FILE_ROOTS`); otherwise the session is refused (`cwd_outside_file_roots`). The
  editor can narrow what the tools reach, never widen it. A file change a turn queues is
  stored with its **absolute** path and the folder it was made in, so the file written after
  you accept is exactly the one whose diff you saw, even though it runs later, outside the
  turn.
- **Only the coding tools.** A chat in the editor is offered the tools of
  [a list of its own](#what-a-chat-in-the-editor-can-use), not everything your desktop chat has.
- **A lease, not a promise.** `nerva acp` renews each session's lease on the hub every minute.
  Closing a thread (`session/close`), closing the editor or ending the process with a signal
  (SIGTERM, as Neovim and Emacs do) lets the conversation go at once: a running answer stops, a
  question that waits for you is a no, and the thread can be opened again right away. A process
  that is killed, or ended on Windows, cannot say so: its lease runs out within five minutes and
  the hub then closes the session and its MCP servers. A conversation the hub no longer holds (expired, or
  forgotten by a hub restart) is refused, never run without its folder. `nerva acp` then opens
  a new conversation for the same folder and tells you; earlier messages and editor MCP
  servers do not carry over.
- **Earlier threads come back.** The hub keeps an owner-only list of the conversations editors
  opened (`<memory dir>/acp/editor_sessions.json`: the id, its folder, when it was made, what it
  was forked from). The editor can list them (`session/list`, 50 a page, newest first, with the
  name the conversation has in Nerva), open one
  again with its history shown (`session/load` replays the hub's **redacted** transcript, a reply that was cut off with a note that says so) or
  without it (`session/resume`), or continue one in a new conversation (`session/fork`, the
  hub's own continuation, so the copy keeps its source's lineage and standing). Each only for
  **the folder the conversation was made for** (`cwd_mismatch` otherwise), and a conversation
  another editor holds open cannot be loaded (`session_in_use`). Each binding gets a holder
  token that `nerva acp` sends with its lease renewals, MCP servers and close
  (`X-ACP-Holder`): an editor whose session lapsed and was loaded by another can no longer renew
  or close it (`not_holder`). A fork gets an `acp_…` id of its own, so it is an editor
  conversation whatever happens to the list: with no editor holding it, it is refused like any
  other, and it is renewed, closed and given MCP servers like any other. A HUD continuation
  (`/sessions/continue`) of an editor conversation is refused (`editor_session_source`): its
  history never moves into the HUD's wider file scope. If the list file cannot be read it is
  copied aside and never overwritten; new conversations are then listed only until the hub
  restarts. Deleting a conversation removes its row. Editor MCP servers given on load, resume
  or fork are asked about at the first prompt, as on `session/new`.
- **Windows editors on WSL.** When `nerva acp` runs inside WSL, Windows paths from the editor
  (`C:\src\app`, `file:///C:/src/app`, `\\wsl$\Ubuntu\home\me\app`) are translated to the
  Linux side (`/mnt/c/src/app`, `/home/me/app`) and then confined exactly like any other path.
  A `\\wsl$` share is translated only for the distro `nerva acp` runs in (`WSL_DISTRO_NAME`);
  another distro's share is refused. A bare `c:` or `c:name` is left as it is.
- **Usage.** A prompt's answer carries the turn's measured token counts (`usage`) when the hub
  measured them; no model, provider or price is sent.
- **Live rendering.** Answers stream as message chunks; each tool call appears as a card with
  its kind (read, edit, execute, search, fetch…) and status. The card of a file tool also names the
  file and the lines (`src/a.py:10-40`), and an editor that knows how opens it there. That is all
  that is shown of a call: [what a card leaves out](#what-a-running-answer-shows).
  Nerva's `todo` checklist appears in the editor's plan panel. The hub's slash commands
  (`/plan`, `/review`, `/context`, `/compress`, `/goal`, `/verify`, …) are advertised for
  completion and dispatched by the hub as in the HUD. `/new`, `/reset`, `/undo`, `/retry`,
  `/branch`, `/open` and `/topic` are not offered, because an editor holds a conversation by
  its id; start a new editor thread instead. `/compress --preview` works; `/compress` alone is
  refused for the same reason.
- **Cancel** stops the turn on the hub, not only in the editor, and so does closing the chat or the
  editor in the middle of an answer. What a tool already did stays done.

## What a chat in the editor can use

The setting `llm.editor_tools` names the tools (Admin → Settings → `llm`, or
`nerva config set llm.editor_tools '@files,@terminal,…'`; `nerva config unset llm.editor_tools`
brings the shipped list back). As shipped:

| In the list | What it is |
|---|---|
| `@files`, `@terminal`, `@code` | read, search, change and delete files; commands; scripts in the sandbox |
| `@web`, `@recall`, `@notes` | search and read the web; look up earlier conversations and memory; keep a fact |
| `@skills`, `@checklist`, `@basic` | skills, the plan panel, the time |
| `clarify`, `vision_analyze` | a question with choices; look at a picture |

Not in it: the desktop, the browser, voice, messages, scheduled jobs, the board, making pictures and
videos, sub-agents, other machines, and the MCP servers you connected to Nerva. The MCP servers
the editor itself hands over for a conversation are offered to that conversation.

- Entries are tool names, patterns (`mcp__github__*`) or `@` and a tool group, as in
  [`llm.channel_tools`](FLAGS.md#llmchannel_tools--llmcustom_toolsets). To give the editor your GitHub
  server, add `mcp__github__*` to the list. A change counts from the next message.
- The list only takes away. A tool that needs your yes, is switched off or is not set up on this hub
  stays so, whatever the list says.
- It is checked when the tools are offered, again before each call, and once more when a request
  you accepted runs. The model cannot reach a tool outside it by naming it.
- It follows the conversation: opened again, forked, or read in the desktop app, an editor's
  conversation has the editor's tools. What you type yourself as a slash command is yours and not on this list.
- A list that cannot be read offers no tools.

## What a running answer shows

- A card names a file only for reading, listing, searching, writing, editing and deleting files. A read
  names the lines it got, an edit the lines it would change. For a search it is the folder, not what was
  searched for.
- No other argument and no result is on a card: no command, no text of the file, no address.
- The file is left out when it lies outside the folder of the conversation, when Nerva's file tools refuse
  it (`.env`, a key file), and when its name holds a credential or a hidden character.
- Only the editor is told. The list of tool calls that Nerva keeps for you does not hold the file.

**To say something to an answer that runs**, use `/steer <words>`. The model reads them before its next step.
A note says that they were passed on; it comes after the sentence or the call that is being shown, not in the
middle of it. When the answer ends first, for example because it stops to ask you for permission, the
chat says which words were not read. Words to a running answer never answer a request.

Many editors hold a message back while an answer runs. agent-shell in Emacs sends it into the answer with
`M-RET` (`RET` keeps it for afterwards). CodeCompanion in Neovim sends nothing until the answer has ended.
Any other message that arrives while an answer runs is refused, and the refusal names `/steer`.

## Permissions: the editor is one more approval surface

When a turn needs your decision (a file write, a command, anything the kernel queues), Nerva
does what it always does: it queues an **approval card** and the turn stops. For each card
**this turn** queued, the editor shows a permission request:

- a file write, edit or delete is drawn as the **real diff**: the file **on disk**, which is what
  the write replaces, against the exact bytes it would leave. If the editor has unsaved
  changes to that file, the card says so: they are not in the diff, and the write replaces
  the disk file;
- a command shows the **exact command**, with the target and the folder it runs in; anything else
  shows its payload. The request's own line says it as well (the command, the file or the arguments),
  because some editors show only that line beside their Accept key. In that line `⏎` is a new line, `⇥` a
  tab, `␣␣` two blanks and `�` a hidden character; a line that was cut ends in `…`;
- the card says its tier and whether it is **irreversible**. What you have to know before you answer
  (it cannot be undone, a risk, unsaved changes) also stands in the chat above the request.

An editor may answer requests for you when you tell it to, such as CodeCompanion's `auto` and `yolo` modes.
Nerva then hears an accept like any other. Leave such a mode off to decide yourself.

Your answer is posted to the same route the HUD's card and `nerva approvals` use
(`POST /autonomy/tasks/{id}/decision`). It is one decision with two surfaces: a card already
decided in the HUD is not asked, and an answer to a card decided meanwhile elsewhere is
refused by the hub and reported. What each answer allows:

| Editor answer | What it covers | How long |
|---|---|---|
| Accept | this one request: exactly the text of the diff, the command or the arguments that were shown | once; the hub runs it and the card follows the result |
| Reject | this one request. The file stays as it is, the command does not run | the model may ask again, and you are asked again |
| no answer within the timeout, Cancel, chat or editor closed | the same as **Reject**. A yes that comes later does nothing | |

An edit of a passage is made in the file as it is when it runs: if another program changed the file after you saw
the diff, its change stays, and when the passage itself is no longer there the edit is refused.

There is no answer that covers more than one request. For some commands the desktop app offers
**Allow this session** and **Allow always**. A command cannot be taken back, and for a request like
that the editor offers only Accept and Reject. The permissions that save you questions, one kind of
command until you end it and file edits in one chat for up to an hour, are asked for and given in
Nerva, not in an editor ([Tasks and approvals](manual/tasks-and-approvals.md)). Nerva's own approval
mode (`/approvals`) applies to a chat in an editor as to any other.

Nerva never writes files through the editor (`fs/write_text_file` is not used): an accepted
write goes through the hub's governed file tool, with its snapshot and rollback, and the
editor sees the file change on disk.

Deciding needs the owner's credential. Prefer a **token file**: `--token-file PATH` reads it
from a file of yours with mode `0600` (not a link, at most 4 KiB), so the editor's settings
file holds no token. `JARVIS_ADMIN_TOKEN` (or `NERVA_ADMIN_TOKEN`) in the agent's environment
also works, but puts the token in plain text in the editor's JSON. Without a credential,
turns still run, the cards stay queued, and the editor tells you to decide them in the HUD or
with `nerva approvals`.

The hub records the decision like any admin decision (`decided_by: admin`); the reason it
carries says the editor made it ("accepted in the editor", "no answer from the editor", …).

Timeout: `--permission-timeout SECONDS`, or `NERVA_ACP_PERMISSION_TIMEOUT` (default 300).

## Modes: an editor can only make Nerva stricter

Each conversation has two modes, in the editor's own picker (`session/set_mode`, or the option `mode` of
`session/set_config_option`). In agent-shell it is `C-c C-m`, in CodeCompanion `/acp_session_options`:

| Mode | What it does |
|---|---|
| `default` | Nerva's own settings decide what asks you first |
| `plan` (**Read only**) | Only tools that read run. A change, a command or a message is refused before it becomes a request, so you are not asked about it either |

- **Read only** is the plan mode of `/plan`, without its prompt: the hub keeps it for this conversation, also over a
  restart, and the Action Kernel checks it at every call. It counts from the next step of an answer that already
  runs. A request that is already on your screen is still yours to answer.
- `/plan <task>` turns it on and `/plan off` turns it off, and the picker follows. So it does when you change it in
  the desktop app, within a minute.
- A conversation that is opened again, copied (`session/fork`, or continued in the app) or that the hub had closed
  keeps it. If the hub cannot make the new conversation read-only, it does not send your message.
- When the hub had closed the conversation, a mode you choose counts from your next message.
- There is no "accept edits", "don't ask" or "bypass": such a mode is an error and changes nothing, and so are any
  other option and the choice of a model (`session/set_model`).

## MCP servers the editor hands over

An editor can pass MCP servers with a session (`session/new` → `mcpServers`). Nerva treats
each one as a **new MCP server**, which needs your consent:

- nothing starts when the session opens. At the session's first prompt the editor asks you,
  per server, showing the command, its arguments and the **names** of the environment variables
  it sets (never their values);
- an accepted server is registered on the hub **for that conversation only**. Its tools are
  offered to that conversation's turns and to no other, through the hub's MCP client:
  trust tier, tool filters, approval cards for mutating tools, egress rules and the
  stdio environment allowlist all apply. Its trust tier is `read-only` unless
  `NERVA_ACP_MCP_TRUST=full`;
- the permission card shows the command exactly as the hub will run it (`shlex.join` of
  the command and its arguments);
- it is **never saved** to the MCP server list. It is removed when the editor closes the
  session or the `nerva acp` process ends; if that process was killed, the hub's timer
  removes it when the session's lease runs out (within five minutes), and a hub restart
  drops it too;
- only stdio servers are accepted; HTTP/SSE servers are refused. Safe mode and a managed pin on
  `mcp.servers` refuse it as they refuse any added server.

## Setup

1. Start the hub (`python serve.py`), put your admin token in a private file and check from
   a terminal:

   ```bash
   install -m 600 /dev/null ~/.config/nerva/admin-token   # then paste the token into it
   python scripts/nerva.py acp --check --token-file ~/.config/nerva/admin-token
   ```

2. Configure the editor. Use the virtualenv's Python and the absolute path of your checkout.
   `NERVA_HUB_URL` is only needed when the hub is not on `http://127.0.0.1:8080`.

**Neovim** 0.12 or newer with [CodeCompanion](https://github.com/olimorris/codecompanion.nvim) 20 and
its dependency plenary.nvim:

```lua
require("codecompanion").setup({
  adapters = {
    acp = {
      nerva = function()
        return {
          name = "nerva",
          formatted_name = "Nerva",
          type = "acp",
          roles = { llm = "assistant", user = "user" },
          commands = {
            default = {
              "/home/you/jarvis-hub/.venv/bin/python",
              "/home/you/jarvis-hub/scripts/nerva.py",
              "acp",
              "--token-file",
              "/home/you/.config/nerva/admin-token",
            },
          },
          defaults = { mcpServers = {}, timeout = 20000 },
          parameters = {
            protocolVersion = 1,
            clientCapabilities = { fs = { readTextFile = true, writeTextFile = true } },
            clientInfo = { name = "CodeCompanion.nvim", version = "1.0.0" },
          },
          handlers = {
            lifecycle = { setup = function() return true end },
            request = { build_messages = require("codecompanion.adapters.acp.helpers").build_messages },
          },
        }
      end,
    },
  },
  interactions = { chat = { adapter = "nerva" } },
})
```

`:CodeCompanionChat` opens a chat, `/resume` in a new one lists the earlier conversations of the folder,
`q` stops an answer and Ctrl+C closes the chat.

**Emacs** 29.1 or newer with [agent-shell](https://github.com/xenodium/agent-shell) 1.1:

```elisp
(require 'agent-shell)

(defun nerva-agent ()
  "Nerva as an agent of agent-shell."
  (agent-shell-make-agent-config
   :identifier 'nerva
   :mode-line-name "Nerva"
   :buffer-name "Nerva"
   :shell-prompt "Nerva> "
   :shell-prompt-regexp "Nerva> "
   :client-maker (lambda (buffer)
                   (acp-make-client :command "/home/you/jarvis-hub/.venv/bin/python"
                                    :command-params '("/home/you/jarvis-hub/scripts/nerva.py" "acp"
                                                      "--token-file" "/home/you/.config/nerva/admin-token")
                                    :context-buffer buffer))))

(setq agent-shell-agent-configs (list #'nerva-agent)
      agent-shell-preferred-agent-config 'nerva)
```

`M-x agent-shell` opens a chat and offers the earlier conversations of the folder, `C-c C-c` stops an
answer, `M-RET` says something to an answer that runs, and killing the buffer closes the chat. agent-shell
keeps a copy of each chat in the folder `.agent-shell` of the project; add it to `.gitignore`.

**Zed** (`~/.config/zed/settings.json`):

```json
{
  "agent_servers": {
    "Nerva": {
      "command": "/home/you/jarvis-hub/.venv/bin/python",
      "args": ["/home/you/jarvis-hub/scripts/nerva.py", "acp",
               "--token-file", "/home/you/.config/nerva/admin-token"],
      "env": { "NERVA_HUB_URL": "http://127.0.0.1:8080" }
    }
  }
}
```

Then open the Agent panel and start a new **Nerva** thread.

**JetBrains IDEs** (AI Assistant → Agents; the file is `~/.jetbrains/acp.json`):

```json
{
  "agent_servers": {
    "Nerva": {
      "command": "/home/you/jarvis-hub/.venv/bin/python",
      "args": ["/home/you/jarvis-hub/scripts/nerva.py", "acp",
               "--token-file", "/home/you/.config/nerva/admin-token"]
    }
  }
}
```

**Any other ACP client:** launch `python <checkout>/scripts/nerva.py acp` with the same
environment. stdout carries only protocol messages; diagnostics go to stderr.

## Limits

- One message is at most 4 MiB on the wire; a prompt is at most 4,096 characters, the
  hub's chat limit. Attach files as references (they become `@file:` references, read by the
  hub under its own file scope) instead of pasting them. A file reference (link or embedded)
  outside the editor's folder is left out. Other content the editor embeds (a fetched page, an
  untitled buffer) is **attached**, not typed: the hub puts it in the turn's attached section,
  fenced as content and scanned for injection, never stores it as your words, and the turn is
  treated as having read untrusted content (actions it plans ask for approval). At most 8
  attachments of 64,000 characters.
- Images and audio in prompts are not accepted. The model is the hub's routing; an editor cannot switch it.
- A clarify question that offers choices is put to you as a choice. A question that needs
  typed text is shown and skipped, because a permission dialog cannot take free text.

## What was tried

`python scripts/acp_editor_qualify.py` fetches the two editors by version and checksum into a folder
outside the repository and drives the real programs, without a window, against a real hub with a
scripted model: they type into the chat, press the keys of their own permission prompt, and the
test reads their buffer. They load the settings printed above, with other paths.

The last run, on 28 December 2026 on Linux:

| Step | Neovim 0.12.7, CodeCompanion 20.7.0 | Emacs 29.3, agent-shell 1.1.8 |
|---|---|---|
| open a chat, ask, and get an answer that read a file of the project | passed | passed |
| the model was offered the coding tools and no others | passed | passed |
| close the chat, open it again and go on with its history | passed (`session/load`) | passed (`session/resume`) |
| a read names its file | passed, the file | passed, the file and the lines |
| say something to an answer that runs | the editor sends nothing then | passed (`M-RET`) |
| choose **Read only**: nothing is written and nobody is asked; then **Default** again | passed (`/acp_session_options`) | passed (`C-c C-m`) |
| an edit is shown first, and written after **Accept** | passed, as a diff in the chat | passed |
| a command is shown whole; **Reject** stops it | passed | passed |
| stop an answer in the middle; the hub stops writing it and the chat goes on | passed | passed |
| stop while an edit waits; nothing is written | passed | passed |

The model's words were scripted, so the run says nothing about how well a model codes. In that hub an answer
appeared in one piece, so words that arrive one by one in the editor are not part of the run.

Zed and the JetBrains IDEs are set up here from their own documentation. Nobody has tried Nerva in them
yet.

Code: `agents/core/acp/` (protocol, rendering, path confinement, the agent),
`agents/cli/acp_hub.py` (the hub backend and stdio), `agents/core/routers/acp.py` (session and
MCP routes). Tests: `tests/test_g11_acp.py`, `tests/test_h542_acp_sessions.py`,
`tests/test_h056_editor_lifecycle.py`, `tests/test_h543_editor_approvals.py`, `tests/test_h544_editor_thread.py`, `tests/test_h542_editor_profile.py`, and with the editors
`tests/test_h542_two_hosts.py`.
`nerva acp --version` prints the agent's and the protocol's version.
