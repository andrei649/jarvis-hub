---
summary: Copies of everything Nerva holds, a way to try them, moving to another computer, updates you can take back, and a check-up when something is wrong.
pages: /v2/console/backup, /v2/console/restart-update, /v2/console/settings, /v2/console/command-center
commands: nerva backup create, nerva backup verify, nerva backup restore, nerva backup restore-clone, nerva update status, nerva update rollback, nerva doctor, nerva uninstall
variables: NERVA_KEY_DIR, NERVA_UPDATE_VERIFY_SECONDS, NERVA_UPDATE_MAX_BOOTS
tests: tests/test_backup_inplace_restore.py, tests/test_restore_into_a_paused_clone.py, tests/test_backup_retention.py, tests/test_h162_backup_auth_modes.py, tests/test_h624_update_apply.py, tests/test_h624_interrupted_update.py, tests/test_data_purge.py, tests/test_h174_uninstall_from_the_app.py, tests/test_doctor.py, tests/test_h190_maintenance.py
---
# Backup, update and recovery

While Nerva runs, it copies its data each night at 3:20 and keeps the newest seven copies. You can try a copy before you need it, go back after an update, and erase what Nerva knows.

## What it does

- **Backs up**, by itself at night or with **back up now** on **Settings → Backup**: conversations, memory, settings and stored keys, in one encrypted file.
- **Checks a copy.** **verify** unpacks it apart from your data and tests every database in it.
- **Tries a copy** as a separate profile, with every job paused and without the keys of your channels and accounts, so it sends nothing.
- **Restores.** Nerva first saves the present state, so you can come back to it. While Nerva runs, a restore waits for your approval, and then Nerva restarts.
- **Updates with a way back.** `UPDATE.bat` on Windows, or one command elsewhere, backs up, installs and starts the new version once on empty data. If that fails, the version before it comes back.
- **Repairs an update that was cut off.** Start Nerva again and it returns to the version you had. If it does not start, `UPDATE.bat repair` or `python3 scripts/update_repair.py` puts back damaged code and packages. Your data is not touched.
- **Checks itself.** The doctor looks at the installation, the data folder, the model servers and the indexes, and names one reason for each problem.
- **Uninstalls itself.** **Settings → Restart and update → Uninstall** shows each file and folder that would go and what stays: for the desktop app alone, for Nerva without your data, or for Nerva with your data.
- **Forgets.** **forget me…** erases what Nerva learned and what you said. **export my data** writes a readable file first, without keys.
- **Shows it in one place.** **Home → Command center → Maintenance** lists backup, restore, export and forget with the support bundle, the skill curator and the tools for memory. Each says what it does and whether it can be undone, before you press anything.

## Example

Make a copy, check it, and open it as a trial. `ARCHIVE` is the file name that `create` and `list` show:

```bash
nerva backup create --label "before the move"
nerva backup verify ARCHIVE
nerva backup restore-clone ARCHIVE --profile trial
nerva profile start trial --port 8140
```

The first command also says which key encrypted the file and where that key lies. Copy the key to a safe place, away from this computer. When you have seen enough, stop the trial and remove it:

```bash
nerva profile delete trial
```

To move to another computer:

1. Install Nerva there and start it once. Stop it.
2. Copy the key file to the same place in your user folder there: `.config/jarvis/backup.cipher.key`.
3. Copy your `.env` file and the `skills` folder too. They are not in the backup. `nerva config env-path` says where the `.env` is.
4. Start Nerva, open **Settings → Backup** and choose **upload a backup…** (512 MB at most). In the new row tick "Check to replace them", so that your keys come along. Press **restore…**, type RESTORE and accept the card.

To update, close Nerva and double-click `UPDATE.bat`, or type the first line below in Nerva's folder. The second line looks at the whole installation and changes nothing:

```bash
python3 scripts/update_repair.py --update
nerva doctor
```

`nerva doctor` says how Nerva was installed. When something is damaged, copy its `fix:` line: it is the command for your copy.

To uninstall, press **show what would be removed**, choose one of the three, type the name shown and accept the card under **Decisions**. Within about a minute Nerva stops and the list is removed. The receipt, `nerva-uninstall-….txt` beside your data folder, says what went. With Nerva stopped, `./uninstall.sh --confirm` or `UNINSTALL.bat` does it from a terminal.

## Limits

- On a computer that is off or asleep at 3:20 no copy is made that night: press **back up now** yourself. Copies made by hand count among the seven, so save one that you want to keep elsewhere. The two settings for this, `memory.backup_auto_enabled` and `memory.backup_keep`, have no effect.
- Without its key a backup cannot be opened, by anybody. A backup on the same disk does not help when the disk fails: copy both elsewhere.
- Skills you added, your own texts for the agents and the `.env` file lie beside the data folder and are not in a backup. In a container your skills and texts are in the data folder, and so in the backup. A folder of notes that you linked needs its own.
- A restore keeps the keys and hooks of the computer it runs on. Only the box on the page changes that; a restore in a terminal always leaves the old keys out. Files made after the copy stay, unless you add `--exact`.
- **forget me…** also deletes the backups in the data folder. It keeps settings, keys, skills, connected servers, a pressed emergency stop and the audit log (with the first words of each reply and the reasons you gave for a decision), and one encrypted copy beside the data folder in case it was a mistake. Delete that folder, whose name ends in `-forget-archives`, when you are sure. Backups that you copied elsewhere stay as they are. In a container and in a named profile the skills you added and your own texts for the agents are erased too.
- An uninstall leaves Nerva's own folder with the source code, your `.env` file and the folder with your backup keys: delete them yourself. Uninstalling with your data erases what **forget me…** erases. In a container, as a Windows service or sign-in task, while the desktop app runs Nerva or while a timer starts it for scheduled jobs (`jobs.wake`) it cannot remove itself; the page says what to do.
- Nerva updates itself only when it was installed with git, and stops when you changed files of the program. For any other installation the page and `nerva doctor` show the commands. From **Settings → Restart and update**, or with `nerva update apply`, you first say whose signature Nerva may trust. Until you do, `UPDATE.bat` takes the newest version without checking a signature.
- An older version may not read data that a newer one has changed. To go back further than one update, restore the backup from before it as well.

## More

- [Backup and recovery](../backup-rehearsal.md): exact restore, damaged indexes, more than one key
- [Update, and go back](../UPGRADE.md): each step, trust, and the repair by hand
- [Nerva in a container](../CONTAINER.md), and [the same steps for each kind of service](../SERVICE_LIFECYCLE.md)
- [Troubleshooting](../TROUBLESHOOTING.md): what each row of the doctor means
- [Make Nerva forget](../memory-removal.md): one thing and not everything
- [Several profiles](../profile-lifecycle.md)
