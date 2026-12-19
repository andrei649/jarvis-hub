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

## What the comparison covers

- The catalog keeps up to 20 earlier packages per name. Choosing an older entry archives the outgoing package. Reopening the list shows the retained choices even when optional event logging is off. A published package can retain its previous moderation decision when restored.
- The file list compares names and bytes with the current catalog package. It omits host control files from the displayed changes. Local control files still count when checking that the review is current. Empty directories, timestamps and permissions are outside the comparison. A folder on disk alone does not establish that the loader activated the skill.
- Installation can discard local-only files. It marks the package external and clears its previous in-process execution approval. Review that permission separately if needed. A previously approved catalog entry can still fail signature checks. Acquired packages retain their separate broker path.
- Keep a separate backup for unpublished edits, interrupted filesystem operations and changes made concurrently by other programs. A final check before replacement cannot lock an external editor. If a request ends without confirmation, reopen the comparison and inspect the folder before retrying.

## The scan before installation

Nerva reads every file of a package before it reaches your skills folder. This applies to a catalog package and to a ZIP you upload. Each file is checked against patterns that harmful skill packages use. The most serious finding decides what happens.

- **Refused.** This covers a reverse shell, a cryptocurrency miner and encoded code that is decoded and run. It also covers sending the environment or a key file over the network, writing a fixed SSH key into `authorized_keys`, and changing `sudoers` or the set-user-ID bit. Nothing is installed, and a version you already had stays exactly as it was. The reply has `reason: package_scan_blocked` and names each finding with its file and line. Approving or signing the catalog entry does not change this.
- **Waits for your review.** This covers a script downloaded and piped into a shell, a tunnel to the internet, and cron jobs, services or shell start-up changes. It also covers keys added to `authorized_keys`, reads of credential stores, and `rm -rf /` or a fork bomb, even when a safety rule only quotes them. Text that tells the model to ignore its rules or to hide something from you counts too. So do invisible or direction-changing characters, compiled code and a credential stored in the package. The skill is installed but quarantined. It is not offered to the model and its code does not run. The reply says `pending_review: true`. Open the **Skills and procedures — pending review** card, or `GET /api/skills/pending/{name}`. It shows every file and a note that lists the findings. Then approve the skill with the fingerprint you reviewed, or discard it. Approving only lifts this hold. The package then loads like one that passed the scan: it is not signed, and its code still does not run inside Nerva without a keyed signature. An update that is queued takes the installed skill out of service until you approve it.
- **Installed.** Anything else installs as before. Minor findings are listed under `package_scan` in the reply for you to check. Examples are a `sudo` command, a package install, a secret sent with a request or a chat webhook. They do not stop the install.

Every file is read as text, also one that holds NUL bytes or is saved as UTF-16. An image, a font, a PDF, a sound or a video is skipped only when its name and its first bytes agree. Any other binary file, such as an archive inside the package, waits for your review, because the scan cannot read all it holds. A package that cannot be read in full also waits for your review. The limits are 1 MB of text in one file, 16 MB in the whole package and about five seconds: the scan stops at its next check after that. The scan is a set of patterns. It catches common attacks and careless copies, not every possible one. An installed package still cannot run code inside Nerva without a keyed signature or a separate approval of its code. The [package scan test](../tests/test_h332_package_scan.py) covers each outcome.

## A change after you approve a skill

Your approval covers the exact files you reviewed. Nerva keeps that record outside the skills folder. If a file of an approved skill changes later, Nerva scans all of the skill's files again with the same patterns before it loads the skill. This happens at the next start or `/reload_skills`. It does not matter who made the change: you, another program or a sync tool. Deleting or recomputing `SKILL.sig` does not hide the change.

- **Held.** A finding that would refuse or queue a package holds the skill. A scan that fails or cannot read everything holds it too. The skill stays listed but is not offered to the model, and its code does not run. `GET /api/security/posture` shows it as `sandboxed`, with a reason such as `changed since approval: package scan block (reverse-shell)`. A keyed signature over the changed files does not lift the hold.
- **Loaded without approval.** Otherwise the changed skill loads as an unapproved skill. Its code stays outside Nerva's process, and the model treats its instructions as data.

If Nerva cannot read that record, it cannot tell which skills you approved or what changed. It then scans every skill from outside the shipped set before it loads, and holds one only on such a finding. The reason then starts with `approval record unreadable`. Nothing you approved runs inside Nerva until the record can be read again.

To get the approved skill back, restore the exact files you approved. A held skill cannot be approved again in place yet. Review the new version by installing or importing it again. Skills you never approved are not scanned again when they change. This includes your own skills and marketplace packages, also one you released from review. Project skill folders tied to a trusted repository are not supported yet. The [rescan test](../tests/test_h343_rescan_after_edit.py) covers each outcome.

## For clients

The two administrator reads under `/api/skills/marketplace/{name}` are `versions` and `install-preview?expected_revision=…`. Treat revision identifiers as opaque. Use the current and selected archived identifiers for `expected_revision` and `target_revision` on rollback. Supply the current identifier on review, then refresh it. Installation in this flow requires approval, the refreshed identifier and the comparison's `source_revision` as `expected_source`. On conflict, discard the selection and ask for review again.

Older calls without revision fields keep their existing behavior. A direct ZIP install is a separate operation. Use this desktop flow when you need the comparison. Native mobile has no equivalent screen.

The [browser trial](../frontend/e2e/routing-consent.spec.ts) changes a local file between comparison and confirmation. The [signed package test](../tests/test_skill_install_preview.py) checks refusal with a different key and follows the restored instruction into a new turn's prompt. Broader imports, tool grants, the full mutation history and third-party code execution remain separate trials.
