# Try a skill update and return to a working copy

[Daily use](DAILY_USE_P0.md) · [Write a skill](SKILL_AUTHORING.md) · Desktop Build → **Marketplace** (`/v2/console/marketplace`) · [Share a skill](skill-sharing.md)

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
5. Review the files that installation would add, change or remove, and what the package may do or needs: its code, its programs, and the values, files and tools it asks for. For an update, the page starts with what the installed copy did not ask for. Save anything you want to keep outside the folder. Confirm installation by typing `INSTALL`. If the package, review or local contents changed, open the comparison again. Check the actual file after installation.
6. Reopen the hub in the same profile. In a new owner conversation with a local model, try `/trial-notes We chose the shorter agenda.` Check that the original instruction loads. Actual model wording can vary. To return to the newer package, select it in the archive and repeat the review and installation.

## Publish a skill to a GitHub repository

You can offer an approved catalog package to a repository as a pull request, see what its people decide, and take it back later.

1. On GitHub, create a fine-grained key for that one repository that may write contents and pull requests. Store it in **Secrets** under the name `github_token`, or `github_token_` and a word of yours. Without a key of your own the hub cannot publish.
2. In **Marketplace**, review revisions of the skill and open **Add a repository** under *Publish to GitHub*. Give the repository, the branch pull requests go to and the folder that holds one folder per skill. This asks for your approval on the Decisions page. Nothing is sent when you give it.
3. Approve the catalog revision, then choose **ask to publish**. The preview of the approval card names the repository, the folder, the licence, every file with its SHA-256, the result of the package check and the text of the pull request. When you accept it, Nerva opens one pull request on a new branch. It never writes to the branch the pull request goes to.
4. Choose **check** to see what the repository decided: accepted (merged) or rejected (closed). Nerva does not ask by itself. Their decision never changes your own review of the catalog package.
5. To take it back, choose **ask to close it** while the pull request is open. Once it is merged, **ask to restore the earlier folder** opens a second pull request that returns the folder to exactly what it held before: your earlier package, what somebody else had there, or no folder. Each is a card of its own. A rollback can be taken back in the same way. After several versions, take back the newest one first.

In a terminal (administrator):

```text
nerva skills publish-target add owner/repo [--base main] [--path skills] [--key-name github_token]
nerva skills publish trial-notes --to owner/repo
nerva skills published [--check ID | --take-back ID]
```

What to know before you publish:

- **It cannot be unpublished.** Whoever can read the repository can read the files as soon as the pull request is open. Closing it or rolling it back leaves the commits in the history.
- A package without a licence is refused. Write `license:` in its `SKILL.md` or add a `LICENSE` file. For a skill you imported, check that its licence lets you share it. The pull request names the repository and commit it came from when the import recorded them.
- A package is refused when the package check calls it dangerous or sees a key in it, and when a file holds a value from your secret store in plain text. A key in another form, for example encoded, is not recognised for certain, so read the files.
- `SKILL.sig` and Nerva's own import record stay on this computer. The first may be made with your own signing key and proves nothing elsewhere; the second can hold a path of this computer.
- The folder will hold exactly the files of the package. Files that somebody else added to that folder go, and the rollback returns them.
- One skill has one undecided pull request per repository. When GitHub's answer is lost, the entry says that it is not known whether the pull request was opened. **Check** settles it, and publishing again goes on with the same branch, so no second pull request is opened.
- A rollback is refused when the folder changed after the merge. Restore the version you want in the catalog, approve it and publish it instead.
- The key must be able to write to the repository itself. Publishing from a fork is not supported. A package has at most 60 files and 5 MB.
- Removing a repository from the list takes effect at once. Open pull requests stay there, and to check one or take it back you add the repository again.

## Undo a change to a skill

Every change Nerva makes to an installed skill is recorded, whoever asked for it: an edit or a delete, a marketplace install or uninstall, an import, an update, an approved proposal, a skill Nerva wrote, your approval or rejection, and the curator. That includes a file of a skill that an agent writes, patches or deletes with the file tools, and a `/rollback` of it. There is no setting that turns this off. A change made by another program is seen only later, as described below. The record keeps the whole folder before and after the change. A change whose earlier files cannot be kept is refused and nothing is written.

1. Open **Skill History** (`/v2/console/skill-history`), or run `nerva skills history [NAME]`. Each entry says what was done, to which skill, by whom and when.
2. Choose **undo…** on an entry, or run `nerva skills restore ENTRY`. Read the files that would come back, go or change. An older entry also undoes the later changes to that skill, and the review counts them.
3. Confirm. The folder then holds exactly the files it held before that change, byte for byte. If the skill changed after you read the review, nothing happens and you review again.

The undo is an entry too, so it can be undone the same way. An approval never comes back with the files. If you had approved the earlier version, or if Nerva cannot tell, it returns with one more file, `PENDING_REVIEW`, and its code does not run until you approve it again. This also holds after the curator archived an approved skill, and when you undo a whole curator pass.

Before a curator pass archives, restores or changes a skill, Nerva records the whole skills folder as one entry. Undoing that entry returns every skill to that moment. Skills added since then leave the folder. The current folder is recorded first, so this can be undone as well.

What it does not do:

- A change made by another program is not recorded as it happens. Another program is, for example, an editor, a terminal command or script (also one that Nerva ran for you), a skill's own code, an update of Nerva itself, or a backup you restore. Nerva notices the difference at its next own change to that skill or the next snapshot of the skills folder, and records it then as an external change. Two such edits in between count as one. This works only for a skill the record already holds: until Nerva has changed a skill once, or a snapshot has covered it, an outside edit leaves no trace.
- A skill folder that is a link to another place is not recorded. Nerva's own skill commands refuse to change it. An edit of the files where they really are is not listed here, also when Nerva made it with its file tool. The file tool keeps a copy of its own from before each change and can put it back.
- Bundles, switches, pins, opt-outs and catalog entries are separate and stay as they are.
- A skill folder with more than 5,000 files or 256 MiB cannot be recorded, so Nerva refuses to change it.
- `nerva import apply --skills-dir` can write to a folder the hub does not use. Those imports are listed and cannot be undone.
- About 2,000 entries and 1 GiB of files are kept. The oldest go first, but the newest entry of each skill stays. Erasing the hub's data erases the record.

The files are in `skill_ledger` in the data folder and are readable by your account only. Each line of `entries.jsonl` carries the digest of the line before it, and Nerva writes each line's own digest to the audit log. The history compares the two:

- A line that was changed, cut off or removed outside Nerva is reported. So is a line that contradicts an earlier one, such as a second end for the same change. Nerva does not follow that line. When Nerva itself drops old entries, the first line says so and has its own row in the audit log. A first line without that row does not explain why lines are gone, so they are still reported. The same report appears after you restore an older backup, because the audit log is newer then.
- A line with no row in the audit log is counted as unconfirmed, wherever it stands, and its entry is marked. Someone added it, its row could not be written, or the audit log's own retention removed the row. Undoing an unconfirmed entry returns the files waiting for review. An external change that starts from what such a line said is marked and undone the same way.

Later changes do not clear either report, and neither does dropping old entries. The comparison is as good as the audit log: someone who can also rewrite that log can hide a change, and once its retention has removed the rows, Nerva can no longer tell whether those lines were changed.

## When the files of an approved skill change

Your approval of a skill counts for the exact files you reviewed. When one of them changes outside Nerva, or a file is added, the skill is listed again under **Skills and procedures — pending review**, marked **changed since you approved it**. Open it to read the files as they are now, then approve or discard it.

- The changed files are not used until you approve them. The skill is listed at once; the next message, or `/reload-skills`, also takes the copy out that was loaded before the change ([how that check works](#a-skill-is-checked-again-before-it-loads)).
- An approval counts for the files that were on the screen. If they change once more before you press **Approve**, it is refused and you review them again.
- If you put the approved files back, the skill is used again and the entry goes away, at the latest with the next message or `/reload-skills`.
- This covers skills you approved here or signed with your own key. A signed one says that its signature does not fit its files. A skill you wrote in the folder yourself and never approved or signed is listed only when the check holds it.

## What the comparison covers

- The catalog keeps up to 20 earlier packages per name. Choosing an older entry archives the outgoing package. Reopening the list shows the retained choices even when optional event logging is off. A published package can retain its previous moderation decision when restored.
- The file list compares names and bytes with the current catalog package. It omits host control files from the displayed changes. Local control files still count when checking that the review is current. Empty directories, timestamps and permissions are outside the comparison. A folder on disk alone does not establish that the loader activated the skill.
- Installation can discard local-only files. The entry it leaves in Skill History returns them. It marks the package external and clears its previous in-process execution approval. Review that permission separately if needed. A previously approved catalog entry can still fail signature checks. Acquired packages retain their separate broker path.
- Keep a separate backup for unpublished edits, interrupted filesystem operations and changes made concurrently by other programs. A final check before replacement cannot lock an external editor. If a request ends without confirmation, reopen the comparison and inspect the folder before retrying.

## Skills from a tap or the import pin

These have a source of their own and no entry in the archive above. `nerva skills check` lists the ones whose source moved to another commit. `nerva skills update NAME` replaces the folder in place, keeps the old one as a copy and asks for your review again. `nerva skills update NAME --commit SHA` does the same with a commit you name, for a skill of a repository or folder that no tap lists. `nerva skills opt-out NAME` holds one at its commit. Before it moves a skill, the hub checks the folder's record of where it came from against [its own](SKILLS_CATALOG.md#the-lock). The [Skills page](SKILLS_CATALOG.md#the-skills-page) has the same list with a button for each. [How it works](SKILLS_CATALOG.md#see-what-you-changed-move-a-skill-set-add-a-source).

## The package check

Every skill package is read and scored before its folder is placed: a catalog install, a ZIP, a remote import, a shipped optional skill, the vendored catalog, a skill brought from another assistant's home, a skill an agent writes (with its tool, in a chat reply or in the review after a chat) and a tool package the hub builds for itself. So is the new version of a pinned skill, before it replaces the installed one, also with `--force` or a named commit. A change to a skill is scored the same way before it lands, as the whole folder it would leave: a batch of edits, whether you send it or a model proposes it, the skill editor, and a single proposed `SKILL.md`. The check reads the files. It runs nothing and sends nothing.

| Verdict | Set by | From a source nobody vouches for | Shipped or pinned by Nerva, or signed with your own key |
| --- | --- | --- | --- |
| dangerous | any critical finding | refused, nothing is written | refused, nothing is written |
| caution | any high finding | held in **Pending skills** until you approve it | installed, with the findings shown |
| safe | nothing above medium | installed | installed |

- A dangerous package has no override: not a setting, not a request field, not an approval. That holds for an edit too: a batch with one dangerous skill changes nothing at all, also when you send it yourself, and a model gets the refusal instead of a card. The refusal also crosses the action kernel as a denial. An update that is refused leaves the installed version as it was. A held update does replace the installed version, and stays off until you approve it.
- Remote imports, optional skills, skills from another assistant and skills an agent writes are held for your review whatever the verdict. Approving a held skill scores it again, so one held before this check existed is covered too. A proposed batch or change shows what was found beside its diffs and on its card, and is scored again when you approve it.
- An installed skill that already holds a dangerous line keeps working while its files are exactly the ones you approved or signed; one you never approved is not loaded (see below). An edit that leaves the line in is refused. An edit that removes it, or a delete, goes through. When a delete would update the `related_skills` of such a skill, that skill is left as it is and named in the report.
- A finding is critical in two cases: the line has no honest use (sending a private key away, a reverse shell, deleting the home folder), or it runs something nobody can read first, such as `curl … | bash` or a decoded block passed to a shell. A download that is only data for a script the line names by its path, or for a program written on the line itself, is no finding: `curl … | python3 ${NERVA_SKILL_DIR}/scripts/parse.py`. When the check cannot tell which script runs, because of an option it does not know or a name that is only a variable, the finding is high. So is a table row that shows a download as code and only names the shell in the next cell: ``| Get | `curl https://…` | bash |``. A line with honest uses, such as `LD_PRELOAD`, a setuid bit or a ZIP password, is at most high, so you can decide. Words addressed to the model are never critical.
- A package that only shows a critical line, for example as a warning, is refused too: the check cannot tell a warning from an instruction. The author can link to the installer's page instead. `rm -rf /` and similar commands are critical only where a shell would run them or the text says to run them, such as "Run `rm -rf ~`". In a list of blocked commands, or in a sentence that describes them or says "never run", they are high.
- The rules cover twelve kinds of threat (data theft, instructions aimed at the model, persistence, obfuscation, supply chain, network, destruction, exposed keys, code execution, path traversal, privilege escalation, mining). Files are also judged by what they are: links, compiled programs, archives, files that pretend to be media, hidden characters, size and number.
- Every file is scored, whatever its name or first bytes say, both as the bytes a shell reads and as decoded text. Every base64 block of 16 characters or more, and every hex block of 24 or more, is decoded and scored, however many there are, also when it is wrapped over several lines. What comes out is decoded again, up to three times. A block cut into shorter pieces is not put together.
- A scan has 20 seconds. A package over 8 KB is scored in a process of its own, which is ended about 3 seconds after that. The request that asked for the scan waits for it; the hub scans in a separate thread, so other requests are still answered. A smaller package is scored inside the hub, where a search can hold up other requests for a fraction of a second. A package that is too large (over 16 MB) or too slow to score whole counts as caution at least. If the process cannot start or fails, the package is refused.
- Some skills that Nerva ships or pins document an installer that is piped to a shell. Those exact lines were reviewed by an AI agent, not by a person, and are listed in `agents/core/skills/builtin_scan_reviews.json`. A listed line counts as high instead of critical, in shipped or pinned skills and wherever you approve the content yourself: a held skill, a batch, a proposed change, also after you edit other lines. Another address, another rule, or the same line in a package from elsewhere is not covered.
- None of the skills Nerva ships, vendors or pins is refused. The pinned ones are downloaded only when you import them, so `scripts/scan_hermes_pin.py --write` scores them all and keeps the critical findings in `tests/fixtures/hermes_pin_scan.json`. A test asks for a new run when the pin or a critical rule changes.
- The report quotes the line it found. A key or a password in it is replaced by `[hidden]`, because the report is kept after the package is gone.
- **Marketplace Admin → Package checks** keeps the decisions (the newest 5,000): name, source, verdict, findings, content hash, rule version, signature and outcome. `GET /api/skills/install-scans` returns the same to an administrator. Edits are listed with the source `batch:` or `proposal:` and who sent them. If a decision cannot be recorded, nothing is installed or changed.

`safe` means these rules found nothing serious. It does not show that a package is harmless, and new wording can get past any list of rules. The rules know the usual ways to write a command and many variants of them, not every possible one. Some folders are not checked at the moment they are written, only before they load ([below](#a-skill-is-checked-again-before-it-loads)): one you copy into the skills directory by hand, one whose files an editor, a terminal command or a file tool changes (file tools have their own approval rules), and a skill that is put back as it was, from the archive, from a backup, by undoing a curator pass, a consolidation or any recorded change, or after an update that was cut short. What is put back was on this machine before; a skill installed since this check exists was scored then. A skill you had approved comes back for your review when you undo a recorded change, and the approval scores it. Opting a skill out of updates or back in changes none of its files. A skill in a profile bundle arrives in the new profile waiting for your review, and the approval scores it.

## For clients

Publishing is under `/api/skills/publishing` for administrators: `GET` lists the targets and publications, `POST …/targets` and `DELETE …/targets/{id}` keep the targets, `POST …/publish` takes `name`, `target` and the approved `expected_revision`, and `POST …/{id}/refresh` and `POST …/{id}/rollback` follow one publication. What waits for a card answers 202 with `task_id`; a refusal has a code in `error` and a sentence in `detail`.

A package held for review answers `200` with `quarantined: true`, `status: installed_review_required` and a `scan` object. A refused one answers `403` with `reason: scan_dangerous` and the same `scan`. A clean install answers as it did before. `install-preview` always carries `scan`, with the `decision` an install would get.

The two administrator reads under `/api/skills/marketplace/{name}` are `versions` and `install-preview?expected_revision=…`. Treat revision identifiers as opaque. Use the current and selected archived identifiers for `expected_revision` and `target_revision` on rollback. Supply the current identifier on review, then refresh it. Installation in this flow requires approval, the refreshed identifier and the comparison's `source_revision` as `expected_source`. On conflict, discard the selection and ask for review again.

Older calls without revision fields keep their existing behavior. A direct ZIP install is a separate operation. Use this desktop flow when you need the comparison. Native mobile has no equivalent screen.

The skill record is under `/api/skills/ledger` for administrators: the list (`name`, `limit`), one entry with its review, and `POST …/{id}/restore` with the review's `current` value as `expected_current`. A changed skill answers 409.

The [browser trial](../frontend/e2e/routing-consent.spec.ts) changes a local file between comparison and confirmation. The [signed package test](../tests/test_skill_install_preview.py) checks refusal with a different key and follows the restored instruction into a new turn's prompt. The [change record test](../tests/test_h346_mutation_ledger.py) undoes and redoes one change of each kind and compares the bytes: an edit, a delete, a new or generated skill, a marketplace and a ZIP install, an uninstall, a catalog install and repair, an optional, a pinned and a local import, an approved proposal, an approval, a rejection, a signature and a curator archive. An approval that is undone and redone comes back waiting for review. The [writer test](../tests/test_h346_skill_writers.py) does the same for an update of a pinned skill and for a file written, patched or deleted by an approved tool call. It undoes each act of the curator that moves a skill, and each entry of a `/rollback`. Broader imports, tool grants and third-party code execution remain separate trials.

## A skill is checked again before it loads

A skill that did not come with this release is scored every time the hub is about to load bytes it has not scored before: at a start, on `/reload_skills`, after an install, and at the beginning of a message when a file of an installed skill changed since it was loaded. The result is kept by content, so an unchanged skill is not scored twice. The signature and the review marker files count too, although an approval does not cover them.

- **You approved the skill and its files changed.** It is not used. It stands under Pending Skills with the reason; review the new files and approve them, or put the old files back exactly as they were.
- **You signed the skill with your own key and its files changed.** It is not used either and stands there with that reason. So does a skill whose signature was made with another key than the one this hub has.
- **It has code that you never approved.** A skill with a `main.py`, also one you wrote or installed yourself, is not used until you approve its files under Pending Skills. One that you signed with your own key needs no approval.
- **A dangerous line is found.** The skill is not used and cannot be approved or signed until the line is gone.
- **The check could not run.** The skill is not used until `/reload_skills` checks it. A skill you approved stays in use when only its unchanged, approved files could not be scored.

A skill without code that you wrote in the skills folder and never approved still loads after an edit when nothing dangerous is found. Its text is marked as unreviewed for the model. A new skill folder you copy in is found at the next start or `/reload_skills`. A file that a script leaves in the folder of an approved skill, such as `__pycache__`, is a change too.

A message is checked for changes once, when it begins. A file changed while the reply is being written counts from the next message.

## Skills that belong to a project

A project folder can carry its own skills, one folder each, in `.nerva/skills`, `.hermes/skills` or `.agents/skills`. When two of these hold a skill of the same name, the first in this order is used.

They are used only when both are true:

1. **The conversation works in that project.** This is the default project folder, the conversation's own worktree, the folder of your editor or the workspace of a board task. The project is the nearest folder with a `.git`, inside your file roots; without one it is the folder the conversation works in.
2. **You trust that project.** Do it once under Pending Skills, Project skills, or with `nerva skills project trust FOLDER`. While the action kernel is on, the decision passes it as a `permission.grant`, so a halt refuses it.

A project skill is marked `[project]` in the list the model reads. It takes the place of an installed skill of the same name in that conversation, and only there. Messages from guests and safe mode get no project skills.

Trusting a project is not a review of its files. They are read before every message, and anything that changed is scored first:

- nothing found: the text is used, marked as unreviewed for the model;
- something to read first, or code in `main.py`: it waits until you approve those exact files;
- something dangerous: it is not used and cannot be approved;
- you approved it before and a file changed: it waits for your approval again.

A project skill that waits does not hide the installed skill of the same name. When there is none, `/<name>` answers with the reason. An approval is kept in the hub; nothing is written into the project.

```text
nerva skills project list
nerva skills project trust [FOLDER]
nerva skills project show [FOLDER] [--skill .agents/skills/deploy]
nerva skills project approve .agents/skills/deploy --fingerprint sha256:... [--project FOLDER]
nerva skills project untrust [FOLDER]
```

Trust is kept for the folder and for the address of its `origin` remote. Another repository in the same folder asks again. A git worktree of a trusted repository is covered; a submodule or another repository inside the project is not. Ending the trust also takes back the approvals of its skills, in its worktrees too.

Limits: 64 skills or 32 MB for one project, 500 files or 8 MB for one skill. Links are not followed. A message waits at most about 20 seconds for new content to be checked, and the next message goes on with the rest. The skill picker in the composer lists installed skills only; a project skill is loaded with `/<name>`.
