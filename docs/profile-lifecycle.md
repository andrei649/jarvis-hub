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

`profile create` makes an empty directory. To start from an existing profile, [move it as a file](#move-a-profile-as-a-file). It does not copy settings, secrets, `.env`, or data from another profile. Names are 1–32 lowercase letters, digits, `-`, or `_`, beginning with a letter or digit. `default` is reserved. Existing and linked profile paths are refused.

## See which profile an edit changes

Once an installation has more than one profile, every page of the HUD has a line at the top, **Applies to** (**Se aplică la**), with the name of the profile that this hub runs. That includes Glance, the floating chat window and the first-run guide. The owner also sees the other profiles, listed as not changed here, and a running one links to the same page of its own hub. On the [Profiles screen](#manage-the-jobs-skills-and-sessions-of-every-profile-from-one-screen), which can change another profile, the line says so instead. With one profile the line is hidden. The profile's name is then also at the end of the page title, so bookmarks of the same page in two profiles have different names. While the name is being read the line says so, and anything you save waits for it. If it cannot be read, the line says that instead of disappearing. A page that is not signed in can save nothing and shows no line until it is.

Two stops look alike and differ in reach. The kill switch (**HALT**, the **Kill switch** page) belongs to the profile that the hub runs. The emergency stop (`nerva estop`) covers every profile of the installation. On **Restart and update**, a restart is this profile's own and an update changes the program for every profile; the line says so there.

Every write and chat turn that the HUD's pages send through its API client names the profile the page showed, in the `X-Nerva-Profile` header (speech and media streams do not). The hub refuses it with 409 and changes nothing when it runs a different profile, for example when another hub took over the port of an open tab. This holds for every write route behind the hub's user or admin guard, `/chat` and `/chat/stream` included. Engaging a stop from the HUD, also by typing `/stop`, is never held back or tied to a profile. The `/api/admin/settings`, `task-models` and `local-fallbacks` write routes also take `?profile=NAME`. A client that sends neither works as before.

`nerva` prints `applies to profile: NAME` on stderr before a command changes a setting, in the profile's folder on this computer (`config`, `secrets`, `skin`, `import`, `moa --offline`, `backup create`, `pets` without a hub and the others that write there) or through a hub (`approvals mode`, `memory off`, `skills off`, `model`, `jobs` and every other command that writes). It says nothing while there is one profile. Without `-p` a command that goes to a hub asks that hub which profile it runs, when this computer has several or `NERVA_HUB_URL` is set, and the hub then refuses the write if that changed. In `nerva chat` a turn that starts with `/` counts as such a command, because `/approvals auto` changes the same setting as `nerva approvals mode auto`. Any other turn, `/stop`, saved conversations, sending a message, `nerva kanban`, `nerva project`, `nerva estop` and a `nerva update` through the hub print no such line: they change no setting of one profile. `nerva profile` names the profile it works on in the command itself.

A chat without such a line (Telegram and other channels, an editor, the page at `/os/`, a script) is told the profile by the hub. The first command of a conversation that would change a setting of the profile (`/approvals`, `/memory approval`, `/personality global`, `/model` and `/reasoning` with `--global`, `/sethome`, `/channels name` or `forget`, `/verify on-stop` or `coding`, `/platform pause` or `resume`, `/skin`, `/pet`, `/hatch adopt`) changes nothing and answers with the profile's name; send it again to change the setting. The hub asks again after a restart and in a new conversation. A client that shows the profile itself sends its name in `X-Nerva-Profile` and is not asked.

## Move a profile as a file

There are two kinds of file. An encrypted archive is the whole profile, keys and memory included, for yourself on another computer: see [Rename, move and delete a profile](#rename-move-and-delete-a-profile). This section is about the other one, a file without the state of your computer, for a new profile or for someone else.

```text
nerva profile export studio --share --to .
nerva profile import studio.nerva-profile.zip notes
nerva profile import studio.nerva-profile.zip notes --digest sha256:...
```

The export writes `studio.nerva-profile.zip` in the folder and never replaces a file that is there.

The first import command only previews: it lists what the file holds, the full text of each persona, the settings that would change, what is not applied and what you must set up yourself. It writes nothing and prints the exact command that imports. The import takes the digest from the preview and refuses any other file. The same steps are in the HUD under **Settings → Export or import a profile** (open the rest of the page list with its "more" link). They need the owner in a browser on this computer.

**What goes into the file:** settings that mean the same on another computer, the profile's description, the personality for every conversation and the CLI skin when they are ones Nerva ships, the `/verify` choices, the reasoning effort chosen with `/reasoning --global`, model committees (`nerva moa`) with their models, created agents and changes to shipped ones, personas, reviewed skills, jobs, projects, boards, switched-off skills and denied sites and apps (without the note on why).

**What stays, by name in the export's report:** one-time jobs that ran or whose time has passed, repeating jobs that ran as often as asked, keys and other secret settings, addresses, folders, chat ids, MCP servers, permissions, settings that give Nerva more authority (these are listed with their value, so you can set them again), memory, conversations, history, run counts, missions, tasks (the hub's own included), company runs, remembered approvals and feedback (these by their number), board cards, a board's own folder and jobs that run a script or read a folder. The file has no field for a permission. A setting this version does not know to be portable also stays. So does the choice of which model or committee answers, because it decides where messages go.

Beyond that the report does not work from a list of known stores. It walks the profile's folder and names every file and folder that did not go into the file: your own personalities and skins, hooks, workflows, notes, and also a store that this version does not know. A folder is named with its number of files. An empty folder or database is not mentioned. In the databases that the export reads, and in those that hold missions, tasks, company runs, feedback and API keys, it also names each table it does not know, with its number of rows. The same goes for a field it does not know in a job, a project, a board, a created agent or one of the files with your choices.

One part is named by kind instead of by name: conversations and memory, keys and sign-ins, logs, backups and history, caches. These are the files that a hub is known to write by itself while it runs. What you set in one of them is named as well: the notes and the pause of a job, the pin of a skill, what passive capture may read, a stop in force. A file that a hub wrote and that is not on that list appears by its own name, so copy a named file by hand only when you know it is yours. The names are in the file you give away too, so whoever gets it can read them. A name that holds an address or a key is not written out.

Before the export hands the file out it builds a profile from it in a temporary folder, the way an import does. Whatever that build refuses or cannot apply, for example a skill without a description or a persona the guard blocks, stays with the reason. So a fresh export imports here without an error. A one-time job travels as its exact moment, not as its words, because "in 2 hours" said again would be another time. If that moment passes before the import, the job is listed under what is not applied and the rest is imported.

**What import does:** it makes a new profile. A profile that exists and is not empty is never changed; the preview then lists what both have (settings, choices, committees, agents, personas, skills, jobs, projects and boards) and offers a free name. The new profile is built in a hidden folder and gets its name only when all of it is valid. One invalid setting, choice, committee, persona or job refuses the whole import and leaves nothing. The file and each skill in it also pass the `skill.install` kernel gate. An engaged emergency stop (`nerva estop`) refuses the import, and so does an engaged kill switch of the profile you import from. In the new profile:

- created agents are retired until you bring them back (`nerva -p notes agents restore ID`, or the Agents page);
- skills are in quarantine until you review them;
- jobs are paused until you resume them;
- a skill with the name of one that Nerva ships, and any setting that would widen authority, are not applied and are listed;
- `profile_import.json` records the digest, the time and what was left out.

The file is not encrypted or signed. Personas, job prompts, project descriptions and skill files are in it as you wrote them, so read the preview before you share or import one.

## Select a profile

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

## Chat rooms of two profiles

Chat rooms live in the profile's own data root, so a profile never lists another profile's rooms. A new room is owned by `<computer>/<profile>`, for example `desk/demo`; the default profile's rooms are owned by `<computer>` alone. `JARVIS_DEVICE_ID`, when set, stands for the computer name. `JARVIS_HOST_ID` replaces the whole name, so give each profile its own value if you set it. The room keeps the name it was created under until you take it over (`nerva rooms promote`), also after the profile is renamed.

To hand a room from one running profile to another, copy its log and take it over:

```text
nerva -p demo rooms log-page ROOM_ID > page.json
nerva -p house rooms replicate ROOM_ID < page.json
nerva -p house rooms promote ROOM_ID --confirm
```

The page holds the messages word for word, a key or a password in them included, because the other hub checks each entry. Delete `page.json` afterwards.

One page holds at most 100 log entries, a message or a tool call each. For a longer room repeat the first two commands before you promote, with `--after-seq N` on `log-page`, where `N` is the `last_seq` that `replicate` answered, until a page has no `entries`.

`promote` answers with a `fencing_proof`. Save that object as `proof.json` and give it to the old owner with `nerva -p demo rooms demote ROOM_ID < proof.json`. From then on the old owner refuses new messages in that room. The new owner refuses the old owner's later log pages at once.

## Open another profile from the desktop

1. Open Nerva directly on this computer. The footer shows the active profile beside the version when runtime details are available. Choose **Profiles** or **Profiluri** in the top bar. The list requires local owner access. Open it again or select **Refresh profiles** after starting or restarting a hub.
2. Choose **Chat**, **Sessions**, **Skills** or **Jobs** beside a running profile. **Skills** opens the import and review page. The destination opens in a separate tab. The first visit can show the welcome guide again. Sign in there if required. The original conversation and its unsent draft stay in the original tab.
3. If a link cannot open in your shell, expand the addresses and copy one into a local browser that resolves subdomains of `localhost` to loopback. If the profile is unavailable, check that its hub is running on its own port with this version. Starting a profile still requires the terminal.

Normal startup can resume scheduled work. For a recovery trial, add `--safe-mode` to the launch command to skip owner jobs and customizations. For a custom server launcher, set `JARVIS_PORT` to the actual listening port before startup so discovery advertises the right port. The CLI still needs the configured URL for an unnamed hub on a nonstandard port.

The list shows names from the same installation. It checks the current profile first, then the default, with a limit of 32 entries and a three-second discovery budget. An unavailable entry can also mean a slow or incompatible hub. No chat, key, job or skill is read from another profile to populate this list. Only the Profiles screen below reads them, for the profile you choose there.

Use the links in the picker for separate browser storage. Each link has a local hostname derived from the installation identity and profile directory. The hub accepts only its own profile hostname on a direct local connection. A stale tab cannot operate a different compatible profile that takes over its port. The links carry no login, conversation ID, opener or referring page.

Browser settings, sign-in and unsent drafts belong to the exact origin, including its port. A different port or the original numeric address has separate browser storage. Save important drafts before changing ports. Reusing the same directory and port for another person can reuse browser data. Use a separate OS account for a different person. The picker does not isolate mutually untrusted local processes, transfer accounts, move jobs or stop either hub. Native mobile stays frozen.

Every named-profile data-root lookup refuses a symbolic link or Windows junction at
the selected profile or `<install-root>-profiles` directory. The check
applies to config reads and writes as well as profile management, so a linked parent
cannot redirect a named profile into another profile's stores. The unprofiled root
keeps its existing path behavior. Another process could still replace a directory
after the path check.

## Manage the jobs, skills and sessions of every profile from one screen

Choose **Manage jobs, skills and sessions of every profile** in the picker, or open **Settings → Profiles** (open the rest of the page list with its "more" link). Choose a profile. The line under the choice names the profile you are managing, and the three lists below belong to that profile. This tab stays signed in to its own profile.

| List | What you can do there |
|---|---|
| Jobs | Pause, resume, run now, delete |
| Skills | Switch on or off everywhere |
| Sessions | Rename, archive, unarchive, and show older or archived ones |

To create or edit a job, import a skill, or read, continue or delete a chat, open the profile in its own tab with the link on the screen.

- **The other profile decides.** The hub this screen runs on passes on only the operations in the table. The other profile's hub applies its own sign-in, approvals and audit. Switching a skill on waits for your approval in that profile, and the screen links to it. The approval needs `JARVIS_ACTION_KERNEL=1` in that profile. Without it, a skill can be switched off but not on again.
- **Each profile keeps its own owner key.** If a profile has one, the screen asks for it. A profile that has only a user key asks for that one in the same field. The key goes to that profile only. It stays in the page until you leave it or choose **Forget the key**, and is not stored. This hub's key, cookies and session are not sent to another profile. A profile without an owner key accepts any program on this computer, here as elsewhere.
- **A replaced hub does not get the key.** The hub is asked which profile it is first. The check and the request use one connection, and a lost connection is not opened again. This guards against a stopped, restarted or exchanged hub, not against a hostile program on this computer that imitates one.
- **A stopped profile cannot be managed.** Its data is read by its own hub, so the screen shows the command that starts it. A hub that is too busy to answer in time looks the same; refresh before you start it.
- **The desktop app** has this screen too, but it opens no address of another profile. There the screen shows the address to copy into a browser, for a chat or an approval.
- If a profile stops answering during a change, the screen says that the change may have happened. Check the refreshed list before you try again.

The screen works only for the owner, in a browser or the desktop app on the same computer as the hubs. Create, rename, export and delete profiles in the terminal, as described below.

## Rename, move and delete a profile

These commands run in the terminal, on a profile that is not the one selected for the command. All take `--json`. A rename or deletion leaves a row before and a row after it in the default profile's audit log, and an export or import leaves one row. A row holds the names and, except for a rename, the number of files, but no content. One of these commands runs at a time. Another waits up to ten seconds and then says so.

| Command | What it does |
|---|---|
| `nerva profile describe NAME ["TEXT"]` | Shows or sets a one-line note of at most 200 characters. `""` clears it. |
| `nerva profile rename OLD NEW` | Moves the profile's folder to the new name. |
| `nerva profile export NAME [--to FOLDER]` | Writes one encrypted archive of the whole profile and checks that it unpacks. |
| `nerva profile import ARCHIVE NAME` | Makes a new profile from an encrypted archive. An existing name is refused. |
| `nerva profile export NAME --share [--to FOLDER]`, `nerva profile import FILE [NAME] [--digest SHA256]` | The other kind of file, without keys, memory or history: see [Move a profile as a file](#move-a-profile-as-a-file). |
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

**An imported profile is a full copy.** Its jobs, channels and keys start with its hub, so two copies of one Telegram bot would compete for its messages. Start it with `--safe-mode` for a first look. To try schedules on a copy that starts and sends nothing by itself, use `nerva backup restore-clone` instead: see [Try schedules on a copy of a profile](backup-rehearsal.md#try-schedules-on-a-copy-of-a-profile).
