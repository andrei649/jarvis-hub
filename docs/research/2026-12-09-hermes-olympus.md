# Hermes 1.0 and the next daily-use checks

December 9, 2026 · [Daily-use plan](../DAILY_USE_P0.md) · [Backlog](../../BACKLOG.md#daily-use-after-hermes--2026-12-08) · [December 8 baseline](2026-12-08-hermes-audit.md)

## What changed for someone switching

[Hermes Agent 1.0.0, Olympus](https://github.com/NousResearch/hermes-agent/releases/tag/v1.0.0) was published at 12:23 UTC on December 8, after the earlier comparison. Keep the 697 historical requirements and the 220 daily priorities. Most release highlights were already visible in the development sources reviewed that morning.

For a first switch, try one imported chat, interrupt a reply, then reopen it and confirm the model and project. Before entrusting unattended work to Nerva, prioritize recovery of pending instructions, model failures and running jobs below. Keep remote machines, extra messaging channels and always-on startup outside the current plan. No live migration or account activation is part of this comparison.

## What the release covers

The [release source](https://github.com/NousResearch/hermes-agent/tree/2e0157dd930767521e3f9ed1a7f61a7b59a0576d) is an ancestor of the [December 8 comparison](https://github.com/NousResearch/hermes-agent/compare/2e0157dd930767521e3f9ed1a7f61a7b59a0576d...9dcc0aec470f261d7f37eef53428b0532c01d0e4) by eight commits. We checked every reference in [D01–D35](2026-12-08-hermes-changes.csv). All 25 directly cited commits and all five cited pull request merge commits are ancestors of the release. All five cited guides have identical Git blobs at both revisions. This establishes source coverage. Availability can still depend on installation, plugins and configuration. The release notes also disclose test waivers.

| Olympus workflow | What Nerva should prove |
| --- | --- |
| Desktop navigation, routine inbox and group work | HM-01 and HM-13. From Jobs, identify an interrupted delivery and return to the originating conversation. Keep cross-machine group work out of the daily switch. |
| Background helpers that resume after interruption | HM-11. Extend the [lost child recovery test](../../tests/test_subagent_resume_and_capability_diag.py) to a process restart and exhausted quota. Retain the child's working folder, parent and outstanding approval. A completed action must run once. |
| Prompt cache management | HM-08 and D06. Compare cold and warm usage for the same task. Show unknown prices honestly. Keep paid background requests off unless explicitly enabled. |
| Live tool connections and model controls | HM-16, D07 and D08. Exercise reconnect with an independent server. Show which tools remain enabled and whether renewed approval is needed. Compare [actual model attribution](../prompt-attribution.md) with the selected model. |
| Terminal rewind and conversation recovery | HM-04. Compare rewind, continuation and [independent copies](../hermes-preview.md#branch-a-chat-or-move-it-to-a-project) after restart. Identify which history survives each operation. |
| Setup and extension catalog | HM-06 and HM-10. Complete first local setup, then review and roll back one extension update. Do not equate catalog size with usable capabilities. |

## Development after the comparison

The [December 9 snapshot](https://github.com/NousResearch/hermes-agent/tree/84447581ed38b4d56e388ec1ce6783aac09ab88c) is dated 03:48 UTC. Its [440 commits since the comparison](https://github.com/NousResearch/hermes-agent/compare/9dcc0aec470f261d7f37eef53428b0532c01d0e4...84447581ed38b4d56e388ec1ce6783aac09ab88c) include merges, documentation and fixes. The following ten checks group changes relevant to daily use. Treat them as acceptance work within existing families. The initial review found no persistent read marker in Sessions. The [subsequent desktop implementation](../hermes-preview.md#track-unread-replies) covers explicit read state. Verify background notifications and the other behaviors separately.

| Check | Upstream evidence | Nerva action and passing result |
| --- | --- | --- |
| D36 · HM-04 | [Background replies and client presence](https://github.com/NousResearch/hermes-agent/commit/964099c3a17d284f43f07ecd0aa8af13dab80182) | Check persistent unread state in Sessions. With two tabs open, finish a reply in the background. Opening Settings must leave it unread. Reading an older reply must leave a newer one unread. Reopen after restart. Keep system notifications optional and private. |
| D37 · HM-04 | [Steering during retry](https://github.com/NousResearch/hermes-agent/commit/f0e4c06ba92968107cc979da6eafdd9c2bd8aa60) and [return from a card](https://github.com/NousResearch/hermes-agent/commit/37a6e05da678a17b1aa3e2bfc8043f00f824179b) | During model backoff, send a correction. Repeat on a Workshop task. Recover it once in the intended conversation. Explicit Stop must leave held work visible and unsent. |
| D38 · HM-07 | [Model settings and helper visibility](https://github.com/NousResearch/hermes-agent/commit/86d67aef2540590c4bf9ab9a79d359ded11d89fb) | With many agents, locate one by name and compare primary, helper and task models against a recorded turn. Show inherited choices and unavailable models. |
| D39 · HM-07 | [Vision destination](https://github.com/NousResearch/hermes-agent/commit/e21ce3db90e9f3ebc61849429fae0c307ec9f721) and [named endpoint settings](https://github.com/NousResearch/hermes-agent/commit/2e5bc7cb406647732b2f3f8235bf0a99d04fe0e1) | Use two local responders with the same model label. Switch endpoints, restart and inspect one synthetic image request. Keep the intended provider and compatible context limit. Fail visibly when the route is unavailable. |
| D40 · HM-13 | [Where a scheduled job actually runs](https://github.com/NousResearch/hermes-agent/commit/8b10ecbdff3ee7fad139f7a08287e45c1463e559) | Restart a disposable hub during a local script and separately during an agent job. Distinguish still running, interrupted and uncertain delivery. Reconcile before retrying. |
| D41 · HM-16 | [Tool listing when ping is unsupported](https://github.com/NousResearch/hermes-agent/commit/2c54703974306d4ee76e8c191e68258578eec62c) and [authorization refusal](https://github.com/NousResearch/hermes-agent/commit/ef18c9bd0d58dfdc48ad62bc48b04f69ef73dbff) | Against an independent local server, keep a working tool list usable when ping is unsupported. Stop on denied access, report it and avoid repeated reconnects. Never invoke a tool as a health check. |
| D42 · HM-10 | [Interrupted plugin publication](https://github.com/NousResearch/hermes-agent/commit/d5104d6c3b51c39d0e2ecb2f686b7f88c6c43706) | Interrupt an extension update. On restart leave an uncertain extension inactive, expose repair and verify unrelated local work can continue. |
| D43 · HM-08 | [Summary service failures](https://github.com/NousResearch/hermes-agent/commit/bf0b9fef9bded0453bee2e7a64609a99e64b3233) | Extend [compaction checks](../../tests/test_h674_compaction_hold.py) with all summary routes returning server errors. Keep the last good history. Recover after the service returns without permanent overflow or duplicate work. |
| D44 · HM-08 | [Context after mid-turn compression](https://github.com/NousResearch/hermes-agent/commit/f453f576bc28bf2b9bea0cc7492c3328754629c1) | Compact during a tool turn. Compare the next prompt before and after restart. Preserve the current request once and keep private recall out of a destination lacking consent. |
| D45 · HM-04 | [Filtering messaging conversations](https://github.com/NousResearch/hermes-agent/commit/7535e378afd4ad4a0d2a901d1e1e7ff8e30492d3) | Distinguish Telegram delivery from import provenance. Find or hide Telegram conversations beyond the loaded page and preserve project filters. Leave other channels and adoption telemetry outside scope. |

**D37 remains open.** At `aeb2601e6`, a correction queued before HTTP 503 was missing from the next model request in streaming and ordinary text. The preview now [refreshes guidance before an eligible local retry](../chat-reconnect.md#correct-a-running-local-reply). Regression cases cover successive failures, input limits and prior tool results. A queued receipt alone cannot guarantee another request. Desktop Chat now keeps a review copy across Stop or disconnect unless the hub confirms consumption. The user can edit or discard it. Test separate windows and return from a Workshop task. Preserve the original conversation and require an explicit send.

Start with D36–D41 in the existing daily queue. Run D42 when testing updates. Pair D43–D44 with long imported histories and D45 with session filtering. These checks do not increase the count of historical P0 requirements or the number with implementation progress.

## Documentation continuity and limits

The [documentation move](https://github.com/NousResearch/hermes-agent/commit/cdf4e2406b9fd7187a0efccb6cbdb306ea936083) relocated English guides from `website/docs` to [`apps/docs/content/en`](https://github.com/NousResearch/hermes-agent/tree/84447581ed38b4d56e388ec1ce6783aac09ab88c/apps/docs/content/en). A path-only comparison would incorrectly count the whole old tree as removed.

We compared recursive Git trees at the three pinned revisions. Both the release and the December 8 snapshot contain the same 440 English Markdown or MDX files. The December 9 tree also has 440. After removing the directory prefix, 87 paths retain identical blobs, 346 have changed blobs and seven switch from Markdown to MDX. Matching by relative name without the extension leaves zero unmatched topics. Formatting and navigation changes also alter blobs.

This review covers release notes, ancestry, documentation inventories and selected development changes. It does not certify every plugin, platform or installed binary. The [original inventory](2026-12-08-hermes-audit.csv) remains a dated assessment. Reassess a row only after testing its full scope.
