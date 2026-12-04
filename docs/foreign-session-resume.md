# Resume and foreign conversation import

Local development candidate, 2026-10-10. This extends the existing free recap;
it does not call a model to summarize a conversation.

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

1. In the source profile, open **Console → Sessions**. Look in **archived** if necessary. Preview the conversation and choose **download portable JSON**. Keep that file private. Secret redaction is best effort and the text remains readable.
2. Switch to the destination profile and check the hub address. In **Sessions**, choose the file under **Restore one portable chat**. Choosing a file sends it to that hub for validation. No chat is created during preview. Check the source ID, turn count, suggested title, archive and pin.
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
a transcript. The projection accepts at most 100 retained turns and 2 MiB of
compact UTF-8 JSON before and after secret redaction. Redaction uses the existing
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

`nerva sessions transcript SESSION_ID` prints one validated JSON document.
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
