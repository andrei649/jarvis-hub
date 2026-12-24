# Try a skill update and return to a working copy

[Daily use](DAILY_USE_P0.md) · Desktop Console → Interop → **Marketplace** (`/v2/console/marketplace`)

A package in the local catalog and the files Nerva loads can have different contents. Restoring a catalog revision changes which package you can install. **Installation replaces the local skill folder.** Make a separate copy of your edits first, close editors and stop other writers during the change. The archive only contains published packages.

## Rehearse with an instruction you wrote

Use a disposable local profile with normal skill loading. Safe mode skips personal skills. Keep accounts, secrets and active schedules out of this exercise.

1. In that profile's personal skills directory create `trial-notes/SKILL.md` with the following text. Keep this folder free of other material. Publishing packs the files in the folder.

   ```markdown
   # trial-notes
   > Summarize a project note.
   **Version:** 1.0

   Put the decision first. Finish with one open question.
   ```

2. Open **Marketplace Admin** (`/v2/console/marketplace-admin`) and publish the folder by name. This saves a package in this installation's catalog. Save the original folder separately. Change the instruction to ask for a deadline instead. Publish again with the same version label.
3. In **Marketplace**, review revisions for `trial-notes`. Compare the publication time and package SHA-256. Two packages can share a label. Select the earlier entry and confirm restoration. Check that the local file still asks for a deadline.
4. Read the source you kept. Compare its origin, declared agents and requirements. A matching keyed signature ties the package to the configured key. A checksum alone verifies integrity. Neither establishes that the instructions or code are appropriate. If the contents or provenance are unclear, stop. Approve only the exact revision you intend to use.
5. Review the files that installation would add, change or remove. Save anything you want to keep outside the folder. Confirm installation by typing `INSTALL`. If the package, review or local contents changed, open the comparison again. Check the actual file after installation.
6. Reopen the hub in the same profile. In a new owner conversation with a local model, try `/trial-notes We chose the shorter agenda.` Check that the original instruction loads. Actual model wording can vary. To return to the newer package, select it in the archive and repeat the review and installation.

## Undo a change to a skill

Every change Nerva makes to an installed skill is recorded, whoever asked for it: an edit or a delete, a marketplace install or uninstall, an import, an update, an approved proposal, a skill Nerva wrote, your approval or rejection, and the curator. That includes a file of a skill that an agent writes, patches or deletes with the file tools, and a `/rollback` of it. There is no setting that turns this off. A change made by another program is seen only later, as described below. The record keeps the whole folder before and after the change. A change whose earlier files cannot be kept is refused and nothing is written.

1. Open **Skill History** (`/v2/console/skill-history`), or run `nerva skills history [NAME]`. Each entry says what was done, to which skill, by whom and when.
2. Choose **undo…** on an entry, or run `nerva skills restore ENTRY`. Read the files that would come back, go or change. An older entry also undoes the later changes to that skill, and the review counts them.
3. Confirm. The folder then holds exactly the files it held before that change, byte for byte. If the skill changed after you read the review, nothing happens and you review again.

The undo is an entry too, so it can be undone the same way. An approval never comes back with the files. If you had approved the earlier version, or if Nerva cannot tell, it returns with one more file, `PENDING_REVIEW`, and its code does not run until you approve it again. This also holds after the curator archived an approved skill, and when you undo a whole curator pass.

Before a curator pass archives, restores or changes a skill, Nerva records the whole skills folder as one entry. Undoing that entry returns every skill to that moment. Skills added since then leave the folder. The current folder is recorded first, so this can be undone as well.

What it does not do:

- A change made by another program is not recorded as it happens. Another program is, for example, an editor, a terminal command or script (also one that Nerva ran for you), a skill's own code, an update of Nerva itself, or a backup you restore. Nerva notices the difference at its next own change to that skill or the next snapshot of the skills folder, and records it then as an external change. Two such edits in between count as one. This works only for a skill the record already holds: until Nerva has changed a skill once, or a snapshot has covered it, an outside edit leaves no trace.
- A skill folder that is a link to another place is not recorded. Nerva's own skill commands refuse to change it, and an edit of the files where they really are is not listed.
- Bundles, switches, pins, opt-outs and catalog entries are separate and stay as they are.
- A skill folder with more than 5,000 files or 256 MiB cannot be recorded, so Nerva refuses to change it.
- `nerva import apply --skills-dir` can write to a folder the hub does not use. Those imports are listed and cannot be undone.
- About 2,000 entries and 1 GiB of files are kept. The oldest go first, but the newest entry of each skill stays. Erasing the hub's data erases the record.

The files are in `skill_ledger` in the data folder and are readable by your account only. Each line of `entries.jsonl` carries the digest of the line before it, and Nerva writes each line's own digest to the audit log. The history compares the two:

- A line that was changed, cut off or removed outside Nerva is reported. So is a line that contradicts an earlier one, such as a second end for the same change. Nerva does not follow that line. When Nerva itself drops old entries, the first line says so and has its own row in the audit log. A first line without that row does not explain why lines are gone, so they are still reported. The same report appears after you restore an older backup, because the audit log is newer then.
- A line with no row in the audit log is counted as unconfirmed, wherever it stands, and its entry is marked. Someone added it, its row could not be written, or the audit log's own retention removed the row. Undoing an unconfirmed entry returns the files waiting for review. An external change that starts from what such a line said is marked and undone the same way.

Later changes do not clear either report, and neither does dropping old entries. The comparison is as good as the audit log: someone who can also rewrite that log can hide a change, and once its retention has removed the rows, Nerva can no longer tell whether those lines were changed.

## What the comparison covers

- The catalog keeps up to 20 earlier packages per name. Choosing an older entry archives the outgoing package. Reopening the list shows the retained choices even when optional event logging is off. A published package can retain its previous moderation decision when restored.
- The file list compares names and bytes with the current catalog package. It omits host control files from the displayed changes. Local control files still count when checking that the review is current. Empty directories, timestamps and permissions are outside the comparison. A folder on disk alone does not establish that the loader activated the skill.
- Installation can discard local-only files. The entry it leaves in Skill History returns them. It marks the package external and clears its previous in-process execution approval. Review that permission separately if needed. A previously approved catalog entry can still fail signature checks. Acquired packages retain their separate broker path.
- Keep a separate backup for unpublished edits, interrupted filesystem operations and changes made concurrently by other programs. A final check before replacement cannot lock an external editor. If a request ends without confirmation, reopen the comparison and inspect the folder before retrying.

## Skills from a tap or the import pin

These have a source of their own and no entry in the archive above. `nerva skills check` lists the ones whose source moved to another commit. `nerva skills update NAME` replaces the folder in place, keeps the old one as a copy and asks for your review again. `nerva skills update NAME --commit SHA` does the same with a commit you name, for a skill of a repository or folder that no tap lists. `nerva skills opt-out NAME` holds one at its commit. The [Skills page](SKILLS_CATALOG.md#the-skills-page) has the same list with a button for each. [How it works](SKILLS_CATALOG.md#see-what-you-changed-move-a-skill-set-add-a-source).

## For clients

The two administrator reads under `/api/skills/marketplace/{name}` are `versions` and `install-preview?expected_revision=…`. Treat revision identifiers as opaque. Use the current and selected archived identifiers for `expected_revision` and `target_revision` on rollback. Supply the current identifier on review, then refresh it. Installation in this flow requires approval, the refreshed identifier and the comparison's `source_revision` as `expected_source`. On conflict, discard the selection and ask for review again.

Older calls without revision fields keep their existing behavior. A direct ZIP install is a separate operation. Use this desktop flow when you need the comparison. Native mobile has no equivalent screen.

The skill record is under `/api/skills/ledger` for administrators: the list (`name`, `limit`), one entry with its review, and `POST …/{id}/restore` with the review's `current` value as `expected_current`. A changed skill answers 409.

The [browser trial](../frontend/e2e/routing-consent.spec.ts) changes a local file between comparison and confirmation. The [signed package test](../tests/test_skill_install_preview.py) checks refusal with a different key and follows the restored instruction into a new turn's prompt. The [change record test](../tests/test_h346_mutation_ledger.py) undoes and redoes one change of each kind and compares the bytes: an edit, a delete, a new or generated skill, a marketplace and a ZIP install, an uninstall, a catalog install and repair, an optional, a pinned and a local import, an approved proposal, an approval, a rejection, a signature and a curator archive. An approval that is undone and redone comes back waiting for review. The [writer test](../tests/test_h346_skill_writers.py) does the same for an update of a pinned skill and for a file written, patched or deleted by an approved tool call. It undoes each act of the curator that moves a skill, and each entry of a `/rollback`. Broader imports, tool grants and third-party code execution remain separate trials.
