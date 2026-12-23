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

## Skills from a tap or the import pin

These have a source of their own and no entry in the archive above. `nerva skills check` lists the ones whose source moved to another commit. `nerva skills update NAME` replaces the folder in place, keeps the old one as a copy and asks for your review again. `nerva skills update NAME --commit SHA` does the same with a commit you name, for a skill of a repository or folder that no tap lists. `nerva skills opt-out NAME` holds one at its commit. [How it works](SKILLS_CATALOG.md#see-what-you-changed-move-a-skill-set-add-a-source).

## For clients

The two administrator reads under `/api/skills/marketplace/{name}` are `versions` and `install-preview?expected_revision=…`. Treat revision identifiers as opaque. Use the current and selected archived identifiers for `expected_revision` and `target_revision` on rollback. Supply the current identifier on review, then refresh it. Installation in this flow requires approval, the refreshed identifier and the comparison's `source_revision` as `expected_source`. On conflict, discard the selection and ask for review again.

Older calls without revision fields keep their existing behavior. A direct ZIP install is a separate operation. Use this desktop flow when you need the comparison. Native mobile has no equivalent screen.

The [browser trial](../frontend/e2e/routing-consent.spec.ts) changes a local file between comparison and confirmation. The [signed package test](../tests/test_skill_install_preview.py) checks refusal with a different key and follows the restored instruction into a new turn's prompt. Broader imports, tool grants, the full mutation history and third-party code execution remain separate trials.
