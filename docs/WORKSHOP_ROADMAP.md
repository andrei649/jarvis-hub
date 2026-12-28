# Nerva product roadmap · December 2026

## December 9 · Compare daily work with Hermes 1.0

[Verify a plan in Company Room](automations-operations.md#verify-an-approved-goal). H462 checks files and values itself, H463 runs the approved source of an owner's script, and H593 works approved steps again, up to five attempts, while a check fails.

[Review the 697 requirements and later progress](DAILY_USE_P0.md#where-the-697-requirements-stand) before moving a workflow. For repeated failures, [check the saved incident](automations-operations.md#acknowledge-a-scheduled-incident) and repair the job before resuming it. H452 now [checks locally known model and delivery blockers](automations-operations.md#check-a-job-before-it-starts) before spending an attempt. Still test provider changes during execution and recovery with real destinations.

Check the [scheduler and missed runs](automations-operations.md#check-the-scheduler-and-missed-runs) before moving unattended work. H451 now shows the serving process, recent callbacks and what happened to missed slots. Use [retained run history](automations-operations.md#find-an-older-run) to match the run number, including after a job is deleted. Compare the request, run and delivery before retrying. Confirm the intended profile and keep one hub per profile.

Try [one background task](automations-operations.md#run-one-task-in-the-background) in desktop Chat. H072 now covers starting, checking and cancelling a local turn and finding its saved reply while working elsewhere. Broader delegation and notifications across clients remain open.

Try [a recurring instruction in a saved conversation](automations-operations.md#repeat-an-instruction-in-the-same-conversation)
with one local run. The desktop preview adds controls for H461 and H577. H460 has a simulated Telegram direct-message check.
Before moving unattended work, verify delivery on the intended account, check pauses after an interruption and confirm results after reconnecting.

Read the [Olympus comparison](research/2026-12-09-hermes-olympus.md). The release includes the sources behind all 35 earlier comparisons. The next ten checks, D36–D45, cover subsequent development and overlap the existing work. The preview has persistent read marks and [correction recovery after Stop or disconnect](chat-reconnect.md#correct-a-running-local-reply). [Workshop corrections](chat-reconnect.md#return-a-workshop-correction-to-chat) can now reach a local retry or return to the original Chat for review. Two windows competing for the same revision produced one successful claim and one conflict. Next, check recovery after restart, background alerts, verify model destinations, restart jobs and reconnect tools. Keep the 220 daily priorities and the original ratings.

For H074 and H458, [manage a scheduled job from Chat](automations-operations.md#manage-a-reminder-from-chat) without leaving the conversation. The shared templates now work there. [Same-tab retries](automations-operations.md#recover-a-missing-creation-reply) preserve the original schedule after a lost reply. For H319, [review suggestions](automations-operations.md#review-a-suggestion-from-chat) before scheduling. Two windows accepting one proposal created one job. [Reviewed edits and pauses](automations-operations.md#change-or-pause-a-job-from-chat) now use the same panel. A stale decision cannot overwrite changed settings. Next, check a chosen model and delivery destination, recover ordinary creation across tabs and repair interrupted setup.

For H370, [review daily spending](DAILY_USE_P0.md#check-daily-cloud-spending)
and set a limit before moving paid work. Next, reconcile interrupted and
mixed-model turns, compare overlapping requests against the remaining
budget and cover other paid entry points.

## December 8 · Make Nerva the daily assistant

For H210, [recover desktop startup](../desktop/README.md#if-the-desktop-cannot-start)
when the local service is missing. Verify a failed start, an explicit retry and
quit with both app-managed and independent services. Recovery from a crash
after the workspace opens still needs a separate trial.

Follow the [implementation order for all 220 P0 contracts](DAILY_USE_P0.md). Begin with one local conversation, verify its actual model and recover it after interruption. Move individual workflows as they pass the trials below.

For step 01, [start two profiles and open them from the desktop](profile-lifecycle.md#open-another-profile-from-the-desktop). Choose a destination from **Profiles** or select a profile for each CLI command. Check that the intended profile owns the session, skill or job before changing it. Starting hubs from the desktop, removal and checks with separate private accounts remain open under HM-06.

For step 02, [resume a desktop text reply](chat-reconnect.md#resume-the-same-reply) after the first words appear. Check that the rest arrives once. A hub restart or a closed tab still needs separate recovery from history. Keep two-window recovery and Workshop corrections open.

For step 26, [open a second browser window](chat-reconnect.md#open-the-same-chat-in-another-window) and refresh a saved reply while keeping a draft in the first. Verify that a third conversation stays selected on the hub. Moving a live reply between windows and running on another machine remain separate checks.

For step 01, [compare installed local models](DAILY_USE_P0.md#compare-installed-local-models). Filter by provider, inspect the loaded context and check the full model ID before switching. Measure actual memory use and speed separately on the target machine. [Set a local fallback order](DAILY_USE_P0.md#try-another-model-on-the-same-local-server), check which model answered and clear the list. Keep cross-provider recovery and separate auxiliary chains open.

For step 11, [combine up to five skills](chat-skills.md) in Chat and try a repeated selection in the terminal. Check the order and clear it before switching tasks. Then [compare and restore a skill](skill-versions.md) in the desktop Marketplace. Verify which instructions load after restarting. Keep third-party imports and execution permissions separate.

For step 16, [review scheduled text deliveries](automations-operations.md#recover-one-text-delivery) before enabling real schedules. Verify each destination, retry one confirmed refusal and leave ambiguous outcomes for inspection. Check missed runs, time changes and external delivery separately.

For step 08, [save a preference across restarts](memory-write-review.md#keep-a-preference-across-restarts) in a disposable profile. The local model input trial passed for addition, correction and removal. Check each opt-in provider separately. Turn on [memory write approval](memory-write-review.md), reject a suggested fact, approve a second and verify its destination. Then [review memory removal](memory-removal.md). Keep broader forgetting open until separate stores have been checked.

For indexed text in step 08, try [local search after restart](memory-write-review.md#local-search-after-restart) in the desktop preview. Check the active store, approve a test fact, correct it, switch search off and inspect it after reactivation. Verify deletion in a fresh conversation. Keep external stores and backup copies on the checklist.

For step 10, [keep a copy when chat history cannot be saved](chat-reconnect.md#when-a-chat-save-cannot-be-confirmed). Verify storage and completed actions before repeating a request. Startup recovery when the hub cannot serve the interface remains open.

For step 07, [name, open and branch a conversation from Chat](chat-reconnect.md#find-name-or-copy-a-conversation-from-chat). Check that a copy receives the next question and that the original stays intact. Keep the remaining lifecycle commands and cross-client checks open.

For step 07, [browse saved conversations](hermes-preview.md#browse-by-source-and-recorded-calls) in Sessions or the terminal. Check the source, preview an older result and compare it with the original. Text-only transfers omit tool metadata. [Branch at a selected message](hermes-preview.md#branch-a-chat-or-move-it-to-a-project), continue the copy and move the original separately. Sessions already groups adjacent rows by local date. [Track unread replies](hermes-preview.md#track-unread-replies) across two windows. Keep full archive export, background notification behavior and filtering across unloaded pages open.

For the migration rehearsal, [check search on a restored copy](backup-rehearsal.md#repair-chat-search-offline) before moving more history. The desktop preview can rebuild its chat index while the profile is stopped.

Start with **SW-01** in the [active backlog](../BACKLOG.md#daily-use-after-hermes--2026-12-08). The [new audit](research/2026-12-08-hermes-audit.md) maps every original contract and the newer upstream work. The previous finish line covered nine selected outcomes. That decision and the December Workshop results remain valid within their original scope.

**Proposed first use.** Start on Windows with a fresh local profile, one familiar model, one project and synthetic copies. Keep Hermes available. Use Nerva for a low-risk task as soon as the running build and the local route are clear. A browser tab can point at an older server. Check both versions before judging a feature. Adapt the five tasks to actual use and record any substitutions before the trial.

| Order | What the person should be able to do | Evidence to advance |
| --- | --- | --- |
| SW-01 | Tell which app, profile, model and data are active | Identify an intentionally stale frontend. Record the baseline on the installed Hermes version. |
| SW-02 and SW-03 in parallel | Preview what would transfer. Finish a conversation and editable artifact even after a failure | No source writes. Recover the exact draft, attachment, result and held queue. A clean start remains possible. |
| SW-04 after SW-02 | Trust memory, Galaxy, a skill and an external tool | Inspect and remove a fact. Keep vault visualization separate from model context. Prove that denial survives restart. |
| SW-05 after SW-03 and SW-04 | Trust a scheduled task and its deliveries | One execution, visible per-target outcomes, no automatic retry after an ambiguous effect. Keep real schedules untouched. |
| SW-06 | Decide by daily results | Repeat the five chosen tasks over three days. Rehearse rollback and record any work that still needs Hermes. |

**Try SW-01 locally.** [Create two named profiles](profile-lifecycle.md), list them and check the selected data root with `nerva -p NAME profile status`. Explicit selection applies to one invocation. Verify the running hub separately before using online commands.

**Try SW-02 locally.** [Preview a Hermes profile](hermes-preview.md) to see counts, skipped inputs and skill name conflicts. With a disposable database copy and an offline destination, review a visible text conversation, transfer it twice and undo the untouched import. Check the reported omissions. Hidden sessions, model-only rows and marked display events stay out. To bring over all six kinds and take them back, follow [the whole move](hermes-preview.md#whole-move) on a profile you can lose. The same steps on your own copy are [yours to do](OWNER_TASKS.md#step-sw-02).

**Try SW-03 in desktop Chat.** Send two low-risk text requests, type a third draft and use [Stop this reply](design/HUD_V2_REMAINING.md) on just one response. Check the other reply and the draft. If a conversation disappears during a send, open the current chat and restore the refused plain text into an empty composer. Verify the recipient before sending. For short interruptions, try [Reconnect text replies](chat-reconnect.md) under Options. While a reply runs, send two more questions, stop the reply and press **Send this message** under one of them. No option is needed: after a Stop, what was waiting stays under [Messages waiting on the hub](chat-reconnect.md#after-stop-new-messages-wait). Check activity after an incomplete reply. Then restart the hub: the other question must still wait there, unsent.

**Check interrupted work in SW-03.** On an updated desktop, try
[encrypted browser copies](chat-reconnect.md#recover-unsent-text) for unsent
questions and the separate hub option for visible reply fragments and
[tool outcomes](chat-reconnect.md#check-what-an-interrupted-tool-did).
Stop a disposable action and reopen. Check its actual effect against the
display before deciding whether to repeat it. A
[browser trial](../frontend/e2e/sw03-finish-and-resume.spec.ts) takes one piece of
work from a file in the chat to an exported Workshop card, through a Stop and a
killed hub. Still open are recovering the contents of an attachment, actions without
a saved outcome, and [your own run](OWNER_TASKS.md#step-sw-03) with your model and files.

**Suggested comparison tasks.** Resume a long chat after an outage, turn a file into a corrected Workshop export, retrieve and correct a remembered fact while keeping a vault note private, run a trusted procedure against a test tool, and recover a scheduled result after one destination fails. Substitute a real priority such as Telegram or coding when needed. Use synthetic equivalents until real access is explicitly authorized. Keep separate results for simulated and live runs. Record task, build, model, input class, result, minutes, retries, interventions and incident. Avoid copying personal prompts into this repository.

**Switch rule.** Move a workflow only after it succeeds on all three days, requires no more manual recovery than the baseline, has acceptable time and cost for the user, and has a tested return path. Record any time or cost tradeoff explicitly. Any lost edit, incorrect profile, unauthorized disclosure, duplicate side effect or unexplained delivery blocks that workflow. Leave untested dependencies with Hermes. A skipped mandatory scenario keeps the switch open. Declare full replacement only after every daily dependency passes on the intended installation.

**Keep the log.** `nerva trial record` adds one row per task result to a file in the selected profile's folder that only you can read. It keeps numbers, dates and short names, never a prompt or a reply, and the support bundle does not contain it. Backups of the profile do. For a Nerva row the hub says which build, profile and model it runs. Its model is the one configured for the hub, so add `--model` when a task ran on another. For the other product you type all three:

```text
nerva trial record --task T1 --product other --result ok --minutes 12 --retries 0 --interventions 1 --lost-context 0 --wrong-destination 0 --build 1.0 --used-profile main --model some-model --input synthetic-a --cost 0
nerva trial record --task T1 --product nerva --result ok --minutes 9 --retries 0 --interventions 0 --lost-context 0 --wrong-destination 0 --input synthetic-a --cost 0
nerva trial return-path --task T1 --tested yes
nerva trial list
nerva trial report
```

Choose your own five tasks as T1 to T5 and keep what they stand for in your notes. Give the same input the same `--input` name on both products, and let the name say whether it was simulated or live. Add `--interrupted` when the run was interrupted; the report names such runs and counts them like the others. Add `--incident` with `lost-edit`, `wrong-profile`, `disclosure`, `duplicate-effect` or `unexplained-delivery` when one happened. `nerva trial remove ROW` withdraws a wrong row; it stays in the log and the report says how many were withdrawn. For a run of an earlier day add `--day`; the hub still answers with what it runs now, so type what was different then. If the hub is down, type `--build`, `--used-profile` and `--model` for Nerva too. The row then says they were typed.

**Read the report.** `nerva trial report` applies the switch rule to each task and names every clause that does not hold. It makes no decision.

| Verdict | When |
| --- | --- |
| blocked | A Nerva run had an incident, or a result went to a wrong destination. |
| the rule does not hold | A Nerva run failed on any day, or Nerva needed more interventions per run than the other product. |
| open | One of the three days has no Nerva run of the task, there is no run on the other product, or the return path was not tested with success. |
| points you must decide | Nerva took more time, cost, retries or lost context per run, a cost is missing, or the model or input differs. The report marks a different model or input as a mismatch. |
| the rule holds | None of the above. |

The three days are the first three on which you recorded any Nerva run, weekends included. A task without a run on one of them stays open, also when you make it up later. Runs after the third day still count. To begin again, add `--from YYYY-MM-DD`: earlier Nerva runs are left out and counted in the report, and the baseline stays. `--counts FILE` also writes a file with counts only, without dates, builds, profiles, models, input names, minutes or cost, which you can copy into the repository.

**Rollback.** Keep the original installation and data intact. Export new Nerva work before reverting. Reconcile pending effects and confirm the outgoing scheduler has stopped before explicitly enabling the other one. Never run two copies of a live job. Real account use, history sharing and schedule changes each retain their own consent requirements.

<a id="way-back"></a>
**Way back, step by step.** `NEW` is the Nerva profile whose work you move back. `OLD` is the installation that had it before. Both have the same job, and the one in `OLD` is paused. Keep the order. If the old job starts before the new one has stopped, every due time sends two messages.

1. See what there is. `nerva -p NEW sessions history --limit 1000` lists the conversations, and `nerva -p NEW sessions history --limit 1000 --archived` the archived ones. Each list is complete when its last line says `stop_reason=exhausted`. Plain `sessions` shows only the newest 20. `nerva -p NEW jobs list` shows the jobs. In `nerva -p OLD jobs list` the old job must be paused.
2. Export the new work. For each conversation run `nerva -p NEW sessions transcript SESSION_ID --all -o CHAT_FILE`. An existing file is never replaced. A conversation that continues another one starts with at most the newest 100 messages of it. Where the list of step 1 says `continues`, export each ID after that word in the same way: most of them are in no line of their own. For each Workshop board open **Build**, then **Visual Workshop** and **Import or export a board**, press **Preview copy** and **Choose destination and save**. Open each file and find your text and cards in it.
3. Pause each new job: `nerva -p NEW jobs pause JOB_ID --reason "way back"`. In `nerva -p NEW jobs runs JOB_ID` no run may still be pending. If one is, wait for it.
4. Settle the messages. `nerva -p NEW jobs deliveries list` shows what is open. For a row marked `unknown`, look in the destination first, because the message may be there, then close it with `nerva -p NEW jobs deliveries acknowledge DELIVERY_ID --revision REVISION`. That sends nothing. A row marked `unsent` or `held` has not arrived. Close it the same way, or where the row offers `retry`, use that word instead of `acknowledge` to send it once more. Go on when the list is empty.
5. Stop the hub of `NEW` with Ctrl+C in its window, or stop its service. If the runtime coordinator (`jarvis-runtime`) runs on this profile as well, stop its service too, because it can run the jobs without the hub.
6. Check that it is gone: `nerva -p NEW status`. It must find no hub: `No usable local profile endpoint`, or after a crash `no hub at` the old address. Its scheduler line must say `no process owns the scheduler`, with the PID of the last owner and `that process has ended` or `that PID now belongs to another process`. If it says anything else, a process may still run the jobs. Go back to step 5.
7. Only now start the old job: `nerva -p OLD jobs resume JOB_ID`. Nerva does not make up a due time that passed while the old job was paused.
8. Let three due times pass and look in the destination. Each must have one message, from `OLD`. `nerva -p OLD jobs runs JOB_ID` shows one run for each. If a due time has two messages, both jobs are live: pause both and begin again at step 1.

If `OLD` is another product, use its own commands in steps 1, 7 and 8. [A test](../tests/test_sw06_way_back_rehearsal.py) runs these commands on two throwaway profiles with one destination, in this order and with step 7 first.

**After the trial.** Finish relevant P0 gaps first, then P1 workflows by frequency and P2 specialist features on demand. A family can contain work beyond the pilot. Track individual results by H or D identifier and consolidate overlapping checks. Preserve the mobile freeze and other exclusions. WP-03 still needs its live account and creative checks. WP-18 still needs external comparisons. Neither was closed by this audit.

## December 2–7 Workshop baseline

**Effective December 2, 2026 (updated December 7, 2026).** The next release should let a person make a real artifact, see what information the AI used, correct one part and safely reuse the result. Sixteen of the 18 December items have now passed their checks, including integrated hosted Windows and Linux CI (`WP-01`, closed on `main` at `ab59b204` in [run 47499117513](https://github.com/andrei649/jarvis-hub/actions/runs/47499117513) and re-verified across all six `ci.yml` jobs at `f1938db2` in [run 47565233525](https://github.com/andrei649/jarvis-hub/actions/runs/47565233525)). The two remaining open items are the owner’s live account and creative-app walkthroughs (`WP-03`) and the external hosted cross-product trials (`WP-18`, with all Nerva-side capability, OCR, Kanban, CLI, doctor, HTTP/HUD, Windows CI de-flaking, Workshop/Ledger/Workspace polish slices `#1512`–`#1530` / `F39`–`F50`, and the seven comparative parity packages `F51`–`F58` across ChatGPT, Claude, Antigravity, OpenCode/OpenClaw and Hermes `v0.23.6` shipped). The previous finish-line decision still governs its nine acceptance checks and the approved product exclusions.

On December 6, `python scripts/backlog.py counts` found 298 completed checkboxes out of 320 across the repository. `python scripts/backlog.py open` lists the 22 remaining rows, including the two open WP items above, older delivery items and owner decisions. The generated README separately counts 314 rows in the horizon tables. Use the 18 WP items to track this release.

The comparison covers ChatGPT, Claude, Google Antigravity, OpenCode, Nous Hermes Agent and OpenClaw. The field matrix records 40 user workflows across those six products plus Nerva. The Hermes inventory indexes the English documentation in the pinned release. Each row links upstream evidence and records the local evidence available for that feature. Across 438 Hermes pages, 125 have vendored skill text, 159 cite related Nerva code or tests, and 154 remain unverified. All 438 pages now have a review action. We propose comparisons for 329 pages, keep 83 for reference and exclude 26 channel pages under the Telegram-only policy. The six end-to-end cases under WP-18 determine benchmark priority. The index also records scope decisions for 57 pages. All 26 excluded non-Telegram messaging transports lead only to the comparison task. An upstream feature enters engineering through the acceptance tests below.

- [Peer trials by product, client and workflow](research/2026-12-03-peer-trials.csv) · 44 pairs exercised in product clients, 17 through related interfaces, 179 without a mapped local trial
- [Six-product capability matrix and evidence](research/2026-12-02-ai-app-capabilities.md)
- [Hermes release changes and 27 capability families](research/2026-12-02-hermes-capability-refresh.md) · [tag-pinned feature index](research/2026-12-02-hermes-feature-index.csv)
- [Comparative capability parity unfreeze & delivery plan (`F51`–`F58`, 2026-12-07 owner decision)](plans/2026-12-07-comparative-parity-unfreeze-plan.md)
- [Local Workshop acceptance run](benchmarks/2026-12-02-workshop-comparison.md) · [finish-line acceptance](FINISH_LINE_STATUS.md)
- [Canonical backlog](../BACKLOG.md) · [previous release sequence](NERVA_2_ROADMAP.md)

## December 4 local implementation

Five workflows are ready for release qualification. The existing WP closure
criteria below still apply. Browser trials used disposable profiles.

| Start | What to try | Boundary |
| --- | --- | --- |
| Home → Galaxy → Workshop | Select a passage, discuss a saved card in Chat, return the reply and save a reviewed note to Obsidian. | The original note stays intact. |
| Projects → blocked task | Reply to the current question and resume the task. | Dispatch still needs an enabled worker and the applicable approvals. |
| Images → Edit an image | Select and approve a rectangle on one saved PNG. | Requires local ComfyUI. The trial preserved every outside pixel, but the requested color was inaccurate. |
| Workshop → Source passage | Compare a Galaxy passage and explicitly replace it. | Reattach legacy sources once. A private or changed note cannot silently replace a passage. |
| Workshop → Review meeting notes or a document | Paste or load text, review decisions and assignments (for a policy or memo: its obligations, each with its source sentence), then save selected items. | Local rules recognize explicit English and Romanian phrases (including Markdown/timestamped speakers, two-word names, and diacritic-free or cedilla spellings). Add missed items manually. No recording or automatic dispatch. |

<a id="what-can-close-the-three-open-items"></a>

## Workshop checks and the two remaining items

| Item | Next action | Evidence needed |
|---|---|---|
| WP-01 | **Closed 2026-12-05 (`#1511`, `ab59b204`) and re-verified 2026-12-06 (`#1518`, `f1938db2`).** Keep hosted `ci.yml` green on subsequent merges. | Passed all six hosted `ci.yml` jobs (`frontend`, `sandbox-isolation`, `openapi-types`, `hud-v2-build`, `test (ubuntu-latest)`, `test (windows-latest)`) and all 23 Hermes area suites on integrated `main` ([run 47499117513](https://github.com/andrei649/jarvis-hub/actions/runs/47499117513), [run 47565233525](https://github.com/andrei649/jarvis-hub/actions/runs/47565233525)). Publication still needs separate authorization. |
| WP-03 | Resume the existing private conversation only after a decision on sharing its synthetic history. Resume the hands-on editor check when the owner is ready. | A third reply with the selected model and consent outcome, plus an independently read and reopened owner edit. |
| WP-18 | Reuse the existing fixtures and trial register for external hosted peer clients. All Nerva-side capability, HTTP/HUD, CLI, doctor, OCR, Kanban, Workshop and Workspace extensions from the December 2–6 reviews are now integrated (`#1512`–`#1530`, `F39`–`F50`). | Results for the agreed cases in external hosted clients, with the actual client, entitlement, revision, interventions and unresolved gaps. A related SDK or a documentation match cannot verify a client action. |

The benchmark holds the detailed run history. Update the summary here when a result changes the next action or closes a requirement.

<a id="wp-18-closing-list"></a>

### Proposed closing list for WP-18

Written 2026-12-23. This is a proposal until the owner accepts it. The [trial register](research/2026-12-03-peer-trials.csv) leaves 179 of 240 pairs without a trial, and the row does not say which of them are enough. The proposal:

1. One trial each in the ChatGPT, Claude and Google Antigravity apps, with the same two files and the same two prompts. Each trial includes an export and a restore. A failure is a valid result.
2. Figma Make, Miro, Gemini Notebook and every other pair are optional. A later result can still be added to the register.
3. The six Hermes cases stay out, because the [September 1 decision](decisions/2026-09-01-hermes-evaluation-scope-and-anthropic-skill-terms.md) withholds permission to install or run Hermes.

The commands that write the files and the prompts, and the expected answers, are in [the owner step](OWNER_TASKS.md#step-wp-18). Owner: write "accepted" and the date here, or change the list.

## Delivery sequence

Priority follows the order of the four milestones. Row dependencies reference the numeric part of the WP ID. Each row can close independently when its acceptance case passes on the supported product surface. A source comparison or a local candidate can justify a priority; a release claim needs observed behavior on the integrated revision.

### 0. Release qualification

| Backlog | Deliverable and acceptance | Field workflows | Hermes families | Depends on |
|---|---|---|---|---|
| WP-01 | Restore a green integrated Windows build. Reproduce the failing CI groups, apply the Windows fixes on the integrated revision, then run all six reported jobs on the same head. Keep the clean Linux run and exact JUnit counts. | D05, E02 | HX-05, HX-25 | — |
| WP-02 | Qualify the local Workshop release. From an empty profile use an attached CSV to generate, review, correct, diff, restore, export and reopen a board. Check keyboard operation, narrow viewport, failure recovery and preservation of old user boards on the integrated build. | A02, A03, B06, C02, C05, C06, C07, D02, D03, D05 | HX-01, HX-19, HX-27 | 01 |
| WP-03 | Complete the two owner walkthroughs. Record the model and consent outcome on three turns in the same chat. Verify the supported creative operation inside the owner's open application and reopen the saved artifact. Record each pass independently. | B02, C03, D04, F01 | HX-07, HX-19, HX-21, HX-22 | Owner account or open application |

### 1. A usable visual workspace

| Backlog | Deliverable and acceptance | Field workflows | Hermes families | Depends on |
|---|---|---|---|---|
| WP-04 | Trace a generated claim to its source. Select a bounded passage or table range. Produce a card with source identity and precise location. Reopen the citation, replace the source and flag an outdated claim. Show which task, model and inputs produced each revision. | A02, A03, A04, C08, F05 | HX-08, HX-09, HX-17, HX-19 | 02 |
| WP-05 | Review proposed changes before applying them. Preview a change to one selected paragraph, row or diagram node. Accept or reject individual changes. A rejected or stale change leaves content intact. Resolve a comment independently and undo an accepted change. | C05, D02, D03, D04, D05 | HX-01, HX-19, HX-22 | 02 |
| WP-06 | Round-trip real office files through the board. Import and revise a DOCX paragraph, XLSX formula and PPTX slide. Reopen all three native outputs and verify untouched styles, cells, notes and media; flag unsupported parts before saving. | A03, C01, C02, C03, C06 | HX-19 | 04, 05 |
| WP-07 | Run trustworthy spreadsheet and chart calculations. Support typed columns, formulas, missing values, quoted text and numeric errors. Display the input range and units, independently recompute expected output and show how a source correction affects the chart. | C02, C05, C08 | HX-19, HX-26 | 04 |
| WP-08 | Resume a project from its saved materials. Find a project, chat, source or artifact by text, reopen the exact version and access its dependencies. Test rename, moved source, restart, duplicate titles and source detachment. | A01, A02, A06, C07 | HX-01, HX-08, HX-09 | 02 |
| WP-09 | Preview interactive artifacts with explicit permissions. Run a benign generated interaction in an isolated preview, show requested access and errors, and close or reset it. Verify local files, network and secrets follow the preview policy. | C04, C06, D04, F06 | HX-19, HX-20, HX-22 | 05 |

### 2. Agents and external tools

| Backlog | Deliverable and acceptance | Field workflows | Hermes families | Depends on |
|---|---|---|---|---|
| WP-10 | Supervise agents from an artifact or plan. Launch two bounded tasks from a board, show their plans, inputs and live results, cancel one, and reconnect after a hub restart. Explicitly approve any resulting change to a shared artifact. | D01, D06, D07, F05 | HX-04, HX-11, HX-12, HX-13 | 04, 05 |
| WP-11 | Prove a complete coding and review session. Open a disposable repository, navigate symbols, request a targeted edit, inspect the diff, run its tests and restore the original state. Prove isolated parallel work and the CLI/IDE reconnect path with a second session. | D01, D03, D06, E01, E02, E04 | HX-02, HX-20, HX-24 | 01, 10 |
| WP-12 | Complete governed browser and desktop tasks. Perform a local fixture task spanning a browser and an application with visible evidence. Pause for a user handoff, resume and stop. Check that authority stays bounded throughout. | E03, D04, D07 | HX-17, HX-18, HX-22 | 03, 10 |
| WP-13 | Reconnect providers, sessions and recurring work safely. Exercise two isolated profiles, model switching, dropped connections, queued actions and one opt-in schedule. Prove retries do not duplicate results and paused schedules stay paused on restart. | A01, D07, D08, F01, F06 | HX-04, HX-05, HX-06, HX-07, HX-08, HX-13, HX-25 | 01, 03 |
| WP-14 | Connect research, memory, skills and external tools. Answer a source-backed question with a scoped connector and a reviewed skill. Check memory provenance, revocation, extension permissions and offline behavior. Record tool and protocol versions and any user approval. | A04, A05, A06, F02, F06 | HX-09, HX-10, HX-15, HX-16, HX-23, HX-24 | 04, 13 |

### 3. Broader workflows and repeatable comparison

| Backlog | Deliverable and acceptance | Field workflows | Hermes families | Depends on |
|---|---|---|---|---|
| WP-15 | Deliver a reproducible multimodal workflow. From a consented test recording and image, capture speech, verify transcript and image grounding, produce an editable visual and replay the result. Prove device permissions, interruption, correction and deletion. | B01, B02, B03, B04, C01 | HX-14, HX-21 | 04, 13 |
| WP-16 | Make supported clients accessible and recoverable. Run the core task using keyboard and a screen reader in English and Romanian on desktop and a narrow browser viewport. Reconnect after interruption. Keep native mobile changes deferred under the existing freeze. | B05, B06, F04 | HX-02, HX-03, HX-14, HX-27 | 02, 10 |
| WP-17 | Hand off and publish an approved artifact. Export a portable bundle with sources, versions and a manifest. A second isolated user can reopen it. Test named permissions, revocation, approval before publishing, and rollback using a disposable local destination. | C06, C07, E04, E05, E06, F03, F06 | HX-19, HX-22, HX-24, HX-25 | 04, 05, 09 |
| WP-18 | Repeat the cross-product acceptance benchmark. Use identical synthetic tasks and inputs, record product revision, plan, tools, completed steps, errors, time and manual interventions. Reconcile every open comparison row, including newer Hermes pages. Report untested features and entitlement boundaries individually. | C08, D01, E06, F05 | HX-01–HX-27, especially HX-26 | 02, repeat at each release |

## Local acceptance evidence

**December 3, WP-05 and WP-09.** In [the calculator trial](benchmarks/2026-12-02-workshop-comparison.md#building-and-revising-a-calculator), a Romanian request produced a working budget with inputs, totals and a chart. The user can continue on the card, include selected earlier requests, test the proposed calculation and restore a previous version. A portable copy reopened in Romanian. This desktop feature keeps the mobile freeze in place. [Nerva Galaxy](benchmarks/2026-12-02-workshop-comparison.md#nerva-galaxy-from-home) opens the connected Obsidian graph from Home or command search. The [separate 3D Workshop](benchmarks/2026-12-02-workshop-comparison.md#editing-the-separate-3d-workshop) also applied a Romanian material change to the robot in Chrome.

WP-02 and WP-04 through WP-17 have local acceptance evidence. Publication and hosted CI have separate gates. The [acceptance log](benchmarks/2026-12-02-workshop-comparison.md) identifies the test surfaces, outcomes and remaining limits.

| Items | Current evidence |
|---|---|
| WP-01 | **Closed on hosted Windows and Linux CI (`#1511`, `ab59b204`, [run 47499117513](https://github.com/andrei649/jarvis-hub/actions/runs/47499117513)).** Fixed the four post-Workshop Windows CI regressions (`local_map.py`/`vault_fs.py` NTFS MFT link-count cache invalidation without `FILE_READ_DATA`, `workshop_studio.py` monotonic `updated_at`, `test_pending_input_web.py` SSE startup deadline, and `test_h277_nous_runtime_invariants.py` `python -O` import budget) plus `scripts/finish.py` ANSI log parsing; all six hosted `ci.yml` jobs (`frontend`, `sandbox-isolation`, `openapi-types`, `hud-v2-build`, `test (ubuntu-latest)` in `30m23s`, `test (windows-latest)` in `2h28m25s`) and all 23 Hermes area suites passed green on integrated `main`. [Earlier runs](benchmarks/2026-12-02-workshop-comparison.md#evidence-for-the-open-release-checks). |
| WP-02 | Packaged Chrome started with zero boards on the frozen Windows candidate. It generated a card from a selected CSV row using Ollama, reviewed and undid a correction, exported and reopened the board, and exercised keyboard controls at 390 px. A pre-existing four-card board retained its two links and edit history after restart. A separate profile lost its model, kept its original card and CSV, and saved a new card after the model returned. |
| WP-03 | In a visible Godot 4.7.2 editor, a simulated operator added, named, saved and reopened a scene node. Nerva read it before and after the editor restarted. A private profile completed a physical Ollama turn, connected to ChatGPT and discovered eight account-visible models after a hub restart. A subsequent live catalog request confirmed that the selected model was still available. A packaged-browser regression verified the sign-in redirect and reload against a synthetic provider without exchanging a second code. With history disabled, the owner-approved synthetic message received its exact requested reply in 3.52 s. The receipt identified the selected ChatGPT plan model in the original conversation. After reopening the packaged HUD, the two replies visibly identified Ollama and the selected ChatGPT plan model respectively. The history-sharing turn and the owner’s hands-on professional-app walkthrough remain open. |
| WP-04, WP-05 | The Chrome run traced an exact source line to a physical model, reviewed a correction before acceptance and restored it. For tabular data, users can explicitly include the first line with a distant row. The packaged run returned South 44 with individual L1 and L3 citations and excluded L2. Route tests exercise source replacement/detachment, line/row/node selection, individual hunks, stale state and invalid partial combinations. |
| WP-06, WP-07 | Browser and native package checks passed for all three Office formats. Independent arithmetic matched both chart states, including the corrected 118 EUR total. |
| WP-08, WP-09, WP-10 | Search reopened an exact retained turn and saved version. Chrome exercised a real generated counter and reviewed two local tasks. Restarting during a held task preserved the completed draft and marked the unfinished task interrupted. Only an approved draft changed its card. |
| WP-11 | Two real ACP clients, an approved edit, isolated worktrees, an independent test and native checkpoint restore passed locally. The [project verification trial](benchmarks/2026-12-02-workshop-comparison.md#running-the-calculation-tests-in-nerva) also ran tests through Chat and retained both outcomes. The named IDE application itself was outside the run. |
| WP-13 | Disposable profiles isolated credentials and approvals, ran one opt-in schedule and retained the paused state across restart. Two reproduced defects were fixed. A discarded HTTP response followed by a retry and full process restart returned the same completed receipt and exactly one run. Auto and pinned-provider profiles restored different saved models across reboots. Workspace Reports delivered a scheduled result and synchronized read state across two browsers. Two signed-in browsers then opened the same private conversation directly from a completed run. The answer cited that run, and its source drawer linked to the saved report and Markdown export. [Report continuation](benchmarks/2026-12-02-workshop-comparison.md#scheduled-reports-across-clients) [Job dispatch tests](../tests/test_job_dispatch.py) · [Model selection](../tests/test_model_config.py) |
| WP-14 | A local model used the one permitted Godot MCP read and a reviewed procedure to answer a fresh source question. Revocation removed tool access after restart. An opted-in owner memory kept its source turn and revision. Untrusted tool-assisted history could not seed that memory. [Acceptance details](benchmarks/2026-12-02-workshop-comparison.md) |
| WP-12 | A signed Chromium session observed receipt 107. During the hold it refused another proposal while a simulated operator edited the receipt to 118 in a real GTK app. The governed desktop read and a newly approved browser snapshot both returned 118. Stop removed the session and its Chrome profile. The exercise used an isolated display and a read-only test transport. |
| WP-15 | Offline speech recognition transcribed a synthetic recording and on-device vision recognized its two colored shapes. A local model in the Workshop used both observations to create an editable diagram. Its two revisions survived restart, replay and deletion checks. Color is represented by node labels in the generated diagram. |
| WP-16 | Firefox and Orca exercised English and Romanian card creation, editing, export and reopen. At 390 px the new forms focus their title and place the source field before Save. Cancel returns focus to the opener. The complete HUD accessibility spec passed four 31-page walks in installed Chrome. A populated Workshop had zero serious or critical findings in live and demo modes at both widths. Named and blank checklist items saved from their visible labels. A model outage preserved all cards. A loopback responder then generated one new card. |
| WP-17 | The [offline calculator](benchmarks/2026-12-02-workshop-comparison.md#revising-a-monthly-budget-and-opening-it-offline) reopened with its inputs, arithmetic and chart in Chrome at three widths. Two hubs reopened the portable board independently. Four Workspace users then exercised a private draft, named recipient selection, administrator approval, download, approved revision, rollback and revocation in Chrome. A revoked recipient lost access to future downloads. Earlier downloads remain in their possession. |
| WP-18 | **Nerva-side capability gaps closed (`#1512`–`#1516`); external hosted peer trials remain open.** Use the [trial register](research/2026-12-03-peer-trials.csv) to select missing or partial external cases. A client attempt may include a failure. The [screenshot trial](benchmarks/2026-12-02-workshop-comparison.md#asking-a-second-question-about-a-screenshot) found that Nerva retained the answers after restart. OpenCode and OpenClaw also retained the image. Durable local attachment storage would need a retention and deletion decision. On Nerva's side, `#1512` (`e0818f27`), `#1513` (`c916dd86`), `#1514` (`deca00b4`), `#1515` (`4737b22f`), and `#1516` ship `once` vs `session` MCP consent duration, `tool_prices` and per-chat `spend_ceiling_usd`, scoped `connector:account_id` handles and `delayed_return_route`, portable chat `archive_origin` / destination `project_id` resolution / pre-open seed search, separable procedure `prior_hashes` / `source_files` / `runtime_dependencies`, single-claim `lost` sub-agent continuation, inclusive LM Studio/Ollama `cache_hit` reporting, the `/v2/workshop` keyboard `Skip to board` link, deterministic OOXML `ZipInfo` timestamps, named-profile `skills/` and `souls/` isolation (included in profile backups), installation-scoped update `channel` and `.git`-persisted `last_fetch` recovery across profiles, and explicit `owner_joined` provenance on waiting Kanban tasks. Hosted ChatGPT, Claude and Antigravity interfaces still need direct evidence, and Hermes runtime execution stays subject to its hold. [Earlier trials](benchmarks/2026-12-02-workshop-comparison.md#evidence-for-the-open-release-checks). |

### Earlier backlog rows still open

Of the 23 open checkboxes on December 5 (`WP-03`, `WP-18`, and 21 earlier rows), several point to the same owner decision or hardware gate. Use `python scripts/backlog.py show <ID>` for the acceptance evidence on each named row.

**2026-12-23:** The exact owner steps for these rows are in [OWNER_TASKS.md](OWNER_TASKS.md#steps-that-finish-the-older-backlog-rows). DRA-45 is closed, because the evaluation it asked to track now has an owner entry, a protocol and a test. The evaluation itself has not been run and stays open as GAP-4.

| Earlier rows | What remains |
|---|---|
| RB-3, NWS-21, DRA-60 | An owner decision on the repository rename, an owner-issued Workspace pilot tag, and a historical repository-settings decision on the exact revision reviewed. Each has a separate owner action. |
| NWS-10, DRA-62 | The Windows and Linux scan trials now cover two-column reading order and page-specific search. Windows also verified citations after reindexing a retained original. Reindexing a scanned invoice restored three numeric rows on Windows at both tested resolutions. In [five more layouts](benchmarks/2026-12-02-workshop-comparison.md#compact-and-grouped-order-tables), both engines kept all 30 product and amount associations at 300 dpi. At 110 dpi Windows initially matched 16 and Linux matched 22. The [Windows follow-up](benchmarks/2026-12-02-workshop-comparison.md#windows-invoice-verification-at-different-render-sizes) raised the Windows score to 27/30. Both four-product invoices retained all four numeric rows, the printed total and two blank colors. Eight Windows reindex trials passed. Some codes, prices and accents still need checking. A [Romanian field trial](benchmarks/2026-12-02-workshop-comparison.md#romanian-invoice-fields-and-empty-cells) found lost decimal separators, an extra blank product name and detached amounts. Both English recognizers lost all seven accented spellings. In the [follow-up Linux trial](benchmarks/2026-12-02-workshop-comparison.md#recovering-invoice-rows-with-a-final-total), both resolutions recovered four complete rows and two blank cells. Romanian data retained five or six exact accented words out of seven, and `#1515` normalizes legacy Tesseract/WinRT cedilla forms (`Ş/ş/Ţ/ţ`) to standard Romanian comma-below (`Ș/ș/Ț/ț`) whenever Romanian OCR is active without Turkish. Search found the product in each reindexed scan. Verify figures against the original. The [discount and return trial](benchmarks/2026-12-02-workshop-comparison.md#discounts-and-returns-on-two-pages) recovered 32/32 complete rows on Linux. Windows improved from 19/32 to 20/32 on retest. More layouts and native macOS remain open. [Invoice trial](benchmarks/2026-12-02-workshop-comparison.md#romanian-invoice-scans) The hardware benchmark has results for CPU and the 24 GB GPU tier. The 8, 12 and 16 GB tiers need physical cards. [Page citation trial](benchmarks/2026-12-02-workshop-comparison.md#pdf-page-citations-after-reindex) |
| HEQ-1, GAP-0 | The November finish line superseded the old 697-contract implementation target. The remaining live acceptance steps are tracked in WP-03. Measuring first-use activation also requires observations from real users. |
| GAP-4, DRA-45, DRA-58 | The first two rows track the same historical ten-task Hermes evaluation. The third covers its execution adapter. Both depend on the disposition of the independent technical review and the specific execution decision recorded in the ledger. |
| DRA-59 | The [registry](../agents/core/kernel/registry.py) lists the original 18 ordinary task types plus four for communication and skill installation. The [intake checks](../tests/test_action_auth_matrix.py) cover review of those four. External delivery and installation require separate evidence. Scheduled summaries and reviews retained separate approvals and ran once across process restarts in a synthetic enforce-mode trial. Scheduled prompt and promotion proposals now use signed intake in enforce mode. Each decision records a review. Saving a prompt version and activating an agent remain separate actions. The owner retained #918 under a default-off exception. B7 still needs program and operational acceptance. [Scheduled-task trial](benchmarks/2026-12-02-workshop-comparison.md#scheduled-summaries-and-reviews-in-enforce-mode) |
| Kernel defaults | Collect the required four weeks of host use, 72-hour soak and remaining acceptance evidence before proposing the default change. Keep the switches available. |
| Phone support decision | The [three mobile Chrome pointer cases](benchmarks/2026-12-02-workshop-comparison.md#phone-browser-pointer-and-touch-checks) passed three times each. Touch checks also passed at three widths. Decide which clients to support on physical phones. The native mobile project remains frozen. |
| Pull-request browser tests | Decide whether to run the browser suite on pull requests. Type checking alone gives no browser result. |
| Intermittent capability check | Diagnostic reporting hardened in `#1513` (`c916dd86`): `reality_harness.format_reality_failures` and `reality_evidence.explain_verdict` now emit each failing capability's explicit `ref` and `detail` so no unexpected failure is unnamed. The historical uncaptured flake in run `33917767914` remains un-reproduced. Preserve the [separate WebKit finding](benchmarks/2026-12-02-workshop-comparison.md#webkit-chat-routing). |
| Google mail and calendar | Complete the owner account connection and verify each service with explicitly scoped test data. |
| Spotify | Verify playback control on a connected owner device during an agreed trial. |
| Optional local engines | Confirm which speech, browser and search engines the host should use. Exercise each chosen path with the installed engine. |
| Learning loop | With the intended host posture enabled by its owner, verify a local reflection, proposed rewrite and review. |
| Telegram | Verify a real reply in an agreed test chat with explicit permission to send. |
| Media, desktop and node actions | Connect the intended host devices and verify one observable result for each supported action. |

## What the comparison changes

Hermes now warrants a fresh pass across its desktop client, shared gateway, session takeover, team coordination, tool delivery, recovery and evaluations. The August ledger remains a snapshot of its original contracts. File counts, docs-page counts and matches on names do not measure feature equivalence. Before adding a component, run the row's task through Nerva's existing surface and record the smallest remaining gap.

For WP-18, the [Workspace report trial](benchmarks/2026-12-02-workshop-comparison.md#scheduled-reports-across-clients) now covers a schedule created in a private conversation. The owner can return there from a completed result and see the exact edition attached to each new question. Other readers get their own private conversation. In a [live local-model trial](benchmarks/2026-12-02-workshop-comparison.md#a-real-local-model-one-schedule-and-two-clients), the report and follow-up both gave the correct regional totals. The reply cited the selected edition and the CSV. The historical adapter remains on hold after the [Python inventory](research/2026-12-03-hermes-python-inventory.md).

The [December 4 Hermes review](research/2026-12-04-hermes-development.md) adds chat recovery to WP-18. The [local restore trial](benchmarks/2026-12-02-workshop-comparison.md#restoring-an-archived-conversation) preserved pin and archive listing in both backups. The [single-chat comparison](benchmarks/2026-12-02-workshop-comparison.md#moving-one-chat-between-profiles) now covers direct transfer. With `#1513` (`c916dd86`) and `#1516`, Nerva preserves pin, archive placement, and optional `archive_origin` (`manual`, `auto_idle`, `imported`) on a new owner-only copy, resolves optional `project_id` against local Workshop boards (`attached` vs `absent`), indexes unopened restored/continued seeds in `POST /sessions/search` before opening, marks `needs_input` blocked Kanban tasks with a `Decision needed` banner and explicit `owner_joined` provenance when resumed, and exposes an installation-scoped update `channel` plus `.git`-persisted `last_fetch` (`interrupted` / `ok`) across profiles. Hidden reasoning/tool parts stay excluded from portable transcripts by design; comparing those flows against external peer clients remains open. The release index stays at 438 pages.

The [December 3 Hermes development review](research/2026-12-03-hermes-development.md) adds five checks to WP-18 in suggested order. Resume setup and retry once after quota recovery, check tool costs and consent duration, confirm the account and return client for a suggested connection, copy selected profile settings, then recover from an interrupted update. The 32 changed pages describe development work beyond the latest stable release. A [two-profile trial](research/2026-12-03-hermes-development.md#moving-one-setting-across-named-profiles) moved one selected setting, kept an omitted preference unchanged and verified independent values after reopening; `#1516` also isolates named-profile `skills/` and `souls/` under each profile's `data_root` (archived in profile backups) even when `JARVIS_USER_HOME` is shared. The [combined transfer](benchmarks/2026-12-02-workshop-comparison.md#selective-profile-transfer) also passed with separate user homes. Choose settings in Console and review the imported procedure separately in Chat. The destination kept its own history and logging choice after restart. The [setup trial](benchmarks/2026-12-02-workshop-comparison.md#reopening-setup-before-the-first-message) retained the welcome step and local provider across restart. In [Chrome](benchmarks/2026-12-02-workshop-comparison.md#stopping-a-chat-after-a-provider-limit), Chat displayed the retry time, blocked an early attempt and stopped a pending request before a successful manual retry. In the [two-client trial](benchmarks/2026-12-02-workshop-comparison.md#returning-a-reply-to-the-requesting-client), ordinary replies returned to their sender, and `#1512` (`e0818f27`) adds scoped `connector:account_id` multi-account handles plus `delayed_return_route` (`routed` vs `pending_inbox` fallback). The [tool trial](benchmarks/2026-12-02-workshop-comparison.md#tool-access-after-reopening) verified removal, unknown price and connection scope, and `#1512` adds `once` vs `session` MCP consent duration, `tool_prices`, and per-chat `spend_ceiling_usd`. The [interrupted update](benchmarks/2026-12-02-workshop-comparison.md#interrupted-update-and-explicit-retry) retained the running version through restart and explicit retry, and `#1516` persists `.git/nerva-update-fetch.json` so interrupted fetches are visible across profiles and restarts. Hermes execution remains on hold.

The Hermes release comparison has six concrete follow-up cases. Continue an unread scheduled result on a second client, resume two delegated child transcripts exactly once after a crash, inspect cache and cost after a model switch, apply a simulated spending ceiling to two scoped app identities, transfer control of the same workspace to a person and back, and restore a learned procedure with its revision and sources. PRs `#1512`–`#1514` implement Nerva's side of child transcript continuation (`SubAgentManager.resume_lost`), local LM Studio/Ollama `cache_hit` accounting, per-chat MCP spend ceilings and scoped `connector:account_id` identities, and separable procedure `prior_hashes` / `source_files` / `runtime_dependencies`; peer execution remains subject to the hold. [Hermes case list](research/2026-12-02-hermes-capability-refresh.md#suggested-parity-work-in-dependency-order)

WP-18 also includes three visual comparisons. Follow a changed source through a Miro flow, target one rendered control in Figma Make, and trace a Gemini Notebook map node back to a source. All three Nerva fixtures ran in the packaged UI. The hosted peer trials remain open. The [account and seat requirements](benchmarks/2026-12-02-workshop-comparison.md#access-for-the-six-remaining-hosted-or-account-backed-trials) identify which exact trials can run on a free account and where an action consumes limited quota. The [visual workspace cases](research/2026-12-02-ai-app-capabilities.md#visual-workspaces-beyond-the-core-matrix) record what changed and how the previous version was recovered.

The visual product has a distinct acceptance question. Given the same file and correction, can someone find the source, predict which object will change, see the result and recover the original? Track correctness, source visibility, wrong-object edits, successful recovery, elapsed time and interventions. A faster wrong answer fails. Compare the same tasks at comparable access levels, retaining product-specific results in the benchmark.

Native mobile development remains frozen. The supported messaging scope is Telegram, with WhatsApp export ingestion and HUD signals retained. House/Cameras, Worldview/Signal Layer, OSINT and browser PSD export stay outside this roadmap. Vendor-managed cloud scale, billing and proprietary model weights are comparison context. Any new paid activation, deployment or publication still requires its own authority.
