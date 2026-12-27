# Recover a conversation and its Workshop project

Use a disposable profile for the first rehearsal. A full backup can contain private conversations, settings, credentials and hooks. Keep the archive private. Keep a separate protected copy of the key material and any required passphrase salt. A linked external folder needs its own backup.

## Save a copy

1. Finish edits and pause writes across the stores you want to compare. Note a conversation, a continuation, a project card and a search result you can recognize.
2. Open **Backup** at `/v2/console/backup` as the owner. **Back up now** makes a full archive. A quick database snapshot can omit project files. Check the mode and encryption label on the exact row you plan to use.
3. A new archive is encrypted. The answer that makes it, in the panel or from `nerva backup create`, names the key it was made with: `JARVIS_BACKUP_KEY`, else `JARVIS_SECRET_KEY`, else a key file the hub made in `JARVIS_KEY_DIR` (default `~/.config/jarvis`). The command reads the hub's `.env` files, so it uses the same key as the hub. The list names the key new backups use and every other key on this machine that an earlier one may need. The archive does not contain the generated key file. Keep a copy of the key, and of the salt file when the key is a passphrase, away from this machine. Without it the archive cannot be opened. In a container whose home is the data volume, the key file is inside that volume, so copy it out. Archives made before this change can be plain. The hub keeps them for restore but does not offer them for download. Make a new one to take off the machine. `nerva backup create --plain` writes a plain archive on purpose. A plain archive holds everything in the data folder, a `.env` with your backup key included.
4. Choose **Verify** on that row. This checks archive contents and database integrity. Then choose **Download**, keep the tab open and check that the browser finished. Compare the file size and SHA-256 with the original if available.

An owner session, and a browser on the hub's own machine while the hub has no owner credential, download directly. With a custom authentication header, the desktop uses a file picker when available. Otherwise it hands the authorized stream to the active worker for this installation on HTTPS or loopback. Where that worker is missing or cannot take the stream (blocked browser storage, a first load), and on a plain HTTP network address, the desktop asks the hub for a download ticket and the browser fetches the file itself. The ticket opens one archive once within a minute, and ends early if you sign out or the token it was issued to is revoked. It travels in the request body, not the address. An interrupted ticket download cannot be resumed. Choose **Download** again. Over plain HTTP anyone on the network path can copy the encrypted archive and read the owner token or session that travels beside it, so use HTTPS where you can. The request limit for clients without a sign-in (`JARVIS_RATE_LIMIT`) does not refuse any of these downloads. A browser that keeps only the owner token still opens the page itself without it, so a reload can answer `rate limit exceeded` for up to a minute. A signed-in session avoids most of that, because its requests are not counted. The desktop says **requested** because it learns only of a refusal, which replaces the notice when it comes. A start notice alone cannot confirm a completed download.

### When the key to the stored secrets is in a keychain

After `nerva secrets keychain on` an archive holds the encrypted secrets without the key that opens them. A restore on the same computer finds the key in the keychain. For a restore on another computer keep what `nerva secrets keychain recovery-key` shows, apart from the archive, and give it to `nerva secrets keychain recover` there. Conversations, memory and settings open without it; provider keys, sign-ins and the secrets for approved actions do not ([SECRET_SOURCES.md](SECRET_SOURCES.md#the-key-to-what-nerva-stores)).

## Try schedules on a copy of a profile

```sh
nerva backup list
nerva backup restore-clone "ARCHIVE_NAME" --profile trial
nerva profile start trial --port 8140
```

To copy a named profile, put `-p NAME` after `nerva` in the first two commands. `ARCHIVE_NAME` is a name that `nerva backup list` shows, or the path of an encrypted full archive that your backup key opens. The copy becomes a new profile. A name that is in use is refused, and the profile the archive came from is not changed.

Every job in the copy is paused with the reason `copied for a trial`. The same goes for `/loop` prompts, recurring instructions, scheduled workspace reports, hooks, the agents' own schedules and the board's worker. Tasks that were open are closed there, and messages that waited to be sent are gone. To try one job, resume it: `nerva -p trial jobs resume ID`. The command prints each ID. A job that answers in Telegram fails there and says why, until the copy has a bot or you change where the job delivers.

Use `nerva profile start`. It does not pass on the variables of your shell, so a bot key set there does not reach the copy.

The command prints what it left out, by name and never by value: the channels' keys and allowed ids, wherever they were kept, your owner chat and the named chats, the people who may write to the hub, and account sign-ins such as Google. To let the copy send, give it a test bot of its own. Do not use the bot of the original, because two hubs cannot read one bot.

The default profile reads its `.env` from outside its own folder, so a copy of it has none. The command says so. Put the model keys that a job needs in the copy's own `.env`, and `JARVIS_SECRET_KEY` and `JARVIS_AUDIT_KEY` if the original sets them there: without the first the copy cannot open its saved keys. Leave the channels' keys out.

The rest is as it was. Model keys that are in the copy work and can cost money, saved approvals and MCP servers stay, and so does what your conversations say. Paths into the original's folder in the settings, `.env` and jobs now lead into the copy's, and the command names other files that still have one. Folders outside the profile are shared with the original, so a job that you resume can change files there. The copy's hub still does its own housekeeping and checks of this computer.

`nerva profile delete trial` removes the copy.

## Rehearse offline

Use the project's Python environment and an isolated staging profile. Check the selected data root and supply the matching decryption material securely. Place a trusted copy under that profile's `backups` directory with its original name. Avoid overwriting an existing file. Replace both placeholders below. Choose a new empty directory outside any live data root.

```sh
python -m agents.core.backup list
python -m agents.core.backup verify "ARCHIVE_NAME"
python -m agents.core.backup restore "ARCHIVE_NAME" "NEW_EMPTY_DIRECTORY"
```

Check the output after each command and stop on a mismatch. Leave overwrite protection on. These commands only unpack the files, so jobs in them stay live. To start a copy, use `nerva backup restore-clone` as above. Before you start one that was unpacked here, isolate network access and review credentials, hooks, scheduled jobs and links to external files. With disposable inputs, open the recovered profile and check the same conversation, continuation, card and search result after startup. Keep the original until the comparison passes.

The desktop upload path accepts encrypted archives with a matching key up to 512 MiB. Encryption and decryption hold about 32 MiB of the archive at a time (an encrypted archive made by an older version is read whole). A live desktop restore requires approval and applies on a subsequent startup. It keeps current credentials and hooks by default. Offline extraction can include the archived copies.

## Restore a profile while its hub is stopped

`nerva -p NAME backup restore ARCHIVE_NAME --confirm RESTORE` restores that profile in place when its hub does not run. The archive must be in the profile's own `backups` folder, as `nerva -p NAME backup list` shows it. The default install and the other profiles do not change. The command first saves a rollback point and prints its name, and it keeps the profile's hub from starting until it is done. Files that the archive does not hold stay where they are, and the command says how many. [An exact restore](#exact-restore) removes them. Stop the profile's headless runtime too: if it does not let go of the profile, the restore is put off until the next start of the hub.

With the hub running, the same command asks it for an approval instead. In these cases the command changes nothing and says what to do:

- Another program holds the profile's `hub.lock`, and no hub of that profile answers. Stop that program.
- `hub.endpoint.json` is still in the profile's folder, but it leads to no running hub of that profile. A crash leaves it behind, and so does copying the folder of a running profile. If no hub runs on that profile, delete the file that the message names and run the command again.

## What is kept, and what a backup does not hold

The nightly job keeps its newest seven copies (`memory.backup_keep`; `memory.backup_auto_enabled` turns the job off) and removes only copies that it made itself. These carry `nightly` in their name and in the list. A backup made by hand, one taken before an update or a restore, and an uploaded one stay until you delete the file. Nightly copies made before 27 December 2026 have no mark, so they stay as well: delete them yourself when you no longer need them.

A backup holds the data folder. Skills you added, your own texts for the agents and the `.env` lie beside that folder in the default profile. **Back up now**, **Verify**, `nerva backup create` and `nerva backup verify` name the ones you have, with their folders. Copy them yourself, and keep the `.env` as safe as a key.

A restore keeps the stored keys and the hooks of the computer it runs on, and says so when the archive holds others. After a move to another computer you want those of the archive: restore it on the **Backup** page with **Check to replace them** ticked.

<a id="exact-restore"></a>
## Take away what was made since

A restore puts back the files that the archive holds. A file made after the backup is not in it, so it stays: an imported skill, or the job list of a profile that had none yet. Add `--exact` to remove those too:

`nerva -p NAME backup restore ARCHIVE_NAME --exact --confirm RESTORE`

With the hub running it asks for an approval, whose card says how many files would go and names the first ones. In the desktop, tick **Check to remove them** next to the archive. It needs a full backup, because a quick snapshot holds only the databases.

- Before anything is removed, the rollback point that every restore makes is opened and checked, and only a file that it holds is removed. If it does not pass, nothing is removed and the command says so. Restore the rollback point to get those files back.
- `backups/`, `security/`, `hooks/` and `update/` stay as they are. On the desktop you can ask for `security/` and `hooks/` to be replaced too.
- `.env` and `kill_switch.json` (the halts you engaged) are put back when the archive holds them. When it does not, they stay. The one exception: if you asked for `security/` and `hooks/` to be replaced too, a `.env` that the archive does not hold goes as well.
- Links, caches and lock files are in no archive. They stay.

## When a search index is damaged

Nerva keeps a word index beside the saved conversations and another beside the facts. Both are made from the text, so a damaged one loses no message and no fact, and saving goes on without it.

- Each search first compares the index with the text it was made from. When entries are missing, or SQLite cannot read the index, the search reads the saved text itself and says so: in **Search saved messages**, in `nerva sessions search`, and as `index` in the answer of `POST /sessions/search`.
- The next search makes the chats' index again. On a long history this takes several searches; until it is done they read the rest from the saved conversations and say that the index is still being filled.
- When a damaged facts' index refuses a new, changed or deleted fact, Nerva saves the change without the index and takes the index out of the file, so it keeps no word of what you changed or deleted.
- `nerva doctor` has a row `search_indexes` with the state of both. It only reads. The facts' index is made again when the hub starts. Damage in a part of an index that no search or save has met yet is not in this row; the check below reads the whole index of the chats.
- A backup made in the meantime leaves the damaged index out and holds every fact, so it still verifies. Erasing everything Nerva holds works too.

## Repair chat search offline

Use this to check every stored word against a fresh build, or when an older conversation opens but search misses its words. The saved conversations and the search database are separate. A verified **full** backup lets you rehearse on a copy. Quick database backups can omit the conversation files.

1. Stop the hub, background coordinator and other writers for the profile. Keep the original and the verified archive. Restore into a new empty directory as above. Use the absolute path of that directory for `PROFILE_DIRECTORY`.
2. From the repository with the project environment active, run the commands below. The first check can report `missing` in a fresh restore. If it reports `current`, you can skip rebuilding.

```sh
python -m scripts.chat_index check "PROFILE_DIRECTORY"
python -m scripts.chat_index rebuild "PROFILE_DIRECTORY"
python -m scripts.chat_index check "PROFILE_DIRECTORY"
```

3. Expect `current` and exit code zero after repair. Reopen the isolated copy. In [Chat or Workshop](hermes-preview.md#find-an-older-message), check an older message, a recent one and an imported conversation. Keep the original until you have compared the result.

| Result | Next action |
| --- | --- |
| `missing`, `stale` or `damaged` | Rebuild on the stopped copy. Normal search can create a missing index on demand. |
| `active` or `changed` | Stop writers and retry on a stable copy. |
| `sidecars` | Use a verified fresh restore. Keep SQLite journals with their original database. |
| `incomplete` | Inspect unreadable, malformed or oversized snapshots privately. The command leaves the previous index in place. |
| `unavailable` | Check the directory, permissions, free space and SQLite FTS5 support. Linked paths are refused. |

Both commands take the profile lock and can update its process marker. Allow space for a new index and, during checking, a private working copy of the old one. Checks compare stored rows and searchable text against a fresh build and verify SQLite and full-text integrity. Rebuild replaces only the derived search database after checking the new copy. Keep interrupted `.chat-index-*` working directories private. Neither command starts the hub.

`expected_turns` counts indexed snapshot turns. Unopened imports and continuations can also appear in search through the checkpoint database. Rebuilding cannot recover deleted messages, omitted import data or damaged source snapshots. This procedure covers desktop chat search only.

New archives omit the root chat index and its temporary state. Older archives may contain verbatim search text and still need normal verification. Keep them private. On restore the hub discards the derived index so subsequent searches use the restored messages.

## Go back to an earlier installation

Restoring a copy does not stop the jobs of the installation you leave. Follow the [way back, step by step](WORKSHOP_ROADMAP.md#way-back): export the new work, pause its jobs, settle its messages, stop its hub, check with `nerva -p NAME status` that the process has ended, and only then resume the job in the earlier one.

## What passed in the December 9 preview

For H693, a stopped test profile lost search rows, then saved another conversation. The checker reported stale data. A verified encrypted restore rebuilt all 104 matches. The source remained stale and the conversation file hashes matched. A [later test](../tests/test_h693_cross_store.py) damages both indexes in several ways, saves, changes and deletes through them, and restores both from a verified backup. A [separate regression](../tests/test_h693_chat_index.py) reopened a native conversation and an unopened Hermes import after restoring from a profile with an unreadable index.

For H162, a named test profile created a full encrypted archive. Chromium and Firefox saved it with header authentication and no picker. Chromium also saved it with an owner session. All three files matched the original name and SHA-256. The trial found no archive entry in browser Cache Storage.

The Firefox copy passed verification for 15 databases. A fresh restore preserved the imported text, continuation, project, project membership and search results after startup. Repeating into the populated directory was refused. A [regression test](../tests/test_h162_backup_transfer.py) also checks a Workshop card and import provenance.

A [later test](../tests/test_h162_backup_auth_modes.py) runs creation, download, the restore request, its approval and the restore itself through the hub's routes in each sign-in mode: the owner token as a header, the browser session, that session behind a proxy that ends HTTPS, that session over plain HTTP with `JARVIS_ALLOW_INSECURE_SIGNIN=1`, and a browser on the hub's machine without a credential. It does the same after other requests from that address have used up the request limit. In Chromium, creation, download, upload, the approved restore and the restart also passed with a session and with a stored owner token, each over HTTPS through a proxy and over plain HTTP, at the default request limit.

The trial used synthetic data. Live replacement, the operating system's native save dialog, large archives and native mobile remain outside this proof. See the [daily switch plan](DAILY_USE_P0.md).
