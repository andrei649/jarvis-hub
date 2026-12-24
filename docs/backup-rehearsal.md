# Recover a conversation and its Workshop project

Use a disposable profile for the first rehearsal. A full backup can contain private conversations, settings, credentials and hooks. Keep the archive private. Keep a separate protected copy of the key material and any required passphrase salt. A linked external folder needs its own backup.

## Save a copy

1. Finish edits and pause writes across the stores you want to compare. Note a conversation, a continuation, a project card and a search result you can recognize.
2. Open **Backup** at `/v2/console/backup` as the owner. **Back up now** makes a full archive. A quick database snapshot can omit project files. Check the mode and encryption label on the exact row you plan to use.
3. A new archive is encrypted. The answer that makes it, in the panel or from `nerva backup create`, names the key it was made with: `JARVIS_BACKUP_KEY`, else `JARVIS_SECRET_KEY`, else a key file the hub made in `JARVIS_KEY_DIR` (default `~/.config/jarvis`). The command reads the hub's `.env` files, so it uses the same key as the hub. The list names the key new backups use and every other key on this machine that an earlier one may need. The archive does not contain the generated key file. Keep a copy of the key, and of the salt file when the key is a passphrase, away from this machine. Without it the archive cannot be opened. In a container whose home is the data volume, the key file is inside that volume, so copy it out. Archives made before this change can be plain. The hub keeps them for restore but does not offer them for download. Make a new one to take off the machine. `nerva backup create --plain` writes a plain archive on purpose. A plain archive holds everything in the data folder, a `.env` with your backup key included.
4. Choose **Verify** on that row. This checks archive contents and database integrity. Then choose **Download**, keep the tab open and check that the browser finished. Compare the file size and SHA-256 with the original if available.

An owner session can download directly. With a custom authentication header, the desktop uses a file picker when available. Otherwise it can hand the authorized stream to the active worker for this installation on HTTPS or loopback. This requires transferable streams. Reload if the worker has just installed. If the browser cannot save the stream, copy the file from the profile's local backups folder. A start notice alone cannot confirm a completed download.

## Rehearse offline

Use the project's Python environment and an isolated staging profile. Check the selected data root and supply the matching decryption material securely. Place a trusted copy under that profile's `backups` directory with its original name. Avoid overwriting an existing file. Replace both placeholders below. Choose a new empty directory outside any live data root.

```sh
python -m agents.core.backup list
python -m agents.core.backup verify "ARCHIVE_NAME"
python -m agents.core.backup restore "ARCHIVE_NAME" "NEW_EMPTY_DIRECTORY"
```

Check the output after each command and stop on a mismatch. Leave overwrite protection on. Before starting any restored copy, isolate network access and review credentials, hooks, scheduled jobs and links to external files. With disposable inputs, open the recovered profile and check the same conversation, continuation, card and search result after startup. Keep the original until the comparison passes.

The desktop upload path accepts encrypted archives with a matching key up to 512 MiB. Encryption and decryption hold about 32 MiB of the archive at a time (an encrypted archive made by an older version is read whole). A live desktop restore requires approval and applies on a subsequent startup. It keeps current credentials and hooks by default. Offline extraction can include the archived copies.

## Restore a profile while its hub is stopped

`nerva -p NAME backup restore ARCHIVE_NAME --confirm RESTORE` restores that profile in place when its hub does not run. The archive must be in the profile's own `backups` folder, as `nerva -p NAME backup list` shows it. The default install and the other profiles do not change. The command first saves a rollback point and prints its name, and it keeps the profile's hub from starting until it is done. Files that the archive does not hold stay where they are. Stop the profile's headless runtime too: if it does not let go of the profile, the restore is put off until the next start of the hub.

With the hub running, the same command asks it for an approval instead. In these cases the command changes nothing and says what to do:

- Another program holds the profile's `hub.lock`, and no hub of that profile answers. Stop that program.
- `hub.endpoint.json` is still in the profile's folder, but it leads to no running hub of that profile. A crash leaves it behind, and so does copying the folder of a running profile. If no hub runs on that profile, delete the file that the message names and run the command again.

## Repair chat search offline

Use this when an older conversation opens but search misses its words. The saved conversations and the search database are separate. A verified **full** backup lets you rehearse on a copy. Quick database backups can omit the conversation files.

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

## What passed in the December 9 preview

For H693, a stopped test profile lost search rows, then saved another conversation. The checker reported stale data. A verified encrypted restore rebuilt all 104 matches. The source remained stale and the conversation file hashes matched. A [separate regression](../tests/test_h693_chat_index.py) reopened a native conversation and an unopened Hermes import after restoring from a profile with an unreadable index.

For H162, a named test profile created a full encrypted archive. Chromium and Firefox saved it with header authentication and no picker. Chromium also saved it with an owner session. All three files matched the original name and SHA-256. The trial found no archive entry in browser Cache Storage.

The Firefox copy passed verification for 15 databases. A fresh restore preserved the imported text, continuation, project, project membership and search results after startup. Repeating into the populated directory was refused. A [regression test](../tests/test_h162_backup_transfer.py) also checks a Workshop card and import provenance.

The trial used synthetic data. Live replacement, the operating system's native save dialog, large archives and native mobile remain outside this proof. See the [daily switch plan](DAILY_USE_P0.md).
