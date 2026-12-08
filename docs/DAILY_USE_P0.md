# Switching daily work to Nerva

December 8, 2026 · Starting point `a7717417c` · [Roadmap](WORKSHOP_ROADMAP.md) · [Active backlog](../BACKLOG.md#daily-use-after-hermes--2026-12-08)

## What to use first

Try one local text conversation with disposable files. Check the version in the desktop footer, confirm the intended profile and model, and save the result. Keep the existing assistant available for recovery, unattended work and private material until those workflows pass their trials.

[Runtime details](design/HUD_V2_REMAINING.md) identify stale tabs and servers. Stop targets a single pending or running text turn. Recovery after a lost connection still needs work.

For a migration rehearsal, [inventory a copy and select two short text chats](hermes-preview.md). Use a separate offline destination. Review omissions, apply, list receipts and repeat. Both destination IDs should stay the same. Undo both before resuming or editing either chat. Verify that neither receipt remains and the source hash is unchanged. Record unsupported data separately. Keep real schedules disabled in the destination.

### Choose a model on the running hub

Run `nerva model` as the hub owner, or `nerva -p NAME model` for a named profile. Check the hub address, profile and scope. The name alone cannot identify the data directory. Add `--json` for a script. Listing can query the configured local model servers. It sends no chat. Missing catalogs are reported separately.

Run `nerva model --pick` to review one numbered choice. Press Enter to cancel. A star marks a selection within its route. Several routes can have a selection.

- Type `select` to switch the local LM Studio or Ollama model.
- Type `accept` for a configured custom endpoint or an installed signed provider only after reviewing the destination, model, data policy and unknown price. This replaces the compatible choice. For a custom network endpoint it also grants activation for that destination. A signed listing describes installed models and does not check credentials.

If confirmation fails, list again before retrying. A successful selection still leaves agent policy and history consent in force. Check the actual route on the next turn. This combined menu is CLI-only. Desktop retains its separate controls and mobile remains frozen.

### Try another model on the same local server

Automatic fallback is off by default. In the profile used by the hub, run `nerva model` to identify a second installed model. Replace `MODEL_ID` and the example origin below with your actual values. Match the hostname exactly, even on loopback. Put `-p NAME` before `config` on every command for a named profile.

```sh
nerva config fallbacks add ollama http://localhost:11434 MODEL_ID
nerva config fallbacks list
nerva config fallbacks remove 1
nerva config fallbacks clear
```

The last two commands remove one entry or disable the list. Use `list --json` for scripts. LM Studio uses the provider name `lm-studio`. Add up to four entries in preference order. The primary stays selected for the next turn. The list applies to eligible text requests and tool conversations in this profile. A second model can consume memory and receives the conversation, including earlier tool arguments and results. Enable this only for models you trust with that material.

Nerva skips the active model, duplicates, disallowed models and entries for a different provider or origin. It checks the current order, policy, context budget and outgoing destination again before sending. Ollama alternatives use the local-only selector. A chat notice identifies each alternative and the reason for trying it. Total usage may be unknown if the failed request returned no counts.

Only a connection failure before the request or HTTP 429, 500, 502, 503 or 504 can advance the list. Authentication failures, ambiguous read timeouts and interrupted successful streams stop it. An outage of the server itself can affect every model.

If the model fails after a tool finishes, Nerva can ask the next model to continue from that result. The replacement stays active for the rest of this reply unless it also fails. The original deadline and tool limits still apply. Attached images and provider-specific replay data cannot transfer. A smaller model may have too little space for the request.

If a replacement repeats a tool name and parsed arguments from this turn, Nerva stops the whole proposed batch before it runs. This also covers duplicates inside the batch. Different arguments or tools can still cause the same effect. Check the original result before repeating any consequential action.

Prepared routes, pinned jobs, explicit reasoning choices, active residency management, remote providers and cross-server failover are outside this path. The ordered list is managed from the CLI. Mobile remains frozen.

### Choose the local model for a side task

Run `nerva config task-models` in the same profile and launch environment as the hub. It lists eight tasks and shows which model each would request. Add `--json` for scripts. When the choice follows the active model, the JSON model is null and the fallback names the default. This offline view cannot check which models are installed or inspect a running process.

Use `nerva config task-models --edit` to choose a task by number and type a local model ID. Enter a dash to clear the saved choice or press Enter to cancel. For the equivalent commands below, replace `MODEL_ID` with an ID served by your local backend. Use the same `-p NAME` before `config` on each command if you use a named profile.

```sh
nerva config set llm.auxiliary_models.review MODEL_ID
nerva config task-models
nerva config unset llm.auxiliary_models.review
```

Check the source after saving. An administrator setting or an environment override can take precedence. Restart the hub after changing its launch environment. A saved task choice applies when the task next selects a model. It leaves the main chat selection and the local execution policy unchanged. Store model IDs only. They appear in configuration and diagnostic output.

## How to use this order

The [December audit](research/2026-12-08-hermes-audit.csv) identifies 220 P0 contracts across nine backlog families. Each ID appears once below at its primary point of use. These numbered steps order the work across families. Keep the HM entries as the scope and the SW trials as the switch decision. The original 219 partial assessments and one verification request remain the baseline.

Start with steps 01 and 02. Transfer and tool compatibility can proceed independently on disposable copies. Apply the relevant access, privacy and approval checks from the first change that touches them. A remote-only option can wait until someone needs that workflow. Keep every P0 requirement visible, including those outside the first local trial.

For each delivery, use its IDs to find the full acceptance criteria in the audit. Record the change, tested case and remaining gap in the corresponding backlog family. A group can take multiple changes. Count an ID as resolved only with evidence for its entire contract. Leave device, account and real-use checks open when only a fixture passed. Preserve the frozen assessment.

Move each workflow after the [three-day comparison](WORKSHOP_ROADMAP.md) succeeds with a tested return path. Never activate two schedulers for the same real job.

## Try a local conversation and recover it

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 01 | Know which profile, model and machine answered | Start with two profiles and two endpoints sharing a model name. Show the effective route, history consent, missing setup and actual usage. Refuse an unavailable private route without sending elsewhere. | H036, H155, H250, H008, H031, H076, H158, H208, H261, H276, H360, H366, H377, H381, H633, H634, H269 |
| 02 | Recover a dropped or stopped chat | Interrupt a stream with two pending messages. Reopen in a second tab after a disconnect and a restart. Recover the right session, partial text and unsent work. Resume only the chosen item once. Surface unknown effects. | H060, H061, H140, H177, H395, H640, H678, H697, H300, H411 |
| 03 | Keep identities, local files and secrets separate | Use two principals, a planted secret, a private project and a denied network destination. Check child processes, redirects, support exports, logs and transcripts. No credentials or private content may escape. | H035, H253, H281, H287, H493, H495, H496, H505, H506, H645 |
| 04 | Recover from provider failures | Force expired sign-in, exhausted quota, timeout and a lost response after a tool call. Show the remedy, cooldown and real cost. Retry only within the selected profile, budget and consent. | H033, H370, H372, H374, H596, H606, H635, H583, H277 |
| 05 | Make approval decisions survive reconnect | Approve one precisely scoped action, deny another and expire a third. Reconnect and verify one effect, the same principal and a visible decision. Keep blanket bypass disabled. Bound repeated denials. | H065, H066, H192, H481, H483, H484, H486, H487, H491, H675, H676 |

## Bring work across without losing originals

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 06 | Move one conversation and undo the move | Choose a chat from an offline Hermes copy, review unsupported data and the target, then interrupt, repeat and restore. Verify unchanged source hashes, project placement, provenance and no duplicate turns. Leave grants and live jobs behind. | H141, H439, H642, H162 |
| 07 | Find and continue old work | Search native and imported chats across pages. Check guest isolation, archive, pin, fork, reset and recovery when the derived search index is corrupt. | H005, H064, H195, H218, H317, H435, H436, H437, H438, H693 |
| 08 | Review, correct and forget memory | Keep visualization private. Propose a fact, decline it, approve a second, correct it and inspect every affected record before forgetting it. Restart and check recall, derived records and compaction checkpoints. | H045, H424, H425, H426, H427, H443, H447, H605, H488 |
| 09 | Move settings without machine secrets | Preview profile and board conflicts, import to a fresh root and verify inherited values, projects, jobs and denial rules after restart. Invalid settings must roll back. | H203, H248, H258, H260, H266, H268, H632, H641, H685 |
| 10 | Recover an interrupted install or update | Simulate a missing dependency and an interrupted upgrade in a disposable install. Preview worktree cleanup, preserve untracked files, show the failed step, recover the intended build and verify startup and queued state. | H053, H082, H084, H089, H160, H210, H624, H695 |

## Trust one skill and one external tool

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 11 | Review and run an existing skill | Inspect source and requested access. Deny an unsafe package, approve a pinned one, invoke it, modify it and require review again. Undo the update and verify exact bytes. | H024, H147, H332, H336, H338, H342, H343, H346, H570 |
| 12 | Connect to an existing MCP server | Use an independent local server. Negotiate a supported protocol, reconnect, inspect tools and handle empty, slow and incompatible peers. Never retry an effect to discover compatibility. | H029, H150, H205, H547, H548, H556, H618 |
| 13 | Revoke a tool and prove it stays revoked | Exercise allow once, deny, expiry, budget exhaustion and revocation at execution. Swap the schema or environment and restart. Compare client receipts with an independent server. | H030, H294, H296, H301, H321, H502, H554, H555, H651 |
| 14 | Protect settings and network access | Test malformed flags, dangerous settings, pinned policy, login, pairing, Host and socket checks, and redacted audit events. Require this before exposing a network listener. | H059, H159, H270, H274, H497, H498, H499, H509, H510, H512 |
| 15 | Manage credentials and remote tool identities | Rotate, expire and revoke references. Verify callbacks, tool discovery and refusal when a secret is absent. Exercise independent requests without leaking credentials or enabling unapproved sampling. | H187, H254, H271, H272, H494, H550, H553 |

## Run a recurring task without duplicate effects

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 16 | Recover delivery per destination | Run one synthetic job, interrupt delivery to one destination, restart and inspect both outcomes. Retry the failed delivery only. Keep an ambiguous delivery open and a paused job paused. | H062, H081, H146, H199, H449, H451, H452, H455, H457, H620, H648 |
| 17 | Control jobs from the conversation | Create, review, pause, edit and cancel from chat. Deduplicate acceptance, handle a missed wake and check Romanian dates across daylight saving time. | H072, H073, H074, H284, H319, H458, H460, H461, H577 |
| 18 | Preserve the agreed goal and its evidence | Freeze acceptance inputs before execution. Change a check mid-run and require review. Park on external work, resume once and distinguish failed evidence from completion. | H462, H463, H464, H593 |
| 19 | Constrain unattended hooks and external triggers | Prove denial without an operator, reject unauthorized hooks even with optional features off and demonstrate off-process firing using a disposable target. | H021, H459, H514 |

## Extend the workflows that passed

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 20 | Make profile setup and model choices easier | Find, edit and remove a setting. Show inherited values and restart needs. Test discovery offline, local capacity limits, role selection and a safe failure for unsupported reasoning. | H144, H207, H244, H264, H359, H364, H369, H379, H382, H414 |
| 21 | Add provider and runtime options | Verify a selected provider with consent, governed streaming, cache accounting and revocation. Test multi-model disagreement, timeout and per-model cost. Keep optional accounts disconnected by default. | H361, H362, H363, H375, H385, H421, H599, H680 |
| 22 | Inspect memory history and switch storage | Edit exact records in the graph and timeline. Export, swap a provider, compare recall, revoke it and propagate deletion. Check native storage still works alone. | H206, H289, H431, H432, H434, H445, H600 |
| 23 | Teach and maintain procedures | Teach one reviewed procedure. Count uses separately from views. Preview consolidation, preserve references, undo retirement and verify attribution after restart. | H347, H348, H349, H353, H403, H417, H604, H619, H647 |
| 24 | Share vetted skills and discover project commands | Check licenses and pinned provenance. Preview privileges, explicitly authorize the receiving project, start and stop a test process, and restore an earlier package. | H023, H335, H337, H345, H352 |
| 25 | Scale tool discovery and explain policy | Install only the selected tools from a reviewed catalog, measure prompt size, roll back failed installs and explain narrow rules and persistent warnings. | H355, H549, H585, H664, H482, H485, H500 |
| 26 | Coordinate multiple clients and gateways | Test ownership, expiry, a stale peer, duplicate delivery, denied remote updates and handback across clients. Keep remote execution disabled without separate authorization. | H063, H085, H175, H176, H180, H245, H246, H563 |
