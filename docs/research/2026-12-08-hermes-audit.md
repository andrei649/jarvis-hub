# Can Nerva replace Hermes for daily work?

December 8, 2026 · [Nerva source under review](https://github.com/andrei649/jarvis-hub/tree/1dd618db00d64c5e2fa4767f7a5a1709e65f62ad) · [Switch plan](../WORKSHOP_ROADMAP.md) · [Active backlog](../../BACKLOG.md#daily-use-after-hermes--2026-12-08)

**Try Nerva alongside Hermes. Keep the existing installation available.** The most consequential unknowns are recovery after interruption, migration without lost state, memory boundaries and duplicate external effects. Start with SW-01 to identify the actual client, running backend and profile. A successful test of one checkout says little about a different running installation.

**December 9 update.** [Hermes 1.0 and subsequent development](2026-12-09-hermes-olympus.md) supersedes the release information below. The December 8 counts remain the baseline.

## What happened to the 697?

Every identifier survives exactly once in the [contract review](2026-12-08-hermes-audit.csv). The [original inventory](../HERMES_CAPABILITIES.md) measures a frozen August 31 target. The November finish decision selected a narrower set of everyday outcomes. Closing that queue did not satisfy every older requirement. This independent review leaves the original assessment and its IDs intact.

| Historical | Supported | Partial | Verify | Excluded | Total |
| --- | --- | --- | --- | --- | --- |
| equivalent | 186 | 0 | 1 | 2 | 189 |
| partial | 0 | 455 | 4 | 13 | 472 |
| excluded | 0 | 0 | 0 | 36 | 36 |
| Total | 186 | 455 | 5 | 51 | 697 |

- **Supported** means the existing scoped implementation has source or regression evidence. These 186 retain their earlier positive judgment. Native controls may differ. No new promotion to full equivalence was justified for a whole historical contract.
- **Partial** means a component exists but at least one requested behavior, integration, platform or proof remains open. Some component judgments carry forward. Validate the specific gap before implementing. One row can cover several behaviors.
- **Verify** means the next action is a decisive trial. H011 needs the complete checkpoint workflow, H554 an independent tool server, H595 execution recovery, H601 a playback device and H690 a native permission upgrade. H690 previously had a positive code assessment. The stronger device test is outstanding.
- **Excluded** retains 36 earlier exclusions and sets aside 15 more under the [current product scope](../decisions/2026-11-25-nerva-finish-line.md). Among those, H096 and H099 once counted as equivalent. Telegram remains supported. A held cross-channel requirement says nothing about whether individual Telegram actions work.

There are **460 checks to resolve** across overlapping contracts. Many can close together. A historical title can describe a larger system than Nerva needs. Exclusions, regressions to retain, document counts and implementation tasks have separate denominators. A single percentage would obscure the decision to switch.

### What changed inside partially met contracts?

| Area | Already in the audited version | Remaining decision or check |
| --- | --- | --- |
| H011, H643 | Windows checkpoint history, maintenance and HTTP diff | Restore a whole project across branches and reject intervening edits. |
| H012, H439, H642 | Import preview, selective staging and single-chat transfer with pin and archive state | Resolve conflicts, missing projects and unsupported data. Rehearse rollback without credentials or active jobs. |
| H037, H075, H581 | Board transfer and dry-run dispatch | Recover watchers, handle a waiting decision, wake dated work and preserve pause. |
| H060, H395 | Steering and interruption | Verify queued input stays held across Stop and reconnect. |
| H139, H522, H586 | F52 stores chat images across restart and supports purge | Check inline references, learning entry points and model-specific attachment behavior. |
| H146, H199, H449 | F53 adds unread job results and continuation | Record delivery separately for each destination and reconcile uncertain writes. |
| H150, H205, H554, H651 | Catalog, OAuth, filters, HTTP paths and scoped grant fixtures | Prove revocation and version fallback against another implementation. |
| H303, H304, H444, H576 | Office, notebooks, OCR and targeted patches with syntax checks | Compare entry points, ambiguous edits, truncation and the wider fuzzy matching cases. |
| H425, H462, H463 | Derived-memory cascade, barriers and graders | Preview affected records and preserve the original acceptance criteria through execution. |
| H603, H616, H640 | ACP stdio, browser takeover and session search with lineage | Test independent clients, reconnect, origin changes and compacted history. |

Keep the December Workshop gains when running these checks. F54 provides editable plans, F55 returns diagrams to chat, F56 supports review, F57 checks quotations and F58 adds browser takeover and origin-bound credential filling. Qualification of those features covers specific cases. Continue the [December 4 recovery comparisons](2026-12-04-hermes-development.md), including two profiles on one installation, waiting work and portable chats.

## What changed upstream?

The latest published stable release found on December 8 was [v0.23.6](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6), dated December 2. The separate [development snapshot](https://github.com/NousResearch/hermes-agent/tree/9dcc0aec470f261d7f37eef53428b0532c01d0e4) is timestamped 10:14:17 UTC on December 8. Its history includes 4,724 commits beyond the release and 3,143 beyond the [previous comparison](https://github.com/NousResearch/hermes-agent/compare/9da120b9b2061ee7ad43a8a952f2dee2142017f3...9dcc0aec470f261d7f37eef53428b0532c01d0e4). These totals include merges, fixes, tests and documentation. Do not promise development features to users of an older installation.

The [page index](2026-12-08-hermes-pages.csv) covers all 440 English Markdown and MDX files under website/docs at that snapshot. Paths are compared by Git blob. A rename counts as a removal and an addition. A new page can describe an older feature.

| From | To | Pages at start | Added | Removed | Changed in place |
| --- | --- | --- | --- | --- | --- |
| [September source](https://github.com/NousResearch/hermes-agent/tree/a28a5d03a9fa60418db5f44f3436fa2aa029c8f2) | release | 452 | 25 | 39 | 249 |
| [December 2 release](https://github.com/NousResearch/hermes-agent/tree/a6d60eda2aa6d0bf59189a79647ca8e35600a141) | December 8 | 438 | 2 | 0 | 171 |
| [December 4 development](https://github.com/NousResearch/hermes-agent/tree/9da120b9b2061ee7ad43a8a952f2dee2142017f3) | December 8 | 438 | 2 | 0 | 170 |

**Follow-up at 11:37 UTC.** [The next revision](https://github.com/NousResearch/hermes-agent/commit/06ad03192d4f33157f20272eea13619955b8e006) updates twelve official plugin pins. The English documentation tree is unchanged. HM-23 should compare the actual plugin revisions, requested permissions and rollback path before adopting an update. Plugin repositories have separate histories. Their full contents were outside this comparison.

### Released changes worth checking first

These guides appeared at new paths between the September comparison and the release. They give a practical route through the larger [December 2 index](2026-12-02-hermes-feature-index.csv). A guide alone cannot establish the date a behavior shipped.

| Released guide | Nerva decision |
| --- | --- |
| [Backup and transfer](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/user-guide/backup-and-transfer.md) | HM-25 should report which data survives export, repeat import and recovery. Keep private grants separate. |
| [Local gateway sessions](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/gateway-local-sessions.md) and [command coverage](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/gateway-command-parity.md) | HM-04 and HM-02 should compare ownership, resume and command availability across desktop and terminal. |
| [Configuration backend](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/config-backend.md) and [remote configuration](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/user-guide/remote-config.md) | HM-06 should show the winning setting, its origin and when changes take effect. Keep remote administration opt-in. |
| [Browser vault integration](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/browser-vault-plugin.md) | HM-18 and HM-22 should test revocation, navigation and browser restart with synthetic credentials. |
| [Plugin API](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/plugins/public-api.md) and [delegated providers](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/developer-guide/delegation-provider-plugin.md) | HM-23 and HM-11 should distinguish read access, tool execution, child model choice and approval ownership. |
| [Office skill](https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/website/docs/user-guide/skills/bundled/productivity/productivity-microsoft-office.md) | HM-10 and HM-19 should compare a real edit, reopen and export. Having matching skill text alone proves little. |

### Development changes and decisions

The [35 selected comparisons](2026-12-08-hermes-changes.csv) include code changes and documentation signals. Eleven merit implementation, thirteen need a comparison first, five can wait and six are held. These are selected material differences, with overlap across H rows. Some document signals may describe previously available behavior. The two entirely new page paths since release cover web client authentication and execution on the client computer. Both remain held. Pin the source before acting and check whether it reached a release.

| ID | Upstream evidence | Decision | Next check |
| --- | --- | --- | --- |
| D01 | [Wake parked cards at a timezone-aware deadline](https://github.com/NousResearch/hermes-agent/commit/c7ec353126ceda278c88c56b501849b965340d84) | Build HM-12 | Nerva parks cards with a reason. Add a due instant, leave undated cards parked and recheck dependencies after restart. |
| D02 | [Freeze goal acceptance files when the goal is agreed](https://github.com/NousResearch/hermes-agent/commit/3b9c55b6f93ef5fe456a081aa8dd2f7e8e1dfa6f) | Build HM-13 | Hash agreed checks before work and compare before and after the probe. Require review on change. A hash alone cannot detect a temporary swap. |
| D03 | [Track delivery incidents separately for each destination](https://github.com/NousResearch/hermes-agent/pull/165730) | Build HM-13 | Keep each failed destination open through unrelated successes. Link retry to the original output without rerunning the job. |
| D04 | [Hold already queued messages when Stop is pressed](https://github.com/NousResearch/hermes-agent/pull/164809) | Verify HM-04 | Distinguish closing a stream from stopping server work. Test edits, a second client, explicit resume and restart before adding another queue. |
| D05 | [Show branches actually touched during a session](https://github.com/NousResearch/hermes-agent/pull/164737) | Build HM-20 | Include nested directory changes, child checkouts, dirty state and related reviews. Link F56 to the exact checkout. |
| D06 | [Explain the first prompt prefix change that broke cache reuse](https://github.com/NousResearch/hermes-agent/pull/164538) | Build HM-08 | Extend usage metrics with a redacted component name. Never record the prompt to diagnose a miss. |
| D07 | [Discover the outbound MCP protocol and fall back for older servers](https://github.com/NousResearch/hermes-agent/commit/60c82ecbb07c46a1bbe355aad0bc2606ff3fd55a) | Build HM-16 | Keep server and client versions separate. Add interoperability fixtures for negotiation before effects, reconnect and refusal. |
| D08 | [Use a single interactive MCP picker for plugin and configured servers](https://github.com/NousResearch/hermes-agent/commit/2efc04f3988ea26a54d17bab621bdf1ea71b9feb) | Build HM-16 | Show provenance, scopes, account, health, price and revocation beside each server. Reuse the catalog and consent panel. |
| D09 | [Allow a remote agent to use the computer running its client](https://github.com/NousResearch/hermes-agent/pull/165743) | Hold  | Browser handback does not grant device-wide execution. Require a separate decision, visible per-device revocation and explicit handling of already running tasks. |
| D10 | [Edit a saved browser credential in place](https://github.com/NousResearch/hermes-agent/commit/3e1de243721d1431cee89f5476899b9ef56e2537) | Verify HM-22 | Test rotation, changed origin, revocation and audit redaction against the local broker. Avoid displaying secrets. |
| D11 | [Remember the desktop status layout and support keyboard reordering](https://github.com/NousResearch/hermes-agent/commit/12e6158d8fc9990e82263083689dafd9830f788a) | Later HM-01 | Use native Ledger controls. Prioritize visible model, task state and approvals over rearrangement. |
| D12 | [Show per-agent offline, error and setup states](https://github.com/NousResearch/hermes-agent/commit/0c0abbf0d5826751f42ec2f82d2c147b1eb83220) | Build HM-01 | Identify the unavailable machine, missing credential or missing engine and link to a safe remedy. |
| D13 | [Report which process owns each session and web surface](https://github.com/NousResearch/hermes-agent/commit/1560071f5e1ace04ac07fb48dcd68164addf1727) | Build HM-05 | Show revision, port, profile and owner in doctor and the UI. Detect an old preview before a user tests the wrong build. |
| D14 | [Expose gateway version, memory and disk health](https://github.com/NousResearch/hermes-agent/commit/dfd4cd3c7c27112e53839f18919b921bab4964b2) | Verify HM-05 | Check current diagnostics on Windows. Add only missing actionable information. |
| D15 | [Recognize packaged Windows execution aliases](https://github.com/NousResearch/hermes-agent/commit/b23d9638317c062760b6304d1a335c727556cc4c) | Later HM-05 | Distinguish installed, source and preview launches. Verify the selected binary after update. |
| D16 | [Negotiate reconnect with fewer round trips and an older-server fallback](https://github.com/NousResearch/hermes-agent/commit/b2afc199f0ff20ef0ce927d42367105c73f12631) | Verify HM-04 | Measure reconnect and verify single session ownership before changing transport. |
| D17 | [Route dashboard and web sessions through the same owner](https://github.com/NousResearch/hermes-agent/commit/99fa22df1f7cfcf8d86e0acd3b662e476f20c07f) | Verify HM-04 | Open the same thread from two clients and test cancellation, resume and stale owner fencing. |
| D18 | [Keep completed child tool calls in a shared room transcript](https://github.com/NousResearch/hermes-agent/commit/196316e1adedff35d4dadd78f0b325ff0286bf88) | Verify HM-11 | Preserve attributable, redacted results and prevent private arguments crossing participants. |
| D19 | [List live child work within the correct profile](https://github.com/NousResearch/hermes-agent/commit/4d7225ce74bc2f94f43fde15cc25980571fe8646) | Build HM-11 | Join active tasks with the delegation tree. Show parent, last activity and a safe stop action. |
| D20 | [Expose opt-in larger context only on routes that support it](https://github.com/NousResearch/hermes-agent/commit/af7f034aad7487bfebd0badace582c56d4342da7) | Verify HM-07 | Use discovered account and endpoint limits, surface uncertainty and test compaction fallback. Do not promise a fixed capacity. |
| D21 | [Resolve the idle context meter offline](https://github.com/NousResearch/hermes-agent/commit/e9a35d70f1febf77d7be60d6a6e4bc26ddd81d8c) | Verify HM-08 | Compare the estimate with actual usage. Label estimates and avoid network calls while viewing an idle conversation. |
| D22 | [Try faster Python and TypeScript diagnostics with fallback](https://github.com/NousResearch/hermes-agent/commit/1a5f5ec6384d56c33ee0851ea33784883d2ed489) | Later HM-20 | Benchmark existing diagnostics first. No additional compiler or runtime dependency is approved here. |
| D23 | [Tie cleanup candidates to session ownership](https://github.com/NousResearch/hermes-agent/commit/cfd03da7f15640d61121feb4c3f0332b149964f5) | Verify HM-20 | Report abandoned checkouts in a dry run. Never remove dirty, shared or owner-held worktrees automatically. |
| D24 | [Return structured connector failure details](https://github.com/NousResearch/hermes-agent/commit/4ca1d3b7596d75d325c14b031b00f17092dfce23) | Build HM-15 | Distinguish expired identity, insufficient scope, denied action and transient error. Keep payloads and secrets out of logs. |
| D25 | [Let an extension resolve a confirmation from a native card](https://github.com/NousResearch/hermes-agent/commit/1bc318fd4b47679cc0c7605e135d8fbbcd5e961f) | Later HM-23 | Bind consent to actor, action digest and expiry. Reject stale or cross-profile replies through the existing kernel. |
| D26 | [Register an authenticated web client beyond local use](https://github.com/NousResearch/hermes-agent/commit/a15c896ac82f34678d33a0aa7d548cd0a3ef97f5) | Hold  | Keep loopback as the default. Review remote identity and allowed origins separately before exposing a listener. |
| D27 | [Reach configured remote machines from a web client](https://github.com/NousResearch/hermes-agent/commit/17f1b6f0029f803b9762cd381880622632e6a2df) | Hold  | Do not import remote hosts or expand connectivity automatically. Require independent account and device grants. |
| D28 | [Transfer a self-hosted agent into a hosted service](https://github.com/NousResearch/hermes-agent/commit/3ef615ff95c0c71ea181e044206682ec79165066) | Hold  | Prefer reversible local transfer. No cloud migration or credential copy belongs in the pilot. |
| D29 | [Keep a gateway running in the background by default](https://github.com/NousResearch/hermes-agent/commit/34141e9f1eff1fe5e1c7c90a8ce9ce2dfc67aa8a) | Hold  | Retain explicit startup and pause choices. Provide health and stop controls without resuming schedules. |
| D30 | [Measure which defaults users changed](https://github.com/NousResearch/hermes-agent/commit/30490e578ea52e29317955d70f6688a7a1b7ab50) | Hold  | Keep diagnostics local and previewable. No usage telemetry is required for migration. |
| D31 | [Compare newly documented Gemini authentication choices](https://github.com/NousResearch/hermes-agent/blob/9dcc0aec470f261d7f37eef53428b0532c01d0e4/website/docs/guides/google-gemini.md) | Verify HM-07 | Test only a requested provider through an approved sign-in. Distinguish subscription entitlement, API billing and local routes. |
| D32 | [Manage several agent identities through one gateway](https://github.com/NousResearch/hermes-agent/blob/9dcc0aec470f261d7f37eef53428b0532c01d0e4/website/docs/user-guide/multi-profile-gateways.md) | Verify HM-06 | Check isolated data, plugin grants and session routing under concurrent profiles. A common selector must never merge identities. |
| D33 | [Review plugin updates when local content differs](https://github.com/NousResearch/hermes-agent/blob/9dcc0aec470f261d7f37eef53428b0532c01d0e4/website/docs/user-guide/features/plugins.md) | Verify HM-10 | Detect local edits, show the diff and retain a rollback copy before updating a skill or extension. |
| D34 | [Keep memory-provider identities separate on agent creation and backfill](https://github.com/NousResearch/hermes-agent/blob/9dcc0aec470f261d7f37eef53428b0532c01d0e4/website/docs/user-guide/features/memory-providers.md) | Verify HM-09 | Use distinct synthetic profiles. Require review before moving old memories or activating an external store. |
| D35 | [Localize extension UI across shell versions](https://github.com/NousResearch/hermes-agent/blob/9dcc0aec470f261d7f37eef53428b0532c01d0e4/website/docs/developer-guide/desktop-plugin-sdk.md) | Later HM-27 | Verify translated strings, accessible labels and fallback text on supported Nerva surfaces only. |

## Work by family

The [backlog](../../BACKLOG.md#daily-use-after-hermes--2026-12-08) has six end-to-end trials and 26 open implementation families. HM-03 stays frozen. HM numbers align with the earlier HX topics. Only the relevant parts of P0 gate the first switch. Resolve the 324 comparison pages by checking the named workflow, linking an existing result or recording why the page adds no requirement. The other pages comprise 87 references, 26 excluded channels, two held remote surfaces and one frozen mobile surface. Check rows and pages can refer to the same behavior.

| Family | Priority | Outcome | Open H | Active D | Compare pages |
| --- | --- | --- | --- | --- | --- |
| HM-03 | Hold | Phone clients | 0 | 0 | 0 |
| HM-04 | P0 | Conversation continuity and Stop | 30 | 3 | 12 |
| HM-06 | P0 | Isolated profiles and settings | 16 | 1 | 8 |
| HM-07 | P0 | Reliable model choice and fallback | 36 | 2 | 18 |
| HM-09 | P0 | Memory that can be inspected and forgotten | 15 | 1 | 4 |
| HM-10 | P0 | Bring trusted skills and improve them safely | 22 | 1 | 135 |
| HM-13 | P0 | Trust scheduled work, delivery and goals | 23 | 2 | 11 |
| HM-16 | P0 | Use existing tools through MCP | 21 | 2 | 10 |
| HM-22 | P0 | Approvals, credentials and network boundaries | 46 | 1 | 10 |
| HM-25 | P0 | Migration, backup and recovery | 11 | 0 | 9 |
| HM-01 | P1 | One daily workspace | 25 | 2 | 5 |
| HM-05 | P1 | Install, upgrade and repair | 18 | 3 | 16 |
| HM-08 | P1 | Long conversations and cost diagnostics | 18 | 2 | 9 |
| HM-11 | P1 | Supervise parallel agents | 10 | 2 | 6 |
| HM-12 | P1 | Kanban that survives interruptions | 13 | 1 | 4 |
| HM-14 | P1 | Dependable Telegram delivery | 29 | 0 | 4 |
| HM-15 | P1 | Accounts and connectors | 6 | 1 | 5 |
| HM-17 | P1 | Research with verifiable sources | 5 | 0 | 5 |
| HM-18 | P1 | Human handback and device control | 3 | 0 | 2 |
| HM-19 | P1 | Files and editable deliverables | 12 | 0 | 3 |
| HM-20 | P1 | Coding across sessions and editors | 17 | 3 | 5 |
| HM-21 | P1 | Voice, images and media continuity | 23 | 0 | 9 |
| HM-27 | P1 | Readable controls, help and accessibility | 3 | 1 | 3 |
| HM-02 | P2 | Terminal and command discovery | 22 | 0 | 9 |
| HM-23 | P2 | Extensions and lifecycle hooks | 18 | 1 | 12 |
| HM-24 | P2 | External clients and protocols | 15 | 0 | 7 |
| HM-26 | P2 | Repeatable comparisons and batch runs | 3 | 0 | 3 |

## Coverage by original area

| Area | Supported | Partial | Verify | Excluded | Total |
| --- | --- | --- | --- | --- | --- |
| agent-core | 12 | 24 | 0 | 0 | 36 |
| agent-interop | 0 | 4 | 0 | 1 | 5 |
| automation | 6 | 26 | 0 | 0 | 32 |
| cli | 21 | 32 | 1 | 2 | 56 |
| config | 10 | 8 | 0 | 0 | 18 |
| desktop | 6 | 46 | 0 | 2 | 54 |
| editor-acp | 0 | 5 | 0 | 1 | 6 |
| env | 6 | 20 | 0 | 2 | 28 |
| extensions | 1 | 6 | 0 | 2 | 9 |
| feature-pages | 7 | 35 | 2 | 4 | 48 |
| gateway | 6 | 25 | 0 | 2 | 33 |
| mcp | 3 | 9 | 1 | 0 | 13 |
| media | 7 | 20 | 0 | 0 | 27 |
| memory | 10 | 17 | 0 | 0 | 27 |
| platforms | 4 | 18 | 0 | 17 | 39 |
| providers | 6 | 17 | 0 | 4 | 27 |
| security | 9 | 24 | 0 | 1 | 34 |
| skills | 14 | 18 | 0 | 1 | 33 |
| tools | 11 | 19 | 0 | 2 | 32 |
| tui | 4 | 19 | 0 | 2 | 25 |
| upstream-delta | 22 | 18 | 1 | 1 | 42 |
| user-journeys | 6 | 23 | 0 | 4 | 33 |
| web | 15 | 22 | 0 | 3 | 40 |
| Total | 186 | 455 | 5 | 51 | 697 |

## Evidence and limits

1. Query individual contracts with `python scripts/hermes_status.py show H304` and the historical totals with `python scripts/hermes_status.py summary`. Compare the cited files at `1dd618db00` with the last historical ledger revision `ac39c92c4`. The CSV counts original evidence paths, paths present now and paths changed or removed since that revision. Some evidence bundles span many features. File existence and change counts only guide inspection.
2. Review by area, carry forward earlier assessments where no contrary evidence surfaced, and revisit changed workflows in source and focused tests. The source column points to a starting file or scope decision. Related tests are selected from existing evidence or newer regressions. 96 rows have no linked test. A linked test may cover only one component. The review did not execute 697 independent end-to-end trials or reread every line of every implementation.
3. The [Linux job](https://github.com/andrei649/jarvis-hub/actions/runs/48044517528/job/147402092505) passed on the pinned Nerva source, including all 23 area suites. The [Windows job](https://github.com/andrei649/jarvis-hub/actions/runs/48044517528/job/147402092054) was still running at the evidence cutoff. Consult its final result before release.
4. Two focused local Windows runs reported 811 cases in total, with 790 passes, 13 skips and eight failures. Six required symbolic-link privileges unavailable to the test process. Two registry checks saw an additional local skill directory. All eight passed on a clean Linux copy with networking disabled. Both registry checks also passed on a clean Windows copy. That separate Windows subset initially passed 119 of 120. The remaining Git initialization fixture passed when rerun with isolated Git settings. The six symbolic-link cases still need a capable Windows environment. These runs overlap and must not be added to repository totals.
5. Compare complete upstream file trees, inspect changed documentation and selected implementation commits, and retain prior page checks where applicable. The page index records Git blob IDs and line differences from release. Its source is a family entry point. The earlier index retains narrower references and notices about vendored skill text. This pass did not review the semantics of every upstream commit, test every provider or benchmark live products side by side.
6. For each resolved row, record build, fixture, expected result, observed result and remaining exclusions. Recheck linked files when a revision moves. Use `python scripts/backlog.py show SW-01` and `python scripts/backlog.py show HM-25` to find the first trial and migration work. Keep live account evidence and personal data outside the repository.

## Local Windows test detail

These are the initial focused runs before the isolated retries described above. Counts include repeated cases across runs. The CSV repeats a file result wherever that file is linked. A blank means there is no corresponding result from these two runs. Never sum that column or treat it as acceptance of a contract. Use an isolated test profile and JARVIS_TESTING=1 when reproducing. Fix the fixture environment before interpreting a failure as a product defect.

| Test file | Passed | Skipped | Failed |
| --- | --- | --- | --- |
| [tests/test_f41_writeback_mcp_and_kanban_adapters.py](../../tests/test_f41_writeback_mcp_and_kanban_adapters.py) | 5 | 0 | 0 |
| [tests/test_f44_kanban_cli_transfer_and_rebrand.py](../../tests/test_f44_kanban_cli_transfer_and_rebrand.py) | 4 | 0 | 0 |
| [tests/test_f48_kanban_cli_workdir_and_doctor.py](../../tests/test_f48_kanban_cli_workdir_and_doctor.py) | 6 | 0 | 0 |
| [tests/test_f52_durable_composer_vision.py](../../tests/test_f52_durable_composer_vision.py) | 3 | 0 | 0 |
| [tests/test_f53_jobs_inbox_continue.py](../../tests/test_f53_jobs_inbox_continue.py) | 2 | 0 | 0 |
| [tests/test_f54_workshop_editable_plans.py](../../tests/test_f54_workshop_editable_plans.py) | 2 | 0 | 0 |
| [tests/test_f55_workshop_diagram_families.py](../../tests/test_f55_workshop_diagram_families.py) | 1 | 0 | 0 |
| [tests/test_f56_code_review_router.py](../../tests/test_f56_code_review_router.py) | 3 | 0 | 0 |
| [tests/test_f57_deep_research_reports.py](../../tests/test_f57_deep_research_reports.py) | 3 | 0 | 0 |
| [tests/test_f58_browser_takeover_and_blind_vault.py](../../tests/test_f58_browser_takeover_and_blind_vault.py) | 3 | 0 | 0 |
| [tests/test_g11_acp.py](../../tests/test_g11_acp.py) | 38 | 0 | 0 |
| [tests/test_g18_worktrees_delegation.py](../../tests/test_g18_worktrees_delegation.py) | 36 | 0 | 1 |
| [tests/test_h011_file_checkpoint_history.py](../../tests/test_h011_file_checkpoint_history.py) | 28 | 2 | 0 |
| [tests/test_h264_env_registry.py](../../tests/test_h264_env_registry.py) | 12 | 0 | 1 |
| [tests/test_h27_capability_verification.py](../../tests/test_h27_capability_verification.py) | 12 | 0 | 2 |
| [tests/test_h310_web_parity.py](../../tests/test_h310_web_parity.py) | 49 | 0 | 0 |
| [tests/test_h487_telegram_consent_integration.py](../../tests/test_h487_telegram_consent_integration.py) | 28 | 0 | 0 |
| [tests/test_h542_acp_sessions.py](../../tests/test_h542_acp_sessions.py) | 17 | 0 | 0 |
| [tests/test_h553_mcp_http_host_requests.py](../../tests/test_h553_mcp_http_host_requests.py) | 10 | 1 | 0 |
| [tests/test_h674_compaction_hold.py](../../tests/test_h674_compaction_hold.py) | 104 | 0 | 0 |
| [tests/test_h689_install_identity.py](../../tests/test_h689_install_identity.py) | 58 | 0 | 0 |
| [tests/test_h697_resume_refusal_contract.py](../../tests/test_h697_resume_refusal_contract.py) | 2 | 0 | 0 |
| [tests/test_hermes_kanban_child_cleanup.py](../../tests/test_hermes_kanban_child_cleanup.py) | 6 | 0 | 0 |
| [tests/test_hermes_kanban_child_store.py](../../tests/test_hermes_kanban_child_store.py) | 11 | 0 | 0 |
| [tests/test_hermes_kanban_dashboard.py](../../tests/test_hermes_kanban_dashboard.py) | 16 | 0 | 0 |
| [tests/test_hermes_kanban_projects.py](../../tests/test_hermes_kanban_projects.py) | 34 | 1 | 4 |
| [tests/test_jarvis_os_local_map.py](../../tests/test_jarvis_os_local_map.py) | 12 | 0 | 0 |
| [tests/test_jarvis_os_local_view.py](../../tests/test_jarvis_os_local_view.py) | 3 | 0 | 0 |
| [tests/test_jarvis_os_workshop_edit.py](../../tests/test_jarvis_os_workshop_edit.py) | 18 | 0 | 0 |
| [tests/test_local_cache_usage.py](../../tests/test_local_cache_usage.py) | 1 | 0 | 0 |
| [tests/test_mcp_consent_and_spend.py](../../tests/test_mcp_consent_and_spend.py) | 2 | 0 | 0 |
| [tests/test_mcp_trust.py](../../tests/test_mcp_trust.py) | 9 | 0 | 0 |
| [tests/test_nerva_import.py](../../tests/test_nerva_import.py) | 41 | 9 | 0 |
| [tests/test_pending_input_web.py](../../tests/test_pending_input_web.py) | 13 | 0 | 0 |
| [tests/test_session_search.py](../../tests/test_session_search.py) | 11 | 0 | 0 |
| [tests/test_session_search_index.py](../../tests/test_session_search_index.py) | 15 | 0 | 0 |
| [tests/test_session_transfer_cli.py](../../tests/test_session_transfer_cli.py) | 8 | 0 | 0 |
| [tests/test_subagent_resume_and_capability_diag.py](../../tests/test_subagent_resume_and_capability_diag.py) | 2 | 0 | 0 |
| [tests/test_subagent_steer.py](../../tests/test_subagent_steer.py) | 26 | 0 | 0 |
| [tests/test_telegram_inbound_media.py](../../tests/test_telegram_inbound_media.py) | 50 | 0 | 0 |
| [tests/test_workshop_chat_memory.py](../../tests/test_workshop_chat_memory.py) | 4 | 0 | 0 |
| [tests/test_workshop_handoff.py](../../tests/test_workshop_handoff.py) | 2 | 0 | 0 |
| [tests/test_workshop_preview.py](../../tests/test_workshop_preview.py) | 32 | 0 | 0 |
| [tests/test_workshop_search.py](../../tests/test_workshop_search.py) | 4 | 0 | 0 |
| [tests/test_workshop_sources.py](../../tests/test_workshop_sources.py) | 5 | 0 | 0 |
| [tests/test_workshop_studio.py](../../tests/test_workshop_studio.py) | 31 | 0 | 0 |
| [tests/test_workshop_tasks.py](../../tests/test_workshop_tasks.py) | 3 | 0 | 0 |
| [tests/test_workspace_workshop_publications.py](../../tests/test_workspace_workshop_publications.py) | 2 | 0 | 0 |
| [tests/test_wp18_profile_update_and_kanban_join.py](../../tests/test_wp18_profile_update_and_kanban_join.py) | 3 | 0 | 0 |
