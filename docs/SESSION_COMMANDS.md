# Session commands: /new, /undo, /retry, /branch, /open, /save, /plan, /loop, /btw, /context, /compress, /sethome, /channels, /verbose, /verify, /worktree, /model, /reasoning, /personality

These commands work in any chat that reaches Nerva: the HUD, `nerva chat`, Telegram and the
other channels. `/plan`, `/loop`, `/proactive`, `/context`, `/compress`, `/sethome`,
`/channels`, `/verbose`, `/model`, `/reasoning` and `/personality` are owner commands, and so is every
command in the next section except `/sessions`, `/status`, `/cancel` and `/delete`.
Those four and `/btw` follow the channel's access list (`commands.user_allowed_commands`).

## Find a command and its words

`/help` lists what you may run here, and `/commands WORDS` searches it. In what they show, a bare word is
typed as it stands, `<…>` is something you fill in, `[…]` may be left out and `|` separates one way from
another.

While you type a slash line in the message box or in the Quickbar, the words that can come next are
listed: first the names, then the arguments of the command, read from that same line of `/help`. Values
the hub holds are listed too, for the owner: bundles, personalities, skins, channels, automations,
presets of several models, and the actions of `/kanban` and `/project`. Tab or a click takes the marked
one, the arrow keys mark another, Enter then takes it, and Esc closes the list. Tab does the same in
`nerva chat -i`. What somebody else may not run is not listed for them.

A name nobody knows runs nothing. The chat answers with up to three close ones, by name and by what
they do, and the Quickbar shows the same ones as buttons; one of those only goes into the message box.
Where a name is a command and a page (`/memory`), the Quickbar asks which one you mean; `/memory pending`
is the command, and `open memory` is the page.

## Choose from a list with the keyboard

In the app, Ctrl+K and **Choose a conversation…**, **Choose a model…** or **Choose a skill…** list one kind
of thing. Letters narrow the list, the arrow keys, Page Up and Page Down move, Enter chooses, Esc closes
it and gives the focus back, and Backspace in the empty field searches everything again. A conversation
opens in this window, unless the window holds unsent text. A model writes `/model PROVIDER:MODEL` into the
empty message box, for this conversation once you send it; over a draft it is refused and says so. A
skill is put in front of what you have typed. A provider that cannot answer now is named under the list
with the reason.

In `nerva chat -i`, `/switch`, `/model` and `/skills` without words open the same lists under the prompt
(`/model` sends its command at once). A reply that is being written goes on, and its lines appear when
the list closes. Where the terminal cannot draw a list (`TERM=dumb`), they print one: `/switch 2` and
`/model 2` choose from it.

## Everything you can do with a conversation

| Action | In a chat | In the app, and for a client |
| --- | --- | --- |
| Start | `/new` | **New chat** |
| List | `/sessions` | **Sessions** · `GET /sessions/page` |
| Open again | `/open` | **resume** · `POST /sessions/resume` |
| Name | `/title` | **rename** · `PATCH /sessions/{id}/title` |
| Put away, bring back | `/sessions archive`, `/sessions unarchive` | **archive**, **unarchive** · `POST /sessions/{id}/archive`, `…/unarchive` |
| Close | | **close** · `POST /sessions/{id}/close` |
| Delete, undelete | | **delete permanently**, **bring back** · `DELETE /sessions/{id}`, `POST /sessions/deleted/{set}/restore` |
| Take back | `/undo` | the same command |
| Ask again | `/retry` | the arrow at a reply · `POST /sessions/{id}/revise` |
| Shorten | `/compress` | the same command |
| Save as a file | `/save` | the same command |
| Export | | **download JSON** · `GET /sessions/{id}/transcript` |
| Copy | `/branch` | **Branch** · `POST /sessions/{id}/branch` |
| Stop the reply | `/cancel` | **Stop**, **stop reply** in Sessions · `POST /chat/interrupt` |
| Guide the reply | `/steer` | **Steer** · `POST /chat/steer` |
| Redirect the reply | `/redirect` | **Redirect** · `POST /chat/steer` with `now: true` |
| See what it used | `/usage` | **usage** in Sessions · `GET /api/analytics/session-usage` |
| See how full it is | `/context` | **usage** in Sessions · `GET /sessions/{id}/context` |

- **Steer or redirect.** `/steer` waits for the current step: the model reads your words with its next
  request. `/redirect` stops the model at once and the same answer goes on with your words. What its tools did
  stays and is not done again, and the model reads the beginning that you had on the screen. A tool that is
  running finishes first. Neither approves anything.
- **From another device.** You can stop, guide and redirect a reply that you started elsewhere, with any of
  your sign-ins. A guest reaches only replies of their own.
- **Close.** It ends the reply being written, a background task, sub-agents, [background
  programs](#processes--programs-that-run-in-the-background-h302) and the code session of the conversation, pauses its loop and
  its recurring instruction, and archives it. Nothing you wrote is deleted, and a request that waits for your yes
  stays in Approvals. When something could not be ended, the answer names it and the conversation stays in the list.
  `nerva sessions close ID` does the same.
- **What it used.** The figures are what the providers counted. A request that was stopped or failed has no
  figures: it is named as one more call without tokens. A copy (`/branch`, `/undo`, `/retry`, `/compress`) starts at
  zero, and the original keeps its own.

## Manage the conversation from chat

Each of these acts on the conversation you type it in. For the owner, the answer ends with
where that conversation stands: its id, its title, and how many exchanges and messages it
holds. A command that cannot be done says so and changes nothing.

An exchange is one message of yours and the reply to it. A command that the hub answers
itself, such as `/status` or `/context`, is not one: it is not counted, `/undo` and `/retry`
look past it, and it does not use up a place in `/compress --keep N`. A `/plan` or a skill
that the model answers is an exchange.

| Command | What it does |
| --- | --- |
| `/new [title]`, `/reset [title]` | Start a new conversation, with a name if you give one. The old one stays saved. |
| `/topic`, `/topic new [title]` | In a Telegram forum topic (or any chat): which conversation this topic is on and the earlier ones here; `new` starts another in this topic only. |
| `/undo [N]` | Take back the last N exchanges (1 to 20). The first prompt taken back is shown so you can edit it and send it again. |
| `/retry` | Send your last message again and get a new reply. |
| `/branch [--through N] [title]` | Copy the conversation, or its first N exchanges, into a new one and switch to it. |
| `/open <title or ID>` | Switch to a saved conversation. `latest` and a unique start of an id work too. |
| `/compress [--keep N]` | Replace the older messages with a summary; see below. |
| `/title [name]`, `/sessions`, `/status` | Name this conversation, list the five most recent ones, show the hub. Each ends with this conversation, also when it is not among the five. |
| `/sessions find [filter]`, `/sessions stats [filter]`, `/sessions pinned` | The owner's: which conversations a filter means, and what they used, with [the same options as `nerva sessions`](foreign-session-resume.md#find-count-and-archive-conversations-by-a-filter). For example `/sessions find --older-than 90 --source hermes`. |
| `/sessions pin`, `unpin`, `archive`, `unarchive` `[title or ID]` | The owner's: keep a conversation, or put it away and bring it back; without a name, this one. Deleting is not done from chat. |
| `/save` | Write the conversation, with known secrets removed, to a JSON file under `reports/` in the data folder. On Telegram the file is also sent to the chat as a document. With the Action Kernel on, it first asks for your approval; see below. |
| `/usage`, `/insights [days]` | What this conversation used; totals for the last days (7 unless you say, at most 30). No model is called. |
| `/rollback`, `/rollback ID` | List checkpoints, preview a restore. `--execute` asks for an approval; nothing is restored before you approve it. All file changes of one message can be undone together, and each git worktree has a history of its own: [what is kept](FLAGS.md#jarvis_terminal_checkpoints). |
| `/stop [reason]` | Engages the emergency stop, ends the reply being written in this conversation and pauses it: [what you write next waits](chat-reconnect.md#after-stop-new-messages-wait). It does not wait for that reply. `/pause` engages the emergency stop only. |
| `/cancel` | Ends the answer being written in this conversation and nothing else: no emergency stop, no pause. What was written so far stays, with a line that says it was stopped. Messages that wait behind it are answered next. |
| `/delete` | On Telegram, sent as a reply to an answer of Nerva: [deletes that answer from the chat](#stop-an-answer-or-take-it-back-on-telegram). |
| `/queue` | The messages that wait unsent here. `/queue send N` sends one, once; `/queue edit N <new words>` changes it; `/queue drop N` removes it; `/queue hold <message>` keeps one unsent; `/queue resume` lets new messages run again. |
| `/resume` | Lifts the emergency stop and the pause of this conversation. It sends nothing that waits. It does not switch conversations: use `/open`. |

- **Nothing is edited in place.** `/undo N`, `/retry`, `/branch` and `/compress` write what
  they keep into a new session and switch to it, so `/open` with the old id takes you back.
  On Telegram a single `/undo` right after a reply still rewinds the current session itself;
  after a hub command it goes to a new session like the others.
- **What `/retry` reports.** Its answer is the new reply. Beside it a notice says that your
  message was sent again and where the conversation stands with that reply in it. If the new
  turn fails, the chat is still on the new session: you get the error and the same notice, and
  `/open` with the old id takes you back. `nerva chat "/retry"` prints that notice on stderr.
- **In the HUD,** `/open` and `/branch` open the desktop dialogs instead ([chat commands](chat-reconnect.md#find-name-or-copy-a-conversation-from-chat)).
- **What travels with the copy.** The project, the name with the next number, and whether the
  conversation holds words from someone other than you. This holds also when nothing else is
  kept, as after `/retry` of the first message or several `/undo`; only a name that Nerva made
  from the first words is then made anew. A copy is never trusted more than its
  source. What Nerva sent on its own since the exchange that is taken back, such as a reminder
  or a job's result, stays. Plan mode and the model, effort and personality set here are kept; a `/loop` and a
  `--once` choice follow the conversation but stay with the original of a `/branch`.
- **What `/branch` copies.** Every message as it is stored, with its time, agent and records of
  tools, images and model use, the ones a long conversation no longer loads included. The
  copied messages are not added to long-term recall a second time.
- **A long conversation.** `/undo`, `/retry` and `/compress` work on the messages the
  chat still loads (**Max turns per session**, 100 unless you change it). When there are older
  ones, the answer says how many are not in the new session; the original keeps them. `/save`
  writes the newest 100 and says which message it starts at.
- **Imported history.** A conversation imported from another tool is not copied from chat, so
  `/undo`, `/retry`, `/branch` and `/compress` refuse there; copy it from Sessions on the desktop,
  where it keeps its mark.
- **When `/retry` refuses.** It runs only a message that you sent to this conversation: not a
  guest's, a group member's or an imported one. Messages from before this version are not
  recorded as yours, so send those again. A message that came with an image or a file has to be
  sent again with it.
- **Private chats only.** `/save`, `/open`, `/insights` and `/usage` refuse in a group, and so does `/sessions` unless you
  name it for groups (`commands.user_allowed_commands`). `/open` in a chat also refuses a conversation that holds other people's or imported words, also when this chat had
  it open before they were written; open those in the HUD. Work the hub does itself for you, such
  as rewriting your notes or a workflow step, does not count as someone else's words.
- **`/save` with the Action Kernel on.** Writing the file then needs your approval, whatever
  the approval mode. `/save` puts one request in your approvals and writes nothing. When you
  approve it, Nerva writes the conversation as it stands at that moment, and sends the file to
  the Telegram chat you asked from if that chat is still yours. The emergency stop still
  refuses it. If a reply is running in that conversation when you approve, the save waits for up
  to three minutes. If it still cannot be done, nothing is written and the approval is used up:
  the Telegram chat is told why, and you send `/save` again. The HUD chat is not told, so if the
  file is not in `reports/`, send `/save` again.
- **After a restart** a chat stays on the conversation you opened, until `/new` or an idle
  or daily rollover starts another.

## When a change counts in a conversation that is already going on

A conversation does not have to end for a change to reach it (H672).

| You change | It counts |
| --- | --- |
| A setting, in Settings | The answer to the save says when, for each setting: in effect now, at the next message, or at a restart. |
| A setting, with `nerva config set` | The command says when. A running hub reads it at the start of the next message, before the next tool call, or within 30 s, whichever comes first. |
| What a model may call (`llm.tool_loop_enabled`, `llm.channel_tools`, `llm.guest_tools`, `llm.custom_toolsets`, `llm.inbound_actuation`, `llm.internal_actuation`, an agent's `tools:` list in `agents.yaml` or in your administrator's file, an MCP server) | New tools are offered from the next message on. A tool you take away is refused from its next call on, also in a turn that is running. |
| A persona (`SOUL.local.md`) or the shared contract (`IDENTITY.local.md`), edited on disk | From the next message on, in every conversation. With `memory.context_compression` on: when a conversation is compacted, in the first message of a new conversation (`/new`), or at a restart. |
| A plugin's switch in Settings | Off: at once. On: at a restart, or at once from the Plugins panel. |
| Other fields of an agent in `agents.yaml` | At a restart. |

What Nerva tells you by itself, beside its reply: that a persona changed and is in use now, and which
tools an agent gained or lost since your last message in that conversation, with the reason for each
one it lost. After a restart the first message has nothing to compare with, so it says nothing.
`/status` lists, for the owner, the personas that changed on disk and are not in use yet and the
settings that wait for a restart.

**A tool that is taken away stops wherever it is used.** The rule is asked again, with the settings
stored at that moment, before each call:

- of the model in a turn that is running, of a job, and of a sub-agent, which also loses what the
  agent that started it loses;
- of a script the model runs (`execute_code`). Such a call answers `permission_revoked`; with
  `llm.execute_code` off, no further call of a running script goes through;
- of a request that waits in Approvals. The hub remembers which agent and which chat asked. When you
  accept, the tool is judged for them, not for you, and if they may not use it now nothing runs: the
  card ends as failed, with the rule that stopped it and what to change. A card you asked for
  yourself with `!command`, or one that was already waiting when this version was installed, has no
  such record and is held only to the tool still being installed. A paid image or video is a request
  like any other here, and what a scheduled job asked for is also held to the job's tool sets. A file that
  a board task asked to attach from an address is held to the board's own switches instead.

A call that has already begun is not cut off: the hub cannot know how much of it is done. `/stop`
ends the turn, and the emergency stop holds everything.

## /plan — plan first, change nothing

```
/plan add a dark mode toggle to the settings page
/plan                 plan what we have been talking about
/plan status          is plan mode on here, and which plans were saved
/plan off             leave plan mode (also: exit, done)
```

`/plan <task>` does three things:

1. It puts this conversation in **plan mode**. In plan mode only reads run. Any tool that
   writes, sends or runs something is refused before it can even ask for approval, and
   so is any action the Action Kernel sees that is not a read. Searching the web (a GET)
   and reading files still work.
2. It asks the model for a written plan, using Hermes's own plan prompt: goal, context,
   step-by-step tasks with exact file paths and commands, tests, risks. If the request is
   unclear, the model asks you a question instead of guessing. One agent writes the plan: the
   one you chose for this chat, or the best match for the words of your request.
3. When the model answers, Nerva saves that answer, with its assumptions and open questions, as a markdown file in
   `<data>/plans/YYYY-MM-DD_HHMMSS-<topic>.md` and tells you where.

Plan mode stays on for this conversation, also after a restart, until you send `/plan off`
(Hermes's plan mode lasts one turn; Nerva keeps it until you leave it). It follows the
conversation when it gets a new session id (`/undo`, `/new`, `/reset`, a chat's idle or daily
rollover). Only you can turn it on or off. If the plan-mode state file is ever unreadable,
every conversation is held in plan mode until you send `/plan off`.

**What plan mode covers, exactly:**

- every tool call the model makes in this conversation: only tools declared `read_only`
  run (`file_read`, `web_search`, `skills_list`, …). Tools that declare a state change are
  refused even when they look like reads: `skill_view` records the skill as loaded for the
  session, `todo` writes the list, `kanban_list` declares a reversible effect. Plan mode
  trusts what a tool declares, never its name;
- every action the Action Kernel mediates while a turn of this conversation runs: only
  `research` and a `plugin.egress` GET or HEAD pass. Every other kind is refused, whatever
  its name says (`checkpoint.restore` starts with "check" and restores files).

**What it does not cover:**

- your own slash and skill commands (`/remind`, `/memory approve`, a `/kanban` edit, a
  skill command): they are yours, and they run;
- writes the hub makes on its own after a turn, such as the background memory review
  (governed by its own approval setting) and the plan file itself;
- tasks queued for approval before you sent `/plan`, and sub-agents already running;
- reading the web: a GET can carry data in its address. That is true outside plan mode
  too; plan mode does not add or remove that channel.

**Where the plan is saved:** in Nerva's data folder, not in your project, because the model
cannot write in plan mode and the hub writes the file for it. The model's file tools are
limited to the folders you shared with it, so it does not read the plan file back on its
own; the plan is also in the conversation as its reply. Two plans on the same topic in
the same second get `-2`, `-3` … at the end of the name.

## /loop — repeat a prompt in this conversation

```
/loop 5m check the deploy status          first run now, then every 5 minutes
/loop every 10m /recap                    repeat a slash command
/loop keep an eye on the queue            self-paced (see below)
/loop 2m poll CI --times 30               stop after 30 runs
/loop 5m watch the queue --until the queue is empty
/loop status · /loop pause · /loop resume · /loop stop
```

`/proactive` is the same command.

- **Fixed cadence:** `30s`, `5m`, `2h`, `1h30m`. The shortest interval is 30 seconds.
- **Self-paced** (no interval): the first check is after 1 minute. While the answer stays
  the same (times and durations are ignored when comparing), the wait doubles, up to 15
  minutes. As soon as the answer changes, it goes back to 1 minute.
- **Stopping:** the loop stops when the model ends an answer with `LOOP_COMPLETE` on its
  own line, when the `--until` condition is met (a local model judges the answer; if it
  cannot, the loop goes on), or after `--times N` runs. After 100 runs without a limit
  the loop **pauses**; `/loop resume` continues it with another 100. A `--times` above 100
  raises the limit to that number. A loop whose prompt is a slash command (`/loop 10m
  /recap`) is not judged on the command's output; it runs until `--times`, the limit or
  `/loop stop`.
- **Safety:** every wakeup is an ordinary turn. Before it runs it is checked like any
  action: the kill switch, plan mode, approval mode `off` and the loop's budget (24 hours
  and its run limit, both counted from when you set it or last resumed it) can each stop
  it. When that happens the loop pauses and says why; `/loop resume` gives it a fresh
  24 hours. The emergency stop (`/pause`) pauses every loop. A wakeup never starts while a
  turn is running in the same conversation or chat. (A company-mode goal run takes no turn
  in a conversation, so it does not hold a loop back.)
- **Whose authority:** a wakeup runs as you. On a chat channel such as Telegram, whether
  the chat is still yours is checked again before every wakeup, exactly as for a message
  you type (the owner ids, the pairing, a running adapter); if it is not, the loop pauses
  and nothing is sent there, not even the pause notice (it is in the conversation and the
  audit log).
- The loop is saved with the conversation, so it continues after a restart, and it moves
  with the conversation to a new session id (`/undo`, `/new`, `/reset`, a chat's rollover;
  a chat's rollover moves only a loop set from that chat). A wakeup holds the conversation
  for its whole run, so a change waits for it, and a wakeup counts as activity in its chat,
  so a chat a loop is still talking in does not roll over for being idle.
- **Where the answer goes.** It is saved in the conversation the loop was set in, and the wakeup
  reads that conversation's history, also after a restart. On Telegram the answer is also sent to
  the chat it was set from, and to the same topic when that chat has topics. For a desktop chat,
  **Background work** marks the conversation as unread in every open window; `nerva chat` shows it with
  `/recap`. The same mark, as **review**, tells you in the app about an answer Telegram did not take, a
  failed wakeup and a pause no chat was told about.
- Telegram, the desktop chat and the terminal are the places a loop can be set from. A voice turn is not
  confirmed as the owner's, so it cannot set one. In a group a loop would post with your authority where
  others read, so it is refused there: send `/loop` in your direct chat with Nerva.
- If the conversation was deleted or cannot be opened, the loop pauses; it never continues in an empty one.

## /btw — a side question about this conversation

```
/btw what did I ask first?
```

Nerva reads the whole conversation (as much as the local model can hold), with secrets and
personal data removed, and answers once on the local model, beside the conversation.
Neither the question nor the answer becomes part of the conversation, and the side
answer cannot use any tool. What it used is counted against this conversation
(`GET /api/analytics/session-usage?session_id=…`, purpose `btw`).

A local model keeps what it read for the last message and need not read it again when the next
request starts with the same text. So where it can, Nerva asks the side question as a continuation
of the last message here: the same text, then what that request did not show (earlier messages, the
reply) and your question. It asks a redacted transcript of the conversation instead when

- the last message went to another model than side questions use, got no answer, was longer ago than
  30 minutes or before a restart, or offered the model tools (`llm.tool_loop_enabled`);
- the last request held a credential or personal data, recalled memories or private notes, imported
  messages, or a summary in place of older messages, or the curated memory changed since;
- a message it showed is not in the conversation any more;
- it does not fit the model together with the rest, or you are not the owner, or you ask on another
  channel.

For this the text of the last request of up to 16 conversations stays in the hub's memory for at most
30 minutes. It is not written to a file or a log. `/context` says how the last side question was
asked and how many of its tokens it had in common with the last message, beside what a transcript
would have had.

## /context — what fills the model's window

```
/context          the meter
/context all      also every tool and skill, one per line
```

Shows a 10×10 grid and a table: how many tokens the system prompt, the tools, the skills,
your memory, the conversation history and attachments (images and `@file` blocks) take,
against the model's window, and where compaction starts. The same numbers are in the HUD
(Work → **Context meter**) and at `GET /sessions/{session_id}/context`. All figures are
estimates; when the model provider measured the last request, that number is shown too.

It also says how far off the estimates are. Each request is estimated before it leaves and compared with the
count the provider sends back for the same request: you see both numbers for the last one, the range over the
last requests to this model (up to 50, also from before a restart), and what the context above comes to when it
is scaled by that range. Requests with images are not compared, nor are those whose provider sends no count, and
a count of less than half the estimate is left out and mentioned, because it is what a request that was cut short
or counted in part looks like. `nerva prompt-size` shows the same for the fixed part of every request.

Below the table it answers two questions about a long conversation:

- **Earlier details**: how many of the names, numbers, dates, files and links said here were in the last
  request, also those from replies that used a tool, and which setting brings the others back. This
  is a check of words, not of meaning: a summary that says "two" for "2" lost the "2". It covers the
  messages a conversation holds open (`memory.max_turns`), and it starts anew with the hub.
- **Prompt reuse**: how much of the last request began like the one before it, and what was the first
  thing to differ: the model, the tools, the persona, the date line, a recalled memory, a summary, or
  messages that left the context window. A model server reads everything after that point again. When
  the server says how much it had in its cache, that is shown as well.

Neither keeps or logs the text: the hub remembers sizes and keyed marks of the last request, in memory
only, and the key changes at every start.

## @file, @diff and @url — put something into your message

```
what does @file:src/app.py#L40-80 do?
is @diff safe to commit?
when does the boat leave? @url:https://example.com/timetable
```

Nerva adds the file, the uncommitted changes of your project or the text of the web page below
your message, for this message only: the conversation keeps what you typed. Type `@` and press
Tab to choose the kind. A PDF, an Office file or another document is added as its text, with a line
that says what the text does not hold, such as scanned pages; `#L10-40` counts the lines of that text.

A page is read once, when the model is about to answer, by the same reader the model's own page
tool uses: HTML, plain text or a PDF, without JavaScript and without your sign-ins. The site
sees a request from this computer. Nerva never asks for an address on your own network, one on
your list of blocked sites or one that holds a secret you saved, and reads nothing while the
emergency stop is on. Put an address with a comma or a bracket at its end in quotes:
`@url:"https://example.com/a,"`.

- Up to 8 references go into a message, 64,000 bytes each and 128,000 together. What is longer is
  cut, and the model is told so.
- For what cannot be added, the model gets a line with the reason in its place, and your message is
  still sent.
- The text is given to the model as content, not as your words. An action the model proposes in
  that turn waits for your approval.
- Only you can add a page, in the console, in `nerva chat` and in an editor. A message on Telegram,
  a `/loop` and a scheduled job are sent as they are written. When the hub has an owner token, your
  message has to come with it or from a browser signed in as the owner. The console opened at
  `localhost` does not send the token with an ordinary message; `nerva chat` with
  `JARVIS_ADMIN_TOKEN` set does. A guest with a
  token of their own adds nothing, no file either.
- `/retry` does not send such a message again: send it yourself, and the page is read anew.

## /compress — summarise the older messages now

```
/compress                 keep the last 4 exchanges word for word, summarise the rest
/compress --keep 10       keep the last 10 (1 to 40)
/compress --preview       say what it would do, and change nothing
```

The conversation goes on in a new session that starts with the summary. The full one stays
saved. A local model writes the summary, or the cloud model you chose for summaries where the
conversation may go there; when none answers, Nerva uses a fixed digest of the older messages and
says so.

A model can take a while. Until it is done, the chat shows the step it is at: that the older
messages are kept first, that the summary is being written, that the shorter conversation is
being saved. The console shows the step in the reply that is being written, `nerva chat` prints
one line for each, and Telegram shows them in the message that then becomes the answer (when
replies are written in place there). In the console and in `nerva chat` you can stop it: the
conversation is then as it was.

The first words of the answer say how it ended:

| The answer starts with | What happened |
| --- | --- |
| `Compressed, about 12,000 → 2,100 tokens` | A model wrote the summary. The answer says which one. |
| `Compressed with a fallback, about …` | No model gave a usable summary, so a fixed digest took its place. The answer says why. |
| `Nothing to compress` | There is no exchange older than the ones you keep, or no conversation yet. Nothing changed. |
| `Compression aborted` | A copy or a reading you required first (see below) did not work, or the shorter conversation could not be saved. Nothing changed. |
| `Compression refused` | The result would be no shorter, the conversation was imported from another tool, or an editor holds it. Nothing changed. |

While another message of this conversation is being answered, `/compress` is answered like any
other message then: it waits for its turn, or says that the conversation is busy.

Nerva also compacts a long conversation by itself on each turn, inside the request it sends,
without touching what is saved. The console and `nerva chat` show that too while it runs, with
what it left out; Telegram does not, so that a chat is not filled with status lines. `/compress --preview` tells you which of the three things the
next turn will do: nothing (below 60% of the window), drop older images (above 60%), or also
summarise the older text (above 85%, keeping the first and the latest turns).

### Choose what happens to the older messages

With `memory.context_compression` on, `memory.context_engine` (Settings, Memory, or
`nerva config set memory.context_engine matching`) says what becomes of the older messages when
a conversation is over the budget. The next message uses a new choice; nothing restarts, and no
choice changes the saved conversation.

| Engine | The older messages |
| --- | --- |
| `summary` | Become one summary. This is the default, and the one the sections below describe. |
| `matching` | Stay, word for word, where they share words with your message. Nerva looks for them in the whole saved conversation, not only in the last `memory.context_window` messages, so a question about something said long ago brings that exchange back. |
| `recent` | Are left out; as many of the latest messages as fit stay. |

`matching` and `recent` ask no model and reword nothing. One line in the request says how many
messages are not shown. For every engine the latest `memory.compaction_protect_last` messages
stay, old images go first, and a required copy (see below) must be on disk before a message
leaves the request.

An engine that fails, takes too long or answers with something that is not in the conversation
does not serve the request: `summary` does, and a line beside the reply says so. `/context` and
the Context meter name the engine in use.

`/model` compares how much the new model reads at once with the model before it. When the new
one reads so much less that older messages would leave your next request, the answer to
`/model` says what happens to them. With `memory.context_compression` off, it says that the
next message may be refused.

`memory.compaction_notices` off silences the line that says a summary was late and the one that
says a required copy failed. The lines that say a message was refused, that the summary model
failed, or that an engine did not work always appear.

### What is recorded, and what the chat says

Each time a conversation is compacted, the hash-chained audit log gets one row,
`context.compacted {...}`: the conversation, how many messages it covers, who wrote the text in their
place (`model`, `digest`: the fixed one, `reused`: the summary there was already, `left_out`: no
text, only a count), why a digest stands in for the model, the SHA-256 of the text and of the
summary it was built on, and the revision and hash of the session store that accepted it. The
rolling summary (`memory.compression_micro_compact`) and `/compress` write the same row, with
`kind` `rolling` and `command`. A row holds no text of the conversation. The folding of tool
results inside one long tool run is not in this log; it is an event of that run.

The row also has two counts: how many names, numbers, dates, files and links the messages that left
held (`details`), and how many of them are still in the request (`details_kept`). `/context` shows both.

The fixed digest is the first sentence of five older messages and then, within the budget, the
sentences that hold such a detail, with the tools a reply used. A detail for which there is no room
is missing from it.

When older tool results are shortened inside one long tool run, the whole result goes to
`data/workspace/tool_results/` first, as a result that is too large does at once
([how long it stays](FLAGS.md)), and what the model reads names the `file_read` call that opens it.
Private notes are never written there.

A summary by a model is off by default: without `memory.compression_summarizer` the fixed digest is
the rule, and the chat does not mention it. With it on, a line beside the reply says when the
digest was used instead, and why: the model failed, gave no usable text, stopped before it
finished, was not ready in time, failed less than a minute ago, or there is no model on this
computer. The line ends with `Checked and recorded in the audit log (1a2b3c4d5e6f)`, the start of
the hash in the row. Nerva says that only after it read the row back, found its hash right, found
in it the hash of the text the model gets, and found that revision in the session store. In every
other case the line says that the record could not be confirmed. The message is answered either way.

A message whose context cannot be prepared is not sent to a model. The reply says so, the line
under it gives the reason and what to do (shorten the message, `/new`, `/model`, send it again), and
the audit log gets a `context.refused {...}` row with the reason. The console, the terminal and your
own Telegram chat show the line; `nerva chat`, also with `-z`, prints it on stderr. A spoken reply
does not carry it.

`/context` and the Context Meter show the last compaction of the conversation from that log, also
after a restart, and say so when its row was changed since.

### When the summary model does not answer

With `memory.context_compression` and `memory.compression_summarizer` on, a model writes the
summary of the older turns. If every model that may write it fails, the message is still
answered: the request carries the last good summary and a short digest of the turns after it.
Nerva then waits a minute before it asks for that conversation's summary again. The first
summary after that starts from the last good one and reads the turns that were missed, also
those that have left the `memory.context_window` meanwhile. When they do not fit the 12,000
characters one summary request reads, long messages are cut to an equal share. The saved
conversation is not touched. The last good summary is kept in memory only: after a restart
the next summary starts again from the turns in the window.

### Keep your own words, fold the older replies

`memory.compression_micro_compact` folds, after each reply, the exchanges before the last one.
Only the older replies become a summary. Your own older messages stay in the request word for word, newest
first, in the room that the summary and the recent turns leave: at least an eighth and at most
half of the compression budget (`memory.compression_max_tokens`, or less for a model with a
small window). A message that does not fit is cut to its first 160 characters and marked
`[message shortened]`. The summary says how many had no room even for that. This holds while
the conversation has fewer than `memory.max_turns` saved turns; at that limit the oldest turn
goes with every new one, and the request is made from the `memory.context_window` again. With
`memory.compression_micro_every_n_turns` above 1, the exchanges between two folds can be
summarised together with your messages when they do not fit. Results of tools are not saved with a
conversation, so there are none to fold here; inside a running turn the older ones are cut and
the latest are kept.

### Keep what a summary replaces

With `memory.context_compression` on, Nerva first copies the turns a summary is about to
replace to a private file for that conversation, under `compaction_archive/` in your data
folder. Nothing is copied while `memory.persist` is off. Recall and search do not read
this copy.

By default a failed copy does not stop the summary: Nerva logs the failure and uses the
summary. To make the copy a condition, turn on `memory.compression_checkpoint_required`,
for example with `nerva config set memory.compression_checkpoint_required on`. Nerva then
reads the file back from disk before each summary, and uses the summary only when every
turn it replaces is in the file.

With the setting on, when the copy fails, or the file was emptied or replaced while Nerva
was running, that request goes out with the full history and no summary (older images can
still be dropped). When the full history does not fit the model's window, the turn stops
with "I stopped this turn because its context could not be safely prepared." After an
emptied or replaced file, send the message again: Nerva writes the turns back, reads them
back and continues. Turns that have already left the conversation's history are not
written back. A copy that keeps failing, for example on a full disk, has to be fixed first.

The intent log gets a `memory.precompress_abort` record with the reason each time a failed
copy kept the summary out, and a `memory.precompress_checkpoint` record for each copy that
added turns. With the setting on, that record names `transcript_archive` under `verified`
once the copy was read back. Neither record contains the text of a turn.

#### Take the facts out of them first

The copy keeps the words, but nothing learns from them. With `memory.compression_extract_facts`
on (it ships off), a model on your own computer reads the older messages before they are
summarised and lists the lasting facts in them. It is never a cloud model. The facts are not
saved: they wait for you in **Long-Term Memory** and `/memory pending`, whatever the write
approval switch says, marked as untrusted when the conversation is not
[clean](memory-write-review.md#clean-conversations). Each message is read once, also across a
restart. Text that reads like an instruction, or a fact longer than a memory entry may be, is
left out and counted in the intent log (`memory.precompress_facts`).

It needs living memory (`cognition.enabled`, `cognition.memory_enabled` and
`memory.core_enabled`) and `memory.persist`. What happens when the facts could not be read,
saved and read back from disk depends on `memory.compression_checkpoint_required`:

- **Off:** your message does not wait. The model reads beside it, and a failure is only logged
  and recorded.
- **On:** the conversation stays uncompressed, and a note beside the reply gives the reason, for
  example that the local model did not answer or that 50 changes already wait for you. When it
  does not fit the model's window without a summary, the turn stops as described above. The
  message that starts the reading waits for it at most `memory.compression_max_turn_hold_seconds`
  (10 as shipped). When the model needs longer it keeps reading, and a later message is compressed
  once it is done. `/compress` follows the same rule and changes nothing until then.

While either setting is on, older replies are not rolled into the durable summary of
`memory.compression_micro_compact`, and one made earlier is not used. A conversation in which
only guests wrote, one you imported and one that holds an image are copied and never read for
facts, as the review after a turn skips them too. There the copy alone is required.
The emergency stop ends a reading before its next request. When memory is forgotten, or the
conversation deleted, while the model reads, what it finds from then on is not kept. Facts that
already wait for you stay in the list when you delete their conversation, until you decide them.
If the list is lost, or a decision is no longer among the 200 it keeps, messages that are still
in the chat are read again when they are next about to be compressed.

## /sethome and /channels — where Nerva's own messages go

```
/sethome                in a Telegram chat or topic: Nerva's own messages come here
/sethome off            back to the owner chat
/channels name dev      this chat or topic is now #dev
/channels               the names you have declared
/channels forget dev    remove a name
```

Nerva's own messages to Telegram are the morning and evening brief, scheduled jobs, webhook
notices and direct sends. With a home channel they go there; without one they go to the
owner chat (`autonomy.owner_chat_id`), as before. **Approvals and questions for you always
stay in the owner chat.** In a group, everyone in it reads what is sent there; the reply to
the command says so.

`/remind` sent in Telegram is the exception: the reminder comes back to the chat and topic you
typed it in, and to the home channel when that chat cannot be used. A reminder typed in the app comes
back to its chat when Telegram is not set up. The brief and the retro go to other chats as well when
`autonomy.brief_channels` names them. See
[Get the result in the chat that asked](automations-operations.md#get-the-result-in-the-chat-that-asked).

A reminder that sends files is tied to the chat it was saved for. After you change the home it
is refused, with the reason in its run, until you save the job again; then it goes to the new
home. Such a reminder cannot go to a `#name`.

A name can be used wherever a message is addressed:

- `nerva send --channel '#dev' "Backup finished"` (quote it: a shell treats `#` as a
  comment); `nerva send --list` shows the names. The answer names the end of the chat's number
  and Telegram's number of the message;
- the delivery list of a scheduled job: `nerva jobs edit JOB_ID --options '{"deliver":["#dev"]}'`,
  or the job editor's delivery field;
- the model's `channel_send` tool, which it is offered once a channel has a name. Each
  message is an approval card that shows the chat the name meant and the whole text, in
  Telegram, the HUD, `nerva approvals list` and `nerva chat`. A text can have up to 3,000
  characters (an emoji counts as two), so that one card holds it. If the name means another
  chat by the time you approve, the message is not sent.

A name that is not declared is refused with the list of names that are. A name already in
use is not moved to another chat: forget it first. Names are the ones you declare; Nerva
does not read them from chat titles, which members of a group can change. They are kept in the
`channels.directory` setting and only Telegram chats can be named.

### What Nerva sent is part of the conversation

After a reminder, a brief, a job result, a direct send or an approved reply arrives, Nerva adds
it to the conversation of the chat that received it. A reply such as "do the second one" is
then understood. Sending never waits for this: a turn already running or waiting in that chat
goes first.

- Text Nerva did not write itself (a brief, a webhook, a script's output, a direct send) is
  added as quoted data, not as an instruction.
- Messages longer than 2,000 characters are cut in the conversation, not in the message.
- An answer from an agent that only runs locally is not repeated in the conversation; a note
  says it is in Jobs.
- With `memory.cross_channel_sessions` on there is one shared conversation. Outside text is
  not repeated in it either.
- If a copy cannot be added, the message still counts as delivered, and the hub log has a
  "was not added to its conversation" warning with the reason. A copy still waiting when the
  hub stops is lost.
- A reminder that sends files is added as its text and the number of files.
- Approval cards and notices about the hub itself are not added.
- A message Nerva sent counts as activity in that chat, so your answer still finds it. With
  `sessions.reset_mode` on `idle`, a chat that gets one more often than
  `sessions.idle_minutes` does not reset by itself: send `/new`, or use `daily`.
- A reset by time waits for a person. A conversation that holds only messages Nerva sent, or
  nothing, is kept until someone writes in that chat.

## /verbose — what a long turn shows

```
/verbose                what this Telegram chat shows now
/verbose quiet          a long turn says that it still works
/verbose tools          it also names the tools it uses, and says how each ended
/verbose log            as quiet, and the tools go to a file on this hub
/verbose default        follow the hub's setting again
```

On Telegram Nerva shows the typing sign while it works. After 20 seconds without a word it also
posts one line, "Still working, 2 min.", without a sound. The line changes in place, and it goes
when the answer begins, when the turn ends silent and when you stop it. When an answer pauses
halfway, the line stands under its text instead. While the turn waits for a person it says
"Waiting for an answer." or, when nothing was shown yet, nothing. A line that Telegram did not
remove is tried again twice within the minute. A line that was on screen when the hub died is
removed after the next start; one that stood under a half-written answer stays with that text.

Your own message is marked too, with a reaction that Nerva sets on it:

| Reaction | What it says |
|---|---|
| 👀 | Nerva has this message and works on it, or will when the answer before it is done. It comes a second and a half after the message |
| 👍 | it was answered, or Nerva chose to say nothing |
| 🙏 | the turn ended with something that waits for a person: an approval, or a message kept after Stop |
| 👎 | it was refused, failed, was stopped, was answered only in part, or the answer was not accepted |

A message answered at once is not marked; its answer stands below it. Any other end is marked
always. A command built into Nerva, such as `/restart` or `/goal`, counts as answered once it
replied: its words say whether it was refused by a rule of its own or waits for your approval. When
Nerva cannot say how it ended (the hub closed, Telegram did not confirm the answer, or the answer
will be sent again) it takes 👀 back. A reaction says how the turn ended and does not change
afterwards: 🙏 stays when you have approved. It approves nothing itself, and putting one on a message
of Nerva does nothing. `channels.turn_reactions` in Settings has `private` (as shipped: only in
private chats), `everywhere` (also the group messages Nerva answers) and `off`. Telegram gives a bot
no way to mark a message as read.

With `tools` the line comes at the first tool and lists the last six. Only names and "running",
"done" or "failed" are shown, never what a tool was given or found. They are shown while the
owner's own message is answered. A group shows them only after the owner sent `/verbose tools`
in that group, and then everyone in it reads them.

With `log` each finished tool call adds a line to `channel_tools.jsonl` in the hub's data folder:
the time, a number for the turn, the channel, the tool, how it ended and how long it took. It
names no chat. The file is turned over at 1 MB and the last three are kept.

A chat you did not set follows the verbosity of the chat or of Telegram, when you gave it one
([FLAGS.md](FLAGS.md#llmchannel_overrides-default-)): with `quiet` it shows no line at all, with
`detailed` it shows the tools. Otherwise it follows `channels.tool_progress` in Settings (`quiet` as
shipped). The verbosity of a topic comes before `/verbose`. An answer
written in place is described at `channels.streaming_replies`: an approved reply of more than 400
characters to a Telegram chat is written in place too, in at most four steps, and shows nothing
but the text you approved. With that setting off, both are sent whole.

### Stop an answer or take it back on Telegram

`/cancel` ends the answer that is being written in the chat, at once; when its words are there and it is
still being read aloud, it ends the voice note. Reply to an answer with
`/delete` and every message it is made of goes from the chat, a voice note included. A file that came
with it is a message of its own: reply to that one too.

- **Who may.** You, for any answer. Somebody you let in, only for an answer to their own message, and
  only when you name the commands for them, for example
  `{"telegram": {"dm": ["cancel", "delete"], "group": ["cancel", "delete"]}}` in
  `commands.user_allowed_commands`. In a group Nerva knows you by `autonomy.owner_user_ids`.
- **What stays.** `/delete` works for 48 hours, as long as Telegram lets a bot delete its message, and
  also after a restart. A card that asks for a decision is not deleted. An answer that is still being
  written is stopped first, with `/cancel`. The conversation saved in Nerva keeps the answer; `/undo`
  takes the last exchange out of it.
- Both are in the audit log, without the words. The browser and the voice channel cannot take an
  answer back and say so.

## /verify — check that a project still builds and passes its tests

```
/verify [path]                 the project, its test/lint/build commands, its recipe and evidence
/verify detect [path]          what Nerva detects from the project's files (nothing is run)
/verify save [path]            save the recipe as <project>/.hermes/environment.json
/verify run [phases] [path]    run build and test (or: bootstrap, build, test, all)
/verify start [path]           start the app in the background and see whether it answers
/verify stop [path]            end the app this project has running, with all it started
/verify ledger                 the last checks and whether the evidence ledger is intact
/verify on-stop failed|on|off  hold an answer over a check that failed (as shipped), also over code
                               that nothing checked (on), or never (off)
/verify coding auto|on|off     the coding posture (brief + workspace snapshot)
```

The project is the one the path is in (a git repository, or a folder with `package.json`,
`pyproject.toml`, `go.mod`, `Cargo.toml`, `pom.xml`, a Gradle file, a `Makefile` or a compose
file), else your default project folder (`llm.project_dir`), always inside your file roots.
Detection is Hermes's own recipe code: Node (npm, pnpm, yarn, bun; Next.js, Vite, SvelteKit,
Astro, Remix), Python (Django, FastAPI, Flask, pytest), Go, Rust, Maven, Gradle, Make and
docker compose. A saved `.hermes/environment.json` wins over detection; edit it to change what
`/verify run` runs.

**Running is never a shortcut.** Each command of `/verify run` is a normal `terminal_run`
call: it shows up as an approval card, follows your approval mode, the target policy and the
command denylist, and runs only on a terminal target you enabled. Nothing is queued while the
emergency stop is engaged or while the conversation is in plan mode (a test run executes the
project's code, so it is not a read). When a command waits for your approval the run stops;
approve it, then `/verify run` again continues with the next phase (a full run of the same
check that passed with the project's files unchanged since is not asked again; a run of one test
file never stands in for the suite).

**Starting the app.** `/verify start` asks for the recipe's start command as a
[background program](#processes--programs-that-run-in-the-background-h302) of at most an hour. Once you
approve it, the hub asks the port and the readiness path of the recipe (`port` and `readinessPath` in
`.hermes/environment.json`) until the app answers, and writes what happened in the evidence ledger:
passed when it answered, failed when it ended before it did. That says the project starts and nothing
about its tests, so an edit still waits for those. The port is asked on `127.0.0.1` and `::1`. When something
listens on it already, or another background program was started for it, the app is not started, so
another program is not taken for yours. A recipe without a port starts too, but nothing tells when the app is
ready: write `port` in the saved recipe.

`/verify status` shows the app while it runs, and `/verify stop` ends it. The app is known by the project it
was started for, so both still find it after you changed its start command, removed the saved recipe or
added a script that detection prefers. An agent's start of the recipe's command in the project's folder, and
`/processes restart` of the app, count as the project's app too. Another background program in the folder is named
by `/verify stop` and left alone. While a start still waits for your answer, `/verify start` shows that
request again instead of filing another, and says when the recipe names another command, port or readiness path
by now. A start command that needs a shell (`&&`, pipes) is refused: put it
in a script.

**Evidence.** A finished test, lint or build command of a project — yours or the model's, in the
turn, after your approval or in the background — is recorded with its result in an evidence ledger
(`<data>/verify/evidence.db`). So is one that could not start (`error`), and a check that is not one
of the project's own commands (`adhoc`): a known check program (`ruff check`, `mypy`, `npx vitest`,
`cargo clippy` and others) or a script whose file name begins with `nerva-verify-`. Such a check never
stands for the project's own, and neither writing nor deleting the script counts as an edit. Nerva
cannot tell that any other script is a check, so it is not recorded. Each row is
hash-chained to the one before and anchored in the signed audit log, so a result cannot be
back-dated; `/verify ledger` checks both, and also says when a row is not anchored or when rows
were cut off the end. Any change to the project's files — an approved edit, a command, your own
editor, a `git pull` — makes earlier evidence stale (each result carries a fingerprint of the
files). A command that checks nothing (`--version`, `--collect-only`, `make -n`, `--listTests`)
is not evidence.

**A check that failed keeps the turn open.** When this conversation changed code (not prose), a check
of that project failed and did not pass since, and the model is about to end its turn, Nerva hands the
turn back with the command, how it ended and the last lines it printed. The failure is closed only by
the same check: lint that passes, or a part of a suite that failed (`pytest -k total`), does not close it. (A check that is
not one of the project's own is also closed when one of the project's own passes.) The model gets
another round for each new failure, and for a repair that it did not check, at most twice for the same edits and within the turn's own limit of
steps, and then its last answer stands. A check that you approved after the turn ended is taken up by
the next turn, once. With `/verify on-stop on`, a turn is also handed back once when no full check passed
since the edit; `/verify on-stop off` never hands one back. The model can only ask to run a command,
which again waits for you unless a rule of yours lets it run; a queued check is never reported as a
passing one, and the answer it gave is kept. In plan mode and under the emergency stop nothing is handed back.

Whatever you chose, the line under your answer in the app says when code changed in the conversation
is not checked, and names the check that fails. A program of yours can hold the answer too: see
`verify.before_stop` in [Hooks](HOOKS.md).

**Coding posture.** When the model can edit or run code and the conversation's folder is a
project, its instructions carry a short coding brief and a snapshot taken once per conversation:
branch and upstream (ahead/behind), changed and untracked counts, the uncommitted diff size,
the last three commits and the project's commands. When `file_patch` is offered it also says how this model
is to write an edit: the V4A patch text for the GPT and Codex families, old and new text for every other
model. Both change one file per call; a patch that names another file, or adds, deletes or renames one, is
refused with the reason. Git is run only for a repository whose own
config holds nothing but plain keys (remotes, branches, user name, line endings): a filter, an
include, a `config.worktree`, a partial clone, a signature program, `core.sshCommand` or any
other key means the snapshot says "Git: not read" and names the key, because such a config can
make git run a program. Commit messages and recipe names that look like instructions are
withheld. The project's AGENTS.md and similar files are presented to the model as untrusted
notes, never as rules. `/verify coding off` turns it off. The two `/verify` switches are your
configuration: in managed mode they cannot be changed here.

## /worktree — a copy of the project for this conversation (H474)

```
/worktree new login                              a tree of its own, from the project's current branch
/worktree new login --from origin/main           from a branch, tag or commit you name
/worktree new login --fetch                      ask the remote for its main branch first
/worktree use login                              go on in a tree that is there
/worktree off                                    back to the project folder; the tree stays
/worktree status                                 where this chat works, and what is not committed there
/worktree list                                   every tree: who works in it, where it began, why it stays
/worktree prune [--apply]                        remove what is clean and pushed or merged (first a preview)
/worktree remove login [--archive-ignored]       remove this one, or hear why not
```

Two chats that change the same files get in each other's way. A git worktree is a second folder of the same
repository, on a branch of its own: `/worktree new login` makes `.worktrees/login` on the branch `nerva/login` in the
project (`llm.project_dir`). From the next message this chat reads the project there and its file tools stay inside it.
A command that it asks for still names its own folder on the card.

- **Where it begins.** The answer names the commit. For a branch of a remote it also says when this computer last heard
  of it. `--fetch` asks the remote first: this connects to the address in the project's git settings, over `https` to
  a host on the internet, or to a folder inside your file roots. Nerva gives git no sign-in and follows no redirect,
  so for a private repository, `ssh` or a host at home run `git fetch` yourself and leave `--fetch` out. When the
  fetch fails no tree is made. A branch `nerva/login` that is there already is used as it is, and the answer says so.
- **One chat at a time.** `/worktree use login` is refused while another conversation, a sub-agent or an editor works in
  the tree, and names the conversation: `/worktree off` there lets it go. An archived chat still holds its tree, a deleted one does
  not. With several profiles of Nerva on one project, a profile does not know what another one holds. Trees of
  cards on the board belong to the board.
- **It keeps what is not committed.** `use` goes on with changed and new files as they are, and counts them for you. A restart of
  the hub changes nothing. `/new`, `/undo`, `/retry`, `/compress` and `nerva sessions continue` take the tree along
  to the new conversation, and the old one is back in the project folder. `/branch`, and a copy that an editor makes,
  leave it with the original.
- **When the folder is gone,** the chat says so, and its file tools, `/diff` and `/review` reach nothing until
  `/worktree off`. It does not go on in the project folder by itself.
- **Removing.** Changes that are not committed, and commits that are neither pushed nor merged, are never removed.
  Files that git does not know go into an archive first. `prune` keeps a tree with files that git ignores.
  `/worktree remove login --archive-ignored` lists them and gives you a line with a code. That line archives exactly the
  files you were shown and removes the tree; when one changed since, it does nothing. Of `node_modules`,
  `__pycache__` and the caches of pytest, ruff and mypy no copy is made. [More on what keeps a tree](FLAGS.md).

From a terminal, `nerva chat -w login "fix the login test"` does this in one step: it makes the tree and a conversation
for it, or goes on with the conversation that works there. `--from` and `--fetch` go with a new tree. When it cannot
have the tree, the message is not sent and the exit code is 1.

In the app, open **Projects** in the side column of the chat page (H196). A project is a name for folders of yours, as in
`nerva project`; its git repositories show their trees, called lanes there, each with its branch, where it began, what is not
committed and the chat that works in it. **New lane…** takes a name, a **base branch** from the list and who works in it: a
new chat, the one you have open, or nobody yet. **Move this chat here** attaches the open chat to a lane, also to one of
another project than `llm.project_dir`; in such a chat `/worktree` speaks of that project. **Remove** follows the rules above. The
folder of `llm.project_dir` is always listed; projects with a name need the board (`llm.kanban`).

## /processes — programs that run in the background (H302)

```
/processes                 the newest ones, running and ended
/processes show <id>       the end of what one printed
/processes stop <id>       end it, with everything it started
/processes here            only what was started from this conversation
/processes stop here       end every running program of this conversation
/processes restart <id>    end it and ask for the same command again
```

A build, a server or a long download does not have to finish while the chat waits. When an agent asks
for a command with a time limit in minutes (`background_minutes`), the approval card says that it keeps
running and for how long. Every such start asks you, also where the same command has a standing
approval. Then:

- the agent goes on with other work, reads new output, waits for the end or stops the program
  (`process` tool). Starting one again is a new command and asks again;
- the chat that asked hears once that it ended and how;
- it ends at its time limit (at most a day), once it printed more than its request allows when that names an
  amount (`background_output_mb`), on a stop, on `/pause`, and when the hub stops, with all it
  started. If the hub ends uncleanly, the next start of the hub ends what was left, also what a program
  started that has ended itself by then; on Windows the system does it at once. When the hub cannot tell
  whether something was started by the program, it leaves it alone and the program's record says so;
- its output is kept with credentials masked, the newest two megabytes of it. The records of the last 200
  programs stay.

A program belongs to the conversation it was asked for in. An agent does not stop one that
another conversation started; you can stop any by its id. In the app, **Background work** beside the message box lists the
programs of the open conversation, each with **Stop**. After `/undo`, `/retry`, `/new` or `/compress` the programs go on with
the new conversation, and a copy made with `/branch` has none of them. For a client, `GET /api/processes` and
`POST /api/processes/{id}/stop` take a `session_id`: another conversation's program is then answered as not found.

**On another machine (H588).** The same works on a machine declared for SSH (`target`). There the program does not
end with the hub and does not need the connection:

- the request says so, and names the machine and both limits; without an amount it may print 64 MB. A small
  shell on that machine looks once a second and ends the program with all it started at either limit, so what
  a program prints in its last second can pass the limit on that disk for a moment. No more than the limit is
  brought here;
- its output is read on from where the hub stopped, also after a restart, and nothing comes twice;
- while the machine does not answer, the list says "not known" with the reason, never that the program ended. A
  stop asked for then is carried out once it answers, also by a hub that was started again. Once the time
  limit is over and the machine has not answered for a day, the hub stops asking and says that the end is not known;
- a start whose answer was lost is looked for, not repeated;
- on Linux it is ended with everything it started, also what moved itself into a session of its own, unless that also
  began with an empty environment (`env -i setsid …`). On another system such
  a part is not found once the program that started it has ended, and nothing ends what runs as another user (`sudo`);
  the list says when something could not be ended;
- the machine needs a POSIX shell, `setsid` or `perl`, and an account with a home folder. The output waits there in
  `~/.nerva-jobs` until the hub has it. A server that ends all programs of an account when it signs out
  (`KillUserProcesses=yes` of systemd) ends these too; the list then says that the program is gone;
- the hub asks a machine only while `JARVIS_TERMINAL_TARGETS` and `JARVIS_TERMINAL_SSH_HOST` are on and the machine is
  declared with the same address and account. A program that runs when you take it back ends at its limits. Switching the target off under
  **Execution targets** stops new commands, not the ones that run;
- `ready_port` is for this computer. With `JARVIS_TERMINAL_CHECKPOINTS` on, a command that replaces files does not
  stay in the background.

Eight run at once at most, here and elsewhere together, and no two for the same port when their requests name
one (`ready_port`). The same is in **Build → Automate → Background
programs**, with `nerva processes` (`show <id> --follow` prints as it comes), and `/agents` lists the
running ones. On Linux and macOS the hub does not follow a program that moves itself into a session of its
own (a daemon), and it cannot end one that runs as another user (`sudo`): start those in the foreground instead.
A command in the foreground that is cut off, by its time limit or because you stop the turn, ends with what it
started, a daemon too. What runs as another user goes on, and so does a daemon that cleared its environment.
On Windows a program whose own parent has ended goes on.
One that ends by itself leaves running what it started, unless its target has limits.

## /model, /reasoning, /personality — choose what answers here (H076)

```
/model                                what answers here now, and why (also: /model status)
/model ollama:qwen3:8b                this conversation uses that model
/model ollama:qwen3:8b --once         your next message only
/model ollama:qwen3:8b --global       every conversation without a choice of its own
/model default                        clear this conversation's choice (--global: the hub's)

/reasoning high                       effort: none, minimal, low, medium, high, xhigh, max, ultra
/reasoning none --once                your next message only
/reasoning show · /reasoning hide     show or hide the model's thinking beside its reply

/personality concise --once           a preset for your next message only
```

Choices are kept in `<data home>/runtime_choices.json` and survive a restart. When several
apply, the narrowest wins: a model sent with the message (below), your next message, then the conversation, then the chat or forum
topic, then the channel (both `llm.channel_overrides`), then the hub, then Nerva's own routing. An
agent can have a model of its own (Agents → an agent → Settings): set for one channel it comes
before the channel's, and set for every channel it comes before the hub's. `/model` and
`/personality` alone say which of these is in force, and `/model` lists the agents that have their
own model or are off in this channel.

A `--once` choice is used up when a model answers your next message. If that message is refused,
fails, times out or is stopped, ends at one of the tool loop's limits, or waits for your approval
of an action without an answer, the choice stays, so sending it again uses the same model; it
stays through a restart too. It also stays when the agent's own call failed and a reply was put
together all the same: Nerva errs on the side of asking the chosen model again. A command, a guest's message, a `/loop` wakeup, a conversation's
scheduled instruction and `/bg` do not use it up. A picture sent with your message does.

The choices follow the conversation when it gets a new session id (`/undo`, `/retry`,
`/compress`, `/new`, `/reset`, `/topic new`, a chat's idle or daily rollover). `/open` moves
nothing: the conversation you open has its own. A branch, a continuation or an editor's fork starts with the
conversation's model, effort and personality; a `--once` choice stays with the original. A chat
that shares your main conversation (`memory.cross_channel_sessions`) takes the choices with it
when it starts a new one, and the main conversation keeps them too. A `--once` choice goes with
the chat when your own message there starts the new conversation, and otherwise stays in the main
one; it never covers two messages.

**A chosen model answers or the message is refused.** If its server is down, Nerva says so and
sends the message nowhere; it is never answered by another model or by the cloud instead. When
several agents take part, each of them and the reply put together from their work use that model.
There are two exceptions, and a note with the reply says so. `howard` always works with his
own local model. With a cloud model chosen, an agent that only works locally does its part on the
hub's local model, and a reply that `frigga`, `ultron` or `howard` took part in is written there
too. Nerva's side jobs (`/btw`, titles, summaries) use a local model, not always the one you chose.
`/model default` returns the conversation to normal routing. A name that two local servers both
have must be given with its provider (`lm-studio:` or `ollama:`). If the choices file is
damaged, every conversation is held to local models until you send `/model reset`, which keeps
the damaged file beside the new one.

**A model sent with one message (H364).** The desktop composer has **Options → Model for this
message only**, and a terminal has `--model` and `--provider`:

```
nerva chat "summarise this" --model qwen3:8b --provider ollama --reasoning none
nerva chat "check the plan" --provider gemini        the model this hub uses there
```

It is the same choice as `/model … --once`, under the same rules, but it travels with the message
and is never saved: the next message, a `/loop` wakeup and work the message leaves behind do not
have it. It uses up a `--once` model that was waiting for your next message. The hub checks it before
it keeps or sends anything. A model that is not installed, a provider that is not set up, a cloud
model while `llm.chat_cloud_models` is off, and a cloud model for an agent that only works here are
refused with the reason, and the composer keeps your draft. A guest cannot send one. An effort the
model cannot keep to is refused too, and an effort above what it takes is lowered to the closest one.
The consent to include earlier messages names the model you chose for that message.
A message that waits in a stopped chat keeps its model, and gets none it was written without. The choice
covers messages, skills, `/plan` and `/retry`, but only a local model answers a message that starts with `/`
or carries a skill in the web chat, the desktop and the terminal: a cloud model is refused there with that
reason. `/btw` stays on the local model, and a picture goes to the vision model.
With `nerva chat -i` the two options cover every message from that terminal until you choose a model with `/model`.

**Cloud models.** `/model gemini:…`, `anthropic:…` and `openrouter:…` are refused until an admin
turns on `llm.chat_cloud_models`; turning it off again stops conversations already set to one.
A model that Ollama runs in its own cloud (`…-cloud`, `…:cloud`) cannot be chosen while it is off either,
and a conversation or an agent already set to one stops answering, and says why, until you turn it on
or choose another model.
The command never changes `llm.cloud_fallback`, a hub-wide choice is always local, and
`frigga`, `ultron` and `howard` always answer locally. On the web chat, earlier messages still
go to a cloud model only for a message where you allow it.

**Reasoning.** A cloud model gets the closest level it accepts that is not stronger. A local
model takes only `none` (no thinking), on Ollama, when that model can switch thinking off; the
other levels do not change it. Thinking shown with `/reasoning show` comes from LM Studio,
Ollama, Anthropic or a server that speaks OpenAI's format, goes to you only, never to a group
chat, and is not part of the conversation. Desktop Chat lists it among
[what a reply did](chat-reconnect.md#read-what-a-reply-did-in-order), whether it is shown here or not.

**Pictures.** The image tray shows which vision model gets a picture before you send it, and
that is the model that reads it. It is this conversation's own model when the hub is set to use
the main model for pictures.

**Job pins win.** A scheduled job with its own model is not affected by any of these.

In `nerva chat`, `/model`, `/model 2` and `/model <listed id>` are the client's picker, which
loads a model on the hub; every other form above is sent to the hub.
