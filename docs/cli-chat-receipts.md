# CLI chat receipts

Use `nerva chat --usage-file run.json "your message"` to save a machine-readable
receipt. Add `-z` for scripted execution: a completed answer exits 0; an incomplete
turn exits nonzero and does not print an answer to stdout.

The JSON uses `schema: "nerva.chat.usage.v1"` and is written atomically. It records
the exit code, completion status, timestamps, refusal reason and any pending
approval IDs. A queued approval remains queued; the receipt does not approve it.
A failure to write the file warns on stderr without changing the turn's outcome.

## Requested and observed sessions

- `requested_session_id` records the `--session` argument, or null when absent.
- `session_id` records the valid session ID returned by `POST /chat`, or null when
  the hub did not supply a usable ID. It never falls back to the requested value.

For example, a `/new` turn requested in `topic-a` may select a new session. The
relevant fields in its receipt can be:

```json
{
  "schema": "nerva.chat.usage.v1",
  "status": "completed",
  "completed": true,
  "session_id": "session_new_topic",
  "requested_session_id": "topic-a"
}
```

Use `session_id` to correlate with the session the hub reported. Use
`requested_session_id` to correlate with the request, including when the hub was
unreachable or the request was interrupted. A valid returned ID remains available
for refused or approval-queued chat replies too; session attribution and turn
completion are separate facts.

Missing or malformed response IDs are left null, without trimming or coercion.
Older hubs that omit the field cannot confirm a session through this receipt.
Errors before a decoded chat response also leave it null. Image turns use the
separate vision endpoint and have no observed chat session; `--session` remains
unsupported for an image turn.

Every receipt produced by this version includes `requested_session_id`, even
when null. Older v1 receipts without that key used `session_id` as a caller echo;
do not reinterpret those historical values as hub-confirmed IDs. No stored
receipt is migrated. Tools that previously used `session_id` to recover the
request argument should read `requested_session_id` in new receipts.

## Completion and generation usage

The hub carries source-assigned tool-loop stops in `runtime_stops`, independently
of the final response wording. A specialist's deadline, iteration limit or other
known stop therefore remains incomplete after synthesis rewrites its reply. The
exact thinking-budget exhaustion sentinel is recorded before synthesis too.
Terminal agent timeouts, generation failures, policy refusals and continuation
refusals also carry source-assigned reasons; exception text is not telemetry. Any
known stop, malformed present stop metadata or queued approval prevents one-shot
success and keeps stdout empty. An empty stop list does not prove success: existing
empty-answer and refusal checks still apply. Older hubs that omit this metadata
retain the limits of text-based classification. Interactive chat retains its
normal stdout and exit behavior, while its receipt can report incomplete.

Ctrl-C exits 130 and attempts an interrupted receipt, including when it arrives
while preparing input or printing a decoded response. Already observed session,
usage, stop and queued-approval details remain available. An interrupt cannot
retract text already written to the terminal.

The hub attaches a request-owned `nerva.turn.usage.v1` snapshot to `/chat` replies
and `/chat/stream` end events. The CLI validates it before copying its usage fields
into the receipt. Missing, malformed or legacy snapshots leave those fields null
with `usage_basis` and `cost_basis` set to `unavailable`. Image turns still use the
separate vision endpoint and do not supply this chat snapshot.

Authentication and early owner/session checks retain their HTTP error codes.
When they refuse before a collector returns a snapshot, the CLI still writes a
failure receipt with unavailable usage. A deterministic synthesis fallback can
return completed specialist answers; its failed generation attempt still leaves
usage unknown if the provider supplied no complete counters.

`api_calls` counts accepted generation HTTP dispatch attempts, including retries,
specialists, streamed generation, synchronous response-producing auxiliary calls
and synthesis. It is not a count of successful answers or proof of provider billing.
Control probes, embeddings, audio, background title generation, background review
and cache-management jobs are outside this generation receipt.

`input_tokens` includes ordinary input and cache-read/write input; `output_tokens`
is the provider's output count. Both require complete, valid usage from every
accepted attempt. An earlier retry without usage makes aggregate tokens and cost
unknown, even if a later attempt succeeds. Generation through an unobserved path
also stays unknown. These fields remain independent of session attribution and
whether the turn completed.

| Basis | Meaning |
| --- | --- |
| `usage_basis: measured_zero` | The observed command invoked no generation. Calls and tokens are zero. |
| `usage_basis: provider_complete` | Every counted attempt supplied complete provider counters. |
| `usage_basis: unknown` | Some usage or generation observation is unavailable; token totals are null. |
| `cost_basis: measured_zero` | The observed command invoked no generation. |
| `cost_basis: local_zero` | Complete counters and positive local route/provider evidence; no metered provider cost. |
| `cost_basis: price_table` | Estimate from the exact model's repository rates, dated by `price_verified_at`. |
| `cost_basis: owner_price` | Estimate from the rates the owner declared for a named endpoint. No date: nobody checked them against a price list. |
| `cost_basis: unknown` | No trustworthy complete estimate; `estimated_cost_usd` is null. |

Repository rates are estimates, not invoices. Unsupported cache-write premiums,
known Gemini Pro contexts above 200,000 input tokens, unknown models and ambiguous
model identity do not receive a numeric estimate. A named endpoint (`custom:<key>`) is priced only by the
rates its owner declared, never by its model name, and one total never mixes declared rates with
repository rates. A model name that resembles a
local model cannot establish zero cost on a remote route.

`provider` identifies the HTTP backend adapter and `model` the selected model
confirmed against its request selector. They do not attest which weights a remote
proxy actually served. Mixed provider/model pairs leave the scalar identities
null and appear in `breakdown`, capped at 16 rows; `breakdown_truncated` reports
omitted rows. The top-level totals still cover all observed attempts unless a
collector bound is exceeded, in which case they become unknown. No prompt, tool
argument, credential or endpoint URL is copied into this telemetry.

## Questions the turn asks while it runs (H226)

Run from a terminal (stdin not piped), `nerva chat` answers the turn's own prompts
right where you are, while the turn waits:

- **A question (clarify).** The question and its numbered choices appear on stderr.
  Type a number, a label, several numbers separated by commas when it allows more than
  one, or your own answer. `/cancel` (or an empty input at end of file) declines and the
  turn goes on without an answer. A batch of questions is asked one at a time; each
  answer goes to its own question once. Your answer reaches the same turn as data the
  model must not obey, exactly like an answer typed in the HUD, and it raises the
  turn's taint, so an action built on it still asks for approval.
- **A missing secret (an API key).** The turn names the secret and why it needs it. The
  value is read without echo and sent only to the hub's secret store (the route the
  HUD's Secrets panel uses); the conversation receives the name and its
  `{{secret:NAME}}` handle, never the value. Nothing is printed, logged or written to
  the receipt. An empty line declines. Only the owner is asked: a terminal holding a
  user token, not the admin token, is never offered a secret prompt, and the store
  refuses it. A hub reached over plain http on another machine is never sent a secret.
  The turn can ask only for an upper-case key name (`WEATHER_API_KEY`) that a skill you
  installed and vouched for declares as required — never a provider key, a hub token or
  a key a Nerva component keeps (house, camera, peer and connector keys) — and never once
  it has read a web page, a tool result from outside or another untrusted message. A key
  your administrator manages, or any key in managed mode, is refused. A key already held,
  in the store or in a vault source, is not asked for again.
- **What is Nerva's and what is the turn's.** Lines Nerva prints start at the left edge.
  Everything the model or the turn wrote (a question, a choice, a reason, a card's
  title or command) is shown behind a `│` bar, with direction-changing and invisible
  characters removed, so it cannot pose as a Nerva prompt. Nerva asks for a key only
  with its own `! Nerva needs the key NAME …` line followed by a prompt that does not
  show what you type; an answer that looks like a key or token is never sent as an
  ordinary answer.
- **Approvals (confirm and sudo-class commands).** In Nerva these are approval cards: a
  turn that needs one queues it and stops. After the answer, `nerva chat` shows each
  card the turn queued (tier, reversibility, the exact command or path, the rollback
  plan) and asks `[a]ccept, [r]eject, [d]efer, or Enter to leave it queued`. The
  decision goes through the same admin route as the HUD and `nerva approvals`; there is
  no batch accept, and a terminal without the admin token leaves the card queued.

A script never sees any of this: with stdin piped, `--json`, or `--no-prompts`, nothing
is read from the terminal and the exit codes above are unchanged.

Questions and secret prompts are on as shipped, for an agent that may use tools
(`llm.tool_loop_enabled`). `nerva config set channels.pending_inputs_enabled false` turns
them off within half a minute, without a restart: the model then has no `clarify` or
`request_secret` tool. An unanswered question ends after `agents.clarify_timeout_seconds`
(one hour as shipped) and the turn goes on without the answer.

A program of your own that calls `POST /chat` or `POST /chat/stream` reads the questions with
`GET /chat/pending` or as `clarify` events. If it cannot show one, send the header
`X-Nerva-Pending: none`: the turn is then told at once that nobody can be asked, as it is
for a script. A program that streams and shows the `clarify` event says `X-Nerva-Pending: stream`,
or names its turn with `X-Nerva-Turn-Id`. Without any of these a question is waited for once and
briefly: 30 seconds for it to be read (`POST /chat`), or a minute for the answer
(`POST /chat/stream`), and then the turn goes on.

## The interactive chat: `nerva chat -i` (H224)

`nerva chat -i` keeps a conversation open on the terminal. It needs a terminal on stdin
and stdout, writes no receipt, and refuses the scripted-turn flags (`-f`, `-z`, `--json`,
`--usage-file`, `--no-prompts`, `--save-files`). `MESSAGE` (with `--image PATH` or `--clipboard-image`)
is sent as the chat's first message (H223). `--session`, `-r`/`-c` (the hub's own
sessions), `--agent`, `--reasoning`, `--model` and `--provider` apply to every turn.

**Streaming (H223).** Each turn goes over `POST /chat/stream`: the answer is drawn a whole
line at a time as it arrives (at a newline, or at the last space once it is as wide as
the terminal), every line stripped of control, escape, bidi and zero-width characters,
and the prompt and what you have typed are drawn again under it, so you can keep typing. The
client sends `X-Nerva-Pending: poll`, so
the turn's questions (a clarify question, a missing key) still arrive through
`GET /chat/pending` as below. A hub without the stream route gets `POST /chat`. Every exit
prints `resume this conversation: nerva chat -i -r <id>`; an internal error in the client
ends the chat with one line, exit 1, and the same hint. See
[After a crash](#after-a-crash-h223) for a chat that could print nothing.

**Tools as they run (H003).** Each call is a line when it starts and one when it ends. The hub
sends the tool's name and how the call stands, never what it was given or what it found.

| Line | Meaning |
|---|---|
| `⋯ name` | it runs. After 10 seconds without a result, and then each time twice as long has gone by, it says `(no result yet, 40 s)` |
| `✓ name (ok)` | it ended |
| `✗ name (reason)` | it failed or was refused |
| `! name (needs your approval)` | nothing ran; the card waits for you when the turn ends |
| `■ name (stopped: …)` | the hub ended a loop: the same call again and again, or one that kept failing (only with `llm.tool_loop_stall_halt_enabled`) |

A turn has no such lines while agents may not use tools (`llm.tool_loop_enabled`).

### Keys and mouse

The chat has its own line editor (`agents/cli/line_editor.py`, standard library only), so the keys are
the same on Linux, macOS and Windows. `/keys` lists them.

| Key | What it does |
|---|---|
| Enter | send |
| Alt+Enter, Shift+Enter, `\` and Enter | new line in the message. Shift+Enter works only where the terminal sends it as its own sequence (kitty and other CSI-u terminals, xterm with modifyOtherKeys) |
| Ctrl+C | 1) clear the draft (Ctrl+Y brings it back); 2) on an empty draft while a turn runs, stop it; 3) when idle, arm exit, and a second press within 3 s leaves. Before that it closes a menu, or throws a recording away |
| Ctrl+D | leave (on an empty draft; in a draft it deletes the letter) |
| Ctrl+G, Ctrl+X Ctrl+E, `/edit [text]` | compose in `$VISUAL`/`$EDITOR`. The editor is run without a shell on an owner-only (0600) temporary file, which is removed afterwards; the saved text becomes the draft, and Enter sends it. When the editor fails, the draft is as it was. What a running turn writes meanwhile is drawn after the editor closed |
| Ctrl+V | attach the picture that is on the clipboard now to the next message. A terminal that pastes nothing when the clipboard holds a picture does the same with its own paste key. Text comes with that key (Ctrl+Shift+V, on a Mac Cmd+V) |
| Tab, Shift+Tab | complete: the slash commands this credential may run and their arguments (`POST /api/commands/complete`, so also a skill, a quick command and one the hub learned since; with no answer, the names read at the start), the client commands below, the kinds of reference after an `@` (`@file:`, `@diff`, `@url:`), and `@file:` references as the hub writes them (`GET /api/context-refs`; a path with a space comes quoted). More than one opens a menu: Up, Down, Tab, PageUp and PageDown move in it, Enter or going on typing takes the choice, Esc puts back what you had typed. When no command starts with what you typed (three characters or more), the closest commands by name or description are offered (`/sesion` → `/sessions`, `/quota` → `/usage`; H231). The hub gets 1 s to answer; an unreachable hub is not asked again for 30 s, so Tab never hangs. A name holding a control, bidi or zero-width character is not offered. Shift+Tab outside a menu does nothing: no key approves anything |
| Up, Down | the rows of the draft; past its edge the messages that wait here ([below](#changing-a-message-that-waits-h225)), then the history. The draft you were writing comes back when you go down again, and also after you sent something else in its place |
| Ctrl+R | find in the history as you type; Ctrl+R again goes further back. Enter takes what is found into the draft and does not send it; Ctrl+Y brings what was there |
| Ctrl+O | a menu of the hub's local models (the owner's; it changes the model for every chat, as `/model N` does) |
| Ctrl+X Ctrl+S | a menu of your sessions, as `/switch` |
| Ctrl+X Ctrl+N | send the first message that waits, and only that one: one held here after a Stop, else the first that waits unsent on the hub. A message behind a running turn goes when that ends, and the key says so |
| Ctrl+X Ctrl+D | remove the waiting message that is in the draft |
| Ctrl+X Ctrl+A | answer what the turn asks, or decide on the cards it queued, with a draft you have not finished. Without one, Enter does it |
| Ctrl+X Ctrl+B | speak, see below |
| Esc Esc | discard the draft (Up or Ctrl+Y brings it back) |
| Ctrl+_, Ctrl+X Ctrl+U | undo |
| Ctrl+L | redraw |
| Ctrl+Z | suspend the chat; `fg` brings it back with its draft (Linux, macOS) |
| Ctrl+A E B F P N W U K Y T, Alt+B F D Y U L C, Ctrl+Left and Right | as in a shell |
| paste | a multi-line paste is one message. Terminal sequences in it are left out |

**The mouse** belongs to your terminal, which selects and scrolls with it, until you type `/mouse on`.
Then a click places the cursor or takes a line of a menu, dragging selects in the draft (Alt+W copies
it with OSC 52, Ctrl+X cuts it, typing replaces it; Ctrl+Y brings back what was cut), and the wheel
moves in a menu, in a draft of several rows and in the history. A fast wheel goes three rows at a
time in a menu or a long draft, and one row while Shift, Alt or Ctrl is held. Hold Shift to select text of the
conversation. `/mouse off` ends it, and so does the end of the chat; a chat that was killed cannot,
so then type `reset`. That is why it is off at the start. When another program left the mouse on,
its reports never get into your message.

**Speaking.** A terminal does not say when a key is let go, so Ctrl+X Ctrl+B begins and the same keys
end it, after 60 seconds at most. The hub turns the recording into words, which come into the draft; you send them. It needs a program that
records on the computer you type on (`arecord`, `parec` or SoX; on a Mac SoX or `ffmpeg`; on Windows SoX) and a
hub that understands speech (`nerva channels test voice`). The recording stays in memory. The chat
asks the hub for the microphone like a page of the app, so `voice.mic_surfaces` must hold `hud` and
no page may have it. No key opens the microphone by a slip: Ctrl+B alone moves back a letter.

Client commands, never sent to the hub: `/edit`, `/image PATH` and `/paste-image` (the
next message goes to the vision model with the image, as `--image` does), `/switch`
(choose one of your sessions; `/switch N`, `/switch <id>` or `/switch new`), `/model` (choose the
model of this conversation, from `GET /api/chat/models`, and send that as the hub's `/model`
command; `/model N` switches the hub to one of its local models, which uses the owner's admin route,
so a user token is told no), `/skills` (choose a skill; it begins your next message), `/queue` (messages typed while a turn runs wait here: `/queue drop N`,
`/queue clear`, `/queue edit N` to change one, see below), `/attached` (the files the
replies here handed over; `/attached N [PATH]` saves one), `/copy` (the last
answer to the clipboard through the terminal, OSC 52: base64, so the answer cannot carry
a terminal sequence; a terminal that does not allow OSC 52 ignores it), `/where` (the
working directory, its git branch read from `.git/HEAD`, and the battery; also shown at
start, and the chat warns once per 5 points when the battery is discharging at 15 % or
less), `/mouse on|off`, `/keys`, `/exit`. Any other line, hub slash commands included, is sent
to the hub. During a message continued with a trailing `\`, Ctrl+X Ctrl+E and `/edit`
open the whole draft in the editor and `/exit` discards it: none of them sends the
half-written message.

**Stopping a turn.** Ctrl+C calls `POST /chat/interrupt` for the turn that is on the
wire, named by the session it was sent to (still that one after a `/switch`) or, for the
first turn of a chat that has no session yet, by the turn id the client sent in the
`X-Nerva-Turn-Id` header of `POST /chat` or `POST /chat/stream`. A request that names neither is refused (422):
there is no "stop everything". The hub stops only turns started with the same credential
as the caller. The stopped turn answers *Interrupted. Nothing more was done for this
message.* with a `turn_interrupted` notice: a step that was already running may still
finish, nothing after it is started, and a step already done is not undone. Questions
that turn had asked are dropped. Messages you queued during it are held: Enter sends
them, `/queue clear` drops them. An image turn cannot be stopped this way. An older hub
without the route says so, and the turn runs to its end.

#### Changing a message that waits (H225)

`/queue` numbers the messages that wait behind the running
turn. `/queue edit N` puts message N in your draft. Enter saves it in the place it had, with its
images and skills; Ctrl+C, an empty message or another client command leaves it as it was. Up does
the same without a command: the last message that waits first, then the ones before it. Until
then it is not sent, and neither is what stands behind it. Ctrl+G opens it in `$EDITOR`,
and Enter then saves what the editor wrote. `/queue edit N <new words>` changes it in one line.
Where the terminal has no line editor, `/queue edit N` opens `$EDITOR` at once. A message that you
turn into `/steer …` goes to the running turn. `/queue edit #N <new words>` changes one that waits
on the hub.

#### Switching during a turn

`/switch` while a turn runs takes effect at once for the
next message; the running turn finishes (or is stopped) in its own conversation, and its
reply does not switch you back.

### After a crash (H223)

A chat that was killed, lost its power or had its window closed is offered at the next start:

```text
a chat here ended without closing: /switch web_1a2b goes on with it
```

`/switch` with that id, or `nerva chat -i -r <id>`, opens the conversation as the hub kept it.

- **A reply that was being written goes on.** The hub writes it without a terminal for the time in
  `channels.web_detached_seconds` (30 minutes as shipped) and keeps it that long. The chat then
  shows it from its first word and draws the rest as it comes. Your question is not sent again.
  Later, the finished reply is in the conversation: `/recap` shows the last of it.
- **A message that waited behind that reply was not sent.** The chat says how many there were. Press
  Up to find them. A line you had not sent with Enter is gone.
- **It is offered until you go on with it or close a later chat** with `/exit`, Ctrl+D or Ctrl+C
  twice. Three are named at most, the newest first, and only those of the same hub; the next start
  names the others.
- SIGTERM and a closed terminal end the program with the resume line where it can still be read,
  the terminal's settings put back, and exit code 128 plus the signal's number.

For this each open chat keeps a small file, `open_chats/` beside the history: the hub, the
conversation's id, the number of waiting messages and the process. No word of the conversation is
in it. It is owner-only (0600) and removed when the chat closes. `--no-history` and
`NERVA_CHAT_HISTORY=off` keep none, so nothing is offered then.

### Where it runs

The same tests drive the chat in the terminal of each system
(`.github/workflows/h223-terminal-native.yml`).

| System | What differs |
|---|---|
| Linux, macOS | nothing |
| Windows 10 1809 and later | Ctrl+Z leaves, like Ctrl+D. A console that knows no terminal sequences keeps its own line input: Enter, Ctrl+C, `\` and Enter, and the client commands |

`NERVA_CHAT_EDITOR=readline` runs the chat on GNU readline (on macOS libedit) in the place of its own
editor, as before; a terminal that says it is `dumb` gets that too. It completes without a menu, and has no mouse and none
of Ctrl+G, Ctrl+V, Ctrl+O and the Ctrl+X keys other than Ctrl+X Ctrl+E. With libedit there is no
Alt+Enter either, and a paste of several lines is several messages.

`/keys` lists the keys of the terminal you are in. On a phone (Termux) it is not tested.

**History** is kept in your own config directory, not the hub's data folder (so it is
in no hub backup): `$XDG_CONFIG_HOME/nerva/chat_history.jsonl`, else
`~/.config/nerva/chat_history.jsonl`; `%APPDATA%\Nerva\chat_history.jsonl` on Windows,
`~/Library/Application Support/Nerva/chat_history.jsonl` on macOS. It is owner-only
(0600), the last 1,000 messages, multi-line messages kept whole, and never followed
through a symbolic link. A line that looks like a key or token, or that states a
password, passcode, passphrase or PIN in plain words ("my pin is …", "password: …"), is
never written. To keep no history: `--no-history` for one chat, or
`NERVA_CHAT_HISTORY=off` (also `JARVIS_CHAT_HISTORY`) in your environment for every chat.

Questions a turn asks while it runs, and the approval cards it queued, are announced when they
arrive; press Enter to answer them, or Ctrl+X Ctrl+A when you are in the middle of a message (the same
prompts as above). They open with those keys only, never by themselves in the middle of a word. A card can be
decided while the next reply is being written.

- **The hub is out of reach when you answer.** The chat says that your answer or decision
  may not have arrived, and keeps the question or the card. Press Enter to try again when
  the hub is back. If it had arrived after all, you are not asked a second time.
- **The chat was closed or killed before you decided.** Open the conversation again
  (`nerva chat -i -r <id>` or `/switch`): the owner's terminal says how many approvals
  asked for in it still wait, and Enter shows them. Nothing is approved by itself.
