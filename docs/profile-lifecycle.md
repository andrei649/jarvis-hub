# Local named profiles

Named profiles give separate local data roots to separate Nerva processes. The default installation stays at its existing data root. A named profile lives beside it, at `<install-root>-profiles/<name>`. Each root has its own settings, memory, credentials, audit trail, and hub lock. The install identity and emergency stop remain shared.

In a source checkout, use `python scripts/nerva.py` wherever the examples say `nerva`. Run it from the repository root with the project environment active.

```text
nerva profile list
nerva profile create demo
nerva profile create house
nerva -p demo profile status
nerva -p demo config path
nerva -p demo config set llm.tool_loop_max_iterations 12
nerva profile start demo --port 8123 --check
nerva profile describe demo "Trial for a design partner"
nerva profile rename demo lab
nerva profile export lab --to ./carry
nerva profile delete lab
```

`profile create` makes an empty directory. It does not copy settings, secrets, `.env`, or data from another profile. Names are 1–32 lowercase letters, digits, `-`, or `_`, beginning with a letter or digit. `default` is reserved. Existing and linked profile paths are refused.

`-p NAME` selects a profile for that command, before its stores are imported. `JARVIS_PROFILE=NAME` (or its `NERVA_PROFILE` alias) selects it for a process launched with that environment. `profile status` identifies the selection and whether its root exists; `profile list` marks the selection for the current command. It also shows which profiles a hub or headless runtime has open, their descriptions, and any removal or import that did not finish. There is no stored active-profile marker, implicit fallback, or change to the default.

## Start two profiles

After creating both profiles, run each foreground command in its own terminal.

```text
nerva profile start demo --port 8123
nerva profile start house --port 8124
```

`profile start NAME --port PORT [--safe-mode] [--check]` requires an existing named profile and an explicit numeric port from 1 to 65535. It binds the hub to `127.0.0.1`, shows the checkout, profile root and URL, and starts with a clean system-only child environment; the selected profile's `.env` supplies its own settings and credentials. `--safe-mode` forwards the recovery switch. `--check` reports the target without reading `.env`, writing profile state or starting a hub. A contradictory explicit `-p`, `JARVIS_PROFILE` or `NERVA_PROFILE` is refused. The standalone `scripts/start_profile.py` also accepts `--port`; without it, the script preserves the profile's port setting or the hub default and does not claim a URL.

With both hubs running, `nerva -p demo status` and `nerva -p house status` discover their local ports independently. Commands using the shared CLI client read its live `hub.endpoint.json` record, probe `/healthz` without a credential, and require the hub's run identity to match. The command carries that identity too, so a change of hub between the probe and command is refused by a compatible receiving hub. A stale record after a crash, an explicit `NERVA_HUB_URL` pointing to the wrong hub, a missing record, and an older hub without this check fail closed. An explicit URL for a selected profile must be loopback. `-p default` checks that the configured URL serves an unnamed hub. It cannot distinguish two installations that both use their default profile. With no profile selection, online verbs retain their existing URL behavior. Standalone scripts and direct HTTP clients that bypass the CLI client do not inherit this routing check.

This is a trusted-local-loopback guard against accidental cross-profile routing. The probe and command use separate connections. An unrelated listener that takes over the port between them could receive the command. Use direct local connections on a trusted machine.

## Open another profile from the desktop

1. Open Nerva directly on this computer. The footer shows the active profile beside the version when runtime details are available. Choose **Profiles** or **Profiluri** in the top bar. The list requires local owner access. Open it again or select **Refresh profiles** after starting or restarting a hub.
2. Choose **Chat**, **Sessions**, **Skills** or **Jobs** beside a running profile. **Skills** opens the import and review page. The destination opens in a separate tab. The first visit can show the welcome guide again. Sign in there if required. The original conversation and its unsent draft stay in the original tab.
3. If a link cannot open in your shell, expand the addresses and copy one into a local browser that resolves subdomains of `localhost` to loopback. If the profile is unavailable, check that its hub is running on its own port with this version. Starting a profile still requires the terminal.

Normal startup can resume scheduled work. For a recovery trial, add `--safe-mode` to the launch command to skip owner jobs and customizations. For a custom server launcher, set `JARVIS_PORT` to the actual listening port before startup so discovery advertises the right port. The CLI still needs the configured URL for an unnamed hub on a nonstandard port.

The list shows names from the same installation. It checks the current profile first, then the default, with a limit of 32 entries and a three-second discovery budget. An unavailable entry can also mean a slow or incompatible hub. No chat, key, job or skill is read from another profile to populate the list.

Use the links in the picker for separate browser storage. Each link has a local hostname derived from the installation identity and profile directory. The hub accepts only its own profile hostname on a direct local connection. A stale tab cannot operate a different compatible profile that takes over its port. The links carry no login, conversation ID, opener or referring page.

Browser settings, sign-in and unsent drafts belong to the exact origin, including its port. A different port or the original numeric address has separate browser storage. Save important drafts before changing ports. Reusing the same directory and port for another person can reuse browser data. Use a separate OS account for a different person. The picker does not isolate mutually untrusted local processes, transfer accounts, move jobs or stop either hub. Native mobile stays frozen.

Every named-profile data-root lookup refuses a symbolic link or Windows junction at
the selected profile or `<install-root>-profiles` directory. The check
applies to config reads and writes as well as profile management, so a linked parent
cannot redirect a named profile into another profile's stores. The unprofiled root
keeps its existing path behavior. Another process could still replace a directory
after the path check.

## Rename, move and delete a profile

These commands run in the terminal, on a profile that is not the one selected for the command. All take `--json`. A rename or deletion leaves a row before and a row after it in the default profile's audit log, and an export or import leaves one row. A row holds the names and, except for a rename, the number of files, but no content. One of these commands runs at a time. Another waits up to ten seconds and then says so.

| Command | What it does |
|---|---|
| `nerva profile describe NAME ["TEXT"]` | Shows or sets a one-line note of at most 200 characters. `""` clears it. |
| `nerva profile rename OLD NEW` | Moves the profile's folder to the new name. |
| `nerva profile export NAME [--to FOLDER]` | Writes one encrypted archive of the whole profile and checks that it unpacks. |
| `nerva profile import ARCHIVE NAME` | Makes a new profile from an encrypted archive. An existing name is refused. |
| `nerva profile delete NAME [--dry-run]` | Deletes the profile. The terminal asks for its name. A script passes `--confirm NAME`. |

**A profile in use is refused.** Rename and delete need the profile's hub lock and no headless runtime. A hub counts as running only while it holds that lock, so a process number that a stopped hub left in `hub.lock` does not matter. The headless runtime leaves only its number in `runtime.pid`. After a crash the refusal names that file, and you can delete it if the process is another program. On Linux they also refuse while another program of your account has one of its files open. On Windows the system refuses to move a folder with an open file, and the profile stays as it was. On macOS stop other `nerva` commands on that profile yourself. The name is closed before the folder moves, so a hub that starts at that moment stops with a message.

**Delete cannot be undone.** It removes the settings, chats, keys, `.env`, audit log and the backups kept inside the profile, and the copies a forget kept in `<name>-forget-archives`. Export the profile first if you may need it. `--dry-run` shows what would go. Links inside the profile are removed and what they point at is kept. Forget copies without a profile keep their name closed until you move them or delete that name. If a deletion is interrupted, `profile list` says so and the same command finishes it. These stay, because they are not part of one profile:

- the default profile, every other profile, the install identity, the emergency stop and the signing keys in `JARVIS_KEY_DIR`
- a forget folder you chose yourself with `JARVIS_FORGET_ARCHIVE_DIR`
- archives you exported, and folders elsewhere that the profile worked in
- browser data for the profile's address

**A deleted or renamed name stays closed.** A hub, command or autostart entry that still selects it stops with the reason, and `serve.py` ends with status 78 so a service does not restart it. A small `.retired.<name>.json` file beside the profiles records this. `nerva profile create NAME` opens the name again with an empty profile. Run it without `-p`, `JARVIS_PROFILE` and `NERVA_PROFILE`, since a command that selects a closed name is refused.

**After a rename**, sign in to the profile's HUD again: its browser address follows its folder. Absolute paths stored in settings or projects are not rewritten. The command lists the files up to 32 MiB that still name the old folder. It does not look in `security`, `backups`, `logs` or `cache`.

**An archive is always encrypted**, because it holds the profile's keys and `.env`. It opens with the backup key in use when it was made: `JARVIS_BACKUP_KEY`, or the key file the command names. To import it on another computer, take that key there separately. `nerva backup create --encrypt` makes archives that can be imported too; a `--quick` one is refused, because it holds the databases only. A plain archive is refused, since hooks and plugins of unknown origin would come with it. Export works while the hub runs. The profile's `backups` folder is not included. If a database is damaged, the export stops, names it and writes no archive.

**An imported profile is a full copy.** Its jobs, channels and keys start with its hub, so two copies of one Telegram bot would compete for its messages. Start it with `--safe-mode` for a first look.
