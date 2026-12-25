# Where every setting and secret lives

This page is printed by `nerva config map`; `nerva config effective` shows what is in force in one profile, and `nerva config get NAME --explain` one value with every source that has a say. `<data root>`, `<data home>` and `<install>` are folders: `nerva config path` and `nerva config env-path` name them on this computer. The managed folder exists only when an administrator made one.

## Which file the agent reads when

Where several places are named, the first one that exists is used.

| File | Where | What it holds | Who writes it | When the agent reads it |
|---|---|---|---|---|
| Behaviour contract (IDENTITY.md) | `<data home>/souls/IDENTITY.local.md`, else `<install>/agents/_identity/IDENTITY.local.md`, else `<install>/agents/_identity/IDENTITY.md` | how every agent answers: length, honesty, what not to do | you (the `.local.md`); the build ships the other | at start, at the top of every agent's system prompt; again when a long conversation is compacted |
| Persona (SOUL.md) | `<data home>/souls/<agent>/SOUL.local.md`, else `<install>/agents/<agent>/SOUL.local.md`, else `<install>/agents/<agent>/SOUL.md` | who one agent is, its rules and its skills | you, in the persona editor of the HUD (it keeps every version) or in the file | at start, under the contract; at once after a save in the editor; a hand edit when a long conversation is compacted, or at the next start |
| Routine (HEARTBEAT.md) | `<data home>/souls/<agent>/HEARTBEAT.local.md`, else `<install>/agents/<agent>/HEARTBEAT.local.md`, else `<install>/agents/<agent>/HEARTBEAT.md` | when an agent wakes by itself, and its checklist | you, in the file | at start; the checklist is given to the agent on each scheduled run |
| Style presets | `<data root>/personalities/<name>.md`; the choices in `<data root>/personality_overlays.json` | a short style (concise, teacher) laid over the persona for one conversation, a channel or all | you write a preset; /personality writes the choice | every turn, when one is chosen |
| A project's own files (AGENTS.md, CLAUDE.md, .cursorrules, .cursor/rules/*.mdc) | the project folder, up to its git root, and the folders the agent's file tools touch | how that project is built | whoever writes the project, so it is untrusted text | every turn that works in the project, fenced and marked as not your instructions; never for a guest, and never with llm.project_context_files off |
| Skills (SKILL.md) | `<data home>/skills/<name>/SKILL.md`, then `<install>/skills/<name>/SKILL.md` | how to do one kind of task | you, an install you approved, or a draft you approved | names and descriptions are found at start and on a reload; the text when a skill is used |
| Agent registry (agents.yaml) | `<install>/agents/_system/agents.yaml` under `<data root>/agent_roster.json` | which agents exist, their model, tier and plugins; your own agents, renames and retirements | the build ships the first; the Agents screen writes the second | at start; a change made on the Agents screen at once |
| Hooks (hooks.json) | `<data root>/hooks/hooks.json` | your commands and prompts that run on an event | the Hooks screen, each activated by a card you accept | on every event it names |
| The agent's notes | `<data root>/cognition/core_memory.json` | short facts the agent keeps about its work with you | the agent's memory tool, the review after a turn and the nightly reflection; you in Memory | once at the first turn of a conversation, and once a day in a long one; not in safe mode, nor with memory.core_enabled off |
| Your profile | `<data root>/cognition/user_core.json` | short facts about you | the same writers as the agent's notes | with the agent's notes |
| Longer-term facts | `<data root>/cognition/living_tiers.json`, `<data root>/entities.json`, `<data root>/bitemporal_kg.json`, `<data root>/vector_memory/vectors.db` | facts, people, places and how they relate; the search index over them | the hub, from your conversations | searched on a turn; only what matches is used |
| Conversations | `<data root>/<conversation>.json`, searched through `<data root>/session_index.db` | every message of a conversation | the hub, after each turn | the open conversation every turn; an older one when you or the agent search history |

## Where each kind of value lives

| Value | Secret | Where | How to set it | When a change counts |
|---|---|---|---|---|
| A setting (category.key) | no | `<data root>/settings.db` | Settings, or `nerva config set category.key value` | a running hub picks most of them up within 30 s; the ones only a start reads say so when they are set |
| A model, search or media provider's key | yes | `<data root>/security/secrets.enc` | Integrations, or `nerva config set EXA_API_KEY` (asked without echo) | at once from the HUD; `nerva config reload` after the terminal |
| More keys for one model provider (its key pool) | yes | `<data root>/security/secrets.enc`; or listed in one .env line (DEEPSEEK_API_KEYS) | `nerva auth add <provider>` or the HUD; the .env line in your editor | at once; a changed .env line at the next start |
| One guest's own key for a model provider, a cloud voice or web search | yes | `<data root>/security/secrets.enc` | Trust → guests' own keys; only that guest's messages use it | at once |
| Your own app at Google, Spotify or Nous (client id and secret) | yes | `<data root>/security/secrets.enc` | Integrations, or `nerva config set GOOGLE_CLIENT_SECRET` | at once from the HUD; `nerva config reload` after the terminal |
| An account's access token given by hand (Google, Spotify) | yes | `<data root>/security/secrets.enc` | `nerva config set SPOTIFY_REFRESH_TOKEN`, or Settings → Configuration | restart the hub |
| A key kept outside Nerva (1Password, a vault, a password manager) | yes | there; its reference and the token that opens the source are in `<data root>/security/secrets.enc` | `nerva secrets` (docs/SECRET_SOURCES.md) | within a few seconds |
| The tokens a sign-in returns (Google, Spotify) | yes | `<data root>/tokens` (encrypted) | Connect in Settings; the hub renews them | at once |
| A channel's bot token, or its proxy (TELEGRAM_PROXY) | yes | `<data root>/security/secrets.enc` | `nerva channels setup telegram`, Channels, or `nerva config set TELEGRAM_BOT_TOKEN` | `nerva channels activate telegram`, connect now in Channels, or a restart of the hub |
| Who a channel answers | no | `<data root>/settings.db` (channels.config) | Channels, or `nerva config set TELEGRAM_ALLOWED_USER_IDS` | `nerva channels activate telegram`, connect now in Channels, or a restart of the hub |
| Which search or video service is used | no | `<data root>/security/secrets.enc` | Integrations, or `nerva config set NERVA_WEB_BACKEND exa` | at once from the HUD; `nerva config reload` after the terminal |
| A plain variable (port, log level, timeouts) | no | `<data home>/.env`, or `<install>/.env` without a data home | `nerva config set NERVA_PORT 9000`, or Settings → Configuration | the answer says it: at once, or at the next start |
| The hub's security switches, limits and folders | no | `<data home>/.env` or the process environment | your editor, on purpose: `nerva config set` and the HUD refuse them | restart the hub |
| The hub's own sign-in tokens | yes | `<data root>/security/tokens.db` (hashes only) | `python scripts/token_recover.py rotate admin` (or `issue user`) | at once |
| A value one skill asks for | yes | `<data root>/security/secrets.enc` | the Skills screen; only that skill's own commands and scripts get it | at once |
| An MCP server's credentials | yes | `<data root>/security/secrets.enc` | MCP in Settings, or `nerva mcp` | when that server is connected again |
| A secret an approved action, a key in .env or a credential setting may name (`{{secret:NAME}}`) | yes | `<data root>/security/secrets.enc` | the secret broker; the model sees the handle, never the value | at once, also where a key in .env or a setting names it |
| The key that opens the encrypted store | yes | NERVA_SECRET_KEY in the environment, else a file beside `<data root>/security/secrets.enc` | made on first use; back it up with the store | restart the hub |

## Which source wins: a setting

Strongest first. Four settings also have a variable (`llm.lm_studio_url`, `llm.ollama_url`, `autonomy.owner_chat_id`, `autonomy.task_max_seconds`): the variable wins while it is set.

| Source | Where | What | Changed by | When a change counts |
|---|---|---|---|---|
| your administrator's config.yaml | `<managed folder>/config.yaml` | settings pinned for this computer; every other write of them is refused, naming the file | the administrator, in that file | a running hub picks it up within 30 s |
| the selected product posture | the setting product.posture | the settings the selected posture forces in the running hub while it is selected | the posture choice in Settings | a running hub picks it up within 30 s |
| the settings store | `<data root>/settings.db` | every value you saved. ${env:NAME} inside one is replaced by that variable each time it is read; a setting that is a secret is encrypted there | the Settings screen, `nerva config set\|unset\|edit` | a running hub picks most of them up within 30 s; the ones only a start reads say so when they are set |
| the declared default | `<install>/agents/core/settings_db.py` | the value the build ships | an update of the application | restart the hub |

## Which source wins: a variable

Strongest first.

| Source | Where | What | Changed by | When a change counts |
|---|---|---|---|---|
| your administrator's .env | `<managed folder>/.env` | variables pinned for this computer (a pinned setting that has a variable pins that too) | the administrator, in that file | restart the hub |
| a source outside Nerva | 1Password, a vault or a password manager; the reference to it is in `<data root>/security/secrets.enc` | a provider key or a bot token you mapped there. It is the only place such a name is read from: with no value there, the key is unset | `nerva secrets vault set NAME …` (or onepassword, command) | a running hub notices within a few seconds |
| the process environment | the shell, service or container that starts the hub | what the hub was started with. Only it can name the data root, the profile and the managed folder | you, where the hub is started | restart the hub |
| the repo .env | `<install>/.env` | one NAME=value a line, plain text. A profile does not read it | `nerva config set NAME` when the name is already there or there is no data home, or your editor | `nerva config reload` for the names `nerva config set` takes; restart the hub for the rest |
| the data-home .env | `<data home>/.env` | the same, in your own folder; for a profile, `<data root>/.env` is the only file read | `nerva config set NAME`, Settings → Configuration, or your editor | `nerva config reload` for the names `nerva config set` takes; restart the hub for the rest |
| the encrypted key store | `<data root>/security/secrets.enc` | provider keys, account credentials and bot tokens, encrypted. A channel's allow-list is in the settings store beside them | `nerva config set NAME`, the Integrations and Channels panels, Settings → Configuration | at once from the HUD; `nerva config reload` after the terminal; a channel or an account's token at the next start |
| a Bitwarden Secrets Manager project | the project; its id is in `<data root>/security/secrets.enc` | provider keys and bot tokens nothing above sets, and only after `nerva secrets bitwarden setup --hub-keys` | you, in that project | a running hub asks again within 5 minutes unless set otherwise |
| the default in the code | `<install>/.env.example` lists them | what the hub does with no value | an update of the application | restart the hub |

## Rules

- Two spellings, one variable: NERVA_X and JARVIS_X are the same name. Set under both with different values, a security switch or a credential stops the start, by name.
- A name on the higher line wins whole. Taking it out there brings the next one back.
- `nerva config set NAME` puts a secret in the encrypted store and a plain value in its file by itself, and refuses a name this build does not declare.
- Each profile has its own data root: its own settings, keys, .env, personas, skills and memory. Nothing is inherited from the default profile but the application, the process environment and what your administrator pins.
- In safe mode the .local.md files, style presets, owner skills, hooks and memory are left out.
