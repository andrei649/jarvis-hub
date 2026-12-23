# Troubleshooting — diagnose a broken install from a symptom

> For the owner, or whoever helps them, **without a screen-share**: every step below is a
> command whose output can be pasted into a message. Start with the
> [recovery sequence](#recovery-sequence); if you already know the symptom, jump to the
> [symptom table](#symptom-cause-fix). `nerva doctor` links the section that fits each red
> row (`see docs/TROUBLESHOOTING.md#…`). Every command, setting and route named here is
> checked against the code by `tests/test_troubleshooting_docs.py`.
>
> Settings are read and changed with `nerva config get llm.default_model` /
> `nerva config set llm.temperature 0.7` — every `category.key` setting the same way — or
> in **Admin → settings** in the HUD; `nerva config edit` opens them all in `$EDITOR`,
> `nerva config path` / `nerva config env-path` name the store and the `.env` files, and
> `nerva config migrate --dry-run` lists what this build would write into an older store
> (new defaults, a retired model id's replacement). The online
> verbs need the hub running and a token in the shell: `JARVIS_ADMIN_TOKEN` (or
> `JARVIS_USER_TOKEN` for the user-level reads).

## Recovery sequence

Always in this order — each step assumes the ones before it passed. Stop at the first step
that fails and fix that one; the later steps would only report its consequences.

1. **Check the install.** `nerva doctor` (or `python scripts/doctor.py` when the CLI itself
   will not start). Any `FAIL` row (`python`, `venv`, `locks_in_sync`, `bind_is_loopback`,
   `data_root_writable`) means the hub cannot start — fix it first. `python_too_old:…` →
   install Python 3.12+. `venv_missing` or a `lock_stale:` / `lock_missing:` row: re-run
   `python scripts/bootstrap.py`. `source_missing:…` → a `requirements*.txt` the lock is
   built from is gone from the checkout: restore it (`git status` shows it deleted), then
   re-run the bootstrap.
2. **Is the hub up?** The `readyz` row: `server_not_running` → start it with
   `python serve.py`; `readyz_status:503` → it is still starting or a dependency is not
   ready (`GET /readyz` says which); `hub_url_invalid` → fix `NERVA_HUB_URL`;
   `readyz_bad_reply` → something listens on the hub's port but does not answer HTTP:
   another program holds `JARVIS_PORT`, or `NERVA_HUB_URL` points at the wrong port.
3. **Does the model route resolve?** The `runtime_resolves` row, or `nerva status`
   (its `runnable:` line). Anything but `resolves:PROVIDER/MODEL` → the
   [local model servers](#local-model-servers) section, or the cloud rows of the
   [symptom table](#symptom-cause-fix).
4. **Does a turn complete end to end?** `nerva chat -z "say hello"`. Exit 0 with an answer
   is a working install; exit 1 names why the turn did not complete; exit 2 is a usage
   error (the prompt is too long, or a flag that needs an image); exit 3 is no hub; exit 4
   is not authorised — the hub refused the token, or none was sent: set
   `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN`). The CLI withholds `JARVIS_ADMIN_TOKEN`
   over plain http to another machine — the message says so; see
   [Permissions](#permissions).
5. **Does it boot without your customizations?** `python serve.py --safe-mode` leaves out
   every skill, MCP server, plugin, overlay and job you added. If the problem disappears,
   one of those is the cause: re-add them one at a time (`nerva skills list`,
   `nerva jobs list`).
6. **Read the log.** `nerva logs -n 100` prints the newest records, redacted (offline; a
   traceback counts as one record).
7. **Run the full smoke.** `nerva doctor --smoke` boots a throwaway hub and runs one fake
   turn (~30 s). If it passes while your hub fails, the difference is your data root or
   configuration: `nerva config check` validates every stored value. If the `smoke` row
   warns: `smoke_failed` → the throwaway hub exited non-zero or reported a failed turn; the
   row's detail is the last line of its error output — usually a broken venv, so re-run
   `python scripts/bootstrap.py` and run the smoke again. `smoke_output_unparseable` → the
   smoke printed no readable result (a crash before it reported); re-run the bootstrap,
   then `nerva logs -n 100`. `venv_missing` → the smoke runs in the venv: bootstrap first.
8. **Hand it over.** Paste `nerva doctor --json` plus `GET /api/support/bundle` (admin; an
   allow-listed, non-sensitive snapshot: version, posture, readiness counts, audit counts
   — never content, keys or tokens). If an upgrade caused it, restore the pre-upgrade
   backup ([MAINTENANCE_RUNBOOK](MAINTENANCE_RUNBOOK.md) §4).

## Symptom, cause, fix

| Symptom | Cause | Fix |
|---|---|---|
| `runtime_resolves` ok: `resident` or `cloud_selected` | the route works: the local model is loaded, or the cloud provider accepted the key | nothing to fix here — look further down this table |
| `nerva doctor` row `python` FAIL (`python_too_old:…`) | interpreter below the 3.12 floor | install Python 3.12+, then `python scripts/bootstrap.py` |
| row `venv` FAIL (`venv_missing`) or `locks_in_sync` FAIL | no `.venv`, or a `requirements*.lock` out of sync with its `.txt` | `python scripts/bootstrap.py` (re-creates the venv from the locks) |
| row `bind_is_loopback` FAIL (`non_loopback_without_token`) | `JARVIS_HOST` names a LAN address and no token is set: the hub refuses to boot | unset `JARVIS_HOST`, or set `JARVIS_ADMIN_TOKEN` before exposing it |
| The hub will not start: `Refusing to start: unparseable value for JARVIS_HARDENED` (or another flag), exit status 78 | a safety-posture flag is set to a spelling Nerva does not read, and falling back to its default would leave a wider posture than you chose | write `1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off` for the named variable in `.env` or the environment, then start again; [FLAGS.md](FLAGS.md) lists every posture flag and what a typo does to it |
| The HUD opened from another device shows **SIGN IN TO NERVA** | the hub is reached over the network and this browser has no owner session | enter the owner secret: the admin token (`JARVIS_ADMIN_TOKEN`, or a managed one from `scripts/token_recover.py rotate admin`). A guest uses "I have a guest token" with the user token instead |
| Sign-in says `no_owner_credential` (409) | the hub has no admin credential, so only a browser on the same machine (loopback) is the owner | set `JARVIS_ADMIN_TOKEN` and restart, or mint one with `scripts/token_recover.py rotate admin` |
| Sign-in says "Too many failed attempts" (429) | 5 wrong secrets from this address in 15 minutes. (After 30 wrong secrets hub-wide, every further *wrong* one is slowed and answered 429 too; the right secret always gets in.) | wait the time shown, or type the secret carefully: a correct one is never refused by other addresses' failures. Header tokens and a browser on the hub's own machine are never throttled |
| Sign-in says it needs HTTPS (`https_required`, 403) | the HUD was opened over plain `http://` from another device. This includes a device that reaches the hub through a port forward on the hub's own machine (an SSH or socat forward, or Windows netsh portproxy). Such a device arrives from loopback, but it opened the LAN address or a listed name rather than `localhost` or `127.0.0.1`, so the hub treats it as another device. A browser sends cookies to **every port** of that host, so any other service there could read and replay the session | put the hub behind HTTPS (a TLS proxy listed in `JARVIS_TRUSTED_PROXIES`, e.g. Caddy or `tailscale serve`). On a network you trust you may set `JARVIS_ALLOW_INSECURE_SIGNIN=1` and accept that risk; a token entered in the sign-in screen still works |
| Signed in from another device, but the assistant's panels answer 403 "user routes disabled from network" | no `JARVIS_USER_TOKEN` is set: the user routes stay network-disabled for the admin token, and the session is no stronger than the token it was exchanged for (HF-1) | set `JARVIS_USER_TOKEN` (any value; guests use it) and restart |
| Signed out on every device at once, or a write answers `csrf token missing or wrong` (403) | the admin token was rotated or revoked (sessions end with the credential they were opened with), someone used Sign out everywhere, or the page holds a stale CSRF token. A session also lapses after 24 h without a click or a write (an open, idle HUD that only polls does not keep it alive) | sign in again; reload the page for the CSRF case. A browser that sends neither `Sec-Fetch-Site` nor `Origin` (very old) cannot use the session: use a current browser |
| `data_root_unresolved` during a profile check or Windows ACL repair | the selected profile, installation path or environment aliases could not be resolved | check the named profile and conflicting environment settings in the same shell that starts this hub. Repair the install if its runtime path resolver cannot load. Rerun the check before changing permissions. |
| A browser tab says “ChatGPT sign-in was not completed” or that the sign-in link has expired | the callback is single-use, and reopening it can show an error after a successful connection | return to **Console → Start → Integrations** in the same Nerva profile. Under **ChatGPT plan**, select **Refresh connection**. If it shows **connected**, choose **Show available models**. If it shows **not connected**, start a fresh sign-in with **Continue with ChatGPT** in the same browser. |
| row `data_root_writable` FAIL (`data_root_not_writable`) | the data root (`JARVIS_HOME`, else `memory_logs/`) is read-only or on a full disk | fix the folder's permissions / free space, or point `JARVIS_HOME` at a writable folder |
| row `data_root_private` warn (`data_root_not_private` / `data_root_acl_unavailable`) | on Windows, the data root (`JARVIS_HOME`, else `memory_logs/`) inherits parent folder permissions that grant another local account access, so the settings lease refuses private-store writes | run `nerva doctor --fix-acl` (or `python scripts/doctor.py --fix-acl`) to restrict the directory ACL to your Windows account, SYSTEM and Administrators without touching child files |
| A chat bot stopped answering; `/status` channel row `health.state` = `fatal`, `fatal: unauthorized` (or `not_found`, `forbidden`) | the platform refused the bot token: it was revoked, regenerated or mistyped. The channel stops retrying, tells you on your other channel, and looks again every 10 minutes (`retry_in_s`) | put the current token in `.env` (`TELEGRAM_BOT_TOKEN`); it resumes at the next look, or restart the hub |
| `health.state` = `retrying`, `error: network` / `server_error` / `conflict` | the connection drops; Nerva waits 1, 2, 5, 10, 30, then 60 s between tries (`retry_in_s`). `conflict` on Telegram: another program polls the same bot | check the network; stop the other poller (only one process may read a bot) |
| A reply never arrived | see its receipt: `GET /api/channels/deliveries` (`state`: `failed`, `partial`, `unknown`, or `skipped` + `dead_target`). `unknown` means Nerva cannot tell whether it arrived and does not resend it | for a `dead_target` (the chat blocked or removed the bot) write to the bot from that chat, or `POST /api/channels/dead-targets/clear` |
| An inbox reply you approved shows `send_failed`, reached the chat twice, or was not sent again when its task ran again | Nerva tracks each approved reply under one key. When its task runs again within 24 hours of the first send (after a hiccup or a restart), a reply that went out is not sent twice and shows once in the thread, one that may have arrived (`unknown`) is not resent, and one that surely did not leave is tried again. After those 24 hours the key is no longer recognised, and a reply that went out is sent again. A reply that went back to your decision inbox (for example recalled when you switch the approval mode to `off`) and that you approve again, edited or not, counts as a new one: if it had already gone out, it is sent and shown again. A reply is also held back when its receipt cannot be written | read its receipts with `GET /api/channels/deliveries`: `skipped` + `duplicate` is the retry that was held back. Before you approve a reply that came back to the inbox, look in the chat: if the reply is already there, reject it instead. If the chat does not have the reply, send it again as a new reply; if no receipt was written, check the data folder with `nerva doctor` |
| You answered a message sent with `nerva send --channel telegram` and Nerva did not know what it had sent | such a message is copied into your Telegram chat's current conversation (as a `delivery` turn) only when that chat already has one with Nerva, your next message would continue it (not expired under your reset settings when the message is sent), and nothing is running in it at that moment (a reply being worked out, or background work on that conversation). A copy made just before your reset settings start a new conversation stays in the earlier one. A webhook's text is sent but never copied, because it is not Nerva's own words. A scheduled job's message is not copied yet | `nerva send --json --channel telegram "…"` shows `mirrored` and, when it is `false`, `mirror_reason`. Write to the bot once to start a conversation, or send again when the current reply has finished |
| Messages sent while Nerva was down were not answered | only the last 6 hours and 20 messages are caught up after a restart (`backfill` counts on the `/status` channel row); a command typed while it was down is never run, a button tapped while it was down is answered "not applied", and a message whose answer had not started when Nerva crashed is not re-run | resend, or tap the card again; widen `JARVIS_CHANNEL_BACKFILL_WINDOW_S` / `JARVIS_CHANNEL_BACKFILL_MAX` (24 h / 200 at most) |
| A Telegram command was answered "reached Nerva late … not run" | Telegram delivered it more than 15 minutes after you sent it (a stuck queue), so it was treated like a message sent while Nerva was offline | send it again; `JARVIS_CHANNEL_LATE_DELIVERY_S` sets the limit (0 turns the guard off) |
| The right pairing code no longer lets a sender in: `POST /api/channels/pairing/request` answers `pending` | five wrong pairing codes in a row, from any sender on any channel and however far apart, close code checks for one hour. Until then no code is looked at, the right one included, and the answer is the one a wrong code gets. A restart does not end the hour | `nerva pairing list` says how many minutes are left. Let the sender in by hand (`nerva pairing approve telegram 123456`, or the HUD **SENDER PAIRING** card), or set a new code on that card, which ends the lock at once. Pairing links keep working throughout |
| Someone in a Telegram group mentioned the bot, got no answer, and is not under **SENDER PAIRING** | only a direct message asks to be paired. In a group, a sender who is neither paired nor allowlisted is ignored and not recorded, so a busy group cannot fill the pending list | ask them to send the bot a direct message, then approve that request (`nerva pairing approve telegram 123456`, or the HUD **SENDER PAIRING** card). Once approved they are answered in the group too |
| HUD does not load; `readyz` = `server_not_running` | the hub is not running, or listens on another port | `python serve.py`; check `JARVIS_PORT` / `NERVA_HUB_URL` match what you open |
| The hub is down after crashing again and again; its log ends with "Nerva stopped a restart loop" | its last 5 runs each ended abnormally (did not start, exited with an error, crashed, or were killed without a record) within 10 minutes of starting. The next start then stopped before the server, the channels or any job started, and exited 0, which the service managers Nerva installs do not restart: NSSM and launchd, and systemd, which that start first told it had started (READY=1), so the exit counts as a success there and the unit shows as inactive, not failed. Every start also logs how the previous run ended ("the previous run (pid …) stopped (SIGTERM)", "… ended without a record", "… was killed while it was stopping"); the last 20 runs are kept in lifecycle.json in the data root | read the log of those runs for the cause (`nerva logs -n 100`), fix it, then start Nerva again: that start is allowed and gets five new tries. `python serve.py --safe-mode` starts it without your customizations. Docker (`restart: unless-stopped`) starts the container again after any exit, so there the stop only pauses the cycle |
| `readyz` = `readyz_status:503` for minutes | a boot dependency is not ready | `GET /readyz` names it; `nerva logs -n 100` shows why |
| `runtime_resolves` = `needs_token` | the route read is user-guarded | set `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN` for a hub on this machine) |
| `runtime_resolves` = `hub_unreachable` / `malformed_reply` / `command_center_status:500` | the hub died mid-reply, or something else listens on its port | `nerva logs -n 100`; restart with `python serve.py` |
| `runtime_resolves` = `cloud_auth_failed` / `cloud_forbidden` / `cloud_refused` | the cloud provider rejected the key the route uses | replace the key in **Admin → settings**, or route locally: `nerva config set llm.cloud_fallback never` |
| `runtime_resolves` = `cloud_not_configured` | a cloud route was chosen but holds no key | add the provider's key, or `nerva config set llm.cloud_fallback never` |
| `runtime_resolves` = `cloud_rate_limited` (still ok) | the provider answered 429; turns wait, the key stands | wait, or lower cloud use with `llm.daily_cost_cap_usd` |
| With several keys for one provider (`ANTHROPIC_API_KEYS`, `GEMINI_API_KEYS`), one key stops being used, or a Claude reply says `HTTP 402` or `all auth profiles exhausted` | the provider refused that key and Nerva sent the same request with the next key. A key whose account is out of credit (402) is left alone for an hour. A refused (401, 403) or rate-limited (429) key rests 30 seconds, doubling on each new failure up to 15 minutes. An outage or a timeout rests no key and is never sent again with another key. A streamed Claude reply shows the error once, and the next message uses the next key | add credit to the account (402) or replace the key (401, 403). `nerva auth pools` (admin) lists each key by its first four characters, whether it rests, why (out of credit, key refused, rate-limited), how long is left and what to do; `GET /api/llm/auth-profiles` gives the same as JSON (`state`, `reason`, `retry_in_s`, `remedy`). Restarting the hub tries every key again. `llm.auth_pool_strategy` picks how the keys take turns: `fill_first` (the default) stays on one key until the provider refuses it, and `round_robin` moves to the next ready key after each answer, which spreads the load but builds each key's prompt cache separately. It applies to the next answer, with no restart |
| With OpenRouter as the chat route, a HUD chat answers only `Eroare internă.` and the hub log has `chat stream runner error` followed by `ProviderRoutingInvalid: llm.openrouter_only: ...` (or another `llm.openrouter_*` setting). Where no data-handling check runs before the send, the answer is `[OpenRouter error]` and the log says `OpenRouter request refused before sending — provider routing (llm.openrouter_*) is unusable`. At start the log can say `OpenRouter provider routing refused, compatible route disabled`, and chat then does not use OpenRouter at all | one of the six `llm.openrouter_*` routing settings holds a value the settings page would refuse (empty, or the wrong type, written around it), or the settings store could not be read. Nerva then sends nothing rather than send the request without your restriction, as the vision and video routes already did. Before a chat turn sends your words, it checks where they may go (data handling), and that check reads the same settings, so it stops the turn first and the HUD shows only its generic error. The Trust page's data-handling list stays empty until the setting is repaired. A routing constraint Nerva does not offer (OpenRouter's `zdr`, `allow_fallbacks`, `max_price`, `quantizations`) is refused the same way, by name | the log names the setting, for example `llm.openrouter_only: ...`. Set that setting again, for example `nerva config set llm.openrouter_only anthropic`, or put back its default with `nerva config unset llm.openrouter_only`. Refused while the hub was running: the next request uses the repaired value, with no restart. Refused at start (`compatible route disabled`): the OpenRouter route stays off after the repair until the hub detects its routes again, so restart the hub. An unreadable store: follow the recovery sequence at the top of this page. To keep OpenRouter to a fixed list of upstream providers with no fallback outside it, set both `llm.openrouter_order` and `llm.openrouter_only` to that list |
| `runtime_resolves` = `cloud_unreachable` / `cloud_error` / `cloud_no_listing` | the provider said nothing usable about the key (network, outage, no model list) | check the network; `GET /api/security/posture` shows the egress policy |
| `runtime_resolves` = `hub_url_invalid` | `NERVA_HUB_URL` (or `JARVIS_HOST` / `JARVIS_PORT`) does not make a valid address | fix `NERVA_HUB_URL`, as in step 2 of the [recovery sequence](#recovery-sequence) |
| `runtime_resolves` = `route_unselected` / `provider_unresolved` / `router_unavailable` | no route chosen, an indirect fallback, or the router did not start | `nerva config get llm.backend_type`; set it to `lm-studio` or `ollama` explicitly; restart |
| `runtime_resolves` = `unreported` | the hub answered "not ready" without naming why — an older or partly started hub | restart with `python serve.py`, then re-run `nerva doctor`; `nerva logs -n 100` if it stays |
| `runtime_resolves` = `inventory_unavailable` / `residency_unknown` | the runtime would not list its loaded models | see [Ollama](#ollama) / [LM Studio](#lm-studio) |
| replies say "LLM unavailable" / degraded bubble | the local server stopped or the model was unloaded; or, with the tool loop on, an Ollama model without tool support (the log says "does not support tools") | [local model servers](#local-model-servers); for the tools case the "model has no tool support" row under [Ollama](#ollama) |
| answers got worse, shorter or forgetful | wrong model, truncated context, or a fallback | the ["feels dumber" checklist](#my-agent-feels-dumber) |
| forgot what I told it last week | memory is off (it is by default), the fact was never written, or it was written after this session started | step 11 of the ["feels dumber" checklist](#my-agent-feels-dumber) |
| `voice` = `voice_command_not_ready` | a TTS/STT command provider is configured but not armed, changed since approval, missing, or safe mode is on | the row names which; re-approve it in **Admin → settings** |
| `voice` = `capabilities_status:401` / `capabilities_status:403` | the hub refused the voice read: a hub reached from another machine may want a token, and the doctor sends `JARVIS_ADMIN_TOKEN` only to a hub on this machine | set `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN` for a hub on this machine) |
| `voice` = `capabilities_status:500` (any other code) / `hub_unreachable` / `malformed_reply` | the hub failed the voice read, died mid-reply, or something else listens on its port | `nerva logs -n 100`; restart with `python serve.py` |
| `config_sources` = `env_not_utf8:…` / `withheld_env_names:…` | a `.env` file is not UTF-8, or holds a mis-quoted multi-line value | re-save the file as UTF-8; quote the multi-line value |
| `config_sources` = `provenance_unavailable` / `provenance_unavailable:…` | the doctor could not load the hub's configuration code to build the table — a broken or partial install | `python scripts/bootstrap.py`, then re-run `nerva doctor`; the rest of the report is unaffected |
| an MCP server is missing from the list after an upgrade, and `nerva config check` shows `kept aside, not loaded` | the settings store's one-time entry check moved a saved server the loader could never use out of `mcp.servers`: an entry with no name, an earlier entry of a repeated name (the loader only ever loaded the last one), a transport this build does not speak (the deprecated `sse`), or a server with no command or URL to connect to. Nothing was dropped, and an alias such as `HTTP` or `readonly` was only rewritten as this build writes it | `nerva config retired` lists what was kept aside (credentials masked; a kept credential is stored encrypted); `nerva config retired --restore 7` (the id it shows) puts that entry back as it was saved, then restart the hub; `nerva config retired --purge 7 --yes` deletes the kept copy |
| `model_roles` = `model_roles_attention:…` | a role's provider is unknown/unsupported, or a variable is ignored | the row names the variable; fix it, see the [checklist](#my-agent-feels-dumber) |
| a scheduled job did not fire / did not arrive | timing, delivery, permission or skill problem | the [scheduled jobs tree](#scheduled-jobs) |
| autonomy did something unwanted | — | `nerva estop engage --reason "investigating"`, or `POST /api/security/kill-switch`; `nerva estop resume` lifts it |
| row `ocr` warn (`ocr_unavailable` / `ocr_partial:missing_pdftoppm`) | optional scanned-document OCR binaries (`tesseract` and `pdftoppm` on Linux/macOS, or Windows PowerShell for WinRT OCR) are missing | install `tesseract-ocr` and `poppler-utils` on Linux (`brew install tesseract poppler` on macOS) if you extract scanned PDFs or images in Workspace |
| row `ai_graph` warn (`ai_graph_stale`) | `docs/ai_graph.json` is out of sync with added or removed Python modules or skills in this checkout | rebuild the snapshot with `python scripts/ai_graph.py build` |
| row `no_compromised_pkg` warn (`compromised_version_installed`), and the log says `security advisory: … is a known-compromised release` at every start | the hub's interpreter holds a release on Nerva's list of known supply-chain compromises (for example `litellm` 1.82.7 or 1.82.8, `mistralai` 2.4.6). Its code may already have read the credentials on this machine | stop the hub, uninstall the package with the hub's `.venv` active (`pip uninstall <package>`), rotate every key this machine holds, and check those accounts for access you did not make. Once the release is gone the warning stops by itself. If you must keep it installed for now, `nerva doctor --ack <advisory-id>` stops the start-up warning |
| row `no_compromised_pkg` warn (`acknowledged_still_installed`) | you acknowledged the advisory, but the compromised release is still installed. An acknowledgement only stops the start-up warning; it never hides the package, and it covers only the release it saw | uninstall the release as in the row above; the row turns ok when it is gone |

## "My agent feels dumber"

Quality regressions are almost always configuration, not the model getting worse. Check in
this order — the first ones are the most common and the cheapest to rule out:

1. **Is it the model you think it is?** `nerva status` (`model:` and `runnable:` lines) and
   the doctor's `runtime_resolves` row (`resolves:PROVIDER/MODEL`). A swapped default
   (`nerva config get llm.default_model`) or the wrong backend
   (`nerva config get llm.backend_type`) is the most common cause.
2. **Did routing change models?** Check [Provider Quota](DAILY_USE_P0.md#check-daily-cloud-spending)
   for today's estimated spend, calls without a price and the effective
   `llm.daily_cost_cap_usd`. A limit can keep an automatic turn local or
   stop a cloud-only turn. If the meter failed to save, check the last
   committed total against the provider before restarting. Also check
   `llm.hybrid_local_max` and `llm.cloud_fallback` with `nerva config list llm`.
3. **Is the context window truncated?** On Ollama, a model without a `num_ctx` parameter
   runs at the server's small default and silently drops the start of the conversation:
   set `nerva config set llm.ollama_num_ctx 32768`. On LM Studio the context length is
   chosen when the model is loaded — reload it with a larger one.
4. **Is the fixed prompt eating the window?** `nerva prompt-size --window 8192` (use your
   model's window) compares what a fresh turn costs before anyone speaks against the
   window. A floor near the window leaves no room for the conversation.
5. **Is the answer length capped?** `llm.max_tokens` (0 = auto: the loaded model's context)
   — a small value cuts answers short. `nerva config set llm.max_tokens 0`.
6. **Sampling and reasoning.** `llm.temperature` (default 0.7; high values ramble) and
   `llm.reasoning_effort` (empty asks for nothing; cloud models only).
7. **Are its tools and skills there?** `nerva inspect jarvis --section tools` and
   `nerva inspect jarvis --section skills`; a skill switched off shows in
   `nerva skills list`. The agent tool loop is opt-in: `llm.tool_loop_enabled`. With it on,
   two symptoms point at the model rather than the tools. On Ollama, a model without tool
   support fails every turn with "The local Ollama model can't call tools" (the hub log
   says "does not support tools") — see the "model has no tool support" row under
   [Ollama](#ollama). A reply that shows a tool call as text (`{"name": …, "arguments": …}`)
   instead of running it means a model that takes tools wrote the call into its answer —
   see the "tool calls appear as text" rows under [local model servers](#local-model-servers).
8. **Is it in safe mode?** Safe mode drops your skills, overlays and the memory a turn is
   given. `GET /healthz` says so; restart without `--safe-mode`.
9. **Is a role pointed somewhere unexpected?** The doctor's `model_roles` row lists which
   model does which job (deep, vision, approval judge); `model_roles_attention:…` names the
   role whose provider is unknown or unsupported, or whose variable is ignored — fix that
   variable. On LM Studio
   `JARVIS_ROLE_APPROVAL_JUDGE_MODEL=active` reuses the loaded model instead of loading a
   second, smaller one next to it.
10. **Is the session simply long?** A long conversation is compacted; start fresh with
    `/new` (the `sessions.reset_triggers` setting), or
    `nerva sessions continue SESSION_ID --request-id REQUEST_ID` to carry the retained
    context into a new session.
11. **Did it forget something you told it?** Memory is a few selected facts, not a
    transcript: two bounded rings — the agent's notes and your profile, 20 facts each —
    shown to every turn. Both need `cognition.enabled` (the cognition master switch, off
    by default) and `cognition.memory_enabled`. A fact gets in only when it is written:
    by the model's `memory` tool (your own turns in the HUD or the voice loop, with
    `llm.tool_loop_enabled` on; a full ring refuses the add rather than dropping the
    oldest fact), or by the per-turn review (`cognition.review_enabled`, off by default).
    The rings a turn sees are frozen for the session and the day, so a fact written now
    reaches the prompt at the next session (`/new`) or the next day. `GET /api/memory/core`
    lists both rings — check the fact is there. The prompt shows at most 2,200 characters of
    the agent's notes and 1,375 of your profile: `nerva memory status` says how many
    characters each holds and whether older entries are left out over that budget (the
    newest are kept), and how many are `[BLOCKED]` as prompt-injection. `nerva memory reset
    [--target memory|user]` erases a store for good after a typed `yes`; `nerva memory off`
    takes both out of every prompt (whatever product posture is selected) and keeps the
    per-turn review and the nightly reflection from adding to them, without erasing
    anything, and `nerva memory on` brings them back. The budget counts what a store holds,
    and nothing is ever dropped to make room: the memory tool refuses a write that would take
    a store past it and tells the model the store's usage, and the review and the reflection
    are refused the same way (a fact over 300 characters too) — `/refine` then says
    `N fact(s) found but not kept: the user ring is full (1,360/1,375); remove or replace
    entries first`, and the intent log has a `memory.write_refused` record; remove or replace
    entries (the memory tool in an owner turn, or `nerva memory reset`) to let new facts in.
    A store already over its budget (saved before it, or edited by hand) keeps its facts, the
    prompt leaves the oldest out, and nothing new lands until it is under. The Long-Term
    Memory panel shows the same sizes and offers the off switch and the reset. A turn that has read untrusted content (an
    inbound message, web text, a tainted recall) cannot write memory: the tool refuses with
    `memory_untrusted_turn`, so tell it the fact again in a fresh turn of your own. Older conversations are a separate,
    searched store: `memory.recall_enabled` (off by default) adds the
    `memory.recall_top_k` best hits to a turn, and only what was stored is found —
    `MEMORY_EMBED_TURNS=true` stores every turn, `POST /api/memory/remember` one fact;
    `GET /api/memory/search` (with `q`) shows what a recall would find.

## Local pilot check

`nerva doctor --local-pilot` is a read-only check of a hub already running on this
computer: it starts nothing and runs no model. Each failed row names its reason:

- `local_hub_required` — the hub address is not a loopback HTTP(S) URL (or carries
  credentials, a query or a fragment), so no request was sent. Run it on the hub computer.
- `server_not_running`, `hub_url_invalid`, `readyz_bad_reply`, `readyz_status:` — the hub
  row: the same readiness reasons as the recovery sequence; the other rows are skipped.
- `hub_unreachable`, `http_status:`, `malformed_reply`, `reply_too_large` — a metadata read
  failed: the hub stopped answering, refused the admin token (`http_status:401`/`403`), or
  sent a reply that is not a small JSON object.
- `configured_model_not_verified` — `/api/models/local` does not show the selected Ollama or
  LM Studio model as configured, available and resident: load it, or pick an installed one
  in Admin, then re-run.
- `fallback_not_verified_never` — `llm.cloud_fallback` is not `never` in
  `/api/admin/settings/llm`: set it with `nerva config set llm.cloud_fallback never` for a
  strict-local pilot (settings can take about 30 s to apply).
- `mcp_catalog_unavailable`, `memory_tool_missing_or_ambiguous`, `memory_read_hint_missing`,
  `memory_query_schema_incompatible` — the MCP catalog at `/api/mcp/server/rpc` did not list
  exactly one read-only `route_memory_search` taking a text `q`: check that the hub's MCP
  server is enabled and authenticated.

## Local model servers

Two rows of the doctor look at the servers, and they look at different addresses:

- The `runtimes` row probes the **default loopback ports only** — Ollama at
  `127.0.0.1:11434`, LM Studio at `127.0.0.1:1234` — whatever the settings say. Its detail
  reads `ollama=…;lm_studio=…`. `no_local_runtime` means neither answered there.
- The `runtime_resolves` row is the hub's own verdict, made with the addresses the hub uses:
  `llm.ollama_url` / `llm.lm_studio_url` (environment overrides: `JARVIS_OLLAMA_URL` /
  `JARVIS_LM_STUDIO_URL`); `llm.backend_type` picks one (`auto`, `lm-studio`, `ollama`).

So a server on a custom port shows `=connection_refused` in `runtimes` even when the
setting is right — trust `runtime_resolves` then. And a wrong `llm.*_url` shows as
`runtimes` ok with `runtime_resolves` = `provider_offline`.

| Failure mode | What you see | Fix |
|---|---|---|
| no server on the default ports | `runtimes` = `no_local_runtime` | start Ollama or LM Studio; if one runs on a custom port, check `runtime_resolves` instead |
| the probe itself broke | `ollama=probe_error:…` / `lm_studio=probe_error:…` (the exception's name) | a local firewall or proxy intercepts loopback; re-run, then check `runtime_resolves` |

### Ollama

| Failure mode | What you see | Fix |
|---|---|---|
| server not running | `ollama=connection_refused`; `runtime_resolves` = `provider_offline` | start `ollama serve` (or the Ollama app) |
| wrong address / port in the setting | `ollama=ok` (or Ollama runs elsewhere) but `runtime_resolves` = `provider_offline` | `nerva config get llm.ollama_url`; set it to where Ollama listens: `nerva config set llm.ollama_url http://127.0.0.1:11434` (or `JARVIS_OLLAMA_URL`) |
| server busy or hung | `ollama=timeout` | the server is loading a large model or out of memory; wait, then restart it |
| server error | `ollama=http_status:500` (any `ollama=http_status:` code) | the Ollama log names it — usually a corrupt model file: re-pull it. A chat turn refused with "does not support tools" is not a corrupt file: see "model has no tool support" below |
| model not pulled / not loaded | `configured_not_resident` (the detail lists `resident=` models) | `ollama pull MODEL`, or switch to a resident one: `nerva config set llm.default_model MODEL` |
| no model list | `inventory_unavailable` / `residency_unknown` | an old Ollama, or a proxy in the way; update Ollama |
| context silently truncated | the agent forgets the start of the conversation | `nerva config set llm.ollama_num_ctx 32768` (0 = the model's own `num_ctx`) |
| slow first reply after idle | the model was evicted to make room | Nerva pins its model on warm-up; keep other Ollama clients from loading models next to it |
| model has no tool support | with `llm.tool_loop_enabled` on, every turn answers "⚠️ The local Ollama model can't call tools. Pick a model whose `ollama show` lists tools, or turn the tool loop off: nerva config set llm.tool_loop_enabled false", and `nerva logs -n 100` shows `server said: {"error":"MODEL does not support tools"}` (Ollama refuses a chat that offers tools to such a model) | `ollama show MODEL` lists `tools` under Capabilities when the model has them — pull a model that does and `nerva config set llm.default_model MODEL`, or switch the loop off: `nerva config set llm.tool_loop_enabled false` |
| tool calls appear as text instead of running | with `llm.tool_loop_enabled` on, the reply holds JSON like `{"name": …, "arguments": …}` and nothing ran | the model takes tools (`ollama show MODEL` lists `tools`) but wrote the call into its answer instead of making it — its template and Ollama's parser disagree, or the model is too small to follow the format: update Ollama and re-pull the model, use a larger or instruct variant, or switch the loop off: `nerva config set llm.tool_loop_enabled false` |

### LM Studio

| Failure mode | What you see | Fix |
|---|---|---|
| app open but server off | `lm_studio=connection_refused`; `provider_offline` | **Developer → Start Server** in LM Studio, or ask in chat "start LM Studio" (needs `llm.control_enabled` and `llm.chat_control`) |
| wrong address / port in the setting | `lm_studio=ok` (or the server runs elsewhere) but `runtime_resolves` = `provider_offline` | `nerva config get llm.lm_studio_url`; set it to where the server listens: `nerva config set llm.lm_studio_url http://127.0.0.1:1234` (or `JARVIS_LM_STUDIO_URL`) |
| server busy | `lm_studio=timeout` | a model is loading; wait |
| server error | `lm_studio=http_status:500` (any `lm_studio=http_status:` code) | the LM Studio developer log names it; reload the model |
| no model loaded | `configured_not_resident` / `residency_unknown` | load the model named by `llm.default_model`; a model unloaded mid-turn is retried once so LM Studio can load it on demand |
| context length too small | short memory, cut-off answers | reload the model with a larger context length; keep `llm.max_tokens` at 0 so answers use it |
| two models fighting for VRAM | slow turns, out-of-memory | `JARVIS_ROLE_APPROVAL_JUDGE_MODEL=active` reuses the loaded model for the approval judge |
| tool calls appear as text instead of running | with `llm.tool_loop_enabled` on, the reply holds JSON like `{"name": …, "arguments": …}` and nothing ran | the model has no native tool calling: update LM Studio and load a model it marks as tool-capable, or switch the loop off: `nerva config set llm.tool_loop_enabled false` |

## Scheduled jobs

Start every job problem with `nerva jobs doctor` (admin; `GET /api/jobs/doctor`): it exits
non-zero while `problems` is not empty, and each problem names a code. Then follow the
branch for that code. `nerva jobs status JOB_ID` and `nerva jobs runs JOB_ID` show one
job's configuration and its last attempts.

### Timing

- For `scheduler_pulse_waiting`, refresh after 15 seconds. For `scheduler_pulse_stale` or `scheduler_pulse_unavailable`, check whether the hub slept, stalled or restarted. Compare the process ID and last callback in [Scheduled jobs](automations-operations.md#check-the-scheduler-and-missed-runs).
- For `recovery_incomplete`, `recovery_failed`, `recovery_skipped` or `recovery_unavailable`, inspect retained slots, run history and actual deliveries before retrying. Some work may already have run.
- For `scheduler_not_running` or `scheduler_unreadable`, check whether the scheduler is paused, stopped or inaccessible. Is the hub
  in safe mode (`GET /healthz`)? Safe mode puts no owner job on the scheduler: restart
  without `--safe-mode`. Otherwise restart the hub. While it is down, `nerva jobs tick`
  fires due jobs once by hand (it refuses while the scheduler runs).
- `not_registered` — the job is active but not on the scheduler: `nerva jobs pause JOB_ID`
  then `nerva jobs resume JOB_ID` re-arms it.
- `missing_next_run` / `invalid_next_run` — the schedule produced no usable next time:
  re-enter it with `nerva jobs edit JOB_ID --when "every weekday at 7"` (plain words or a
  five-field cron).
- `overdue` — the next run is in the past: the hub was asleep or blocked at that slot. There
  is no catch-up burst; it fires at the next slot, or `nerva jobs run JOB_ID` now.
- `health_recording_failed` — the scheduler could not save its outcomes (a full disk or a
  read-only data root): the doctor's `data_root_writable` row says which.
- `last_run_failed` — the last run raised or reported failure: `nerva jobs runs JOB_ID`
  shows the attempts, `nerva logs -n 100` the error.
- `last_run_missed` — the slot passed while the hub was down or the machine slept.
- `last_run_max_instances` — the previous run was still going; make the schedule sparser.
- **Fires at the wrong hour** — schedules use the scheduler's time zone, which is the
  machine's (`scheduler.timezone` in the doctor output). Fix the machine's time zone (or
  `TZ` for the service) and restart.
- **Did not fire right after creation** — by default only an ask, brief, task or script
  job on an interval cadence fires at once, and not during quiet hours or when its first
  slot is near; a calendar schedule, a reminder or a repeat-limited job waits for its
  first slot. `--first-run` on `nerva jobs create` fires a recurring job once now — never a
  one-shot job, which runs only at the time it was given. `nerva jobs run JOB_ID` fires an
  existing one.
- **A one-shot job stopped counting as runnable after it fired** — expected, not a failure:
  a one-shot runs once. It stays in `nerva jobs list` with its last run, leaves the header's
  runnable count and the scheduler, and `nerva jobs doctor` no longer checks it; running it
  again is skipped with "one-shot already ran". Create a new one for another time.
- **Paused itself** — after 3 consecutive failures a job pauses: `nerva jobs incidents`
  lists them; fix the cause, then `nerva jobs resume JOB_ID`.

### Delivery

- `delivery_needs_review` — one or more scheduled text deliveries are held, confirmed
  unsent, or unconfirmed. Review their receipts in Jobs. Retry only a confirmed unsent
  delivery. Acknowledge a held or unconfirmed one after checking the destination so
  an uncertain send is not duplicated.
- `model_unavailable` means a scheduled agent or its model configuration cannot run. Restore the selected model or correct the job, then [recheck before resuming](automations-operations.md#check-a-job-before-it-starts).
- `delivery_unavailable` means a required destination is unavailable for a direct ask or brief, or all destinations are unavailable for a model-backed script. Check the adapter and owner destination. The job pauses before preparing output and retains its run allowance.
- `channel_unavailable` warns about a missing or unconfirmed destination. Other targets or held deliveries can still work (the default
  is telegram). Connect it in **Admin → settings**, or deliver elsewhere:
  `nerva jobs edit JOB_ID --options '{"deliver":["voice"]}'` (`[]` disables delivery).
- `last_delivery_failed` — the channel refused or the transport failed: test the channel
  with `nerva send --channel telegram "test"` and read `nerva logs -n 100`.
- **Delivered but never seen** — the channel accepted the message and the target dropped
  it: the Telegram bot must be allowed to post in the target group or channel (in a
  channel, an admin with permission to post; in a group, not muted or restricted).
  `nerva send --channel telegram "test"` posts to the configured Telegram destination
  (`nerva send --list telegram` shows it) with no model call: if the test does not arrive
  either, the bot cannot post there, or the destination is not the chat you read.
- **Ran but nothing arrived at night** — during quiet hours (`ambient.quiet_hours_start` to
  `ambient.quiet_hours_end`) a job's message is held and delivered after; `nerva jobs list`
  says how many are held.
- **Urgent push did not arrive** — the daily interrupt budget (`autonomy.interrupt_budget`,
  default 4) is spent; the message waits.
- **Nothing is delivered at all** — the emergency stop holds delivery and job runs:
  `nerva estop status`.

### Permissions

- **`nerva jobs list` answers 401/403** — the jobs routes are admin-only: set
  `JARVIS_ADMIN_TOKEN` in the shell. Against a hub on another machine over plain http the
  CLI withholds `JARVIS_ADMIN_TOKEN` (it would cross the network in clear text) and says
  so: point `NERVA_HUB_URL` at an https address, or run the verb on the hub itself.
- **A script job waits** — a script needs a fresh approval on every run:
  `nerva approvals list`, then `nerva approvals accept 42` (the task id from the list).
- `script_unavailable` / `script_required` / `workdir_unavailable` — the script is missing
  or refused, `no_agent` was set without a script, or the working folder is not an approved
  one; the problem's reason names which. `nerva jobs status JOB_ID` shows the options to
  correct with `nerva jobs edit JOB_ID`.
- **Create/edit refused with a model warning (409)** — a pinned model is expensive or its
  vendor may train on prompts: rerun with `--confirm-expensive` or
  `--acknowledge-training` if you mean it.
- **Job ran but did nothing** — the emergency stop pauses new autonomous work:
  `nerva estop status`, then `nerva estop resume`.

### Skill loading

- `toolsets_unavailable` — the job names a toolset that is not installed. The doctor output
  lists the installed `toolsets`; reset with `nerva jobs edit JOB_ID --toolsets default`.
- **The skill the job needs is not used** — a job cannot pin skills (`skills` is listed under
  `unsupported_options`); it gets the skills its agent has with no human present:
  `nerva inspect jarvis --as internal --section skills`.
- **The job cannot use a tool the chat can** — a job runs with no human present (the
  `internal` posture). Without approval it is offered the ungated tools: `echo`, `time`,
  file reading and search, `web_search`/`web_extract`, `session_search`/`search_memory`,
  `execute_code`, the skill readers, the planners, `todo` and `canvas_point`.
  Approval-bound tools — `file_write`, `file_delete`, `terminal_run`, `video_analyze`,
  desktop control — are offered only when `llm.internal_actuation` is on. The `memory`
  tool is never offered (only your own turns write memory). A job's toolsets come from a
  fixed catalog — `basic`, `files`, `terminal`, `video`, `web`, `recall`, `code`, `skills`,
  `planning`, `desktop`, `image`, `voice`, `notes`, `checklist`, `canvas`,
  `cronjob` — and only narrow what the posture allows, never widen it (`notes` holds the
  `memory` tool, which a job still does not get). The owner can also switch groups off for
  every job (`agents.disabled_toolsets`) or set the default list (`llm.platform_toolsets`).
- `tool_policy_unreadable` — the doctor could not read that scheduled tool policy from the
  settings store, so it cannot say which groups a job gets. Run `nerva config check`; a
  store that is locked or corrupt is the usual cause.
- **The skill is switched off** — `nerva skills list` shows where each is off;
  `nerva skills on SKILL_NAME` switches it back.
- **The skill does not load at all** — a malformed `SKILL.md` is refused at discovery:
  `nerva skills lint PATH` names the error.
- **Only shipped skills appear** — the hub is in safe mode; restart without `--safe-mode`.
