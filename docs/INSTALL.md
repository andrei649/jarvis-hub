# Install — one step per OS, ending inside the Command Center

> Install Nerva and open it in your browser. Every path below ends the same way: a `.venv`
> with the **hash-pinned** dependency set, a passed **install smoke** (real boot +
> `/readyz` + one deterministic chat turn), and the **Command Center** open at
> `http://127.0.0.1:8080/v2` — bound to **loopback only**. Nothing here asks for a
> cloud key; nothing here writes a bind other than `127.0.0.1`.

The official download and support addresses, and how to check a download:
[`OFFICIAL_SOURCES.md`](OFFICIAL_SOURCES.md).

## Requirements

- **Python 3.12+** — the supported floor ([`COMPATIBILITY.md`](COMPATIBILITY.md)). The
  bootstrap refuses anything older with a named reason (`python_too_old:3.11<3.12`)
  instead of failing halfway through `pip`.
- **A local model runtime** for local-first replies: [Ollama](https://ollama.com)
  (`:11434`) or [LM Studio](https://lmstudio.ai) (`:1234`). The installer *detects*
  them on loopback and tells you; it never installs or starts one. Nerva boots
  without a runtime; no message goes to a cloud provider before you save a key for one.
- `git` only for the hosted one-liner (it clones the checkout for you).
- *Optional, opt-in:* Node 20+ and Docker only for the WorldView companion.

## Linux / macOS

**Apple Silicon (M-series)** is supported. On macOS, CI runs only the parts that touch the
system itself; the rest is checked by the community, and a report from a real run on an
M-series Mac is still wanted.

Hosted one-liner (clones into `~/nerva`, or `$NERVA_DIR`):

```bash
curl -fsSL https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh | bash
```

From a checkout:

```bash
./install.sh              # venv + locked deps + smoke, then starts Nerva and opens /v2
./install.sh --no-start   # install only
./install.sh --dev        # also run the full offline pytest suite afterwards
```

`install.sh` is a thin wrapper: it finds an interpreter that meets the floor (or the
newest one it can, so the refusal is readable), optionally sets up WorldView
(`JARVIS_WORLDVIEW=1`), and hands over to `scripts/bootstrap.py`. When stdout is a
terminal it ends by running `./start.sh`, which opens the Command Center once
`/readyz` answers (`--no-browser` / `NERVA_NO_BROWSER=1` to skip).

### On a server, without a browser

```bash
./install.sh --no-start
.venv/bin/python scripts/nerva.py setup
```

`nerva setup` asks its questions in the terminal, so it works over SSH. It offers to start Nerva in the
background, then goes through a model (one on this computer, a download, or a provider with your key), a
Telegram bot, the tools, how much of Nerva is on and when it must ask you first. It has the model do one
small task and ends with a table of what works. Enter skips a question, or gives the answer in capitals
(`Y/n`), and what you finish is saved at once. Later:

```bash
python scripts/nerva.py setup model      # one part again: model, channels, tools, features or approvals
python scripts/nerva.py setup --quick    # ask only for what is missing
python scripts/nerva.py setup check      # only the table; exit 0 when Nerva can answer, 1 when it cannot
```

To bring over what you had in Hermes, OpenClaw, Codex or another program, use `nerva import`.

## Windows 11

Double-click **`INSTALL.bat`** (inside the checkout, or anywhere — it clones for you
when `git` is present). It checks for Python 3.12 (offers `winget` when missing),
runs `scripts\bootstrap.py`, and after **[DONE]** asks *Start Nerva now?* — the
default after 15 s is yes, and `START.bat` opens `http://127.0.0.1:8080/v2` once the
server is ready. `INSTALL.bat --no-start` installs only, asks nothing (with `--partner`, add `--grants`), and
ends with 0 when it worked.

In PowerShell, from a checkout or without one (it then fetches the code into `nerva` in your home
folder, or `$env:NERVA_DIR`):

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1        # -NoStart, -SkipSmoke, -Unlocked, -Partner, -Dev
irm https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.ps1 | iex
```

No Node, no Docker, no 7,000-test run: WorldView is opt-in (`set JARVIS_WORLDVIEW=1`
before running `INSTALL.bat`).

For the packaged executable (built with `scripts\build_exe.py`), use
`packaging\windows\install.ps1 -Launch` — see [`PACKAGING.md`](PACKAGING.md).

What works on Windows itself and what in its Linux, and how to set up WSL 2: [`WINDOWS.md`](WINDOWS.md).

## Docker (quickstart)

```bash
docker compose -f docker-compose.quickstart.yml up --build
```

**[CONTAINER](CONTAINER.md)** is the page for everyday use: the `nerva` command and an interactive chat inside the
container, what is kept, the log, backup and restore, update, stop and remove.

One container, host networking, `JARVIS_HOST=127.0.0.1` — the same loopback posture as
the native install, so a runtime on the host is reachable at `127.0.0.1:11434` and
nothing is published on a LAN interface. Data lives in the `nerva_data` volume
(`JARVIS_HOME=/data`). Docker Desktop on macOS/Windows needs *Enable host
networking* (4.34+). The full stack (qdrant/neo4j/n8n + the headless coordinator) is
the separate `docker-compose.yml`. Its hub keeps search memory in that Qdrant, in the
`qdrant_data` volume, which `nerva backup` does not copy; the setting `memory.vector_backend`
still overrides it. The helpers' ports are open on `127.0.0.1` only. An older start of this
file published them on every interface: run `docker compose up -d` once to close them.

Without host networking on Docker Desktop for Windows, use
`docker compose -f docker-compose.windows.yml up --build`: bridge networking, the port
published on the host's `127.0.0.1:8080` only, and — because the hub then binds `0.0.0.0`
inside its container — it refuses to start until `NERVA_USER_TOKEN` and
`NERVA_ADMIN_TOKEN` are set in `.env`. A model runtime on the host is at
`host.docker.internal` from inside it.

Every image runs the hub as the unprivileged `nerva` user. `deploy/docker/entrypoint.sh`
remaps it at start to `NERVA_UID`/`NERVA_GID` or `PUID`/`PGID` (default 1000; 0 is
refused) and hands it the data root, so with a bind mount
(`-e PUID=$(id -u) -e PGID=$(id -g) -v "$PWD/data:/data"`) the files are yours, not
root's. `JARVIS_RUNTIME_COORDINATOR=0` switches the headless coordinator off: it is
recorded as down in the run-log instead of being restarted forever.

The image and both compose files pin `JARVIS_HOST`, `JARVIS_PORT` and `JARVIS_HOME` under
the `JARVIS_` spelling. `NERVA_<X>` is the preferred spelling of every other variable.
To change one of those three under compose, **edit the line in the compose file**:
`environment:` beats `env_file:`, so a `JARVIS_PORT=` line in `.env` changes nothing
there (with plain `docker run`, `-e JARVIS_PORT=9000` does override the image's value).
`NERVA_PORT` beside the pin is one variable set twice, and the hub refuses to start and
names it rather than pick a port the container does not publish. See [`FLAGS.md`](FLAGS.md#variable-names--nerva_x-and-jarvis_x-are-one-variable-rb-2).

## For a design partner: `--partner`

One step installs Nerva with the stricter settings that people who try it for us start with
([`DESIGN_PARTNER_PROGRAM.md`](DESIGN_PARTNER_PROGRAM.md)):

```bash
./install.sh --partner                       # Windows: INSTALL.bat --partner, or install.ps1 -Partner
curl -fsSL https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh | bash -s -- --partner
```

It does what the installer always does, then:

- asks which agents the plugin gate lets in to the plugins that send something out of this computer; it
  lets in no other (`GET /plugins` lists them). Give an agent, then its plugins by number or name; Enter alone means none. `--grants "social_x:veronica"`
  or `--grants none` answers beforehand. With nobody at a terminal to ask, no agent is named, and the
  next run in a terminal asks;
- writes `NERVA_HARDENED=1`, a new `NERVA_AUDIT_KEY` and `NERVA_PLUGIN_GRANTS` to the `.env` file this
  Nerva reads, and lets only your account read that file;
- sets `product.posture` to `design_partner` (memory, recall and learning on) and
  `security.guardrails_mode` to `REDACT`, unless it is `BLOCK` already;
- checks the result, and stops with the reason when something does not hold or Nerva would not start.

**Keep a copy of the audit key away from this computer**, for example in a password manager. The
installer does not show it: open the `.env` file it names and copy the `NERVA_AUDIT_KEY` line. Nerva
does not start in this mode without it, and without it nobody can check that the audit log was not changed.

You can run it again, also over a Nerva you already use. What is in place stays, a key you set yourself
is kept, and a second run changes nothing. If this data folder has signed records, the key that signed
them becomes the audit key, so they still verify. When that key is not on hand, for example because only
the service that starts Nerva is given it, the step stops before it writes and says what to do. Restart Nerva if it was running. To go back, set
`NERVA_HARDENED=0` in that `.env` file, run `nerva config set product.posture off` and
`nerva config set security.guardrails_mode WARN`, and restart; leave the key where it is.

## What `scripts/bootstrap.py` does

Stdlib-only, so it runs before any dependency exists, and tested with fakes
(`tests/test_bootstrap_script.py`):

| step | what | named failure |
|---|---|---|
| `python` | floor check `>= 3.12` | `python_too_old:<have><<want>` |
| `venv` | `python -m venv .venv` once; re-runs reuse it. One whose Python does not start any more (the system's Python was upgraded or removed) is kept as `.venv.damaged-<time>` and made again; an uninstall removes the kept one, and you may delete it sooner | `venv_create_failed`, `venv_in_use`, `venv_ownership_refused` |
| `deps` | `pip install --require-hashes -r requirements-beta.lock` (`--unlocked` → `requirements-beta.txt`) | `pip_install_failed`, `requirements_missing`, `requirements_lock_unreadable` |
| `clock` | starts the activation clock in the data folder the hub will use: the time to your first accepted action counts from here. Stays on this computer; a re-run or an update never resets it | never fails the install: `not_started:<why>` is a note, and the hub's first start makes a clock marked as inferred |
| `partner` | only with `--partner`: the settings above | `partner_process_env` (a value in your shell would win), `partner_env_file` (the `.env` file is a link, or cannot be written), `partner_unknown_plugin`, `partner_unknown_agent`, `partner_local_agent`, `partner_two_signing_keys`, `partner_signing_key_elsewhere` (the records here were signed with a key this command does not have), `partner_managed` (your administrator pinned it), `partner_cancelled`, `partner_check_failed`; the last line of the output says what to do |
| `runtimes` | loopback probes for Ollama / LM Studio + an accelerator hint; report only | never fails (`no_local_runtime` is a note) |
| `smoke` | `scripts/install_smoke.py --json` in the venv, on a temporary data folder, with `JARVIS_HOST=127.0.0.1` pinned and cloud keys scrubbed from the child environment | `smoke_failed`, `smoke_output_unparseable` |

`python scripts/bootstrap.py --json` prints the whole report; exit status is 1 on the
first failed step. Flags: `--skip-smoke`, `--unlocked`, `--partner`, `--grants <list>`, `--root <checkout>`. Without `--partner` the
installer writes no setting: only `.venv` and the clock.

Default bootstrap dependency installation stops if the lockfile is missing, is not
a regular file, or its metadata check fails. It does not automatically select the
loose requirements file; that requires explicit `--unlocked`. A regular lockfile
that pip cannot read still reports `pip_install_failed`. This behavior belongs to
`scripts/bootstrap.py` and its `install.sh` / `INSTALL.bat` wrappers; `UPDATE.bat`
installs from the same lock, through `scripts/update_repair.py`, and never from the loose file.

The smoke child must exit successfully and report JSON `"ok": true`. Truthy
strings, numbers, and objects do not count as a successful smoke result.

That check uses a pretend model. To see whether a model of yours answers, with Ollama running (macOS and Linux):

```bash
ollama pull qwen2.5:0.5b
.venv/bin/python scripts/install_smoke.py --answer-with qwen2.5:0.5b
```

It starts this copy of Nerva beside the one you use, on a free port and with an empty data folder that is deleted
at the end, sends one message, and passes only when that model alone wrote the answer. It does not read your
`.env`. The model runs with a context of 16,384 tokens, the least that Nerva accepts for a model you choose. On a
slow computer it can take minutes.

## Check-up: `doctor`

```bash
python scripts/doctor.py            # or: ./start.sh --doctor   /   START.bat doctor
python scripts/doctor.py --json     # machine-readable
python scripts/doctor.py --smoke    # also run the install smoke (~30 s)
```

Changes nothing; one named reason per row. Required rows (`FAIL` → exit 1): `python`,
`venv` (it is there and its Python starts), `packages` (every package of the lock is there and whole,
read as files), `locks_in_sync` (same rule as `scripts/lock_deps.sh --check`),
`update_finished` (an update that was cut off), `bind_is_loopback` (what `boot_guards.assert_safe_bind` would refuse),
`data_root_writable`. Advisory rows (`warn`, never exit 1): `install_method`, `runtimes`
(`no_local_runtime`), `readyz` (`server_not_running` / `readyz_status:503` /
`readyz_bad_reply` / `hub_url_invalid`),
`runtime_resolves`, `smoke` (`skipped` unless `--smoke`). Paste the `--json` output into
a bug report.

`install_method` says how this copy was installed (a git checkout, a release archive, a container, the
packaged app, Homebrew or winget), what showed it, whose folder it is and what starts it, and prints
the commands that update it. A failed `python`, `venv`, `packages`, `locks_in_sync`, `update_finished`,
`smoke` or `readyz` row then has `fix:` lines with the commands for that kind of install, ready to be
copied (`data.fix` in `--json`). The kinds, and the two ways to lay out an install, are in
[`COMPATIBILITY.md`](COMPATIBILITY.md#where-nerva-is-installed).

`runtimes` only proves a model runtime answers on loopback. `runtime_resolves` is the
strict check: it asks the running hub which route a Jarvis turn would take (the same
`select_backend` call a chat makes) and whether that route can run — a local
provider/model pair must be loaded; a cloud route (Gemini, Claude, or the adapter set in
`llm.compatible_provider`) counts when the router itself selected it. `ok` reads
`resolves:<provider>/<model>` and names the route. Otherwise it warns with the hub's
reason (`configured_not_resident`, `route_unselected`, `provider_unresolved`,
`provider_offline`, `residency_unknown`, `inventory_unavailable`, `router_unavailable`)
and names the route, provider, model and what *is* resident — or with why it could not
read the verdict (`needs_token`, `hub_unreachable`, `malformed_reply`,
`command_center_status:<code>`, `hub_url_invalid`). It needs the hub: with no ready hub it
is `skip` (`skipped:hub_down` / `skipped:hub_not_ready` / `skipped:hub_url_invalid`),
never `ok`.

The doctor talks to the hub `nerva status` talks to: `NERVA_HUB_URL`, else
`JARVIS_HOST`/`JARVIS_PORT` (default `http://127.0.0.1:8080`; a `0.0.0.0` bind is
dialled over loopback). For a named profile (`nerva -p NAME doctor`) without
`NERVA_HUB_URL` it is the hub that runs that profile; when none runs, the `readyz` row says
so and no other hub is asked.
When the hub has `JARVIS_USER_TOKEN` set, export it for the doctor
too (or `JARVIS_ADMIN_TOKEN` if you have only that), or the row reads `needs_token`. It
sends one credential, the user token when both are set. The doctor never uploads
anything: the diagnostics bundle (`GET /api/support/bundle`, admin) is built and kept on
this machine.

## The `nerva` command

One command for the whole product, for a terminal, an SSH session or a script:

```bash
python scripts/nerva.py doctor                 # the check-up above, same reasons
python scripts/nerva.py status                 # backend, model, runnable route, agents, channels, e-stop
python scripts/nerva.py config list llm        # settings, secrets masked (--reveal shows them)
python scripts/nerva.py config set llm.tool_loop_enabled on   # validated; the hub reloads in ≤30 s
python scripts/nerva.py config set appearance.preferences.accent amber   # a path into a json setting (other devices pick it up); \\. or "quotes" keep a dot inside one key name
python scripts/nerva.py config unset llm.tool_loop_max_iterations   # back to its declared value (or remove one key inside a json setting)
python scripts/nerva.py config edit            # every editable setting in $VISUAL/$EDITOR; only changed values are written, each validated like `config set`
python scripts/nerva.py config set EXA_API_KEY   # a variable by its name: a key is asked without echo (- reads it from stdin) and goes to the encrypted store; a plain one goes to the .env file, checked, and the rest of the file is kept
python scripts/nerva.py config set NERVA_PORT 9000   # every answer says whether the hub needs a restart; a name this build does not declare is refused with the closest one
python scripts/nerva.py config unset EXA_API_KEY   # out of the store and out of every .env line that sets it
python scripts/nerva.py config reload          # the running hub takes the keys and .env values written since it started, and names what needs a restart, your administrator's pins included (needs the admin token)
python scripts/nerva.py config effective       # what differs from the defaults in this profile, and the source of each value
python scripts/nerva.py config map             # where every setting, secret, persona and memory file lives (docs/CONFIGURATION.md)
python scripts/nerva.py config path            # the profile, data root and settings.db these verbs use
python scripts/nerva.py config env-path        # the .env files and secret store the hub reads (names only, never values)
python scripts/nerva.py config managed         # what your administrator pinned and from which file (see "Settings an administrator pins")
python scripts/nerva.py config set plugins.tuya_secret '${env:TUYA_SECRET}'   # H255: name a variable from the hub's .env/environment instead of storing its value; expanded when read, the reference is what stays stored (an unset one stays as written and is warned about in the log). A credential variable (a name /api/admin/env masks) may be named only by a credential setting, and the hub's own (JARVIS_ADMIN_TOKEN, JARVIS_SECRET_KEY, …) by none
python scripts/nerva.py config migrate --dry-run   # what this build would write into an older store: new defaults, retired-model replacements (drop --dry-run to apply)
python scripts/nerva.py approvals list         # the approval queue (needs JARVIS_ADMIN_TOKEN)
python scripts/nerva.py approvals accept 7
python scripts/nerva.py kernel explain payment --payload '{"amount": 120}'   # replay the gates, execute nothing
python scripts/nerva.py kernel explain terminal.exec --command "sudo -u root rm -rf /"   # what the terminal floor does to a shell command, in any spelling; never runs it
python scripts/nerva.py kernel evidence        # days that count towards making the kernel the default, every denial (docs/METRICS.md)
python scripts/nerva.py estop engage --reason "guests over"
python scripts/nerva.py chat "what's on today?"
python scripts/nerva.py jobs blueprints       # one-tap jobs: brief, reminder, ask an agent, inbox watch
python scripts/nerva.py jobs suggestions      # what Nerva offers to schedule; accept or dismiss by name
python scripts/nerva.py jobs create --blueprint reminder --param "message=stand up" --when "every weekday at 9"
python scripts/nerva.py jobs list             # and whether the scheduler is alive
eval "$(python scripts/nerva.py completion bash)"
```

Online verbs talk to the running hub at `NERVA_HUB_URL` (default `http://127.0.0.1:8080`) with
the same credentials the HUD uses — `JARVIS_ADMIN_TOKEN` for owner verbs, `JARVIS_USER_TOKEN`
for the rest (`python scripts/token_recover.py issue admin` mints one, in the store the hub reads). Offline
verbs (`doctor`, `config`, `logs`, `kernel`) read the same data root as the hub
(`JARVIS_HOME`) and never need it running. Exit codes: 0 ok · 1 the verb failed · 3 no hub
reachable · 4 a credential is required. In chat, `/help`, `/status`, `/sessions`, `/jobs`, and
for the owner `/pause`, `/stop`, `/resume`, `/remind <when> | <message>`, `/blueprint` and `/suggestions`, work on every channel.

## Settings an administrator pins (managed configuration)

On a box the owner does not administer alone (a design-partner install, a family hub, a
NixOS or Ansible deployment), an administrator can pin individual settings and environment
values that nobody can change from the HUD, the `nerva` CLI or chat. Everything else stays
the owner's. The files live outside the data root, in a folder the owner cannot write:

| Where | What |
|---|---|
| `NERVA_MANAGED_DIR` (or `JARVIS_MANAGED_DIR`), else `/etc/nerva` (Windows: `%PROGRAMDATA%\Nerva`) | the managed folder. Only the process environment can name it (a `systemd` unit, `docker run -e`); a value in a `.env` file is ignored on purpose, and the hub fixes the folder (and managed mode) when it starts, so a later change inside the running process moves neither. On Linux and macOS the folder and every file in it must be owned by root and not writable by group or others, or the hub treats the managed configuration as unreadable (below). On Windows the default folder counts only when Administrators or SYSTEM own it (any local user could create it); otherwise it is ignored with a warning, so name the folder with `NERVA_MANAGED_DIR`. |
| `config.yaml` | settings pins, `category: {key: value}`, the names `nerva config list` prints. Below a JSON setting's key you can pin single leaves: `llm: {operating_guidance: {enabled: false}}` pins `enabled` and leaves the rest of that setting editable. `${NAME}` / `${env:NAME}` in a value is read from the process environment the hub started with and the managed `.env` only (never a `.env` file or a key set later in the Integrations panel); Settings shows the reference, not its value. A pin its declaration refuses is treated like an unreadable file (while the hub runs, the last accepted pin stays in force); a name no setting declares is only warned about (an upgrade may have renamed it) and pins nothing. A file that fails the ownership check is never applied: the hub keeps the last version it trusted. |
| `.env` | environment pins, `KEY=VALUE` (either spelling, `NERVA_X` or `JARVIS_X`), taken literally. They are applied last and beat the shell, the repo `.env` and the data-home `.env`; a later change to the process environment does not change what Nerva reads. Names that place the hub's own files (`JARVIS_HOME`, `JARVIS_PROFILE`, …) cannot be pinned. |
| `.managed` | optional managed mode: every configuration write is refused, and its first line says how to change the configuration instead (for example `sudo nixos-rebuild switch`). |
| `profiles/<name>/` | the same three files for one profile (`JARVIS_PROFILE=<name>`), applied on top of the shared ones. |

```yaml
# /etc/nerva/config.yaml — owned by root, mode 0644
llm:
  cloud_fallback: never        # this box never falls back to a cloud model
autonomy:
  mode_floor: ask              # side effects always wait for approval; the owner may still ask for more
```

`autonomy.mode_floor` is the least the hub asks: no global mode, per-agent override or room goes
below it, and the owner can still choose a stricter mode. Pinning `autonomy.mode` instead fixes the
mode itself: the owner can neither loosen nor tighten it, and an agent's looser override does not
apply unless you pin that override (`autonomy.agent_modes`) too. Both hold from the next action
after you save the file; the hub needs no restart. While the file cannot be used, actions with a
side effect ask.

A few settings are read from an environment variable first, so that a host can point the hub
somewhere else without a settings change: `llm.ollama_url` (`JARVIS_OLLAMA_URL`),
`llm.lm_studio_url` (`JARVIS_LM_STUDIO_URL`), `autonomy.owner_chat_id`
(`AUTONOMY_OWNER_CHAT_ID`), `autonomy.task_max_seconds` (`JARVIS_TASK_MAX_SECONDS`),
`system.log_max_mb` (`JARVIS_LOG_MAX_MB`), `system.log_backups` (`JARVIS_LOG_BACKUPS`),
`security.sandbox_temp_dir` (`JARVIS_EXEC_TEMP_DIR`), and each
Channels panel value under `channels.config`, whose name is its variable
(`TELEGRAM_ALLOWED_USER_IDS`). Pinning one of these in `config.yaml`
also pins its variable, as a line in the managed `.env` would. The owner's shell and `.env`
files cannot take the value back, a write of the variable is refused, and `nerva config
managed` lists the variable with `config.yaml` as its source. Write the Telegram allowlist as
a quoted, comma-separated string (`TELEGRAM_ALLOWED_USER_IDS: '111,222'`). If a channel value
is not one its field accepts, or the managed `.env` pins the same variable to a different
value, the managed configuration counts as unreadable (see "Fail closed" below). A secret
under `channels.config` pins nothing and is only warned about: pin the bot token in the
managed `.env`. Pinning `system.log_to_file: false` also empties `JARVIS_LOG_FILE`, which would
otherwise turn the log file on. With `true` the owner may still say where the file is.

An agent's fields in `agents.yaml` are pinned under its id:

```yaml
agents:
  vision:
    llm_policy: local                  # auto, claude, cloud or local
    approved_models: ["qwen3:30b"]     # an empty list: no limit
    tools: [file_read, session_search] # names or patterns; an empty list: none
  friday:
    status: retired                    # or active
```

`plugins`, `channel` and `name` work the same way. The pin lies over `agents.yaml` and over
agents the owner created or renamed, and waits for an agent that does not exist yet.
`llm_policy` and `approved_models` hold from the next message, the other fields from the next
start. An agent's own model and its on/off switch are the setting `llm.agent_overrides`: pin
`llm: {agent_overrides: {vision: {enabled: false}}}`. A pin cannot loosen what Nerva fixes:
Frigga, Ultron and Howard stay on this computer, and a pin that says otherwise is treated like
an unreadable file, as is one that makes Athena local, who answers only through a cloud model.

The hub applies the managed `.env` before it reads anything it keeps for the whole run, when it
is started with `serve.py`, as every Nerva launcher does. If you start it as `uvicorn
agents.web:app` and pin a value that way of starting has already read (`JARVIS_CSP`,
`JARVIS_CORS_ORIGINS`, `JARVIS_RATE_LIMIT`, `JARVIS_ROOT_PATH`, `NEO4J_*`), it refuses to start and
names the value.

What the owner sees: the HUD's Settings shows a pinned value with "🔒 managed by your
administrator" and no edit box; `nerva config list` marks it; `nerva config managed` lists
what is pinned and from which file (environment names only, never a value); the HUD's API
keys card and `GET /api/admin/env/sources` name the managed layer. A write that would change
a pin is refused, naming the file: the settings save answers 409, `nerva config set|unset`
exits 1 with "… is managed by your administrator (/etc/nerva/config.yaml) and cannot be
changed", renaming, retiring or restoring an agent answers 409 where that field is pinned, the approval-mode switch (also `/approvals` in chat), the local model switch, MCP
server add and remove (`mcp.servers`) and the Integrations panel are refused, and every refusal
is in the audit log. An import, a reset and an undo leave pinned settings out and list them
under `managed`. Managed mode also refuses custom endpoints, signed provider selection and
provider credentials. Runtime state is not configuration and stays the owner's: connecting or
disconnecting an MCP server, answering an MCP elicitation, MCP sampling budgets as they are
spent, and a session's `/plan` and `/loop` state.

Fail closed: if a managed file exists but cannot be read or parsed (or `NERVA_MANAGED_DIR`
names a folder that is not there), every configuration write is refused until it is fixed,
and the hub refuses to start rather than run unpinned. `nerva config managed` exits 1 and
names the file. Settings pins are read on every settings read (runtime consumers pick them
up within 30 s, as with any settings change); environment pins at the next start of the hub.
Safe mode still applies its stricter limits on top of a pin.

To see which value is in effect and where it comes from, run
`nerva config get llm.cloud_fallback --explain`. It prints the value, which plane supplies it
(`default`, `store`, `environment reference`, `posture` or `managed`) and every layer that has a
say. When the owner or the administrator changes or removes a setting while the hub runs, the
readers in the hub and a new `nerva` command settle on one value within 30 s:

- A setting the selected product posture forces reads as the posture's value everywhere. The
  command and the Settings page also show what is saved, which counts again once the posture is
  off. An administrator's pin beats the posture.
- When an edit makes a pin invalid, or the managed file cannot be read, a running hub keeps the
  last valid pin. The hub records the pins it applies in the profile's settings store
  (encrypted when they hold a secret or came from a variable), so the command gives the same value
  and says that it comes from that record. The same holds for an agent's pinned fields
  (`nerva config get agents.vision.llm_policy --explain`). A pin that was never valid is not
  applied. The hub refuses to start until the administrator fixes the file.
- While the managed configuration has any problem, the hub uses no model fallback and
  `nerva config fallbacks` says so, whatever `llm.local_fallbacks` shows.
- The command shows a `${env:NAME}` reference as written, never what it stands for.
- A hub started in safe mode uses stricter limits for some settings and no posture. The command and
  the Settings page show the value without safe mode, and where the two differ, `--explain` adds what
  a hub in safe mode uses.

An environment value, such as a provider key or `NERVA_HARDENED`, can be set in five places.
The first place that sets it wins:

1. the administrator's managed `.env`;
2. the process environment the service starts the hub with;
3. the repo `.env`;
4. the data-home `.env`;
5. a key saved in the HUD's Integrations panel, which the hub stores encrypted.

When a value is deleted, the next place in this order supplies it. A key you remove in the
Integrations panel stops working at once. A removed pin or `.env` line stays in force until the
hub restarts. A restart from the HUD, an update, a rollback or a restore keeps the environment
the service started the hub with and reads the other places again, so it gives the same result
as a restart by the service manager: if the administrator has removed a pin, the value your
service exports applies again, ahead of both `.env` files and the panel's stored key. A change
to the service's own environment (its unit file, for example) applies only at the next restart
by the service manager.

## After the install

- Start: `./start.sh` / `START.bat` → `http://127.0.0.1:8080/v2`. In the background:
  `nerva hub start`, `nerva hub status`, `nerva hub stop`. With your sign-in, on Linux, macOS and
  Windows: `nerva service install --now`, then `nerva service status`.
- A phone or a second device is a separate, token-gated decision:
  [`PHONE_ACCESS.md`](PHONE_ACCESS.md). The installer never makes it for you.
- Update: `python3 scripts/update_repair.py --update` (Windows: `UPDATE.bat`) — the venv is
  reused, only changed dependencies are installed, and an update that was cut off is put
  right ([`UPGRADE.md`](UPGRADE.md)).
- Uninstall in the app: **Settings → Restart and update → Uninstall** lists every path that would
  go and what stays, for the desktop app alone, for Nerva without your data and for Nerva with your
  data. Type the name it shows and accept the card under **Decisions**. Nerva stops within about a
  minute and the list is removed; the receipt `nerva-uninstall-….txt` beside your data folder says
  what went. Where this cannot work (a container, a Windows service or sign-in task, a hub that the desktop app
  runs, a timer set by `jobs.wake`), the page says why and what to do.
- Uninstall in a terminal, with Nerva stopped: `./uninstall.sh --confirm` / `UNINSTALL.bat` removes
  `.venv`, and any `.venv.damaged-<time>` a repair kept beside it, and **never** touches your data root
  (`agents/core/uninstall.py`, cross-checked against the installers by `tests/test_uninstall.py`).

## Troubleshooting by reason

| reason | fix |
|---|---|
| `python_too_old:3.11<3.12` | install Python 3.12+ and re-run; on Linux `python3.12` is picked automatically when present |
| `pip_install_failed` on an exotic platform | `./install.sh --unlocked` (installs from the loose `.txt`; hashes are not verified — say so in any bug report) |
| `venv_missing` / `venv_broken` | run the `fix:` command of the row, or the installer again: the environment is made again, and a broken one is kept beside it |
| `packages_incomplete` | a package is missing or lost a file: the `fix:` command puts back the pinned ones |
| `venv_in_use` | the broken `.venv` could not be moved because a program uses it: stop Nerva and run the installer again |
| `data_in_program_folder` | Homebrew or winget would delete your data with the old version: follow the `fix:` lines before the next upgrade |
| `smoke_failed` | run `python scripts/doctor.py --smoke` and read the last stderr line it quotes |
| `non_loopback_without_token` | you set `JARVIS_HOST` to a LAN address without `JARVIS_USER_TOKEN`; see [`PHONE_ACCESS.md`](PHONE_ACCESS.md) |
| `lock_stale:requirements-beta.lock` | a checkout mid-edit: `./scripts/lock_deps.sh` (needs `uv`) or `git checkout -- requirements-beta.lock` |
| `data_root_not_writable` | the folder in `JARVIS_HOME` (or `memory_logs/`) is not writable by your user |
| `configured_not_resident` | the route's model (named in the row) is not loaded on that provider — load it in LM Studio / Ollama, or point the route at a model that is (`resident=` lists them) |
| `route_unselected` | no route answers a Jarvis turn: no local runtime is up and no cloud route is allowed (cloud fallback `never`, a spent daily cap, or no cloud key) — start LM Studio / Ollama or check the model settings in Admin → settings |
| `provider_unresolved` | the router handed back a backend that is not the one its route names (an indirect fallback) — check the model settings in Admin → settings and restart the hub; if it persists, attach `python scripts/doctor.py --json` to a bug report |
| `residency_unknown` / `inventory_unavailable` | the provider answered but could not say what is loaded — restart the model server, then re-run the doctor |
| `router_unavailable` | the hub is up but its model router is not (still booting, or it failed to start) — wait a few seconds and re-run; else read the hub log |
| `needs_token` | the hub has `JARVIS_USER_TOKEN` set: export it (or `JARVIS_ADMIN_TOKEN`) in the shell you run the doctor from |
| `hub_unreachable` | the hub answered `/readyz` but the route read failed (timed out, reset, or cut off mid-reply; the row names which) — re-run; if it repeats, read the hub log |
| `malformed_reply` / `command_center_status:<code>` | what answered is not a Nerva hub of this version — check `NERVA_HUB_URL` / `JARVIS_PORT` point at your hub |
| `hub_url_invalid` | `NERVA_HUB_URL` is not a URL — set it like `http://127.0.0.1:8080`, or unset it |
