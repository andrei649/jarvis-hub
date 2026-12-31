# `nerva` and the Hermes command families

For people who know the `hermes` command line: which of its command families `nerva` has, which it
does not have, and what to use instead.

The Hermes list is the 72 top-level commands of version v2026.8.31, as the
[frozen inventory](research/hermes-inventory-v2026.8.31/01-cli-a.md) records them from the program's own help.
Families that Hermes added later are not on this page. `tests/test_cli_command_families.py` compares the page with the inventory
and with the live command tree: a family that is on no list, a command listed as missing that exists, and a
replacement that does not exist all fail it.

## How to start it

| Entry point | What it is |
|---|---|
| `python scripts/nerva.py` | the whole command tree; the guides write it as `nerva` |
| `python -m agents.cli.nerva` | the same tree, from the checkout |
| `python agents/run.py` | an older chat loop in the terminal that runs without a hub |

`nerva chat -z "QUESTION"` is the one-shot form (`hermes -z`). Standard output holds the answer and nothing
else; every diagnostic goes to standard error. Unlike Hermes it approves nothing by itself: a turn that
queues an action prints no answer and exits 1, and the action waits for `nerva approvals list`.

## In both

`acp`, `approvals`, `auth`, `backup`, `browser`, `chat`, `checkpoints`, `completion`, `config`, `curator`, `desktop`,
`doctor`, `hooks`, `import`, `insights`, `journey`, `kanban`, `learning`, `logs`, `lsp`, `mcp`, `memory`,
`memory-graph`, `moa`, `model`, `monitoring`, `pairing`, `pets`, `plugins`, `portal`, `profile`, `project`, `prompt-size`, `secrets`,
`security`, `send`, `sessions`, `setup`, `skills`, `skin`, `status`, `sync`, `tools`, `uninstall`, `update`, `webhook`

A shared name does not promise every action below it. `nerva FAMILY --help` lists what is there, and the
[capability list](HERMES_CAPABILITIES.md#area-cli) records what is still missing. Seven of these names do
another job:

| Family | In Hermes | In Nerva | For the Hermes job |
|---|---|---|---|
| `browser` | closes the owner's own browser and copies its signed-in profile | lends approved plans a browser with a profile of its own, or one you started for that | nothing: Nerva never opens your own profile |
| `desktop` | builds and opens the desktop app | opens the installed desktop app; with an action behind it, goes through the permissions for controlling this desktop | build the app yourself: [desktop host](../desktop/README.md) |
| `import` | restores a backup archive | brings skills, persona, memory and tokens from another agent | `nerva backup restore BACKUP` |
| `monitoring` | shows an export of health data to a collector | shows whether the hub's own measurements are being kept, on this computer | nothing: Nerva exports none |
| `plugins` | loads third-party plugin code into the agent's own process | lists what every shipped plugin, extension and UI plugin may do, reviews what an update added, and switches shipped or UI plugins on or off | `nerva extensions show` for extensions (installed and run in a sandbox, never in the host process) |
| `portal` | signs in to the provider and sends tools through its hosted gateway | lets your account there answer chats, where you chose it and after you agreed | nothing: no tool goes through a hosted gateway |
| `tools` | switches tool groups per platform | shows what the tool loop just did | `nerva inspect jarvis --section tools` shows what an agent is offered; the setting `llm.platform_toolsets` chooses the tool groups of scheduled jobs |

## Not in Nerva

| Family | Why | Use instead |
|---|---|---|
| `bundles` | The commands sit under skills. | `nerva skills bundles list` |
| `claw` | One command imports from every supported agent. | `nerva import plan --from openclaw`, then `nerva import apply --from openclaw` and `nerva import cleanup --from openclaw` |
| `computer-use` | Nerva has its own desktop driver, so there is no foreign one to install. | `nerva desktop status`, `nerva desktop setup` |
| `console` | There is no second prompt with a shorter command list. | `nerva chat -i`, where the owner's slash commands work, and `nerva completion bash` for the shell |
| `cron` | Another name. | `nerva jobs list` |
| `dashboard` | The hub serves the web interface itself. | `nerva hub start`, `nerva hub status` and `nerva hub stop`; `python serve.py` keeps it in the terminal |
| `debug` | Nerva never uploads a report. | `nerva support bundle`, or `/debug` in a chat |
| `dump` | The same report as above. | `nerva support bundle` |
| `egress` | Nerva has no proxy that intercepts encrypted traffic. The hub checks its own outgoing requests. | `/egress` in a chat shows the state; the rules are in [EGRESS_INVARIANTS.md](EGRESS_INVARIANTS.md) |
| `fallback` | The commands sit under settings. | `nerva config fallbacks list` |
| `gateway` | The hub runs the Telegram channel and the scheduler itself; there is no separate gateway process. | `python serve.py`, `nerva service install --now` to start it with your sign-in, `nerva service status`, `start`, `stop` and `list`, `nerva pairing list` for who may write |
| `gui` | A second name for the desktop app in Hermes. | See `desktop` above. |
| `import-agent` | One command imports from every supported agent. | `nerva import plan --from claude-code` or `nerva import plan --from codex` |
| `login` | Deprecated in Hermes too. | `nerva auth nous login`; keys of other providers go into **Integrations** in the HUD |
| `logout` | It sits under the account it ends. | `nerva auth nous logout`; other keys are removed in **Integrations** in the HUD |
| `migrate` | The commands sit under settings. | `nerva config migrate` |
| `pause` | Another name. | `nerva estop engage` |
| `peer` | Another name. The owner of the other hub decides about each task. | `nerva peers ask home "…"`; `nerva rooms status` for rooms shared by two hubs |
| `proxy` | Nerva does not lend the owner's provider accounts to other programs. | Other programs can talk to Nerva: [OPENAI_COMPATIBLE_API.md](OPENAI_COMPATIBLE_API.md) |
| `resume` | Another name. | `nerva estop resume` |
| `serve` | The hub is started by its own script. | `python serve.py`, or `nerva profile start demo --port 8081` for a named profile |
| `slack` | Telegram is the only messaging platform. | Nothing. |
| `verify` | It runs as part of a conversation about the project. | `/verify` in a chat |
| `whatsapp` | Telegram is the only messaging platform. | Nothing. |
| `whatsapp-cloud` | Telegram is the only messaging platform. | Nothing. |
| `worktree` | It runs as part of a conversation about the project. | `nerva chat -w NAME` starts one in a tree; `/worktree` in a chat |

Hermes plugins can add families of their own (`hermes honcho`, `hermes meet`, `hermes photon`,
`hermes teams-pipeline`). Nerva has none of these. An extension can add a chat command, never a `nerva` command.

## Only in Nerva

| Family | What it does |
|---|---|
| `accounts` | connects a Google or Spotify account, tests it, and ends the sign-in |
| `agents` | lists, creates, renames and retires agents |
| `backends` | shows who does each kind of work (search memory, web search, pictures, videos, speech, browser, long conversations) and what else could |
| `channels` | connects the Telegram bot and tests it |
| `company` | reads the work runs and lets a parked one go |
| `estop` | engages and lifts the emergency stop |
| `extensions` | checks, installs and activates extensions |
| `goal` | proposes a goal for a work run |
| `hub` | starts, stops and reads the hub that runs on this data folder, and shows its log |
| `inspect` | shows what an agent can do right now |
| `jobs` | manages scheduled jobs |
| `kernel` | explains what the Action Kernel would decide |
| `limits` | shows what one answer may spend: time, model turns, money, tries and sub-agents |
| `outside` | gives a task to a coding agent that is not Nerva's, on a copy of the project |
| `peers` | asks other agents, and decides what they ask of this hub |
| `processes` | reads, stops and restarts the programs that an approved command left running |
| `provider` | manages the owner's own compatible endpoint |
| `rooms` | shares tools between two hubs |
| `service` | starts the hub with the computer |
| `support` | writes a diagnostic report without secrets |
| `todo` | shows the agent's current task list |
| `traces` | lists what each kept turn did and cost, and writes the turns to an OpenTelemetry file |
| `trial` | records a daily-use trial |
| `usage` | shows what cloud models cost and sets the daily limit |
