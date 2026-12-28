# Owner event hooks (G17)

An owner hook is a program you name that Nerva runs when something happens: before or after
a tool call, before a slash command runs or a messenger's message is taken, before an answer over changed code goes out, when a message arrives or a turn ends, when a session starts or ends, after a
slash command, when a model is asked, answers or fails, when a sub-agent or a card of the board begins or ends, when a job ran,
when older messages leave what the model reads, and when an approval is asked for or decided. It is how you make Nerva fit
your machine without writing a plugin: log every command the agent runs, ping your phone
when a turn fails, or refuse a tool call your own script does not like.

Hermes rows: H163 (the HUD section), H514 (consent once, in writing), H021 (`hooks`
verbs), H408 (the lifecycle hooks and their wire protocol), H080 (the hooks on commands, messages and
reactions). Code: `agents/core/hooks/`, `agents/core/command_hooks.py`, `agents/core/channels/message_hooks.py`,
`agents/core/routers/hooks.py`, `frontend/src/panels/hooks.tsx`, `nerva hooks`.

## Adding a hook

From the HUD (Connect → **Hooks**), or:

```bash
nerva hooks add tool.before --guard --matcher 'terminal_*' -- /usr/bin/python3 /home/me/hooks/guard.py
```

Adding a hook **does not make it run**. It queues an approval card in the decision inbox at
the irreversible tier. The card shows the exact command, the event, the tool matcher,
whether the hook is a guard, its timeout, and every file that runs (the program and, for a
shell or an interpreter, its script) with its size and sha256. The hook runs only after a
person accepts that card as it is. A machine decision, an edited card, or a card whose
files changed since you asked is refused.

The hub refuses to define or run hooks until it has an **admin credential**
(`NERVA_ADMIN_TOKEN` or a minted admin token). A hub without one trusts every local program
as the owner, so a hook could decide approval cards for itself.

What a command may be:

- `argv[0]` is an absolute path to a regular file that only you (or the system) can write;
- a launcher that runs something else from its arguments (`env`, `sudo`, `xargs`, `find`,
  `npx`…) is refused; a shell (`/bin/bash`) or an interpreter (`python3`, `node`…) is
  allowed only with a script named by absolute path right after it (no `-c` / `-e`), and
  that script is bound by its hash like the program;
- the hardline denylist applies, and an argument that looks like a key is refused (a
  command line is visible to every process on the host);
- the arguments are fixed. **Nothing from an event is ever put on the command line**: there
  is no placeholder syntax and no shell.

Changing a script after approval stops the hook (`changed_since_approval` in its last run,
"files changed" in the HUD and `nerva hooks doctor`) until you approve it again: **re-approve…**
in the HUD or `nerva hooks enable <id>` queues the card with the new digests in one step (a
guard keeps blocking until then). Approval binds the files on the card, not what they load: a
bound script can still import modules, read files or run programs that are not on it.
Switching a hook off and removing it apply at once. Turning it back on is a new card. To change a hook,
add the new one with `--replaces <id>`: the old one keeps running until the new card is
accepted.

## Approving several hooks

`nerva hooks review` goes through the hooks that wait, one after another, without opening the HUD. It
prints each card whole (when the hook runs, the exact command, and every file with its size and sha256)
and asks for that hook alone: accept, reject, defer, or Enter to leave it waiting. A hook you
deferred is asked about again the next time. It needs a terminal with a person at it. Piped input approves nothing.

Hermes also has `--accept-hooks`, which approves every hook nobody has seen. Nerva has no such switch on
any command, and this is a decision (H021), not a gap: a hook is a program that runs on every matching
event with the hub's rights, and blanket approval stays out of Nerva (H489). One answer per hook gives
the same result for hooks you know, because an approved hook is not asked about again until its files
change.

## Events

Each event is of one of two kinds, and there is no third:

- **may stop it**: Nerva waits for the hook, whose answer can stop what comes next. It can never allow
  something that would be refused. Only `command.before` and `message.before` can also change something: the
  words of a person, under the limits [below](#commands-and-messages);
- **watches**: the hook is told afterwards or beside the work, Nerva does not wait for it, and its answer is not
  used.

`nerva hooks events` prints this list with a sentence for each event.

| Event | Hermes name | A hook | What `extra` carries |
|---|---|---|---|
| `tool.before` | `pre_tool_call` | may stop it | `agent_id` (plus top-level `tool_name`, `tool_input`, `session_id`) |
| `verify.before_stop` | `pre_verify` | may stop it | `root`, `status`, `changed_paths` (at most 50), `changed_count`, `attempt` (plus top-level `session_id`) |
| `command.before` | `pre_command` | may stop it, answer for it, or replace its words | `command`, `args`, `args_exact`, `channel`, `owner` (plus top-level `session_id`) |
| `message.before` | `pre_gateway_dispatch` | may stop it, or replace its text | `channel`, `chat_kind` (`direct`, `room`), `sender`, `text`, `text_exact`, `chars`, `observed` |
| `tool.after` | `post_tool_call` | watches | `status` (plus `tool_name`; never the arguments or the result) |
| `message.received` | `pre_llm_call` | watches | `channel`, `turn_id`, `chars` (never the text) |
| `turn.completed` | `post_llm_call` | watches | `channel`, `turn_id`, `status` (`ok`, `refused`, `error`), `duration_ms` |
| `session.started` | `on_session_start` | watches | nothing (the conversation is the top-level `session_id`) |
| `session.ended` | `on_session_end` | watches | nothing |
| `session.reset` | `on_session_reset` | watches | `previous_session_id`: a chat moved from that conversation to this one |
| `command.completed` | `pre_command` | watches | `command`, `status` (a command that changes the conversation, such as `/new`, is told by the `session` events) |
| `approval.waiting` | none | watches | `task_id`, `kind`, `agent_id`, `risk_tier`: a request began to wait in the decision inbox (never what it asks for) |
| `job.completed` | none | watches | `job_id`, `run_id`, `status` (`ok`, `failed`, or `unknown` when the hub stopped in the middle), `duration_ms` in whole seconds, none when the hub was cut off (never what the job wrote) |
| `context.compacted` | none | watches | `kind` (`turn`, `command`, `rolling`), `method`, `messages_left_out` (plus top-level `session_id`; never the summary) |
| `reaction.changed` | `gateway_platform_event` | watches | `channel`, `chat_kind`, `chat_ref`, `message_ref`, `sender_ref`, `added`, `removed` (the emojis, with a space between them; never the message) |
| `model.requested` | `pre_api_request` | watches | `request_id`, `turn_id`, `agent_id`, `provider`, `model` (never the prompt) |
| `model.completed` | `post_api_request` | watches | the same: `request_id`, `turn_id`, `agent_id`, `provider`, `model`, and `http_status`, `duration_ms` (never the answer) |
| `model.failed` | `api_request_error` | watches | the same: `request_id`, `turn_id`, `agent_id`, `provider`, `model`, and `reason`, `http_status`, `duration_ms` |
| `subagent.started` | `subagent_start` | watches | `subagent_id`, `agent_id`, `child_session_id` (never its task) |
| `subagent.stopped` | `subagent_stop` | watches | `subagent_id`, `agent_id`, `child_session_id`, `status` (`done`, `failed`, `stopped`, `waiting`), `duration_ms` |
| `task.claimed` | `kanban_task_claimed` | watches | `task_id`, `board`, `agent_id`, `run_id` (never the card's text) |
| `task.completed` | `kanban_task_completed` | watches | `task_id`, `board`, `agent_id`, `run_id` |
| `task.blocked` | `kanban_task_blocked` | watches | `task_id`, `board`, `agent_id`, `run_id` |
| `approval.requested` | `pre_approval_request` | watches | `request_id`, `surface`, `command`, `description` (secrets masked) |
| `approval.decided` | `post_approval_response` | watches | `request_id`, `surface`, `command`, `description`, `choice`, `decided_by` |

`turn_id` is the same in every event of one turn, and empty for work that is no turn. `request_id` pairs a
model's request with its end. Each request has one end: `model.completed`, or `model.failed` with `timeout`,
`connection`, `http_error` (see `http_status`), `stopped` (Nerva ended it: a Stop or a time limit) or `error`.
Only a request for an answer that really leaves is told: not a list of models, an embedding or a request that your
rules keep here. `approval.requested` and `approval.decided` come from the smart approval; `approval.waiting` tells
that a request waits for you, whoever may answer it first, and is the one to ping your phone with. There is no event
for your answer. The `task` events tell what the hub does with a
card, not a `nerva kanban` command that you run beside it.

A reaction is told for Telegram only, and only when it came from a person Nerva answers, in a chat it listens to.
In a group the bot must be an administrator, or Telegram does not send it. The three `_ref` values name the same
chat, message or person until the hub restarts, and nothing outside it. An emoji of a pack is `custom:` and its
number. A reaction starts no turn, answers no question and approves nothing.

### Order and time

One program hears the events that it watches in the order they happened, one at a time, also when several hooks run
it: the same command line is one line of events. An event that a hook may stop never waits in that line, so a program
that has both kinds can run twice at the same time. Different programs do not wait for each other, except that
at most four of those that watch run at the same time. One program has at most 32 events in its line, the one it runs on included; more are dropped, and `nerva hooks list` and the Hooks page say how many.
A run that reaches its time limit is killed with everything it started, and the next event follows. When you switch a hook off or remove it,
its run is killed and what waits for it is dropped.

### Where Hermes's 37 events are

Three events have no name there: `approval.waiting`, `job.completed` and `context.compacted`. On stdin their
`hook_event_name` is the Nerva name.

| Hermes event | Here | What differs, or why there is none |
|---|---|---|
| `pre_tool_call` | `tool.before` | It may block a call; it cannot approve one or change its arguments |
| `post_tool_call` | `tool.after` | The tool's name and status, not its arguments or result |
| `pre_verify` | `verify.before_stop` | It may hold an answer over changed code |
| `pre_llm_call` | `message.received` | It only watches: nothing it prints is added to the prompt |
| `post_llm_call` | `turn.completed` | How the turn ended, not what was said |
| `pre_api_request` | `model.requested` | Which model is asked, not the request |
| `post_api_request` | `model.completed` | How long it took, not the answer |
| `api_request_error` | `model.failed` | The kind of failure; the retry goes on as it would without a hook |
| `on_session_start` | `session.started` | The same moment |
| `on_session_end` | `session.ended` | The same moment |
| `on_session_finalize` | `session.ended` | A conversation ends once, when another one takes its place |
| `on_session_reset` | `session.reset` | With both ids |
| `pre_command` | `command.before` | It may stop a command, answer for it, or replace its words where they are only text; command.completed tells how it ended |
| `pre_gateway_dispatch` | `message.before` | It may drop a message or replace its text; it cannot let anybody in: who may write to Nerva is decided by pairing and the channel's list |
| `pre_approval_request` | `approval.requested` | It only watches; the smart approval's requests. approval.waiting tells of every request that waits in the inbox |
| `post_approval_response` | `approval.decided` | It only watches; the smart approval's decisions |
| `subagent_start` | `subagent.started` | The ids, not the task |
| `subagent_stop` | `subagent.stopped` | How it ended, not what it answered |
| `kanban_task_claimed` | `task.claimed` | Changes the hub makes; not those of a command run beside it |
| `kanban_task_completed` | `task.completed` | Changes the hub makes; not those of a command run beside it |
| `kanban_task_blocked` | `task.blocked` | Changes the hub makes; not those of a command run beside it |
| `on_kanban_task_updated` | none | It is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and task.blocked tell what became of a card |
| `on_kanban_worker_spawned` | none | It is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and task.blocked tell what became of a card |
| `on_kanban_worker_exited` | none | It is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and task.blocked tell what became of a card |
| `on_kanban_worker_stale_claim` | none | It is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and task.blocked tell what became of a card |
| `on_kanban_dispatch_tick` | none | It is the board's own bookkeeping, which can happen in every round; task.claimed, task.completed and task.blocked tell what became of a card |
| `on_stream_start` | none | The words of an answer while it is written go to built-in plugins alone (stream_access in their manifest), not to a program started for every piece; turn.completed tells when the answer is there |
| `on_stream_delta` | none | The words of an answer while it is written go to built-in plugins alone (stream_access in their manifest), not to a program started for every piece; turn.completed tells when the answer is there |
| `on_stream_end` | none | The words of an answer while it is written go to built-in plugins alone (stream_access in their manifest), not to a program started for every piece; turn.completed tells when the answer is there |
| `on_interim_message` | none | The words of an answer while it is written go to built-in plugins alone (stream_access in their manifest), not to a program started for every piece; turn.completed tells when the answer is there |
| `gateway_platform_event` | `reaction.changed` | Reactions only; an edited message comes as a message, and who joins a chat is not handed on |
| `pre_transcription` | none | Speech is made into text before a turn begins; message.received tells of the message that came of it |
| `on_skill_lifecycle` | none | A change to a skill is a card or a row on the Skills page, not an event |
| `transform_tool_result` | none | It rewrites what it is given by a model, a tool or a program, and in Nerva a hook may replace only the words of a person, before anything is done with them |
| `transform_terminal_output` | none | It rewrites what it is given by a model, a tool or a program, and in Nerva a hook may replace only the words of a person, before anything is done with them |
| `transform_llm_output` | none | It rewrites what it is given by a model, a tool or a program, and in Nerva a hook may replace only the words of a person, before anything is done with them |
| `transform_api_error_classification` | none | It rewrites what it is given by a model, a tool or a program, and in Nerva a hook may replace only the words of a person, before anything is done with them |

`--matcher` is a name or a glob such as `terminal_*`: of the tool for the `tool` events, of the command for
`command.before` (without its slash), of the channel for `message.before` (`telegram`, `voice`, `widget`…). The
other events take none.

## What a hook reads and may answer

stdin is one JSON object, the same shape Hermes uses, so scripts move between the two:

```json
{"hook_event_name": "pre_tool_call", "event": "tool.before", "tool_name": "terminal_run",
 "tool_input": {"command": "rm -rf build"}, "session_id": "…", "cwd": "<data>/hooks/run",
 "extra": {"agent_id": "jarvis"}, "nerva": {"hook_id": "hk-…", "occurred_at": 1762862400.0, "guard": true}}
```

`tool_input` is the tool call's arguments, cut to size (16,000 characters per string, 48,000
in all) and masked with the same scanners as the approval events: recognised keys, tokens and
catalogue identifiers come through as redaction markers. A secret-scanning guard sees the
masked form.

A `tool.before` hook blocks the call with **exit code 2** (the first 400 characters of
stderr are the reason) or by printing `{"action": "block", "message": "…"}` or
`{"decision": "block", "reason": "…"}`. The model is told the call was blocked by an owner
hook; the reason is masked the same way and handed over fenced as untrusted text, not as
instructions.

A `verify.before_stop` hook answers the same way, and may say `continue` for `block` as Hermes's
`pre_verify` scripts do. It runs when the model wants to end a turn of a conversation that changed code
which these hooks have not let pass yet, and it holds the model's answer: the model gets the message and
goes on. It can do that at most twice for the same changes; then the answer goes out, and the app says that
your program did not let it pass. Each run is a row in the evidence ledger (`/verify ledger`). A hook that
lets the answer pass does not mark the code as checked. It does not run in plan mode.

### Commands and messages

| | `command.before` | `message.before` |
|---|---|---|
| Asked | before a slash command runs, from any door: the app, the terminal, a messenger. Your fixed quick commands, `/new` and its like, and each skill or bundle loaded by its name are asked about too; an alias, as the command it ends at. A word that a terminal or a page handles itself, such as `/quit`, never comes to Nerva | before Nerva takes a message that came through a messenger, the voice of this computer or the website widget. What you write in the app or the terminal is not asked about |
| Asked only after | the sender may run this command | the sender is paired, your rules for the channel let the message through, and it is under the rate limit |
| Stop it | exit code 2, or `{"action": "block", "message": "…"}` (`deny` too) | exit code 2, or `{"action": "drop"}` (`skip`, `block` too). The sender is told nothing (the website widget says `request failed`); the inbox keeps the message and says that a hook dropped it |
| Answer for it | `{"action": "handled", "message": "…"}`, at most 4,000 characters | |
| Replace the words | `{"action": "rewrite", "args": "…"}`, only for `/btw`, `/title`, `/learn`, `/refine` and the commands of an extension. The answer tells what the command read | `{"action": "rewrite", "text": "…"}`, at most 8,000 characters. The inbox shows both texts |

**What none of them can do.** No answer lets a sender in, or runs a command its sender may not run: a hook is not
even asked about those. A replaced message cannot begin with `/` or be one of your reset words, it never answers a
question that waits (an approval among them), and it counts as text from outside on every channel. In the commands
that are not in the list above a word chooses what Nerva does (`/memory approve all`), so a hook cannot change it.

**What is never asked about:** `/stop`, `/pause`, `/resume`, `/restart`, `/cancel`, `/approve`, `/deny`,
`/approvals`, `/plan`, `/help` and `/whoami`. A hook that hangs or stops everything cannot keep you from them. An
answer to a question that Nerva asked in the chat is not asked about either.

A hook reads the text with secrets masked, and at most 40 KB of it. `args_exact` and `text_exact` say whether that is
the whole text as it was written; when it is not, a rewrite is refused (`rewrite_of_a_text_it_did_not_read_whole`),
because it would lose what the hook did not see. Several hooks are asked one after another, each reads what the one
before it left, and together they have 30 seconds. While a hook runs, the message waits, and so do the ones after it
in the same chat. A message can stop the work that runs in its chat before the hook is asked. A guard that fails
stops the command or keeps the message back, and the person who wrote it in a direct chat is told that it was not
passed on; any other hook that fails lets it through.

Nothing else is honoured. `allow`, `approve` and `modify` answers are recorded as ignored:
**a hook can never allow a call** that the approval queue or the Action Kernel would refuse
(it runs before them and they still decide everything they decided before), and it cannot
change a call's arguments. For every other event, nothing a hook prints is read.

**Guards.** If a hook fails (timed out, crashed, exited with neither 0 nor 2, printed
something that is not a JSON object, its files changed since approval, the hub has no admin
credential, the action contract or one of the refusals in the next section stopped it, or the
tool call's hooks used up their 60-second budget), a
hook you marked as a guard (`--guard`, for the events that a hook may stop) blocks the call, the command or the
message, or holds the answer: it fails closed. Any other hook lets it through and the failure is audited (it fails open). A hook store
that cannot be read blocks every tool call, command and message that would be asked about, and holds an answer over changed code (its guards cannot run) until it is fixed or
removed; malformed rows in it are dropped, never run, and audited.

**Off is not a failure.** With `NERVA_HOOKS=0`, in safe mode or while the emergency stop is on,
no hook runs and nothing is blocked, not even by a guard.

## How a run is governed

Before each run: `NERVA_HOOKS` is on (default on; `0` switches every hook off), safe mode is
off, the emergency stop is off, the hub has an admin credential, the hook is still active and
its files still have the approved content, and **the approval queue still holds a person's
acceptance of this exact hook**: the task that activated it is a `hooks.define` card decided
accept by a person, and its stored payload is this hook's whole definition (event, argv,
matcher, guard, timeout, name, every file and its sha256). `hooks.json` is never its own
proof: a row any other program wrote there does not run.

Every run is then checked against the `hook.exec` action contract, with `NERVA_ACTION_KERNEL`
on or off. The run must be on the event you approved (a hook approved for `tool.after` never
runs as `tool.before`). It must use the approved argv, pass the hardline denylist, start in
`<data>/hooks/run`, stay within the approved timeout and carry the approval that activated
it. Otherwise it is refused as `contract_denied:<reason>`. With the kernel on, the Action
Kernel then grants the run as `hook.exec` (risk tier 3), only through that receipt, re-checked
against the queue.

`<data>/hooks` is kept closed to other writers: it is 0700 and `hooks.json` 0600, the HUD file
browser never shows it, and a model file write refuses it (and any `hooks.json` under the data
root) with `hooks_store_protected`.

The run goes through the governed local host transport: the argv verbatim, no shell, the
private working directory `<data>/hooks/run`, an environment with every secret-looking
variable removed (no `*_TOKEN`, `*_KEY`, `*_SECRET`… and no `NERVA_*`/`JARVIS_*` except the
home and profile), the hook's timeout (default 10 s, at most `NERVA_HOOKS_MAX_TIMEOUT_S`,
30 s by default, ceiling 120 s), and output capped at 8 KB. The program runs in its own
process group: at the timeout the whole group is killed (what the hook started too), and a
running hook's group is killed as soon as hooks are switched off, safe mode or the emergency
stop comes on, or the hook is switched off or removed. Observers, the hooks on messages, those on commands and
those on tool calls each have four slots, so none of these makes another wait; all `tool.before` hooks of one call
share a 60-second budget, and so do all `verify.before_stop` hooks of one answer.

While you refuse websites or list the only hosts programs may reach, a hook's connections are held to
that, and where the machine cannot do this the hook does not run (`child_network_not_held`) until you add
`hooks` to `security.child_network_open` (`docs/EGRESS_INVARIANTS.md`).

What this does **not** do: a hook runs as the hub's operating-system user. It can read
whatever that user can read, and Nerva does not sandbox it further. Approve only programs
you trust.

Every run is audited: an intent-log row `hook.run` (actor `hook:<id>`) with the outcome,
reason, exit code and duration, and the last 200 runs in the HUD and `nerva hooks list`. The
intent-log row also carries the run's receipt: `contract` (`hook.exec`), `approved_task_id` (the
approval card that activated the hook), `binding_sha256` (the digest of everything that card
showed), `argv_sha256`, and `kernel` (`on` or `off`). When a hook replaced words, it has the sha256 of the words
before and after, never the words. For a refused run these are what the hook's
stored row claimed; the outcome says it was not accepted.

### Refusals that hold with the kernel on or off

The kernel is off by default. Hooks get the same refusals either way. In each case the hook
does not start, the refusal is in its `hook.run` row, and a guard blocks the tool call.

| Kernel off | Kernel on | When |
|---|---|---|
| `plan_mode` | `kernel_denied` | the conversation is in plan mode |
| `read_only_review` | `kernel_denied` | the run comes from a read-only review |
| `approval_mode_off` | `kernel_queued` | the approval mode is `off` (`ask` and `auto` keep the hook running) |
| `receipt_mismatch` | `kernel_queued` | the hook was switched off, removed or changed after this tool call listed it |
| `governance_unavailable` | `governance_unavailable` | no approval policy is loaded |

With the kernel off, Nerva reads these conditions itself and never calls the kernel, so no
`authorize:hook.exec` audit row is written. The `hook.run` row is then the whole record of the run,
and its receipt names the approval that allowed it.

## Commands

| | |
|---|---|
| `nerva hooks list` | every hook, its state, guard, matcher, file drift, last run and lost events; whether hooks can run here |
| `nerva hooks events` | every event, what a hook may do there, and where Hermes's events are |
| `nerva hooks add <event> [--guard] [--matcher G] [--timeout S] [--name N] [--replaces ID] -- <argv…>` | queue the card |
| `nerva hooks test <id> [--tool T] [--payload-file F]` | run one active hook once on a synthetic event, through the same gates and evaluation (audited as a test) |
| `nerva hooks disable <id>` / `enable <id>` / `remove <id>` | switch off now / ask to turn on or re-approve changed files (a card) / delete now |
| `nerva hooks doctor` | exits non-zero when a hook's files changed or hooks cannot run here |
| `nerva hooks review` | show each hook that waits for approval and ask about it; exits non-zero while one still waits |

HTTP: admin-only `GET /api/hooks`, `POST /api/hooks`, `POST /api/hooks/{id}/disable`,
`POST /api/hooks/{id}/enable`, `POST /api/hooks/{id}/test`, `DELETE /api/hooks/{id}`; writes
must come from this origin as JSON.

## Not built (yet)

- An event for each Hermes name that has none in the map above. Adding text to the model's prompt from a hook is
  among what is not built.
- Rewriting a tool call's arguments (`modify`): refused by design for now.
- Python plugin hooks that veto or rewrite: signed extensions only observe. What may stop or change something is a
  program you approved by its exact files.
