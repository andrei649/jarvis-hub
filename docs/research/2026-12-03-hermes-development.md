# Hermes development changes after v0.23.6

Checked on December 3, 2026. The [latest stable release](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6) was still v0.23.6. The [development snapshot](https://github.com/NousResearch/hermes-agent/tree/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd) has a commit timestamp of 20:37 UTC. Use the [stable index](2026-12-02-hermes-feature-index.csv) for released documentation and the [32 changed pages](2026-12-03-hermes-development.csv) for follow-up. This December 3 documentation review did not start Hermes. The [earlier tool trial](../benchmarks/2026-12-02-workshop-comparison.md#task-and-checks) used a harness to select file operations.

## What changed

| Baseline compared with the December 3 snapshot | Commits ahead | Added blob paths | Removed | Changed in place | English documentation pages changed |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Stable release](https://github.com/NousResearch/hermes-agent/compare/a6d60eda2aa6d0bf59189a79647ca8e35600a141...7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd) | 1,361 | 950 | 84 | 1,469 | 32 |
| [December 2 development sample](https://github.com/NousResearch/hermes-agent/compare/90f5ed2c426c6eb41f8975d243e4f697033ee760...7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd) | 748 | 260 | 83 | 927 | 23 |

All three trees contain the same 438 English Markdown or MDX paths under `website/docs/`. The December 3 tree contains 29,267 blob paths in total. The comparison uses the complete recursive Git trees, since the file list from the compare endpoint stopped at 300. Every changed documentation version was checked against its Git blob ID. The CSV records all three IDs, both pinned page links and the proposed check. A move counts as removal and addition. A changed page can describe existing behavior, a correction or a removal. Code changes without a documentation edit are outside this page comparison.

Of the 32 pages, 25 suggest a behavior to compare and seven provide reference material. Several describe the same feature. The related Nerva tests are starting points. Neither a matching filename nor a passing neighboring test establishes parity.

## What to try next in Nerva

These are proposed priorities within WP-18. Each row describes an observable result. The release comparison, mobile freeze, excluded channels and Hermes execution hold remain unchanged.

| Order | Development documentation | Evidence in Nerva | Acceptance check |
| --- | --- | --- | --- |
| 1 | [Desktop setup and quota recovery](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/desktop.md) | [Setup progress](../../tests/test_onboarding_wizard.py) and [provider quota handling](../../tests/test_h373_provider_quota.py) have separate checks. | Leave setup before sending a message. Reopen it with the provider intact and no empty conversation saved. Simulate a reset time, cancel one pending request and confirm that a second authorized request runs exactly once. |
| 2 | [Tool selection](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/features/mcp.md) and [per-server trust](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/reference/mcp-config-reference.md) | [Tool filters](../../tests/test_mcp_tool_filters.py) and [trust tests](../../tests/test_mcp_trust.py) cover listing and invocation. | In a disposable server, remove one tool, show a price or an explicit unknown for another, and distinguish one-use consent from a session grant after reopening. |
| 3 | [Suggested connections](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/reference/tools-reference.md) and [client identity](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/features/plugins.md) | [Connector drafts](../../tests/test_writeback_connectors.py) retain the intended destination. | Offer two synthetic accounts, cancel the first choice and act only on the second. Repeat from another client and verify which conversation receives the result. |
| 4 | [Profile copying](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/profiles.md) and [configuration defaults](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/reference/cli-commands.md) | [Profile environment isolation](../../tests/test_h689b_profile_env.py) and [named startup](../../tests/test_start_named_profile.py) cover different parts of this flow. The [selective browser transfer](../benchmarks/2026-12-02-workshop-comparison.md#selective-profile-transfer) now covers the combined flow. | Move selected preferences and an approved procedure between named profiles; verify no inherited conversations, pending decisions or recovery records. Show the effective origin of a setting in each profile. Shared user skills directories remain untested. |
| 5 | [Background update staging](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/getting-started/updating.md) | Nerva has [apply checks](../../tests/test_h624_update_apply.py) and a [progress reader](../../tests/test_h084_update_progress_reader.py). | Simulate an interrupted download, reopen the old build and resume deliberately. Verify that the displayed version agrees with the running version. No live deployment is required for this fixture. |

## What Nerva already demonstrates

1. [Onboarding](../../tests/test_onboarding_wizard.py) records completed steps. [Quota tests](../../tests/test_h373_provider_quota.py) cover suppressing requests across processes until a retry time. The [December 4 trial](../benchmarks/2026-12-02-workshop-comparison.md#reopening-setup-before-the-first-message) retained setup progress and the provider across restart, kept an unused startup record out of history and checked cancellation and a single deliberate retry separately at the HTTP client. The [combined Chrome trial](../benchmarks/2026-12-02-workshop-comparison.md#stopping-a-chat-after-a-provider-limit) repeated setup, displayed a consistent deadline, stopped a pending request and recovered with one deliberate retry at two widths.
2. [Refreshing a server](../../tests/test_h084_reload_mcp.py) reports removed, added and changed tools. [Filtered calls](../../tests/test_mcp_tool_filters.py) are rejected even when named directly. The [tool listing](../../agents/core/routers/mcp.py) gives a description and read-only status. The [December 4 trial](../benchmarks/2026-12-02-workshop-comparison.md#tool-access-after-reopening) removed a tool, blocked its use, displayed an unknown cost and distinguished a configured server from a connection supplied for one conversation. One-use versus session approval remains open.
3. [A governed task](../../tests/test_writeback_h10_30.py) records one simulated call after review. [Concurrent sessions](../../tests/test_concurrent_session_isolation.py) keep separate histories. In the [two-client trial](../benchmarks/2026-12-02-workshop-comparison.md#returning-a-reply-to-the-requesting-client), all eight replies reached only the sender. A later notice without a destination reached both clients. Delayed return routing and account selection on the same connector remain open.
4. The December 3 transfer trial below verified an individual setting through separate processes. The [procedure trial](../benchmarks/2026-12-02-workshop-comparison.md#moving-an-approved-procedure-and-restoring-earlier-steps) separately exercised review in another profile. A later [combined browser trial](../benchmarks/2026-12-02-workshop-comparison.md#selective-profile-transfer) moved selected settings and an approved procedure between named profiles, then checked for inherited conversations, pending decisions and recovery records after restart.
5. [Apply tests](../../tests/test_h624_update_apply.py) simulate rollback when the running version is wrong. [Progress tests](../../tests/test_h084_update_status_composed.py) separate a new attempt from old success. The [fetch operation](../../agents/core/hub_update.py) tracks background actions in memory. The [interruption trial](../benchmarks/2026-12-02-workshop-comparison.md#interrupted-update-and-explicit-retry) verified the old version after restart and a deliberate new fetch. An empty fetch record now shows an unknown time.

### Moving one setting across named profiles

On December 3 the tester used five fresh Windows processes with two disposable named profiles under one installation root. The trial used the [settings store](../../agents/core/settings_db.py) and [configuration explanation](../../agents/core/config_resolve.py) directly.

| Observation | Origin | Destination |
| --- | --- | --- |
| Initial tool iteration limit | 8, default | 8, default |
| Origin saved two preferences | 12, stored. File logging on. | 8, default. File logging off. |
| Preview just the iteration limit | Unchanged | Proposed one change. Still 8, default. |
| Apply the reviewed selection | Unchanged | 12, stored. File logging stayed off. |
| Change the origin and reopen both | 14, stored. File logging on. | 12, stored. File logging off. Replaying the selected document proposed zero changes. |

The tester selected one field from an exported settings document before planning the import. This establishes independent values and their origins. A person still has to select what moves. This December 3 trial did not exercise the web selection control added later.

### Selective transfer in the web Console

The [later Windows Chromium trial](../benchmarks/2026-12-02-workshop-comparison.md#selective-profile-transfer) used synthetic data in two named profiles with separate user homes under one installation root. In **Console → Settings → Move a configuration**, the tester chose stored exportable settings, filtered by key or label, reviewed checked values across searches and downloaded only the selection. The destination preview left its values unchanged until **apply**. At 320, 390 and 1280 px, the browser flow moved the tool iteration setting from 12 to 14 while the excluded logging preference remained different.

The approved procedure moved separately through **Chat → Options → Skills → Import procedure file → Propose new copy**. It stayed pending and unusable until independent review and approval. After both hubs restarted, the target had matching steps under a different procedure ID, no source conversation ID, no unrelated pending proposal or reset record, and a repeat settings preview proposed no changes. The shared user skills directory was not exercised; native mobile remains frozen.

## Other changes worth tracking

The [Unreal companion page](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/skills/optional/creative/creative-unreal-mcp.md) also changed. Track an editor round trip separately from Godot. A connector guide alone cannot demonstrate that an edited scene reopens with the expected object.

The [dashboard guide](https://github.com/NousResearch/hermes-agent/blob/7b9f91ecc9e5b5ddafc9ae4165608ed8b2284afd/website/docs/user-guide/features/web-dashboard.md) describes retiring an earlier MCP catalog installation flow. Recheck the user's ability to discover and add a tool before copying an obsolete screen. Retain Nerva's own approval and publication rules.

## Tests near the changed documentation

The CSV points to 15 distinct Nerva test modules. The December 3 offline Linux JUnit report contains 312 passes and four skips in those modules. These are all cases in the named modules, including cases outside the proposed workflows. They measure local test coverage only. The Linux container lacked a Rust compiler. The Windows Python wrapper also skips those four cases by platform. Compiling and running the same four Rust modules directly on Windows with rustc 1.100.0 passed 31 native tests (14 hub policy, four hotkey, seven notification and six deep link). This separate result leaves the four Linux skips intact.

| Module | Passed | Skipped |
| --- | ---: | ---: |
| [test_g22_desktop_shell](../../tests/test_g22_desktop_shell.py) | 16 | 4 |
| [test_h084_update_progress_reader](../../tests/test_h084_update_progress_reader.py) | 31 | 0 |
| [test_h12_20_auth_rotation](../../tests/test_h12_20_auth_rotation.py) | 18 | 0 |
| [test_h264_env_registry](../../tests/test_h264_env_registry.py) | 13 | 0 |
| [test_h361_provider_hook_runtime](../../tests/test_h361_provider_hook_runtime.py) | 22 | 0 |
| [test_h373_provider_quota](../../tests/test_h373_provider_quota.py) | 78 | 0 |
| [test_h624_update_apply](../../tests/test_h624_update_apply.py) | 38 | 0 |
| [test_h689b_profile_env](../../tests/test_h689b_profile_env.py) | 13 | 0 |
| [test_hermes_kanban_dispatcher](../../tests/test_hermes_kanban_dispatcher.py) | 24 | 0 |
| [test_mcp_tool_filters](../../tests/test_mcp_tool_filters.py) | 13 | 0 |
| [test_mcp_trust](../../tests/test_mcp_trust.py) | 9 | 0 |
| [test_onboarding_wizard](../../tests/test_onboarding_wizard.py) | 4 | 0 |
| [test_provider_request_profiles](../../tests/test_provider_request_profiles.py) | 5 | 0 |
| [test_start_named_profile](../../tests/test_start_named_profile.py) | 7 | 0 |
| [test_writeback_connectors](../../tests/test_writeback_connectors.py) | 21 | 0 |
