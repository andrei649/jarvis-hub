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
