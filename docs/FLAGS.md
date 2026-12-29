# FLAGS.md — action-posture flags: know what flipping costs

Environment flags change what Nerva may do without asking you. **Nearly every flag on
this page ships default-off** (`env_flag` returns False unless explicitly set,
`agents/core/env_config.py:78`); string/list flags are unset by default and the
surface behind them refuses by name. The two exceptions ship **on** because off is the
dangerous setting: `JARVIS_CHANNEL_PAIRING` (an unpaired chat bot answers anyone) and,
since H502, `JARVIS_MCP_STDIO_ENV_BASELINE` (off hands every spawned MCP server the
whole keyring). `NERVA_WORKSPACE_SCHEDULER` also ships on, but does nothing until
`NERVA_WORKSPACE` itself is switched on (off would stop scheduled reports and approval
expiry). The `Default` column of the decision table is the authority. Which flags change the safety
posture, and what a value Nerva cannot read does to each, is the table under "Safety-posture flags"
below (H274). This is what each one actually buys you — and
what it costs. The first three are the posture flags everything else composes with;
verified against code at `75e92811`. The wave-2026-09-06 flags are appended after
them and verified against `214bc5eb`.

## `JARVIS_ACTION_KERNEL`

**Default: OFF.** The gate itself: `agents/core/kernel/flags.py:14`. Unset, every
broker hook no-ops or fails closed (`agents/core/http_client.py:48`,
`agents/core/acquisition/promotion.py:41`).

**What ON changes:** privileged actions cross `kernel.authorize` →
grant/deny/queue (`agents/core/kernel/__init__.py:131`). For request-path brokers
the wave-1 unconditional `ask` floor lifts: a broker enqueues with
`autonomy_level="ask"` by default, but a kernel **GRANT rewrites it to `"act"`**
(`agents/core/autonomy/call_broker.py:262`, `agents/core/channel_reply.py:107`).
That flips the downstream outcome: `act` tasks auto-approve
(`agents/core/autonomy/worker.py:634`); `ask` tasks land BLOCKED in your decision
inbox (`agents/core/autonomy/worker.py:643`).

**A denial is no task.** A request for a new task that the kernel denies is refused where it is
made, with `JARVIS_TASK_MEDIATION` on or off. No card is stored, so neither the policy nor your
approval can run it later. The screens and most commands show the kernel's reason. A few answers say
only that the request was refused: agent tools such as the terminal, the browser and the file tools
(the code kernel_denied), and `/restart` in Telegram. Another hub hears only that its request was not
taken. The rule holds for your own requests that cannot be undone, for a scheduled job's task and
for the hub's own notices. A kernel that fails to answer counts as a denial. Three denials to know:

- **The emergency stop** (Trust, Emergency stop). A notice the hub would have sent you meanwhile is
  not kept and does not come after the release. A problem that is still open stays in the
  observer's list (`GET /autonomy/observer`).
- **The loop breaker.** More than ten requests of one kind in a minute open it, for example the
  eleventh file delete. From then on every new task is refused, of any kind, until you reset it in
  Trust, Loop Breaker (`POST /api/security/loop-breaker/reset`) or restart the hub. One meeting
  transcript, one import, one pass of the hub's watchers, one pass of the learning jobs and one
  approved desktop or browser plan, with all its steps, each count as one request per kind. Most
  callers from outside cannot open it: each remote room member and each other agent (A2A) is counted
  by itself, webhooks as one caller, and so are website visitors, guests of the API and guests of
  MCP. A guest in Telegram is not counted apart: what a plugin or a write-back asks for during a
  guest's turn there counts with your own requests. A caller counted apart that asks for more than
  ten things of one kind in a minute is refused until
  its earlier ones are a minute old, and everybody else goes on. While the breaker is open they are
  refused too.
- **A budget** (`JARVIS_BUDGET_MAX_TOKENS` and its siblings).

**Your answer is asked about too.** With `JARVIS_TASK_MEDIATION` off, the kernel gets the exact request
again when you approve or edit a waiting card. Its answer is valid for 24 hours. A stop that came later
does not hold a card with a valid answer. An edit, or a card without one, is refused while the kernel
denies it: the card stays as it was, and you see why and what lifts the stop. While the emergency stop
is on you can still approve a card the kernel has answered before: it waits for the release. An approved
card that starts more than 24 hours after the last answer is put to the kernel once more. A denial then
ends the task as failed, with the reason. The loop breaker does not count these questions.

**What stays gated anyway (honest limits of ON):**

- Policy floor survives: the worker keeps the *stricter* of requested level and
  policy outcome — money over cap/daily-ceiling still asks
  (`agents/core/autonomy/policy.py:230`, `agents/core/autonomy/worker.py:608`).
- Taint forces ask: tainted payload or untrusted origin escalates GRANT→QUEUE
  (`agents/core/kernel/__init__.py:224`; `agents/core/autonomy/worker.py:537`).
- Kernel QUEUE floors back to ASK (`agents/core/autonomy/worker.py:350`).
- Permanent owner floors a GRANT cannot bypass: skill installs
  (`agents/core/kernel/registry.py:96`) and house security-control confirmation
  (`agents/core/kernel/registry.py:87`).

**Gated surface:** the KERNEL-classed kinds in `ACTION_REGISTRY`
(`agents/core/kernel/registry.py:32`): calls, social, write-back, payments,
plugin egress, MCP mutations, host control, Tool-RPC, repo sync, admin
kill-switch/capability-issue, KG writes, media present/restore, desktop steps,
house control/security/recovery, channel replies, skill installs. Not gated:
internal KG ingestion writes directly by design (`registry.py:68`). Unclassified
kinds stay `PENDING_KERNEL` debt until their wave lands (`registry.py:26`).

**Risk delta vs OFF:** OFF, nothing executes without your inbox approval except
whatever legacy direct paths exist. ON, reversible actions that policy scores
ACT/NOTIFY execute autonomously on a GRANT — you find out from logs, not cards.
Money caps, taint, kill-switch, and the permanent floors above still hold.

## `JARVIS_TASK_MEDIATION`

**Default: `off`.** It decides whether a queued task needs a signed record before it may
run: what was asked, that the Action Kernel allowed it, and when it ran. With `enforce`, a
task that was put in the database by another way, or changed after it was signed, never runs.

| Value | New tasks | Tasks already waiting |
|---|---|---|
| `off` | run as the policy and your approvals decide, without a signed record | the same |
| `enforce` | get a signed record, valid for 24 hours, when the Action Kernel allows them; refused otherwise | those without a valid record never run: a task is quarantined at the start, a card for your decision once you approve it. One whose record is whole and only older than 24 hours is expired instead |
| `hold` | refused, if they need a signed record | the same quarantine; no signed task runs, and the records are kept |

**A card has 24 hours under `enforce`.** Each card gets that deadline by itself, or the shorter one of
`autonomy.approval_expiry_minutes`. After it the card is `expired` and can no longer be approved. A card
you approved in time and that something held for longer also ends as `expired`. Nothing runs and
`ungoverned_detected` does not rise; make the request again. A signed request cannot be edited: reject
the card and make the request again. The refused answer says which of the two it was.

`enforce` needs `JARVIS_ACTION_KERNEL=1`. Without it the hub refuses every new task that
needs a signed record: approval cards, tasks from scheduled jobs and its own alerts. A hub
that starts in `enforce` or `hold` with the kernel off says this in its log. Read what the
kernel switch changes above before you set it: it also lets granted reversible actions run
without a card. Any other value of `JARVIS_TASK_MEDIATION` stops the start.

**Check first.** `nerva doctor` answers in its row `task_mediation` whether `enforce` would
work, while the mode is still `off`:

- the mode, and whether the Action Kernel is on. Both are read from this shell and from the
  `.env` files the hub reads. A value that only the hub's service has is pointed out when the
  hub runs, and then the doctor has to be run with the same values;
- the signing key (`JARVIS_AUDIT_KEY`, or `intent_log.key` in `JARVIS_KEY_DIR`) and the head
  file `security/task_mediation_head.json`, which has to match the queue database and which
  the account that runs the doctor has to be able to replace. On a new install neither exists
  yet, and the hub makes both;
- the waiting tasks that would be set aside, and the cards that could not run after you
  approve them. Let them finish, or answer them, before you change the mode;
- the kinds of request that would be refused because the hub cannot sign them: its own, those
  in your enabled scheduled jobs, and those queued in the last 30 days. A tool of a connected
  MCP server is accepted only while that server is connected.

The row is `ok` while the mode is `off`, with one `before enforce:` line for each thing to
settle, and `warn` when the mode is on and something is missing. It works on copies in memory
and changes none of your data. It cannot tell whether the kernel will allow a given request: the
emergency stop, a budget or the loop breaker can still refuse one.

To stop on an install with real tasks, set `hold`, not `off`: it keeps the signed records and
runs nothing.

## `JARVIS_UNIFIED_ACTION_API`

**Default: OFF.** Constant: `UNIFIED_ACTION_ENV`
(`agents/core/capability_actions.py:17`). It arms the `CapabilityActionAPI`
facade that house/media/desktop run through **exclusively** — there is no
unmediated fallback ("refuses honestly instead of driving devices unmediated",
`media_present` in `agents/core/routers/media_director.py`).

**Why BOTH flags:** `perform()` checks the unified flag first, then the kernel
flag — either unset returns `disabled`
(`agents/core/capability_actions.py:129`). So `JARVIS_ACTION_KERNEL=1` alone
lights nothing on these facades, and the unified flag alone has no authorizer
that will ever GRANT. All three facades bind it:
house (`agents/core/house/actuation.py:365`), media
(`perform_media` in `agents/core/routers/media_director.py`), desktop
(`agents/core/desktop_operator.py:188`).

**End-to-end — `POST /api/media/present`:** the route builds a request-scoped
facade whose authorizer is the bound kernel (`make_action_kernel`,
`perform_media` in `agents/core/routers/media_director.py`), registers
`action:media.present` (`register_media_capability` in `agents/core/media_director.py`), then `perform()`:
missing required params → `refused` before any authorization
(`capability_actions.py:139`); kernel DENY → `refused`, QUEUE → a card in the
decision queue, GRANT → handler runs (`capability_actions.py:175`). With either
flag off the same POST returns `status: "disabled"` — a refusal, never a device
command.

**A present or a restore waits for a person.** The policy has no rule for `media.present` and
`media.restore`, so the kernel queues both. The answer is then `status: "queued"` with a
`task_id`: that card waits in Work > Decisions and names the file or address and the device.
Accepting it runs the action once, on the hub's next autonomy pass (`agents/core/media_approval.py`);
rejecting it runs nothing. The same request again answers with the card that
already waits, or that was accepted and has not run yet. A card for content marked `private` is not
pushed to Telegram, and its title says "private content", so the daily brief there does not name the
file either. The file is on the card itself.

- A request that could not run gets no card: an unknown device, a missing file, a device without
  a driver, a busy device (`session_etiquette`; `urgency: "high"` may interrupt it) or a restore
  with nothing to restore answers `refused` with the reason.
- A catalog id or a search is settled when you ask: the card names the file it found, and that file
  plays, whatever is added to the catalog later. A card for `presence:auto` needs you in the room
  again when it runs.
- The hub checks again before it plays. It refuses when the device was registered anew under
  another name, kind or room (`device_changed`), when something else plays than what a restore card
  showed (`session_changed`), when the file is gone, when the device is busy again or when one of the
  flags above is off. Editing the card is not supported: reject it and ask again.
- An accepted card waits, and then plays, when the emergency stop is released or the hours of the
  night shift end (`autonomy.night_shift`, off by default).
- To try it without a real player, set `JARVIS_MEDIA_DRIVERS=local_file`, name a folder in
  `JARVIS_MEDIA_ROOTS` and register a device of kind `local`. It keeps the state of a player and
  makes no sound.
- **A real device is a browser page** (H535): with `JARVIS_MEDIA_DRIVERS=browser_tab` a TV or a tablet that
  has `/screen` open plays and shows ([Screens in the house](manual/screens.md),
  `agents/core/media_screens.py`). The page holds a key that a one-use code gave it; the key reads that
  screen's own command, and the clip has a ticket that ends with the command. `verified` is the page's
  report about its own player. A file no browser plays (`unsupported_media_type`), a screen that is not
  paired (`screen_not_paired`) or whose page is not open (`screen_not_connected`) is refused without a
  card. When the page does not answer or cannot play the file, the result is `failed` and what played
  before goes on. Once a film has ended, the next request there interrupts nothing.

**The model's `speak` tool (H313) takes the same facade.** Registered only while
`JARVIS_MEDIA_DIRECTOR` is on, it is a gated ToolRPC tool (owner at the HUD or
voice loop only — never inbound, guest or unattended turns): the call is an
approval card naming the device, raised through the kernel as the exact
`toolrpc.speak` row it becomes, and only that accepted row synthesizes the clip
and `perform()`s `action:media.present` in `announce` mode; the kernel's `queue`
on that present is honoured as the accepted row and logged as
`speak.durably_approved`. No card is raised that could only be refused: with
either flag off, no bound kernel, no media root, no speech backend, no driver
for the device, or (for `presence:auto`) no configured presence room with a
speaker, the call refuses by name (`unified_action_api_disabled`,
`action_kernel_disabled`, `kernel_unavailable`, `media_root_unconfigured`,
`tts_unavailable`, `no_media_driver`, `presence_room_unconfigured`). It never
reaches a driver itself. Clips live under `<first JARVIS_MEDIA_ROOTS>/.nerva-speak`
(owner-only files; the newest 16 are kept because an async driver may still be
streaming one, and partial writes older than 5 minutes are removed). An
`announce` session never holds its device: the next present there is not refused
by etiquette and spends no interrupt budget, and what the announcement cut into
stays the restore point.

**Risk delta vs OFF:** OFF, these surfaces are inert refusals. ON, house
mutations / media playback / desktop steps can complete on a kernel GRANT
(house security control still demands owner confirmation,
`registry.py:87`). This is the flag that makes the smart-home story real — flip
it deliberately, together with the kernel flag.


---

## Wave 2026-09-06 flags (all default OFF)

Seventeen slices landed on 2026-09-06 (`opus-integration`, PR #1039). Each new
capability sits behind its own flag; none of them changes behaviour until it is set,
and every privileged effect behind them still crosses the Action Kernel.

### `JARVIS_PERMISSION_LEDGER`

**Default: OFF.** Read per call via `agents.core.env_config.env_flag`
(`PermissionLedger(enabled=…)` overrides it for tests).

**OFF:** `PermissionLedger.check()` answers `allow` for legacy callers and records
nothing — today's behaviour, byte-identical.
**ON:** first contact with an app / site / OS-input device / file root / terminal
target answers `ask`; grants are widened **only** through the `permission.grant`
approval task (EXTERNAL tier → decision inbox, applied from the human-decided task);
the curated default-deny list (banks, brokerages, crypto wallets, password managers,
SSO IdPs, adult; secret file roots) and any `never` row always deny.
**Cost:** more approval cards the first time Nerva touches something new.
**Revert:** unset + restart; `never` rows and the SQLite ledger survive, inert.
**Not behind this flag:** the timed permission for file edits in the next section. It is
recorded in the same ledger whether the flag is on or off.

### `JARVIS_FILE_TOOLS` · `JARVIS_FILE_ROOTS` · `JARVIS_FILE_MAX_BYTES`

**Defaults: OFF · `<data root>/workspace` · `2000000`.**

**OFF:** `register_file_tools` is a no-op — **no file tool exists on the ToolRPC
allowlist at all**.
**ON:** `file_read` / `file_list` / `file_search` are ungated *inside* `JARVIS_FILE_ROOTS`
(no `..`, no symlink escape, secret-looking names refused, bytes/entries/matches bounded;
`file_search` is a *literal* content search by default, a regex search with `regex=true` (Python
`re` syntax and Unicode semantics, run in a child process killed at the 10 s deadline, so no pattern
can pin the host — ripgrep is deliberately not used: its `\w \b \s` differ from Python's and its
output cannot be bounded; a nested unbounded repeat such as `(a+)+` and a construct whose meaning
depends on the regex flavour such as `[[:alpha:]]` are refused, and a pattern Python cannot finish
stops with `stopped_by: "deadline"`) and a recursive file finder with `glob` alone (`*.{py,md}`
alternation, a leading `!` to negate); `node_modules`, `venv`/`.venv`, `__pycache__`, `dist`,
`build`, `target`, `.tox`, tool caches and plain directory names in the root's `.gitignore` are not
entered unless `include_ignored=true` (reported as `ignored`) — each reports every cap
it hit; `file_read` returns a `.pdf`/`.docx` as extracted text when `pypdf`/`python-docx` is
installed — both are declared in `requirements.txt` / `requirements-beta.txt` and their
hash-pinned locks, so a default install has them — and names the missing parser otherwise);
`file_write` / `file_delete` are **gated** ask-tier ToolRPC tasks
(`toolrpc.file_write`, `toolrpc.file_delete`) that snapshot the previous bytes before
touching the file, cross the kernel as `file.write`, and are reversible through
`restore_snapshot(ref)`.

**File edits without asking, for a while (H066, H192).** There is no switch that suspends
approvals (H489). The one timed mode is narrow: in the desktop, open the composer's
**Options → Allow file edits without asking, for a while**, name one folder and choose 15, 30
or 60 minutes. That files a `permission.grant` card, which you approve in the line at the top
of the page or in the inbox. Until it ends, `file_write` and `file_patch` run in that one chat
and that one folder without a card, and the model gets the result in the same turn.

- The line stays on every page of the desktop, on Glance and in the floating window, with the
  folder, the chat, the end time and the minutes left, and **Stop** ends it at once. So does a
  restart of the hub. You ask for it and approve it in the main window or the inbox only. The
  terminal and the `/os/` page do not show it.
- These still ask: deletes, commands, hidden files, hard links, files that steer a later run
  (`AGENTS.md` and the like), new code with a warning, other folders, other chats, Telegram and
  other channels, a program that speaks with an API key, sub-agents, and the ninth edit in one
  minute (the hub-wide loop breaker trips above ten).
- It works only in a chat of which the hub knows that everything in it is text you typed there,
  answers a model made from that, and files of the folder you named. The hub does not look for
  bad sources; it vouches for these three, and the first thing it cannot vouch for makes every
  later edit in that chat ask. The card then says why, and so does the line. It is checked when
  you ask for the permission and again at each edit. It does not matter whether the model runs on
  this computer, on another one or in a cloud. Among what ends it:
  - something looked up for a message before the model runs. Words such as *search*, *find*,
    *news*, *weather*, *email* or *agenda* in your message start that lookup;
  - the answer of any tool other than `file_read`, `file_list`, `file_search`, `file_write` and
    `file_patch`, or one of these on a file outside the folder, or the reason an owner hook gives
    when it blocks a call;
  - the answer of a slash command or a skill that is kept in the chat (`/delegations collect`,
    `/loop`, `/approvals`);
  - an attached file, a quote, a picture, a personality, the instructions of a channel, a loaded
    skill, or the description of a skill you added;
  - guidance you send into an answer while it is being written (**Steer** in the composer, or `/steer`),
    because the chat does not keep it;
  - what a project says about itself, when the working folder (`llm.project_dir`, else the first of
    `JARVIS_FILE_ROOTS`) is one: its `AGENTS.md` or a file like it, its last commits, its commands.
    Switch off the setting *Read the project's convention files* and send `/verify on-stop off` to keep
    these out of prompts;
  - saved memory in the prompt (`nerva memory off` takes it out) and long-term recall
    (`memory.recall_enabled`, off by default). A desktop chat sends neither to a model that is not on
    this computer, so there they do not count;
  - the tools of an MCP server, whose descriptions come from that server;
  - anything another part of the hub writes into the chat: a job result, a notice, a turn the hub
    starts by itself.
- A chat the hub did not follow from its first message is not known at all: a job result opened
  with **Continue in chat**, a copy (`/undo`, `/retry`, `/branch`, `/compress`), an import, and
  every chat from before the hub last started. The permission itself also ends with a restart,
  and after one it can only be asked for in a new chat.
- Two things the hub cannot see count as yours: text you paste or pipe into a message, and a file
  in the named folder, whoever wrote it. Do not name a folder with files you do not trust.
- Only a turn that your own message starts uses it. A turn the hub starts by itself in the same
  chat, with nobody there, still asks: a `/loop` wakeup, a recurring instruction (`/heartbeat`),
  background work (`/bg`). A scheduled job does not use it either; it is
  offered the writing tools only when `llm.internal_actuation` is on, and then its edits ask.
- An approval mode stricter than when you asked for this, and the emergency stop, win over it.
- Every edit is still a task that crosses the Action Kernel (when it is on), and the ledger's audit log has the
  request, the approval, each use with its file, and the end.
- Your home folder as a whole, a whole disk and the folders of the hub itself are refused.

**Terminal commands without asking, one narrow class at a time (H482).** Every `terminal_run`
asks. When you have approved the same kind of command several times, Nerva can propose a rule for
it. A rule starts only with your approval of its card, and it ends when you revoke it.

```
nerva approvals test 'cargo test a'  # how the checks read it, what they answer, which rule covers it; never runs it
nerva approvals suggest              # what your own approvals speak for; changes nothing
nerva approvals suggest --apply 1    # files a card for number 1
nerva approvals accept 42            # your answer; from now on the command runs
nerva approvals rules                # what runs without asking, and what waits
nerva approvals revoke 1a2b3c4d      # it asks again at once
nerva approvals allow 'cargo test *' --folder /srv/work    # the same card, without a suggestion
```

The desktop shows the same lists in **Trust → Permissions**; the card is answered in the
Decision Inbox.

- **What is proposed.** A command you approved three times or more, with approvals that the signed
  audit log records too. When the log does not verify, nothing is proposed. It is the exact command
  if it was always the same, else the program, its subcommand and options and a last `*`. One
  command of the class that you refused keeps the class out. For both, `/usr/bin/git push`, `g''it push`
  and `git  push` are one command, but a rule in force covers a program only by its name: with a path
  in front the command asks. A proposal you declined or a rule
  you revoked is not proposed again for the same place. Only the last 1000 terminal requests are read.
- **What a rule covers.** One agent, one target, one folder, one pattern. `*` stands for further
  words that are not options and that name nothing outside the folder: `cargo test *` covers
  `cargo test parser` and still asks for `cargo test --config x`, `cargo test ../other` and
  `cargo test x; ls`. Write an option into the rule to include it. In a rule for another computer
  or for the sandbox, links inside the folder cannot be checked.
- **What cannot be a rule**, however often you approved it: shells, wrappers such as `sudo` and
  `xargs`, containers, programs that administer the computer, remove files or move data, editors,
  database clients, other agents and `nerva` itself; options that run code or force something (`-c`,
  `--eval`, `--force`); words such as `clean`, `delete`, `reset`, `checkout`, `publish` and
  `config`; and whatever the terminal warnings, the hardline list
  or `JARVIS_SMART_APPROVAL_DENY` name. A `*` may not choose the program or script that is run either:
  `python *` and `uv run python *` are refused, `uv run pytest *` is not. The lists cannot know every
  program or option, so read the card: a rule
  for a program that runs what a project tells it (`npm run`, `make`, `cargo test`) runs that project's
  code.
- **When it is used.** Only in a turn your own message started on the desktop, the web or the CLI,
  in a conversation the hub followed from its first message and that read no text from outside (the web,
  an MCP server, a guest; a file on this computer or what a command printed does not count unless it looks
  like an injected instruction), with the approval mode on `auto` and the Action Kernel on. Telegram, sub-agents, scheduled jobs, loops and board tasks ask as before, and so does
  the ninth action in one minute (file edits without asking count in the same eight).
- A rule pauses, and says why, while the target leads somewhere else than when you approved it.
- Each command is still a task that crosses every terminal check. The audit log records which rule
  let it through, never as your decision.

`JARVIS_FILE_ROOTS` is a comma list of **absolute** roots; `JARVIS_FILE_MAX_BYTES`
(minimum 1) caps both read and write. A configured root that is, contains or lies inside the
Nerva Workspace's company data (`<data root>/business`, compared by real path: `~`, `..` and
symlinks resolved) is dropped by `FileScope.from_env()` with one WARNING per root per process, and
when no root is left the default applies (NWS-17). Nothing is dropped while
`NERVA_WORKSPACE` is off and `business/` does not exist.

**What the file tools never touch, however broad the roots (H505).** Name your home folder as a
root and these are still refused:

- **Credential stores and secret-looking names** — `.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`,
  `.azure`, `.config/gh`, `.config/gcloud`, `.password-store`, `.git`; `.env`, `.envrc`, `.env.*`,
  `.netrc`, `_netrc`, `.pgpass`, `.npmrc`, `.pypirc`, `.git-credentials`; key and certificate files
  (`id_rsa*`, `*.pem`, `*.key`, …); and any name with a word such as `key`, `token`, `secret`,
  `password`, `credential` or `auth` in it as a whole word (`api_key.txt`, not `keyboard.md`).
- **System files** — `passwd`, `opasswd`, `shadow`, `gshadow`, `sudoers`, `sudoers.d` and the
  `/etc/systemd` tree.
- **Everything in Nerva's data root except its content folders.** Open are `workspace/`,
  `outputs/`, `reports/`, `media/generated/`, `plans/` (the files `/plan` writes), `drive_ai/` (your
  synced Drive documents), `souls/` (a profile's personas; the card for a change says that the file
  steers future runs) and, for the board, each card's own folder and attachments. All the rest
  is refused without being listed by name — databases, consent and permission stores, hooks,
  scripts, skills, sessions, logs, backups — so a store that a later version adds is refused too.
  The open folders are `_HUB_CONTENT_DIRS` in `agents/core/file_tools.py`. The same holds for the
  data root of every other profile of this installation and for what Nerva keeps beside a data root
  (`…-forget-archives`, `.…-channel-claims`, `.…-artifacts.lock`, a packaged install's `skills/`).
  `~/.config/jarvis`, where backup and signing keys are kept, is refused as a whole.

A root you put *on or inside* one of these folders (say `<data root>/logs` or `~/.ssh`) opens
nothing: Nerva logs one WARNING with the setting and the folder. Move the files into `workspace/`, or
name another folder.

Any of these, named directly, gets `secret_path` from all six tools (`file_read`, `file_list`,
`file_search`, `file_write`, `file_patch`, `file_delete`), and a refused write never becomes an
approval card. Inside a folder you list or search, they are left out and counted under `hidden`.

**Where the file tools may write (H505).** Set `JARVIS_FILE_WRITE_ROOTS` (also read as
`NERVA_FILE_WRITE_ROOTS`) to a comma list of **absolute** folders, and `file_write`, `file_patch`
and `file_delete` are refused outside them (`outside_scope`) before any approval card exists — in
the main chat, in a `/worktree` session, in a delegated child's tree and in a board card's
workspace (list the board's workspace folder too if cards should write there). A card approved
earlier that runs after you narrowed the setting and restarted is refused the same way. Reading
is not narrowed; the refusals above still apply inside a write root; and a write root never
widens anything — a folder the turn cannot read stays unwritable. A folder the setting names
that Nerva refuses (company data, as for `JARVIS_FILE_ROOTS` above) is dropped with one WARNING;
if that leaves none, nothing is writable — no default takes over — and one more WARNING says so.
Unset or blank, a write may land wherever a read may.

**Limits — defence in depth, not a sandbox.** All of this binds the six file tools only. A
terminal command you approve runs as the hub's user under the terminal's own approval, not under
this list or the write roots. Names are matched by convention, so a secret in an ordinarily named
file is not recognised. A store you moved out of the data root, with its own setting (such as
`JARVIS_KEY_DIR` or `JARVIS_FORGET_ARCHIVE_DIR`) or with a link, is an ordinary file where it now
lies: do not put such a folder in `JARVIS_FILE_ROOTS`. A restore you run yourself
(`restore_snapshot`, a checkpoint rollback) is not held to the write roots.

**Cost:** the model loop can read and — after your approval — replace or delete files
inside the roots you named. What a file was before each change is kept as a checkpoint until you
clear it ([below](#jarvis_terminal_checkpoints)).
**Revert:** unset + restart; the tools disappear from the allowlist.

### `JARVIS_TERMINAL_CHECKPOINTS`

**Default: OFF.** The file tools keep a checkpoint of each change without it. This one is for commands.

**ON:** before an approved command that can delete or replace files runs on this computer, the files of
its folder are kept, and compared again when it ends. That is `rm`, `rmdir`, `mv`, `cp`, `install`,
`truncate`, `dd`, `shred`, `sed -i` and `git checkout`, `restore`, `reset` and `clean`. What any other
program changes is not kept. If the copy cannot be made, the command does not run.

**On another machine (SSH).** The same holds for an approved command on a machine from
`JARVIS_TERMINAL_SSH_HOSTS`: the files of the folder it runs in are copied to this computer first, and read
again when it ended, failed, or its line broke. There, a command is also recognised behind `sudo` or `env`
and inside `sh -c`, and so are `tee`, `unlink`, `patch`, `rsync`, `perl -i`, `find -delete`, `find -exec` and
the other `git` commands that change files.

- The list shows the folder as `ssh://NAME/folder`. A restore looks at the machine first, puts a file back
  only where it still is what the command left, and names the others. Files, their modes, their owner where the
  account may set it, and removed folders come back; new files and folders go. A restore has a checkpoint of
  its own, so it can be undone too.
- If the end of the command was not seen, the result says so. If the files could not be read afterwards, only
  `--force` puts them back, because nobody can tell the command's changes from later ones.
- If the line breaks during a restore, ask for the same restore again: it does what is missing.
- The machine needs a POSIX shell with `find`, `tar` and `cmp`. On one without, such as Windows, or when the
  folder cannot be read, the command does not run. Nor does one that is seen to remove or move the folder it
  runs in. If that folder is gone all the same, for example by `sh -c 'rm -r "$PWD"'`, nothing can be put back.
- A kept file whose place is taken by a link, a folder that is not read or a file over 16 MiB is named in the
  result as `not_read`. It is not replaced, not even with `--force`: move what is there away first.
- Only that folder is kept. Paths a direct command names outside it, or that are left out below, are listed
  in the result as `not_kept`; what a script or `sh -c` touches elsewhere is not. Links and hard-linked files
  are not kept, nor is a file with a backslash in its name.
- A restore needs `JARVIS_TERMINAL_SSH_HOST=1`, the machine still declared with the same address, account and
  key, and your approval. The copies stay on this computer until you clear them.

**What you can take back.** `/checkpoints list` in a chat, or `nerva checkpoints list`:

- `file:N`, one change by a file tool;
- `group:…` with `covers: file changes of one turn`, all the file changes that one message of yours in the
  app or on Telegram led to, or that one sub-agent made for its task, from the second one on. A file that
  somebody else changed between two of them starts a new group;
- `group:…` with `covers: commands`, what the commands of one message did to their folder.

`diff ID` shows the change, `restore ID` what a restore would do, and `restore ID --execute` files the
request. A file that is no longer as the checkpoint left it is kept and named under `skipped_paths`; the
rest is put back. When that is true of every file, there is no request. Undo the newest first, or add
`--force`: it replaces the file only while it still is what the request showed.

**Branches.** Each git worktree has a history of its own, with its branch in the list, and a restore
changes that worktree alone. `--project FOLDER` lists one. The history of a worktree that was removed is
never put into one made again under the same name.

**What is left out:** `.git`, `.worktrees`, `node_modules`, `venv`, `build`, `dist`, `logs` and the like,
pictures, archives, databases, other binary files, files whose name says that they hold a secret, and
files over 16 MiB. In a folder with more than 2,000 files or 128 MiB such a command does not run. Undoing
commands in a folder that holds any of what is left out, as every git project does, ends as `partial` with
`restore_not_complete` also when all that was kept is back; the last exchange then stays in the chat.

**Retention.** Nothing is cleared by itself. `prune --keep-last N` and `prune --max-bytes N` keep the
newest of each folder, `--include-orphans` adds folders that are gone, and `clear` takes all that are
complete. Each shows a list first and needs `--execute` and your approval. One approval clears at most 500
checkpoints and says how many are left; `prune` takes the oldest first. When there is no room for
another command's files, the command is refused with `checkpoint_store_full` until you clear.

**`clear-legacy` is obsolete.** Hermes needs it for archives of an older layout. Nerva never had one, so it
finds nothing, removes nothing and files no request.

A restore needs `NERVA_ACTION_KERNEL=1` and `NERVA_TASK_MEDIATION=enforce`.

**Cost:** disk space, and a second or more before each such command in a large folder.
**Revert:** unset + restart; the checkpoints that exist stay and can still be restored.

### The execution target of a terminal command (H219)

No variable: the owner chooses it under **Build → Execution targets**, and the settings `terminal.default_target` and
`terminal.targets` keep it. A `terminal_run` that names no target, a quick command and `/verify` go to that target;
until one is chosen, to `local-host`. The target is settled when the command is asked for and stands on the request,
so a request that waits keeps its own. The variables below stay the outer switch: the page switches on no target that
they hold off, and it names the one that is missing. A command for a container is refused when Docker does not answer;
it never runs on this computer instead. `/verify` needs the project's folder, so it is refused while commands go to a
container or another machine. What works with files of this computer names `local-host` whatever is chosen: the terminal of the
app, scheduled scripts, the checks and programs of a goal, board workers and sub-agents.

**Limits (H280).** The same page sets what one command may use on a target; `terminal.targets` keeps it. A limit that a
target cannot hold is refused when it is set, and a saved one that it cannot hold (after a move to another computer)
stops its commands with `limit_unsupported`. What is not set is as before.

| Limit | This computer | A container | SSH |
|---|---|---|---|
| `timeout_s`, 1 to 600 | the hub ends it | the hub ends it | the hub ends its connection |
| `memory_mb` | measured five times a second; the kernel stops one process that asks for much more at once | Docker | no |
| `processes` | measured five times a second | Docker | no |
| `cpus` | Linux: bound to that many processors | Docker | no |
| `storage_mb` | what the command writes to the disk (Linux) or its folder grows by; the kernel stops one file at once | with a session: the size of its folder | no |
| `lifetime_minutes` | a program in the background | with a session: the container | a program in the background, ended there also while the hub is off |

A command that asks for more time gets the limit, and its request shows that. One that names no time keeps the usual one
on this computer and over SSH, at most the limit; in a container the limit takes its place. On this computer a command
that passes a limit is ended with all it started (`memory_limit`, `processes_limit`, `storage_limit`, `timeout`), and
what a command of a limited target leaves running ends with it. A command that is over before it is looked at is told by
its folder alone: when that grew past `storage_mb`, the answer says `storage_limit`, and the files are still there.
These limits stop a program that runs away; one that works around them, for example by binding itself to other
processors, is stopped only in a container. On Windows this computer takes the two times alone, on macOS the rest only
where `psutil` is installed.

**A container that stays (`session`).** Without it each command for a container gets one that ends with it and keeps no
files. With it the commands go into one container, one after the other, whose `/workspace` is a folder below
`<data root>/cache/exec/sessions`. It has no network, no capabilities and the hub's own user. It ends by itself after its
lifetime (eight hours when none is set), and with the hub, the emergency stop, a command past its time and a change of
the target. The next command then gets a new container on the same files, and its answer says that programs that ran in
the old one are gone. A command that was cut off is not run again. The files stay until the owner removes them on the
page or with "forget me"; a backup leaves them out.

Only those routes write the two settings (`PUT /api/environments/chosen`, `PUT /api/environments/targets/{name}`): each
change crosses the Action Kernel as `admin.execution_target` and is in the audit log before it is saved. Saved values that
cannot be read or are not valid leave no target, so no command runs.

### `JARVIS_TERMINAL_LOCAL_HOST` · `JARVIS_TERMINAL_LOCAL_ROOTS` · `JARVIS_TERMINAL_TIMEOUT_S`

**Defaults: OFF · `data_path('workspace')` (created on first use) · `60` (capped 600).**

**OFF:** the `local-host` inventory row is absent and `LocalHostTransport` is not
constructed — the refusal is the byte-identical `local_transport_not_implemented`.
**ON:** the local host becomes a terminal target, argv-only, cwd-jailed to
`JARVIS_TERMINAL_LOCAL_ROOTS`, output-capped, killed on timeout. A configured root that is,
contains or lies inside the Nerva Workspace's `<data root>/business` is dropped with one warning
(`local_transport.default_roots()` / `LocalHostTransport.from_env()`, NWS-17), the default applying
when none is left; the roots jail the working directory only, not absolute paths in an approved
argv.
**What stays gated anyway:** the static HARDLINE denylist is evaluated **before**
authorize on every backend including docker (a hit leaves no audit entry and never
spawns); then the target policy, then a **durable approved task**, then the
`terminal.exec` contract, then an Action-Kernel GRANT. `JARVIS_ACTION_KERNEL` is
mandatory — without it the backend refuses `kernel_unavailable`.
A wrapper the denylist knows (`sudo`, `doas`, `env`, `nice`, `nohup`, `xargs`, `time`,
`command`, `exec`, `busybox`, by name or by path), its options and their values, an
assignment, `--`, a group opener, `!` or a compound keyword in front of a catastrophic
command, or of the shell that runs it, does not hide it from that denylist: `sudo -u root
mkfs.ext4 /dev/sda`, `doas -u root reboot`, `nice -n 10 rm -rf ${HOME}`, `FOO=1 rm -rf /`,
`{ sh -c 'rm -rf /'; }` and `/usr/bin/sudo bash <<< 'rm -rf /'` are refused like the bare
command, whoever approved them. So are the spellings a shell resolves itself: the program in
quotes (`'mkfs.ext4' /dev/sda`), a literal substitution (`$(printf mkfs).ext4 /dev/sda`), a
command inside `$( )` or backticks (`echo $(rm -rf /)`), a value set on the same line, `$IFS`,
`{rm,-rf,/}`, full-width letters, a redirection in front of the command, `timeout`, `setsid`,
`stdbuf`, `ionice`, `chroot`, `su -c`, `env -S`, `eval`, `trap`, and literal text, base64 or hex piped
into a shell or handed to it as `bash <(echo …)`. A line nested past what can be read (more than three texts inside each other) is
refused as `unparseable`. It does not read code for another language (`python -c`, `perl -e`),
a script file, `powershell -EncodedCommand`, text another program transforms (`rev`, `tr`,
`openssl`), or a value only known once the command runs.

**A program that keeps running** (`background_minutes`, 1 to 1440, H302) is of this target or of a machine declared
for SSH (H588), never of a container. It crosses the same floor, target policy, approval, contract and kernel, and no
command rule, reviewing model or session grant covers it. It then ends with everything it started: on this computer at the
latest with the hub, on another machine at its limits, also while the hub is off; see
[/processes](SESSION_COMMANDS.md#processes--programs-that-run-in-the-background-h302).

**The terminal in the app** (Build → Terminal, H138, H185) adds no switch: it is there when `JARVIS_TERMINAL_TARGETS`,
`JARVIS_TERMINAL_LOCAL_HOST` and `JARVIS_ACTION_KERNEL` are on. Each line is such a program, with a pseudo-terminal
around it (a pseudo-console on Windows 10 1809 and later, pipes where there is neither). The stored request names the
terminal and says whether typing is allowed; without that nothing is passed on, and a line that names a shell
without a script is refused it. What is typed is checked for keys the hub holds and, a whole line at a time, against
the floor. It is not checked further and not recorded beyond what the program shows of it. A yes given while a page shows the terminal starts the
program at once, also during the night shift; without a page the worker takes it up at its next round.

A terminal request is screened when the chat makes it: a command the floor refuses never
becomes an approval card, and the model gets `hardline_denied` with the rule. A command of more
than 4000 characters, which the terminal does not run, is answered `command_too_long`. Every other
terminal card names what the command would do before you decide, in every spelling above:
`High risk: recursive delete. Cannot be undone.` for `rm -rf ~/projects`. The levels are
`high`, `caution` and none. *No known risky pattern* means only that, not that the command is
safe. A program name the hub cannot read, unbalanced quotes and a script file are named as
such. The same findings are on the Docket, the Decision Inbox, Telegram, an ACP editor's card and
`nerva approvals list`; the catalogue is `agents/core/autonomy/terminal_risk.py`.

To ask what the floor does to a command without running it:
`nerva kernel explain terminal.exec --command "sudo -u root rm -rf /"` prints
`terminal floor refused: hardline_denied:recursive_root_removal`, the commands inside the line
(`reads as: rm -rf /`) and a DENY verdict, the
refusal the runner itself gives, in every spelling the floor reads (`sh -c '…'`, `r"m" -rf /`,
a wrapper and its options), and a `command risk` line with the words the approval card would
carry. `toolrpc.terminal_run` previews the same command as a chat would ask for it, and
`nerva approvals test "COMMAND"` is that preview with your command rules beside it. A command the floor lets through previews the approval queue; a
local or SSH target can still refuse it after approval (shell syntax such as `|`, for one),
so the preview never promises that a command will run.
**Cost:** approved commands really run on your machine, as you. Rollback is `none`
— shell effects are not automatically reversible, and the contract says so.
**Revert:** unset + restart.

### `JARVIS_VOICE_COMMANDS` · `JARVIS_VOICE_COMMAND_TIMEOUT_S`

**Defaults: OFF · `30`s for TTS, `120`s for STT (an override is clamped to 1–600).**

**OFF:** the owner's TTS/STT command providers (`voice.tts_command`,
`voice.stt_command`, H613) never run, and `POST /api/admin/voice/commands` refuses to
ask for one (`409 not_armed`); clearing one still works.
**ON:** an approved command runs: argv-only (never a shell), in a private 0700 run
directory, scrubbed environment, one deadline, capped stdout/stderr; only audio (or a
transcript) it writes inside that directory is read back.
**What stays gated anyway:** the two settings are ROUTE_ONLY — a generic settings write,
an import, a reset, an undo and `nerva config set` cannot touch them — and setting one
waits for a human in the Decision Inbox (irreversible tier, kind
`settings.voice_command`); the card names every file that runs (the program and, for an
interpreter, its script, each with its size and sha256), the full argv and who it runs
as, and only a plain accept of that card writes it. Every spawn re-validates the argv
(absolute program that exists, not a shell or a launcher — nor a program that runs code
from its arguments, such as the dynamic loader, `find`, `awk`, `git`, an editor — no
inline-code interpreter, hardline denylist, no credential in the line) and checks every
bound file's identity (device, inode, size, mtime, sha256) against the approval, once more
right before the spawn: a replaced, rewritten or upgraded file needs approving again. A
bound file may not sit under a directory another user can write (group- or
world-writable without the sticky bit). A timeout ends the command's whole process group.
For whisper.cpp, its `[00:00:00.000 --> …]` timestamps are stripped (or pass `-nt`). Off
in safe mode.
In task-mediation `enforce` mode, command registration requires signed kernel
authority and still waits for a human; `hold` refuses registration. The worker
validates the recorded decision, current policy/scope and halt state at execution.
A speech call waiting for a process slot keeps its original approval and bound
file identities: reapproving even identical argv does not authorize that old call.
Named commands use the same gate: the admin route accepts an optional `provider_id`,
and Settings → Voice lists independent TTS/STT providers. Choose `provider:<id>` as
the TTS voice or set `voice.stt_command_provider` for command STT (empty keeps the
legacy slot). Invalid or absent named selections never select the legacy command.
Names are lowercase, at most 32 characters, and cannot replace built-in providers.
The separate settings-database table retains revisions and cleared-name tombstones:
16 active and 128 historical names per side. Clear invalidates pending approvals
and waiting calls for that name; it does not terminate a program already running.
Generic settings reset/import/undo cannot install or erase named command authority.
**Cost:** an approved program runs as the hub's user, with that user's permissions.
**Revert:** unset + restart, or clear the command in Settings → All settings → Voice → Command providers.
**`voice.local_only`:** keeps speech on this machine — only Piper, Kokoro, XTTS or a speech server on this computer
(`voice.speech_server_url`) speak. It never
runs the TTS command: a command is the escape hatch for any provider (a cloud one included), and
the hub cannot check where it sends the text, so availability reports never count it as local.

### `JARVIS_BROWSER_ALLOW_PRIVATE_URLS`

**Default: OFF.** Read by `PlaywrightBrowserDriver.from_env` and
`PinnedResolver.from_env`.

**ON:** `PinnedResolver` runs in `lan` mode and the driver's route layer admits
RFC1918 / loopback literals, so the governed browser can reach house devices.
**Honest limit:** `BrowserPolicy.domain_allowed` (`browser_agent.py`) still calls
`check_ssrf` in public mode, so end-to-end LAN browsing **also** needs a
`BrowserPolicy` lan mode — not shipped in this wave.
**Revert:** unset + restart; unpinned hosts fail at name resolution again.

The owner-reachable `browser_run` path retains public-only policy and does not
enable LAN browsing through this library flag. Its separate prerequisites follow.

### `JARVIS_PLAYWRIGHT_HOST`

**Default: OFF.** The governed owner runtime also requires
`JARVIS_UNIFIED_ACTION_API=1`, the enabled Action Kernel, task mediation in `enforce`
mode, a current registered worker, optional `requirements-browser.txt` dependencies,
an installed Chrome/Chromium engine and a nonempty server-owned
`JARVIS_BROWSER_ALLOWED_DOMAINS` list. `JARVIS_PLAYWRIGHT_BROWSER` names a browser of `agents/core/browser_providers.py`: `chromium`, the only one today;
Firefox/WebKit pinned transports are not supported by this path.

**ON with every prerequisite:** Operator **Run with approval** proposes an exact
durable `browser_run` task through authenticated ToolRPC. The owner must accept it;
each mutating step then needs its exact Kernel receipt. The server domain list,
public DNS/IP pins and current task/worker/configuration remain authoritative.
Check/Preview's editable allowlist cannot widen execution. One-shot plans use a fresh temporary profile; separately approved session calls
may retain one fresh profile within one-owner/agent, four-global, five-minute idle
and ten-minute absolute bounds. Native process/profile/journal cleanup is verified;
uncertainty retains its owner and makes readiness false.

A plan may instead run in a browser the owner attached (`nerva browser attach`, H246), which needs the
same prerequisites; see "Use a browser you are signed in to" in `docs/PLAYWRIGHT_OPERATOR.md`.

**Status:** user-guarded `GET /api/browser/status` returns read-only availability,
without browser launch or DNS lookup. Missing prerequisites or pending cleanup
return `available:false`. Admin-only session/task projections and close controls
use `/api/browser/sessions`, `/api/browser/tasks/{task_id}` and
`/api/browser/sessions/{session_id}/close`; what a page showed last is at
`/api/browser/preview`. Strict session actions add grounded
refs, scroll/back/press and no-argument console/get_images observations to the
existing bounded plan. Console records and visible image metadata are bounded,
untrusted and owner-only. Vision/dialog/JS/CDP tools, other engines, owner profiles
and LAN routing remain open. Local Mac synthetic Chrome proof is separate from owner-host/live-site
acceptance; see `docs/PLAYWRIGHT_OPERATOR.md`.

**Revert:** unset the host flag and restart through the normal owner workflow. No
host flag, service or owner browser profile is activated by the local implementation.

### `JARVIS_COMPANY_MODE`

**Default: OFF** (`autonomy/company_supervisor.py` `FLAG`, plus
`SupervisorConfig.enabled`, which defaults to `False` independently — a supervisor
built by accident still does nothing).

**ON:** the runtime may construct a `CompanySupervisor` and tick an open work run:
a single owner-approved goal worked continuously across turns and reboots
(`autonomy/work_runs.py`, `work_verifier.py`, `work_judge.py`).

What the flag does **not** change: who may authorise an effect. Every action the
supervisor arranges is handed to the same governed intake as everything else and
lands in the decision inbox as an ask-tier task — the contract's authority is
`delegated_execution_only`. A run cannot open without an owner-approved goal, a
step that changed something with no durable task id fails verification, and only
the judge (after the verifier) can mark a run succeeded.

**Asking for a goal (H462).** The owner proposes one with `/goal <text>` in chat,
`POST /api/company/goals` (admin), `nerva goal propose` or the Company room's
"propose a goal" form — all the same front door (`autonomy/goal_intake.py`). With
the flag off it refuses (`company_mode_off`): an approved goal would open a run that
nothing works. With it on, the `goal.approve` card crosses the Action Kernel and
waits in the decision inbox; nothing opens until the owner accepts it there.
`/subgoal <criterion>` (or `POST /api/company/runs/{run_id}/subgoals`, `nerva goal
subgoal`) adds an acceptance criterion to a running goal — an event on the run that
resets nothing, which the verifier then requires; one that arrives while the verifier
is probing is graded too (the ledger refuses a pass that misses it). A headline,
field, constraint or boundary over its cap refuses the whole goal, never a cut one.
`boundaries:` / `files:` / `allowed:` are limits in words carried onto the card as
stop conditions; only a `scope:` comma list of step kinds (or `unrestricted`) is a
scope. From chat the owner also intervenes through the HUD's own paths:
`/goal status`, `/goal stop` (the stop route), `/goal pause` (an owner barrier that
still ends at the run's deadline) and `/goal resume` (the HUD's "stop waiting"; lifting
the owner's own pause never counts as letting go of a planner's or judge's wait), and
`/subgoal remove <N>` / `/subgoal clear` take back the owner's own criteria — never
the checks approved on the card.

**Checks, gates and attempts (H462, H463, H593).** A `verify:` line about a file, a JSON
value or a `gate:` script is looked at by the hub itself, and while one fails the approved
steps are asked for again up to the card's number of attempts
([how to write them](automations-operations.md#verify-an-approved-goal)). A gate also needs
`JARVIS_TERMINAL_TARGETS`, `JARVIS_TERMINAL_LOCAL_HOST` and `JARVIS_ACTION_KERNEL`; without
them a goal that names one is refused before a card exists.

**What it takes to actually run.** As of `company_runtime.py`, the flag being set
**at boot** is what registers the `company-mode-sweep` job
(`scheduler_service.schedule_company_mode`, every `autonomy.company_tick_seconds`,
floor 60s). The asymmetry is deliberate: **clearing the flag stops work at the very
next tick** (the runtime re-reads it each sweep), while **setting it needs a
restart** — a capability that can start a night of autonomous work should not begin
because a config file changed while nobody was looking. Nothing is registered if the
chain cannot be built, and every refusal is named in the log: no work-run ledger, no
governed intake. A missing task queue is reported rather than fatal — the runtime
builds, but a blocked run could never be resumed, so it says so. The runtime is
built from the **orchestrator's own queue and intake** (`autonomy_queue`,
`autonomy.govern_enqueue`; H464b — before that it looked for names the orchestrator
never had, so in production it never built and no sweep ran). **Safe mode leaves it
out** (H464c): no runtime is built and no sweep is scheduled, and a sweep that finds
safe mode on does nothing.

**What it will actually do.** The planner is the **checklist the owner read on the
approval card** (`GoalDraft.plan`, inside the payload fingerprint, so editing it
invalidates the approval). A goal approved with **no** plan and no explicitly-passed
model planner **proposes nothing** and goes straight to grading: "you approved a goal
with no plan, so nothing happened" is a better outcome than a model improvising a
night's work from a one-line title. The checklist is **read back from the goal's own
approval task** (the task in the run's `approved_by`): a human must have accepted
that very task, the goal must match the run (approval, title, deadline, budget), and
its payload must fingerprint to **the fingerprint the run pinned when it opened**
(H464c) — never merely to the one the payload now carries about itself. **One
approval task opens one run**: a retried `goal.approve` gets the run it already
opened. A read that **fails just now holds** the run (no step, no park, no grade —
the next sweep reads again); the first held tick writes a `hold.start` event (one
per hold, not one per sweep), the tick that can plan again writes `hold.end`, and
the brief says `held — …` with the reason meanwhile (H464d). A goal that **provably
does not bind** (a policy decision, an edit, another run's goal, a run opened before
the pin existed, an approval task that can no longer be minted into a goal at all)
**stops** the run with the reason on its record
(`plan not bound to its approval: …`, shown in plain words in the brief); an
approved row the scope refuses stops it too (`approved row refused by scope: …`) —
neither is ever graded as a finished checklist. A row's queued task kind must be
inside the goal's scope (it is a scope kind or sits under a whole one, then a dot:
`research.collect` under `research`, `file.write.append` under `file.write`), or the
card is refused. A row whose step **failed** (the governed intake raised or returned
no task, or its task vanished) is not done: it is tried again on a later sweep, at
most 3 times in all, then the run stops with `approved row kept failing: <row>` —
and a read of the run's own steps that fails holds the tick rather than asking for
row 1 again (H464d).

**When the checklist is done.** A step's task counts as done for the checklist once
it is *approved*, so the plan can finish while that work is still running. A
finished plan then **waits on its own approved tasks that are still running** — no
step and no verdict, only wall-clock time (at most once per task; "stop waiting"
sticks): the run is parked on `task:<id>` and resumes on the first sweep after the
task finishes. The wait is capped at 6 h and at the time left **less a grading
margin**, the same before a deadline as before the end of the budget (H464d: exactly
what grading needs — the time from a tick to the next sweep on which the run is due
again, given the sweep cadence `autonomy.company_tick_seconds` and the scheduler's
per-run interval of 300 s, plus a minute: 360 s at the default 300 s cadence, 360 s
at 60 s, 420 s at 120 s, 1,260 s at 1,200 s; never a share of the budget), so the run
is still due, and graded, on a sweep before it runs out at any cadence; with no time
to spare past the margin it does not wait at all. A run with more time left than that
waits for its task and is graded on the finished work. A sweep that starts a moment
early (the timer's own jitter, up to 1 s) still counts as one interval since the
run's last tick. Production still has **no grader wired**, so after that the run idles
("no work left, and no grader is wired") until its budget ends — and then the sweep
**settles it** like any spent run (`stopped`, `budget:<limit>`, "ran out of budget"
in the brief), where before it was skipped and left open for ever (H464d).

**Cost:** an active run consumes its own budget — steps, elapsed seconds, deadline and
a hard cap on how many times it may interrupt you. With the runtime's authoritative
task reader, a proven pending human approval excludes up to 360 seconds per
approval-block interval from elapsed-seconds accounting. Overlapping asks share
that cap; a task deadline can shorten it. Auto-approved tasks and unproven waits
receive no credit. The first durable human decision ends the interval, including
defer followed by a later approval. An ask the owner edits before deciding cannot use
its decision time and is credited up to the last sweep that saw it still open: the
sweep's reconcile records the open wait on every pass (H464d), so that credit is the
same whether or not anyone opened the HUD — the report routes only read it. This does not create an approval timeout or
extend the absolute goal deadline. Budget diagnostics separately report raw wall
time and excluded human-wait time. Running out of interrupts
blocks the run rather than ending it, so the work waits instead of nagging.
**Revert:** unset; the next sweep answers `company mode is off`, every tick answers
`disabled` and no run is opened. Existing run rows stay in `work_runs.db` as a
record and can be purged with a forget.

### `JARVIS_MODEL_PULL`

**Default: OFF** (`routers/model_setup.py` `_switches`, `env_flag`). The page and the route name every
one of the three switches below that is not on.

**ON:** `POST /api/onboarding/model-pull` may reach the unified action facade
(`action:model.pull`). It still needs `JARVIS_UNIFIED_ACTION_API` **and**
`JARVIS_ACTION_KERNEL` or it refuses `unified_action_api_disabled` /
`action_kernel_disabled`; a kernel DENY answers 403. A QUEUE, which is the kernel's
default answer here, answers 202 and puts one card in the approval queue: the download
starts on the hub's next pass over the queue after the owner accepts it
(`system.autonomy_tick`, a minute by default), and a download that broke off is asked
for again. The pull goes to the Ollama the hub talks to (`JARVIS_OLLAMA_URL`, else
`llm.ollama_url`), whose URL must be loopback (`ollama_url_not_loopback`); the
cumulative layer size must stay under the `llm.model_pull_max_gb` setting
(`model_too_large`); one pull at a time (`pull_in_progress`).
**Cost:** bandwidth and disk. Rollback is `ollama rm` (compensating, not automatic).
**Revert:** unset; the route refuses `model_pull_disabled`.

### `JARVIS_WRITEBACK_LIVE` · `JARVIS_SOCIAL_LIVE` · `JARVIS_CALL_LIVE`

**Defaults: all OFF.** These are the three *live rails*. OFF, each broker builds the
Null client and the result is deferred/degraded — byte-identical to before.

- **`JARVIS_WRITEBACK_LIVE`** (`agents/core/writeback.py` `live_rail_enabled`): ON,
  `WriteBackBroker` constructs `HttpWriteBackClient`, so an **APPROVED** `writeback.*`
  or mapped `create_task` task performs the real Notion / GitHub / Calendar / Linear /
  Asana / Trello / Todoist / ClickUp / Sheets / M365 HTTP write. Refuses
  `credential_not_configured` when the SecretBroker lacks `<target>_token` — never an
  unauthenticated request; the `CONNECTOR_HOSTS` allowlist is asserted before every send.
- **`JARVIS_SOCIAL_LIVE`** (`agents/core/social.py`): ON, `HttpSocialClient` posts /
  replies / DMs on X after approval; needs secret `x_api_token`; the Postiz path is
  unaffected.
- **`JARVIS_CALL_LIVE`** (`agents/core/autonomy/call_broker.py`): ON, `HttpCallClient`
  dials via Twilio/Telnyx after approval **and** within the interrupt budget; needs
  `twilio_auth_token` / `telnyx_api_key` plus `JARVIS_CALL_CONFIG`
  `{provider: {account_sid|connection_id, from}}` or it refuses
  `call_config_missing:<keys>` before spending a budget slot.

**Approval queue unchanged:** every one of these stays ask-tier and kernel-mediated.
**Cost:** real external writes, posts and phone calls — after your approval.
**Revert:** unset + restart → Null clients.

### `JARVIS_MCP_HTTP_CLIENT` · `JARVIS_MCP_STDIO_ENV_BASELINE` · `JARVIS_MCP_STDIO_ALLOWED_ENV`

**Defaults: `JARVIS_MCP_HTTP_CLIENT` OFF · `JARVIS_MCP_STDIO_ENV_BASELINE` ON ·
`JARVIS_MCP_STDIO_ALLOWED_ENV` empty** (H502 — the env baseline flipped from opt-in to
the default; `JARVIS_MCP_STDIO_ALLOWED_ENV` is the narrow remedy, `=0` the blunt one).

- **`JARVIS_MCP_HTTP_CLIENT`** (`agents/core/mcp/http_transport.py:61`): ON,
  `MCPServer.connect()` speaks Streamable HTTP for `transport: streamable-http`
  configs and the tool-call contract widens to stdio + streamable-http via
  `client.active_tool_call_contract()` (**re-read per call**, so unsetting the flag
  revokes a persisted HTTP server at the next call). Outbound HTTP goes to configured
  MCP endpoints through the SSRF-pinned `PluginHTTPClient`; bearer headers live in
  memory only and are never persisted by `to_config`. OFF: `connect()` refuses
  `transport_disabled:JARVIS_MCP_HTTP_CLIENT`. The deprecated HTTP+SSE pair stays
  refused by name (`unsupported_transport:sse`) either way.
- **`JARVIS_MCP_STDIO_ENV_BASELINE`** (`agents/core/mcp/client.py`
  `STDIO_ENV_BASELINE_FLAG`) — **on by default since H502.** stdio MCP subprocesses are
  handed **only** `STDIO_ENV_ALLOWLIST` (PATH/HOME/locale/temp/platform/toolchain/TLS
  roots), the names in `JARVIS_MCP_STDIO_ALLOWED_ENV` and the per-server `env`
  overrides — they are not handed the hub's API keys, tokens or proxies. An MCP server
  is a third-party binary the owner attached; attaching it is not a decision to hand it
  every provider credential on the box, so withholding them is the default rather than
  an opt-in nobody sets. The drop is **not silent**: each connect logs one INFO line,
  `MCP <server>: <n> host variables withheld (allowlist baseline)` — the count only,
  never a variable name or value (the names alone would enumerate which provider keys
  this box holds). The count is of host **values** the child does not receive, so a
  per-server `env` that shadows a host variable is counted too. The live posture is
  reported as `env_baseline` by `GET /api/admin/mcp`, read from the flag at request
  time, so the admin panel cannot claim a posture the running process is not applying;
  a row that spawns no subprocess (non-stdio, or stdio with no `command`) reports
  `null` rather than a badge it has not earned.

  **What this is and is not.** It stops a server from *being handed* the hub's
  credentials. It is **defence in depth, not a security boundary**: the child runs as
  the same UID as the hub, in no namespace and no sandbox, so on Linux it can read the
  hub's real environment out of `/proc/<ppid>/environ` whatever it was handed. A
  deliberately hostile server — the "backdoor wearing an MCP costume" this work is aimed
  at — still recovers the withheld keys that way. What the baseline does buy is real:
  a careless or over-broad third-party server no longer sees credentials it never asked
  for, and they no longer leak into that server's logs, telemetry or crash reports. The
  boundary needs the still-unshipped command screener plus process isolation (separate
  UID, namespace or container).

  **If a server of yours broke on the upgrade**, give that server the variable it needs:
  `nerva mcp edit <server> --secret GITHUB_TOKEN`, or the server's form on the MCP page.
  Only that server is started with it, and its value is kept in the encrypted store.
  An `env` block written into the saved entry is moved there at the hub's next start, or
  the server is not started and says which variable and why
  ([MCP catalog and servers](MCP_CATALOG.md)). `JARVIS_MCP_STDIO_ALLOWED_ENV` (below) is for a variable every
  local server should get.
  `JARVIS_MCP_STDIO_ENV_BASELINE=0` restores the historical full inherit wholesale, for
  every stdio server on the box at once — the last resort, not the first.
- **`JARVIS_MCP_STDIO_ALLOWED_ENV`** (`agents/core/mcp/client.py`
  `STDIO_ENV_ALLOW_FLAG`, `stdio_env_extra_allowed`) — **empty by default.** A
  comma-separated list of host variable **names** stdio MCP servers may keep inheriting
  on top of the allow-list, e.g. `JARVIS_MCP_STDIO_ALLOWED_ENV=GITHUB_TOKEN`. It names
  the one credential the servers legitimately need instead of surrendering the whole
  environment. A name listed here
  is passed through **even when it looks like a credential** — naming one is the point.
  Host-wide, not per-server: every stdio MCP server the hub spawns sees every name on
  the list, so keep it to the minimum. Names are matched case-insensitively; names not
  set on the host are ignored.

### MCP client: resources, prompts, reconnects, sampling, elicitation (H552 · H556 · H553)

Code: `agents/core/mcp/resources.py`, `resilience.py`, `host_requests.py`, wired in
`agents/core/mcp/client.py`. Tests: `tests/test_mcp_g6_g7_client.py` and
`tests/test_mcp_g6_g7_review.py`, `tests/test_mcp_g6_g7_round2.py` (a fake stdio server,
`tests/fixtures/mcp_fake_server.py`, with hostile modes).

**Resources and prompts.** A server that declares `resources` or `prompts` on `initialize`
gets up to four extra tools next to its own: `mcp__<server>__list_resources`,
`read_resource` (uri), `list_prompts`, `get_prompt` (name, arguments). They read only, so
neither trust tier blocks them, and the owner's `tools_allow` / `tools_deny` patterns apply
to these names too. Their output is third-party text and is treated like a fetched web
page: format characters (zero-width, bidi, TAG), private-use code points and control
characters other than newline and tab are removed from every string; a uri, prompt name or
argument name carrying one is withheld instead (counted as `withheld`), because a cleaned
copy would name something else; texts are scanned for prompt injection (on a worker thread
when large; hits are listed as `injection_flags` with a warning), fenced as data, and the
turn's action origin is raised so a later action in the same turn waits for approval.
Listings follow `nextCursor` for at most 50 pages; one resource may be at most 50 MiB, over
stdio (the line limit is 72 MiB; a longer line drops the connection, which the supervisor
restores) and over Streamable HTTP (`resources/read` and `prompts/get` replies may be up to
72 MiB there; every other HTTP reply keeps its 4 MiB cap). One result (a resource read,
a prompt, a tool call) keeps at most 100 blocks and 2 000 000 characters of text in all,
each block cut head+tail at 100 000; the cut happens before any cleaning or scanning, and
cleaning, scanning and bounding run on a worker thread for large results. On stdio the
reader's line limit is 1 MiB while idle (so a server can park at most about 2 MiB in the
hub; one that writes that much unsolicited output is disconnected), 16 MiB during an
ordinary call and 72 MiB only during a content read, of which at most 2 run at once
across all servers. Parsing a maximum-size reply still holds the interpreter for a
fraction of a second (about 0.15–0.25 s for 60 MB). Binary content (resource blobs, prompt and tool-result images,
audio and embedded blobs) is saved under `<data>/mcp_cache/<server>/` (mode 0600,
content-hash name, extension only from a short image/audio allowlist, else `.bin`), the
model gets the path, `file_read` treats those files as third-party (tainted), and each
server's cache keeps at most 500 files, 256 MiB and 7 days.

**Connecting and staying connected.** `MCPManager.connect_all()` connects every server at
once (at most 4 in flight), each with its own 30 s deadline, so a server that hangs costs
only its own slot. A supervisor started at boot reconnects a server that dropped, with
jittered exponential backoff (5 retries, 60 s ceiling, ±20 %), a circuit breaker (3
failures within 60 s pause it for 60 s) and a parked state probed every 300 s; it pings an
idle stdio server every 60 s, waits at most 10 s for the answer, and reads each child's stderr into the log so a chatty server
cannot block on a full pipe (read in chunks, so an over-long line cannot stop the drain).
Only the owner (connect, `connect_all`, autoconnect) marks a server as wanted; the
supervisor re-checks that, the e-stop and both kill-switch scopes under the server's lock
right before it spawns, so a disconnect or removal made mid-pass holds, and removing a
server closes it in every state. A server that keeps dying right after connecting trips
the breaker like one that never connects, and parks once its failures since the last
connection that stayed up for 60 s pass the retry limit. Nothing is connected, reconnected or pinged
while the e-stop or a kill switch (`mcp` or `mcp:<server>`) is engaged; the kill switch
also refuses calls (the e-stop does not: it pauses new autonomous work, not chat).
`GET /api/admin/mcp` shows, per server, `health` (state, attempts, last error, seconds to
the next retry, circuit state, connect time, sampling/elicitation counters),
`resource_tools`, `sampling` and `elicitation`, plus the day's `sampling_budget` and the
open `pending_elicitations`.

Each server is watched by itself, so one that hangs through a long deadline does not delay
another's reconnect or ping. At most 4 connect at once, and one that takes longer than
10 s goes on without holding its place. A server that leaves three requests in a row without an
answer is dropped and connected again after the backoff; meanwhile its calls answer at once with
`server_not_connected` and the reason. No answer means that the server's `timeout` passed, that
its output or connection closed, or that the caller gave up after 10 s or more without a word from
it (the model's tool loop gives a call 30 s, which can be less than `timeout`). A word is a message or,
over HTTP, the start of a reply or a line of its event stream, a keepalive comment included. Any
finished HTTP reply is an answer, a 429 or 500 included. An action is never sent a second time: one without
an answer is reported as `mcp_write_outcome_unknown`. Callers that need a server while it is
starting for its next use wait for the same start, a `/reload-mcp` start included, and one caller
giving up does not stop it. A server that was running loses its tools while it is connected again,
and a call to one meanwhile can answer that the tool is not found.

- **`JARVIS_MCP_AUTOCONNECT`** — default **off**: saved servers are registered at boot and
  connected when the owner presses connect. On: every saved server is made available in the
  background at boot (boot does not wait for any of them). One whose tool list was saved in an
  earlier run is offered from that list and **starts at its first use** (`state: "lazy"`); the
  others are connected. Per server, `lazy_connect: false` starts it at boot regardless.

**Saved tool lists.** Every connect of a configured server (not one an editor handed over)
writes what the server listed to `<data>/mcp_schema_cache.enc`: mode 0600, sealed with the
hub's own key, at most 2 MiB per server and 128 servers. An entry is used only

- for the exact configuration it was read from: the whole saved row (command, `cwd`, `env`,
  trust tier, filters, options), the headers and stored secrets the connect would send, the
  signed-in account and the environment policy. After any difference the server is connected
  at boot instead;
- until it runs out: after the `ttlMs` the server sent with its list, after 24 hours when it
  sent none, after 7 days at the latest. When a list is about to run out while its server is not
  running, the supervisor starts the server to read a new one: right away the first time in a
  run, then at most every 15 minutes per server. In between the tools of an expired list are
  not offered.

The saved list only fills the offer. The call connects first and is then checked against the
list the server gives now, also when a reload is what starts the server, so a tool whose definition, read-only mark or visibility changed is
refused before anything is sent. A server stopped by `idle_timeout_seconds` keeps offering its
tools in the same way, until its list runs out. Removing a server deletes its entry.

While the emergency stop is on, no server is started. A server that waits for its next use is then
still offered, but its calls, the owner's own chat included, answer `server_not_connected` with
`estop_engaged`. A server that was already running keeps answering the owner's chat; give a server
`lazy_connect: false` if it has to be up before a stop.

**Stopping.** When the hub closes, starts in flight are cancelled, each server gets 1 second to
stop and then its whole process group is killed; a remote server's goodbye is not waited for
longer than that. On Linux a small `/bin/sh` watchdog runs beside each stdio server: if the hub
is killed outright, it stops the server's process group (SIGTERM, 5 seconds, SIGKILL).
At the next start the hub stops any group that is left; only the server it belonged to waits for that.

**Sampling** (a server asks Nerva for a model completion). Per server, `sampling` is
`off` (default), `ask` (an approval card per request) or `auto`. A request is refused under
the e-stop or the kill switch (global or `mcp:<server>`), over the day's budget, over the
per-server rate limit (`max_rpm`, default 10 per minute), or when it carries tools — Nerva
never runs tools for a server and never declares `sampling.tools`. The answer is one
stateless completion on the local auxiliary rail, at most `max_tokens_cap` (default and
ceiling 1024) tokens, within `timeout` (default 30 s). The server's model preferences pick
a Nerva role, never a model name: `capable` (the auxiliary `review` task's model) when its
intelligence priority leads, `fast` (the one-shot model) otherwise; the saved `sampling` keys `role` /
`allowed_roles` pin or narrow it.

- **`JARVIS_MCP_SAMPLING_DAILY_TOKENS`** — default **20000**: the owner's daily allowance
  (estimated tokens: four ASCII characters or one other character per token, prompt +
  answer) for all MCP sampling together, on a K3 `BudgetLedger` dimension
  `mcp_sampling_tokens`. The ledger is in memory: it resets when Nerva restarts and at UTC
  midnight. `0` refuses every sampling request.

**Elicitation** (a server asks the owner for input). Off unless the owner turns it on for
the server (`elicitation: true`); at most 3 cards a minute per server and 2 server requests
per client call. It becomes an approval card (`mcp.elicitation`) with the server's message
and the fields it asks for, every server-chosen string passed through `card_safe` (no
newline, ANSI, bidi or zero-width trick); a request whose field names or choices would need
cleaning is declined without a card. It is never answered automatically.
`POST /api/admin/mcp/elicitations/{card_id}/answer` with `{"content": {...}}` fills the
fields (checked against the server's schema) and approves the card; a second answer is
refused (409); rejecting the card declines; a card nobody answers within 300 s is
cancelled. While the card is pending the tool loop's deadline is extended (a native
human-wait window), and no longer; MCP cards together may hold one turn open for at most
15 minutes, and open cards count against the per-minute limit. If the call ends first, the
card is withdrawn, the server is told `cancel`, and a late answer gets `too_late` (410);
an answer given just before the call ended is the one the server receives. Approving without content
accepts only a request with no required fields. URL-mode requests are declined. There is
no HUD form for the answer yet: the card shows in the approval inbox, the typed answer
goes through the route.

**Not done (H556):** a connect cooldown besides the backoff, breaker and parked state;
Hermes's `mcp_schema_cache.py` was not adopted (its fingerprint leaves out `cwd`, `env`,
headers and the trust tier). While a server is connected its list is not read again when its
`ttlMs` passes, only at the next connect.

### `JARVIS_ACP_PERMISSION_TIMEOUT` · `JARVIS_ACP_MCP_TRUST` (G11, `nerva acp`)

- **`JARVIS_ACP_PERMISSION_TIMEOUT`**: default **300** seconds (`agents/cli/nerva.py`
  `cmd_acp`; `--permission-timeout` overrides it, 1–86400). It is how long an editor has to answer
  one permission request. No answer is a **reject** of the approval card.
- **`JARVIS_ACP_MCP_TRUST`**: default **`read-only`** (`agents/core/routers/acp.py`). It is the
  trust tier of an MCP server an editor hands over for one session. `full` lets its mutating
  tools be offered, each still an approval card. An unknown spelling is read-only.

See `docs/ACP_EDITORS.md`.

### `JARVIS_VLM_PRESET`

**Default: unset** (absolute pixels assumed — the only convention
`label at (x, y)` ever promised).

**Set:** names a pinned open grounder from `agents/core/llm/vlm.py:VLM_PRESETS`
(`qwen3-vl-4b`, `qwen3-vl-8b`, `ui-tars-1.5-7b`, `holo-3.1-35b-a3b`, `qwen3.8-27b` —
all Apache-2.0) so `screen_locator.LocalVLMLocator` normalizes that model's
coordinate convention (0–1000 relative vs absolute-on-resized) **before** a click.
Still requires `JARVIS_VLM_MODEL` (refuses `vlm_model_unset`); an unknown id refuses
`vlm_preset_unknown`.
**Cost/benefit:** the right preset makes grounding clicks land where the model meant;
the **wrong** preset mis-clicks — which is exactly why it is explicit rather than
guessed.

### `security.data_training_ack` (H513 unattended provider consent)

**Default: empty.** This route-only setting is changed through Security Posture
or admin `POST /api/security/data-handling/ack`, using the current opaque `scope`
returned by posture. Generic settings writes, imports and reset undo cannot grant
this permission. A successful consent audit precedes a durable grant.

**What acknowledgment changes:** routed internal work may use a configured provider
whose effective policy is `unknown` or `trains-on-inputs`. Owner-started builder
and workflow work still count as internal. Interactive use continues to warn;
acknowledged unattended use also continues to warn. Consent is scoped to the actual
provider configuration, credentials and effective policy. A changed configuration
requires a fresh acknowledgment; an ambiguous provider/account cannot be granted
from a stale or incomplete posture row.

**Cost:** prompts can leave the machine under the provider's terms and may be used
for training. Existing profile policy labels are declarations, not a verification
of the owner's account contract. No provider calls are made by inspecting posture.
Local routes do not acquire a cloud fallback through this setting.

**Rollback:** revoke in Security Posture. Fresh dispatch checks block unacknowledged
internal requests, including subsequent tool-loop requests. Revocation cannot
recall bytes already sent. Independent direct backend clients are outside this
router boundary and retain their own controls; this is not universal cloud egress
protection. See `agents/core/llm/data_handling.py` and the reported posture coverage.

### `security.data_training_role_ack` (H513 independent role consent)

**Default: empty.** Admin Security Posture controls acknowledge one exact configured
role: approval judge or Telegram image descriptions. The
finite `target` is added to the same audited acknowledgment API; provider grants
and grants for another role never substitute for it. Generic settings/import/reset
cannot create this permission. Unknown or training policies require acknowledgment;
known-local policies do not. Warnings remain visible after a grant.

**Risk and scope:** granting does not enable remote judging or remote image delivery.
Telegram native VLM requests stay strictly on loopback;
locality does not establish the server's data practices. Posture is pure metadata,
not a probe or verification of provider terms.

**Revocation:** the role is checked before actual sends/retries and through awaited
cleanup. Role revocation reads its durable store at dispatch.
Neither mechanism recalls data already sent. Pure injected library adapters are
not claimed to be universally mediated. See posture's current coverage statement.

### `JARVIS_ROLE_VISION_EMPTY_RETRIES`

**Default: 0.** Accepts only unset/ASCII-space blank/0 or 1; invalid, overlong,
control-character and non-ASCII values refuse. At 1, an image-bearing call inside
the governed native vision scope may send the same prepared image/question to the
same model once more after a structurally valid empty successful response. This
covers the composer (including acknowledged remote use), local describe, screen
reflex and unattended media reader. Unguarded/direct backend
calls, ordinary text-only calls and injected library adapters gain no recovery.

Enabled policy enters the frozen destination binding and unattended role scope.
Changing it invalidates old composer destination confirmations and unknown/training
role grants. Status exposes the extra call budget before the composer sends images;
local panels and role notes retain the disclosure alongside privacy warnings.
The existing remote acknowledgment still applies to the exact displayed binding.
Default zero preserves legacy bindings and public/result shapes.

The enabled path permits at most two native sends under one 180-second generation
deadline, with the same model, prepared content, token cap and temperature. Existing
shorter caller deadlines and cleanup checks remain authoritative. Each request gets
fresh policy/consent checks, exact prepared-body validation and a one-send limit;
the response closes before another request. Clients retain their existing owners.
Responses are streamed with a 512,000-byte cap. Only one explicit stopped choice
with blank/null content and no error/tool/refusal/meaningful reasoning output can
trigger recovery. Malformed, blocked, truncated, oversized or failed responses,
cancellation and content that merely becomes empty after thinking removal cannot.
No provider switch, credential change, source download or transport retry is added.
The setting is not proof of live model compatibility or broader Hermes parity.

### `JARVIS_ROLE_<NAME>_PROVIDER` · `_MODEL` · `_BASE_URL` (H277 model roles)

**Default: unset** — every role behaves exactly as before. `agents/core/llm/model_roles.py`
is a frozen table of five roles; the new names win when set, the old ones are fallbacks:

| Role | New names | Fallback | Providers | Read by |
|---|---|---|---|---|
| `main` | none (`JARVIS_ROLE_MAIN_*` is **ignored**, the doctor says so) | settings `llm.*` | not env-selectable: the main model is chosen on the H378-guarded settings surfaces | the router |
| `deep` | `JARVIS_ROLE_DEEP_MODEL` | `JARVIS_DEEP_MODEL`, then `deepseek-r1-distill-qwen-32b` | none (the router's local backend; `_PROVIDER`/`_BASE_URL` ignored) | the deep slot |
| `vision` | `JARVIS_ROLE_VISION_PROVIDER` / `_PROFILE` / `_MODEL` / `_BASE_URL` | legacy `JARVIS_VLM_*` for LM Studio/custom; none for OpenRouter/DeepInfra/Nous | `lm-studio` (= backend `lmstudio`), `openai-compatible` (= `custom`), explicit `openrouter`, `deepinfra`, `nous` or opt-in `auto` | `resolve_vlm_config`; remote composer/native backend; local-only consumers keep their local guards |
| `video` | `JARVIS_ROLE_VIDEO_PROVIDER` / `_MODEL` / `_BASE_URL` | resolved vision route when video provider/base are unset | `lm-studio`, `openai-compatible`, `gemini` | opt-in, owner-approved `video_analyze` ToolRPC |
| `approval_judge` | `JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER` / `_MODEL` / `_BASE_URL` | none | `lm-studio` (default), `ollama`, `openai-compatible` | `autonomy/approval_judge.py` |

A provider value is a ProviderProfile id: an unknown one refuses `role_provider_unknown`
(vision: `VLMNotConfigured("role_provider_unknown")`), a real one the role cannot speak to
(`anthropic` for vision) refuses `role_provider_unsupported`. **Keys never follow an
address they were not issued for.** `JARVIS_VLM_KEY` works exactly as before for
`JARVIS_VLM_URL` (or LM Studio's default); a `JARVIS_ROLE_VISION_BASE_URL` receives it only
when its scheme, host and port equal that address's, and otherwise only the dedicated
`JARVIS_ROLE_VISION_KEY` (optional; ignored without a role base URL). The judge's only
dedicated credential is `JARVIS_ROLE_APPROVAL_JUDGE_KEY` (optional): with it set, that key
and no other goes to the judge's address; without it, an `lm-studio` / `ollama` judge gets
no key, and an `openai-compatible` judge gets `OPENAI_API_KEY` only when its base URL has
the scheme, host and port of `OPENAI_BASE_URL` (else of `https://api.openai.com/v1`).
Base URLs: vision keeps the VLM `/v1` convention (LM Studio default
`http://localhost:1234/v1`, never `JARVIS_LM_STUDIO_URL`); the judge and explicit video routes use the
provider profile's address (`JARVIS_LM_STUDIO_URL` / `JARVIS_OLLAMA_URL` / `OPENAI_BASE_URL`,
else `http://localhost:1234` / `http://localhost:11434` / `https://api.openai.com/v1`).
Explicit Gemini video defaults to `https://generativelanguage.googleapis.com/v1beta`;
this video-only default does not change the chat backend or vision role.
`python scripts/doctor.py` lists every role (row `model_roles`) and warns on a bad
provider id, a shadowed legacy name (compared exactly; only the provider selector ignores
case) or an ignored variable. Its vision line is `resolve_vlm_config`'s own verdict: a
setup every vision consumer refuses (`vlm_model_unset`, `vlm_url_unset`,
`vlm_preset_unknown`, …) shows `off (<reason>)` and warns, and its local/remote label is
`VLMConfig.is_local` (a loopback custom VLM is local).
Local addresses in doctor/judge status expose only the loopback HTTP origin;
userinfo, path, query and fragment are never displayed. The roles API omits URLs entirely.

**Explicit OpenRouter vision** uses `JARVIS_ROLE_VISION_PROVIDER=openrouter` and a
required `JARVIS_ROLE_VISION_MODEL`. It defaults to `https://openrouter.ai/api/v1`.
The dedicated `JARVIS_ROLE_VISION_KEY` takes precedence, including at that default;
otherwise `OPENROUTER_API_KEY` is used only on the canonical HTTPS origin (default
port 443). Another `JARVIS_ROLE_VISION_BASE_URL` requires a dedicated role key.
Remote HTTP, URL userinfo/query/fragment, malformed models/keys and missing keys
refuse. Legacy VLM variables and `OPENROUTER_BASE_URL` do not configure this route.

The composer discloses the selected model, destination and effective data policy.
It sends all six validated live `llm.openrouter_*` routing controls; an unreadable
or malformed setting refuses instead of dropping a restriction. Those controls
are included in the consent binding and checked at the final HTTP hook, even with
empty recovery disabled. Changed settings/keys/models require a fresh preview.
Status discloses any `selection_requirements` for the chosen route. The HUD offers
separate training and expensive-model confirmations, initially unchecked, for
this image draft. CLI image turns require `--acknowledge-training` and/or
`--confirm-expensive` when requested, in addition to `--remote-vision URL` for a
remote destination. The POST flags are strict booleans and default to false;
remote acknowledgement alone cannot clear them. The exact guard findings, prices
and threshold participate in the destination binding and physical-send checks.
Required training consent must reach the audit before any model client is made;
cost confirmation keeps the existing best-effort audit. These confirmations grant
no reusable provider or unattended-role permission. In particular, `:free` models
and `data_collection=allow` do not silently bypass training guards.
The inherited video route reports
`video_vision_provider_unsupported`; signed OpenRouter video remains a separate
unfinished increment.

**Nous account authentication** is a provider-discovery prerequisite, available via
`nerva auth nous login|status|logout --profile NAME`. Set a registered public OAuth
client ID in `JARVIS_NOUS_CLIENT_ID` on the hub; this build does not assume that a
Nerva registration exists or reuse the Hermes application's identity. Optional
`JARVIS_NOUS_PORTAL_URL` and `JARVIS_NOUS_INFERENCE_BASE_URL` are explicit operator
overrides. Account data stays encrypted under the Nerva data root. All four
`/api/oauth/nous/*` routes require admin authorization; status makes no provider
request, and logout removes only the selected local profile. Login alone does not
configure vision or main-chat routing. See [Nous account setup](nous-auth.md).

**Explicit Nous vision** uses `JARVIS_ROLE_VISION_PROVIDER=nous` and an owned
`JARVIS_ROLE_VISION_PROFILE` (default `default`). The account's Portal and inference
endpoint own the credential destination. `JARVIS_NOUS_INFERENCE_BASE_URL` is an
explicit account endpoint override; if `JARVIS_ROLE_VISION_BASE_URL` is also set,
it must exactly match the prepared account endpoint. A nonempty
`JARVIS_ROLE_VISION_KEY` refuses configuration: it cannot replace account OAuth.
The role's explicit `JARVIS_ROLE_VISION_MODEL` wins on the normal inference host;
the welcome host always selects `nous/welcome`. Login alone enables neither image
delivery nor main-chat selection.

Without an explicit model, `GET /api/vlm/composer/status` prepares usable account
credentials off the request loop and discovers a Portal vision recommendation. The
public recommendation request carries no bearer token. A known free account uses
only the free recommendation; paid or unknown entitlement tries paid, then free;
if neither exists, selection falls back to `google/gemini-3.6-flash`. The public
catalog has a 600-second profile/Portal cache and bounded disk last-good fallback.
The account entitlement cache is separate and credential-scoped. The status query
`refresh_catalog=true` refreshes catalog metadata; it does not force OAuth token
rotation, though unusable credentials may undergo their normal refresh. An explicit
role model and welcome endpoint bypass recommendation metadata.

Image POSTs and role/policy readers use only the locally prepared selection. They
do not refresh OAuth or discover a replacement model. Selection is stored under the
encrypted account profile and becomes unavailable after logout, token/client/issuer
or relevant configuration drift, or expiry. Remote destination, training and cost
confirmations still apply to the actual model, endpoint and wire; local-only image
consumers stay local. Inherited Nous video currently refuses until a video adapter
exists. `JARVIS_NOUS_ANTHROPIC_WIRE=chat` is the default. `native` uses Messages
only for `anthropic/*`; `auto` and invalid values currently use chat/completions.
The wire is included in the reviewed destination identity.

**Explicit DeepInfra vision** uses `JARVIS_ROLE_VISION_PROVIDER=deepinfra`.
`JARVIS_ROLE_VISION_MODEL` pins a model and bypasses metadata discovery. Without
that pin, composer status selects the first served chat/vision model from the
credential-scoped catalog, preserving catalog order and Hermes's legacy ID filter
for entries without surface tags. No catalog selection means unavailable.
The base is the role base, then `DEEPINFRA_BASE_URL`, then
`https://api.deepinfra.com/v1/openai`. The dedicated role key wins; ambient
`DEEPINFRA_API_KEY` is accepted only on the canonical HTTPS origin/default port443.
A custom origin requires a dedicated role key; legacy VLM variables are ignored.

For this provider, `GET /api/vlm/composer/status` may send an authenticated metadata
request to `/models?filter=true&sort_by=hermes`. It sends no prompt or image;
`reachable=null` still means inference connectivity is untested. Positive model
selections persist in a bounded process-local cache; failures retry after60 seconds.
`refresh_catalog=true`, used by the HUD's Refresh vision destination button,
refreshes metadata and revokes the old selection on failure. Explicit models bypass
catalog refresh. Catalog requests use a direct transport, no redirects, a five-second
deadline and a2 MiB response limit. A later image POST never discovers another
model: it requires the reviewed selection and independent remote/selection
confirmations. Keys, models and physical-request changes invalidate old approval.
Data policy is unknown. Local-only consumers stay local; inherited signed video
refuses with `video_vision_provider_unsupported`.

**Explicit DeepInfra main routing** requires `llm.compatible_provider=deepinfra`,
an explicit `llm.compatible_model` and `DEEPINFRA_API_KEY`. Its endpoint is exactly
`https://api.deepinfra.com/v1/openai`; a trailing slash or explicit port443 is
normalized, while other paths/origins are refused before a request. The same rule
applies to `DEEPINFRA_BASE_URL` for this main route. It supports text, tool turns
and native SSE streaming; an inherited main image turn uses the exact selected
model and credential under the existing independent image/data acknowledgements.
The unknown data policy still requires the applicable current H513 acknowledgement.
An incomplete explicit DeepInfra selection refuses cloud fallback. This main
route does not discover a default model or use the dedicated vision role's custom
endpoint behavior. Live model/tool/stream/image compatibility remains unverified.

**Opt-in automatic image selection** uses `JARVIS_ROLE_VISION_PROVIDER=auto`.
The standalone composer has no selected conversation-main route, so it tries
OpenRouter, then Nous, then DeepInfra. A future caller may pass an actual selected
main vision route; unrelated global chat settings do not supply one. OpenRouter
uses its dedicated free vision model when the role model is blank. Nous requires
usable owned credentials; DeepInfra requires a pinned model or positively served
vision catalog selection. A missing candidate is skipped; malformed authority or
privacy settings refuse. An explicit role base URL is authoritative and requires
an explicit role model and key scoped to that origin.

Composer status prepares metadata, shows the selected provider, model and
destination, and returns a consent binding that includes the auto source. Image
POST resolves locally without discovery or OAuth refresh. Switching providers,
credentials, model, endpoint, wire or effective policy invalidates the earlier
confirmation before images leave the hub. Training and cost acknowledgements
remain independent. Auto selection is unavailable to inherited video and does
not make local-only consumers send images to a remote provider. This is a bounded
image-composer slice, not complete H277 parity.

The setting `llm.image_input_mode` (Settings, **Images attached in the app**) decides for a picture
attached in the desktop chat. `auto` is the behavior described here. `native` sends it to the agent's own
model, whatever `JARVIS_ROLE_VISION_PROVIDER` says, or refuses. `described` never uses the agent's model for
the picture: the vision role writes a description, and the agent answers from that text
([details](INBOUND_MEDIA.md#pictures-and-files-you-give-nerva-in-the-app)). A strictly local agent refuses a
remote vision model in all three.

The `vision_analyze` tool uses the same role when an agent looks at a picture by itself and its own model does
not see images in tool results. Only a model on this computer answers there; one elsewhere needs an approval
for each picture, through `vision_analyze_cloud` ([details](INBOUND_MEDIA.md#pictures-the-agent-looks-at-by-itself)).

**Video understanding** requires `JARVIS_VIDEO_ANALYSIS=1` and a valid resolved video
route. When both video provider and base URL are unset, a configured vision route
supplies its actual native endpoint; a nonblank, non-`auto` video model overrides its
model, otherwise video inherits the resolved vision model. An explicit video provider
or base URL needs its own model. When inheriting vision, an invalid configured vision route refuses instead
of silently selecting another destination. With no vision configuration, the existing
explicit video-model route remains available. It reads one file within `JARVIS_FILE_ROOTS` or one public HTTP(S) video
URL, then sends a `video_url` message to LM Studio/OpenAI-compatible, or native
`contents`/`inline_data` to an explicit Gemini route. The configured model must understand
that native payload; listing an adapter does not prove the installed model supports
video. There is no frame extraction, Ollama video adapter,
inbound attachment ingestion, or video generation in this consumer.

The `video_analyze` tool is offered through the `video` job toolset when enabled, and every execution
requires its own Decision Inbox approval and signed task mediation. Configure
`JARVIS_TASK_MEDIATION=enforce`; other mediation modes refuse video intake and execution.
The source, question, role configuration
and credentials are bound to that approval. `JARVIS_ROLE_VIDEO_KEY` wins when set;
otherwise video may inherit the vision adapter's guarded effective key only for the
same provider and normalized complete native request URL. Same-host/different-path
destinations cannot borrow that key; no raw global provider key is read. Changing
inherited configuration invalidates the approval before network dispatch and withholds
late results. Explicit Gemini video uses only `JARVIS_ROLE_VIDEO_KEY` as
`x-goog-api-key`; it never reads `GEMINI_API_KEY` or inherits a vision key/configuration.
Its primary key, like fallback keys, is limited to 4096 printable ASCII characters.
Gemini models accept an optional `models/` prefix followed by one ASCII model slug
using letters, digits, dots, underscores and hyphens; the slug starts alphanumerically.
Recomputing the approval class can still read the scoped local file to
verify its content hash. Local files use bounded,
descriptor-scoped reads on POSIX systems. Public URL reads validate DNS and redirects,
refuse embedded credentials, and cap the download at 37,500,000 bytes (50,000,000
base64 characters). Private-network URL sources are refused.

Container MIME declarations follow the extension: MP4 `video/mp4`, WebM `video/webm`,
MOV `video/quicktime`, AVI `video/avi`, MKV `video/x-matroska`, MPEG/MPG `video/mpeg`.
This is a declaration, not media decoding or verification. Gemini refuses Matroska;
if any configured candidate cannot accept the declared MIME, intake refuses the chain.
Native Gemini JSON must be **strictly below 20,000,000 UTF-8 bytes**, including prompt
and base64. This conservative local implementation bound is checked before any model
client or lane send and again on actual request bytes. Larger upload/lifecycle support
remains open. A Gemini success must contain one unblocked STOP candidate and nonempty
visible text; thought parts are omitted. Blocked, malformed or empty success neither
discloses an answer nor authorizes fallback.

Remote destinations require HTTPS, `JARVIS_ROLE_VIDEO_ALLOW_REMOTE=1`, per-call
`allow_remote=true`, and an independent, configuration-bound **Video analysis**
acknowledgment in Security Posture. Strict-local mode, `llm.cloud_fallback=never`,
and local-only agents still forbid remote model use; safe mode refuses this tool.
Both feature flags default to off. This control
does not turn on a model or authorize a paid service. Provider/model behavior still
requires a separate live acceptance run.

An optional `JARVIS_ROLE_VIDEO_FALLBACKS` JSON array configures up to four ordered
fallbacks. Every record must contain exactly `provider`, `model` and `base_url`;
the native `lm-studio`, `openai-compatible` and `gemini` adapters are supported. The raw
array is capped at 8192 UTF-8 bytes; model names at 256 characters, URLs at 2048,
and fixed slot keys at 4096 printable ASCII characters. Blank/`auto` models,
extra fields, incompatible protocol hosts, URL credentials/query/fragment and
remote HTTP refuse the entire chain, including an invalid candidate that would
otherwise remain unused. LM Studio endpoints must be loopback.

Credentials come only from `JARVIS_ROLE_VIDEO_FALLBACK_1_KEY` through `_4_KEY`.
Empty keys support keyless local/custom servers. Fallbacks never borrow primary,
vision or main-model credentials. Security Posture exposes independently scoped
**Video fallback 1–4** controls for configured candidates. Each remote destination
needs its own current acknowledgment as well as the existing remote and cost
permissions, even if the primary is local. Unconfigured slots remain hidden.
Adding, removing, reordering or changing a configured route invalidates the task
approval; changing its destination/model/key also invalidates that candidate's
consent. With an empty chain, the existing primary approval and consent format
remains unchanged. Configuration and consent do not establish provider entitlement.
Approval notices show origin-only destinations; long chains use compact model/origin
labels with a digest to fit the existing 200-character ToolRPC label limit. The
complete ordered identities remain bound to the signed approval.

By default the approved chain sends once per candidate and only advances after recognized
provider failures: authentication, payment/quota, rate limits, narrowly classified
model incompatibility, or owned transport timeout/connection failures. Body-based
classification reads bounded structured error fields; a generic 400/403/5xx,
malformed successful JSON or an empty answer does not select another provider.
Neither source failures nor kernel, consent, request-integrity or cancellation
failures permit fallback. SDK-specific credential/parameter recovery remains separate. Structurally valid
empty results have the independently approved consumer-retry option below.

`JARVIS_ROLE_VIDEO_TRANSIENT_RETRIES=1` permits **one additional primary attempt**
after an owned typed connection/remote-protocol failure or a bounded HTTP 408/5xx
response within each consumer call. It never transiently retries a fallback candidate or an ordinary timeout; timeout
retains the existing approved fallback behavior. After retry exhaustion, connection
failures may use that existing fallback, while generic HTTP 408/5xx refuses without
switching provider. Auth/payment/rate/model failures use the existing fallback
directly. Source, factory, hook, policy, consent, kernel, cancellation, cleanup,
oversized-response and malformed/blocked/empty-success failures never use this
transient retry. Valid empty results use only the separate option below.

The setting accepts only `0` or `1` (unset/blank means `0`); surrounding ASCII
spaces are normalized, controls/non-ASCII/overlong values refuse. Enabled policy is
bound into each task approval and displayed in its notice. Changing it invalidates
pending execution. Destination/model/key consent scopes stay unchanged, and zero
retains the existing approval class, notice and result format. An enabled call
reports failed attempts with a one-based `attempt` per route and, on success,
chosen-route/provider/model plus `chosen_attempt`, including single-route calls.
The retry reconstructs the body and client after cleanup and fresh authority checks,
without fetching the source URL again. No backoff or SDK retry is hidden underneath.

`JARVIS_ROLE_VIDEO_EMPTY_RETRIES=1` permits **one additional whole-chain call**
after a structurally valid successful response has no visible analysis. It uses
the same strict0/1 parser and is bound into the individual signed task approval;
changing the setting invalidates pending execution. The approval notice describes
both budgets when enabled. Default0 preserves existing class, notice and result
formats. Each new call starts at the primary, including after an empty fallback;
this does not advance to another fallback on an empty result.

The existing transient budget applies independently within each call, for at most
`2 * (route_count + primary_transient_budget)` native sends under the same180-second
total deadline. Source bytes and question are prepared once; clients and bodies
are fresh for each physical send. Full task/kernel/consent/route checks run before
send and after cleanup. A second empty response refuses. Exhausted provider chains
without valid empty output do not restart.

Compatible empty classification requires one explicit `stop` choice, a present
string/null content field, and no refusal/tool/function or meaningful reasoning
output. Gemini requires one unblocked `STOP` candidate with valid text parts and
no visible text. Malformed, missing/unknown finish, truncated or blocked responses
never qualify. Existing nonempty reply behavior is preserved. Enabled provenance
uses fixed `empty_output` failure category, `consumer_call` and per-route `attempt`;
success includes `chosen_call`, `chosen_attempt` and selected route/provider/model.
No provider body or credential enters that provenance. Image and other-adapter
recovery and wider upstream output normalization remain separate work.

One 180-second execution deadline includes source access, model attempts and
cleanup. Each model attempt has a 65-second ceiling and a 60-second native HTTPX
timeout; the source download retains its 35-second sub-limit. Model responses,
including error bodies, are capped at 512,000 bytes. Each client closes before the
next attempt or lane. Authority and the whole approved chain are rechecked at transitions,
physical sends and disclosure. The prepared video and question are reused without
fetching a URL source again; local-file checks can reread bytes to verify their
approved hash. Results expose fixed attempt categories and the successful model,
without failed provider bodies, destination paths or credentials.

**Shared local auxiliary models (H277).** Eight optional model IDs select a model
on the router's existing local backend independently of the conversation model:

| Setting | Consumer | Fallback when unset or ASCII-space-only |
|---|---|---|
| `JARVIS_AUX_SESSION_TITLE_MODEL` | Session title generation | Dedicated `qwen3:7b`; an unavailable model keeps the instant title |
| `JARVIS_AUX_QUERY_REWRITE_MODEL` | Recall query rewriting | Active local model, then `qwen3:7b` |
| `JARVIS_AUX_REVIEW_MODEL` | Background/on-demand conversation review. Unset (or naming the active model) the per-turn review reads the conversation whole; naming another model switches it to the digest replay: the newest 24 turns verbatim over cut one-line digests of the older ones (H443) | Active local model, then the agents' default (`DEFAULT_AGENT_MODEL`) |
| `JARVIS_AUX_COMPRESSION_MODEL` | Context compression summary | Active local model, then `qwen3:7b` |
| `JARVIS_AUX_ACQUISITION_CAPABILITY_MODEL` | Governed capability generation | Active local model, then `local` |
| `JARVIS_AUX_ACQUISITION_DRAFT_MODEL` | Grounded acquisition plan drafting | Active local model, then `local` |
| `JARVIS_AUX_SOUL_DESCRIPTION_MODEL` | Local SOUL description proposal | Active local model, then `qwen3:7b` |
| `JARVIS_AUX_ONESHOT_MODEL` | `run_oneshot` side calls: `/btw`, the plugin LLM facade | Active local model, then `qwen3:7b` |

Read when each operation starts; changing one does not change the active
conversation model or the other auxiliary tasks. Acquisition captures the backend
and model once for both JSON attempts; a new operation can see later changes. Values are opaque printable Unicode model IDs,
at most 256 raw characters; surrounding ASCII spaces are removed. Invalid types,
controls/nonprintable characters or oversized values refuse that auxiliary call without echoing
the value or silently selecting another model. These settings do not install a
model, choose a provider/URL/key, enable a feature, or add retries/cloud fallback.

**The local server of one background task (H261).** A value of `llm.auxiliary_models` is a
model ID, which runs on the local server that serves the chat, or
`{"provider": "lm-studio" | "ollama", "model": ID}`, which keeps the task on that server
whichever one serves the chat (also with `llm.backend_type` set to the other). Two tasks can
so use two servers, even for one model name. The address is the hub's own (`llm.lm_studio_url`,
`llm.ollama_url`), never part of the choice, and must be a loopback one: a server elsewhere is
refused before anything is sent. When the chosen server does not answer, the task fails;
nothing is sent to the other server or to a cloud unless the owner put it on the task's
fallback list or, for the three tasks that may use a cloud, chose one. A `JARVIS_AUX_*_MODEL`
variable replaces the whole choice, server included. `GET /api/admin/task-models` and
`GET /api/model/auxiliary` list the last failures of each task since the hub started: provider,
model, address, reason and time, never the prompt or the server's text. Settings → Model setup → Task models shows and edits both; `nerva config task-models --edit` asks for the server too.

**Background routes (H379).** `GET /api/model/auxiliary` lists every task above plus
image reading, with its provider, model, address, recorded use and why a saved route is
not used now. `PUT` stores the owner's choice in the setting `llm.auxiliary_routes`,
empty by default, so every task stays on this machine until the owner chooses otherwise.
Only titles, recall rewriting and compression may name a cloud provider; review,
acquisition, SOUL drafts and side calls stay local. A provider chosen without a model
uses that provider's own low-cost default. The owner acknowledges what is sent when
choosing. The agent's policy is read first: text of `frigga`, `ultron` and `howard`, of an
unknown agent, of a guest or of a private turn stays local, as does everything when
strict-local is on, cloud use is off or the turn itself must stay local. A title or a
recall question leaves only when it is exactly the message sent to the chat route or on a
channel. The chat route serves the chat page, the terminal and API clients alike, and the
hub cannot tell typed text from pasted or piped text: a reply of `frigga` that is pasted or
piped into a message to another agent counts as that message. Text the hub put together (a
workflow step, a room, a webhook, a forward, an attachment) stays local. Older turns are
summarised by a cloud only when the hub followed the conversation from its first message
since it last started, every message in it was sent by the owner on a channel, and every
answer was made from that conversation alone (beside the agent's own persona and the hub's
fixed notes). One message through the chat route (chat page,
terminal or API client) keeps the conversation's summaries local for good. So does one answer
that drew on a tool, core or recalled memory, looked-up data such as mail or calendar, a
file, a project file, a loaded skill, a skill that did not ship with the hub, or an approval
result, and one reply no model wrote, such as a command's. Once core memory holds anything,
every answer draws on it, so summaries always stay local.
`memory.recall_enabled`, `memory.recall_query_rewrite`, `memory.compression_summarizer` and
`memory.context_compression` are off as shipped; the panel names the setting that keeps a
chosen task from running. A saved image-reading choice is not used when strict-local is on
or cloud use is off; `JARVIS_ROLE_VISION_*` and `JARVIS_VLM_*` variables win over it, keep
their own rules, and cannot be changed from the panel. An image sent to `frigga`, `ultron`
or `howard` never goes to a remote model. The policy is checked again before each physical
request. A cloud failure falls back to the local model, and a local failure never goes
to a cloud. Use is recorded as `background:<task>` in the cost ledger. The
`JARVIS_AUX_*` settings name the local model used when a task stays local. Settings → Model panel edits both, along with the main model and ensembles.

**Fallback lists of background tasks (H635).** `llm.auxiliary_fallbacks` holds
`{task: rows}`, at most four rows each, apart from the conversation's `llm.local_fallbacks`.
`GET` and `PUT /api/admin/local-fallbacks?task=TASK` and `nerva config fallbacks --task TASK`
are its only writers. `review`, `soul_description`, `oneshot` and the acquisition tasks accept
local rows only. See [the guide](model-fallbacks.md#order-the-fallback-models-of-a-background-task).

SOUL drafts also require a proven direct loopback LM Studio or Ollama transport;
their private persona text is checked against the selected model, prompt and
request budget at dispatch.

The shared invocation retains the existing H513 policy checks at every attempt
and physical request. Titles, rewriting, review and compression reject job-model
pins. Acquisition retains its existing strict-local behavior independent of job
pins; these settings do not make a job pin select its acquisition model. Titles and rewriting keep their token
budgets and Qwen3 `/no_think` behavior; review keeps its bounded learning settings;
compression keeps streamed activity, inactivity/hold limits and offline digest
fallback. Acquisition keeps its two-attempt JSON bound, 2048/1024-token budgets and
temperature progression from 0.2 to 0; policy, configuration and provider failures
do not become JSON retries. A local server that answers with an error or cannot be
reached ends the acquisition step after one request; a model that answers with no
visible text keeps the one JSON retry. Each auxiliary task and the approval judge is
checked through an empty answer, HTTP 503 and a refused connection on the real LM Studio
adapter (`tests/test_h277_role_failures.py`): it reports no result, sends only to its
own loopback address and model, and leaves the other tasks on their own models.
There is no model-ID editor or auxiliary listing in the HUD/native app
for these environment settings. Broader auxiliary discovery/recovery remains open.

The explicitly configured native OpenAI-compatible approval judge may repeat once
after a bounded structured HTTP400 that rejects `temperature`. Only temperature
is omitted; the exact96-token advisory or16-token smart cap and all other request
fields remain. Both sends share the original total timeout and recheck current
role configuration, H513 consent, queue validity and direct physical request
identity. A later judgement starts with temperature again. Other failures do not
replay; this changes no strict-local auxiliary route or provider activation.

**The approval judge** (`JARVIS_ROLE_APPROVAL_JUDGE_MODEL` set): each tool call queued on
the action-approval queue is shown to that model **after** the card exists; its risk
score (0–100) and one-line reason appear on the card as a labelled *model opinion*, with
the judge's provider and model on the item and in the signed audit rows
(`action_approval.judged`, `action_approval.decided`). It never changes the status, never
approves, never blocks, and the request never waits for it. Skill-change cards are not
judged. `JARVIS_ROLE_APPROVAL_JUDGE_MODEL=active` reuses the model LM Studio / Ollama
already has loaded (no second model on the GPU; any other LM Studio model may load one
next to the main one).

Blocked Decision Inbox tasks use the same optional judge and shared capacity
(two concurrent calls, at most 32 queued/running opinions). Task annotations live
in separate SQLite tables, outside signed payloads and receipts; edits invalidate
the previous opinion. Notification delivery does not. The HUD keeps decisions
available while waiting and stops polling each card after `17 * timeout + 5`
seconds. An opinion is never an approval or an execution receipt.

`GET /api/llm/roles` requires user authentication and returns configuration only:
all base URLs are omitted and `reachable` is null. `/api/vlm/describe` refuses
non-loopback endpoints and selection-guard findings before creating a client,
including when its request selects a model override.

**Where the text goes.** For each queued approval, its tool name, agent, summary and
arguments (fenced as untrusted data, invisible characters stripped, capped only when the
whole snapshot exceeds 4000 characters, cutting the largest values first so every key
stays visible) are sent to the judge model.
When anything was cut the judge is told to score the call as high risk, the item and the
audit row carry `truncated: true`, and the card says "judged on a shortened copy".
Snapshots beyond the scan depth fail closed with `nesting_too_deep` and `truncated: true`;
a remote judge refuses them. If keys alone cannot fit the budget, no judgement is
dispatched. By default there is no judge. A local judge
(`lm-studio` / `ollama` on a loopback address) keeps the text on this machine (still an
`llm:<provider>` row in the egress ledger). Any other judge — a LAN LM Studio, or any
`openai-compatible` endpoint, even on loopback — sends that text to its base URL and runs
only with `JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE=1`; it is off under
`JARVIS_STRICT_LOCAL=1`, `llm.cloud_fallback=never`, and safe mode (safe mode turns off
even a local judge), and never sees an item from a local-policy agent or a tainted one: a
`tainted` mark on the action, its metadata or anywhere in its arguments, or a queue from a
turn with an untrusted origin (with a configured judge, the item is stored with
`tainted: true`). Queued and running cards expose runtime-only `judge_pending: true`;
dispatch re-checks live privacy policy and pending state after its slot wait, counting
revocations as `skipped_revoked`. A model the H378 guards flag (trains on inputs, or over
the cost line) keeps
the judge off (`judge_trains_on_inputs` / `judge_over_cost_line`): an env choice cannot
carry the acknowledgement the settings surfaces ask for. The judge's state and reason are
on `GET /api/actions/pending` as `judge`.

`JARVIS_ROLE_APPROVAL_JUDGE_TIMEOUT` (default `20` s) bounds each judgement: a value
below 1 s or unparsable falls back to 20 s, and a value above 60 s is 60 s. A timeout, an
error or a reply that is not exactly `{"risk", "why"}` stores nothing. At most 2 judge
calls run at once and at most 32 are in flight or waiting; past that a queued item is not
judged (its card says "not available"; `judge.skipped_busy` on `/api/actions/pending`
counts them). Injection flags are computed over every string in the call (keys and values,
at any depth), so a newline or tab between the words does not hide them.
**Cost/benefit:** a second opinion on each queued call for one small-model call each, at
the price of sending the call's text to the judge (local by default). **Revert:** unset
`JARVIS_ROLE_APPROVAL_JUDGE_MODEL`; stored opinions stay on their items.

### `JARVIS_FAULT_INJECT` (test lane only)

**Default: OFF.** Arms the in-process failure-injection harness
(`agents/core/observability/fault_injection.py`: `llm_down` / `db_corrupt` /
`disk_full` / `clock_skew`) **for the test lane**.

**ON:** `inject(FaultPlan)` may patch httpx send, `open()` / `sqlite3.connect` under
the data root, and `time.time` for the duration of a `with` block. Nothing outside
`data_root()` is ever touched.
**What stays gated:** `JARVIS_HARDENED=1` refuses unconditionally
(`fault_injection_refused:hardened`, surfaced at boot via `boot_problem()`); path
targets outside `data_root()` are refused by name; a misspelled value stays off
(AUD-14).
**Cost:** none when off — the module is only imported by tests.

### `JARVIS_EVAL_LIVE` · `JARVIS_EVAL_LIVE_URL` · `JARVIS_EVAL_LIVE_MODEL` · `JARVIS_EVAL_LIVE_MIN_SCORE`

**Default: OFF.** They configure the live eval gate: the golden dialogues are sent to a real model
and the replies are scored by fixed rules, without a second model as judge. Start the model server
first, then run on the owner's computer:

```
python -m agents.core.observability.companion_eval --live-gate --model <model id>
```

The command itself needs no flag. It exits with 0 when the run passed, with 1 when it failed or
could not run (it says which), and with 2 for a `--min-score` that is not a number from 0 to 1.

| Variable | Option | Default | What it sets |
|---|---|---|---|
| `JARVIS_EVAL_LIVE_MODEL` | `--model` | none | The model id. Without one the gate fails and says so. |
| `JARVIS_EVAL_LIVE_URL` | `--base-url` | `http://127.0.0.1:1234/v1` (LM Studio) | An OpenAI-compatible server. Ollama is `http://127.0.0.1:11434/v1`. The dialogues are sent there, so a remote address sends them out; they are made up and contain nothing of yours. |
| `JARVIS_EVAL_LIVE_MIN_SCORE` | `--min-score` | `0.5` | The mean score a run needs. One canned sentence for every question scores 0.46. A variable that is text, or is negative, counts as not set; with one above 1, or `nan`, the gate does not run and says so. |
| `JARVIS_EVAL_LIVE` | none | off | `1` makes the scheduled gate (`--ci-gate`) run the live gate too and fail when it fails. |

The command reads these variables from the shell that starts it, not from `.env`.

**When a run passes:** its score reaches the floor, at least one case passed, and no case fails that
passed in this model's last run that passed. A failed run is never what the next one is compared
with, so repeating a regression stays red until those cases pass again.
**What is recorded:** the score, the verdict, the floor and the run it was compared with, in
`datasets/companion_v1-live-<model>/runs.jsonl` under the eval folder: `JARVIS_EVAL_STORE`, else
`eval` in the data folder. To start over on purpose, move that file away; the next run then has only
the floor to reach. A run that could not start is not recorded.
**The release check** (`python scripts/release_gate.py`) reads the newest recorded live run over all
models in its `live-eval-evidence` row: PASS when that run passed, FAIL when it failed or when there
is none, WARN when it passed more than 30 days ago, is dated in the future, has no verdict (the advisory
`--live-model` lane records none) or cannot be read. Run both commands with the same `JARVIS_EVAL_STORE` and data folder;
a run made with `--store-root` elsewhere is not seen. The row blocks no merge.
**Cost:** one request to see that the server answers, then one per dialogue (48 today), at your
model's speed.

### `JARVIS_REALITY_HARNESS`

**Default: OFF.** The reality harness runs each capability's contract against its real rail. The
contracts that need more than this repository are marked live and are skipped while the flag is off.
Two are registered, and both need your own computer and no account:

* `local-model-live`: one turn of the strictly local agent Ultron, through the hub's router,
  guardrails and local-only gate, on the LM Studio or Ollama of this computer;
* `installed-chrome-live`: one browser plan that is held for approval, approved, and run once in the
  installed Chrome, on a page the case itself serves on 127.0.0.1.

To run only these two, from the checkout and with the hub's Python:

```
python -m agents.core.observability.reality_evidence --local-live
```

This command needs no flag; it skips the contracts only when the variable is set to an off value such
as `0`. `--local-live model` or `--local-live chrome` runs one of them. Chrome also needs
`python -m pip install -r requirements-browser.txt`.

| Option | Default | What it sets |
|---|---|---|
| `--lm-studio-url`, `--ollama-url` | `NERVA_LM_STUDIO_URL`, `NERVA_OLLAMA_URL`, else ports 1234 and 11434 | Where the model server is. Only an address of this computer is accepted. When both servers answer, LM Studio is the one asked, as in the hub. |
| `--model` | the hub's shipped default (`google/gemma-4-12b`) when the server lists it, else the first one it lists | The model to ask, by the id the server gives it. |
| `--json-out`, `--store-root` | none | Keep the record of the run in a file, or in a folder. Neither may be in the hub's data folder. |

It runs beside a hub in daily use: each contract works in a temporary folder that is removed, and the
hub's data folder is not opened. So it does not know the hub's settings or `.env`; a server on another
port has to be named. The answer for each contract is `passed` with what answered and `local`,
`not exercised on this host` with what is missing, or `FAILED` with the reason.
The exit code is 0 when everything asked for passed, 1 when something failed and 2 when something was
not exercised, nothing was run, or the record could not be written where you asked.
**What a pass does not do:** it promotes nothing in the readiness registry. It is a record of one run.
**Cost:** one short model call, and one browser start.

## Wave 2026-09-07 — the front door (HA-5b)

Four variables, three doors. One of them is the exception to this page's rule: it ships
**default ON**, because it is a guard, not a capability — switching it off is what costs.

### `JARVIS_CHANNEL_PAIRING`

**Default: ON** (`agents/core/channels/pairing.py`, `env_flag(..., True)`). An unknown sender on a
chat channel is held until the owner pairs them (HUD Pairing card, or the single-use
`t.me/<bot>?start=<token>` deeplink). **What `0` changes:** every sender is admitted — and the
boot guard `assert_guarded_channels` then refuses to start a channel whose token is set unless
an allowlist names at least one id or `JARVIS_CHANNEL_OPEN=1` acknowledges an open bot. A typo
refuses boot like the other posture flags. The guard runs twice: early, and again from the
lifespan once `.env` is loaded (`assert_front_door`), so a token that lives only in `.env` is
seen. The door it counts: the Telegram bot. **Cost of ON:** on upgrade the owner must pair
themselves once — or set `TELEGRAM_ALLOWED_USER_IDS`, which now passes the gate on its own.
With pairing on, the unauthenticated `POST /api/channels/pairing/request` door is live too
(bounded pending list, store-wide budgets for new requests and for code guesses, the rate
limiter); `0` closes it. At most 50 new requests are filed in ten minutes, on all channels
together. Past that, a new sender is held without a request or a reply, so a crowd cannot push
the requests that wait off the list. A right code or a pairing link still lets its sender in.
Five wrong pairing codes in a row, from any sender, close code checks for one hour: no code
is looked at until then, the right one included, and each gets the reply a wrong one gets.
The count and the hour survive a restart, guessing during the hour does not lengthen it, and
a right code or a new code clears the count. Setting a new code ends the hour at once;
approving a sender by hand and pairing links are not affected. `nerva pairing list` shows the
minutes left.
Only a direct message asks to be paired. In a Telegram group, a message from a sender who is
neither paired nor allowlisted is ignored and written down nowhere: no pending request and no
reply, whether it mentioned the bot, was only observed (`TELEGRAM_GROUP_OBSERVE=1`) or came from
a group that needs no mention (`TELEGRAM_GROUP_REQUIRE_MENTION=0`). A busy group therefore
cannot fill the pending list, which drops its oldest request when full. A group member who
wants in writes to the bot directly; once approved, they are answered in the group too.
In a direct chat, an unknown sender is told once that the message waits for the owner; more
messages within ten minutes get no further notice. A photo, a voice note or a file is treated
like text and is not downloaded until its sender is admitted. Held messages do not count
against `channels.rate_limit`. To say nothing and file no request at all, set
`channels.unknown_dm` to `ignore` (**Settings**, or `nerva config set channels.unknown_dm ignore`);
the owner then pairs people with a pairing link. The default is `pair`.
`TELEGRAM_GROUP_ALLOWED_USER_IDS` (comma-separated user ids) limits who is heard in groups. It
admits nobody by itself: a person it names still has to be paired or allowlisted, and direct
messages ignore the list. Empty means every admitted sender.

### `channels.inbound_rules` (default `{}`)

Who is answered on a channel, in one chat or in one forum topic, and at what hours (H111). Set it in
the HUD (**Channels**, then **who is answered, and when**) or with `nerva config set
channels.inbound_rules '<JSON>'`. A change made in the HUD holds from the next message.

```json
{
  "*": {"hours": ["mon-fri 08:00-20:00", "sat 10:00-14:00"]},
  "telegram": {"wake_words": ["hey house"]},
  "telegram:-1001": {"mention": false, "senders": [42, 43], "observe": true},
  "telegram:-1001:7": {"answer": false},
  "voice": {"hours": ["daily 07:00-23:00"]}
}
```

A key is a place: `*` (every channel), a channel, one Telegram chat, or one forum topic of it. Each
field comes from the narrowest place that sets it.

| Field | What it does | Where |
|---|---|---|
| `mention` | `true`: in a group, answer only a message that names the bot, replies to it, is a `/command@bot` or holds a wake word. `false`: answer every message | `*`, `telegram`, a chat, a topic |
| `wake_words` | words or short phrases that call the bot like its name does, whole words in any letter case. They are not patterns. `[]`: none | the same |
| `observe` | keep what is not answered in a group as context, without an answer | the same |
| `answer` | `false`: never answer in this chat or topic | a chat, a topic |
| `senders` | the user ids that are heard in this group, or `"any"` for everyone who is admitted | a chat, a topic |
| `hours` | when to answer, in the time zone of `general.timezone`: `mon-fri 08:00-20:00`, `sat,sun 10:00-14:00`, `daily 22:00-02:00` (past midnight), or `"always"` | everywhere |

The rules are asked in one order, and the first one a message breaks decides it: a kind of chat Nerva
does not know, `TELEGRAM_ALLOWED_CHAT_IDS`, `answer`, `TELEGRAM_GROUP_ALLOWED_USER_IDS` and
`senders`, `mention` (with the wake words), pairing, `hours`. In a direct chat only `answer`, pairing
and `hours` are asked.

* The two lists of the environment are a limit that no rule widens. `TELEGRAM_GROUP_REQUIRE_MENTION`
  and `TELEGRAM_GROUP_OBSERVE`, when set, win over the rules of `telegram` and `*`; the rule of a chat
  or a topic wins over them. A variable your administrator pinned wins over every rule.
* A rule admits nobody: a sender still has to be paired or allowlisted.
* The hours are read for the moment a message was written. One written at night is not answered
  because the hub starts in the morning. An attachment that is not answered is not downloaded.
* A person who writes to the bot directly outside the hours is told them once, until it opens again.
  A group is told nothing.
* You are not shut out: your own direct chat is always answered, and your commands work at any hour
  (`/stop@bot` in a group). In your direct chat Nerva knows you by `autonomy.owner_chat_id`; in a group
  only by `autonomy.owner_user_ids` or `TELEGRAM_ALLOWED_USER_IDS`. The answer to a question Nerva asked, and a tap on an approval, are
  taken at any hour.
* The chat in the HUD's page and `nerva chat` are not channel messages, so no rule holds for them. The
  browser channel and the voice channel have no senders and no rooms: they take `hours` only.
* What a rule left unanswered, also what `observe` kept as context, is counted by place and rule since
  the hub started, and written to the audit log once a day for each (at most 200 lines a day), without
  the text and with the place hashed.
* A stored value that is not valid is refused when you save it. If one gets in by another way, no group
  is answered until it is repaired (`nerva config unset channels.inbound_rules`); direct chats are.

### Who reads the answer: your private things stay out of groups (H278)

Whether a message is yours and who reads the answer are two questions, and every surface answers both
in one place (`agents/core/principal.py`). When you mention the bot in a group, Nerva still knows you
and obeys you, but everyone in the group reads what it says. So a mention there never brings out what
your direct chat with the bot would.

| Where you write | It knows you by | Who reads the answer |
|---|---|---|
| the HUD, `nerva chat`, an owner key of the API | the admin token or your session | you |
| the hub's microphone | nobody: it is treated as a guest | whoever is near it |
| a direct chat on Telegram, its topics included | your Telegram user id | you |
| a group, a forum topic of a group or a channel on Telegram | your Telegram user id | everyone there |
| a room in the HUD that another hub may keep a copy of: a member's, or the one the room came from | the admin token | you and whoever is at that hub |
| a chat whose kind the channel does not say | depends on the channel | taken as a group |

Where others read the answer:

* The model is given no recalled memory, no core memory, no notes an agent keeps about you, no
  calendar, mail or other live data, nothing of your message archive and no files of your project.
* It is offered only tools that show nothing of yours: web search, the time, a checklist, a picture and
  the like, still under the approval rules. A script (`execute_code`) runs there without your project
  files and your variables. Name a tool in `llm.guest_tools` to have it in groups; its
  guests may then use it too. `session_search` never works there.
* `/sessions`, `/jobs`, `/usage`, `/context`, `/project`, `/diff`, a quick command that runs a program and
  every other command that is not known to show nothing of yours answer "Ask me in a direct chat", and the
  refusal is in the audit log. `/status`, `/stop`, `/new`, `/title`, `/model` and the others about
  the hub or this conversation work as before; `/whoami@bot` lists them. To have one of the commands that are
  not only the owner's answered in groups, name it for `group` in `commands.user_allowed_commands`.
* A skill's own code runs only when you shared the skill with guests, whoever asks for it.
* The group keeps a conversation of its own, also with `memory.cross_channel_sessions` on.

What you write in a group yourself is read there, a skill you load by name (`/<skill>`) goes into that
answer, and the model still sees the names and one-line descriptions of your skills, as it does for a guest. `nerva inspect --as group-owner`, or **owner · group** in Settings → Inspector, shows
what such a turn is offered.

### `JARVIS_CHANNEL_OPEN`

**Default: OFF.** The acknowledgement that a chat bot with no allowlist and pairing switched off
may answer anyone. Prints a `[SECURITY]` line at boot. Applies to every listed inbound channel
at once — there is no per-channel form; set it only on a box that talks to nobody but you.

### `JARVIS_PROXY`

**Default: unset** (`agents/core/outbound.py`, H281). The declared way out: one `http://` or `https://`
proxy for every connection the hub opens to the internet, its programs and its browser included. Unset,
what this computer declares for every program applies (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, or the
system's settings on macOS and Windows); `direct` is no proxy at all. This computer and the home network
always go straight, and `JARVIS_NO_PROXY` (with `NO_PROXY`) adds to that. `JARVIS_PROXY_RESOLVES=1` is for
a computer that cannot look up names of the internet itself. The address can hold a user name and a
password; they are shown nowhere. The guide, with what each kind of connection does: [`PROXY.md`](PROXY.md).

### `JARVIS_CA_BUNDLE`

**Default: unset** (`agents/core/tls_trust.py`, re-exported by `agents/core/http_client.py`).
A PEM file of extra certificate authorities to trust for plugin **and model** egress, and for the
programs the hub starts. No client reads a proxy or a certificate file from the environment on its own
(`trust_env=False`), so without this each verifies against certifi, and on Windows also against what
Windows itself trusts, where a company puts the root of its proxy (H217). WSL and Linux do not read
that store: name the file here. Behind a
TLS-inspecting proxy or a private CA that meant every outbound call failed, the search backend
swallowed the error, and `web_search` answered `count: 0`: indistinguishable from "nothing
found". Point this at the inspecting proxy's root and it works and stays verified. Since H504
every model backend's client (`llm_async_client`: Anthropic, Gemini, OpenRouter, OpenAI
Responses, xAI, LM Studio, Ollama, the VLM) verifies against the same anchor, always as an
explicit SSLContext, so httpx never reads `SSL_CERT_FILE` on its own. `SSL_CERT_FILE` is
honoured as a second spelling. **It can only ADD.** There is no value of either variable that
turns certificate checking off, and none that removes an anchor the box already trusted.

**At start (H504) a broken value stops the hub.** The lifespan checks every CA variable that is
set — `JARVIS_CA_BUNDLE`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` (each must be
a file that loads and holds at least one certificate; a pinned self-signed server certificate
counts) and `SSL_CERT_DIR` (each entry a directory) — and certifi itself. A problem is printed
with the variable, its value, what is wrong, a command that repairs it for this shell (and the
`.env` file that set it, when one did), instead of an unnamed `FileNotFoundError` on the first
model call. On a home LAN you will never need any of this.

### `JARVIS_TLS_INSECURE_TARGETS`

**Default: unset** (`agents/core/tls_trust.py` `verify_for`). Comma-separated model provider
ids (`ollama`, `lm-studio`, `vlm`, …) or hosts (`gpu.lan`) whose clients are built **without**
certificate verification — for a LAN model server on a self-signed certificate you cannot
anchor. Matching is exact (case-insensitive, a trailing dot ignored): `lan` does not match
`gpu.lan`. It is the only way verification is ever off: a bad CA path never is. Every client
built that way logs a WARNING naming its URL, and the start logs the list once. **The hardened
profile (`JARVIS_HARDENED=1`) ignores the list** and logs an ERROR instead. Prefer
`JARVIS_CA_BUNDLE` with the server's certificate: that keeps the check on.

### `JARVIS_TRUSTED_PROXIES`

**Default: unset** (`agents/core/proxy_trust.py`). Comma-separated networks or addresses
(`127.0.0.1/32`, `10.0.0.5`, `fd00::/64`) of the reverse proxies whose forwarding headers may
be believed. An entry is the proxy's **own address**, never a range that also contains
clients — a client inside a listed range can name any client it likes; an entry wider than
/24 (v6: /64) is warned about at boot by position. The chain is walked right-to-left and an
all-trusted chain yields the hop the proxy saw, never a typed leftmost value. The same list
decides `X-Forwarded-Proto`: from a listed peer, one `http`/`https` value becomes the request
scheme (so the widget snippet and the MCP resource URL say `https://` behind a TLS proxy);
from anyone else it is ignored. Unset: forwarding headers are ignored — not even loopback's
are believed — a request that carries them fails the localhost gate closed, is
rate-limited by its socket address, and is **not** localhost-exempt from the throttle even
when that address is `127.0.0.1` (an unlisted same-box proxy is not a local client). `*`,
`/0` and more than 64 entries refuse boot naming the variable. Set in `.env` like
everything else: the lifespan re-checks the list once `.env` is loaded. Once it is loaded,
the set the box ended up trusting is logged once at INFO under `jarvis.proxy_trust`, e.g.
`JARVIS_TRUSTED_PROXIES: trusting 2 proxy network(s): 127.0.0.1/32, 10.0.0.5/32`, next to
the warnings that belong with it (a wide entry, the legacy flag) — formatted, redacted and
in the log file, never on bare stderr at import. The line uses the canonical form, so
`10.1.2.3/24` reads back as `10.1.2.0/24` and duplicates are folded. It is said again
whenever the value changes, and never when nothing is trusted. The old
`JARVIS_TRUSTED_PROXY=1` is deprecated and now means *loopback only* (a same-box Caddy) with
a one-time warning, and its INFO line names `127.0.0.0/8, ::1/128`; it never widens past
that.

**This is the only forwarding-header allowlist.** uvicorn has its own (`proxy_headers` +
`forwarded_allow_ips`, loopback by default) that would rewrite the client address and
scheme before this list is consulted. `serve.py` builds uvicorn with it switched off, and
`docker-compose.yml` runs `serve.py` too. `FORWARDED_ALLOW_IPS`,
`UVICORN_FORWARDED_ALLOW_IPS` and, on a `uvicorn` command line, `--forwarded-allow-ips` are
checked at boot: an entry that is `*`, a `/0`, not an address, or a peer outside this list
(and outside uvicorn's own loopback default) refuses boot naming the variable — list the
proxy here instead. A raw `python -m uvicorn agents.web:app` without `--no-proxy-headers`
still believes loopback's headers inside uvicorn, and the boot says so at INFO
(`uvicorn proxy headers (uvicorn CLI): … believed from 127.0.0.1/32, ::1/128 …`). A
launcher that embeds uvicorn some other way (`uvicorn.run(app, forwarded_allow_ips=…)`, a
gunicorn worker) passes its value out of the app's sight — use `serve.py`.

### `JARVIS_ALLOWED_HOSTS`

**Default: unset** (`agents/core/host_policy.py`). Names that may appear in the `Host`
header besides the ones always accepted (loopback names, IP literals, the bind and server
address): `nerva.<tailnet>.ts.net`, the Caddy site name. Any other name is `400 host not
allowed` — that is the DNS-rebinding defence. `*` and leading-dot wildcards refuse boot.
`/healthz` and `/readyz` still answer an unlisted name, with the bare verdict only
(`{"status":"ok"}`, `{"ready":true}` or `{"ready":false}`), and a profile run ID sent under
it never matches; `/metrics` is refused unless `JARVIS_METRICS_ALLOW_ANY_HOST=1`. The HTTP
middleware does not cover a WebSocket upgrade, so each upgrade route (`/api/kanban/events`,
`/api/hermes/ws`) calls `connection_host_accepted` itself before it accepts the socket; a new
one must do the same, and `tests/test_h510_rebound_host_probes_and_upgrades.py` fails until
it is added there. `docs/PHONE_ACCESS.md` says the same in plain words.

## Wave 2026-09-10 — the model may write a script (K1)

One switch, and the only one on this page that is a **runtime setting** rather than an
environment variable: it lives in the settings store next to the rest of the `llm.*`
family, and it is read at composition time, so switching it on needs a restart the way
`JARVIS_FILE_TOOLS` does.

### `llm.execute_code`

**Default: OFF** (`agents/core/code_tools.py`).

**OFF:** `register_code_tools` is a no-op — **`execute_code` does not exist on the
ToolRPC allowlist at all**, so no profile can offer it and no turn can name it. Off has
to mean absent rather than present-and-refusing: a tool the model can see but never use
costs context on every turn and teaches it to keep trying. Switching it on is read at
composition (restart to apply). Switched off on a running hub, it is no longer offered from
the next message, a new call is refused, and a script that is running gets
`permission_revoked` for every further tool call (H672).

**ON:** the model may submit one Python script that runs in the sandbox, where
`jarvis_tool_call(name, args)` reaches tools over the existing file-RPC bridge. The
point is arithmetic, not authority: a script can make many calls and return one answer,
so a large intermediate result is filtered inside the container instead of being paid
for in context.

**What it does not widen.** The script's reach is bound by K0
(`agents/core/sandbox_invocation.py`) from the turn's own principal and origin, so it is
exactly the set that turn was offered — a guest's script gets a guest's tools. It cannot
call `execute_code` (one turn, one container). A **gated** tool called from inside still
only enqueues an ask-tier task and returns `approval_required`. The container is the
sandbox's own: `--network none`, read-only, memory/pids/wall bounded, and every response
is secret-scrubbed on the way back.

**The owner's yes.** The Action Kernel answers the owner's code with "ask the owner", so the
call files a card (`toolrpc.execute_code_run`) with the whole code, the place, the image and
what of this computer the code is given. In a kept session (`llm.execute_code_sessions` with
an image) one yes starts the session and covers later code of that conversation until it
ends; without sessions each script is a card of its own. The code runs when the card is
accepted, as the conversation that asked, and one card at a time waits for a conversation.
A card that the hub asked before it was restarted runs nothing and says so.

**On another machine.** `llm.execute_code_target` names an SSH machine from the execution
targets (`JARVIS_TERMINAL_SSH_HOSTS`, with `JARVIS_TERMINAL_TARGETS`,
`JARVIS_TERMINAL_SSH_HOST` and `JARVIS_ACTION_KERNEL` on). Code then runs only there, in a
kept session in Docker with the limits of this section, and never here instead. It is read at
each call. That machine needs Docker, the image of `llm.execute_code_image` pulled beforehand
(Nerva pulls nothing there), and an account that may use Docker. An account in the `docker`
group can do anything on its machine, so prefer rootless Docker or a machine kept for this.
What goes there is the code and what the tools it calls answer; no project folder, no
variable and no key does (a bound key is replaced by a token, and `not_sent` in the result
names the rest). A session there ends after `llm.execute_code_idle_ttl`, after 12 hours, on
reset and with the hub; when the hub falls silent or the line is lost, its container ends by
itself within two minutes. While that machine does not answer, Nerva says that it does not
know whether the session ended, and starts none beside it.

**When it refuses:** `sandbox_not_isolated` when the host has no Docker/WASM backend —
model-written code never falls back to the host interpreter, even where
`allow_subprocess` would let a developer's own script run; `sandbox_unavailable` with no
sandbox composed; `authority_unavailable` if the binding fails; `code_execution_disabled`
if the setting is switched off after boot (it is re-read on every call).

**Cost:** the model can run arbitrary code inside the container, and a script's inner
calls are not visible to the tool loop's per-tool caps or its repeated-call detector —
they are bounded instead by `security.sandbox_max_tool_calls` (default 50) and the
sandbox's wall clock. Output is capped per stream at the smaller of 50 KB and the
sandbox's own `max_output_bytes`; the overflow is dropped with a notice saying how much,
not spilled to a file.

**Revert:** set it back to `false` and restart; the tool disappears from the allowlist.
A call already in flight is refused on its next tool call.

### `llm.delegate_task` (+ `autonomy.subagent_timeout_seconds`, the spawn pause)

**Default: OFF** (`agents/core/delegate_tool.py`). Switching it on is read at composition
(restart to apply); switching it off applies at once.

**OFF:** `register_delegate_tool` is a no-op — `delegate_task` is not on the ToolRPC
allowlist, so no profile can offer it. Turned off on a running hub, it is no longer
offered from the next turn, and a call that still reaches it is refused
(`delegate_task_disabled`). A sub-agent that is running gets no further tool call through
(H672). The owner's `/api/subagents` routes work as before.

**ON:** in the owner's own operator turn (the web HUD, the local voice loop) the model
may hand up to 16 self-contained tasks to isolated sub-agents and wait for their
answers. The tool calls the same `SubAgentManager` the routes call; it is no second way
to start a child. Ungated, like `execute_code`: starting a child changes nothing by
itself, and every tool a child calls is mediated as the parent's would be.

**What a child is.** The same agent as its parent (the model cannot pick another), in a
session of its own, given a focused brief (the goal, the context the parent wrote, the
output contract) and none of the parent's history. Its tools are the tools the parent
turn was offered, minus `delegate_task`, `memory`, `skill_propose`, `clarify`, `speak`,
`cronjob` and the board tools; the bound is enforced where tools are offered and again
in `ToolRPCServer.handle`, and it ends with the child. It runs under the parent's
principal, approval mode and action origin, so a parent turn that read untrusted
content hands that taint to its child, and a gated call a child makes queues for the
owner's approval; its card's title starts `[asked by sub-agent <id> of <agent>: <goal>]`
(the HUD inbox and `nerva approvals list` show it; `/autonomy/approvals` and
`/autonomy/tasks` also carry `delegated_by`). The request itself — kind, payload, risk
— is the same one the parent would make, and is gated the same way. A child's loop
exit, refusals and trajectory are its own and do not land in the delegating request's
collectors. What a child answers comes back as a tool result declared untrusted:
the loop fences it as data and marks the parent turn. With `output_schema` the answer
must be JSON that validates (type, required, enum, properties, items), checked by the
parent. An answer over 200,000 characters, or JSON nesting deeper than 32 levels, fails
the check; a valid parsed answer over 24,000 characters is reported as
`structured_omitted` (the text, cut at 24,000 characters, stays). A schema the check
cannot apply is refused before any child starts, on the routes too
(`invalid_output_schema`); any failure while recording a child's outcome fails that
child (`answer_unchecked`, a fixed message) and gives its slot back.

**Who is refused.** A guest, an inbound channel turn (the owner's too), a job or
heartbeat, a script run by `execute_code`, a direct `/api/toolrpc/call`, and a sub-agent
itself: `delegate_task` is an owner-operator tool, whatever `llm.guest_tools`,
`llm.inbound_actuation` or `llm.internal_actuation` say. It is also refused while the
agent's approval mode is `off`. **With the Action Kernel on (`JARVIS_ACTION_KERNEL`),
delegation is off:** the kernel classifies the spawn as a `tool.rpc` effect at the
irreversible tier and asks the owner, and a delegation has no approval card to wait on,
so the call is refused with `kernel_requires_approval` (a kernel DENY is
`kernel_denied`). Code of `execute_code` files a card for the same answer; the kernel's
classification is not loosened for either.

**Limits the model cannot raise.** `autonomy.max_subagents` (how many run at once; a call
with more tasks than free slots is refused whole), `autonomy.max_subagent_depth` (a child
cannot delegate at all), `llm.tool_loop_subagent_spawn_cap` (children per turn),
`autonomy.max_subagent_spawns_per_boot`, the same number again as a ceiling on
`delegate_task` CALLS per turn (refused ones count), and
**`autonomy.subagent_timeout_seconds`**
(default 300, whole seconds 5..3600, no "off"; an unreadable value is 300): a child past
it is cancelled, its spawn is recorded `failed` with `error: timeout`, and its slot is
released when its task has ended. A child somebody waits for never has longer than the
turn that waits has left (H416), so that turn can still say what came of it; the reason
names the limit that ended the child, and how long it had been silent (H286). A sync tool handler a child had already started runs
to its end (ToolRPC cannot interrupt a thread); the cancelled child can call nothing
further, and its slot stays taken (the record shows `threads_running`) until that thread
returns, so the threads running for children never exceed the cap. A call may name lower
`limits` for each child (seconds, model turns, dollars; H608,
[DELEGATION_PATTERNS.md](DELEGATION_PATTERNS.md)), never higher ones. A child inherits the
delegating request's usage collector (`turn_usage`, not detached). Each of its requests to a cloud model
counts toward `llm.turn_cost_cap_usd` (H286, default 0 = no limit for one answer; `llm/turn_cost.py`)
and toward `llm.daily_cost_cap_usd` before it is sent (H370, `llm/cloud_ledger.py`). The delegating turn is still bounded by its own agent timeout
(`agents.agent_timeout_seconds`, 120 s by default; `agents.reasoning_timeout_seconds` on
the deep route): children that need longer
than that are stopped before it ends.

**The batch quality gate.** A `delegate_task` call is refused whole, before any child
starts, when a goal is a placeholder (`todo`, `task 3`), carries an unexpanded template
marker (a multi-word name in `<...>` or `{...}`), or, with two or more tasks, is under
ten characters. The owner's own batch (`POST /api/subagents/batch`) is not judged.

**Stopping new sub-agents.** `POST /api/subagents/pause` (admin; optional `reason`) and
`POST /api/subagents/resume` pause and resume NEW spawns for the routes and the tool
alike; `GET /api/subagents` reports it under `gate`. The pause is a file in the data
root (`subagents/SPAWN_PAUSED`), so it holds across a restart; a forget keeps it and a
backup does not carry it (a restore neither lifts nor reinstates a pause). The emergency stop
(`/api/ops/estop/engage`) and a halted kill switch stop new spawns the same way, the
owner's own route spawns included, and a pause or stop state that cannot be read counts
as stopped. Refusals: `spawn_paused`, `estop_engaged`, `kill_switch_halted`,
`halt_state_unknown` (HTTP 409 on the routes). None of them touches a sub-agent that is
already running: stop one with `POST /api/subagents/{id}/stop`.

**After a stop of the hub (H400, H401).** What a child may do is recorded when it starts. One that was at work when the
hub died is reported once and not run again by itself; the owner continues it once (`POST /api/subagents/{id}/resume`,
`/delegations resume <id>`, **resume once** in the panel) with what it had, never more; also one that was stopped at
its time limit or in a stall (H608). Finished background results are
written into the conversation that started them; see [DELEGATION_PATTERNS.md](DELEGATION_PATTERNS.md).

**Rollback:** set `llm.delegate_task` off (it applies at once); the routes, the pause and the
timeout stay.

### `sessions.max_concurrent_sessions`, `sessions.stale_turn_seconds` — H061

**`sessions.max_concurrent_sessions`** (default 12, a whole number 1..256, read each time a
turn starts). How many conversation turns the hub works on at the same time, whatever they
came in through: chat, a channel, the API, a webhook, a room, MCP `ask_*`, a workflow step,
the builder, arena, notes, eval and widget routes, a Kanban worker. A turn that starts
further turns (a crew, a delegated step) shares its own place with them. One conversation
still runs one chat turn at a time. A message past the bound waits in order for a place, for
up to three minutes, then is answered that the hub is busy and can be sent again; it never
ran. The OpenAI-compatible API answers `429 hub_busy` and an MCP call a tool error. A webhook
that found no place for any turn, of an agent or of a workflow, answers `503` with
`Retry-After` and its idempotency key stays usable. A workflow or crew whose step finds no
place stops there and is reported as failed. When earlier steps of a webhook's workflow had
already run, the answer is `200` with `"ok": false`, the hook's last delivery names the step
that found no place, and a retry with the same key does not run it again, because that would
repeat those steps. Background work that only runs when a conversation is idle does not wait.
A stored value that is not in range is read as the default, never as unlimited. `nerva
status` shows the places in use.

Outside this number, on purpose: commands answered without a model (`/status`, `/stop`,
`/pause`, `/queue`, `/approvals`, `/steer`, `/goal stop` and the others in `CONTROL_COMMANDS`,
`agents/core/commands.py`), so a full hub can still be inspected and stopped; and `/btw` side
questions, of which two run at the same time beside the cap. A command is still answered after
the message its own chat is working on, except `/stop`, `/cancel`, `/pause`, `/resume`, `/queue`, `/approve`,
`/deny`, `/btw`, `/delete`, `/steer` and `/agents`, which are answered beside it. Sub-agents, autonomy jobs and Nerva Workspace are not
conversation turns and keep their own limits.

**`sessions.stale_turn_seconds`** (default 1800; 0 = off, else 60..86400). A turn that showed
no progress for this long (no model text, no tool event, no wait for your answer) is ended:
its sender is told, its place and its conversation are free again, and whatever it left
running can no longer write to that conversation or call a tool. A step that had already
started may still finish. A webhook whose agent turn was ended this way answers `ok: false`, and a
retry with the same key does not run it a second time. The bound is never shorter than the longest model call the agent
timeouts allow, plus a minute.

Not settings: every minute the hub also looks at memory. Above 85% (of the machine, or of the
container's own limit) conversations unused for five minutes leave memory, above 95% every
idle one does, and past 128 loaded ones the longest unused leave in any case. A conversation
leaves only when its saved copy reads back identical, and it is read back on its next use.
One with images, an imported or a rewound history, or a turn running, stays.

**Rollback:** set the first to 256 and the second to 0.

### `autonomy.subagent_worktrees`, `autonomy.subagent_stall_seconds`, `autonomy.subagent_stall_action`, `autonomy.subagent_max_cost_usd`, `autonomy.worktree_auto_reclaim` (+ `autonomy.worktree_reclaim_max_age_hours`) — G18

**`autonomy.subagent_worktrees`** (default **off**, read at each spawn). On: a delegated child
spawned while `llm.project_dir` is a git repository inside the file roots works in
`<repo>/.worktrees/<spawn>` on `sub/<spawn>`, branched from HEAD, and its file tools resolve
only inside that tree. Creating it is refused (and the spawn fails `worktree_unavailable`,
the child never runs unisolated) under the emergency stop, in plan mode, for a repository
whose git config could make git run a program, and — Action Kernel on — without a
`file.write` grant. The kernel decides it as a reversible write, because it adds a folder and a branch
and changes nothing that exists: it grants it in the approval mode `auto`, and refuses it in `ask` and
`off` and for a turn that read outside text. An unchanged tree is removed when the child ends; one with a changed or a
new file, or that an edit or command still waiting for the owner's answer is for, is kept, and
its branch and changed files are returned to the parent. Off: children share the project folder as before. The
read-only `/review` reviewer never gets a tree.

**Its terminal commands** (`terminal_run`) are tied to that tree as well (H402). The target is this computer and the
folder is the tree or one inside it; another target (`child_tree_target`), another folder
(`cwd_outside_child_tree`) and a background program (`background_unsupported`) are refused before a card exists. The card names
the tree and its branch. Once approved, the command runs under bubblewrap: it can write in the tree and in a private `/tmp`, sees the
system's programs, the folders of `PATH`, the folder of the program it names and the repository's `.git` read-only, and nothing else of this computer. It has no network, so it
cannot install packages, and it cannot commit, because the repository's history belongs to every checkout; `git status` and
`git diff` work. A tree that was removed, made again or moved to another branch since the card runs nothing
(`child_tree_changed`). Without a working `bwrap` (macOS, Windows, a Linux without user namespaces) such a sub-agent has no
terminal (`child_containment_unavailable`), and `JARVIS_LSP_REQUIRE_SANDBOX=0` does not change that. No standing yes to
commands (a rule of H482, a reusable consent) covers them; the guardian of `JARVIS_SMART_APPROVALS` can still decide them.
Commands run only with the Action Kernel on, where `delegate_task` is refused: there, a sub-agent that
asks for one is started from the Sub-agents panel or the API, with `llm.internal_actuation` on.

**`autonomy.subagent_stall_seconds`** (default 120, whole seconds 10..3600). A running
sub-agent with no activity (no tool event, no steer) this long is marked `stalled` on its
record, its durable row and its transcript. A model round and streamed text count as activity too.

**`autonomy.subagent_stall_action`** (default `warn`, read while a sub-agent runs; H608). `warn`: the
mark is all, and the time limit stops it. `stop`: after another such period the sub-agent is stopped, as `failed`
with `error: stalled`, and its place is free. It can go on once when the owner asks. A local model
that answers in one piece shows no activity while it computes, so set the seconds above its slowest
answer before you choose `stop`. An unreadable value is `warn`.

**`autonomy.subagent_max_cost_usd`** (default 0: no limit of its own, else up to 1000; read at each
spawn; H608). The most one sub-agent may spend on cloud models, the runs that continue it included. It is
held before each request is sent; a model without a known price is then refused, and a local one is
free. A spawn can name a lower one. A value that cannot be read allows no paid request.

**`autonomy.worktree_auto_reclaim`** (default **off**; forced off in safe mode). On: at most
once an hour the autonomy tick reclaims the project's worktrees older than
**`autonomy.worktree_reclaim_max_age_hours`** (default 72, 1..8760) that are clean, pushed,
unlocked, not on a protected branch and not in use. It takes less than `/worktree prune
--apply`: it keeps a tree with untracked files (`untracked_files`), one the owner made by hand
(`owner_tree`: outside `.worktrees`, or on a branch name Nerva does not generate), one whose
conversation was deleted (`abandoned`) and one whose folder is missing. It is skipped while the approval mode is `off`, under the emergency stop, and —
Action Kernel on — without a `file.write` grant.

**`/worktree prune`** (H053). Without `--apply` it is a preview and changes nothing on disk:
each tree's line gives its verdict and the reason, whether its branch is merged, and a removable
tree with untracked files says how many would be archived first. With `--apply` it removes only
trees whose work is kept elsewhere: a remote-tracking branch holds the commits, or `main`,
`master` or `trunk` here (or the remote's default branch) does. A branch merged as one commit
counts too (`squash_merged`): one commit of the trunk left every file the branch changed as the
branch has it. Its commits are then not in the trunk, so the tree goes and the branch stays.
What git cannot compare is not called merged. `--branches` also lists the branches Nerva made
that no tree uses, and with `--apply` deletes the merged ones. Untracked files are copied into
`<data>/worktrees/archive` before anything is removed, and an archive never replaces an
earlier one. A tree whose untracked files cannot be archived is kept, and the preview already
says so on its line: an untracked folder holds its own git repository (`nested_repository`),
or there are more than 5,000 untracked files (`scratch_too_many_files`) or more than 64 MiB
of them (`scratch_too_large`). A tree is also kept when it holds files `git status` does not
mention and git would delete (`files_hidden_from_git`): a tracked file marked
`--assume-unchanged` or `--skip-worktree`, or files in a submodule's folder. A tree that is not
merged but whose commits are on the remote goes without its branch. `--apply` also keeps a
tree, with the reason on its line, when an untracked file changes after it was archived (`scratch_kept`: the changed file stays in
the tree, the earlier copy stays in the archive), or when the tree gained an edit, a commit,
or a new untracked or git-ignored file after it was checked (`changed_since_classified`).

**`/worktree remove NAME`** (H474) does this for one tree and says in words why it is kept. `prune` keeps a
tree with git-ignored files (`ignored_files`). With `--archive-ignored` the owner is shown them, and the
line with `--confirm CODE` archives exactly those, within the same limits, and removes the tree. Folders
that a program fills again (the list below) go without a copy. A file that changed since the list was shown keeps the tree.

The board's own cleanup of a finished Kanban card's tree archives nothing, so a changed,
untracked, git-ignored or unmentioned file keeps the tree. Ignored caches that a program makes
again (`__pycache__`, `node_modules`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`) do not.

Each line also says who holds the tree (D23). `held by conversation <id>` is a chat that moved
into it with `/worktree new`; an archived chat still holds its tree. When that chat was deleted
for good the line says `abandoned`: the tree is no longer in use, and `--apply` removes it only
when it is clean and pushed. A chat that still exists, a running sub-agent, a waiting edit or
command (`waiting_for_approval`), an editor's folder, the project folder itself
(`project_folder`) and the checkout the hub runs from (`hub_checkout`) keep a tree under
`--apply` too, and so does a list of holders or a queue that cannot be read
(`holders_unreadable`).

**Rollback:** turn the switches off; kept trees stay where they are (`/worktree list`), and
archives stay under `<data>/worktrees/archive`.

### `security.credential_bindings`, `security.refuse_raw_child_keys`, `security.raw_key_servers` — H035 / H493

**Defaults: empty · on · empty.** Runtime settings, read at each run, each request and each start of
a local MCP server.

`credential_bindings` names the services a sandboxed script or a local MCP server may use with a
key it does not hold: `NAME https://host [header=…] [methods=GET+POST] [base_env=…]`, one entry
per key. The child gets a random token for one run (a script or a session cell) or for one process
(an MCP server); the hub checks each request, adds the key and sends it to the bound address
only. Every attempt crosses the Action Kernel (`plugin.egress`) and is in the network monitor under
`credential-boundary`. An entry that cannot be read binds nothing at all, and the monitor says why.
Adding an entry lets those requests leave the machine; empty, none do. A listed method runs without
asking you each time; `DELETE` cannot be listed. Tokens for scripts need the Docker backend: on WASM
a script runs without them and its result names the keys as withheld. An entry without `base_env=`
is for scripts only and does nothing for an MCP server.

`refuse_raw_child_keys` on: a local MCP server that would receive a real key, in its environment or
on its command line, is not started (`raw_credential_refused`); the network monitor, the MCP panel
and `/egress` say which and why. What is recognised as a key is in `docs/MCP_CATALOG.md`.
**This stops local servers that worked before with a key in their environment or command**, until you
bind the key (a key in the command has to move to a variable first), or name the server in `raw_key_servers` (it then gets its keys as configured, and is listed as
holding them). An editor's server is named `acp:NAME`. Off: every server starts and those holding a
key are listed. A change applies at the server's next start.

**Rollback:** turn `refuse_raw_child_keys` off and connect the servers again. For a binding, remove
the entry; its tokens stop working at once, and a script finds the name withheld. A key is never put
back into a script's environment.

### `security.child_network_hosts`, `security.child_network_open` — H645

**Defaults: empty · empty.** Runtime settings.

While `security.website_blocklist` or `JARVIS_WEB_BLOCKED_DOMAINS` refuses a website, or
`child_network_hosts` lists a host, these programs of the hub are held to it as well: commands and
scripts on this machine, owner hooks, local MCP servers, agent code outside a container, language
servers, Oracle's pulled tests, the Second Brain's memory script and the Drive import. Their only
way out is a gate of the hub that checks each connection. `child_network_hosts` names the only hosts
these programs may reach; the hub's own requests do not read it.

**Refused websites are the weaker of the two.** While you refuse a website by name, a held program
cannot ask for an internet address by number or reach an address that name has now. It can still
reach the website at an address the gate does not know to be its own, or through a service that
passes data on. To keep data in, list the only hosts in `child_network_hosts`.

**A program that cannot be held is not started** (`child_network_not_held`): on macOS, on Windows,
where Linux does not allow unprivileged user namespaces, for commands over SSH, and the Hermes worker
everywhere. If you already
refuse websites, this stops programs that ran before, until you name them in `child_network_open`
(`terminal:local-host`, `terminal:NAME`, `mcp:NAME`, `hooks`, `code`, `lsp`, `oracle`, `second-brain`,
`drive-sync`, `hermes`). A named program starts with
the machine's own network and neither list applies to it. How it works, what a held program cannot
do and what is not covered: `docs/EGRESS_INVARIANTS.md`.

**Rollback:** empty the lists, or name the programs. A program that is already held stays behind the
gate until it ends.

### `llm.execute_code_sessions` (+ `llm.execute_code_image`, `llm.execute_code_max_kernels`, `llm.execute_code_idle_ttl`)

**Execution context (H595):** `llm.execute_code_mode` accepts `project`
(default) or `strict`. `llm.execute_code_project_root` optionally names an owner
project staged as a bounded read-only snapshot; actual writes use approved file tools.
`llm.execute_code_env_passthrough` optionally lists exact third-party environment
names. Successful owner-vouched main skill views can declare the same names for
their exact actor/principal/session. Managed provider credentials and loader/control
variables remain blocked. Neither list takes a name that decides what programs load, launch or
trust (`EDITOR`, `HTTPS_PROXY`, `CC`, `KUBECONFIG`; H270): writing one to the setting is refused,
naming it, and one an older version stored is no longer handed over and is named in the log. Context changes discard the old interpreter, with current
policy rechecked before startup values are sent and after waiting for a cell lock.
One-shot Docker execution and safe resident-startup fallback preserve the same
context, with a private read-only project mount and startup stdin. Contextual WASM
and production host fallback refuse with `context_backend_unsupported`.
Since H035 a variable that holds a credential is withheld from the interpreter even when it is
declared; `security.credential_bindings` gives the script a token for it instead.
See `docs/hermes/code-execution-guide.md` for snapshot bounds and backend-local Python.
An admitted new message in the same conversation interrupts active code; the tool
returns an explicit interrupted result after backend cleanup. Pending replies and
background jobs retain their existing routing. Resident state is lost on interruption.

**Defaults: ON when code execution is enabled · unset · `4` · `900`s.** Runtime settings,
read at composition. `llm.execute_code` itself remains OFF by default. With code
enabled and a pinned isolated image configured, no second opt-in is needed.
An explicitly stored `llm.execute_code_sessions=false` remains an owner opt-out.

**OFF:** every `execute_code` call is the K1 one-shot — a container per call, nothing
kept. The tool's schema has no `reset` and its description promises no persistence, so
the model is never told about a kernel that is not there.

**ON:** the model gets a **resident interpreter per authorized session**. Variables,
imports and loaded data survive between calls, which is the difference between an
analysis that finishes and one that spends its context re-loading the same dataframe.
It needs `llm.execute_code_image` **pinned by digest** (`repo@sha256:…`); an unpinned
or missing image leaves sessions off with a warning, because a kernel that lives for an
hour deserves the pin the acquisition profile already demands.

**What keeps a long-lived interpreter from being a bypass.** An interpreter authorized
once and then fed arbitrary later code is a kernel bypass with extra steps: cell 1 is
reviewed, cell 400 is not. So *state* persists and *permission* does not.

| every cell | what happens |
|---|---|
| binds fresh | a new K0 `SandboxInvocation` from the live principal — a variable created while a tool was offered is still just a variable once it is not |
| crosses the kernel | the cell is a `tool.rpc` action and needs an explicit GRANT, rechecked after its interpreter lock. DENY, QUEUE and missing/malformed decisions refuse it **before** a byte reaches the interpreter; a refused reset preserves its variables. No new action kind |
| gets its own mailbox | tool calls go to a directory created for that cell and removed after, serviced under that cell's authority; a `jarvis_tool_call` captured ten cells ago writes where nobody is reading |
| checks the stop | ESTOP is read before every cell, and an engaged stop **tears every kernel down** rather than leaving processes alive to resume |

**Which kernel you get** is keyed to agent × principal × session × data scope, all read
off the invocation the host resolved. There is no model-supplied kernel id, so two
sessions cannot share one even by asking for the same name.

**Losing state is always named.** `reset`, idle expiry, eviction (past
`llm.execute_code_max_kernels`), a crash, a cell timeout and ESTOP each produce a
`continuity` reason on the next cell with `state_lost: true`. A fresh kernel reads
`new`; a continuing one reads `continued`. Nothing silently hands a caller a new
interpreter while they think they still hold their data.

**Cost:** a long-lived process per active session (memory, pids and wall bounded by the
container), and a cell can leave a thread running between cells — it keeps the CPU it
was given and gets `tool_calls_unavailable` if it tries to call a tool with no cell in
flight. Cells in one session serialize; a full pool with every kernel busy refuses the
newcomer rather than killing a running cell.

**Revert:** set it back to `false` and restart. The next call is a one-shot again, and
says nothing about continuity — the fallback is named in the result shape, not silent.

## H055/H564/H597 — language servers (code diagnostics after an edit)

Code: `agents/core/codeintel/lsp/`. After `file_write` or `file_patch` changes a file a language
server serves, the running server's diagnostics are taken before and after the change and only the
ones the edit introduced are added to the tool result as `lsp_diagnostics` (bounded to 20,
each with its `location` as `path:line:column-column` from the workspace root and whether it is on
an edited line, injection-scanned; a result carrying any is `tainted`, so the loop fences it as
data). `other_files` has what the edit broke in files edited earlier, and `earlier: true` marks what
appeared since the last report for another reason: a rollback, your own change, a check that timed
out. Up to 20 files are held open in the server; one that differs from the disk is closed before the
next check, and rollbacks and deletes are announced to it. What another program changes in a file that
is not open is not: pyright then goes on with what it read before, until `nerva lsp stop`. An edit
that ran after its turn had ended
(you approved it later) puts its first five mistakes in the next turn's observation of that request,
and an editor connected over ACP gets every place as a location it can open. A server that stops
reading is ended after one timeout. No server for the file type, or `JARVIS_LSP=0`: the result is
exactly as before. A server starts only in a **git workspace the owner trusted** for
language servers (`nerva lsp trust <root>`, `POST /api/codeintel/lsp/trust`, admin; the
record is `<data root>/codeintel/lsp-trust.json`), and only once the write passed its
contract and kernel checks. Servers run in the sandbox of the system: `bwrap` on Linux,
a `sandbox-exec` profile on macOS, an AppContainer in a job on Windows (`isolation` in `nerva lsp
status`: `bwrap`, `seatbelt`, `appcontainer`). Each lets a server read the system's folders, its own
runtime and the workspace, and write a private state dir; there is no network, and the owner's home
and the data root stay closed. The macOS and Windows sandboxes have
not run on such a computer yet, and the memory limit is not proved on macOS. Each sandbox is tried before
it counts; without a working one no server starts unless the owner sets `JARVIS_LSP_REQUIRE_SANDBOX=0`.
On Windows, trusting a workspace writes a read permission for its container on that folder, which
`nerva lsp untrust` takes off again, and only servers that Nerva installed from npm can start; the
hub starts `node` on their script itself, and a `node.exe` outside `Program Files` is copied beside
them. `.github/workflows/h055-lsp-native.yml` installs the real pyright on each of the three systems
and tries to get out of each sandbox. Each server uses its own
bundled runtime (typescript's own tsserver, a pinned system Python for pyright/pylsp,
rust-analyzer without build scripts or proc-macros); what a trusted workspace can still
influence is listed in `agents/core/codeintel/lsp/profiles.py`. Installing a server is an
`lsp.install` approval card (pinned package, one registry, the hub's proxy and CA bundle);
nothing is fetched before a person accepts it; `nerva lsp clear <server>` forgets a failed
install. The servers from npm need no npm: the hub downloads each archive that
`codeintel/lsp/npm_locks.py` names, all packages below the server included, and unpacks only what has
exactly the SHA-512 written there; no installer and no script of a package runs, so this works without
a sandbox and on all three systems. `pylsp` (pip) and `gopls` (go) are installed by their own program in
the sandbox, on Linux and macOS; pip pins only the top package.
`nerva lsp definition FILE LINE COLUMN` (`POST /api/codeintel/lsp/definition`, admin, and the Code
Intel page) asks the file's server where a name is defined; places outside the workspace are counted
and not named.

- **`JARVIS_LSP`** — default **on** (`codeintel/lsp/manager.py` `FLAG`), but no server
  starts in a workspace the owner has not trusted. `0` turns the diagnostics and the start
  route off; status and install requests still answer.
- **`JARVIS_LSP_DISABLED`** — empty. Comma-separated server ids (`gopls,clangd`) never started.
  An id Nerva does not know refuses the start and lists the ids (H274).
- **`JARVIS_LSP_TOOLS_DIR`** — default `<data root>/tools/lsp`: where approved installs land
  (`node/<package>/`, `venv/<id>/`, `go/bin`; `npm/` from before) and each server's private state directory.
- **`JARVIS_LSP_IDLE_SECONDS`** — default **600** (minimum 30): a server unused this long is killed.
- **`JARVIS_LSP_TIMEOUT_SECONDS`** — default **10** (cap 120): the wait for one diagnostics
  answer; initialisation may take three times this.
- **`JARVIS_LSP_MEMORY_MB`** — default **2048** (minimum 256): the data-segment limit of a server process.
- **`JARVIS_LSP_REQUIRE_SANDBOX`** — default **on**: no server (and no install by pip or go) runs
  without the system's sandbox (`sandbox_unavailable`, shown in the status). `0` is the owner's explicit
  opt-out: servers then run with resource limits and a scrubbed environment only.

How long the diagnostics take: `python scripts/bench_lsp_diagnostics.py` times a cold start, the first
and the repeated writes of fixed Python and TypeScript files, and the same writes with no server, using only
servers that are already on the machine. A recorded run is in
[benchmarks/2026-12-24-lsp-diagnostics.md](benchmarks/2026-12-24-lsp-diagnostics.md). The pinned
`python-lsp-server` comes without a checker (pyflakes is a separate package), so on its own it reports
no unknown names; pyright, the first choice for Python, does.

## H010 — in-place restore and the hub's self-restart

An approved `backup.restore` is staged; the hub then restarts itself and `serve.py` applies
the stage at boot, before any store opens. How the hub restarts depends on where it runs:

| Where | How it restarts | Approval answers |
|---|---|---|
| POSIX `python serve.py` (systemd, docker compose, a terminal) | same-pid `os.execv` | `restart: "requested"` |
| Windows service from `deploy/windows/install-service.ps1` (`NERVA_SERVICE_WRAPPER=nssm`) | exits `75`; NSSM `AppExit Default Restart` relaunches it (`AppExit 0 Exit` keeps a clean stop stopped) | `restart: "requested"` |
| the Windows task from `nerva service install` (`NERVA_SERVICE_WRAPPER=task-scheduler`) | exits `75`; its keeper (`scripts/service_keeper.py`) starts it again at once (`0` and `78` end it) | `restart: "requested"` |
| Windows, interactive session (packaged `nerva.exe`, `python serve.py` in a terminal) | spawns a successor in a new console and exits; the successor waits for the old pid (`JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS`, default 60) | `restart: "requested"` |
| Windows service without the NSSM marker (installed before it existed, or another wrapper), raw `uvicorn agents.web:app` | none | `restart: "manual"` |

### `NERVA_SERVICE_WRAPPER` · `JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS`

`NERVA_SERVICE_WRAPPER` says which manager started the hub: `nssm`, set by `install-service.ps1`,
`task-scheduler`, set by the task of `nerva service install`, or `launchd`, set by its launch agent.
It is not yours to set. With `nssm` or `task-scheduler` the hub leaves its restart to that manager. With
`restart: "manual"` nothing restarts the hub: `nerva backup list` and `GET /api/admin/backup`
(`pending_restore.restart` / `action_needed`) say "restart the hub/service to apply it before
<expires_at>", the jarvis-runtime coordinator stays paused for
`JARVIS_RUNTIME_RESTORE_GRACE_SECONDS` (default 600) and then resumes, and the stage is
discarded at `expires_at` (`JARVIS_RESTORE_STAGE_TTL_HOURS`, default 24) unless the hub was
restarted with `python serve.py` (or the service / `nerva.exe`) before then.

### `JARVIS_RUNTIME_COORDINATOR` (H573)

Default on. `0` switches the headless coordinator (`scripts/coordinator.py`) off: it exits
at once with status `125`, and `scripts/runtime_supervisor.py` records one `disabled` event
in the run-log instead of respawning it. In a container the supervisor then holds (stays up,
doing nothing, until it is stopped), so the compose restart policy has nothing to restart;
the systemd unit passes `--exit-when-disabled`, so the supervisor exits `125`, which the unit
treats as a clean stop (`SuccessExitStatus=125`) and never restarts. This is Hermes' s6
"exit 125 so a disabled service reads as down rather than crash-looping". The run-log
summary then reports `disabled: true` and `stale: true`. To turn it back on, set
`JARVIS_RUNTIME_COORDINATOR=1` (or remove it) and restart the service or container
(`systemctl restart jarvis-runtime`, `docker compose restart runtime-coordinator`).

The container user ids are not `JARVIS_` settings: `deploy/docker/entrypoint.sh` reads
`NERVA_UID` / `NERVA_GID`, or `PUID` / `PGID` (default 1000), remaps the image's `nerva`
user to them, hands it the data root (`NERVA_HOME` or `JARVIS_HOME`) and `/app/logs`, and
drops root with `setpriv` (uid, gid, groups, inheritable and bounding capabilities, no new
privileges) before the hub starts, then refuses to start if the process is still root.
Ids must be whole numbers from 1 to 2147483647 (0 and `(uid_t)-1` would be root), and a
data root of `/`, `/app` or a relative or dotted path is refused.

In a container the data root is also `HOME` and the data home (`NERVA_USER_HOME`), unless you set them yourself, so the
backup key (`NERVA_KEY_DIR`), added skills and your own texts for the agents are in the volume
(`deploy/docker/container-env.sh`, [CONTAINER](CONTAINER.md)). The `nerva` command of the image does the same, and runs
as the owner of the data root when `docker exec` starts it as root.

## Wave 2026-10-17 — Nerva Workspace (B2B pilot)

Ten variables, all read through `agents/core/env_config.py` by
`agents/core/workspace/config.py` **at call time** (nothing is cached; a systemd install still
needs a restart for the process to see a changed environment file). Numbers are never refused —
a typo must not take the workspace down: a value above the maximum is clamped to the maximum, while
zero, a negative or a non-integer value (`2.5`, `abc`) falls back to the **default**, not to the
minimum (`env_int(..., minimum=1)` returns the default below its minimum). Neither case logs a
warning. The whole product surface —
`/workspace` and `/api/workspace/*` — exists only while `NERVA_WORKSPACE` is on. Install,
proxy and operations: [`business/PILOT_GUIDE.md`](business/PILOT_GUIDE.md); contract:
[`business/WORKSPACE_PILOT_SPEC.md`](business/WORKSPACE_PILOT_SPEC.md) §3.

### `NERVA_WORKSPACE`

**Default: OFF** (`config.enabled()`, `env_flag(..., False)`, read per request).

**OFF:** every `/api/workspace/*` answers `404 {"error": "workspace_disabled"}` — refused by
`db.get_db` before a connection is opened, so a disabled workspace never creates
`<data root>/business/workspace.db` — and the UI route answers a plain 404 page. The
scheduler's tick is a no-op, so switching the flag on later needs no scheduler restart. The
operator CLI (`nerva-run -m agents.core.workspace …`, the pilot guide's §2 wrapper) refuses with
exit code 2 — as it does, before changing anything, when it is not run with the service's
environment: no `JARVIS_HOME` (a data root inside the checkout), no database for `reset-link` /
`promote` / `audit-rekey`, or an audit key that is missing or not the trail's. Its read-only
`check` command reports the same conditions instead (`ready` exit 0, `NOT ready` exit 1).
**ON:** the company web app: local accounts (scrypt, httpOnly sessions, CSRF tokens),
departments and roles, the governed assistant over uploaded documents, reports, four-eyes
approvals and a keyed audit chain. It never calls the owner's personal pipeline, memory or
agents; model calls go through the hub router, its guardrails and its data-handling gate.
**Cost:** a new authenticated surface. Behind a reverse proxy it is meant to be the only
thing published (the pilot guide's Caddyfile publishes nothing else); it brings its own
per-user limits (the hub's per-IP limiter skips it) and its data lives in
`<data root>/business/`, which the nightly backup archives and the hub's forget keeps. That is
not the `<data root>/workspace/` default root of `JARVIS_FILE_ROOTS` /
`JARVIS_TERMINAL_LOCAL_ROOTS` and the tool-result spills: with default roots the owner's file
tools never reach company data and the terminal's working directory stays outside it (a path
inside an approved terminal command is governed by that approval), and an explicit root that is,
contains or lies inside `business/` is ignored with one warning (NWS-17). The workspace creates `workspace.db` 0600 whatever the umask and,
at the first database connection of each process, removes group/other access from everything under
`business/` — when `business/` is a link to a folder that also holds other data, from the
workspace's own entries there only, with one warning (SEC-EDGE-1); the rest of the data root still
follows the service's umask (pilot guide §2 `UMask=0077`).
**Revert:** unset + restart; the data stays on disk, unreachable, and comes back as it was.

### `NERVA_WORKSPACE_SETUP_CODE`

**Default: unset.** Unset, a code (`secrets.token_urlsafe(18)`) is generated on first need
and written with mode 0600 to `<data root>/business/setup-code.txt`; the log line names the
file and the command that prints it, never the code; `nerva-run -m agents.core.workspace
setup-code` (the pilot guide's §2 wrapper: the service's own environment) prints it; the file is
deleted after a successful first-run setup. Set, the value is the code (and is never
deleted — remove it from the environment after setup). Guessing is throttled: 10 wrong codes
per hour per IP and 50 per hour overall → `429 too_many_attempts`.

### `NERVA_WORKSPACE_COOKIE_SECURE`

**Default: `auto`** — the `nerva_ws_session` cookie carries `Secure` when the request
arrived as `https` (behind a proxy that needs `JARVIS_TRUSTED_PROXIES`, so the hub believes
`X-Forwarded-Proto`). A recognized boolean forces it (`1` → always `Secure`, `0` → never);
anything else falls back to `auto` with one warning naming the variable. **Set it to `1`
on every proxied pilot install**. Sign-in over plain http from another device is refused
(`https_required`) whatever this says, unless `JARVIS_ALLOW_INSECURE_SIGNIN=1`.

### `NERVA_WORKSPACE_SSO_HEADER` · `NERVA_WORKSPACE_SSO_SECRET`

**Defaults: unset · unset.** SSO through a trusted reverse proxy (e.g. oauth2-proxy behind
Caddy) needs **both**: the name of the header that carries the user's email
(`X-Forwarded-Email`) and the shared secret the proxy injects as `X-Nerva-Proxy-Secret`.
`POST /api/workspace/login/sso` then succeeds only from a `JARVIS_TRUSTED_PROXIES` peer,
with exactly one email header holding a valid address, exactly one matching secret
(`compare_digest`) and an **active** user — no auto-provisioning. A later request from a
trusted peer carrying a different email revokes the session. A malformed
`JARVIS_TRUSTED_PROXIES` never reaches this route: the boot guard refuses to start the hub
(`Refusing to start: JARVIS_TRUSTED_PROXIES: …`).
**Cost:** anyone who can reach the hub from a trusted peer address and knows the secret can
sign in as any active user — keep the proxy on loopback, strip client-sent copies of both
headers, and keep the secret out of the proxy's stored config.
**Revert:** unset either one + restart; `sso_available` turns false and password sign-in is
unchanged.

### `NERVA_WORKSPACE_MAX_UPLOAD_MB`

**Default: 25** (MiB; `min(env_int(..., 25, minimum=1), 200)`). The largest accepted
upload; the raw body is streamed and refused with `413 file_too_large` the moment it crosses
the cap. The body is collected in memory (`documents.read_upload`: a `bytearray`, then a `bytes`
copy — up to twice the file while it is received), at most 3 uploads in flight per user and no
process-wide cap, so size RAM for `2 × cap × concurrent uploads`. A reverse proxy in front must allow
a slightly larger body, or users see the proxy's error instead of the translated one.

### `NERVA_WORKSPACE_KILLABLE_EXTRACTION`

**Default: OFF.** Runs Workspace PDF/DOCX extraction in at most two owned child processes.
The 60 s document deadline includes waiting for a slot and process startup. Timeout and
cancellation drain child cleanup before scratch space and the slot are released. Linux
applies a 512 MiB per-process `RLIMIT_AS`; macOS monitors aggregate RSS when the kernel
refuses that limit. Sampled RSS is not a hard memory ceiling. Windows ordinary PDF/DOCX
extraction enforces time only and reports `memory_unavailable`. **Revert:** unset and
restart; new requests use the ordinary extractor. Originals and indexed documents remain.

### `NERVA_WORKSPACE_OCR` · `NERVA_WORKSPACE_OCR_LANG`

**Defaults** · OCR is off. The default language is `eng`.

With killable extraction enabled, Workspace runs local OCR on PDF pages that lack readable
text. It keeps the original text on digital pages of mixed documents. The extraction child
uses locally installed PDFium and Tesseract through `pypdfium2` and `pytesseract`.
Set `NERVA_WORKSPACE_OCR_LANG` to installed Tesseract languages such as `ron+eng`.
`nerva-run -m agents.core.workspace ocr-check` names the part that is missing and reads a
generated scan. With `--pdf` and `--expect` it counts the rows it read correctly from your
own scan. The steps are in the [pilot guide](business/PILOT_GUIDE.md), section 4.1.

On Windows, if that stack is unavailable, the extraction child can use WinRT inside its
Job Object. WinRT tries the first requested language, then the profile languages, then
US English. Check identifiers and accents when the requested language pack is missing.

For scanned tables, WinRT uses aligned left or right edges to keep values on the same
line as their labels. An empty field can mean the engine missed text. Tesseract can
try a second layout when it reads equal-length numeric columns separately. It uses
at most half the remaining page time for that attempt and checks the label order,
column values and original tokens before accepting it. Both engines can join a
second description line when the same placement repeats in an aligned table.
For a partial quantity column and a final total, two Tesseract layouts must
agree on newly read cells. See the [wrapped order results](benchmarks/2026-12-02-workshop-comparison.md#orders-with-wrapped-descriptions).
Choose **Reindex** to process
a retained original again. Check quantities, identifiers and decimal points against
the page before using the figures. See the [scan trials](benchmarks/2026-12-02-workshop-comparison.md#compact-and-grouped-order-tables).

The limit is 50 OCR pages per document. Each has up to 20 seconds within the overall
document deadline and extracted-text budget. Every page must yield readable text.
The POSIX parent owns the process group through cleanup and samples aggregate memory.

To disable OCR, unset `NERVA_WORKSPACE_OCR` and restart. Image-only uploads then return
`no_text`. Workspace keeps the original for reindexing.

### `NERVA_WORKSPACE_SESSION_IDLE_HOURS` · `NERVA_WORKSPACE_SESSION_MAX_DAYS`

**Defaults: 12 (1..168; above 168 → 168, below 1 → 12) · 7 (1..90; above 90 → 90, below 1 → 7).** Idle and absolute lifetime of a
workspace session. The idle limit is checked on every request against `last_seen_at`, which is
refreshed at most once a minute (60 s granularity); the absolute expiry (and the cookie's
`max_age`) is stamped when the session is issued, so a change applies to sessions issued
afterwards. Longer values keep stolen cookies useful for longer.

### `NERVA_WORKSPACE_MAX_CONCURRENT_LLM`

**Default: 2** (1..16; above 16 → 16, below 1 → 2). The process-wide model semaphore shared by chat answers,
report runs and the admin model test; a caller waits up to 30 s for a slot, then gets
`503 model_busy` with `retry_after_seconds=10`. Raise it only when the model server really
serves that many requests in parallel — otherwise answers just queue inside the server and
time out (180 s chat, 300 s reports).

### `NERVA_WORKSPACE_SCHEDULER`

**Default: ON** (`env_flag(..., True)`; checked when the hub starts the loop). One tick every
30 s: due scheduled reports (compare-and-set claims), approval expiry (7 days) and the
10-minute `executing` sweep, stale report runs (15 min running / 30 min queued), pending
answers (10 min), documents left `processing` by an extraction that died (claimed over
10 min ago, or before this hub started → `failed` / `interrupted`, re-indexable at once), report
emails left `pending` by a hub that stopped mid-send (the run stored before this hub started, or
15 min ago or more → `delivery_state` `failed` / `delivery_interrupted`, `email.failed` audited,
the owner and the trigger user notified), plus retention deletes (login attempts 24 h; expired
invites, dead sessions 7 days; read notifications 90 days). While this process's audit key is not
the one the audit trail was signed with, the five steps that sign audit rows (due reports,
approval expiry, the `executing` sweep, stale runs, interrupted deliveries) pause — one WARNING `workspace scheduler paused: …` when the pause starts, no traceback,
nothing written — and the first tick after the key is back catches up; the other sweeps and the
deletes keep running. **OFF:** none of that happens — scheduled reports never run, pending
approvals never expire, a document interrupted by a restart reads `processing` until a
re-index after 10 min, and a report email the hub was sending when it crashed stays `pending` (a
graceful shutdown still records `delivery_interrupted` itself). **Revert:** unset + restart.

## H310/H537/H607 — web search selection

Four environment variables, **read on every call** (no restart), choose and fence the backend
behind `web_search` / `web_extract`. Full guide: `docs/WEB_SEARCH.md`; check what a search
would use right now (offline, no key printed) with `python -m agents.core.plugins.web_providers`.

### `JARVIS_WEB_BACKEND` · `JARVIS_WEB_PROVIDER_TIER` · `JARVIS_WEB_RESCUE` · `JARVIS_WEB_BLOCKED_DOMAINS`

**Default: unset** — `auto`: Tavily if `TAVILY_API_KEY` is set, else your SearXNG (`SEARXNG_URL`),
else the keyless DuckDuckGo fallback. `JARVIS_WEB_BACKEND=<name>` makes one registered provider
answer alone; an unknown, unconfigured or tier-pinned name answers `available: false` with a
`detail`, never a silent fallback. `JARVIS_WEB_PROVIDER_TIER=free|paid` keeps the other tier out
entirely. `JARVIS_WEB_RESCUE=0|1` overrides the one-shot rescue (default: on for `auto`, off for a
named backend; it only ever lands on a configured provider, and the keyless DuckDuckGo fallback
only when this is `1` and the caller is the interactive `web_search` tool, never for research
tasks, the scout or the gatherer); a gate refusal is never rescued. `JARVIS_WEB_BLOCKED_DOMAINS=a.com,b.org` makes
`web_extract` refuse those sites (and subdomains) on every redirect hop and drops them from
`web_search` rows and from the rows direct `search()` callers (the gatherer, research, the scout) get; entries may be written as a host, URL,
`host:port`, unicode or punycode, or an IP in any spelling (`167838211`, `0xa010203` and
`::ffff:10.1.2.3` all match `10.1.2.3`); it is a list of host names and addresses, not patterns. An
entry naming no host (`???`) would block nothing, so the hub refuses to start until it is corrected
(H274); the verification command flags it too. Commands, hooks, local MCP servers and agent code are
held to the list too (`security.child_network_open` above). **Cost of ON:** a named paid backend sends your queries to that vendor; rescue sends a
failed query to a second configured provider. **Revert:** unset the variable.

## Decision table

| Flag | Default | Effect ON | Cost / risk | Revert story |
|---|---|---|---|---|
| `JARVIS_ACTION_KERNEL` | off (`kernel/flags.py:14`) | Broker GRANTs enqueue as `act` (auto-run) instead of inbox-blocked; DENY refuses the request and stores no task | Autonomous execution of reversible actions; money/taint/owner floors remain | Unset + restart: hooks no-op structurally (`http_client.py:48`), tasks return to ask-floor |
| `JARVIS_TASK_MEDIATION` | `off` (`autonomy/mediation_head_store.py`) | `enforce`: a task runs only with a signed record of the kernel's decision; `hold`: none does | Without `JARVIS_ACTION_KERNEL=1` every task that needs a record is refused, and older waiting tasks are quarantined at the start: run `nerva doctor` first (row `task_mediation`) | `hold` + restart stops new and signed tasks and keeps the records; `off` runs tasks without one again |
| `JARVIS_UNIFIED_ACTION_API` | off (`capability_actions.py:17`) | Arms house/media/desktop facade; without it those routes refuse forever | Real-world side effects (lights, playback, desktop input) on GRANT | Unset + restart: `perform()` returns `disabled` (`capability_actions.py:129`) |
| `JARVIS_TERMINAL_TARGETS` | off (checked in the `terminal_run` tool handler) | Arms the gated `terminal_run` ToolRPC tool: post-approval shell commands on named targets through the audit-chained policy plane (`environments/execution.py`) | Approved commands actually execute: docker targets in the containment sandbox, the local host only with `JARVIS_TERMINAL_LOCAL_HOST`, and an SSH target only with `JARVIS_TERMINAL_SSH_HOST`; those two also need `JARVIS_ACTION_KERNEL` and a durable approval (rows below), and refuse without them | Unset + restart: the tool refuses `terminal_targets_disabled`; policy plane and audit chain stay inert |
| `JARVIS_PERMISSION_LEDGER` | off (`permission_ledger.py`) | Consent ledger enforces: first contact with an app/site/device/file-root/terminal-target answers `ask`; widening is the `permission.grant` approval task | More approval cards early on; `never` rows and the default-deny list always deny | Unset + restart: `check()` allows legacy callers again, ledger inert |
| `JARVIS_FILE_TOOLS` (+ `JARVIS_FILE_ROOTS`, `JARVIS_FILE_MAX_BYTES`) | off · `<data root>/workspace` · `2000000` | Registers `file_read`/`file_list`/`file_search` (ungated inside the roots) and gated `file_write`/`file_delete` ask-tier ToolRPC tasks with snapshot-restore; a root reaching `<data root>/business` is dropped with a warning | The model loop can read and search your files and, after approval, replace/delete them inside the named roots; snapshots have no GC yet | Unset + restart: `register_file_tools` is a no-op, no file tool on the allowlist |
| `JARVIS_TERMINAL_LOCAL_HOST` (+ `JARVIS_TERMINAL_LOCAL_ROOTS`, `JARVIS_TERMINAL_TIMEOUT_S`) | off · `data_path('workspace')` · `60`s (cap 600) | Adds the `local-host` target and `LocalHostTransport` (argv-only, cwd-jailed, capped, kill-on-timeout); a root reaching `<data root>/business` is dropped with a warning | Approved commands really run on your host; rollback `none`. Hardline denylist → target policy → durable approval → contract → kernel GRANT all still apply, and `JARVIS_ACTION_KERNEL` is mandatory | Unset + restart: byte-identical `local_transport_not_implemented` |
| `JARVIS_WEB_BACKEND` (+ `JARVIS_WEB_PROVIDER_TIER`, `JARVIS_WEB_RESCUE`, `JARVIS_WEB_BLOCKED_DOMAINS`) | unset = `auto` · `any` · rescue on for `auto` only · none (`plugins/web_providers.py`) | Picks which registered search backend answers `web_search`, pins free/paid, allows one rescue of a failed provider, refuses listed sites in `web_extract` | A named paid backend sends queries to that vendor; rescue sends a failed query to a second configured one | Unset: `auto` priority again (read per call, no restart) |
| `JARVIS_VOICE_COMMANDS` (+ `JARVIS_VOICE_COMMAND_TIMEOUT_S`) | off · `30`s TTS / `120`s STT (cap 600) (`voice/local_providers.py`) | The owner's approved TTS/STT command providers may run (argv-only, private run dir, capped, kill-on-timeout) | An approved program runs as the hub's user; the settings stay ROUTE_ONLY, a set waits for a human, every spawn re-checks the program's identity, off in safe mode | Unset + restart: command voices fall back to the default voice, STT to Whisper or `[STT unavailable]` |
| `JARVIS_BROWSER_ALLOW_PRIVATE_URLS` | off (`browser_transport.py`) | `PinnedResolver` in `lan` mode; the driver route layer admits RFC1918/loopback literals | Governed browsing can reach house devices. Honest limit: `BrowserPolicy.domain_allowed` still runs `check_ssrf` in public mode, so end-to-end LAN browsing needs a `BrowserPolicy` lan mode too | Unset + restart: unpinned hosts fail at name resolution |
| `JARVIS_COMPANY_MODE` | off (`autonomy/company_supervisor.py`) | Arms the work-run loop: one owner-approved goal worked across turns/reboots, ticked one governed step at a time | Sustained autonomous *sequencing*; authority is unchanged — every action still enters the approval queue, budgets (steps/seconds/deadline/interrupts) are hard, and only the judge can mark a run succeeded | Unset: every tick answers `disabled`; run rows remain as a record and are purged by a forget |
| `JARVIS_MODEL_PULL` | off (`routers/model_setup.py`) | `POST /api/onboarding/model-pull` may reach `action:model.pull` | Bandwidth + disk; needs both posture flags, loopback Ollama, and stays under `llm.model_pull_max_gb`; rollback is a manual `ollama rm` | Unset: the route refuses `model_pull_disabled` |
| `JARVIS_WRITEBACK_LIVE` | off (`writeback.py` `live_rail_enabled`) | APPROVED `writeback.*` / mapped `create_task` tasks perform the real Notion/GitHub/Calendar/Linear/Asana/Trello/Todoist/ClickUp/Sheets/M365 HTTP write | Real external writes after approval; refuses `credential_not_configured` without `<target>_token`; host allowlist asserted per send | Unset + restart: Null client, deferred/degraded results |
| `JARVIS_SOCIAL_LIVE` | off (`social.py`) | `HttpSocialClient` posts/replies/DMs on X after approval | Real posts; needs secret `x_api_token`; Postiz path unaffected | Unset + restart: Null client |
| `JARVIS_CALL_LIVE` | off (`autonomy/call_broker.py`) | `HttpCallClient` dials via Twilio/Telnyx after approval **and** within the interrupt budget | Real phone calls; refuses `credential_not_configured` / `call_config_missing:<keys>` before spending a budget slot; needs `JARVIS_CALL_CONFIG` | Unset + restart: Null client |
| `JARVIS_MCP_HTTP_CLIENT` | off (`mcp/http_transport.py:61`) | `MCPServer.connect()` speaks Streamable HTTP for `transport: streamable-http`; the tool-call contract widens via `active_tool_call_contract()` | Outbound HTTP to configured MCP endpoints through the SSRF-pinned `PluginHTTPClient`; bearer headers in memory only | Unset (no restart): `connect()` refuses `transport_disabled:JARVIS_MCP_HTTP_CLIENT`, contract reverts to stdio-only at the next call |
| `JARVIS_MCP_STDIO_ENV_BASELINE` | **on** (`mcp/client.py` `STDIO_ENV_BASELINE_FLAG`) | stdio MCP subprocesses are handed only `STDIO_ENV_ALLOWLIST` + `JARVIS_MCP_STDIO_ALLOWED_ENV` + the per-server `env` — they are not handed the hub's API keys, tokens or proxies; one INFO line per connect reports the withheld **count** of host values (never names or values) and `GET /api/admin/mcp` reports `env_baseline` per spawning row (`null` for rows that spawn nothing) | **Defence in depth, not a boundary:** the child is same-UID, so a hostile server still reads the hub env from `/proc/<ppid>/environ`; the boundary needs the unshipped command screener + process isolation. A server that relied on inheriting a hub credential stops seeing it — the remedy is `JARVIS_MCP_STDIO_ALLOWED_ENV`, **not** the per-server `env` (in-process only, no config surface) | `JARVIS_MCP_STDIO_ENV_BASELINE=0` + reconnect: full parent env inherited again, for every stdio server at once |
| `JARVIS_MCP_STDIO_ALLOWED_ENV` | empty (`mcp/client.py` `STDIO_ENV_ALLOW_FLAG`) | Comma-separated host variable **names** stdio MCP servers may keep inheriting on top of the allow-list; a listed name passes through even if it looks like a credential | Host-wide, not per-server: every stdio MCP server sees every listed name — list the minimum. Still narrower than `=0`, which surrenders the whole environment | Remove the name + reconnect: that variable is withheld again |
| `JARVIS_MCP_AUTOCONNECT` | off (`web.py` lifespan → `MCPManager.start`) | Every saved MCP server is available from boot: one with a saved tool list starts at its first use, the others are connected in the background, in parallel (4 at a time, 30 s each); the reconnect supervisor runs either way | One more child process per saved stdio server, from boot or from its first use onwards | Unset: servers connect when the owner presses connect |
| `JARVIS_LSP` (+ `JARVIS_LSP_DISABLED`, `JARVIS_LSP_TOOLS_DIR`, `JARVIS_LSP_IDLE_SECONDS`, `JARVIS_LSP_TIMEOUT_SECONDS`, `JARVIS_LSP_MEMORY_MB`, `JARVIS_LSP_REQUIRE_SANDBOX`) | **on** · none · `<data root>/tools/lsp` · 600 · 10 · 2048 · **on** (`codeintel/lsp/`) | In a git workspace the owner trusted, a `file_write` of a served file type starts (lazily) the language server found in the tools dir or on PATH and returns the diagnostics the edit introduced | A third-party server process per language and workspace, in the system's allowlist sandbox (no network, read-only workspace, home and data root absent); without one nothing starts unless `JARVIS_LSP_REQUIRE_SANDBOX=0`; installs only through an `lsp.install` card | `JARVIS_LSP=0` or `nerva lsp untrust <root>`: no server starts, write results are unchanged; `nerva lsp stop` kills running ones |
| `JARVIS_MCP_SAMPLING_DAILY_TOKENS` | 20000 (`mcp/host_requests.py` `DAILY_TOKENS_ENV`) | The daily allowance for completions MCP servers request (only servers whose `sampling` is `ask` or `auto`) | Local model time spent on a third party's prompts | `0`: every sampling request is refused |
| `JARVIS_ACP_PERMISSION_TIMEOUT` | 300 s (`cli/nerva.py` `cmd_acp`) | Seconds an editor has to answer one ACP permission request | Longer: a card waits longer in the editor (never runs without an accept) | Shorter: unanswered cards are rejected sooner |
| `JARVIS_ACP_MCP_TRUST` | `read-only` (`routers/acp.py`) | Trust tier of an editor-supplied, session-only MCP server; `full` offers its mutating tools as approval cards | A third-party server's mutating tools reach the model (still gated) | Unset: only tools the server marks read-only are offered |
| `JARVIS_VLM_PRESET` | unset (absolute pixels assumed) | Names a pinned open grounder from `vlm.py:VLM_PRESETS` so `LocalVLMLocator` normalizes 0–1000-relative vs absolute-on-resized coordinates before a click | Right preset = clicks land where the model meant; **wrong** preset = mis-clicks (why it is explicit). Still needs `JARVIS_VLM_MODEL` (`vlm_model_unset`); unknown id → `vlm_preset_unknown` | Unset: the locator assumes absolute pixels on the original screenshot |
| `JARVIS_ROLE_<NAME>_*` (H277: `DEEP_MODEL`, `VISION_PROVIDER/_MODEL/_BASE_URL`, `VIDEO_*`, `APPROVAL_JUDGE_*`) | unset (`llm/model_roles.py`) | Picks a model per job; the `JARVIS_VLM_*` / `JARVIS_DEEP_MODEL` names stay the fallbacks. `APPROVAL_JUDGE_MODEL` turns on an advisory judge that scores queued tool-call approvals off the request path | The judge sees each queued call's arguments: local by default; remote only with `JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE=1`, never under strict-local / `cloud_fallback=never` / safe mode / H378 findings, never for local-policy agents or tainted items. It decides nothing | Unset: roles fall back to the legacy names; no judge |
| `JARVIS_FAULT_INJECT` | off (`observability/fault_injection.py`) | Arms the in-process failure-injection harness (llm_down / db_corrupt / disk_full / clock_skew) for the **test lane** | `inject()` may patch httpx send, `open()`/`sqlite3.connect` under the data root, and `time.time` inside a `with` block; nothing outside `data_root()` is touched | Unset: nothing is patched. `JARVIS_HARDENED=1` refuses unconditionally (`fault_injection_refused:hardened`) |
| `JARVIS_EVAL_LIVE` (+ `JARVIS_EVAL_LIVE_URL`, `JARVIS_EVAL_LIVE_MODEL`, `JARVIS_EVAL_LIVE_MIN_SCORE`) | off · LM Studio · none · `0.5` (`observability/companion_eval.py`) | The companion eval gate also runs the golden dialogues through that model, and fails when the run fails or cannot run | Model time; a remote URL receives the made-up dialogues | Unset: the gate checks the golden replies alone |
| `JARVIS_CHANNEL_PAIRING` | **on** (`channels/pairing.py`) | `0` admits every sender; the boot guard then demands an allowlist or `JARVIS_CHANNEL_OPEN=1` | Off = anyone who finds the bot talks to it | Set back to `1` (or unset) + restart: strangers are held again |
| `JARVIS_CHANNEL_OPEN` | off (`channels/pairing.py`) | Acknowledges an open chat bot (no allowlist, pairing off) so boot proceeds with a `[SECURITY]` line | Every listed channel answers anyone | Unset + restart: boot refuses until an allowlist or pairing guards the channel |
| `JARVIS_PROXY` | unset (`outbound.py`): what this computer declares (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`), else none | With `JARVIS_NO_PROXY` and `JARVIS_PROXY_RESOLVES`: the one way out for models, plugins, web search, MCP, the Telegram bot, the browser and the programs Nerva starts ([`PROXY.md`](PROXY.md)). This computer and the home network never go through it | The proxy sees each site that is asked for, and all of the traffic when it opens the encryption; one that cannot be used stops what would go through it, never a straight connection instead | `direct` + restart: no proxy, whatever the computer declares |
| `JARVIS_CA_BUNDLE` | unset (`tls_trust.py`) | Extra CA roots for plugin and model egress (adds only; verification stays on); every set CA variable and certifi validated at start | A root you add is trusted for every plugin fetch and model call — point it at your own proxy's CA, nothing else; a broken CA variable refuses boot with its repair | Unset + restart: back to certifi alone |
| `JARVIS_TLS_INSECURE_TARGETS` | unset (`tls_trust.py` `verify_for`) | Named model provider ids or hosts get clients with certificate verification **off**, each announced by a WARNING naming the URL | A listed target can be impersonated by anyone on the path — list only a LAN server you cannot anchor; ignored (ERROR) under `JARVIS_HARDENED=1` | Unset + restart: every client verifies again |
| `JARVIS_TRUSTED_PROXIES` | unset (`proxy_trust.py`) | Forwarding headers (`X-Forwarded-For`, `X-Real-IP`, `X-Forwarded-Proto`) believed only from these networks; XFF walked right-to-left; uvicorn's own proxy-header layer is off under `serve.py` | A listed peer can name any client address — list only proxies you run; a malformed list, or a `FORWARDED_ALLOW_IPS` wider than it, refuses boot | Unset + restart: headers ignored, fail closed |
| `JARVIS_ALLOWED_HOSTS` | unset (`host_policy.py`) | Extra `Host` names accepted by the rebinding guard | A listed name is reachable from any page that can resolve it to the box — list only names you own; `*` refuses boot | Unset + restart: only loopback names, IP literals and the bind/server address pass |
| `JARVIS_OIDC_ISSUER` + `JARVIS_OIDC_CLIENT_ID` + `JARVIS_OIDC_OWNER` (+ `JARVIS_OIDC_CLIENT_SECRET`, `JARVIS_OIDC_NAME`) | off · unset (`security/oidc_sign_in.py`, read per request) | The owner may sign in from another device with the named accounts at that OpenID Connect provider ([steps](PHONE_ACCESS.md#sign-in-with-an-identity-provider)) | Whoever controls a named account, or the provider, is the owner of this hub | Unset + restart: the button goes, and sessions opened that way end |
| `NERVA_WORKSPACE` | off (`workspace/config.py`, read per request) | Serves Nerva Workspace: `/workspace` UI + `/api/workspace/*` (accounts, departments, documents, assistant, reports, approvals, audit) | A new authenticated surface; publish it only through the pilot Caddyfile (workspace paths only, TLS, `JARVIS_TRUSTED_PROXIES=127.0.0.1`) | Unset + restart: every route `404 workspace_disabled`, no database is created; existing data stays on disk |
| `NERVA_WORKSPACE_SETUP_CODE` | unset → generated 0600 file `<data>/business/setup-code.txt` | Fixes the first-run setup code instead of generating one | A guessable value hands the first admin seat to whoever reaches setup first (throttled 10/h/IP, 50/h overall) | Unset: the generated file is used; it is deleted after setup |
| `NERVA_WORKSPACE_COOKIE_SECURE` | `auto` (Secure on https) | `1` forces `Secure` on `nerva_ws_session`; `0` never | `0` behind TLS sends the session cookie over plain http if anything ever serves it | Unset: `auto`; junk values log one warning and act as `auto` |
| `NERVA_WORKSPACE_SSO_HEADER` + `NERVA_WORKSPACE_SSO_SECRET` | unset · unset | Both set: `POST /api/workspace/login/sso` signs in the active user named by the trusted proxy's email header + matching `X-Nerva-Proxy-Secret` | Anyone reaching the hub from a trusted peer with the secret can be any active user — loopback proxy, strip client copies of both headers | Unset either + restart: `sso_disabled`, password sign-in unchanged |
| `NERVA_WORKSPACE_MAX_UPLOAD_MB` | 25 (MiB, capped 200) | Larger documents accepted (streamed, early `413 file_too_large`) | Each in-flight upload is held in memory (≤ 3 per user); the proxy body limit must follow | Unset: 25 MiB |
| `NERVA_WORKSPACE_KILLABLE_EXTRACTION` | off | PDF/DOCX extraction in at most two child processes; 60 s includes queue/startup | macOS RSS is sampled; Windows ordinary extraction has no memory ceiling | Unset + restart: ordinary extractor for new requests; originals stay |
| `NERVA_WORKSPACE_OCR` + `NERVA_WORKSPACE_OCR_LANG` | off · `eng` | Local OCR for textless PDF pages with killable extraction, up to 50 pages and 20 s per page within the document deadline | Uses local PDFium and Tesseract or the Windows WinRT fallback. Verify the result against the original | Unset OCR + restart: scanned uploads refuse as `no_text`; originals remain re-indexable |
| `NERVA_WORKSPACE_SESSION_IDLE_HOURS` · `NERVA_WORKSPACE_SESSION_MAX_DAYS` | 12 (1..168) · 7 (1..90) | Longer idle / absolute session lifetime | A stolen cookie stays useful longer | Unset + restart: 12 h idle on the next request; 7 days for sessions issued afterwards |
| `NERVA_WORKSPACE_MAX_CONCURRENT_LLM` | 2 (1..16) | More simultaneous model calls (chat + reports + model test share it) | Overcommits a model server that cannot run them in parallel → timeouts instead of `model_busy` | Unset + restart: 2 for new callers |
| `NERVA_WORKSPACE_SCHEDULER` | **on** | Scheduled reports, approval expiry, stale-run, interrupted-delivery, pending-answer and interrupted-extraction sweeps, retention deletes every 30 s (the audited steps pause, with one warning, while the audit key is not the trail's) | Off: scheduled reports never run, pending approvals never expire, interrupted documents stay `processing`, a delivery a crash left `pending` stays so, old rows are never deleted | Unset + restart: on again |
| `llm.execute_code` *(runtime setting)* | off (`code_tools.py`) | Registers `execute_code`: one model-written Python script per call, running in the sandbox, calling tools over file-RPC. The owner is asked before code of the owner's conversations runs | Arbitrary code inside the container; inner calls bypass the tool loop's per-tool caps and repeated-call detector (bounded instead by `security.sandbox_max_tool_calls` and the sandbox timeout). Reach is K0-bound to the turn's own offered set, gated tools still only enqueue, and no isolated backend means `sandbox_not_isolated` rather than a host run | Set `false` + restart: `register_code_tools` is a no-op, nothing on the allowlist |
| `llm.execute_code_sessions` *(runtime setting)* | on when code enabled · needs `llm.execute_code_image` pinned by digest (`session_kernels.py`) | A resident interpreter per agent×principal×session×data-scope: variables, imports and loaded data persist between `execute_code` calls | A long-lived process per active session. Every cell still re-binds K0 authority, requires the Action Kernel's grant, or the owner's card that started the session, again after its interpreter lock, gets its own tool-call mailbox and re-reads ESTOP — so state persists and permission does not; every loss of state is named on the next cell | Explicitly set `false` + restart: back to the K1 one-shot, kernels destroyed |
| `llm.execute_code_target` *(runtime setting)* | empty = this computer (`code_requests.py`, `remote_kernel.py`) | Code sessions run in Docker on this declared SSH machine, each started by the owner's yes | The code and what its tools answer leave this computer for that machine. Whoever controls that machine can read them and change what comes back, which stays fenced as outside text | Empty it (no restart): code runs on this computer again; a session there ends with the next code of its conversation, or by itself |
| `llm.tool_result_thresholds` *(runtime setting)* | `{}` (`tool_result_store.py`) | Per-tool byte ceilings for what a result may put in the context window, as `{tool: bytes}`. Beats the tool's own declaration and the `mcp_` family default; loses to a pinned tool (`file_read` is pinned to no limit, because it is how a spilled result is read back) | Raising one lets that tool fill more of the window; lowering it sends more of its output to disk. Nothing is lost either way — over the ceiling the full result is spilled and the model gets a preview naming the file | Set `{}` (no restart): back to the window-scaled default |
| `llm.tool_result_context_window` *(runtime setting)* | `0` = auto (`agent_runtime.py`) | The context window the per-result (15 %) and per-turn (30 %) budgets scale against, with 8 KB / 16 KB floors. `0` reads the window of the model the turn is actually running on | Setting it wrong-large lets a turn overfill a small window; wrong-small spills results that would have fit. Distinct from `llm.tool_loop_context_tokens`, which is the *transcript* budget compaction folds against | Set `0` (no restart): the model's own window again |
| `llm.tool_search` · `llm.tool_search_threshold_pct` · `llm.tool_search_max_tokens` *(runtime settings)* | `auto` · `5` · `4000` (`tool_search.py`, read per turn) | Above the budget `min(5 % of the model window, 4000 tokens)` a turn's MCP tools are sent as three bridge entries (tool search, tool describe, tool call) plus a listing. The whole offer may cost at most three quarters of what the loop has for a request, counted from the model's window, or from the size it is loaded with, listed with or estimated at when the provider reports none; over that, Nerva's own tools go behind the same three entries, a family at a time (board, agents, pictures and video, jobs and skills, desktop, then the costliest), while asking, the clock, the plan, notes, files, the web and a command always stay direct. `on` defers every MCP tool whatever their size (Hermes's own `auto`), `off` defers nothing, so a turn with too many tools for its model is refused by Nerva when the window is reported; when it is not, the request goes out as it is, and the model server may refuse it or cut it. What search/describe return about an MCP tool is fenced as untrusted, so the turn's later actions ask first; what they say of Nerva's own tools is not | None for authority: the bridge reaches only the turn's own offer and a bridged call is unwrapped before every gate, so approval, plan mode, posture and the kernel see the real tool. The model must search before it can use a deferred tool | Set `off` (no restart): every offered tool is sent directly again |
| `llm.tool_result_retention_seconds` · `llm.tool_result_max_files` *(runtime settings)* | `86400` · `512` (`tool_result_store.py`) | How long a spilled result stays readable under `data/workspace/tool_results/`, and how many are kept. Swept on every write, oldest first, never the file just written | Longer retention keeps more tool output on disk; shorter can retire a spill the model has not read back yet | Set back + restart: the first write after it sweeps to the new limits |

Kernel flag alone ≠ smart home. Both kernel + unified flags = facades live.

## H299/H397 result-aware stall policy (2026-10-10 local candidate)

`llm.tool_loop_stall_halt_enabled` is a runtime toggle, default **false**.
Each new turn reads it: only literal true enables controlled stops after five
identical failures, eight consecutive failures of one tool, or five unchanged
successful results. Guidance starts at two exact failures, three same-tool
failures, two unchanged successes and three identical tool/argument/result
signatures. Unreadable settings retain guidance only. Changing results continue
to execute; all calls in a concurrent batch receive a response before a stop.

`process`, `*_poll` and `*_get_result` skip stall guidance and duplicate stubs.
Owner per-tool caps, approval, wall/iteration/context limits still apply; todo
retains its full-plan/no-cap/no-stub behavior. Duplicate successful results of at
least 512 characters use reference stubs with safe argument previews; errors
retain their content subject to existing context/spill budgets.

Constructor compatibility: `repeat_limit=0` disables identical/no-progress
tracks; positive values set the identical warning threshold. `failure_limit=0`
disables both failure tracks; a positive value overrides only the same-tool
halt threshold. The default `None` selects eight, independently of the exact
failure threshold of five. The owner toggle is separate from these detector
settings and grants no tool authority.

## H485 which requests the guardian model may decide (2026-12-24)

With `JARVIS_SMART_APPROVALS=1` and an approval judge configured, a second, small model
reads a request before you are asked. It answers APPROVE, DENY or ESCALATE; no answer, a
late answer or any other word is an ESCALATE, which leaves your card where it was.
`JARVIS_SMART_APPROVAL_TOOLS` names the kinds it may decide, separated by commas:

| Kind | On when | APPROVE | DENY |
|---|---|---|---|
| `terminal_run` | by default | runs that one command | refuses it; in your own Telegram chat you can still allow it once |
| `file_write`, `file_patch` | you name them | makes that one edit | keeps your card, marked as denied by the guardian |
| anything else (a deletion, the desktop, the browser, a message, a purchase) | never | not possible | not possible |

Any other name in the list switches the guardian off rather than being skipped.

The model is given the whole command or the whole edit, file text included. With a judge
that is not on this machine (`JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE`), that text leaves it.

It decides the same way whoever asked: your chat, a sub-agent, a script the model runs, a
board worker or a scheduled script while nobody is there. An approval covers one request
and is never kept as a rule. The guardian never approves these, whatever the model says
(a terminal command among them it can still deny):

- a request that came from outside: a channel (your own Telegram chat included), a webhook,
  a scheduled job's task action;
- a request in a chat that is known to have read text from outside, such as a web page, for
  the same message or an earlier one (start a new chat to have it decide again). What the
  hub looks up by itself before the model answers counts too: news, mail, a calendar, posts, a
  search your words ask for. The weather, share prices, bank figures, revenue and advertising
  figures do not;
- anything, while the Action Kernel is off or the approval mode is not `auto`;
- a file that steers later runs (`AGENTS.md`, `SOUL.md`), code with a known-dangerous
  pattern, a hidden, private or hard-linked file, a file in Nerva's own folders or straight
  in your home folder, an edit a board worker asked for, one longer than 16 KB, and one
  whose text reads like an instruction to a model;
- a request one of your `JARVIS_SMART_APPROVAL_DENY` patterns names. For a file edit write
  the pattern as `file_write /full/path*`; it is compared without regard to case or to the
  kind of slash, and with the file a link leads to as well.

If an approval stops holding before it is used (you switched the guardian off, changed its
rules or model, or the file changed), the request does not run and your card comes back.

A guardian's decision is never written down as yours. The request says `smart_approval`
decided it, the audit log names the model, and the metrics count it in a `guardian` figure
of its own (`docs/METRICS.md`).

## H486 denial breaker and per-turn ceilings (2026-10-24)

The consecutive-denial breaker (`JARVIS_SMART_DENIAL_BREAKER_THRESHOLD`, default
3) counts the owner's own **reject** of a chat-originated approval card as a
denial, exactly like a smart-reviewer DENY (one tally per chat session and owner,
one event per card). It therefore trips with `JARVIS_SMART_APPROVALS` left off.
Every settled owner "no" counts: the single-card reject, each member of a grouped
reject (a model retrying one command lands as one approval group), and each member
of a reusable-consent **deny**.

Since 2026-12-19 two more kinds of "no" count on the same tally:

- the owner's reject of a card for **any gated tool** the chat model asked for (a
  file write or delete, a browser run, any other gated tool), not only `terminal_run`;
- a chat card that **expires unanswered** at its deadline. Silence is not consent.
  A decision that arrives after the deadline counts as that expiry, not as a reject
  or an approval.

A card is counted once. A card the reviewer already denied is not counted again when
the owner rejects it or when it expires, and an expired card keeps showing the
denial it counted. The tally resets only when a terminal action is approved: the
owner's approval of a `terminal_run` card, a consent **session**/**always** grant,
or a reviewer approval. Approving a card for another tool does not reset it, so no
sequence trips the breaker later than it did before. Once it trips, the model's next
turn starts with "Repeated operations were denied by the security reviewer or the
owner, or expired unanswered. STOP attempting variations of the blocked operation."

Chat approval cards carry a deadline only when you set one (`/approvals expire`); without it
a card waits until you answer it, and the expiry rule has nothing to apply to. Image, video and
speech requests queue their card through an intake of their own; since 2026-12-24 it is
linked to the chat too, so rejecting such a card counts.

A tool card (a skill change the model proposed, an older browser step) counts too when you
refuse it or let it expire. A question an MCP server asked you does not: it is the server's,
not a request of the model.

The breaker also holds. In the first turn after the denial that trips it, a gated tool of that
conversation queues nothing, whatever the model asks for: the call is answered
`guardian_denied` before the kernel or any card, and the model gets no tools for the rest of
the turn, so it has to tell you what it wanted. A skill change or a scheduled job it proposes
is held the same way. Your next message lifts the hold for one more
request; if you refuse that one as well, the turn after it is held again. Reads and other
ungated tools are not affected, nor are your own commands. `0` switches this off together with
the warning.

`llm.tool_loop_web_search_cap` is a runtime setting, default **50** (Hermes'
ceiling), `0` = off, whole numbers up to 10000. It applies in the tool loop beside
`llm.tool_loop_per_tool_cap`: the stricter of the two wins, an unreadable value is
the shipped 50 (never "off"). Past the ceiling the call is refused with the cap
notice and the loop ends the turn with that notice, exactly as the generic cap
already does; this is now on by default for `web_search`.

`llm.tool_loop_subagent_spawn_cap` (default 50, `0` = off) applies at
`SubAgentManager.spawn` to spawns made inside a bound tool-loop turn (refusal
`turn_spawn_cap`): the children the model starts with `delegate_task` (H400, off unless
`llm.delegate_task` is on) are counted per turn. The `/api/subagents/spawn` and `/batch`
HTTP routes run outside any tool-loop turn and are limited by
`autonomy.max_subagent_spawns_per_boot` and the concurrency/depth caps instead.

## H065/H487 — answering a request, and how long it waits
<a id="h065-h487-approvals"></a>

A risky action waits for the owner in one of two stores: a queued task (a kernel-gated tool,
a terminal command, a browser run, a message to send) or a tool card (an MCP server's
question, an older browser step, a client's request). Both are answered through one contract
(`agents/core/autonomy/approval_contract.py`), and every answer is kept in one shape: what it
was (approved, rejected, expired, withdrawn), who gave it, from which surface, the reason and
when. An answer that never came is `expired`, never `rejected`, and never lets the action run.

In a direct conversation with the hub the owner uses:

- `/approve` — the requests that wait, each with its time limit.
- `/approve <id>` — one request whole: tool, who asked, effect, every argument, and a
  six-character code made from exactly that request. The checksums and ids the hub made for a browser
  plan, such as the `session_id` of a page that stays open, and the checksums it adds to the start of a
  worker are named and left out; the code covers them.
- `/approve <id> <code>` — approves that request, once. A code from before an edit is refused.
  Names and values are shown exactly: nothing is rendered as formatting, and a character a
  screen would hide is written as an escape. A request that is too long for a chat, or whose
  names or values look secret, gets no code. It is approved in the Decision Inbox: a tool card
  with **show it whole**, a queued task with **edit**, which shows the whole request (a kind
  with a card of its own, such as an image, is read on that card).
  A request with its own form or panel (an MCP server asking for values, a skill change, a
  held memory write, the Hermes runtime) is approved there, and the reply says where.
- `/deny <id> [reason]` · `/deny all [reason]` — refuses; the reason (280 characters) goes back
  to what asked. `/approve all` does not exist.
- `/approvals expire [30m|2h|1d|off]` — the time limit below.

`/approve` and `/deny` are answered while a turn runs and are not part of the conversation. An
alias of your own for one of them (`commands.quick_commands`) behaves the same way. A guest or a group
gets a refusal. `nerva approvals list|accept|reject` and the Decision Inbox show both kinds.

The card pushed to Telegram for a queued task is a summary and cannot approve. **🔎 Show
the request** posts the whole request, and **Approve once** under it approves exactly what it
shows; an edit made since is refused. An Approve or Edit button on a card sent by an older
version shows the request and approves nothing.

**🕓 Later** postpones a queued task: it does not run and no longer expires. `/approve`
still lists it, and it is shown, approved or refused like any other.

A terminal command the opt-in guardian denied gets no code: only **Allow once** on the
guardian's own card approves it.

### `autonomy.approval_expiry_minutes`

Default `0`: a request waits until it is answered. Set, a request made from then on expires
after that many minutes; it does not run and can no longer be approved. Requests with a
shorter limit of their own keep it; under `JARVIS_TASK_MEDIATION=enforce` every card has one of 24
hours, also with `0` here. Held memory writes and skill changes have their own review
and get no limit from this setting. A value that cannot be read counts as `0`.

A tool card whose asker stopped waiting because the hub restarted expires at once: there is
nothing left to act on the answer.

### `security.unattended_policy` (default `{}`) — H676

What becomes of a request that needs approval when it came through a door where nobody can
answer it. A JSON object: `{"webhook": "deny", "widget": "deny"}`. For each door:

- `queue` (the default for every door): one card waits in the Decision Inbox. Nothing runs until
  someone decides it, and a card with a time limit expires as a denial.
- `deny`: the request is refused at once, no card is made, and the refusal leaves an audit row.
  The model or the program that asked is told so.

There is no third value: nothing here can approve a request.

| Door | Who comes through it |
|---|---|
| `webhook` | a webhook delivery: its agent, its workflow, its pull-request review |
| `widget` | a visitor of a website that embeds the chat widget |
| `api-guest` | a client of the OpenAI-compatible API with a guest key |
| `mcp-guest` | an MCP client without your own credential |
| `room-peer` | a member of one of your rooms on another hub, and its request to join |
| `a2a` | another agent (A2A): its task, and what an agent of yours asks for while it answers one |
| `satellite` | whoever speaks in a room with a paired satellite |
| `job-task`, `job-script`, `job-url-monitor` | a scheduled job's `task` action, script or watched address |
| `api-owner`, `mcp-owner` | an API or MCP client that holds your own key |
| `job-turn`, `heartbeat`, `loop`, `board`, `discussion` | your own scheduled prompts, heartbeats, `/loop`, board tasks and the discussions of agents in a room |

For the first eight rows the approval mode alone never approves a request, whatever it is set to.
The last two rows are your own work: what your approval mode lets through without asking still runs,
and `deny` refuses only what would have waited for you, also when a standing permission (a command
rule or a timed permission for file edits) would have covered it.

At most 50 undecided cards of one door wait at a time for `webhook`, `widget`, `api-guest`,
`mcp-guest`, `room-peer`, `a2a` and `satellite`; the next request is refused until you answer some. Requests that
arrive at the same moment can go slightly over. A2A has [limits of its own](A2A_PEERS.md) as well.

A card you approved still runs after you set its door to `deny`. A stored value that cannot be read
refuses at every door. A guest or a webhook is offered no approval-bound tool in the first place
([H301](#h301--what-each-channel-is-offered)); this setting decides about what still asks: a
workflow step, a plugin or a write-back. Telegram is no such door, because your decision cards
arrive there: what someone else asks for in a Telegram chat waits as a card. Nerva's own watchers (the log scanner, learning) propose
cards on their own account and are not covered.

A question from an MCP server during a tool call (sampling set to `ask`, or elicitation) follows the
same rule: with `deny` the server is refused at once and the turn does not wait. Those cards have a
time limit and are not part of the 50. A proposal for you to review (a change to a skill, a memory
write you hold for approval, a suggested job) asks for no permission to run something; it waits in
its own list whatever this setting says.

**Cost/benefit:** `deny` on a door that strangers can reach keeps them out of your inbox; it also
means you never see what they asked for, except in the audit log.

### `autonomy.heartbeat_weather_news` and `autonomy.heartbeat_channels`

Both leave a heartbeat as quiet as shipped: the first is off, the second names no place.
With `heartbeat_weather_news` on, a check about the weather, the news or the brief asks wttr.in
and the feed of a news site at the hour of the heartbeat; both see your public IP address. Agents
that work only on this computer never ask them. `heartbeat_channels` is a list like
`autonomy.brief_channels`: what a heartbeat found goes there when its `HEARTBEAT.md` says
`silent_by_default: false` (as shipped Jarvis, daily at 7:00, and Pepper, Sunday at 20:00) and at
least one check had an answer. In your quiet hours (`ambient.quiet_hours_start` to
`ambient.quiet_hours_end`) and under the emergency stop nothing is sent, also not later. That can be your agenda and the subjects of your mails. What
Frigga, Ultron and Howard find is never sent.

### In a terminal chat (H226)

`nerva chat` answers what a turn waits for while it waits. Each prompt says how long it is waited
for; after that the turn goes on without an answer, and a line typed later is not taken as one.

| Prompt | Where the answer goes | How long |
|---|---|---|
| a question (`clarify`) | `POST /chat/pending/{id}/answer` | `agents.clarify_timeout_seconds` |
| the key of a skill (`secret`) | the secret broker; the turn hears only that it is stored | the same |
| an approval card (`approval`) | `POST /autonomy/tasks/{id}/decision`, as from every other surface | the same, or the card's own limit if that is shorter |
| a yes before `/new`, `/reset` or `/undo` (`confirmation`), when `channels.confirm_conversation_changes` is on | `POST /chat/pending/{id}/answer` | 5 minutes |
| the `sudo` password | `POST /autonomy/tasks/{id}/sudo-password`, just before the yes | kept 2 minutes |

After a yes the approved action runs at once, with every check it always has, and the same turn reads
the result. Its time is its own and not that of the answer; after ten and a half minutes the turn goes on and
the action runs to its end. If you stop the turn, the action ends with it. Enter, or no answer in time, leaves the card in the queue and the turn ends. A request of
a sub-agent, a board worker or a scheduled job is not waited for in this way. A client takes part by
sending `X-Nerva-Answers: approval,confirmation`; one that does not send it sees neither prompt.

The password is asked for only when the approved command is `sudo` and a program, with no option but
`-u`, `-g` and `-H`, on this computer, and no untrusted text asked for it. The hub keeps it in memory for
that exact request, hands it to the system's `sudo` through its askpass helper, and starts `sudo` with
`-k`, so that no later command goes without one. It is not written down anywhere, and
over plain http to another machine it is not sent. A program under your own account could still read it
while `sudo` asks, as it could watch you type it in a shell.

The signed audit log names the surface of each decision in `surface`: `web`, `terminal`, `editor`,
`telegram` or `chat`. A client says which it is in `X-Nerva-Client`; the credential decides what it may
do, never that name. How a prompt ended is a row of its own, `chat.prompt.<kind>`, with `answered`,
`declined` or `expired` and none of the words. For an approval, `declined` means that the card was left in the queue.

### `autonomy.telegram_tool_cards`

Default off. On, a waiting tool card is announced in the owner's Telegram chat, inside the
same interrupt budget as queued tasks. The announcement names the tool, who asks and the time
limit; the arguments leave the hub only when the owner taps **Show request**, and **Approve
once** appears only under the request it approves.

## `JARVIS_PROVIDER_PLUGINS` — signed model-provider installation

**Default: OFF.** The admin `GET /api/llm/provider-packages/status` reports the
flag without creating an install store. With it off, lifecycle writes refuse.
With it on, a live authenticated owner may stage a server-managed candidate,
inspect its redacted signed summary, propose and decide on an exact artifact
and hash, promote, or revoke it. `JARVIS_ACTION_KERNEL=1` and a current tier-3
Action Kernel grant are also required for promotion and execution.

Package installation does not select a model or call a provider. The package-status
field `selects_model: false` describes that installation operation. Explicit selection
is a separate owner API: GET/PUT/DELETE `/api/admin/llm/provider-selection`.
The owner supplies the exact signed provider/hash/model and expected revision,
acknowledges unknown pricing and any required data policy, and receives metadata
only. Credentials are managed separately at `/api/admin/llm/provider-credentials`.
The owner does all of it with `nerva provider package` or in Settings → Provider packages; `GET /api/llm/provider-packages` lists what the hub still needs,
what waits and what is installed
([steps](EXTENDING.md#a-model-provider-as-a-package)). Without a digest-pinned
`NERVA_ACQUISITION_SANDBOX_IMAGE` the hub starts, and staging and answering refuse.

Selected OpenAI-compatible, Anthropic, Gemini, DeepInfra, Responses and xAI requests
share the signed preparation/Kernel guard. The host reads the exact credential
generation only into the verified public-IP/Host/SNI wire request; the backend and
worker retain nonsecret markers. Selection and lifecycle leases cover response
bodies. Rotation, revoke and clear drain known readers and refuse busy or stale
mutations without reporting completion. Local-only roles and model/job pins remain
in force; a failed signed selection does not silently choose another cloud provider.

Unset the flag to refuse new lifecycle work and selected physical attempts; retained
signed state remains available for explicit owner review. Local synthetic Kernel,
Vault, DNS and TLS tests establish this source behavior. Live provider availability,
billing, the Docker worker and other platforms remain separate
acceptance requirements; the production flag remains off by default.

## H062 — named channels and the home channel

### `channels.directory`

**Default: `{}` — no names; Nerva's own Telegram messages go to `autonomy.owner_chat_id`**
(`agents/core/channels/directory.py`; declared in `agents/core/settings_db.py`). A runtime
setting, read on every send:

```json
{"home": {"channel": "telegram", "chat_id": -1001234567890},
 "dev":  {"channel": "telegram", "chat_id": -1001234567890, "thread_id": 7}}
```

- `home` receives briefs, scheduled jobs, webhook notices and direct sends to `telegram`.
  A reminder that sends files goes there once it is saved after the home was set. Approval cards and owner prompts stay in the owner chat.
- Any other name is addressed as `#name` in a send, a job's delivery list or the
  `channel_send` tool. Up to 64 names of 1 to 31 lower-case letters, digits, `-` or `_`; a
  channel's own id cannot be a name.
- Written by `/sethome` and `/channels` (owner only, audited) or in Admin → Settings. An
  administrator can pin it. Values are taken literally: `${VAR}` is not expanded.
- **Fails closed:** an entry that cannot be read is refused by name and is never replaced by
  another chat, not even the owner's.

**Revert:** `/sethome off`, `/channels forget <name>`, or set `{}`.

## H058 — who may run which slash command

A **runtime setting**, like `llm.execute_code`: it lives in the settings store (Admin →
Settings → `commands`) and is re-read on every command, so a change applies to the next
message without a restart.

### `commands.user_allowed_commands`

**Default: `{}` — non-owners run `/help` and `/whoami` only** (`agents/core/slash_access.py`;
declared in `agents/core/settings_db.py`).

The chat command plane has two tiers. The **owner** — the principal the turn established
as the owner: the Telegram owner, an admin token on the web door — runs every command. Everyone else a channel admitted is the
**user** tier. This setting decides which user-tier commands a non-owner may run, per
channel and per scope:

```json
{"telegram": {"dm": ["status", "voice"], "group": []},
 "*":        {"dm": ["status", "sessions", "recap", "btw", "jobs", "voice"]}}
```

- **Keys** are channel names (`telegram`, `web`, …) or `"*"` for
  every channel without an entry of its own. Each holds a `dm` and/or a `group` list.
  A DM is a private chat (Telegram `private`, the web chat, and any channel that has no
  groups — voice); a group, supergroup or thread is a group. **Doors that bind no sender are the channel `unknown`:** the MCP
  server's agent tools, room messages, the notes rewrite, the workflow step builder, an
  agent webhook delivery and the local `python -m agents.run` REPL pass text to the hub
  without establishing who sent it, so their commands are judged as a non-owner's in channel
  `unknown`, DM scope — an `"mcp"` or `"room"` key never applies to them; `"*"` (or an
  explicit `"unknown"` key) does.
- **Resolution:** the channel's own entry, then `"*"`; a `dm` list that is not set uses the
  same entry's `group` list (Hermes' rule — a DM never gets a wider list by accident); a
  channel and scope nobody configured gets the floor only. Restricting a DM therefore never
  leaves the group of the same channel wider. To give non-owners what they could run before
  this setting, list the user tier (`/status`, `/sessions`, `/recap`, `/btw`, `/jobs`,
  `/voice`) under `"*"` for `dm` and `group`.
- **Floor:** `/help` and `/whoami` always answer; no list removes them. `[]` leaves exactly
  the floor. No `sessions.reset_triggers` text takes them away either: the settings write
  refuses `/help` or `/whoami` as a reset trigger (in any casing, with the bot's `@name` or
  arguments) with 422, and a value already stored that names one is ignored for it at
  dispatch, for the owner and everyone else.
- **You, in a group:** what others read there is narrowed for you too (H278, *Who reads the answer*
  above). A name in the `group` list is also answered when you ask for it in a group.
- **Never the owner tier:** a list naming an owner command (`/pause`, `/new`, `/remind`,
  `/checkpoints`, …) is refused by the Admin write with 422, and a stored value that names
  one anyway is ignored whole (the floor only). Owner quick commands
  (`commands.quick_commands`) stay the owner's whatever the list says.
- **Fails closed:** an install whose owner never set the list, a channel or scope left out
  of it, an unreadable settings store and a malformed value all leave non-owners the floor
  only. Hermes fails open here (`enabled = bool(admin_ids)`: no admin list for a scope =
  everyone runs everything); this gate has no off state.

**What a denial looks like:** `⛔ /<cmd> is admin-only here. You can run: /help, /whoami, …
Use /whoami for the full list.` (at most 12 names), plus, for an owner command, that it is
an owner command and where to send it. Every denial is logged, written to the security
audit log (`audit_log` event, action `slash_command_denied`: command, channel, scope,
sender id, reason — never the arguments) and emitted as the `command.completed` extension
event with status `refused` — on the cold path and the busy path alike. The gate answers
before any input check: a non-owner's oversized `/goal`, `/subgoal`, `/kanban` or
checkpoint command, and a quick command whose stored configuration is malformed, get the
audited denial, never the length or configuration reply (that one is the owner's). A custom
`sessions.reset_triggers` text (`/fresh`) is an owner command too, whatever it is spelled
like: a non-owner's gets the same audited denial under its own name (or `/new` when the
trigger is not slash-shaped) — also when the owner made a user-tier command's text a
trigger (`/status`), since on a channel that text resets the conversation; the denial then
does not offer that name back.
`/whoami` reports the platform, scope, sender id, tier and the exact list of commands the
sender may run there. On a channel (where reset triggers are judged), that list, `/help`
and a denial's "You can run" leave out a user-tier command whose bare `/name` is a reset
trigger, since the channel refuses that text; with unreadable reset triggers they list the
floor only. The web door's `/chat` judges no reset trigger, so it lists and runs it.

**Where it is checked:** on the cold path (`CommandRegistry.dispatch`, inside the turn); on
the busy path — a command that arrives while a turn holds its session is refused at once,
before the running-work interrupt and the session lease: in `Orchestrator.channel_handler`
for every channel; on Telegram it is first handed over beside the chat's lane
(`Gateway.pre_lane_refused` → `Orchestrator.command_refused_here`, asked for plain text
too, so a non-owner's custom reset trigger such as `start over` is caught), so it does not
queue behind the running turn — on a lane of its own, never behind a `/btw` still waiting
on its model call; on the web door in `POST /chat` and `/chat/stream`
(`Orchestrator.busy_command_refusal`); a `/btw` side question is judged as it is answered
beside a running turn, and before a route with no conversation yet says so — and again for
quick commands, on the raw typed name (`quick_commands.dispatch_quick`), with an alias
target judged once more when it re-enters the registry. A command the sender may run keeps
its place in the queue. The gate decides who may *reach* a handler; it is in front of the
Action Kernel, never instead of it — a command that acts still crosses its own kernel kind
and approval.

**Upgrading / revert:** `{}` is the default, so after this change a non-owner who used to
run `/status` and the rest of the user tier keeps `/help` and `/whoami` only until the owner
lists more. The behaviour from before this setting is
`{"*": {"dm": ["btw", "jobs", "recap", "sessions", "status", "voice"], "group": ["btw", "jobs", "recap", "sessions", "status", "voice"]}}`;
owner commands stay the owner's either way.

## H301 — what each channel is offered

Two **runtime settings** in the settings store (Admin → Settings → `llm`). A running hub picks
up a change within 30 seconds, through its settings reload, without a restart.

### `llm.channel_tools` · `llm.custom_toolsets`

**Default: `{}` for both, so every channel keeps the offer of its posture**
(`agents/core/tool_profiles.py`; declared in `agents/core/settings_db.py`).

A turn's offer comes from its posture (operator, inbound or internal; owner, guest or
system), narrowed by the agent's `tools:` list in `agents.yaml`. `llm.channel_tools` also
narrows it by the channel the turn came in on:

```json
{"telegram": ["@lookup", "todo"],
 "whatsapp": ["@basic"],
 "web":      ["*"]}
```

- **Keys** are channel names as the hub binds them (`telegram`, `web`, `voice`, …). A
  channel without an entry keeps its posture's offer. `[]` offers that channel nothing.
  The key `unknown` is refused because no turn is bound to it.
- **Entries** are tool names, glob patterns (`web_*`, `mcp__github__*`) or `@` followed by
  a toolset name. That can be a built-in group from `job_toolsets.CATALOG` (`@basic`,
  `@files`, `@web`, …) or one of your own toolsets.
- **It narrows and never widens.** The posture applies first. A guest still gets only
  `llm.guest_tools` and never a gated tool. An inbound owner gets gated tools only with
  `llm.inbound_actuation` on, whatever the channel's list says. When the agent has a list
  too, a turn is offered what both lists allow.
- **Where it applies.** The model's offer and the re-check before each of the model's
  calls read it: a call outside the list is refused as `tool_not_allowed`. The reach of an
  `execute_code` script reads it too, and there such a call is refused as
  `tool_not_offered`, or as `permission_revoked` when the list changed while the script ran.
  A request that waits for approval is held to the list as it is when you accept it (H672).
  A room member's remote call (channel `room_peer`) does not read it:
  the room's own tool grant and what a guest may be offered decide that call. Actions that
  call a tool directly, such as HUD and API routes, quick commands and capability actions,
  do not read it either.

`llm.custom_toolsets` defines your own toolsets. `includes` names other toolsets, built-in
or yours, and is followed recursively:

```json
{"readers": {"tools": ["file_read", "file_list"], "includes": ["basic"]},
 "lookup":  {"description": "Look things up", "tools": ["web_*"], "includes": ["readers"]}}
```

- **Refused on write.** Admin and `nerva config set` refuse the value and give the reason
  when there is an include cycle (named in full, such as `include cycle: a -> b -> a`), an
  include that names no toolset, or a name a built-in group already uses. They also
  refuse more than 32 toolsets, more than 64 entries in one list and a toolset that
  resolves to more than 256 names. Two toolsets may include the same third one.
- An agent's `tools:` list can name toolsets as well, for example
  `tools: ["@readers", "time"]`.

**Fails closed.** A reference to a toolset that does not exist offers nothing. A stored
`llm.custom_toolsets` value that would now be refused, from a restored backup or a hand
edit, is not used at all. References to your toolsets then offer nothing, while the
built-in groups still work. A stored `llm.channel_tools` value that fails its check gives
every turn that names a channel no tools: that includes the HUD's own web and voice turns
and the kanban workers, which run on the channel `internal`. When the settings store itself
cannot be loaded, the hub keeps the last value it loaded. Turns without a channel, such as
heartbeats and jobs, are not affected.

**Check it:** Settings → Inspector shows the Telegram offer in its two inbound views and in **owner · group**.
From a terminal, `nerva inspect --channel <name>` shows any channel (H030, below). Each
turn's `tool_profile` event lists what was withheld.

**Revert:** set both back to `{}`.

### `llm.editor_tools`

**Default: the coding tools** (`tool_profiles.DEFAULT_EDITOR_TOOLS`): `@basic`, `@files`, `@terminal`,
`@code`, `@web`, `@recall`, `@skills`, `@notes`, `@checklist`, `clarify`, `vision_analyze`.

What a conversation that a code editor opened with `nerva acp` is offered (H542). Entries are those of
`llm.channel_tools`, and like it the list narrows the posture and never widens it; a turn in the
editor is on the channel `web`, so a list for `web` narrows it too. The MCP servers the
editor handed over for the conversation are always part of it; the ones you connected to Nerva
are not until you name them (`mcp__github__*`). A malformed list is refused when you write it, and a stored one
that cannot be read offers no tools. Withheld tools carry the reason `editor_list`. See
[Nerva in your editor](ACP_EDITORS.md#what-a-chat-in-the-editor-can-use).

### H030 — see what a named channel is offered, and why

`nerva inspect --as inbound-owner --channel whatsapp --section tools` shows what a turn from
you on WhatsApp is offered right now. Use `--as inbound` for a stranger on that channel.
Use `--as owner` or `--as guest` with `--channel voice` or `--channel web` for the HUD's own
channels. The answer comes from the running hub (`GET /api/admin/inspector` with the admin
token), so it reflects the hub's registered tools, settings and backends. An MCP server that connected
or dropped since the last turn is shown as the next turn will find it.

The tools section shows:

- **The channel's own list** in `llm.channel_tools`, or a note that it has none and keeps
  its posture's offer. An entry that reaches no tool registered on this hub is named, for
  example `speak` while the Media Director is off, or a toolset that does not exist.
- **Every offered tool**, as before.
- **Why each other tool is withheld**, one line per reason, for example
  `approval-bound: on an external channel the owner is offered it only with
  llm.inbound_actuation on: desktop_run, file_write`. The reason is the first rule that
  refused the tool, recorded by the same resolution that decides the offer, so the two
  always agree. If that resolution cannot say why, the offer is still shown and the
  reasons are reported as unavailable. Other reasons include the channel's list, the
  guest list (`llm.guest_tools`), a switch that is off (with the `nerva config set`
  command that turns it on) and an unavailable backend, such as `execute_code` without a
  Docker or WASM sandbox.
- **Setup needed**, one `setup:` line per tool or MCP server, until it is set up:
  - `web_search` with no search backend of yours, or both web tools when the websearch plugin
    is not loaded. `nerva config env --credentials` lists the search keys.
  - `image_generate` with neither a local image backend nor a cloud image provider that is
    ready ([local image setup](LOCAL_IMAGE_SETUP.md)). With a cloud key already set, the line
    names only what else is missing: the Action Kernel, signed task approvals, or the provider's
    plugin (every cloud image plugin but OpenAI's ships switched off).
  - `video_generate` with no provider chosen, or chosen without its key, or without the Action
    Kernel and signed task approvals ([video generation](video-generation.md)).
  - `video_analyze` with no video model, or one that is refused, such as a remote model
    without `JARVIS_ROLE_VIDEO_ALLOW_REMOTE=1`.
  - `speak` without a speech engine, a media folder, an announce speaker, its driver or the
    action API. Everything missing is named at once.
  - `image_generate` with a local backend, or `speak`, when the hub's approval queue would refuse
    the request. `JARVIS_TASK_MEDIATION=hold` refuses both.
  - an MCP server this turn could use that is not on the hub, not loaded, not connected (with
    the last attempt's code, or the sign-in it waits for) or connected with no tool it can
    offer here. A channel's list decides which servers count: `mcp__github__*` asks about
    `github` only. A guest hears only about servers `llm.guest_tools` names. A server you saved
    while the hub runs is loaded with `/reload-mcp` in the HUD chat, or by a restart; one that
    `loadset.mcp_disabled` or `loadset.mcp_only` holds back is loaded by changing that list and
    restarting. The HUD's MCP servers screen lists loaded servers only.
  - a tool the channel's list names that needs a switch at start: `speak`
    (`JARVIS_MEDIA_DIRECTOR=1`) and `video_analyze` (`JARVIS_VIDEO_ANALYSIS=1`).

  These are the checks each tool and the approval queue make before a request reaches you. They
  send nothing, so "set up" means configured, not tested: a ComfyUI that is configured but not running shows
  no line. A `JARVIS_` variable counts once the hub is restarted with it. A setup line never
  hides a tool. No key, address or server message is printed.
  `--json` and the route carry them as `setup` and `setup_servers`.

To change one channel's tools, write that channel's list:
`nerva config set llm.channel_tools.whatsapp '["time", "@web"]'`. Every other channel keeps
its list. `nerva config unset llm.channel_tools.whatsapp` gives WhatsApp its posture's offer
back. Both commands print the `nerva inspect` command that shows the result. Writing the whole `llm.channel_tools` value, with
`nerva config set llm.channel_tools '{…}'` or in Admin → Settings, replaces every channel's
list: a channel the new value leaves out goes back to its posture's offer.
A malformed list is refused and the stored one stays. A running hub picks up a change from
`nerva config set` within 30 seconds; run `nerva inspect` again to see it. `--channel` needs
a human view and a channel name a turn can be bound with: lower case, at most 32
characters, and not `unknown`. Anything else stops the command with exit code 2 before it
contacts the hub. The HUD's Inspector panel still shows only the five fixed views.

### H227 — see what one conversation can do

`nerva inspect --session "Shelf plans"` shows what the next message of that saved conversation would
find: its id, its title, the start of either, or `latest` names it. `/inspect` in `nerva chat -i` does so for
the chat you are in, and **Settings → Inspector** has a field for it. It is one read of
`GET /api/admin/inspector?session=…` with the admin token.

- **Status**: the model, reasoning and personality chosen in it, and how full its context is.
- **Tools**: the offer of that conversation. In plan mode the tools stay offered, and each one that
  would be refused is marked.
- **Skills**: the list as the prompt carries it, with skills that have no command and those of the project it
  works in, and the ones it has read in full.
- **MCP servers**: how many tools of each are offered. A server that an editor handed to one conversation is
  shown there and in no other.
- **Prompt**: the system prompt word for word, with secrets masked and at most 64 KB, and what goes beside an empty
  message. Its history is counted and not printed. What is looked up for one message, such as recalled
  memories or live data, is not there.

A chat of a channel is looked at as you in a direct chat there, unless `--as` names another view. A saved
chat does not say that it is a group: for one, add `--as group-owner --channel telegram`. Looking
changes nothing: no message is stored, no model is asked, and a next-message choice is not used up.

## H076 — the model, effort and instructions of a conversation or a channel

Settings, edited in Admin → Settings (`PUT /api/admin/settings/{category}`). `/model`, `/reasoning` and
`/personality` are described in `docs/SESSION_COMMANDS.md`.

### `llm.chat_cloud_models` (default off)

**Turning it on lets messages leave this machine.** `/model`, a model sent with one message (the
composer, `nerva chat --model`), `llm.channel_overrides` and
`llm.agent_overrides` may then name a cloud model, and the messages of that conversation, channel
or agent go to that provider. Off, a
cloud choice is refused, also one made while it was on. It does not change `llm.cloud_fallback`
and does not get past `JARVIS_STRICT_LOCAL`, `llm.cloud_fallback=never`, the model allowlists or
the agents that only work locally. Safe mode forces it off.

A model that Ollama lists and runs in its own cloud follows this switch, `JARVIS_STRICT_LOCAL` and
the agents that only work locally in the same way, at each message. `llm.cloud_fallback` does not
stop it. A model saved under a name without `cloud` in it is known by Ollama's own list.

### `llm.channel_overrides` (default `{}`)

```json
{
  "telegram": {"provider": "ollama", "model": "qwen3:8b", "personality": "concise",
               "reasoning": "none", "system_prompt": "Answer in two sentences.",
               "skills": ["release-notes"], "verbosity": "quiet",
               "prefill": [{"role": "user", "content": "Are you open?"},
                           {"role": "assistant", "content": "Yes, until six."}]},
  "telegram:42": {"system_prompt": "This chat is about invoices."}
}
```

A key is a channel (`web`, `telegram`, …), one chat of it, or one forum topic of a Telegram chat
(`telegram:42:7`). The topic's fields come before its chat's and the chat's before its channel's,
field by field. `model` and `provider` go together. `streaming` (`true` or `false`) says whether a
reply there is written in place as it is produced; without it the verbosity and then
`channels.streaming_replies` decide. The instructions and the example
messages are added to each prompt of that channel and are never stored in a conversation. They
add to the agent's identity and rules and do not replace them. Text that reads as a prompt
injection is refused when you save. A value the hub cannot read holds every conversation to
local models until it is fixed.

**Personality, skills and verbosity of a place (H114).** Connect → Channels → **voice, skills and detail**
(`GET` and `PUT /api/admin/channels/profiles`) edits these three fields and leaves the others alone. It
shows for each channel, and for each chat and topic with a value of its own, what is in force, which place
or setting it comes from, and why a skill is not read. `/platform show telegram` says the same in a chat.
No message changes them. The owner's `/personality` in a conversation comes before them. `voice` is the
microphone of the hub itself; a spoken conversation on the page belongs to `web`.

- `skills`: up to three installed skills. The text of each goes with every message of that place to the
  model that answers, **a cloud model included, and also when a guest writes there**. `[]` means none,
  whatever the wider place has. The checks are those of any other load: a skill that is switched off
  there, held for review, too large or for another agent is left out, the message is still answered, and
  a Telegram chat of yours or the page names the reason once in each conversation since Nerva started
  (not for a skill of another agent).
- `verbosity`, for `telegram` and `web`: what stands beside an answer. `quiet` sends the answer whole, with
  no line while it is made, none about recalled memories and none about what was learned; what was
  learned is told in another place. `normal` leaves each of these to its own setting. `detailed` also names
  the tools of a long turn, the skills of the place, and each fact that was learned. What was learned is
  never told in a group, whatever is set there. A group reads the
  names of the tools only when the group itself or its topic is set to `detailed`. On `web` it changes the
  lines about skills and what was learned; the page always shows an answer as it is written. Requests for
  your approval, refusals, failures and warnings are shown at every level.
- Which comes first: a topic's `verbosity`, then the chat's `/verbose`, then the `verbosity` of the chat and
  of the channel. In the same place `streaming` comes before the verbosity, and a channel's entry in
  `display.platform_memory_notifications` before the channel's verbosity. With nothing set, a channel
  that can change or replace what it showed is `normal`, and one where everything stays as sent, or is
  spoken, gives the answer alone.

### `llm.agent_overrides` (default `{}`) — H260

```json
{
  "friday": {"provider": "ollama", "model": "qwen3:8b",
             "channels": {"telegram": {"enabled": false}, "job": {"provider": "ollama", "model": "qwen3:4b"}}}
}
```

One agent's own model and on/off switch, for every surface or for one under `channels`: `web`,
`telegram`, `voice`, `room`, `webhook`, `workflow`, `mcp`, `openai_api`, `job`, `subagent`,
`internal` (board tasks), `arena`, `heartbeat`, or another channel name. A pull request review that a
webhook starts needs the agent on for `webhook` and `subagent`, and runs on its `subagent` model. Set it in Agents → an agent → Settings, or with
`nerva agents config friday --surface telegram --disable`. Both show every surface with its value,
who set it and what it inherits. The change is used by the next turn and survives a restart.

- `agents.yaml` stays the baseline. A model that is not on the agent's `approved_models` is refused
  when you save it, and `approved_models` and `llm_policy` cannot be set here. If the approved list
  changes later, the agent's turns are refused until the model is changed.
- `frigga`, `ultron` and any agent whose `llm_policy` is `local` take no cloud model, `athena` takes
  no local one, and `howard` keeps his own. For the others a cloud model needs
  `llm.chat_cloud_models`, as above.
- Model order, narrowest first: next message, conversation, chat or topic, this agent on this
  surface, channel, this agent, hub-wide, Nerva's own routing. A scheduled job's own model wins
  over all of them. No other model answers in place of one that is down or has lost its approval:
  the message is refused with the reason. A workflow step, crew member, eval case, autonomous
  task, MCP call or `/v1` request counts that as a failure, a note is not rewritten with it, and
  no arena match is made from it.
- An agent that is off takes no message, handoff or heartbeat. A message, job, workflow step or
  webhook that names it is refused, not given to another agent, and no arena match is made with
  it. A message that would have reached it by topic goes to the other agents or to `jarvis`; if only `frigga`, `ultron`, `howard` or
  another local agent would have taken it, that turn is held to local models. `jarvis` cannot be
  turned off.
- A value the hub cannot read turns off every agent but `jarvis` and holds turns to local models
  until it is fixed. `nerva config unset llm.agent_overrides` clears it.
- `role` and `tier` (`CNS`, `BIZ`, `SEC`, `FND`) change only how the agent is listed.

### `memory.message_timestamps` (default off)

The model is shown when each message was sent, in the owner's time zone. The stored
conversation does not change.

## Variable names — `NERVA_<X>` and `JARVIS_<X>` are one variable (RB-2)

The product is Nerva; `jarvis-hub` is the engine's codename. Every hub variable on this
page named `JARVIS_<X>` is also read as **`NERVA_<X>`, the preferred spelling**.
`JARVIS_<X>` is the **deprecated** spelling and keeps working: an existing `.env`, unit
file or compose file needs no change. This page and the code keep the `JARVIS_` names;
`.env.example` uses `NERVA_`. Variables that were always `NERVA_*` (`NERVA_WORKSPACE*`,
`NERVA_PUBLIC_PROFILE`, `NERVA_HUB_URL`, …) have one spelling and are untouched.

- **Same variable, same effect.** `NERVA_HARDENED=1` hardens exactly as
  `JARVIS_HARDENED=1` does, from the process environment or from any `.env` file; a
  typo in `NERVA_CHANNEL_OPEN` is refused by the same parse check. The hub folds a
  `NERVA_<X>` onto `JARVIS_<X>` when it starts and as each `.env` file loads
  (`agents/core/env_alias.py`), so child processes, sandboxes and
  `/api/admin/env` see `JARVIS_<X>`, as before.
- **Layers are unchanged.** Process environment, then the repo `.env`, then the
  data-home `.env`: the first layer to set a variable wins, whichever spelling each
  used. A `.env` value never overrides a process value, and the names a `.env` cannot
  set (`JARVIS_HOME`, `JARVIS_APP_ROOT`, `JARVIS_MEMORY_DIR`, `JARVIS_PROFILE`,
  `JARVIS_MANAGED_DIR`) cannot be set there as `NERVA_<X>` either. One layer sits above
  all three: the administrator's managed `.env` (`NERVA_MANAGED_DIR`, default
  `/etc/nerva`), applied last with override — see "Settings an administrator pins" in
  `docs/INSTALL.md`.
- **One rule when both spellings are set in the same place** (the process environment,
  or one `.env` file) **to different values: the hub refuses to start** and names the
  variable (never a value). This holds for *every* hub variable — there is none for
  which one spelling "wins". Equal values are fine; an empty one yields to the other.
  The coordinator, the `nerva` command and the stdio MCP bridge apply the same rule.
- **Naming a variable works under either spelling too:** `--token-env NERVA_USER_TOKEN`,
  `NERVA_MCP_STDIO_ALLOWED_ENV=NERVA_HOME,NERVA_PROFILE` (the child receives
  `JARVIS_HOME` / `JARVIS_PROFILE`, exactly what the old spelling passes) and a
  `${NERVA_COMFYUI_URL}` / `${env:NERVA_COMFYUI_URL}` reference in a setting.
- **References in a `.env`.** `${NAME}` and `${NAME:-default}` resolve under either
  spelling of a hub variable, from the environment first and the file's earlier lines
  second, in every layer, and (as python-dotenv always did) in every value, quoted or
  not. For a `JARVIS_`-only file the values are exactly what they were, with two
  exceptions — things python-dotenv did silently that nobody meant, which now stop the
  start and name the variable (never a value):
  1. a **path-typed** variable built from a reference that nothing sets
     (`JARVIS_LOG_FILE=${LOGDIR}/hub.log` with no `LOGDIR` used to become `/hub.log`);
  2. a hub **credential** (the reviewed list `env_alias.CREDENTIALS`: the admin and user
     tokens, the audit, secret, token, backup, sync, signing and A2A keys, the bridge
     and integration tokens, and the `ROLE_*_KEY` / `VLM_KEY` family) whose value contains
     a reference that nothing sets (part of the token was dropped). If the `${` is part
     of the secret itself, set that variable in the process environment, or write its
     dollar sign as `${LITERAL_DOLLAR:-$}`.

  Everything else starts as before: a reference that is **defined** and blank, whatever
  it builds (`COMFY=` then `JARVIS_COMFYUI_URL=${COMFY}`, a feature switched off; `PREFIX=`
  then `JARVIS_LOG_FILE=${PREFIX}/var/log/hub.log`, an optional prefix), an address,
  allowlist, number or flag built from an unset reference (one warning names the
  variable), and any reference with a `:-default`. A path **written out** as the filesystem root (`JARVIS_FILE_ROOTS=/`)
  also starts, with one `[SECURITY]` line naming the variable; `nerva doctor` warns.
  The path-typed variables, by name: `HOME`, `USER_HOME`, `MEMORY_DIR`, `APP_ROOT`,
  `FILE_ROOTS`, `TERMINAL_LOCAL_ROOTS`, `MEDIA_ROOTS`, `KEY_DIR`, `EXEC_TEMP_DIR`,
  `FORGET_ARCHIVE_DIR`, `PLAYWRIGHT_DOWNLOAD_DIR`, `DRIVE_AI_DEST`, `EVAL_STORE`,
  `LOG_FILE`, `RUNTIME_LOG`, `RUNTIME_STATE`, `SUBAGENT_SPAWN_LOG`, `CA_BUNDLE`,
  `WASM_PYTHON`, `TERMINAL_SSH_KNOWN_HOSTS`.
- **Exit status.** One variable under both spellings in the **process environment** is
  exit status 78 from `serve.py` and from the coordinator: no restart can cure it, so
  both systemd units and the Windows service are told not to restart on it
  (`RestartPreventExitStatus=78`, `AppExit 78 Exit`) and the runtime supervisor does not
  respawn. A refusal that comes from a **`.env` file** (both spellings in the file, or
  one of the two lines above) is the ordinary failure status: the file may have been
  caught mid-save, or name a variable this service gets later, so the service manager
  tries again with its usual backoff. `scripts/token_recover.py` is never refused (it
  loads what is there and reports what the hub will refuse), and neither are the
  read-only diagnostics `nerva doctor`, `nerva completion`, `nerva logs`,
  `nerva config path` and `nerva config env-path`. Every other `nerva` verb — anything
  that writes a setting, deletes, uploads or talks to a hub with a token — refuses on a
  conflicting pair, naming the variable.
- **Seeing it.** `nerva doctor` (`config_sources`) marks each key still supplied under
  the old spelling, fails on a conflict or a reference to nothing, and warns on a path
  set to the filesystem root; `/api/admin/env/sources`
  reports `spelling`, `preferred` and `deprecated` per hub variable.

### Variables a launcher pins — override these as `JARVIS_<X>`

A launcher that sets a variable itself puts it in the process environment under the
`JARVIS_` spelling. If you then set `NERVA_<X>` for the same variable in that environment
(`docker run -e`, a compose `environment:` or `env_file:`, a systemd `EnvironmentFile`),
the hub sees one variable with two values and refuses to start; the message says that
one of the two may be the launcher's. **Override a pinned variable under the spelling
the launcher uses, or change the launcher's own line.** How to override depends on the
launcher: with `docker run`, `-e JARVIS_PORT=…` replaces the image's value; in a systemd
`EnvironmentFile`, a `JARVIS_PORT=…` line replaces the unit's `Environment=` value; under
**compose, `environment:` beats `env_file:`, so a line in `.env` changes nothing — edit
the compose file's own line.**

| Launcher | Pins (always) |
|---|---|
| `Dockerfile` | `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_HOME` |
| `docker-compose.yml` (hub) | `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_HOME` |
| `docker-compose.yml` (runtime) | `JARVIS_HOME` |
| `docker-compose.quickstart.yml` | `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_HOME` |
| `docker-compose.windows.yml` | `JARVIS_HOST` (`0.0.0.0` inside the container, published on the host's 127.0.0.1 only; the hub then refuses to start without a token), `JARVIS_PORT`, `JARVIS_HOME` |
| `deploy/systemd/jarvis-hub.service` | `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_SHUTDOWN_TIMEOUT`, `JARVIS_HOME` |
| `deploy/systemd/jarvis-runtime.service` | `JARVIS_HOME`, `JARVIS_RUNTIME_LOG`, `JARVIS_RUNTIME_STATE` |
| `deploy/windows/install-service.ps1` | `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_SHUTDOWN_TIMEOUT`, `JARVIS_HOME` (script parameters) |

`start.sh` and `START.bat` only *default* a variable when it is not set
(`JARVIS_HUD=v2`), and they look at both spellings
first, so a `NERVA_HUD` of yours is never turned into a
conflict. Two pins were removed because they only restated the code's default
(`JARVIS_HUD=v2` in the image and the quickstart compose file, `JARVIS_LOG_LEVEL=info`
in the hub unit): those two can be set under either spelling everywhere.

Names that stay `JARVIS_`-only because nothing in the hub reads them through the alias: the
`$JARVIS_ADMIN_TOKEN` / `$JARVIS_USER_TOKEN` shell variables in the generated API sweep
snippets (`scripts/gen_api_sweep.py`, text for a human to paste).

## What each variable is for — `nerva config env` (H264)

`nerva config env` lists every variable that configures Nerva, set or unset, and never a value.
That is the hub's own variables, the provider keys and account tokens, the Workspace's
settings, and what the command line, the desktop app, the installers and the container read.
Each one shows:

- what holds while it is unset: a default (`default 60`), or a sentence when there is no single
  value (`none: no cap`, `computed: <data root>/logs/jarvis.log …`). A key never shows one;
- what it is for;
- its type: `flag`, `int`, `float`, `text`, `choice`, `url`, `path`, `paths`, `list`, `json`,
  `int_map` or `credential`;
- what it applies to: the part of Nerva and the condition under which it does anything, the
  systems when it does not work on all of them, when a change takes effect, and where it is
  set when a `.env` file is not the place.

`--json` gives the same fields. `nerva config get NAME --explain` shows them for one variable.
The members of the families whose names are built at run time (`NERVA_ROLE_*`, `NERVA_VLM_*`,
`NERVA_TERMINAL_SSH_*`) are listed too, and so is the list of several keys a cloud provider
takes under its key's name plus `S` (`OPENAI_API_KEYS`).
`nerva config check` and `nerva doctor` use the same list to name a `NERVA_` or `JARVIS_`
variable set in a `.env` file that nothing reads.

The list is `agents/core/env_registry.json`, which `python scripts/gen_env_registry.py` writes.
It measures what it can: the names from the code, `.env.example`, the start scripts, the
container and the desktop app; the type and default from the typed reads; whether a running hub
takes a change from `owner_config`; whether a `.env` file can set it from `env_provenance`.
The rest is reviewed by hand in `scripts/env_registry_reviewed.py`: `DECLARED` (type and
default), `AREAS` (what a variable applies to), `FAMILY_PURPOSES`, and `NOT_PUBLIC` (names the
code reads that configure nothing here, such as `PATH`, each with the reason).

A purpose comes from the comment above the name in `.env.example`, else from this page: the
paragraph under a heading that names the variable (under a heading that names several, only
the first gets the paragraph) or a table row's purpose column, never its `Default` column.
A cloud model provider key gets its sentence from `agents/core/llm/hermes_provider_table.py`,
which lists the providers that read it. A reviewed sentence in `scripts/gen_env_registry.py`
wins over all of these: `PURPOSES` for hub variables and `OTHER_PURPOSES` for the other names.

**When you add a variable**, the generator stops and names it until it has an area, a purpose
and, when its read does not show them, a type and default. It also stops when a declared variable
is no longer read, and when a declaration does not fit a read of it: another type, or a value the
read falls back to that is not the declared one (`one read falls back to 120, not 60`) or that the
sentence does not name. It sees a value written in the same file as the read, as the read's second
argument or behind an `or`; a second read that only asks whether the variable is set does not
count. A literal default it cannot see that way has to be held against its real reader in
`tests/test_h264_env_declarations.py`, which fails until it is.

It cannot judge two things. Whether a sentence is true beyond that value: read it in
`nerva config env`; `tests/test_h264_env_registry.py` checks only that no two variables share a
purpose, that each has at least four words and that none opens with another variable's name.
And a name the code puts together from pieces, or takes from a table and that does not
start with `NERVA_`: put it on `ALSO_READ` yourself, with the file that holds it. The provider
profiles, the Integrations, Channels and `nerva config set` tables, and the settings adopted
Hermes code may read (`agents/vendor/hermes_compat/os_env.py`) are read, so their names need
nothing.

## Updating the hub (H624)

| Variable | Default | What it changes |
| --- | --- | --- |
| `JARVIS_UPDATE_VERIFY_SECONDS` | `180` (minimum 10) | How long the restarted hub waits for its own `/readyz`, the target commit and the target version before it rolls the update back. |
| `JARVIS_UPDATE_MAX_BOOTS` | `3` | How many starts of an unverified update `serve.py` allows before it rolls the checkout back without the new code. |

Trust (which keys or commit an update may apply) is not an environment variable: it is pinned by an
approval card (`nerva update trust`) and kept under `<data root>/update/`.

## Safety-posture flags: what a value Nerva cannot read does (H274)

Every switch below changes what Nerva may do without asking you, who can reach it, what
leaves the machine, or which protection applies. Each is read through one parser
(`env_config.env_flag`): `1`/`true`/`yes`/`on` and `0`/`false`/`no`/`off` (any case;
`disable`/`disabled` also mean off), and unset or blank means the default. Each `NERVA_<X>`
spelling is the same variable as `JARVIS_<X>`.

A value Nerva cannot read — `JARVIS_HARDENED=ture`, `JARVIS_HOOKS=of` — never guesses:

- When the default **is** the safe position, the flag stays there. A typo in
  `JARVIS_ALLOW_INSECURE_BIND` cannot open the bind, and a typo in `JARVIS_STRICT_EGRESS`
  cannot relax egress.
- When the default is **not** the safe position, the hub **refuses to start**. That covers a
  protection you switch on, such as `JARVIS_HARDENED`, and a kill switch that ships on, such
  as `JARVIS_HOOKS`. Falling back would quietly leave the wider posture, so the refusal
  names the variable as you spelled it, never its value, and says what the fallback would
  have cost. It exits with status 78, so a service manager does not restart it in a loop.
  Fix the spelling and start again.

The two front-door flags (`JARVIS_CHANNEL_PAIRING`, `JARVIS_CHANNEL_OPEN`) refuse an
unreadable value whichever way it points.

| Flag | What the other position costs | Default | Safe position | A value Nerva cannot read |
|---|---|---|---|---|
| `JARVIS_HARDENED` | Off runs without the hardened profile: no required audit key, and the strict-egress and mutating-MCP overrides lift | off | on | refuses to start |
| `JARVIS_STRICT_LOCAL` | Off lets requests reach cloud models | off | on | refuses to start |
| `JARVIS_REQUIRE_SIGNED_SKILLS` | Off accepts skills that carry no valid signature | off | on | refuses to start |
| `JARVIS_REQUIRE_REVIEWED_SKILLS` | Off installs marketplace skills nobody moderated | off | on | refuses to start |
| `JARVIS_PLUGIN_LEAST_PRIVILEGE` | Off lets external-write plugins act for every agent they declare, without your grant (`JARVIS_PLUGIN_GRANTS`) | off | on | refuses to start |
| `JARVIS_SAFE_MODE` | Off loads the added skills, MCP servers and extensions that safe mode leaves out | off | on | refuses to start |
| `JARVIS_PERMISSION_LEDGER` | Off lets a first contact with an app, site, device, file root or terminal target pass without asking | off | on | refuses to start |
| `NERVA_PUBLIC_PROFILE` | Off is the private install, which seeds the owner's personal knowledge graph | off | on | refuses to start |
| `JARVIS_CHANNEL_PAIRING` | Off answers every sender who finds the chat bot | on | on | refuses to start |
| `JARVIS_STRICT_EGRESS` | Off relaxes the outbound host checks on plugin and model traffic (`JARVIS_HARDENED` forces it on) | on | on | stays on |
| `JARVIS_STRICT_MODELS` | Off only warns when routing picks a model outside an agent's approved list | on | on | stays on |
| `JARVIS_LOG_REDACTION` | Off writes secrets that reach a log line unmasked | on | on | stays on |
| `TELEGRAM_GROUP_REQUIRE_MENTION` | Off lets anybody the bot hears in a group start a turn without addressing it | on | on | stays on |
| `JARVIS_LSP_REQUIRE_SANDBOX` | Off starts language servers without the sandbox | on | on | stays on |
| `JARVIS_MCP_STDIO_ENV_BASELINE` | Off hands every stdio MCP server the hub's whole environment, keys included | on | on | stays on |
| `JARVIS_HOOKS` | On runs the owner's event hooks, commands included | on | off | refuses to start |
| `JARVIS_LSP` | On starts third-party language servers after file writes in trusted workspaces | on | off | refuses to start |
| `JARVIS_BROWSER_BROKER_ALLOW_LOOPBACK_HTTP` | On accepts browser artifact transfers over plain HTTP from loopback | on | off | refuses to start |
| `DEV_MODE` | On serves developer-only routes | off | off | stays off |
| `JARVIS_ALLOW_INSECURE_BIND` | On accepts a network bind with no token | off | off | stays off |
| `JARVIS_ALLOW_INSECURE_SIGNIN` | On allows browser sign-in over plain HTTP from the network, for the owner and for Nerva Workspace | off | off | stays off |
| `JARVIS_DISABLE_CSP` | On serves the HUD without its Content-Security-Policy | off | off | stays off |
| `JARVIS_METRICS_ALLOW_ANY_HOST` | On answers `/metrics` under any Host name | off | off | stays off |
| `JARVIS_CHANNEL_OPEN` | On lets a chat bot with no allowlist and pairing off answer anyone | off | off | refuses to start |
| `TELEGRAM_GROUP_OBSERVE` | On records what people in a group say to each other as context | off | off | stays off |
| `JARVIS_A2A_ENABLED` | On opens the agent-to-agent endpoint | off | off | stays off |
| `JARVIS_ROOM_PEERS` | On accepts room members who live on other machines | off | off | stays off |
| `JARVIS_ROOM_PEERS_ALLOW_HTTP` | On talks to room peers over plain HTTP | off | off | stays off |
| `NERVA_WORKSPACE` | On serves the Nerva Workspace sign-in and API | off | off | stays off |
| `JARVIS_ACTION_KERNEL` | On lets granted reversible actions run without waiting in the inbox | off | off | stays off |
| `JARVIS_SMART_APPROVALS` | On lets a model reviewer approve calls for you | off | off | stays off |
| `JARVIS_UNIFIED_ACTION_API` | On arms house, media and desktop actions | off | off | stays off |
| `JARVIS_COMPANY_MODE` | On works an approved goal across turns and restarts | off | off | stays off |
| `JARVIS_FILE_TOOLS` | On lets the model read your files and, after approval, change them inside the roots | off | off | stays off |
| `JARVIS_TERMINAL_TARGETS` | On arms the `terminal_run` tool | off | off | stays off |
| `JARVIS_TERMINAL_LOCAL_HOST` | On runs approved commands on this machine | off | off | stays off |
| `JARVIS_TERMINAL_SSH_HOST` | On runs approved commands on SSH hosts | off | off | stays off |
| `JARVIS_DESKTOP_HOST` | On lets the desktop operator drive this machine's desktop | off | off | stays off |
| `JARVIS_DESKTOP_ISOLATED` | On declares the desktop isolated, the second key for host desktop control | off | off | stays off |
| `JARVIS_PLAYWRIGHT_HOST` | On runs the browser operator on this machine | off | off | stays off |
| `JARVIS_BROWSER_ALLOW_PRIVATE_URLS` | On lets governed browsing reach LAN and loopback addresses | off | off | stays off |
| `JARVIS_PROXY_RESOLVES` | On lets a name through to the proxy that this computer cannot look up, wherever it leads | off | off | stays off |
| `JARVIS_VOICE_COMMANDS` | On runs owner-approved voice command programs | off | off | stays off |
| `JARVIS_MEDIA_DIRECTOR` | On gives the model gated tools that play media or speak on house devices | off | off | stays off |
| `JARVIS_MCP_AUTOCONNECT` | On starts every saved MCP server, at boot or at its first use | off | off | stays off |
| `JARVIS_MCP_HTTP_CLIENT` | On connects to remote MCP endpoints over HTTP | off | off | stays off |
| `JARVIS_MCP_ROUTE_TOOLS` | On lets MCP clients read hub state through its read-only routes | off | off | stays off |
| `JARVIS_MCP_MUTATING_TOOLS` | On, with the route tools, lets MCP clients call hub routes that change things (`JARVIS_HARDENED` keeps them off) | off | off | stays off |
| `JARVIS_HERMES_ENABLED` | On runs the Hermes agent runtime beside the hub | off | off | stays off |
| `JARVIS_PROVIDER_PLUGINS` | On lets signed model-provider packages be installed | off | off | stays off |
| `JARVIS_MODEL_PULL` | On lets onboarding download models | off | off | stays off |
| `JARVIS_OS_ALLOW_HARDLINKS` | On lets the Jarvis OS vault reader open hard links | off | off | stays off |
| `JARVIS_PASSIVE_CAPTURE` | On feeds clipboard, browser and file context into memory | off | off | stays off |
| `JARVIS_FAULT_INJECT` | On lets the test harness patch network, disk and clock calls in the running hub | off | off | stays off |
| `JARVIS_WRITEBACK_LIVE` | On performs real writes to Notion, GitHub, calendars and the like after approval | off | off | stays off |
| `JARVIS_SOCIAL_LIVE` | On posts to social accounts after approval | off | off | stays off |
| `JARVIS_CALL_LIVE` | On places real phone calls after approval | off | off | stays off |
| `JARVIS_E2E_SYNC` | On syncs encrypted configuration and skills with your other devices | off | off | stays off |
| `JARVIS_ORACLE_WATCH` | On polls a GitHub repository every 30 seconds | off | off | stays off |
| `JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE` | On sends queued approvals to a remote judge model | off | off | stays off |
| `JARVIS_ROLE_VIDEO_ALLOW_REMOTE` | On sends video to a remote model | off | off | stays off |
| `NERVA_CODEX_IMAGE_OAUTH_ENABLED` | On sends image prompts to the Codex image service with the OAuth token set in the environment; a sign-in saved on the Integrations page needs no switch, and off keeps that one off too | off | off | stays off |

The list is in code as `boot_guards.POSTURE_FLAGS`. `tests/test_h274_posture_flags.py` keeps
it honest. It reads every boolean flag read in `agents/` and `serve.py` and fails when a read
passes a default other than the one declared here. It also fails when a boolean flag is
neither in this table nor on its list of switches that change no posture, or when this
table and the list disagree.

This table is the last section on purpose. Where `.env.example` says nothing about a variable,
`scripts/gen_env_registry.py` describes it with the first entry in this file that names it, so
the sections above keep their descriptions, and this table's second column is used only for a
flag nothing else describes.

### Lists, numbers and modes

These settings change the posture too, but are not on/off switches. The last column says what a
value Nerva cannot read does:

- **refuses to start**: reading on would drop a limit you wrote (a blocked site, a rate cap, a
  pattern to mask) or trust something nobody named. The refusal names the variable as you
  spelled it, never its value. It says which entry is wrong when there are several, and exits with status 78.
  Correct the value or remove the variable.
- **allows less**: the unreadable entry, or the whole list, grants nothing. The tool it opens
  stays closed or answers with a refusal.
- **keeps the default**: the shipped value applies.

| Setting | What is at stake | Unset | A value Nerva cannot read |
|---|---|---|---|
| **`JARVIS_WEB_BLOCKED_DOMAINS`** | An entry that names no host blocks nothing, so the site stays reachable | Nothing blocked | refuses to start |
| **`JARVIS_SCANNER_EXTRA_PATTERNS`** | A pattern that is dropped leaves your own secret format unmasked | Built-in patterns only | refuses to start |
| **`JARVIS_LSP_DISABLED`** | An unknown server id leaves the language server you meant running | None disabled | refuses to start |
| **`JARVIS_CHANNEL_SEND_RATE`** | Without the cap an outbound channel message flood is not held back | No cap | refuses to start |
| **`JARVIS_CHANNEL_SEND_RATES`** | A skipped entry leaves that channel without its own cap | The global cap | refuses to start |
| **`JARVIS_BUDGET_MAX_TOKENS`** | Without the cap a run may spend any number of tokens | No cap | refuses to start |
| **`JARVIS_BUDGET_MAX_WALL_SECONDS`** | Without the cap a run may last any time | No cap | refuses to start |
| **`JARVIS_BUDGET_MAX_DEPTH`** | Without the cap sub-agents may nest to any depth | No cap | refuses to start |
| **`JARVIS_CSP`** | A browser ignores a policy it cannot read, so the HUD would run without one | The built-in policy | refuses to start |
| **`JARVIS_FILE_WRITE_ROOTS`** | A list that names no folder would let the file tools write wherever they may read | Writes follow the file roots | refuses to start |
| **`TELEGRAM_ALLOWED_CHAT_IDS`** | A list that names no chat would let the bot answer in every group | Any group the bot is in | refuses to start |
| **`TELEGRAM_GROUP_ALLOWED_USER_IDS`** | A list that names nobody would let the bot hear every known sender in a group | Every paired or listed sender | refuses to start |
| **`JARVIS_TASK_MEDIATION`** | Off runs queued tasks without the signed record that shows tampering | Off | refuses to start |
| **`NERVA_WORKSPACE_SSO_HEADER`** | With the shared secret, a trusted proxy names the person who signs in through this header | No single sign-on | allows less |
| **`NERVA_WORKSPACE_COOKIE_SECURE`** | Off lets a browser send the Workspace session over plain http | Auto: on over https | keeps the default |
| **`NERVA_WORKSPACE_SESSION_IDLE_HOURS`** | A longer time keeps a stolen Workspace session useful for longer | 12 | keeps the default |
| **`NERVA_WORKSPACE_SESSION_MAX_DAYS`** | A longer time keeps a stolen Workspace session useful for longer | 7 | keeps the default |
| **`JARVIS_OLLAMA_URL`** | The machine at this address reads what is sent to the model | The llm.ollama_url setting | allows less |
| **`JARVIS_LM_STUDIO_URL`** | The machine at this address reads what is sent to the model | The llm.lm_studio_url setting | allows less |
| **`EMBED_BASE_URL`** | The machine at this address reads each memory it indexes | LM Studio on this machine | allows less |
| **`OLLAMA_HOST`** | With EMBED_BACKEND=ollama the machine at this address reads each memory it indexes | Ollama on this machine | allows less |
| **`JARVIS_ROLE_VISION_PROVIDER`** | A cloud provider named here receives the pictures you ask about | The JARVIS_VLM_* settings | allows less |
| **`JARVIS_TRUSTED_PROXIES`** | A listed peer decides which client address Nerva believes | No proxy | refuses to start |
| **`JARVIS_ALLOWED_HOSTS`** | A listed name is reachable from any page that resolves it to this machine | Loopback, IP addresses and the bind host | refuses to start |
| **`JARVIS_CA_BUNDLE`** | Every authority in the file can vouch for any server Nerva talks to | The system's certificates | refuses to start |
| **`JARVIS_PROXY`** | This proxy sees each site Nerva asks for, and all of the traffic when it signs with an authority of JARVIS_CA_BUNDLE | The proxy this computer declares, else none | allows less |
| **`JARVIS_NO_PROXY`** | What is listed here goes past the proxy | This computer and the home network | allows less |
| **`JARVIS_HOST`** | An address other than loopback puts the hub on the network | 127.0.0.1 | refuses to start |
| **`JARVIS_A2A_HOST`** | With an allowed peer, other computers can reach the agent-to-agent endpoint at this address | This computer only | allows less |
| **`JARVIS_A2A_PORT`** | Without a port of its own, a peer let in from the network connects to the port of the whole hub | The hub's own port | allows less |
| **`JARVIS_TRUSTED_PROXY`** | The older on/off form: on believes the client address a proxy on this machine names | Off | allows less |
| **`JARVIS_CORS_ORIGINS`** | A listed site can call the hub from a browser that is signed in | Same origin only | allows less |
| **`JARVIS_TLS_INSECURE_TARGETS`** | A named model server is talked to without checking its certificate | None | allows less |
| **`JARVIS_RATE_LIMIT`** | 0 lifts the limit that slows down guessing a sign-in from the network | 120 a minute | keeps the default |
| **`JARVIS_FILE_ROOTS`** | Each folder is readable to the model, and writable after approval | The workspace folder | allows less |
| **`JARVIS_FILE_BROWSER_DIRS`** | Each folder is open to the HUD file browser | Nerva's own workspace, outputs and reports folders | allows less |
| **`JARVIS_TERMINAL_LOCAL_ROOTS`** | Each folder is a place approved commands may run in, and a relative one would be read against the folder the hub was started from | The workspace folder | refuses to start |
| **`JARVIS_TERMINAL_SSH_HOSTS`** | Each entry is a machine approved commands may run on | None | allows less |
| **`JARVIS_TERMINAL_SSH_KNOWN_HOSTS`** | Each key in the file is a machine Nerva accepts as genuine | No host trusted | allows less |
| **`JARVIS_BROWSER_ALLOWED_DOMAINS`** | Each site is open to the browser operator | None, so the browser operator is off | allows less |
| **`JARVIS_MEDIA_ROOTS`** | Each folder is playable by the media director | None | allows less |
| **`JARVIS_MEDIA_URL_ALLOWLIST`** | Each site is one media may be streamed from | None | allows less |
| **`JARVIS_MEDIA_DELIVERY_DIRS`** | Files in each folder can be sent out through a chat channel | The hub's own output folders | allows less |
| **`JARVIS_OS_VAULT_INCLUDE`** | Each folder is indexed for the /os interface | The whole vault | allows less |
| **`JARVIS_OS_VAULT_EXCLUDE`** | A folder left out of the list is indexed for the /os interface | Nothing left out | allows less |
| **`AUTONOMY_OWNER_CHAT_ID`** | Approval cards and reports go to this Telegram chat, whose owner may answer them | The autonomy.owner_chat_id setting | allows less |
| **`JARVIS_OIDC_OWNER`** | Whoever signs in with one of these accounts at your identity provider is the hub's owner | Nobody | allows less |
| **`TELEGRAM_ALLOWED_USER_IDS`** | Each id is answered as you, without pairing | Nobody, so pairing decides | allows less |
| **`JARVIS_PLUGIN_GRANTS`** | Each pair lets an agent use a plugin that writes outside the machine | None | allows less |
| **`JARVIS_MCP_STDIO_ALLOWED_ENV`** | Each name hands that host variable to every stdio MCP server | None | allows less |
| **`JARVIS_ACP_MCP_TRUST`** | Full offers the changing tools of a server an editor brings, as approval cards | Read-only | keeps the default |
| **`JARVIS_SMART_APPROVAL_DENY`** | Each pattern is a command no reviewer may let through | None | allows less |
| **`JARVIS_SMART_APPROVAL_POLICY`** | The text is trusted by the model that may approve commands for you | None | allows less |
| **`JARVIS_SMART_APPROVAL_TOOLS`** | Each name is a kind of request the model reviewer may approve for you | terminal_run | allows less |
| **`JARVIS_SMART_DENIAL_BREAKER_THRESHOLD`** | 0 stops the warning after repeated refusals | 3 | keeps the default |
| **`JARVIS_MCP_SAMPLING_DAILY_TOKENS`** | More lets MCP servers spend more of your model's time | 20000 | keeps the default |
| **`JARVIS_WEB_PROVIDER_TIER`** | Any lets a search go to a paid provider | Any | allows less |
| **`JARVIS_WEB_RESCUE`** | On sends a failed search to a second provider | On when the provider is chosen for you | allows less |
| **`JARVIS_MANAGED`** | Set, the configuration can only be changed by whoever manages the machine | Not managed | allows less |

A folder that does not exist is not a mistake Nerva can tell from a disk that is not mounted
yet, so it is not refused: nothing can be reached under it. In the same way an entry that reads
correctly but is not what you meant (`exmaple.com`) blocks `exmaple.com`. The other CA variables
(`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `SSL_CERT_DIR`) are checked at start
like `JARVIS_CA_BUNDLE`.

Keys and tokens are not in the table, and neither is the choice of a model or a service for each
other job (`JARVIS_ROLE_*`, `JARVIS_VLM_*`, `JARVIS_WEB_BACKEND`, a provider's own `*_BASE_URL`, `QDRANT_URL`,
`NEO4J_URL`): what you name there receives the text of that job.

The list is in code as `boot_guards.POSTURE_VALUES`. `tests/test_h274_posture_values.py` gives
each one's real reader values it cannot read, and fails when this table and the list disagree
or when a `JARVIS_`, `NERVA_`, `TELEGRAM_` or `AUTONOMY_` variable in the code whose name says it
limits, allows or trusts something is in neither list.

### Switches Nerva does not have

There is no variable that skips approvals, approves an event hook without its card
(`docs/HOOKS.md`) or lets the file tools write outside their roots. A `file_patch` whose old text
is no longer in the file is refused, and nothing turns that off. Project rule files
(`AGENTS.md`, `CLAUDE.md`, `.cursorrules`) are left out with the setting
`llm.project_context_files`, not with a variable.

Runtime settings such as `security.*` and `llm.*` live in the settings store, not the
environment. Each is checked when it is written, and a value of the wrong type or outside its
choices is refused with 422 and changes nothing.
