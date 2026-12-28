# Resume and foreign conversation import

How to go on with an earlier conversation, find or delete one, and bring conversations in from
another Nerva, from Claude Code or from Codex. Nothing on this page asks a model to sum a
conversation up.

`nerva chat -c "next request"` selects the most recently active unarchived
conversation. `nerva chat -r SELECTOR "next request"` accepts an exact ID, a
unique ID prefix, an exact title with normalized whitespace/case, or `latest`.
An exact ID named `latest` wins for `-r latest`; `-c` always means latest mode.
An ambiguous selection refuses with candidates and sends no chat request.
Exact selection can reopen an archived conversation without unarchiving it.
These flags are mutually exclusive with `--session`.

Selection uses the whole session store and does not change the hub's shared
active conversation. The chat request carries the resolved ID explicitly.
`nerva sessions continue` remains the separate operation that creates a new
compaction generation. There are no per-terminal breadcrumbs or expiry timers.

The recap shows the last ten exchanges and collapses tool calls to their names.
In one-shot `-z` mode it goes to stderr; stdout remains the final answer. Chat
does not prompt on a terminal to choose between sessions. JSON mode remains
structured output.

## Move one Nerva conversation

1. In the source profile, open **Work → Sessions**. Look in **archived** if necessary. Preview the conversation and choose **download portable JSON**. Keep that file private. Secret redaction is best effort and the text remains readable.
2. Switch to the destination profile and check the hub address. In **Sessions**, choose the file under **Restore portable chats**. Choosing a file sends it to that hub for validation. No chat is created during preview. Check the source ID, turn count, suggested title, archive and pin.
3. Cancel to discard the preview or confirm to save the copy. A new copy receives a new ID. The panel shows its list and final name. If that name was taken, Nerva appends a number. Open the chat yourself when ready. Importing never sends a message or runs a tool.

The portable file (version 2) carries the retained user and assistant text, a display title when available, and whether the chat was pinned and archived. Nerva stamps those choices when saving. Original times for pinning and archiving, the reason for archiving, hidden conversation parts, original agent identity, project membership, files, tool activity and executable state do not transfer. Archive controls the list a chat appears in. Imported text stays owner-only and carries imported provenance. Review it before using it in a new message.

The ordinary **download JSON** and older CLI transcripts (version 1) lack placement information. Their preview defaults to archived and unpinned. You can change either setting after import. Repeating the same source ID and normalized text history returns the existing copy, even if its title or placement has since changed. A changed history can produce a new copy.

Files must be UTF-8 JSON up to 2 MiB. Import accepts 1–100 retained text turns, each up to 32,768 characters with a timezone-aware timestamp. The normalized history must fit the existing 512 KiB import limit. Oversized histories are refused in full. Use a profile backup when you need the complete store.

### CLI transfer

Set `NERVA_HUB_URL` to the running source hub for the first command. Point it at the destination local hub before the other two. The profile flag alone does not change which running hub receives an online command. Replace the ID and digest placeholders. The preview prints the digest to use. Preview again if the file changes.

```text
nerva sessions transcript SESSION_ID --transfer --out conversation.json
nerva sessions restore conversation.json
nerva sessions restore conversation.json --confirm PREVIEW_SHA256
```

Export creates a new file and refuses to overwrite an existing path. The confirmation digest identifies the reviewed file. It does not authenticate its author. The CLI checks the file before sending it again and the hub checks the submitted text. Neither step grants native provenance to imported turns.

The checkpoint store upgrades the existing import table in a transaction to recognize Nerva as a source alongside Claude and Codex. Keep a backup before upgrading if you plan to downgrade. An older hub cannot interpret new Nerva import receipts. The native mobile app remains frozen. Use the web panel or CLI for transfer.

### Import several conversations

Under **Restore portable chats**, choose several `.json` files, or a `.jsonl` file with one portable chat per line. A file can hold up to 32 MiB and one import lists up to 100 chats. Text that is not a portable chat is refused in the browser and is not sent. The hub previews the rest. Tick the chats to keep and confirm once. Each chat is imported against the hash of its own preview, so one that fails does not stop the others.

**Undo import** beside an imported chat deletes that copy again. A single imported file has the same button. It works only while the chat is as it was imported. A chat you have used, renamed, moved, pinned or archived since is kept, and so is one that got a note, a checklist or a schedule. The button is gone once you close the result or leave the panel; after that, tick the chat and delete it. An undone import is a deleted chat, so it appears under **recently deleted**. All imports you undo while the panel stays open count as one delete there. A chat that was already here before the import has no undo.

## Delete several conversations and undo it

In **Work → Sessions**, tick the chats and choose **delete selected**, or let a rule find them: **delete empty chats** finds chats with nothing in them, and **delete old chats** finds chats not used for a number of days, from one source if you want. Only the chats you can see count as selected.

A review opens first. It names each chat with its message count and last use, marks pinned chats that you ticked yourself, and says which chats are kept and why. A rule never takes a pinned chat, the open chat, or a chat with a schedule or a running task. One review holds up to 200 chats. Nothing is deleted until you confirm. If any chat in the list changed after the review, nothing is deleted and a new review opens. A new message, title, pin, project, note, checklist item, schedule or continued part all count as a change. If a chat changes later, while the delete is running, that chat is kept and named in the result, and the others still go. Deleting a single chat works the same way: it is kept, and you are asked to try again.

Each chat is written to an encrypted backup before it is deleted. A chat whose backup fails is not deleted. A chat that was kept is not listed as deleted and does not use up one of the kept deletes. A continued chat is deleted part by part, the newest first, so a delete can stop in the middle of one. The result then says how many parts are gone. **Try the rest again** finishes that delete. **Undo** brings the whole delete back under the same chat ids: messages, title, pin, project, notes, checklist, continued parts and the long-term recall entries of the memory index in use. The stored files come back byte for byte. In a copy made before this version, a turn that contains a special line separator (U+2028, U+2029 or U+0085) comes back with every word, but always with U+2028. Spaces beside the separator and repeated separators are missing in such an old copy. **Recently deleted** lists the deletes that can still be undone. The hub keeps the ten newest deletes, or the number in `NERVA_SESSION_BACKUP_KEEP`. Deleting many chats together counts as one.

An undo does not overwrite anything. If another chat has taken the id, that chat is named and left alone. If the same chat is open in a different version, for example because you brought back an older delete, the list says so and keeps the button. Delete the open version first, then bring the other one back. If the title is taken, a number is added. Schedules tied to the chat come back paused. Results of actions you approved, a chosen personality, loaded skills and a link to a messaging channel do not come back. A task that was running is not started again. Deleting all your memory also deletes these copies. A copy that cannot be removed is named in the answer, and the rest is still erased.

The list in the console refreshes every 5 seconds while the tab is visible and nothing is ticked or open, so chats made in another window or by another process appear by themselves. It refreshes every 30 seconds when activity or read status is shown.

```text
nerva sessions prune --older-than 90 --source hermes
nerva sessions prune --empty
nerva sessions prune SESSION_ID SESSION_ID
nerva sessions prune --empty --apply REVIEW_SHA256
nerva sessions undelete
nerva sessions undelete SET
```

To delete one conversation with every part that continues it, `nerva sessions delete SESSION_ID` shows it and `--yes` deletes it.

Without `--apply` the command only shows the review and prints the command that confirms it. The confirmation deletes the conversations of that review and refuses if the list has changed. If a continued chat goes only in part, the command says so and names the part to review next.

**Erase for good.** The kept copies are what makes an undo possible. To erase them before newer deletes push them out, choose **erase for good** under **recently deleted**, or run `nerva sessions undelete SET --erase`. Nothing is erased then: a request waits in the Decision Inbox and names the chats. When you accept it, the copies of that delete are erased and it cannot be undone. If the copies changed in between, nothing is erased. A full backup of the data folder made while the chats were still there is not changed.

## Find, count and archive conversations by a filter

The list, the statistics, the bulk archive and the bulk delete take the same filter and mean the same chats by it. Every option you give must hold.

| Option | The chats it means |
| --- | --- |
| `--older-than DAYS`, `--newer-than DAYS` | Not used for, or used within, that many days. A chat is as old as its latest message, or as the day you last brought it back. |
| `--source`, `--telegram only\|hide` | Where the chat came from; whether a Telegram message is in it. |
| `--title`, `--model`, `--provider` | The text is part of the title, or of the name of a model or provider that answered in it. |
| `--min-cost`, `--max-cost`, `--min-tokens`, `--max-tokens`, `--min-tool-calls`, `--max-tool-calls` | What it used, from its saved replies and the cost ledger. |
| `--empty`, `--only active\|archived` | Nothing in it; in the list or in the archive. |

"At least" counts what was recorded. "At most" takes only chats whose figure is complete, so a chat with an unknown cost is never taken for a cheap one. These figures are not complete: all three for an imported chat, the cost of a model without a known price, and the cost and tokens of a chat with older replies that were saved without them. The cost is also not known when an older version recorded model calls for the chat that are in none of its replies. The cost ledger keeps the 500 chats used last: for an older chat only the replies count, not the work done for it in the background.

Chats of website visitors, webhooks and other people's MCP clients are never mixed with yours. `--visitors` on `list`, `stats`, `archive` and `prune` means those instead, and in **delete old chats** choose **Of: visitors**.

```text
nerva sessions list --model qwen --newer-than 30
nerva sessions pinned
nerva sessions stats
nerva sessions stats --source hermes
nerva sessions archive --older-than 60
nerva sessions archive --older-than 60 --apply REVIEW_SHA256
nerva sessions prune --older-than 180 --max-tool-calls 0 --only archived
nerva sessions browse
```

`archive` and `prune` with a filter first show which chats they mean and which they keep: a pinned chat, the open one, and one with a schedule or a running task. In chat, the owner can type `/sessions find`, `/sessions stats` and `/sessions pinned` with the same options, and `/sessions pin`, `unpin`, `archive` or `unarchive` with a title or ID (without one, the chat it is typed in). Chat does not delete. In **Work → Sessions**, **delete old chats** has the filter, and its review can archive the chats instead; **statistics** shows the counts.

## Archive by age, and the default project

Under **Work → Sessions → automatic archive and default project** you set two things. Both are off until you set them. A website visitor's chat is archived after 7 days without use whatever you set.

- **Archive chats not used for N days.** The sweep runs at most once in 24 hours (**Run the data lifecycle sweep at most every** in Settings), also when several Nerva processes share the data folder. It archives, and deletes nothing. It never takes a pinned chat or one that is open. **unarchive** brings a chat back, and its days count anew.
- **Default project folder.** Pick one of the folders Nerva may open (`JARVIS_FILE_ROOTS`). A folder that is outside them or does not exist is refused. Your chats read that project's instruction files and trusted skills, and `/worktree`, `/diff`, `/review` and `/verify` work there. A relative path given to a file tool still starts at the first of the folders in `JARVIS_FILE_ROOTS`.

Deleting archived chats by age is a separate setting (**Enable data-retention sweeps**). It needs your approval, waits at least 7 days after a chat was archived, and backs each chat up first, so **recently deleted** can bring it back.

After you delete chats, their space is given back to the disk at most once every 30 days (**Compact the databases at most every** in Settings).

## Import from the CLI host

`nerva sessions import --from claude PATH.jsonl` and
`nerva sessions import --from codex PATH.jsonl` read an explicitly chosen local
file. `nerva chat -r @claude "next request"` and `-r @codex` discover files under
the CLI user's `.claude/projects` or `.codex/sessions` directory. An optional
`:EXTERNAL_ID` selects a source conversation; ambiguous discovery refuses and
asks for an explicit source file. These aliases import a transcript; they do
not choose a model or provider for the new answer.

Only bounded user/assistant text and tool names are imported. System/developer
messages, hidden reasoning, tool arguments/results and media are omitted.
Unreadable, changing, symlinked or oversized sources refuse. The source reader
currently caps files at 2 MiB, 2,000 lines and 100 imported turns, with at most
32,768 characters per turn. It reads local files and makes no provider call.
These limits are deliberate refusals, not silent whole-file truncation.

The owner-authenticated CLI sends canonical text to `POST /sessions/import` on
a loopback hub; this importer refuses remote hub URLs.
The server commits the session, immutable seed, instance, clock and import
receipt together in SQLite, and reads the result back before returning success.
Repeating the same source ID and canonical content returns the same local
session; changed content creates a new import. A request ID cannot be reused
for different content. Source attribution is an owner-attested claim, not a
vendor signature. Personal source paths are not stored in the hub receipt.

## Access and history integrity

`POST /sessions/resolve` and `POST /sessions/import` require owner access.
Imported and derived conversations are owner-only at chat, stream, resume,
active memory, checklist and session-stamp boundaries. Guest session and recent
checklist lists omit them. Ordinary native sessions retain their existing access
rules.

Foreign history is presented to models as escaped untrusted data. Resuming it
does not authorize any instruction found in the transcript: actions derived
from it carry recall taint into the existing Action Kernel approval boundary.
Continuation, rewind and compression preserve its provenance. Corrupt or missing
required lineage refuses instead of treating imported history as native.
Once a snapshot write is attempted, a durable receipt marker prevents an absent
later snapshot from silently restoring the original import and losing replies.
Selected-image turns currently refuse foreign history; ordinary native image
turns retain their existing behavior.

Shared automatic embeddings, reflection and learning must not promote this
private history or its derived replies into common persistent facts. Those
promotion paths omit imported/derived sessions until private provenance and
access can be carried through the destination store.

The existing HUD Sessions recap remains available. This candidate adds CLI/API
import and selector entry points; it adds no browser or native file picker.
Claude Code and Codex source discovery is host administration. Native-device,
Windows file-opening and live-provider acceptance are not claimed.

## Retained current conversation text

The owner can preview redacted retained user/assistant text with
`GET /sessions/{session_id}/transcript`, or request the same JSON as an attachment
with `?download=true`. Responses use `Cache-Control: no-store`. The scope is
`retained_current_history`: it excludes system messages, tool payloads, media,
compacted archives and deleted or rewound turns. The endpoint uses the exact
addressed session without changing the active/default session. Missing, busy,
unverifiable or oversized history refuses the request rather than reconstructing
a transcript. One answer holds at most 100 turns and 2 MiB of compact UTF-8 JSON
before and after secret redaction: the newest ones, or with `?from_turn=N` those
from message number `N` on. `earlier_turns` counts the messages before the page and
`next_turn` is where the next one starts; each is absent when there is none. A
`?transfer=true` file is never a page: it holds the messages the conversation still loads
(**Max turns per session**), and is refused with HTTP 413 when those are more than 100. Redaction uses the existing
secret scanner; it does not promise removal of arbitrary personal information.

Owners can request `?references=true` to quote retained native text. Imported
sessions are ineligible. A turn carrying media or another chat source also
makes that turn and all subsequent retained turns ineligible for quoting.
Eligible turns include a `reference_revision`.
Both chat endpoints accept a `history_reference` containing the source session, turn,
revision, selected passage and cloud consent. The hub verifies the saved source
again before dispatch, then fences the exact passage as untrusted model input.
The destination must also be native. Its question stores the source ID, turn,
role and revision. Sourced chat responses and stream end events include
`history_source_used` so the composer can keep the draft when the destination
is busy. The original conversation stays available at its existing location.

`nerva sessions transcript SESSION_ID` prints one validated JSON document. With
`--all` it reads every page and writes one document of the scope `whole_history`,
which is for reading and cannot be restored.
`nerva sessions transcript SESSION_ID --out FILE` creates a private file only if
the destination does not exist; files, directories and symlinks are never
replaced. File publication requires secure private-file and hard-link APIs and
fails closed if unavailable. Use stdout where secure file export is unsupported.
`nerva sessions export` continues to export opt-in training trajectories.
In the browser Sessions panel, preview explicitly reads retained text without resuming
the session. Text is escaped, and closing or changing the session view invalidates
pending private responses. Download JSON streams with a header token when browser
file saving is supported; owner-session downloads report the request, not a
verified save. On mobile, `SessionsModal` previews the validated retained history
without resuming and saves the projected JSON document to the writable app folder
only on explicit owner action; H005 stays partial until full conversation archive
coverage exists.
