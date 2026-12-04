# Hermes development review, December 4

The latest published release checked on December 4, 2026 was [v0.23.6](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6). The [development revision](https://github.com/NousResearch/hermes-agent/tree/9da120b9b2061ee7ad43a8a952f2dee2142017f3) is timestamped 04:36 UTC. Its documentation describes changes to chat recovery and unattended work. This review adds no live Hermes trials.

| Compared with December 4 development | Commits ahead | Added files | Removed | Changed in place | Changed English pages |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Release](https://github.com/NousResearch/hermes-agent/compare/a6d60eda2aa6d0bf59189a79647ca8e35600a141...9da120b9b2061ee7ad43a8a952f2dee2142017f3) | 1,581 | 1,006 | 90 | 1,716 | 34 |
| [December 3](https://github.com/NousResearch/hermes-agent/compare/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd...9da120b9b2061ee7ad43a8a952f2dee2142017f3) | 220 | 57 | 7 | 506 | 8 |

The [34-page comparison](2026-12-04-hermes-development.csv) records the three Git blob IDs, pinned links and next checks. All three trees contain the same [438 English Markdown and MDX paths](2026-12-02-hermes-feature-index.csv) under `website/docs/`. We compared complete recursive trees because GitHub limited the file list to 300. The December 4 tree has 29,317 blob paths. Moves count as a removal and an addition. For every changed page we verified the bytes against Git on all three revisions.

Of the 34 pages, 26 suggest comparisons and eight are reference material. Documentation changes can describe existing behavior. Code changes outside the documentation need separate review. Keep the [December 3 checks and results](2026-12-03-hermes-development.md) as historical evidence.

## Nerva recovery result

The [two-turn trial](../benchmarks/2026-12-02-workshop-comparison.md#restoring-an-archived-conversation) recovered both pin and archive listing from full and quick backups. The initial test converted turns for the foreign importer, losing both flags. The [new transfer flow](../benchmarks/2026-12-02-workshop-comparison.md#moving-one-chat-between-profiles) previews a single chat and restores pin and archive placement atomically. Hidden parts, archive origin and project filing remain open.

## What to check next in WP-18

1. **Restore one conversation.** The [session guide](https://github.com/NousResearch/hermes-agent/blob/9da120b9b2061ee7ad43a8a952f2dee2142017f3/website/docs/user-guide/sessions.md) describes preserving pins, visibility, archive origin and project placement. Test a detached chat, an absent project and an older export as well as an ordinary pinned chat. Check what appears in search before opening the restored chat and again after restart.
2. **Join a waiting task.** The [board guide](https://github.com/NousResearch/hermes-agent/blob/9da120b9b2061ee7ad43a8a952f2dee2142017f3/website/docs/user-guide/features/kanban.md) and [decision rules](https://github.com/NousResearch/hermes-agent/blob/9da120b9b2061ee7ad43a8a952f2dee2142017f3/website/docs/user-guide/security.md) distinguish unattended work from a turn the owner joins. Use a harmless local fixture with one follow-up. Record which step needs a decision and what the board displays before and after the owner joins.
3. **Check two profiles on one installation.** The [update guide](https://github.com/NousResearch/hermes-agent/blob/9da120b9b2061ee7ad43a8a952f2dee2142017f3/website/docs/getting-started/updating.md) clarifies that the selected channel belongs to the installation. Use disposable profiles to compare the visible channel and installed version after an interrupted download. Keep the existing installation untouched.

The other four edited pages cover test partitioning, release retry reporting, internal plugin names and troubleshooting an excluded channel. They add no new product task. The existing channel exclusions and mobile freeze remain in force.
