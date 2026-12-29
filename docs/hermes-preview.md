# Preview a move from Hermes

Use this check to decide what to bring into a fresh Nerva profile. It runs locally and leaves both directories unchanged. You can try Nerva with an empty profile while keeping Hermes available.

## Run the inventory

Choose a consistent offline copy of one Hermes profile and an existing Nerva data directory. Supply their absolute local paths. For a rehearsal, the destination can be an empty test directory. Keep both outside the repository. Replace the two quoted placeholders below before running the command from the project root.

```text
python -m agents.cli.nerva import preview-hermes --source-root "HERMES_COPY" --destination-root "NERVA_DATA"
```

Add `--json` for machine-readable counts. Keep private paths and reports local. The command does not contact a model, start jobs, activate skills, open the destination database or transfer credentials and approvals. Do not pass these preview paths to a separate import command assuming it will apply this report. Existing import commands have their own source selection and permissions.

## Read the result

| Category | What the check sees |
| --- | --- |
| Persona and memory | Presence and size of SOUL.md, memories/USER.md and memories/MEMORY.md. No facts are written. |
| Skills | Directories containing SKILL.md, duplicate source names and matching destination skill directories. Review code and permissions separately. |
| Conversations | Session count from a readable state.db copy in memory, including complete SQLite backups that retain WAL mode. A refused database counts as one input and gives a null session count. |
| MCP | Definition counts under mcp_servers in config.yaml. [Bring them over switched off](#bring-mcp-servers-and-schedules-over-switched-off), then reconnect and approve tools independently. |
| Schedules | Entries in cron/jobs.json. They can be brought over paused. Leave them paused until a single scheduler owns each real task. |

**Previewable** means the inventory recognized an input. It says nothing about whether an importer can reproduce it. Conflicts overlap that count. Only skill directory names are compared with the destination. Skipped and unsupported inputs include reason counts. A truncated category needs further inspection. An empty result can mean the wrong directory.

Use a complete database backup if a journal is present. Never remove the original journal to get a count. Linked roots are refused and linked inputs are skipped. The scan limits are 128 MiB for the database, 1 MiB for text, 256 KiB for a skill manifest, three skill directory levels, 2,000 scanned skill entries, 500 skill candidates and 5,000 definitions each for MCP and schedules.

Keep the original installation intact. Before switching, follow the [daily trial and rollback checks](WORKSHOP_ROADMAP.md).

<a id="whole-move"></a>
## Rehearse the whole move and take it back

Try this on a profile you can lose, with a complete offline copy of the Hermes folder. `FOLDER_WITH_HERMES` holds that copy as `.hermes`. `NAME` is the Nerva profile, `NERVA_DATA` its folder (`nerva -p NAME profile status` prints it), and its hub is stopped. Without an installed `nerva`, write `python -m agents.cli.nerva` in its place. The sections below explain each command.

1. Make the way back, and write down the archive name that it prints: `nerva -p NAME backup create --label before-import`
2. See what would come over. The first command counts everything. The second names each server and schedule with its conflicts and with what Nerva has no place for, each skill and memory line that would stay behind, and the folder it would write into. The third lists the conversations and prints the review hash. None of them writes anything: `nerva import preview-hermes --source-root FOLDER_WITH_HERMES/.hermes --destination-root NERVA_DATA`, then `nerva -p NAME import plan --from hermes --home FOLDER_WITH_HERMES --only skills,persona,memory,mcp,schedules`, then `nerva -p NAME import transfer-hermes review --source-root FOLDER_WITH_HERMES/.hermes --destination-root NERVA_DATA`
3. Bring it over. Leave a part out of `--only`, or a conversation out of the `--session` choices, and you start without it: `nerva -p NAME import transfer-hermes apply --source-root FOLDER_WITH_HERMES/.hermes --destination-root NERVA_DATA --session HERMES_ID --confirm REVIEW_SHA256`, then `nerva -p NAME import apply --from hermes --home FOLDER_WITH_HERMES --only skills,persona,memory,mcp,schedules`
4. If a command was cut short, run it again. Running it a second time adds nothing. This lists the conversations that arrived: `nerva -p NAME import transfer-hermes receipts --destination-root NERVA_DATA`
5. Start the hub and look: the conversations in **Sessions**, the skills waiting for your review, the facts waiting in **Memory**, the servers not connected, the jobs paused. Then stop the hub.
6. Go back to the state of step 1: `nerva -p NAME backup restore ARCHIVE_NAME --exact --confirm RESTORE`

Without `--exact` a restore only puts back the files that the archive holds. Imported skills and waiting facts are files made since, so they would stay, and so would everything else if the profile had never been started before step 1. [What an exact restore removes](backup-rehearsal.md#exact-restore) has the details.

The commands above connect to nothing outside this computer. Keys, Hermes' own permissions and the people it let in stay behind. The hub makes one lookup of its own, with or without an import: the public word list it counts tokens with, when this computer does not have it yet.

<a id="move-in-desktop"></a>
## Move in from the desktop

**Connect → Move in** (`/v2/console/migration`) does this while the hub runs, for Hermes, OpenClaw, Claude Code and Codex. It reads the installations in the home folder of the account the hub runs as (`~/.hermes`, `~/.openclaw`, `~/.claude` with `~/.claude.json`, `~/.codex`). It is for the administrator, and no path is sent from the page. Conversations move separately, as described below.

When one of these folders is a link, as in many dotfiles setups, it is named as **not read**, with what to do. `nerva import plan` says the same.

1. **Read the plan.** It lists everything found, what would stay behind and why. A permission or memory line that looks like it holds a key stays behind, and so does a skill with a key in its name. Reading writes nothing, there or here, and shows no value of a key.
2. **Tick what you want** and press **Bring over**. New lines are ticked for you, except keys and text that looks like an order to an assistant. If anything in the plan changed since you read it, here or there, nothing is brought over and you read it again.
3. **Approve it again here.** Each part waits in the page that already decides such things:

| Part | What you get | Where you approve it |
| --- | --- | --- |
| Skills | The `SKILL.md`, quarantined. Other files of the folder stay behind and are listed. | Pending skills |
| Persona | A preview file that no agent reads. | You copy from it what you want. |
| Memory | Each line, not remembered yet. | Long-term memory |
| MCP servers | A saved server that is not connected, with read-only tools and none of them offered, without values and headers. | MCP servers |
| Permissions | A card for each terminal command that ran there without asking. It keeps asking here until you approve the card. | Decision inbox |
| Schedules (Hermes) | A paused job that delivers nowhere. | Jobs |
| Keys | A copy in the encrypted store. | Nothing more: a provider's key can switch that provider on. |

**Permissions.** Only a permission for a plain terminal command has an equal in Nerva: `Bash(...)` in Claude Code's `settings.json` and `settings.local.json` and in `allowedTools` of `~/.claude.json`, and `prefix_rule` lines in Codex' `rules/*.rules`. It becomes the request for a rule under [Terminal commands without asking](FLAGS.md), for your main agent on this computer, in the project's folder or else the terminal's default folder, with the same limits as a rule you ask for yourself, so the terminal has to be on. File and web permissions, tools of a server, approval modes, sandbox settings, Hermes' allowed kinds of command and OpenClaw's allowed programs are listed as not brought over. A denial brings nothing over, and no permission is offered that would let through what the other assistant refuses or asks about. When one of its rule files cannot be read, none of its permissions is offered. Rules kept inside a project's own folder (`.claude/settings.json` there) are not read, and neither are those that an administrator set for the whole computer: what they refuse is not held against a permission.

**Again.** Read the plan as often as you like. What is here already is listed as such and cannot be ticked. What you declined stays declined. A skill that changed there can be brought over again: it replaces the copy here, goes back to review, and the earlier copy is kept. A server or key of yours with the same name is never replaced.

**Undo.** Every import is listed under **Imports made here** with how each line stands now. **Undo this import** takes out what it brought over, also what you approved since: the server is disconnected and removed, the command asks again, the fact leaves the agent notes, a new skill goes and an updated one returns to the earlier copy, waiting for review. What was changed since stays, and the page says which and why. So does what you removed and added again yourself, or brought over again with a later import: undo that import first. A key, a memory line or a skill that you added again by hand, exactly the same, is taken out, since nothing tells the two apart. A server that you gave keys stays too, since removing it would delete them. You can press it again after you dealt with those. An import that was cut short is listed and can be undone as well. The emergency stop and the kill switch hold an import. The emergency stop does not hold an undo; the kill switch can hold the part that puts a skill back.

The record of an import is a file in `imports/runs` in the profile's data folder. It holds names and digests, no text of a memory and no value. When an import replaces an older persona preview, a copy of that preview is kept beside it for the undo.

## Import skills, persona and memory

This is a separate command with its own source selection. `--home` is the folder that contains `.hermes`. Put `-p NAME` before `import` for a named profile: everything it writes, `cleanup` archives included, then goes to that profile's folder, unless you choose another one with `--skills-dir` or `--archive-dir`.

```text
python -m agents.cli.nerva -p NAME import plan --from hermes --home "FOLDER_WITH_HERMES"
python -m agents.cli.nerva -p NAME import apply --from hermes --home "FOLDER_WITH_HERMES"
```

Skills arrive quarantined, persona files become a preview, and each memory fact waits for you. Start the hub for that profile and decide them in **Memory → Long-Term Memory**, or with `nerva -p NAME memory pending`. An approved fact is in new conversations, a rejected one is not saved. [Facts you imported](memory-write-review.md#facts-you-imported) has the limits.

`plan` writes nothing, and neither command changes the old installation.

Both say what stays behind, a line for each, and `--json` holds the same:

- **Other files of a skill.** Only `SKILL.md` is imported. The rest of its folder is named, a folder in it by its own name (`left_behind` in the JSON and in the `manifest.json` of the imported skill, up to 200 names). A name that looks like it holds a key is not shown.
- **A skill that is not imported**, with its folder and the reason: Nerva has a skill of that name, its `SKILL.md` is not valid or too large, it is a link, or the import was refused. Skills are looked for three folders deep. Folders whose name starts with a dot are not searched.
- **A memory line that is not imported**, with its file and line number (`places` and `memory_left_out` in the JSON): it reads like an instruction to an assistant, it is too long, it stands in a code block, or the file holds more than 200 facts. The text of the line is not repeated. Headings and separators are not listed.

For OpenClaw use `--from openclaw`; `--home` is then the folder that contains `.openclaw`. Skills are read from its `skills` folder and then from `workspace/skills`. When both hold a skill of one name, the first is imported and the plan shows the second as skipped (`exists`). `--json` names the folder of each skill (`source_dir`).

Tokens stay where they are unless you name them. `plan` and `apply` say how many they found in the token files (`.env` for Hermes) and left behind. To include them, run the same command with `--only skills,persona,memory,tokens`. They are then saved in Nerva's encrypted store (`security/secrets.enc` in the profile's folder) and never printed. Earlier versions of `nerva import apply` saved them in a `secrets.enc` directly in that folder, which Nerva does not read: import those tokens again. A token that is already in the store is `skipped`, in the plan too; `--overwrite-tokens` replaces it and also needs `tokens` in `--only`. The count covers those files only: a key that you wrote into a memory note, a persona file or a skill is part of that text and is imported with it.

`import cleanup` moves the old files, token files included, to an archive in the profile's folder. Import the tokens that you want in Nerva before you confirm it.

## Bring MCP servers and schedules over, switched off

These two come over only when you name them, and only while the hub of the chosen profile is stopped. Schedules are read from Hermes only. Servers also come from Claude Code (`~/.claude.json`), Codex (`config.toml`) and OpenClaw (`openclaw.json`): name it in `--from`. `plan` and `apply` without them say how many they left behind.

```text
python -m agents.cli.nerva -p NAME import plan --from hermes --home "FOLDER_WITH_HERMES" --only mcp,schedules
python -m agents.cli.nerva -p NAME import apply --from hermes --home "FOLDER_WITH_HERMES" --only mcp,schedules
```

- **A server** is saved and not connected. The hub also passes it over at start when `JARVIS_MCP_AUTOCONNECT` connects your other servers. Its variables arrive as names without values, its headers not at all. It may use read-only tools, and none is offered until you choose it. In the MCP panel, edit the server to type the keys it needs, then use **choose tools…** or **connect**. `nerva mcp list` shows it as `imported, waits for you`. Once you press **connect** it is like any other server of yours, also when that first try fails.
- **A schedule** is a paused job that delivers nowhere (`deliver: []`). The reason it is paused, in the Jobs panel, names the place it delivered to in Hermes and what did not come along. Choose where it delivers here, read it, then resume it. Resuming clears that text, so choose first.

The report has a line for each one and lists by name what Nerva has no place for, never with its value. A server is left in Hermes, with the reason, when its command, address or tool filter looks like it holds a key, names a variable such as `${HOME}`, or has a shape Nerva refuses to start. So is a job that runs a script, watches a page or works in a folder of the other installation, one that is over, and one whose schedule Nerva cannot keep. Weekday names, ranges and steps in a cron expression are rewritten to the same days. A job "every 24 hours" becomes one at its time of day. An interval runs on the clock here, so `every 2 hours` means at even hours.

A key is recognized by the name in front of it, by its form, or because the profile's `.env` or `config.yaml` holds it under such a name. A short key with none of these, as in `-p swordfish` or "the password swordfish" in a prompt, comes over as part of the text. Read the commands and prompts for such words first.

Run it again whenever you like: what is already in Nerva stays as it is, also after you edited it, and a job you deleted comes back paused. A server of yours with the same name is never replaced. If the import is cut short, run it again.

## Transfer selected conversations

Use the same complete, offline `state.db` copy. Select the destination Nerva profile with `JARVIS_HOME` and, for a named profile, `-p NAME`. `--destination-root` must equal that selected profile's actual data root (`<JARVIS_HOME>-profiles/NAME` for a named profile). Stop its hub and coordinator first. The commands below use the default profile as an example; replace the quoted paths and IDs with your own local values.

```text
python -m agents.cli.nerva import transfer-hermes review --source-root "HERMES_COPY" --destination-root "NERVA_DATA"
python -m agents.cli.nerva import transfer-hermes review --source-root "HERMES_COPY" --destination-root "NERVA_DATA" --page 2
python -m agents.cli.nerva import transfer-hermes review --source-root "HERMES_COPY" --destination-root "NERVA_DATA" --session "CHOSEN_HERMES_ID"
python -m agents.cli.nerva import transfer-hermes apply --source-root "HERMES_COPY" --destination-root "NERVA_DATA" --session "REVIEWED_HERMES_ID" --confirm "REVIEW_SHA256"
python -m agents.cli.nerva import transfer-hermes receipts --destination-root "NERVA_DATA"
python -m agents.cli.nerva import transfer-hermes undo --destination-root "NERVA_DATA" --session "IMPORTED_NERVA_ID" --confirm "CONTENT_SHA256"
```

Review shows the 50 newest conversations on page 1, with total and page counts. Use `--page N` to inspect older chats, or repeat `--session ID` to review up to 50 exact choices. The report includes text turn counts, omitted row counts, counts of retained rows stripped of tool metadata, redaction counts and any existing import conflict. Add `--json` for machine-readable details. Apply accepts one or more repeated `--session` choices, requires the matching review SHA-256, and prints each imported Nerva ID and content SHA-256 for undo. A page review authorizes only IDs shown on that page; use the same `--page N` when applying from a later page. An exact-ID review authorizes exactly those IDs. The review hash binds the offline database bytes, destination path and reviewed selection: if any changes, review again. A repeated apply reuses an identical import; a changed conversation with the same Hermes ID is reported as a conflict. If a batch stops partway through, rerun it with the same choices and review hash. Completed chats are reused.

If you lose the terminal output or a batch stops, use `receipts` to recover each committed Hermes ID, Nerva ID and content hash from the selected destination. It works without the source copy. Use `--page N` for older entries. Compare these IDs with the original plan before resuming or undoing. A receipt records an import. Undo checks the current state separately. The JSON apply result includes the hash of the source snapshot that was read. Keep the offline copy unchanged during migration.

A Windows trial used synthetic rows in the upstream release and development database layouts from the [December audit](research/2026-12-08-hermes-audit.md). The importer process exited immediately after committing the first of two chats. A fresh process recovered its receipt with the source directory unavailable. After the copy returned, retry preserved the first ID and completed the second import. Both undos succeeded and the source database hash stayed unchanged. This covers process interruption. Power loss and live installations still need separate checks.

### Continue a long conversation

Generate a new review with this version before applying. Older confirmation hashes expire with this change. Check the displayed title as well as the message counts. New chats retain a cleaned, shortened title when available. Existing Nerva titles stay unchanged.

A long conversation becomes separate, numbered Nerva chats. For example, 205 short messages can become three chats with 100, 100 and 5 messages. Each part fits both native limits of 100 messages and 512 KiB of serialized history. A question and its immediately following answer stay together. The importer refuses a chat with over 2,000 active source rows or an eligible message longer than 32,768 characters after redaction.

Open the last part to continue the most recent exchange. Search older parts for earlier details. Each part has its own history. Continuing one does not automatically supply the others to the model. Check the original for any omitted context.

- Review shows the number of parts and how many have already been imported. The JSON fields are `parts` and `imported_parts`.
- Apply prints a separate ID and undo hash per part. In JSON, the first part carries the source conversation's omission and redaction totals.
- If interrupted, repeat the same command against the unchanged copy. A fresh review can also recover missing parts. A source rename requires a new review but does not duplicate previously imported messages. Changed text conflicts with the earlier import.
- Undo each untouched part separately using its own receipt. Keep this importer available for recovery if you switch to an older version.

**Windows trial.** On disposable copies of both database layouts in the December audit, the importer process exited after committing part one. A new process recovered the receipt. Repeating the transfer preserved the same three destination IDs and all 205 eligible messages. The release-layout trial undid all three parts. On the development layout, the desktop showed one imported and two remaining in the saved partial report. Owner search found the first and last messages and omitted a model-only row. After restart, resuming the last part by title sent its final marker to a loopback test responder. The first part's marker stayed out of that request. Undo protected the continued chat and removed the other two. Both source database hashes stayed unchanged.

### Browse by source and recorded calls

Open **Sessions** as the owner. Select **Show source and tool counts** to inspect saved histories. Choose a source, an inclusive minimum or maximum, or **No recorded calls**. Combine these with the project, archive, date and agent controls. Select **Load older sessions** to search another page, even if the current page has no matches. Use **preview** to read the retained transcript without switching the active conversation.

From an owner terminal, try these examples in the same profile.

```text
nerva sessions history --interactive --limit 10
nerva sessions history --interactive --source hermes --archived
nerva sessions history --min-tool-calls 2 --max-tool-calls 5 --json
nerva sessions history --source native --max-tool-calls 0
```

In interactive mode, enter a row number to read its recap, `n` to scan further or `q` to leave. This selects the listed session for inspection. It leaves the active chat unchanged. Each scan respects the result and page limits. For scripts, check the stop reason and continue with the returned cursor when present. Concurrent edits can change later pages.

**What the labels mean**

- `native` means the session has no import lineage. `hermes`, `claude`, `codex` and `nerva` identify the recorded import source, including inherited provenance. A restored Nerva transcript can therefore differ from a native conversation. `unknown` means the source could not be established.
- Counts include repeated tool names on retained, saved assistant turns in that session. A count of zero means no calls were recorded there. The offline Hermes text transfer strips tool metadata. Compaction, older formats, separate parts and unsaved turns also limit coverage. Check the original history before drawing conclusions about prior actions.
- An unavailable count appears as unknown and fails numeric filters, including zero. A missing or inconsistent saved history can still have a known source. Reload after a turn finishes to inspect its saved state.

If the desktop reports that counts are unavailable, you can still page through sessions on an older hub that supports pagination. Update the hub to enable the filters.

The owner page reads saved histories only when requested. Browsing does not send their contents to a model or execute any listed tools.

### Show only Telegram chats, or hide them

In **Sessions**, set **Channel** to **Only Telegram** or **Hide Telegram**. The hub applies the choice before it cuts the list into pages, so it also reaches chats you have not loaded yet. It combines with the project and the archive tab, and stays set when you change either of them. In the terminal:

```text
nerva sessions history --telegram only
nerva sessions history --telegram hide --archived --json
```

A Telegram chat is one that holds a message a person sent from Telegram. The row carries a `telegram` mark (`delivery_channel` in JSON). A chat shared between Telegram and the desktop has the mark too, and so does a chat you continue from a Telegram one or copy with `/branch`, `/undo` or `/retry`, or with a branch made in **Sessions**. A message that Nerva alone sent to your phone does not add it. The mark stays when the Telegram message is undone, and a separate Telegram chat has it from the start, before its first message.

The mark is separate from the import source above. A conversation imported from Hermes keeps its source and is not marked, even if it once took place on Telegram.

Every other chat reads `unknown`, which means that no Telegram message is recorded there. Older versions of Nerva did not record it. Their chats are recognised by the ID that Nerva gives a Telegram chat. An older chat that was shared with the desktop, or continued under another ID, stays unknown until a new Telegram message arrives in it. **Hide Telegram** still lists those.

The other channels have no filter.

### Track unread replies

Open **Sessions** as the owner and enable **Show read status**. This option reads the retained histories on the pages you load. The browser remembers the switch locally. The hub stores the actual mark in the current profile, so another tab can see it after refresh.

- **Unread** means the latest saved assistant reply needs attention. A new reply changes a previously read conversation back to unread. Sending a question alone leaves its previous reply's status intact while that reply remains in history.
- **Read** means you explicitly marked that reply read. Previewing, resuming, searching and opening another panel, such as Settings, leave the mark alone.
- **Unmarked** identifies an inherited reply in a copy, import or continuation with no explicit choice. Each conversation has its own mark.
- **Empty** means no assistant reply is available. **Unknown** means Nerva could not verify the saved state. Neither counts as read.

Filter loaded sessions to **Unread**. Preview the conversation, review the latest reply and choose **mark read**. It leaves the unread list. To put it back, clear the filter, open the preview again and choose **mark unread**. Load older pages to check earlier sessions.

The first page refreshes when the window regains focus unless a preview is open or you have loaded older pages. Use **Reload** to check manually. If another window saves a reply or changes the mark, choose **refresh preview** before marking. Reopen the preview after a hub restart or an uncertain save. A stale action cannot acknowledge a different reply. The mark survives a restart and does not change archive, pin, project or import placement. Older hubs can still show the ordinary list without marks.

This tracks one retained assistant reply per conversation. It does not count individual unread messages or send operating system alerts. As with other session controls, use one hub per profile. A preserved preview can be older than the list. Nerva identifies a reply by the conversation instance, timestamp, agent and text. Identical replies sharing all four values are indistinguishable.

### Branch a chat or move it to a project

Use a branch to try a different answer while keeping the original conversation. Open **Sessions** as the owner, preview the retained conversation and choose **branch or move to project**.

1. Select the last message you want to keep. The copy includes that message. The numbers are saved turn indices, so hidden messages can leave gaps.
2. Choose a Workshop project or **Unfiled**, then create the branch. This only files the chat. It does not send anything to a model or copy board content.
3. Choose **resume new chat** when ready. Open Chat to continue. You can rename the copy in Sessions. Its initial name identifies the selected turn. Review the copy to see the immediate source ID, source type and cutoff.

**What the branch holds.** The whole conversation through the selected message, as it is stored: the unmasked text, times, agents, the hub's own hidden notes, and the records of tools, images and model use. This includes the oldest messages of a long chat, also those it no longer loads. Nothing in the original changes, and renaming, continuing or deleting one leaves the other intact. The branch keeps its source ID after the original is deleted. It does not become the current chat until you resume it.

**What stays behind.** Later messages, pictures you attached (the branch keeps that there were some and what was answered), permissions, approvals, folders, loops and scheduled jobs. Plan mode is on in the branch when it is on in the original.

**Trust.** A branch is trusted no more than its original. Imported history keeps its origin, stays fenced as untrusted text and is for the owner only. A branch counts as written by the owner, so a guest who can read their own conversation cannot read your branch of it. Only the household setting that shares conversations opens it, as it does any other chat of yours.

The review masks recognized secrets; the branch, like the original, does not. A page shows up to 100 messages with the number of images and tool calls beside each. Choose **show earlier messages** for the rest of a long conversation. The review covers all of it, so any change to the chat, or a restart of the hub, asks for a new one. If some of the oldest messages were already lost before Nerva kept them, the review says so. Editor conversations keep their separate folder scope and cannot be branched here.

Branches made by earlier versions are text imports and stay as they are.

**Move the original.** Choose the destination under **Original chat project** and check every listed ID before confirming. A move covers the continuation family and other saved parts of the same split Hermes import. Independent copies keep their own placement. Choose **Unfiled** to detach, including when a linked board is missing. Moving preserves titles, archive status, pins and messages. A placement change can prevent offline undo of an import. If a move loses its confirmation, review the current placements before trying again.

**Recover a copy.** If the response is lost, retry the same request. The desktop keeps its ID, selection and review revision in this tab's session storage when available. Reopen the preview in the same tab. A matching retry returns the original receipt while the copy still exists, even after the original changes. The receipt gives the project at creation. Review the copy for its current location. If the tab or storage is gone, check Sessions for the copy before starting another one.

The terminal takes the same actions. Substitute the actual session ID, revision, turn number, new request UUID and optional project ID. Keep the exact command for a retry. A fresh UUID starts a separate copy.

```text
nerva sessions branch ID
nerva sessions branch ID --from-turn 0
nerva sessions branch ID --revision HASH --through-turn 3 --request-id UUID --project-id PROJECT
nerva sessions move ID
nerva sessions move ID --revision HASH --project-id PROJECT
nerva sessions move ID --revision UPDATED_HASH --detach
```

`--from-turn` reviews another page of a long conversation; the revision is the same on every page. Omit `--project-id` on a copy to leave it unfiled. Run the review again before another move. Add `--json` for structured output. An owner review prints the retained text, so keep its output private.

### Find an older message

As the owner, open **Chat → Options → Search chat history**. Enter words from a message. Use **Next page** to go beyond the first 20 matches. **Previous page** returns to the pages already displayed. Choose **Review source** to check the current message before continuing. Opening a result does not send it to a model.

In **Workshop → Find saved work**, use **Next chat page**. Projects, sources and cards stay in place while you browse conversations. Select **Open exact result** to read the matching turn. Changing the query starts over. If the order changes while you browse, run the search again.

Both views include retained native messages, archived conversations and unopened imported or continued text. Ranked snapshots come first, followed by unopened histories in newest-session order. The hub checks each returned message against its current readable transcript, masks recognized secrets and omits flagged text. Guests cannot request any page. Previously displayed pages can age while the dialog is open. Search again to refresh them.

A page can be empty after filtering. Continue if a next button is available. If the hub reports incomplete coverage, narrow the terms or retry when busy conversations are idle. If a known message opens but search keeps missing it, [check the index on a stopped copy](backup-rehearsal.md#repair-chat-search-offline). Deleted turns, unretained messages and omitted import data cannot be recovered through search. If a conversation is answering while you search, the page comes back without it and says that some history was unavailable. Search again when it is done.

From an owner terminal, the same search runs over the same conversations.

```text
nerva sessions search "orchard planting"
nerva sessions search "orchard planting" --all --json
nerva sessions transcript SESSION_ID -o conversation.json
nerva sessions transcript SESSION_ID --all -o conversation.json
```

Each line names the conversation and the message number. Without `--all`, continue with the printed `--cursor` and the same words.

A conversation is complete however long it grows. A model is still sent only its newest messages, 100 unless you change **Max turns per session** in the settings; the older ones stay on the hub, and search, reading and `nerva sessions transcript` cover them. A message keeps its number.

A long conversation comes a page at a time, up to 100 messages. In **Sessions**, a preview shows the newest page and says how many messages come before it: **earlier** and **later** turn the pages, and **download JSON** saves the page on screen. In the terminal, `nerva sessions transcript SESSION_ID --all -o conversation.json` writes every message. Such a file is for reading; it cannot be restored.

Every way back works for a long conversation: the list, **Continue this conversation**, `nerva chat --resume` and `--continue`, Telegram and an editor. **Continue** and an editor's fork start the new conversation from the newest messages that fit in 100 messages and 512 KiB. The original keeps all of them. A portable file for another profile holds only the messages Nerva still loads for that conversation; when those are more than 100, it is refused. The terminal says how many earlier messages a continuation or a portable file leaves out.

The first search after an update gathers the older messages of conversations that were full before it. It can say that the result is not complete while it does; search again. In one case they cannot be told apart from text you took back: a conversation that was already full and had a rollback in it. Its older messages stay out, and the search says that some history was unavailable.

**API.** Send the same query to `POST /sessions/search` and pass the previous `next_cursor` as `cursor`. Keep it private. There are at most 20 results and 100 candidate checks per page. A changed query or reordered prefix can return HTTP 409. Restart without a cursor. When there is no cursor, `truncated` can still signal a scan limit or unavailable history. The indexed search considers up to 5,000 candidates. Its fallback has separate time and snapshot limits. The unopened history scan stops at 5,000 matches, 10,000 records or its three-second processing budget. A skipped snapshot can also make coverage incomplete. Native mobile is unchanged.

### Ask a local model to search

In desktop Chat, sign in as the owner with admin access, select **Frigga** with a local tool-capable model and enable the tool loop. Try this with disposable text first.

> Use session_search to find “orchard” in my chat history. Follow next_cursor until you find the planting date. Tell me which conversation it came from.

The model can also list your conversations, read one from the start, or read the messages around a match. Each of these comes in pages. It finds a match again by its number and time together, so it is never shown another message in its place.

The model decides whether to call the tool and follow another page. It can narrow the search to one session or speaker. If a page is too large, request fewer hits. Restart a changed search from the first page. Use manual search above to check the original.

**Who sees what.** The hub decides on every call, from who is speaking and which model is answering.

| Caller | Reach |
|---|---|
| Owner in desktop Chat, with a strictly local agent using loopback LM Studio or Ollama | All retained conversations, including unopened imports. The answer is private. |
| Owner on Telegram or with another agent, and the hub's own jobs, where the tool is offered | Saved conversations, page by page, each message up to 2,000 characters. An import that nobody has opened stays out, even when it is named. |
| Guests, and anyone speaking to the room microphone | Nothing. The tool is not offered, and a direct call or a borrowed cursor is refused. The hub cannot tell who is speaking by voice, so it treats a voice turn as a guest. |

In the second case an agent that may answer through a cloud model can read whole saved conversations, so their text can reach that cloud. The hub therefore records which agents a reply was made from, and holds back every message that may have been said with a strictly local agent (Frigga, Howard or Ultron). These are held:

- a reply that such an agent wrote or took part in, also when it was saved under Jarvis's name, and the question it answers. The hub saves a question and its own reply with the same mark, so two turns that run at once in one conversation, such as the parallel steps of a workflow, are not mixed up
- a question that got no reply, for example because no local model was running or you stopped it
- the output of commands such as `/recap`, and any reply that does not record its agents. **Every reply saved before this version is one of these**, so older conversations stay closed to these callers
- what was said while `JARVIS_STRICT_LOCAL` was on, and a reply for which a local agent searched this history
- a conversation restored from another Nerva
- in a workflow or a crew, everything said after a step that such an agent or a command answered, or that got no reply, because the hub writes each step's question from the earlier answers
- a title made from a held question, and a title you typed or imported while the conversation holds such a message. A continued chat follows the same rule for the name it takes over

A held message never counts as a match. When the conversation is read or listed, `[held: may have been said with a strictly local agent]` stands in place of the message or the title. A strictly local agent, or a hub with `JARVIS_STRICT_LOCAL` on, reads everything, and so do you in the desktop and the terminal.

The hold goes by who took part, not by what the text says. If Jarvis repeats in a later reply of its own something you told Howard, that reply is not held. Neither is text that you bring into a question to Jarvis yourself, for example by pasting it, attaching a saved message or keeping it in the session note.

A cursor from the private search does not work anywhere else.

In the private case the hub rechecks each match, treats imported material as untrusted and keeps this answer out of normal saved chat history. Your **question can be saved**. Copy any answer you need before leaving. Even an empty private lookup can have this behavior.

Explicitly naming `session_search` suppresses automatic plugin lookups for the question. Some English and Romanian history phrases also do this. Wording alone cannot guarantee privacy for arbitrary prompts, other tools or other model routes. Use the manual search for material you want to read without a model.

**December 9 trial.** In a disposable profile, the [built desktop test](../frontend/e2e/routing-consent.spec.ts) opened the final message of a 41-turn import on page three in both Chat and Workshop. It also checked a native match and keyboard focus after paging. A separate trial used a split synthetic Hermes transfer. After switching profiles and restarting, all 103 expected matches appeared once across six pages, even with a different page size. The guest request and the old cursor in an empty profile were refused. A concurrent import changed the result order. Workshop asked for a fresh search and then displayed the new message. [Backend tests](../tests/test_session_transcript.py) cover archived results, changed order, masking and an empty intermediate page.

### File conversations in a Workshop project

Create the destination board first. Stop the destination hub and coordinator. For a named profile, keep the same base `JARVIS_HOME` and set `JARVIS_PROFILE` for every command, or put `-p NAME` before `import`. Use the actual profile directory for `NERVA_DATA`.

```text
python -m agents.cli.nerva import transfer-hermes review --source-root "HERMES_COPY" --destination-root "NERVA_DATA" --with-projects --json
python -m agents.cli.nerva import transfer-hermes apply --source-root "HERMES_COPY" --destination-root "NERVA_DATA" --page 1 --session "REVIEWED_HERMES_ID" --project="BOARD_ID" --confirm "PROJECT_HASH"
```

Use the selected entry's `projects[].review_sha256` for `PROJECT_HASH` on the reviewed page. Check the ID when names match. Alternatively, open the private report in **Sessions → Move chats from Hermes**, choose **Workshop project** and copy the command. If you start the destination to do this, stop it again before applying. Reports can identify projects even after redaction. Keep them private. The untouched starter board is hidden. Existing reports and the default **No project** choice still work for unfiled imports.

Each part records the board ID on the conversation. The importer leaves board cards alone. Choosing a board does not insert its contents into the conversation. Keep the board store idle during transfer. Board checks and session writes use separate stores. The importer rechecks the board before writing each part. If it disappears or its identity changes, inspect receipts and review again. Resume partial imports in the same project. A retry cannot move existing parts between projects. Undo still requires an untouched part and its own receipt.

After restarting, open **Sessions → Choose Workshop project**. Pick a board and use **Load older sessions** or the **archived** tab. Project filtering covers all pages. Text search in this panel covers loaded rows. You can also click a visible project ID, including one whose board has since disappeared. Choose **All projects** to clear the filter. An older hub without project paging cannot provide this view. This workflow is desktop only.

In a disposable named profile, the built desktop generated the command for one 105-message chat. Running it twice returned the same two IDs. With 22 additional chats, two identically named boards held 24 sessions between them. The browser found the expected sessions across two pages, the archive and the other board. A second profile returned none for the first board. Undo removed an untouched part and refused the archived chat. The source database and board file hashes stayed unchanged.

### Recover a missing Workshop project

If a board disappears, its imported conversations stay in the profile. You can move one Hermes conversation, including its surviving parts and continuations, to an existing board or leave it outside projects. New continuations inherit the project. Recovery changes the project link and preserves the conversation IDs, history and origin. It cannot restore deleted boards or cards.

Keep a backup. Select the destination profile as above. Use the **original Hermes ID** shown by receipts. No source copy is required for this repair.

```text
python -m agents.cli.nerva import transfer-hermes receipts --destination-root "NERVA_DATA" --with-projects
python -m agents.cli.nerva import transfer-hermes repair-project --destination-root "NERVA_DATA" --session="HERMES_ID" --json
```

Open the private JSON in **Sessions → Move chats from Hermes**. Check every ID and choose a replacement or **Keep outside projects**. Copy the command, stop the destination hub and coordinator, and run it with the same profile. Keep the board store idle until it finishes. If the file exceeds the desktop limit, omit `--json` and use the choices printed by the CLI.

For a replacement, append `--project="BOARD_ID" --confirm "PROJECT_HASH"` to the repair command. For no project, use `--detach --confirm "REVIEW_SHA256"`. The two choices have separate confirmations. Review again if the parts, placement or target identity change. Restoring the original board also invalidates repair. Conflicting placements require inspection. Session updates commit together. The board file is checked separately before commit, so avoid concurrent board edits.

For an interrupted transfer, generate a fresh **import** review against the same Hermes copy and choose the repaired placement. Repeating the import keeps the IDs of surviving parts. Undo still refuses edited parts. There is no separate undo command for a placement change. Keep the backup if you may need the prior state.

**Desktop recovery trial (H439, December 9).** A forced process exit left only the first 100 messages of a 105-message synthetic Hermes chat. We created a continuation, deleted the board and opened the private repair review in the built desktop. The command refused to write while the profile was running. Offline it moved the surviving part and continuation to a different board with the same title. A fresh import added the last five messages. Repeating it kept the same IDs.

After restart, owner search and transcripts exposed the first, last and continuation markers. The project filter listed the continuation and the final part. A separate older chat from page two stayed outside projects and searchable. None appeared in the guest session list. The stored origins remained Hermes, including the derived continuation. The source copies and post-deletion board file kept their hashes. Regression tests also cover detach, stale choices, rollback on a failed child write and undo protection for earlier edits. [One test](../tests/test_h439_import_after_restart.py) repeats the whole path on synthetic data: a chat from page two, a repaired one with its continuation, a detached one and a restored one whose project is missing keep search, visibility, origin and placement after a restart. This checks local text transfer. Other agents, complete export, deleted board contents and live migration need separate evidence.

### What stays behind

The transfer brings only plain user and assistant text. Tool calls, tool results, system prompts, reasoning, structured or media content, model settings, credentials, approvals, skills, grants and jobs are not transferred. The importer requires the visibility fields present in Hermes v0.23.6. Hidden sessions stay out of listings and transfers. It skips marked display events, model-only rows, recognized summary carriers and malformed display metadata. Counts cover active rows only. Review each selected chat before relying on its history. Nerva marks imported turns as foreign history and keeps them inert. The built-in scanner redacts recognized credentials in text and titles. Arbitrary secrets written in ordinary prose may remain. Review the selected source conversations and restrict access to the destination profile.

### Undo a transfer

Undo removes only the imported Nerva chat while it remains untouched. It refuses a renamed, archived, pinned, resumed, or otherwise edited chat, and leaves the Hermes copy intact. Undo uses local session deletion, including SQLite page clearing and a request to truncate the write-ahead log. Copies, backups and storage remnants can survive. Neither command starts a hub or contacts a network service. Keep the offline copy until you have opened and checked the transferred chats in Nerva.

## Choose conversations in desktop Sessions

Open **Sessions → Move chats from Hermes** at `/v2/console/sessions`. Use the review command above with `--json`. Save its standard output to a new private JSON file outside the repository. In PowerShell, for example, append `| Out-File -Encoding utf8 -NoClobber -FilePath "NEW_PRIVATE_REPORT.json"` after replacing the filename with a private path. Keep the report and your terminal history private. IDs and titles can identify conversations.

Open that file in Sessions. The browser reads it in memory. Review omissions, redactions and conflicts, then tick individual chats. Already imported, changed and unsupported rows stay out of the selection. If you narrow a report that was already limited to exact IDs, generate the new review shown and open its output. A page report can authorize a subset directly.

Check IDs against your own trusted source. A report can be edited. The CLI checks the review token, source bytes, destination and selection again, but the token cannot authenticate displayed titles. Copy the command before stopping the destination hub. Replace both paths and run it with the intended profile selected and offline. Keep the receipt for undo. Close the panel or reload to clear the browser selection. The file stays on disk until you remove it.

The desktop trial used disposable copies of both upstream database layouts in the December audit. It exercised the browser selection, CLI import, repeat and undo, with unchanged source hashes. The native mobile client is unchanged. [Move in](#move-in-desktop) brings over the rest of a profile. Live acceptance remains open.
