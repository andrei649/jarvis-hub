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
   will not start). Any `FAIL` row (`python`, `venv`, `packages`, `locks_in_sync`, `update_finished`,
   `bind_is_loopback`, `data_root_writable`) means the hub cannot start — fix it first. Where the fix depends on
   how Nerva was installed, the row has `fix:` lines: copy them as they are. `python_too_old:…` →
   install Python 3.12+. `venv_missing`, `venv_broken` (the Python it was made with is gone),
   `packages_incomplete` (a package is missing or damaged) or a `lock_stale:` / `lock_missing:` row: the
   `fix:` line, or re-run `python scripts/bootstrap.py`. `versions_differ` is only a warning: the packages are
   whole but not the pinned ones, as after `./install.sh --unlocked`. `source_missing:…` → a `requirements*.txt` the lock is
   built from is gone from the checkout: restore it (`git status` shows it deleted), then
   re-run the bootstrap.
2. **Is the hub up?** The `readyz` row: `server_not_running` → start it with
   `nerva hub start` or `python serve.py` (`nerva hub status` tells a hub that is still starting,
   or that hangs, from none); `readyz_status:503` → it is still starting or a dependency is not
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
| row `venv` FAIL (`venv_missing` / `venv_broken`), `packages` FAIL (`packages_incomplete`) or `locks_in_sync` FAIL | no `.venv`, one whose Python is gone (after an upgrade of the system's Python), a package that is missing or lost a file, or a `requirements*.lock` out of sync with its `.txt` | the `fix:` line under the row; it fits how this copy was installed |
| row `install_method` warns (`unknown`) | the folder is no checkout, no unpacked release and no other install Nerva knows, or its installer is missing | run the doctor of the copy you use (`--root` names the folder), or install again ([INSTALL.md](INSTALL.md)) |
| row `install_method` warns (`data_in_program_folder`) | Homebrew or winget installed this copy and your data is in its folder, which the next upgrade deletes | before that upgrade follow the `fix:` lines: they copy the data and `.env` out, and `NERVA_USER_HOME` then names the new place |
| row `install_method` warns (`detector_unavailable`) | a file of Nerva itself is missing or cut short | `python scripts/update_repair.py --files`; a copy without git: unpack its release archive over the folder again |
| row `update_finished` FAIL (`update_cut_off`), or warned (`update_running` / `data_root_unknown`) | the computer or Nerva stopped in the middle of an update; the row names the step. `update_running`: one is being applied now. `data_root_unknown`: the settings name two data folders, so nobody can say where the record of an update lies | start Nerva again, which goes back to the version before it, or run `python scripts/update_repair.py` with Nerva stopped ([UPGRADE.md](UPGRADE.md#when-an-update-was-cut-off-h624-h695)). While one runs, wait for it. For `data_root_unknown` do what the row `data_root_writable` says, then run `doctor` again |
| `Missing dependencies: …` and `Damaged step: the packages` when Nerva starts | packages of the `.venv` are gone, often after an install that was cut off | `python scripts/update_repair.py` installs the pinned ones; your data is not touched |
| row `bind_is_loopback` FAIL (`non_loopback_without_token`) | `JARVIS_HOST` names a LAN address and no token is set: the hub refuses to boot | unset `JARVIS_HOST`, or set `JARVIS_ADMIN_TOKEN` before exposing it |
| The hub will not start: `Refusing to start: unparseable value for JARVIS_HARDENED` (or another flag), exit status 78 | a safety-posture flag is set to a spelling Nerva does not read, and falling back to its default would leave a wider posture than you chose | write `1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off` for the named variable in `.env` or the environment, then start again; [FLAGS.md](FLAGS.md) lists every posture flag and what a typo does to it |
| `nerva hub stop` says the hub is still running | it is in the middle of its start (it ends once it has started), or its event loop hangs: `nerva hub status` says `it does not answer` | wait, or `nerva hub stop --force`, which kills it: an answer it is writing is cut off, stored data is kept. Under a service manager use `nerva service stop` |
| The hub runs as a service and keeps going away | `nerva service status` names a restart loop with the ending of each start: stopped after five crashes, still tried again, or waiting for a port or a data folder something else holds | do what its line `to do:` says; `nerva service start` after a repair is let through |
| The hub stopped or restarted by itself, and you want to know why | each run leaves one record, in the `lifecycle` folder of the data root (the last 20): the signal that stopped it, a restart it asked for, a refused configuration, the type and place of an exception, a start that hung (`its start timed out`: told to stop and still not ready after four minutes), a native crash, or a kill it could not record itself. "Suspected out of memory" means the kernel killed some process for memory while the hub ran | `nerva service show` lists the last runs, `nerva status` names the last one when no hub answers, and the hub prints it as it starts. The details are in the log: `nerva logs -n 100` |
| The hub will not start: `the last 5 starts all ended abnormally, so this one stops here` | it crashed, or hung as it started, five times in a row under its service manager, waiting longer before each of the last three starts (30, 90 and 180 s: `so this one waits`), so it stops instead of crashing for ever (exit status 78, which the shipped services do not restart on; in a container it stays up without serving). Runs you started yourself never count, and neither does a start that could not get its port, its address or its data root: those are retried until they succeed | read the causes it lists, fix them (`nerva doctor`, or `python serve.py --safe-mode`), then start the service once: that start is let through. Approved work that had not started is still in its queue |
| The page says **Nerva could not start**, **Nerva stopped on this screen** or **This page could not load** | a file of the page did not load (often because an update replaced it), or the page itself broke. The page already reloaded itself, at most twice in five minutes, unless the hub did not answer, text on the page might have been lost, a reply was being written, or the browser keeps no session storage. The hub is a separate program and what it saved is still there | copy the text the screen gives back, start the hub if the screen says it does not answer, then choose **Reload page**. If it breaks again, restart the hub. **Details** holds the error; nothing is sent anywhere |
| An action in the HUD says **The hub ran out of storage space** (code `JARVIS-STORAGE-FULL`, HTTP 507, or the header `X-Nerva-Storage-Full: 1` beside the route's own answer) | the disk that holds the data root is full, or its quota is used up. After a failed write the hub tries to store a small file there; that is how it knows | free some space on the hub's machine, check whether the change was saved, then try again |
| The HUD opened from another device shows **SIGN IN TO NERVA** | the hub is reached over the network and this browser has no owner session | enter the owner secret: the admin token (`JARVIS_ADMIN_TOKEN`, or a managed one from `scripts/token_recover.py rotate admin`). A guest uses "I have a guest token" with the user token instead |
| Sign-in says no owner secret works on this hub (`no_owner_credential`, 409) | no admin credential was ever set up (then a browser on the same machine is already the owner), or the last one expired or was revoked. A guest token that is still valid works from other devices | on the hub's machine run `scripts/token_recover.py rotate admin` and sign in with the token it prints. A hub that never had an admin credential also takes `JARVIS_ADMIN_TOKEN` and a restart |
| The owner secret signs in, but the same value is refused as `X-Admin-Token`, or a guest token set in `JARVIS_USER_TOKEN` is never offered | the value has letters a browser cannot put in a header (for example `ă`) | use a token made only of ASCII letters, digits and signs, such as one from `scripts/token_recover.py` |
| Sign-in says "Too many failed attempts" (429) | 5 wrong secrets from this address in 15 minutes. (After 30 wrong secrets hub-wide, every further *wrong* one is slowed and answered 429 too; the right secret always gets in.) | wait the time shown, or type the secret carefully: a correct one is never refused by other addresses' failures. Header tokens and a browser on the hub's own machine are never throttled |
| The hub's page says "Not signed in" after the identity provider | the page names the reason. "This account is not the owner": the provider vouched for an account that `NERVA_OIDC_OWNER` does not name, or for an e-mail address it does not call verified. "Could not be reached": the hub's log says what happened. "Did not confirm": the client id, its secret or the redirect address at the provider is not the hub's; the log has the provider's code, such as `invalid_client` | put the subject shown on the page in `NERVA_OIDC_OWNER` if the account is yours; otherwise correct the setting ([steps](PHONE_ACCESS.md#sign-in-with-an-identity-provider)) and restart. The owner secret and one-time codes keep working |
| Sign-in says it needs HTTPS (`https_required`, 403) | the HUD was opened over plain `http://` from another device. This includes a device that reaches the hub through a port forward on the hub's own machine (an SSH or socat forward, or Windows netsh portproxy). Such a device arrives from loopback, but it opened the LAN address or a listed name rather than `localhost` or `127.0.0.1`, so the hub treats it as another device. A browser sends cookies to **every port** of that host, so any other service there could read and replay the session | (Nerva Workspace shows “This connection is not secure” for the same reason.) Put the hub behind HTTPS (a TLS proxy listed in `JARVIS_TRUSTED_PROXIES`, e.g. Caddy or `tailscale serve`), list the name you will open in `JARVIS_ALLOWED_HOSTS` (an IP address needs no entry) and restart the hub. On a network you trust you may set `JARVIS_ALLOW_INSECURE_SIGNIN=1` and accept that risk; a guest token, when the hub has one, works either way |
| Sign-in says a proxy changes the address (`origin_mismatch`) | a proxy in front of the hub rewrites the `Host` header, or does not say that the page is open over HTTPS, so the page's own address is not the one the hub sees | 1. list the name you open, without scheme or path, in `JARVIS_ALLOWED_HOSTS`: until now the hub saw only the proxy's own name, and once the proxy passes the real one on, a name that is not listed gets `400 host not allowed` on every page (an IP address needs no entry); 2. list the proxy's address in `JARVIS_TRUSTED_PROXIES` so the hub believes it; 3. make the proxy pass the original `Host` and the scheme (Caddy does both; nginx needs `proxy_set_header Host $http_host;`, `proxy_set_header X-Forwarded-Proto $scheme;` and `proxy_set_header X-Forwarded-For $remote_addr;`); 4. restart the hub and the proxy. A page opened over plain `http://` then meets the `https_required` row above. Nerva Workspace shows “Sign-in is not possible at this address” for the same reason |
| Every page answers `400 host not allowed` | the hub was opened by a name nobody listed; it refuses those so that a page on another site cannot reach it by pointing its own name at your machine | add the name to `JARVIS_ALLOWED_HOSTS` (comma-separated, no scheme or path, no wildcard) and restart. The hub's IP address and `localhost` always work |
| Signed in from another device, but the assistant's panels answer 403 "user routes disabled from network" | no `JARVIS_USER_TOKEN` is set: the user routes stay network-disabled for the admin token, and the session is no stronger than the token it was exchanged for (HF-1) | set `JARVIS_USER_TOKEN` (any value; guests use it) and restart |
| Signed out on every device at once, or a write answers `csrf token missing or wrong` (403) | the admin token was rotated or revoked (sessions end with the credential they were opened with), someone used Sign out everywhere, or the page holds a stale CSRF token. A session also lapses after 24 h without a click or a write (an open, idle HUD that only polls does not keep it alive) | sign in again; reload the page for the CSRF case. A browser that sends neither `Sec-Fetch-Site` nor `Origin` (very old) cannot use the session: use a current browser |
| `data_root_unresolved` during a profile check or Windows ACL repair | the selected profile, installation path or environment aliases could not be resolved | check the named profile and conflicting environment settings in the same shell that starts this hub. Repair the install if its runtime path resolver cannot load. Rerun the check before changing permissions. |
| **Send a test message** (Integrations, *In use now*) says “carried a key that is not the one saved now” | the running hub still holds the key it started with, for example after a hand edit of the environment | restart the hub, then send the test again |
| **Send a test message** says “not proven … this is not what you chose” | the settings choose another model than the one running: it was changed outside the page less than half a minute ago, your server does not list it, or another local model was loaded since | wait half a minute; or load the model you chose in LM Studio or Ollama and save it again; or press “use … now” on the line |
| Gmail or Google Calendar shows “no permission” | the Google sign-in was given without that permission (a box left unticked, or a sign-in from before Nerva asked for both) | press **connect** on that line and leave every box ticked |
| An approved write to an outside service (GitHub, Notion, Trello and the others), a post, a call, Gmail or Google Calendar fails with `sign_in_expired`, `scope_missing`, `action_denied` or `temporary_fault` | in that order: the stored key or sign-in expired or was revoked; it works but lacks a permission; the service does not allow this account to do that; the service was busy or could not be reached | follow `next_step` in the answer; when it says that it may have been carried out, look there first. The hub log names the service, the class and the HTTP status (for anything else also the kind of error), not the request or the key |
| *In use now* says a provider is chosen but “no key is set”, and Gemini answers | the chosen provider's key was removed, so Gemini stands in because it has one | save a key for the chosen provider, or choose another one, on the same page |
| A browser tab says “ChatGPT sign-in was not completed” or that the sign-in link has expired | the callback is single-use, and reopening it can show an error after a successful connection | return to **Connect → Integrations** in the same Nerva profile. Under **ChatGPT plan**, select **Refresh connection**. If it shows **connected**, choose **Show available models**. If it shows **not connected**, start a fresh sign-in with **Continue with ChatGPT** in the same browser. |
| A chat reply says “Your ChatGPT sign-in has ended”, or the **ChatGPT plan** row says that ChatGPT ended it | OpenAI no longer accepts the renewal: Nerva was removed in ChatGPT's settings, or the plan was not used here for 30 days | **Connect → Integrations → ChatGPT plan → Continue with ChatGPT**, then choose the model again. “ChatGPT plan could not be reached” is different: the sign-in is kept, so ask again once the network is back |
| row `data_root_writable` FAIL (`data_root_not_writable`) | the data root (`JARVIS_HOME`, else `memory_logs/`) is read-only or on a full disk | fix the folder's permissions / free space, or point `JARVIS_HOME` at a writable folder |
| row `data_root_private` warn (`data_root_on_windows_drive`) | Nerva runs in WSL and its data lies on a drive of Windows, where files have no rights of their own and databases can lock up | stop Nerva, move the folder into your home folder in the Linux, and name it in `NERVA_HOME` ([Nerva in WSL 2](WINDOWS.md#keep-nerva-and-its-data-in-the-linux)) |
| row `data_root_private` warn (`data_root_not_private` / `data_root_acl_unavailable`) | on Windows, the data root (`JARVIS_HOME`, else `memory_logs/`) inherits parent folder permissions that grant another local account access, so the settings lease refuses private-store writes | run `nerva doctor --fix-acl` (or `python scripts/doctor.py --fix-acl`) to restrict the directory ACL to your Windows account, SYSTEM and Administrators without touching child files |
| A chat bot stopped answering; `/status` channel row `health.state` = `fatal`, `fatal: unauthorized` (or `not_found`, `forbidden`) | the platform refused the bot token: it was revoked, regenerated or mistyped. The channel stops retrying, tells you on your other channel, and looks again every 10 minutes (`retry_in_s`) | run `nerva channels setup telegram` with the current token (if the token is in `.env`, change it there and restart the hub) |
| `health.state` = `retrying`, `error: network` / `server_error` / `conflict` | the connection drops; Nerva waits 1, 2, 5, 10, 30, then 60 s between tries (`retry_in_s`). `conflict` on Telegram: another program polls the same bot | check the network; stop the other poller (only one process may read a bot) |
| `the proxy in NERVA_PROXY refused …`, `… asks for a user name and a password`, `… does not answer`, or `cannot be used` | Your network's proxy, not the service, stopped the request | [`PROXY.md`](PROXY.md), "When something is refused"; `nerva doctor` says whether the proxy answers |
| `error: proxy_error`, `error: tls_error`, or `fatal: invalid_proxy` on the Telegram row | `proxy_error`: the proxy could not be reached or did not open the connection to `api.telegram.org`. With `TELEGRAM_PROXY` set, the bot never goes around it. `tls_error`: the certificate it was shown is not trusted. `invalid_proxy`: the address in `TELEGRAM_PROXY` cannot be used | `nerva channels test telegram` says which way the connection went and what failed. Correct the proxy with `nerva channels setup telegram`, or remove it there with `-`. For `tls_error` behind a proxy that inspects traffic, set `NERVA_CA_BUNDLE` to its root certificate |
| A send or a job fails with `no channel is named #…` | the name was never declared, or was removed | send `/channels` to see the names, then `/channels name <name>` in the chat it should mean, and retry |
| Nerva does not know about a message it sent itself | the hub log has `a message sent to … was not added to its conversation` with the reason: the conversation stayed busy, or its transcript could not be read. The message was delivered | reply with the text quoted; if the reason is `Existing transcript unavailable`, send `/new` in that chat |
| A reply never arrived | see its receipt: `GET /api/channels/deliveries` (`state`: `failed`, `partial`, `unknown`, or `skipped` + `dead_target`). `unknown` means Nerva cannot tell whether it arrived. A reply in a Telegram chat goes out again by itself, up to 24 hours later and three tries in all: once the channel works again if it surely never left, otherwise after the next restart, under a line that starts with `Recovered reply` because it may be a duplicate. `kept` on its receipt says its text still waits. It is given up when the chat is gone or the person may no longer write to the bot, and it waits while the emergency stop or safe mode is on. Approved inbox replies, cards, scheduled jobs, the answers of background tasks and recurring instructions (their review is in **Background work**) and what `nerva send --channel telegram`, the API or a webhook sent are not repeated this way | for a `dead_target` (the chat blocked or removed the bot) write to the bot from that chat, or `POST /api/channels/dead-targets/clear` |
| An inbox reply you approved shows `send_failed`, reached the chat twice, or was not sent again when its task ran again | Nerva tracks each approved reply under one key. When its task runs again within 24 hours of the first send (after a hiccup or a restart), a reply that went out is not sent twice and shows once in the thread, one that may have arrived (`unknown`) is not resent, and one that surely did not leave is tried again. After those 24 hours the key is no longer recognised, and a reply that went out is sent again; not after a crash, though: as the hub starts, a reply it was delivering when it died is settled by its receipt, however old. It is marked done if it went out, sent if it provably did not, and otherwise failed with `delivery`: `unknown` (it may have arrived) or `no_receipt` (nothing left to tell by). A reply that went back to your decision inbox (for example recalled when you switch the approval mode to `off`) and that you approve again, edited or not, counts as a new one: if it had already gone out, it is sent and shown again. A reply is also held back when its receipt cannot be written | read its receipts with `GET /api/channels/deliveries`: `skipped` + `duplicate` is the retry that was held back. Before you approve a reply that came back to the inbox, look in the chat: if the reply is already there, reject it instead. If the chat does not have the reply, send it again as a new reply; if no receipt was written, check the data folder with `nerva doctor` |
| Messages sent while Nerva was down were not answered | only the last 6 hours and 20 messages are caught up after a restart (`backfill` counts on the `/status` channel row); a command typed while it was down is never run, nor is one of your own words that start a new conversation (`sessions.reset_triggers`), and you are told to send it again; a button tapped while it was down is answered "not applied". A message that still waited behind another answer when Nerva stopped is answered after the start. One Nerva was already working on is not run again (an answer that was ready is delivered). An inbox reply you had approved is different: if it had not gone out, it is delivered after the restart | resend, or tap the card again; widen `JARVIS_CHANNEL_BACKFILL_WINDOW_S` / `JARVIS_CHANNEL_BACKFILL_MAX` (24 h / 200 at most) |
| A Telegram command was answered "reached Nerva late … not run" | Telegram delivered it more than 15 minutes after you sent it (a stuck queue), so it was treated like a message sent while Nerva was offline | send it again; `JARVIS_CHANNEL_LATE_DELIVERY_S` sets the limit (0 turns the guard off) |
| The right pairing code no longer lets a sender in: `POST /api/channels/pairing/request` answers `pending` | five wrong pairing codes in a row, from any sender on any channel and however far apart, close code checks for one hour. Until then no code is looked at, the right one included, and the answer is the one a wrong code gets. A restart does not end the hour | `nerva pairing list` says how many minutes are left. Let the sender in by hand (`nerva pairing approve telegram 123456`, or the HUD **SENDER PAIRING** card), or set a new code on that card, which ends the lock at once. Pairing links keep working throughout |
| Someone in a Telegram group mentioned the bot, got no answer, and is not under **SENDER PAIRING** | only a direct message asks to be paired. In a group, a sender who is neither paired nor allowlisted is ignored and not recorded, so a busy group cannot fill the pending list | ask them to send the bot a direct message, then approve that request (`nerva pairing approve telegram 123456`, or the HUD **SENDER PAIRING** card). Once approved they are answered in the group too |
| The bot stopped answering in a chat, a topic or at some hours | a rule of `channels.inbound_rules` holds there, or the stored rules are not valid (then no group is answered) | HUD **Channels**, **who is answered, and when**: the list at the bottom says where messages were left unanswered and by which rule; change or remove the rule there. For a table that is not valid: `nerva config unset channels.inbound_rules` |
| Someone wrote to the bot directly, got no answer, and is not under **SENDER PAIRING** | 50 new senders already asked in the last ten minutes, on all channels together, or `channels.unknown_dm` is `ignore` (then nobody is listed). `held_senders` on the `/status` channel row counts every held message | decide on the requests that wait (`nerva pairing list`): each decision frees a place, and so does the end of the ten minutes. Then the person writes again. A pairing link from the **SENDER PAIRING** card works at once |
| HUD does not load; `readyz` = `server_not_running` | the hub is not running, or listens on another port | `python serve.py`; check `JARVIS_PORT` / `NERVA_HUB_URL` match what you open |
| `readyz` = `readyz_status:503` for minutes | a boot dependency is not ready | `GET /readyz` names it; `nerva logs -n 100` shows why |
| You changed something and do not see it, or `running_hub` = `wrong_build:…` | the hub you opened is not the one of this checkout. The row and **Runtime details** (the version at the bottom of the HUD) show its revision, port, profile, process id and who started it. `old_revision`: it started before the last update. `other_checkout` / `other_interface`: it runs from another folder. `other_profile` / `other_data`: it keeps its data elsewhere. `wrong_build:older_hub`: it predates this report | the row says which: restart the hub for `old_revision`; otherwise open this checkout's own hub, or name its address in `NERVA_HUB_URL` |
| `running_hub` = `needs_token` | the build report is user-guarded | set `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN` for a hub on this machine) |
| `running_hub` = `hub_unreachable` / `malformed_reply` / `reply_too_large` / `http_status:500` | the hub died mid-reply, or another program listens on its port | `nerva logs -n 100`; restart with `python serve.py` |
| `host_resources` = `low:memory` / `low:disk` | memory, or a disk Nerva uses, is at least 85% used. The doctor reads this itself, so it also answers while the hub is down | close programs or choose a smaller local model; free space on the disk the row names, or point `JARVIS_HOME` at another drive |
| `runtime_resolves` = `needs_token` | the route read is user-guarded | set `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN` for a hub on this machine) |
| `runtime_resolves` = `hub_unreachable` / `malformed_reply` / `command_center_status:500` | the hub died mid-reply, or something else listens on its port | `nerva logs -n 100`; restart with `python serve.py` |
| `runtime_resolves` = `cloud_auth_failed` / `cloud_malformed_key` / `cloud_forbidden` / `cloud_refused` | the cloud provider rejected the key the route uses, or the key holds a character no key has and was not sent | replace the key in **Admin → settings**, or route locally: `nerva config set llm.cloud_fallback never` |
| `runtime_resolves` = `cloud_not_configured` | a cloud route was chosen but holds no key | add the provider's key, or `nerva config set llm.cloud_fallback never` |
| `runtime_resolves` = `cloud_rate_limited` (still ok) | the provider answered 429; turns wait, the key stands | wait, or lower cloud use with `llm.daily_cost_cap_usd` |
| `runtime_resolves` = `cloud_not_proven` / `cloud_listing_denied` (still ok) | the provider answered, but nothing in its answer shows that it accepted the key; or it knows the key, which may not list models | send one message: the first turn is the test. [Provider keys](#provider-keys) says when this happens |
| With several keys for one provider (added with `nerva auth add <provider>`, or listed in `<PROVIDER>_API_KEYS`), one key stops being used, or a Claude reply says `HTTP 402` or `all auth profiles exhausted` | the provider refused that key and Nerva sent the same request with the next key. A key whose account is out of credit (402) is left alone for an hour. A refused (401, 403) or rate-limited (429) key rests 30 seconds, doubling on each new failure up to 15 minutes. Gemini and xAI answer a wrong, expired or revoked key with a 400 that says so, and that counts as a refused key too; any other 400 does not. An outage or a timeout rests no key and is never sent again with another key; nor is a message the provider refused for what it says (a 403 about moderation or a content policy). When the 403 says that the account may not use the model, a chat message goes to the next key and no key rests. For an image question, the approval judge, and an approved image or video, Nerva does not repeat the refused request by itself; a refused key rests all the same, so the next one takes another key. A conversation stays on the key it moved to | `nerva auth list` (or the HUD **CLOUD AUTH PROFILES** card) names the key that rests, why, for how long and what to do: add credit (402), replace the key (400, 401, 403), or wait (429). `nerva auth reset <provider>` uses the resting keys again now; a restart does not, the rest is remembered. If images fail because one account may not use the image model, its key does not rest and is asked again: remove that key, or choose a model every account may use |
| A key you removed with `nerva auth remove <provider> <key_id>` or `nerva auth logout <provider>` is still in `.env`, and the provider does not use it | removing a key records that it is not to be used, whichever place still supplies it, so that a restart cannot bring it back. Images, video, vision and the approval judge read the same record, and any request that would still carry the key to that provider is stopped before it is sent. OpenAI is two providers with one variable (`openai-responses` and `openai-compatible`): remove the key from both | delete the line from `.env` too. To use the key again, add it with `nerva auth add <provider>` or save it in **Integrations** |
| `nerva auth list` says `the hub's record of the … keys cannot be read` and the provider is off | the encrypted store (`security/secrets.enc` in the data folder) or its key is damaged, was replaced, or the hub may not read it. Nerva then cannot tell which keys you removed, so it uses none | restore the store and its key from the same backup, then restart |
| `the key of the stored secrets is kept in the computer's keychain and cannot be read` in the hub's log, or Integrations says so | the keychain is locked, its item was deleted, or the data folder came from another computer; the hub made no new key and nothing is lost | `nerva secrets keychain status` names the reason; unlock the keychain and restart the hub; without the item, `nerva secrets keychain recover` takes the recovery key |
| `runtime_resolves` = `cloud_unreachable` / `cloud_error` / `cloud_no_listing` | the provider said nothing usable about the key (network, outage, no model list) | check the network; `GET /api/security/posture` shows the egress policy |
| `runtime_resolves` = `hub_url_invalid` | `NERVA_HUB_URL` (or `JARVIS_HOST` / `JARVIS_PORT`) does not make a valid address | fix `NERVA_HUB_URL`, as in step 2 of the [recovery sequence](#recovery-sequence) |
| `runtime_resolves` = `route_unselected` / `provider_unresolved` / `router_unavailable` | no route chosen, an indirect fallback, or the router did not start | `nerva config get llm.backend_type`; set it to `lm-studio` or `ollama` explicitly; restart |
| `runtime_resolves` = `unreported` | the hub answered "not ready" without naming why — an older or partly started hub | restart with `python serve.py`, then re-run `nerva doctor`; `nerva logs -n 100` if it stays |
| `runtime_resolves` = `inventory_unavailable` / `residency_unknown` | the runtime would not list its loaded models | see [Ollama](#ollama) / [LM Studio](#lm-studio) |
| replies say "LLM unavailable" / degraded bubble | the local server stopped or the model was unloaded; or, with the tool loop on, an Ollama model without tool support (the log says "does not support tools") | [local model servers](#local-model-servers); for the tools case the "model has no tool support" row under [Ollama](#ollama) |
| answers got worse, shorter or forgetful | wrong model, truncated context, or a fallback | the ["feels dumber" checklist](#my-agent-feels-dumber) |
| forgot what I told it last week | memory is off (it is by default), the fact was never written, or it was written after this session started | step 11 of the ["feels dumber" checklist](#my-agent-feels-dumber) |
| `voice` = `voice_command_not_ready` | a TTS/STT command provider is configured but not armed, changed since approval, missing, or safe mode is on | the row names which; re-approve it in **Admin → settings** |
| `voice` = `whisper_not_loaded` | faster-whisper is installed and its speech model could not be loaded, so nothing turns speech into text | the row quotes the reason. The first recording downloads the model, which needs the internet once; when memory is short, choose a smaller **Admin → settings → voice → `stt_model_size`**. See [VOICE.md](VOICE.md) |
| `voice` = `capabilities_status:401` / `capabilities_status:403` | the hub refused the voice read: a hub reached from another machine may want a token, and the doctor sends `JARVIS_ADMIN_TOKEN` only to a hub on this machine | set `JARVIS_USER_TOKEN` (or `JARVIS_ADMIN_TOKEN` for a hub on this machine) |
| `voice` = `capabilities_status:500` (any other code) / `hub_unreachable` / `malformed_reply` | the hub failed the voice read, died mid-reply, or something else listens on its port | `nerva logs -n 100`; restart with `python serve.py` |
| `config_sources` = `env_not_utf8:…` / `withheld_env_names:…` | a `.env` file is not UTF-8, or holds a mis-quoted multi-line value | re-save the file as UTF-8; quote the multi-line value |
| `config_sources` = `provenance_unavailable` / `provenance_unavailable:…` | the doctor could not load the hub's configuration code to build the table — a broken or partial install | `python scripts/bootstrap.py`, then re-run `nerva doctor`; the rest of the report is unaffected |
| an MCP server is missing from the list after an upgrade, and `nerva config check` shows `kept aside, not loaded` | the settings store's one-time entry check moved a saved server the loader could never use out of `mcp.servers`: an entry with no name, an earlier entry of a repeated name (the loader only ever loaded the last one), a transport this build does not speak (the deprecated `sse`), or a server with no command or URL to connect to. Nothing was dropped, and an alias such as `HTTP` or `readonly` was only rewritten as this build writes it | `nerva config retired` lists what was kept aside (credentials masked; a kept credential is stored encrypted); `nerva config retired --restore 7` (the id it shows) puts that entry back as it was saved, then restart the hub; `nerva config retired --purge 7 --yes` deletes the kept copy |
| `model_roles` = `model_roles_attention:…` | a role's provider is unknown/unsupported, or a variable is ignored | the row names the variable; fix it, see the [checklist](#my-agent-feels-dumber) |
| `task_mediation` = `mode_unreadable`, and the hub does not start | `JARVIS_TASK_MEDIATION` is not `off`, `hold` or `enforce` | correct the value or remove the line |
| `task_mediation` = `not_ready:…`, new tasks are refused, or the log says `the Action Kernel is off, so the hub refuses every new task` | signed task mediation is on (`JARVIS_TASK_MEDIATION`) and something it needs is missing: `kernel_off`, `signing_key_unreadable`, `signing_key_empty`, `head_no_access` (the account cannot read and replace the head file), `head_unreadable`, `record_broken` (the database, the head file and the key do not belong together), `older_tasks` and `older_cards` (queued without a valid signature), `refused_kinds`, or a database it could not read (`queue_not_checked`, `jobs_not_checked`) | each has a line under the row with what to do. For `kernel_off` set `JARVIS_ACTION_KERNEL=1` and restart. What each mode does is in [FLAGS.md](FLAGS.md#jarvis_task_mediation) |
| a scheduled job did not fire / did not arrive | timing, delivery, permission or skill problem | the [scheduled jobs tree](#scheduled-jobs) |
| autonomy did something unwanted | — | `nerva estop engage --reason "investigating"`, or `POST /api/security/kill-switch`; `nerva estop resume` lifts it |
| row `ocr` warn (`ocr_unavailable` / `ocr_partial:missing_...`) | a part is missing that Workspace reads scanned PDFs with. The row names it: the Python package `pypdfium2` or `pytesseract` in the hub's `.venv`, the `tesseract` program, a language of `NERVA_WORKSPACE_OCR_LANG`, or `NERVA_WORKSPACE_KILLABLE_EXTRACTION` while `NERVA_WORKSPACE_OCR` is on. Windows can use its own reader instead of the packages and the program | only if you want scanned PDFs read: run the step under the row. On Linux, `sudo apt install tesseract-ocr tesseract-ocr-ron` installs the program and Romanian, on macOS `brew install tesseract tesseract-lang`. Then `ocr-check` reads a test scan ([pilot guide](business/PILOT_GUIDE.md), section 4.1) |
| row `search_indexes` warn (`search_index_not_current`) | the word index beside the saved conversations or the facts lost entries, or SQLite cannot read it. No message and no fact is lost: a search reads the saved text itself and says so | search once (the chats' index is made again) or restart the hub (the facts' index); to rebuild with the hub stopped, see [a damaged search index](backup-rehearsal.md#when-a-search-index-is-damaged) |
| row `way_out` warn (`proxy_unusable` / `proxy_silent`) | the address in `NERVA_PROXY`, or this computer's own proxy setting, cannot be used, or that proxy does not answer; nothing goes to the internet meanwhile, the local model still answers | correct the address or start the proxy; `NERVA_PROXY=direct` goes out without one. See [`PROXY.md`](PROXY.md) |
| row `ai_graph` warn (`ai_graph_stale`) | `docs/ai_graph.json` is out of sync with added or removed Python modules or skills in this checkout | rebuild the snapshot with `python scripts/ai_graph.py build` |
| row `no_compromised_pkg` warn (`compromised_version_installed`), and the log says `security advisory: … is a known-compromised release` at every start | the hub's interpreter holds a release on Nerva's list of known supply-chain compromises (for example `litellm` 1.82.7 or 1.82.8, `mistralai` 2.4.6). Its code may already have read the credentials on this machine | stop the hub, uninstall the package with the hub's `.venv` active (`pip uninstall <package>`), rotate every key this machine holds, and check those accounts for access you did not make. Once the release is gone the warning stops by itself. If you must keep it installed for now, `nerva doctor --ack <advisory-id>` stops the start-up warning, and so does the button beside the release in Trust → Posture. A row that says `pinned by MCP server …` or `pinned by extension …` is about a release Nerva would fetch for that server or extension: take that version out of the server's command, or remove the extension. Only an exact pin can be recognised: a command that names no version is not judged |
| row `no_compromised_pkg` warn (`acknowledged_still_installed`) | you acknowledged the advisory, but the compromised release is still installed. An acknowledgement only stops the start-up warning; it never hides the package, and it covers only the release it saw, in the place it was | uninstall the release as in the row above; the row turns ok when it is gone |

## "My agent feels dumber"

Quality regressions are almost always configuration, not the model getting worse. Check in
this order — the first ones are the most common and the cheapest to rule out:

1. **Is it the model you think it is?** `nerva status` (`model:` and `runnable:` lines) and
   the doctor's `runtime_resolves` row (`resolves:PROVIDER/MODEL`). `runnable: yes` only
   says that the model works, so compare its name with the one you want. A swapped default
   (`nerva config get llm.default_model`) or the wrong backend
   (`nerva config get llm.backend_type`) is the most common cause. Set the default with
   `nerva config set llm.default_model MODEL`.
2. **Did routing change models?** Check [Provider Quota](DAILY_USE_P0.md#check-daily-cloud-spending)
   for today's estimated spend, calls without a price and the effective
   `llm.daily_cost_cap_usd`. A limit can keep an automatic turn local or
   stop a cloud-only turn, also below the limit when the next request could cost
   more than what is left. If the meter failed to save, check the last
   committed total against the provider before restarting. Also check
   `llm.hybrid_local_max` and `llm.cloud_fallback` with `nerva config list llm`.
3. **Is the context window truncated?** On Ollama, a model without a `num_ctx` parameter
   runs at the server's small default and silently drops the start of the conversation:
   set `nerva config set llm.ollama_num_ctx 32768`. On LM Studio the context length is
   chosen when the model is loaded — reload it with a larger one. `/context` says how much the
   model reads at once, and marks the number **estimated** when the server did not report it
   ([how Nerva plans with it](model-fallbacks.md#where-a-models-size-and-price-come-from)). `nerva model --measure MODEL`
   fills the window and says how much of it [really works](local-models.md).
4. **Is the fixed prompt eating the window?** `nerva prompt-size --window 8192` (use your
   model's window) compares what a fresh turn costs before anyone speaks against the
   window. A floor near the window leaves no room for the conversation.
5. **Is the answer length capped?** `llm.max_tokens` (0 = auto: the loaded model's context)
   — a small value cuts answers short. `nerva config set llm.max_tokens 0`.
6. **Sampling and reasoning.** `llm.temperature` (default 0.7; high values ramble) and
   `llm.reasoning_effort` (empty asks for nothing; cloud models only).
7. **Are its tools and skills there?** `nerva inspect jarvis --section tools` and
   `nerva inspect jarvis --section skills`, which shows only skills that add commands.
   `nerva skills list` shows every installed skill. `off everywhere` or `off on CHANNEL`:
   switch it back with `nerva skills on NAME`, then accept the task it names
   (`nerva approvals accept 12`); it runs within about a minute. This approval needs the
   Action Kernel: the command says so when `NERVA_ACTION_KERNEL=1` is not set. `missing`: a
   skill that ships with Nerva lost its files; put back the folder the line names, for example
   `git restore skills/weather` in the checkout (without the folder name, git also undoes
   your edits to the other shipped skills), or install a packaged Nerva again, and restart.
   A skill of your own that is not in the list is not installed: install it again, or put
   its folder back and restart.
   The agent tool loop is opt-in: `llm.tool_loop_enabled`. With it on, two symptoms point
   at the model rather than the tools. On Ollama, a model without tool support fails every
   turn with "The local Ollama model can't call tools" (the hub log says "does not support
   tools") — see the "model has no tool support" row under [Ollama](#ollama). A reply that
   shows a tool call as text (`{"name": …, "arguments": …}`) instead of running it means a
   model that takes tools wrote the call into its answer — see the "tool calls appear as
   text" rows under [local model servers](#local-model-servers).
8. **Is it in safe mode?** Safe mode drops your skills, overlays and the memory a turn is
   given. `GET /healthz` says so; restart without `--safe-mode`.
9. **Is a role pointed somewhere unexpected?** The doctor's `model_roles` row lists which
   model does which job (deep, vision, approval judge); `model_roles_attention:…` names the
   role whose provider is unknown or unsupported, or whose variable is ignored — fix that
   variable. On LM Studio
   `JARVIS_ROLE_APPROVAL_JUDGE_MODEL=active` reuses the loaded model instead of loading a
   second, smaller one next to it.
10. **Is the session simply long?** Ask `/context` right after a reply. *Earlier details* counts
    the names, numbers, dates, files and links said in the conversation that the model still had
    in front of it, and names the setting that sends more: only the latest `memory.context_window`
    messages go with a request (6 by default), and with `memory.context_compression` on, older ones
    become a summary once they are over `memory.compression_max_tokens`. *Prompt reuse* says why a
    reply took long to start: what changed near the top, so that the model had to read
    everything after it again. Name the missing detail in your message, or start fresh with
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
    Memory panel shows the same sizes and offers the off switch and the reset. In a turn that has read untrusted content
    (an inbound message, web text, a tainted recall) the tool saves nothing by itself: the
    change waits in the Long-Term Memory panel until you approve it. If the tool answers
    `memory_untrusted_turn`, the hub could not tell where the turn came from, so tell it the
    fact again in a fresh turn of your own. Older conversations are a separate,
    searched store: `memory.recall_enabled` (off by default) adds the
    `memory.recall_top_k` best hits to a turn, and only what was stored is found —
    `MEMORY_EMBED_TURNS=true` stores every turn, `POST /api/memory/remember` one fact;
    `GET /api/memory/search` (with `q`) shows what a recall would find.

## Provider keys

A key that is set is not a key that works. With the hub running, on the hub's own computer
and with `JARVIS_ADMIN_TOKEN` in the shell when the hub has one:

```
nerva doctor --providers
```

runs the usual check-up and also asks each configured provider, once per key, whether it
accepts the key. What is sent is one request that costs nothing: a model list, a read of
the account or of its own jobs, or, where the service has neither for this kind of key
(Alibaba coding plans, Kilo Code, Brave Search), a request that is empty on purpose. Only an
answer that says it is empty counts as accepting the key. No prompt, search, speech,
image or video is sent, nothing of yours is in the request, and each request is in the
egress ledger. An address you set yourself gets the same read a second time with no key: if
that is not plainly refused, the first answer proves nothing. The key itself and the provider's reply are never printed. Without `--providers` the
row reads `not_requested` and no provider is asked by it. **Settings → Provider check** shows the same rows in the HUD.

Each key is one line, with what happened and, after `do:`, what to do. A provider with
several keys (`ANTHROPIC_API_KEYS`, or added with `nerva auth add <provider>`) has one line per key, named
by its place; a key you removed is not asked.

| Line | Meaning |
|---|---|
| `ok` | the provider accepted this key. Brave accepts a key of any of its plans here, so its line also says to run one search |
| `FAIL` | the provider refused the key or did not answer, the hub would not send it (another vendor's address, or a pasted character that no key has, such as “…”), or the provider you chose has no key |
| `warn` | the provider answered without judging the key (rate limited, no model list at that address, a list that opens with no key, a key limited to some products that may not make this read). An OpenAI key without **Models: Read** is one of these: the line says that it may not list models, and it can still answer messages |
| `same` | another line asked about this very key, at the same address or for the same vendor; it is not counted again |
| `skip` | the key is set and was **not** sent; the line says why |

A key is named and not sent when:

- several providers read the same variable (`DASHSCOPE_API_KEY`, or `OPENAI_API_KEY` beside
  an `OPENAI_BASE_URL`): it goes only to the one you chose or saved it for;
- it belongs to an endpoint you added that is not the one in use, or to a signed provider
  package;
- it belongs to a model role (vision, video, approval judge) or to Codex images while that
  is switched off, not set up, or not allowed to leave this computer. Otherwise a role's
  key is asked about at that role's own address;
- the Nous sign-in has to be renewed first, which its next use does.

| Row `provider_keys` | Cause | Fix |
|---|---|---|
| `failing:2` | that many keys were refused or got no answer; the command exits 1. Two providers that read one variable count once; one key saved under two names counts twice, because both names need the new key | follow the `do:` line under each |
| `unverified:1` / `not_checkable:1` | nothing failed, but that many keys were not judged | read the line; the first real use is the test |
| `hub_down` / `hub_not_ready` / `hub_url_invalid` / `hub_unreachable` | the running hub asks the providers, and it could not be reached | step 2 of the [recovery sequence](#recovery-sequence). `nerva config env --credentials` lists which keys are set without the hub |
| `local_hub_required` | `NERVA_HUB_URL` points at another computer | run the command on the hub's computer: the admin token does not leave it |
| `needs_admin_token` | the hub refused the request | set `JARVIS_ADMIN_TOKEN` in this shell to the hub's admin token |
| `provider_check_status:500` (any other code) / `malformed_reply` | the hub failed the request, is older than the command, or something else listens on its port | restart with `python serve.py`, then re-run; `nerva logs -n 100` if it stays |

### "Nothing was sent: the OpenRouter routing setting …"

The `llm.openrouter_*` settings say which upstream providers may serve a request that goes to
OpenRouter: chat, images you send, video you have described, pictures you ask it to make, and
the approval judge when its address is OpenRouter's. The judge gives no opinion while a limit cannot
be used, or after you change one until you confirm its data handling again; the request waits for you.
Nerva does not send a request it cannot put under them, and Gemini does not answer it in their
place.

| Message | Cause | Fix |
|---|---|---|
| `the OpenRouter routing setting llm.openrouter_… holds a value that cannot be used` | the stored value is empty in the wrong way or is not one OpenRouter knows; the hub's log shows it | correct that setting in **Admin → Settings** or with `nerva config set llm.openrouter_only "[]"` (its name, then its value); the running hub takes it over |
| `… cannot be read` | the settings database could not be read | `nerva doctor` |
| `OpenRouter's Image API cannot apply llm.openrouter_require_parameters` | that API has no such field | choose an image model that OpenRouter serves through chat (`openai/gpt-5.4-image-2`), or turn the setting off |
| `not a routing constraint Nerva can apply` when you save | OpenRouter has the option, Nerva does not (`openrouter_allow_fallbacks`, `openrouter_zdr`, `openrouter_max_price` …) | use the six it lists. To allow no fallback provider, list the allowed ones in `openrouter_only` |

An answer that OpenRouter itself refused with 404 usually means that no provider of the model
meets your limits; the hub's log then names the settings to loosen.

### A message that got no answer

When a model call fails, the hub names the failure once and says what helps: under the reply
in the HUD, as an `ℹ` line in the owner's Telegram chat, and on the terminal's error output
after `nerva chat` (`nerva chat -z` also exits 1). A client finds the same in the turn's
`outcome.failure`: `code`, `source`, `title`, `action`, `provider`, `model`, `status`,
`retryable`, `retry_after` (seconds) and `billing_url`. What the provider wrote is never part
of it. A guest gets the code and the words, without the provider, the model or the account page.

`source` says who has to act: `provider`, `local` (your own LM Studio or Ollama) or `gateway`
(Nerva itself).

| `code` | What happened | Does Nerva ask again by itself? |
|---|---|---|
| `rate_limited` | too many requests | when the provider names a wait of at most 10 seconds: after that wait, twice at most. A longer wait is told to you |
| `overloaded`, `server_error` | the provider has too much work, or failed | twice at most |
| `unreachable` | no connection was made | once |
| `idle_timeout` | connected, then silent, or cut off before the answer was finished, also when a stream closed without a single word | no: the first request may still be running, and would be paid for twice |
| `context_overflow` | the conversation is longer than the model can read | no. `/compress` or `/new` |
| `billing` | the account has no credit left; the billing page is linked when Nerva knows it | no |
| `auth` | the key or the account was refused | no, but the next key of the same provider is tried |
| `content_policy` | the provider declined the message for what it says | no, and it goes to no other key |
| `model_not_found`, `not_found`, `rejected` | the request itself was refused | no |
| `not_sent`, `internal` | one of Nerva's own rules stopped the request, or Nerva failed | no. The log says which rule, or what failed |
| `deadline`, `no_model` | the time limit for one answer ran out, or there was no model to ask | no |

The waits differ a little each time, never take more than 20 seconds together, and end sooner
when the turn has little time left. Nothing is asked again once a part of the answer was shown.
A cloud model with a fallback list behind it (`llm.local_fallbacks`) is not waited for: the
next model in the list is asked at once. A model server of your own is not waited for either.

#### The model answered with nothing

A call can also succeed and bring no answer. Nerva tells two cases apart:

- **The output limit was reached first.** The reply says "The model spent its whole answer budget
  thinking" or "The model reached its output limit without an answer to show". The same request
  would end the same way and cost the same, so it is not sent again. (One exception: a thinking
  model on Ollama whose thinking can be turned off is asked once more without it.) Ask more
  narrowly, or raise `llm.max_tokens`. An answer whose words were cut is kept, with a notice that
  it may stop early.
- **The model stopped without a word.** The next model of your fallback list is asked, each row
  once. Without a row that may be used, the same model gets a short nudge: twice at most, once when
  a call used 50,000 tokens or more, and not again after the same empty reply twice in a row. Tools
  that already ran are not run again, and every call is counted in the usage. For ten minutes after
  an answer that ended empty this way, that model is asked only once per message, so a goal or a
  job that keeps calling it does not pay for the extra calls each time. It ends when the model
  answers.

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
| a local model cannot be chosen | "MODEL is not safe to choose: …" (`local_model_unsafe`) | the message names the reason and the way out: a longer context, a smaller model, or the size that was measured to work. See [why Nerva refuses a model](local-models.md#why-nerva-refuses-a-model) |
| a measurement ends without a result | "Not measured: …" | the message names it: not enough free memory for this context, a server that stopped or counts no tokens, or a model that changed meanwhile. Free memory or lower the context, then measure again |
| the model stops in the middle of thinking | "⚠️ The local … model stopped answering before it finished" (`idle_timeout`) | in this order: ask for less thinking (`/reasoning low`); raise `agents.agent_timeout_seconds`, or `agents.reasoning_timeout_seconds` for a thinking model (the hub waits for the server as long as the turn may last); if a proxy sits in front of the server, raise its idle limit |
| the conversation is longer than the model can read | "⚠️ The local … model cannot read this much" (`context_overflow`) | `/compress`, or `/new`, or load the model with a larger context |
| no server on the default ports | `runtimes` = `no_local_runtime` | start Ollama or LM Studio; if one runs on a custom port, check `runtime_resolves` instead |
| the server asks for a key | `ollama=http_status:401` / `lm_studio=http_status:401`; `runtime_resolves` = `provider_offline`; "asks for a key" beside its address in Integrations | enter the key there, or `nerva config set NERVA_LM_STUDIO_API_KEY` (`NERVA_OLLAMA_API_KEY`). "The key is not sent" says which address it was given for. See [a server that asks for a key](local-models.md#start-a-server). The `runtimes` row never sends a key, so it keeps showing 401 |
| a load is refused with "needs … GiB" | `no_room` | the message names the loaded models to unload first, or says that the model cannot fit here. See [load and unload](local-models.md#load-and-unload) |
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
| app open but server off | `lm_studio=connection_refused`; `provider_offline` | **Developer → Start Server** in LM Studio, or ask in chat "start LM Studio" (needs `llm.control_enabled` and `llm.chat_control`). In a room, a note or a workflow only what you wrote yourself is read as such a request |
| wrong address / port in the setting | `lm_studio=ok` (or the server runs elsewhere) but `runtime_resolves` = `provider_offline` | `nerva config get llm.lm_studio_url`; set it to where the server listens: `nerva config set llm.lm_studio_url http://127.0.0.1:1234` (or `JARVIS_LM_STUDIO_URL`) |
| server busy | `lm_studio=timeout` | a model is loading; wait |
| server error | `lm_studio=http_status:500` (any `lm_studio=http_status:` code) | the LM Studio developer log names it; reload the model |
| no model loaded | `configured_not_resident` / `residency_unknown` | load the model named by `llm.default_model`; a model unloaded mid-turn is retried once so LM Studio can load it on demand |
| the reasoning effort does nothing | the model thinks as much as before | the hub sends `llm.reasoning_effort`, or the effort chosen with `/reasoning`, only to a model that lists its levels in LM Studio (`/api/v1/models`, `capabilities.reasoning.allowed_options`), and only a level on that list. A model with just a switch is turned on, or off with `none`. Update LM Studio if the list is missing |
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
- For `scheduler_owned_elsewhere`, read the reason: it names the other process that owns the scheduler and what to do. The runtime coordinator beside a hub is a normal install and is reported only when it has sent no heartbeat for 45 seconds. Restart its service then: `sudo systemctl restart jarvis-runtime` or `docker compose restart runtime-coordinator`. Its supervisor starts it again, so stopping the PID does not help. To run without it, set `JARVIS_RUNTIME_COORDINATOR=0` before that restart. For any other process, stop the PID if you did not start it.
- For `scheduler_owner_unverified`, the lock or owner record beside `autonomy/jobs.db` cannot be used. Check free space, permissions and whether the data folder is on a network disk without file locks. Jobs keep running, but another process that schedules them would go unnoticed.
- For `wake_not_set`, the setting `jobs.wake` asks for the hub to be started for its next job, and the timer could not be set; the reason is in the line. On Linux check `systemctl --user status`. Without a timer service choose `file` and let another scheduler read `jobs/wake.json`, or `off`. See [Have the hub started for its jobs](automations-operations.md#have-the-hub-started-for-its-jobs).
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
- **Fires at the wrong hour** — your jobs use the app's time zone, whatever the machine's
  clock is set to (`scheduler.timezone` in the doctor output). Choose it under
  `general.timezone` in Settings and restart: a running hub keeps the zone it started with.
- `timezone_unavailable` — the doctor could not read that zone, or it is not a valid one.
  Choose it again under `general.timezone`.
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
- `model_unavailable` means a scheduled agent is missing or turned off, or its model configuration cannot run. Restore the agent or the selected model, or correct the job, then [recheck before resuming](automations-operations.md#check-a-job-before-it-starts).
- `delivery_unavailable` means a required destination is unavailable for a reminder, ask or brief, all destinations are unavailable for a script, or a media reminder can no longer be delivered as approved. Check the adapter and owner destination. The job pauses before preparing output and retains its run allowance.
- `channel_unavailable` warns about a missing or unconfirmed destination. Other targets or held deliveries can still work (the default
  is telegram). Connect it in **Admin → settings**, or deliver elsewhere:
  `nerva jobs edit JOB_ID --deliver voice`. The job keeps its other options. With `--deliver none`,
  results stay in its run history.
- `last_delivery_failed` — the channel refused or the transport failed: test the channel
  with `nerva send --channel telegram "test"` and read `nerva logs -n 100`. It is no longer reported once each
  message of that run was sent again or acknowledged.
- **Delivered but never seen** — the channel accepted the message and the target dropped
  it: the Telegram bot must be allowed to post in the target group or channel (in a
  channel, an admin with permission to post; in a group, not muted or restricted).
  `nerva send --channel telegram "test"` posts to the configured Telegram destination
  (`nerva send --list telegram` shows it) with no model call: if the test does not arrive
  either, the bot cannot post there, or the destination is not the chat you read.
  `nerva channels trial telegram` checks more: that a message and two test files arrive once
  each, and that a file that may not leave is refused.
- **The bot went silent** — `nerva status` and the foot of the desktop name a channel that lost its connection,
  why, and when it tries again. It waits 1, 2, 5, 10, 30 and then 60 seconds; after five failures it leaves
  Telegram alone for two minutes. `conflict` means that another program reads the same bot, or that
  a webhook is set for it: stop that program, or make a new token with @BotFather.
  `nerva channels trial telegram --steps reconnect` cuts the line on purpose and shows how it comes back.
- **Nerva does not hear its wake word** — `GET /status` gives the microphone's state under the channel `voice`:
  `not_consented` (allow **host** under `voice.mic_surfaces`), `mic_busy` or `mic_paused` (another surface has the
  microphone), `mic_stopped` (somebody pressed **Stop**: start it again in **Settings → Voice support**), `no_wake_word`
  (no model here knows any of your words: set it up there), `not_installed`, or `device` while a lost microphone is
  opened again. **Settings → Voice support → Wake word** lists all of it with what helps, also without the internet.
- **No sign on the screen while a microphone is open** — **Voice settings…** → **MICROPHONES** and `cue` in
  `GET /api/voice/listening` give the reason: `turned_off` (`voice.mic_cue`), `no_display` (the hub has no
  desktop: start it as your own user, not as a service of the system) or `no_tkinter` (on Debian and Ubuntu
  `sudo apt install python3-tk`, with a Python of the system).
- **A message sent from the shell is `not confirmed`** — Telegram or the hub took the message and its answer
  was lost, so it may be in the chat. Look there before you send it again. A script that may run
  twice gives each delivery a name, such as `--key backup-2026-12-24`: within 24 hours the same
  key is not sent twice to the same destination while an earlier try arrived or may have.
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
- `script_unavailable` / `script_required` / `workdir_unavailable` — the script is missing,
  too large, not valid Python or refused, `no_agent` was set without a script, or the working
  folder is not an approved one; the problem's reason names which. The job pauses before it
  asks for an approval. `nerva jobs status JOB_ID` shows the options to correct with
  `nerva jobs edit JOB_ID`.
- `intake_unavailable` — the approval queue cannot take this job's work. A scheduled script
  needs `JARVIS_TERMINAL_TARGETS=1`, `JARVIS_TERMINAL_LOCAL_HOST=1` and `JARVIS_ACTION_KERNEL=1` in
  the hub's `.env`; a URL monitor needs `JARVIS_ACTION_KERNEL=1` and `JARVIS_TASK_MEDIATION=enforce`;
  a task or a brief needs the queue. Restart the hub after a change.
  Then `nerva jobs resume JOB_ID`.
- `config_invalid` — the saved action or options are no longer accepted, for example after an
  update. The reason names the field; correct it with `nerva jobs edit JOB_ID`, then resume.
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
  file reading and search, `web_search`/`web_extract`, `vision_analyze`, `session_search`/`search_memory`,
  `execute_code`, the skill readers, the planners, `todo` and `canvas_point`.
  Approval-bound tools — `file_write`, `file_delete`, `terminal_run`, `skill_run`, `video_analyze`, `vision_analyze_cloud`,
  desktop control — are offered only when `llm.internal_actuation` is on. The `memory`
  tool is never offered (only your own turns write memory). A job's toolsets come from a
  fixed catalog — `basic`, `files`, `terminal`, `video`, `vision`, `web`, `recall`, `code`, `skills`,
  `skill_scripts`, `planning`, `desktop`, `image`, `voice`, `notes`, `checklist`, `canvas`,
  `cronjob` — and only narrow what the posture allows, never widen it (`notes` holds the
  `memory` tool, which a job still does not get). The owner can also switch groups off for
  every job (`agents.disabled_toolsets`) or set the default list (`llm.platform_toolsets`).
- `tool_policy_unreadable` — the doctor could not read that scheduled tool policy from the
  settings store, so it cannot say which groups a job gets. Run `nerva config check`; a
  store that is locked or corrupt is the usual cause.
- **The skill is switched off** — `nerva skills list` shows where each is off;
  `nerva skills on SKILL_NAME` asks for an approval card that switches it back (it needs
  `NERVA_ACTION_KERNEL=1`; the command says so when it is not set).
- **The skill does not load at all** — a malformed `SKILL.md` is refused at discovery:
  `nerva skills lint PATH` names the error.
- **Only shipped skills appear** — the hub is in safe mode; restart without `--safe-mode`.
