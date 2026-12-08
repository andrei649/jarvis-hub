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
| MCP | Definition counts under mcp_servers in config.yaml. Reconnect and approve tools independently. |
| Schedules | Entries in cron/jobs.json. Leave them inactive until a single scheduler owns each real task. |

**Previewable** means the inventory recognized an input. It says nothing about whether an importer can reproduce it. Conflicts overlap that count. Only skill directory names are compared with the destination. Skipped and unsupported inputs include reason counts. A truncated category needs further inspection. An empty result can mean the wrong directory.

Use a complete database backup if a journal is present. Never remove the original journal to get a count. Linked roots are refused and linked inputs are skipped. The scan limits are 128 MiB for the database, 1 MiB for text, 256 KiB for a skill manifest, three skill directory levels, 2,000 scanned skill entries, 500 skill candidates and 5,000 definitions each for MCP and schedules.

Keep the original installation intact. Before switching, follow the [daily trial and rollback checks](WORKSHOP_ROADMAP.md).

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

The transfer brings only plain user and assistant text, at most 100 text turns per selected conversation. Tool calls, tool results, system prompts, reasoning, structured or media content, model settings, credentials, approvals, skills, grants and jobs are not transferred. The importer requires the visibility fields present in Hermes v0.23.6. Hidden sessions stay out of listings and transfers. It skips marked display events, model-only rows, recognized summary carriers and malformed display metadata. Counts cover active rows only. Review each selected chat before relying on its history. Nerva marks imported turns as foreign history and keeps them inert. The built-in secret scanner redacts recognized credentials in text; arbitrary secrets written in ordinary prose may remain, so review the selected source conversations and restrict access to the destination profile.

Undo removes only the imported Nerva chat while it remains untouched. It refuses a renamed, archived, pinned, resumed, or otherwise edited chat, and leaves the Hermes copy intact. Undo uses local session deletion, including SQLite page clearing and a request to truncate the write-ahead log. Copies, backups and storage remnants can survive. Neither command starts a hub or contacts a network service. Keep the offline copy until you have opened and checked the transferred chats in Nerva.

## Choose conversations in desktop Sessions

Open **Sessions → Move chats from Hermes** at `/v2/console/sessions`. Use the review command above with `--json`. Save its standard output to a new private JSON file outside the repository. In PowerShell, for example, append `| Out-File -Encoding utf8 -NoClobber -FilePath "NEW_PRIVATE_REPORT.json"` after replacing the filename with a private path. Keep the report and your terminal history private. IDs and titles can identify conversations.

Open that file in Sessions. The browser reads it in memory. Review omissions, redactions and conflicts, then tick individual chats. Already imported, changed and unsupported rows stay out of the selection. If you narrow a report that was already limited to exact IDs, generate the new review shown and open its output. A page report can authorize a subset directly.

Check IDs against your own trusted source. A report can be edited. The CLI checks the review token, source bytes, destination and selection again, but the token cannot authenticate displayed titles. Copy the command before stopping the destination hub. Replace both paths and run it with the intended profile selected and offline. Keep the receipt for undo. Close the panel or reload to clear the browser selection. The file stays on disk until you remove it.

The desktop trial used disposable copies of both upstream database layouts in the December audit. It exercised the browser selection, CLI import, repeat and undo, with unchanged source hashes. The native mobile client is unchanged. Wider profile migration and live acceptance remain open.
