# Switching daily work to Nerva

December 9, 2026 · Integration preview based on `bb4291713` · [Roadmap](WORKSHOP_ROADMAP.md) · [Active backlog](../BACKLOG.md#daily-use-after-hermes--2026-12-08)

[Summary of the 697 requirements](#where-the-697-requirements-stand) · [Progress by area](#evidence-after-the-review) · [All 697 rows and acceptance criteria](research/2026-12-08-hermes-audit.csv)

## What this preview adds

The base version can stop a single text reply and [transfer selected short chats offline](hermes-preview.md). This experimental branch brings the following changes together for a trial. Check the version in the desktop footer before comparing results with the base.

| Try | What to check |
| --- | --- |
| [Verify an approved goal](automations-operations.md#verify-an-approved-goal) | Compare the approval with the tasks that actually finished. Keep extra written requirements. Check a stop while waiting. |
| [Check a job before it starts](automations-operations.md#check-a-job-before-it-starts) | Review the destination, repair missing configuration and recheck before resuming. Verify that a blocked one-time run remains available. |
| [Review repeated failures](automations-operations.md#acknowledge-a-scheduled-incident) | Match the incident to its job. Acknowledge it, check the saved state and leave the job paused until you fix the cause. |
| [Find an older run](automations-operations.md#find-an-older-run) | Match a run number from recovery to its history. Page back while a new attempt arrives. Check retained records for a deleted job. |
| [Check the scheduler and missed runs](automations-operations.md#check-the-scheduler-and-missed-runs) | Refresh after 15 seconds. Check the process, last callback, missed slot, request and run outcome before retrying. |
| [Run one task in the background](automations-operations.md#run-one-task-in-the-background) | Switch chats, open the saved reply from the notice and keep your draft. Cancel a second task and inspect its history. |
| [Repeat an instruction in the same Chat](automations-operations.md#repeat-an-instruction-in-the-same-conversation) | Try a single local run. Check the saved reply, pause future runs and keep the draft. |
| [Create, change or pause a task from Chat](automations-operations.md#change-or-pause-a-job-from-chat) | Check the message, time zone, executing agent and delivery destination. Dismiss or confirm in Scheduled jobs. |
| [Profiles](profile-lifecycle.md), [credential diagnostics](credential-readiness.md) and [model choice](#model-selection) | Identify the active profile and model. Set [local task models](#choose-the-local-model-for-a-side-task) in Model Setup. Compare the [recorded destination](prompt-attribution.md) with the server you intended. [Choose local alternatives](#try-another-model-on-the-same-local-server) if you want automatic retries. |
| [Interrupted chats](chat-reconnect.md) | [Correct a running local reply](chat-reconnect.md#correct-a-running-local-reply) with **Steer**. Try Stop with two questions waiting. Reopen, inspect any saved fragment and check tool outcomes before repeating an action. Reconnect, holding, encrypted drafts and hub storage have separate controls. |
| [Sessions](hermes-preview.md) | Review a local transfer report, select chats and optionally [file them in a Workshop project](hermes-preview.md#file-conversations-in-a-workshop-project). [Long conversations](hermes-preview.md#continue-a-long-conversation) become numbered parts. [Filter sessions by source and recorded calls](hermes-preview.md#browse-by-source-and-recorded-calls). [Track unread replies](hermes-preview.md#track-unread-replies). [Branch from a selected message or move the original](hermes-preview.md#branch-a-chat-or-move-it-to-a-project). [Page through earlier messages](hermes-preview.md#find-an-older-message) in Chat or Workshop and continue the part you choose. You can also [ask a strictly local model to search](hermes-preview.md#ask-a-local-model-to-search) in an owner desktop turn. If a board disappears, [review and repair the project link](hermes-preview.md#recover-a-missing-workshop-project). Apply, repair and undo run offline. |
| [Backups](backup-rehearsal.md) | Verify the exact archive, download it and restore a copy into an empty directory. If search misses a saved message, [check or rebuild the index offline](backup-rehearsal.md#repair-chat-search-offline). Check a conversation and its Workshop project before moving more work. |
| [Saved facts, approval](memory-write-review.md) and [removal](memory-removal.md) | Use **Memory Write → Keep an editable fact** for a preference that survives restart. Start a new local chat with `/new`. Search memory is temporary by default. [Enable local SQLite search](memory-write-review.md#local-search-after-restart) to keep indexed text across restarts. Review proposed edits and the IDs affected by a tracked removal. |
| [Combine skills](chat-skills.md) | Choose and reorder up to five procedures in Chat. In the terminal, repeat a selection on ordinary text turns and clear it with `/preload clear`. |
| [Skill versions](skill-versions.md) | Compare a local procedure with a published package, select an older revision and review files before replacing your copy. |
| [Scheduled jobs in Chat](automations-operations.md#manage-a-reminder-from-chat) | Keep a draft open while you set up a reminder, change its time or cancel it. [Recover a lost reply](automations-operations.md#recover-a-missing-creation-reply) from the same tab. |
| [Scheduled text](automations-operations.md#recover-one-text-delivery) | In Jobs, open Deliveries. Inspect an interrupted result. Retry only a known unsent destination. Acknowledge an uncertain result only after checking the destination. |
| [External tools](mcp-negotiation.md) | Update HTTP approval clients to supply the reviewed `definition_digest`. Review again if a definition changes. |
| [Dashboard](design/HUD_V2_REMAINING.md#automatic-dashboard-weather) | Automatic weather lookup starts off. Enabling it can disclose your IP address to the weather service. |

### Checks on the combined preview

For H452, the [browser trial](../frontend/e2e/routing-consent.spec.ts) produced three failed deliveries to an unconfigured destination. The job paused with one incident. The browser discarded the acknowledgement reply after the server saved it. A fresh read confirmed closure. Only an explicit resume reopened the incident, with all three attempts still recorded and no extra attempt. [Lifecycle checks](../tests/test_h452_incident_lifecycle.py) cover duplicate acknowledgement and the next closure time. A second browser trial found an unavailable destination before requesting a run. The job paused with its single attempt intact and no local or cloud call. After a delivery edit and explicit resume, the local test model answered and the single attempt was spent. [Configuration checks](../tests/test_job_preflight.py) cover partial delivery, quiet hours and an edit during the check. The repair trial used the desktop controls to recheck the pause, edit delivery, resume and run. In a separate three-process trial, a job pinned to unavailable Ollama made no model call. The pause and incident survived restart. Removing the pin and explicitly resuming allowed the simulated local model to answer. A third start retained both outcomes without replay. Prompt-dependent routes and real provider availability still need separate confirmation.

For H451, the [history trial](../frontend/e2e/routing-consent.spec.ts) opened five attempts, added a seventh while browsing, found the remaining older record without duplication and refreshed to the newest. A separate disposable hub retained 135 attempts after deleting the job. The narrow browser and both CLI views each reached all 135 IDs in order, once per traversal. [API checks](../tests/test_h015_job_operations_api.py) cover owner access, identical timestamps and later inserts. Records outside retention remain unavailable.

For H451, the [desktop trial](../frontend/e2e/routing-consent.spec.ts) saw a second actual callback and retained the process ID across reload. A separate local trial started the full hub twice with one disposable profile. A recent reminder produced one completed request and a successful run. An expired reminder produced a skipped run. Both records survived the forced restart, the displayed PID matched the new process and neither slot ran twice. The narrow browser showed both outcomes. [Recovery tests](../tests/test_jobs_recovery.py) cover concurrent migration, merged requests and missing history. Check external delivery separately. A pulse cannot rule out another process using the same profile. Broader autonomous attempt history remains open.

For H072, two [browser trials](../frontend/e2e/routing-consent.spec.ts) used a real hub with a simulated local model. A result used earlier context and opened in a separate window without changing the original draft or recipient. At phone width, cancellation during a delayed reply left that reply out of saved history. A recurring reply also surfaced in the same panel. This covers one task per saved desktop Chat. A separate four-process storage trial recovered queued work, interrupted a claim by exiting the process and confirmed that reopening did not dispatch it again. A stale dismissal left the newer review intact. Broader delegation, wake-up and cross-channel behavior remain open.

For H461 and H577, two [browser trials](../frontend/e2e/routing-consent.spec.ts)
used the real hub and a simulated local model. The scheduled reply required
a fact from the original chat. The draft survived, cloud call counts stayed
unchanged and the instruction stopped at the limit. The command trial exercised
both command names. [Reopening local storage](../tests/test_session_heartbeat_restart.py)
restored the correct conversation and left another alone. A fork inherited
no instruction. [Telegram checks](../tests/test_session_heartbeat_telegram.py)
used a simulated adapter. H460 still needs confirmation on the intended
destination. Review interrupted work before resuming.

In a separate three-process check, the first process scheduled a turn, the
second read its due time and cleared it, and the third found no pending work.
The selected Linux suite passed 1,193 tests. On Windows, 701 passed with one
platform-specific file-lock check skipped. Separate Windows checks passed
153 command and session tests and 75 documentation and status tests.
The desktop build, both type checks and all 5,509 frontend tests passed.
The 38,533 backend total is a collection count. Full CI runs separately.

The [retry trial](automations-operations.md#recover-a-missing-creation-reply)
discarded a committed creation reply. Reloading and submitting the same
details in that tab returned the original job. Deleting it before retry
required a separate decision to create another. For H146 and H620,
[restart checks](automations-operations.md#recover-after-downtime) interrupted
both queue and history writes, reopened the database and recovered each
slot once. Bucharest tests distinguish both occurrences of 03:30 and
reject a one-time reminder in the skipped hour. In a separate Windows
trial, one process exited during the queue write and a second exited
just after recovery. A third opened the same database and found exactly
one queued request. The trial stopped before delivery.

The scheduling and integration checks passed 1,089 tests on Linux.
The one skipped NTFS check passed on Windows, where the focused runs
passed 468 tests in total. The production build, both TypeScript checks,
all 5,496 frontend tests and three isolated desktop browser trials passed.
The deletion trial also exercised a browser without a secure digest.
These results add evidence to existing rows. The count stays at 52.

For H319, H074 and H458, a simulated local model proposed two reminders
through the real Chat tool. Neither ran on proposal. After reload the owner
dismissed one, cancelled a confirmation, then accepted the other from two
windows. One job remained with external delivery off and zero attempts.
The [edit and pause trial](automations-operations.md#what-the-scheduling-trial-covered)
then changed that reminder, rejected an outdated pause and accepted a fresh
one. H319 now has evidence for all three bounded actions with simulated
delivery. Try the intended model and destination before switching.

For H074 and H458, the [Chat reminder trial](automations-operations.md#manage-a-reminder-from-chat)
used a disposable profile. The scheduled job stayed deleted after reload.
The composer kept the unsent draft when the dialog closed. Both TypeScript
checks, the production build and all 5,486 frontend tests passed.

For H370, [check daily cloud spending](#check-daily-cloud-spending). In an
isolated browser trial a simulated provider reported 18 input and 10 output
tokens. The ledger preserved both counts. Setting the limit to the recorded
amount in Settings stopped the next cloud request. The local agent still
answered. Comparing a bill sent no entered amount and reloading cleared it.
A separate two-process trial retained all 24 writes to one profile.
The same 643 focused tests passed on Windows and Linux. Both TypeScript
checks, the production build and all 5,482 frontend tests passed.
No live provider or invoice was used.

For H395, try [returning a Workshop correction](chat-reconnect.md#return-a-workshop-correction-to-chat).
The isolated browser checks below used synthetic tasks and loopback model
responders. The selected Linux suite passed 311 tests. On Windows, 310 passed
before the final deadline change and all ten task tests passed afterwards.
Both TypeScript checks and the production build passed. Two unrelated
interface tests failed on the first run. All 5,474 passed on the full rerun.
The 38,433 backend count comes from collection. A full backend run is separate.

For H155, open **Profiles** in the top bar of the desktop browser. Choose a running profile and a destination. The footer shows the selected name when runtime details load. An isolated Windows browser trial opened a named Chat from the default profile and returned through the picker. The target tab had separate browser storage, no opener and no referring URL.

The picker fit at 390 pixels. Both profiles opened Sessions, Skills and Jobs. On the named hub, the Jobs and imported Skills pages finished loading their empty lists. The trial ran in safe mode. It did not arm a job or install a skill. Marking a synthetic session unread in the named profile left it unavailable from the default hub. After exchanging ports and restarting, fresh links followed the intended profile. The two-hub trial explicitly mapped its local hostnames to loopback. A separate Chrome check without resolver overrides reached a local profile hostname and got HTTP 400 for its old Chat address after the accepted profile changed.

The final focused Linux run passed 796 tests with one Rust check skipped. Windows passed 394 picker and integration checks with one directory-link skip, 60 route and manual checks, 14 picker and contract checks, 185 lifecycle checks with two platform skips, and 343 regressions covering earlier CI failures. These groups overlap. Two older shutdown checks now tolerate indentation changes. A live lifespan test verifies that the clean shutdown mark precedes profile endpoint cleanup. Both TypeScript checks, the production build and all 5,465 frontend tests passed. No personal account, vault or real scheduled work was moved.

For [named profiles](profile-lifecycle.md), two Windows hubs started in safe mode,
imported synthetic chats with the same title and restarted with their ports
exchanged. Each CLI selection found its own history and retained its settings.
In a separate trial, two simulated local servers advertised the same model name.
Each received only its own question. Both deliberate wrong destinations were
refused. These trials left personal credentials, vaults and scheduled work alone.
The [desktop picker](profile-lifecycle.md#open-another-profile-from-the-desktop) now opens a separate tab for a running profile. Safe profile removal remains open.

On Windows the first wider run had 815 passes, 35 skips and 38 failures.
After correcting the command inventory, using the shared environment aliases
and allowing the test fixtures to load their own settings, 36 of those failures
passed in focused reruns. Two existing identity fixtures could not create
symbolic links on this machine (Windows error 1314). No system permissions
changed. The final Windows CLI selection passed 274 tests with one skip.
The wider Linux rerun passed 899 tests, including the two identity cases,
and skipped 19. These were focused suites.

For [desktop startup](../desktop/README.md#if-the-desktop-cannot-start), an
isolated Windows build used a different app identity, loopback port and shorter
wait. The test drove hidden native WebViews against disposable services. It
closed during startup, switched the failure page to Romanian and retried.
Both HUD windows loaded. Quitting left an independent service running.
A second trial recovered from an early exit, kept the first log and stopped
the app-managed service on quit. WebView2 logged a window-class cleanup warning
on exit. Both trials exited successfully. These checks cover native startup
with a simulated workspace. A packaged install and a crash during work still
need separate trials.

Windows passed 57 Rust tests and 213 related Python checks with 12 platform
skips. Linux passed 21 tests of the service owner and its policy in isolation,
including the process adoption trial. During development that trial checked
the port before the old child had finished exiting. It now waits for the
specific child and still checks the port. Four further repetitions passed.

For [chat save failures](chat-reconnect.md#when-a-chat-save-cannot-be-confirmed), the browser trial refused snapshot writes for a single disposable conversation. At 390 pixels the warning and copy control were visible. The question and reply remained available across focus and a later successful exchange. The saved snapshot then held all four messages in order. The model received exactly the two requested turns. A separate failure of both the journal and snapshot left the answer in memory without a durable receipt. Other checks covered interrupted drafts, a refused rewind, manual copying and account changes.

If a refused save ends a stream with a generic error, the desktop keeps the words already shown and warns that the reply may be incomplete. A regression covers that case. Copy the text before leaving the tab. Recovery still depends on receiving the final warning.

All 5,459 frontend tests, both TypeScript checks and 27 browser scenarios passed with synthetic data. The Windows storage run passed 551 tests, skipped one and could not create symbolic links in two fixtures (error 1314). Both ran on Linux. A separate Windows run passed 83 checks after the session view began using the shared service error response and the API manual included that route. The combined Linux selection passed 589 tests. These runs cover selected backend behavior. They do not exercise startup recovery, native mobile or a real account.

For [Chat commands](chat-reconnect.md#find-name-or-copy-a-conversation-from-chat), a 390-pixel browser named a saved conversation, started another and reopened the first by title. A second rename selected the first conversation even while the other remained the hub default. The browser copied through the first message, opened the copy, reloaded and sent a follow-up. Only the copy received it. The model counters stayed unchanged during naming, opening and copying. Separate checks cover ambiguous titles, a late reply after dismissal, stale identity and emergency resume with unexpected arguments.

The command change passed 316 focused backend tests on each of Windows and Linux. After the native selector SQL was written as a single literal, 74 related Windows checks passed again. All 5,456 frontend tests, both TypeScript checks and 26 browser scenarios passed. The browser used disposable conversations and simulated models.

For [separate chat windows](chat-reconnect.md#open-the-same-chat-in-another-window), a browser opened a saved conversation, sent a follow-up in the second window and started a different chat in a third. At 390 pixels, refreshing the first window showed the follow-up once and kept the draft. The third chat remained the default. Refresh and reload sent no question or resume request.

Windows and Linux each passed 247 focused backend tests. All 5,453 frontend tests, both TypeScript checks, 25 routing and consent scenarios and a separate refused-message browser check passed. These trials used disposable conversations and simulated models. Native mobile and live transfer of an unfinished reply remain outside this change.

For [Steer during a local retry](chat-reconnect.md#correct-a-running-local-reply), a controlled server held the first request until the desktop accepted a correction. After HTTP 503, the next model received the original question followed by one copy of the correction. The local title request omitted it. Separate tests exercised streaming, ordinary text, a smaller input limit and a tool loop with earlier effects.

For H395, try **Steer** again and press **Stop** before the next request. Open **Correction** and inspect the conversation. If the change is still needed, choose **Move to composer**, edit and send. A matching receipt clears a consumed copy, including when the stream ends before the separate queue confirmation arrives. The desktop preserves a newer draft. Optional encrypted recovery labels corrections separately. For a board task, [save a correction or return it to Chat](chat-reconnect.md#return-a-workshop-correction-to-chat). The text on the board is shared. In a separate local trial, the first model request failed with HTTP 503. Its replacement included the new instruction once and the result identified the revision. A browser trial stopped a planned task, returned a saved instruction, moved it into the original composer without sending and reopened the readable board copy. Two windows then claimed a new revision together. One request succeeded and one conflicted. Even after dropping the successful response, both windows showed the saved text for manual recovery. Repeat across a real app restart before relying on unattended recovery.

The recovery change passed 693 focused backend checks on Linux and 691 on Windows with two POSIX skips. All 5,443 frontend tests passed. A desktop trial interrupted a real local HTTP stream, read the resumed receipt, then saved and unlocked an unconfirmed correction after reload without another send. The models and conversations in this trial were synthetic.

The retry change passed 451 focused tests on Linux and 449 on Windows, where two POSIX permission checks were skipped. All 23 desktop routing scenarios passed with synthetic conversations and local responders. No live provider or personal history was needed.

For [read marks](hermes-preview.md#track-unread-replies), two browser windows shared an imported conversation. After a new local reply, the first window's older review was refused. Refresh showed the new answer. Marking it read removed the row from the unread filter. The other window marked it unread again. A separate two-process check reopened the same synthetic profile, retained the mark and rejected a preview from before restart. A short rolling history checked that dropping the oldest question preserves the same reply's mark.

Linux passed 995 focused backend tests. Windows passed 992, skipped a POSIX pipe check and could not create symbolic links for two fixtures (error 1314). The backup case failed during setup. The import case failed in the first run and was deselected in the wider Windows run. Both ran on Linux. All 5,431 frontend tests, both TypeScript checks and all 22 browser scenarios passed. The full backend suite, system alerts, native mobile and real personal histories were outside these trials.

For [branching and project moves](hermes-preview.md#branch-a-chat-or-move-it-to-a-project), a 390-pixel browser copied two of three imported messages, lost the confirmation, changed the project list and reloaded. Retrying recovered the same copy. The trial moved and detached the original, then continued the copy with a simulated local model. The original kept all three messages. A Windows terminal separately checked review, copy, replay after a project change, move and detach.

Regressions cover a cold memory reload after removal of the source record, hidden turns, redaction, stale review, import isolation and rollback of a split conversation move. Windows and Linux each passed 899 focused backend tests. All 5,423 frontend tests, both TypeScript checks and all 21 browser scenarios passed. The full backend suite, native mobile, real providers and personal histories remain untested in this change.

For [session browsing](hermes-preview.md#browse-by-source-and-recorded-calls), the desktop trial at 390 pixels found 24 synthetic imports across pages. It isolated two repeated calls, previewed the matching transcript and switched to conversations with no recorded calls. No resume request was sent. A Windows terminal connected to a separate disposable hub, selected two different imported recaps across pages and exited. A regression checks that the prompt appears before input. Other checks cover archived provenance after restart, a replaced session ID, inconsistent receipts and unavailable counts.

The browsing change passed 766 focused tests on each of Windows and Linux, all 5,414 frontend tests, both TypeScript checks and 20 browser scenarios. The older-hub compatibility case uses a simulated response. The full backend suite, native mobile and real personal histories were outside the trial.

For [ordered local alternatives](#try-another-model-on-the-same-local-server), a desktop trial saved two models, rejected an edit from an older view and sent a synthetic question. The primary returned 503, the first alternative returned 429 and the second answered. The recorded model order matched the requests received by the simulated server. A separate 401 stopped at the primary. After clearing the list, another 503 also stopped there.

During this change, 323 focused Windows tests and 5,408 frontend tests passed. After refining the catalog filter, 52 affected Windows tests and 16 panel tests passed. Linux passed 324 focused tests. Both TypeScript checks passed. After isolating the simulated responder from earlier chat instructions, all 19 desktop scenarios and 23 fake-server tests passed. The full backend suite and live model performance remain unchecked.

For [local model choice](#compare-installed-local-models), two simulated providers shared a model name in a 27-choice catalog. Their loaded windows were 8,192 and 4,096 tokens. The terminal selected the last entry. In a separate trial, the desktop selected the same provider and model, and a fresh terminal confirmed both. The Romanian view retained the selection after reload at 390 pixels. The inventory tests cover failed refresh, duplicate identities, mismatched revisions, unavailable fields and zero GPU memory.

During development, 382 focused Windows tests passed. After the native context fallback and terminal wording changes, 63 affected Windows tests passed. Linux passed 383 focused tests. The desktop passed 5,400 frontend tests and 18 browser scenarios. After translating the remaining picker controls, both TypeScript checks, 29 affected tests and the narrow desktop trial passed again. Live hardware performance, external prices and the full backend run remain unverified.

For [ordered chat skills](chat-skills.md), the desktop trial selected three procedures, reordered them and removed one. The local responder received the remaining two once each in the chosen order. The Romanian controls were checked at 390 pixels. Three separate terminal calls to a disposable hub selected two procedures, one and then none. Only the requested bodies reached the chat model. Both HTTP paths also repeated five selections over four turns, preserved the original question and stopped repeating them on clear. A regression covers the default desktop recipient when classification suggests another agent.

The frontend passed 5,396 tests, both TypeScript checks and 17 browser scenarios. On Windows, 654 focused tests passed and 22 were skipped. The wider Linux selection passed 739 tests and skipped 10 shell checks because zsh was unavailable. The full backend run, live providers, native mobile and migration of a real profile remain open.

For [skill versions](skill-versions.md), four separate processes published three packages under the same label, restored the first and then returned to the third. Fresh owner turns contained the selected instructions. With signature enforcement enabled, changing the verification key refused installation and preserved the local copy. The desktop trial also changed a file after comparison, saw the conflict, reviewed again and verified the restored text in the live loader. It passed at a width of 390 pixels in English and Romanian.

All 5,390 frontend tests, both TypeScript checks and 16 browser scenarios passed. The focused Linux run passed 861 tests with one configuration-specific skip. A broader Windows run during development passed 851, skipped two and stopped in seven fixtures that needed symbolic-link privileges. The Linux run covered those cases. A separate Windows run passed all ten version and comparison tests, including a real NTFS directory junction. These trials used disposable profiles. The full backend suite, personal skill migration and native mobile remain unverified.

For [scheduled text delivery](automations-operations.md#recover-one-text-delivery), a forced interruption during the second of three simulated sends left only the third eligible for retry. A separate narrow desktop trial in English and Romanian cancelled a retry, then confirmed it, reloaded and checked both destinations. The job did not run again. These trials used disposable profiles and sent no external messages.

All 5,386 frontend tests and 15 browser scenarios passed. The focused Linux backend run passed 710 tests with one Windows-only skip. The broader Windows run passed 568 tests, skipped nine and failed one symbolic-link setup that required additional privileges. The link test passed on Linux. Nine Windows checks passed after the final test adjustments. The full backend suite, live delivery and native mobile remain unverified.

For [persistent local search](memory-write-review.md#local-search-after-restart), seven separate hub starts with synthetic data covered approval, recall in the local model input, correction, switching off and back on, deletion and recovery from an encrypted backup. All 5,379 frontend tests, both TypeScript checks, 15 browser scenarios and a separate SQLite edit and removal trial at 390 pixels passed. The broad backend runs found a missing permission test on both platforms. After adding it, focused reruns passed 86 checks on Linux and 72 on Windows. Windows lacked permission for two symbolic link checks (one failed and one skipped in the broad run). Both passed on Linux. Full backend execution, live providers, native mobile and migration of a real profile remain open.

For [saved facts and verified search writes](memory-write-review.md), 731 focused backend tests passed on each of Windows and Linux. The full frontend run passed 5,370 tests. Both TypeScript checks and 15 desktop browser scenarios passed during development. After clarifying cloud behavior, the rebuilt client passed 38 affected tests and both memory scenarios at 390 pixels with fresh reloads. Separate process trials checked what local and simulated cloud responders actually received. The full backend suite, external services and native mobile remain unverified.

For [direct memory review](memory-write-review.md), 721 focused backend tests passed on Windows and Linux. After the final tool description changes, 202 affected tests also passed again on Windows. The desktop passed 5,368 frontend tests, both TypeScript checks and 14 browser scenarios. A second approval trial passed at 390 pixels with a fresh reload. A loopback responder received zero embedding requests for a rejected fact and one for the approved fact. Model batch tests covered correction, removal, stale sources, restart and undo. These trials used disposable profiles. Full backend execution, native mobile and live external providers remain unverified.

For [reviewed memory removal](memory-removal.md), 557 focused backend tests passed on each of Windows and Linux. The full frontend run passed 5,364 tests during development. After the final accessibility and navigation edits, the 15 panel tests, both TypeScript checks and all 13 browser scenarios passed. The removal trial also passed at 390 pixels with a fresh reload. It used synthetic records and targeted the approved task in the test hub. Store tests reopened both files and checked that unrelated records survived. Full backend execution, native mobile and erasure across separate sources remain open.

For [offline search recovery](backup-rehearsal.md#repair-chat-search-offline), 76 focused Windows tests and 187 focused Linux tests passed, including the final archive filename checks on their respective platforms. Windows now recognizes the same database under different filename casing. Earlier broader runs passed 905 Linux tests and 884 Windows tests. Windows skipped 11 and failed nine because this account could not create symbolic links. Those nine passed on Linux. No live profile was restored. The repair command runs locally from the repository. Desktop and mobile clients are unchanged in this step.

For model search, all 12 desktop browser scenarios, the browser test typecheck, 223 focused Windows tests and 417 focused Linux tests passed. During development, broader runs passed 910 tests on Linux and 908 on Windows. One additional Windows test lacked permission to create a symbolic link. That case passed on Linux. Full backend execution remains open. The browser trial used synthetic chats and local responders. An early trial exposed an automatic web lookup for a history question. The fixture blocked the connection. Explicit `session_search` requests and recognized history phrases now skip automatic plugin lookups. Other wording, model choices and explicit tool calls still matter. The native mobile client is unchanged.

For [paged chat search](hermes-preview.md#find-an-older-message), the same 608 focused backend tests passed on Windows and Linux. All 5,357 frontend tests, both TypeScript checks and 11 browser scenarios passed. The browser suite now restores the shared test profile's language after the Romanian settings trial. A separate Romanian Workshop trial browsed six pages at 390 pixels after reload. These checks used disposable profiles. Full backend execution, native mobile and live migration remain open.

On the backup preview (`9e2d25d96`), all 5,350 frontend tests, both TypeScript checks and 18 browser cases passed. Focused backend runs passed 316 tests on Linux. On Windows, 296 passed, 11 were skipped and nine failed because this account lacked permission to create symbolic links. Those nine passed on Linux. Full backend execution remains open.

On the preceding preview (`d6de13f62`), focused [missing-board recovery](hermes-preview.md#recover-a-missing-workshop-project) runs passed on Windows (497) and Linux (517). Both TypeScript checks and all 5,343 frontend tests passed during development. After the final wording change, the 37 review tests, typecheck and built desktop browser test passed again. The recovery and older-chat trials used disposable profiles. Mobile remains unchanged. Full backend execution and a live transfer remain open.

On the project placement preview (`76e355bce`), all 5,331 frontend tests and both TypeScript checks passed. Focused backend tests passed on Windows (470) and Linux (490, including the additional foreign import suite). The built desktop passed the review test. A separate browser trial checked two same-name projects, older pages, archive filtering and profile isolation. The source copy and boards stayed unchanged. Tests used disposable data. Full backend execution, native mobile support for this workflow and live migration remain outstanding.

On the earlier preview (`12c3e63a0`), all 5,311 frontend tests and both TypeScript checks passed. The desktop import test checked part counts, selection and clearing the report on reload. The [205-message trial](hermes-preview.md#continue-a-long-conversation) also checked recovery, search, a local reply and undo. The final focused search and transfer run passed 102 tests on each of Windows and Linux.

During development, a broader backend run passed 695 tests on Linux with one skip. Windows passed 683 with twelve skips and one failure because the account could not create a symbolic link. That test passed on Linux. The full backend suite and a live migration remain unverified.

On the previous preview (`35ba01669`), ten browser scenarios passed against the built desktop client with local responders. In a separate two-profile trial on one port, a tab from the previous profile could not overwrite a model choice. The original choice survived switching back. These trials used synthetic data.

The focused backend run for task routing and related behavior passed the same 758 tests on Windows and Linux. That run used local responders.

The earlier combined build (`5acc37891`) recovered a Romanian draft after restarting both the browser and the hub. A clean Linux profile served the client and shut down on interrupt. Its focused Linux backend run passed 2,188 tests and skipped nine. On Windows, 328 passed, one was skipped and two could not create symbolic links with the available privileges. Both link tests passed on Linux. A separate Windows junction check preserved the original activation record.

### Open a separate preview on Windows

Use this checkout with the project's Python environment active. Choose a free port. These PowerShell commands create a fresh temporary profile and print its location. Keep a separate copy of anything you want to retain.

```powershell
$trial = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$preview = (New-Item -ItemType Directory -Path (Join-Path $trial 'hub-profiles/preview') -Force -ErrorAction Stop).FullName
Set-Content -LiteralPath (Join-Path $preview '.env') -Encoding ascii -Value 'JARVIS_PORT=18290','NERVA_WORKSPACE_SCHEDULER=0' -ErrorAction Stop
python scripts/start_profile.py $preview --check
if ($LASTEXITCODE -eq 0) { python scripts/start_profile.py $preview --safe-mode }
```

Wait for the server to confirm the port, then open [desktop Chat](http://127.0.0.1:18290/v2/) in a separate browser profile. Follow local setup as needed. Stop with Ctrl+C. To reopen the same trial, reuse the printed profile directory with the final launch command.

Safe mode skips owner customizations. Built-in maintenance, machine policy and discovery of local model servers can still apply. Use disposable inputs. Keep real accounts, vaults and recurring work in their original installation during this trial.

## What to use first

Try one local text conversation with disposable files. Check the version in the desktop footer, confirm the intended profile and model, and save the result. Keep the existing assistant available for recovery, unattended work and private material until those workflows pass their trials.

[Runtime details](design/HUD_V2_REMAINING.md) identify stale tabs and servers. Stop targets a single pending or running text turn. For [short disconnects](chat-reconnect.md), enable reconnect and hold follow-ups in desktop Chat. Try releasing one question after Stop. To read a saved fragment on reopening, enable [Save interrupted text to this hub](chat-reconnect.md#read-an-interrupted-answer-after-reopening) separately. Keep a copy of unsent drafts before closing the tab.

For a migration rehearsal, [inventory a copy and select one short and one long chat](hermes-preview.md). Use a separate offline destination. Review omissions and part counts, apply, list receipts and repeat. All destination IDs should stay the same. Undo every part before resuming or editing any chat. Verify that no selected receipt remains and the source hash is unchanged. Record unsupported data separately. Keep real schedules disabled in the destination.

## Where the 697 requirements stand

The [December 8 review](research/2026-12-08-hermes-audit.md) found evidence for 186 requirements and set aside 51 outside the current product scope. The other 460 break down as follows. A partial requirement can already support useful work. Several requirements can share a fix.

| Priority at review | Partly supported | Needs a decisive trial | Total |
| --- | ---: | ---: | ---: |
| P0, ordered below | 219 | 1 | 220 |
| P1 | 178 | 4 | 182 |
| P2 | 58 | 0 | 58 |

Of the 646 requirements in scope, 186 had supporting evidence, 455 had a specific gap and five needed a decisive trial. The 220 daily priorities are part of those 460 open requirements. One requirement can cover multiple clients or recovery paths. Adding the later progress count to 186 would overstate coverage. [Newer Hermes changes](research/2026-12-09-hermes-olympus.md) are tracked separately so the original comparison stays reproducible.

### When to move each kind of work

The 646 in-scope requirements include the 186 supported at review. Start with the workflows you use. Each P0 ID appears once in the five groups below. The middle columns compare the original group size with the number of requirements that have new evidence in this preview. A trial may cover only one part of a requirement.

| Steps | P0 requirements | With new evidence | What to establish before switching |
| --- | ---: | ---: | --- |
| [01–05](#try-a-local-conversation-and-recover-it) | 57 | 33 | Know which model receives a conversation and recover it after an interruption. |
| [06–10](#bring-work-across-without-losing-originals) | 40 | 24 | Move selected work, check omissions and undo the move with originals intact. |
| [11–15](#trust-one-skill-and-one-external-tool) | 42 | 20 | Run a trusted procedure and an external tool within the permissions you chose. |
| [16–19](#run-a-recurring-task-without-duplicate-effects) | 27 | 20 | Recover a scheduled job and confirm delivery without repeating an action. |
| [20–26](#extend-the-workflows-that-passed) | 54 | 12 | Extend proven workflows across more models, memory stores, skills and clients. |

### Evidence after the review

For H462 and H463, [scheduled grading tests](../tests/test_h464d_company_run_grading.py) exercise a completed task before budget exhaustion, unsupported criteria, changed approval and reopened storage. The queue is real and the worker transitions are simulated. A desktop browser at two widths submitted approval cards with both a written requirement and the opt-in task check. For H593, [stop tests](../tests/test_schedule_runtime.py) cover ordinary, waiting, parked and spent runs. These results cover parts of each requirement.

As of December 23 the preview has specific progress notes for **109 of the 220 P0 requirements**. A note can cover a single workflow. Keep the original counts above until each complete requirement has been reassessed.

Each requirement is now being taken up against its whole acceptance sentence. The [closure record](research/2026-12-23-hermes-closure.md) lists the closed ones with the test that shows it, the ones that keep an open part and the ones that wait for the owner. Where the record and a note below disagree, the record is newer.

The table groups each requirement by its original backlog family. A zero means this preview has no new result listed for that family. Existing capabilities still count in the audit.

| Backlog family | P0 at review | With new evidence | IDs and trials |
| --- | ---: | ---: | --- |
| HM-22 · Approvals and network access | 46 | 27 | [H488](memory-write-review.md), [H555](mcp-catalog-change.md), [H059, H253, H270, H274, H287, H411, H481, H483, H486, H495, H496, H497, H498, H499, H500, H505, H506, H509, H510, H512, H514, H563, H570, H675, H676](#added-on-december-19-and-23) |
| HM-07 · Model selection | 36 | 13 | [H370](#check-daily-cloud-spending), [H031, H261](#model-selection), [H381](prompt-attribution.md), [H369, H377, H634](#compare-installed-local-models), [H374, H606, H635](#try-another-model-on-the-same-local-server), [H277, H364, H596](#added-on-december-19-and-23) |
| HM-04 · Chat continuity | 30 | 14 | [H210](chat-reconnect.md#when-a-chat-save-cannot-be-confirmed), [H064](chat-reconnect.md#find-name-or-copy-a-conversation-from-chat), [H180](chat-reconnect.md#open-the-same-chat-in-another-window), [H140](chat-reconnect.md#resume-the-same-reply), [H195](hermes-preview.md#branch-a-chat-or-move-it-to-a-project), [H060, H395, H678, H697](chat-reconnect.md), [H141, H436, H437, H439](hermes-preview.md), [H081](#added-on-december-19-and-23) |
| HM-13 · Scheduled work | 23 | 18 | [H462, H463, H593](automations-operations.md#verify-an-approved-goal), [H452](automations-operations.md#check-a-job-before-it-starts), [H451](automations-operations.md#check-the-scheduler-and-missed-runs), [H072](automations-operations.md#run-one-task-in-the-background), [H460, H461, H577](automations-operations.md#repeat-an-instruction-in-the-same-conversation), [H319](automations-operations.md#review-a-suggestion-from-chat), [H074, H458](automations-operations.md#manage-a-reminder-from-chat), [H146, H199, H449, H455, H620](automations-operations.md#recover-one-text-delivery), [H457](#added-on-december-19-and-23) |
| HM-10 · Skills | 22 | 9 | [H024, H147, H346, H352, H647](skill-versions.md), [H338](chat-skills.md), [H342, H349, H403](#added-on-december-19-and-23) |
| HM-16 · External tools | 21 | 7 | [H300](chat-reconnect.md#check-what-an-interrupted-tool-did), [H554](mcp-independent-consent.md), [H030, H294, H301, H585, H664](#added-on-december-19-and-23) |
| HM-06 · Profiles | 16 | 8 | [H036, H250](profile-lifecycle.md), [H155](profile-lifecycle.md#open-another-profile-from-the-desktop), [H269](credential-readiness.md), [H248, H258, H264, H266](#added-on-december-19-and-23) |
| HM-09 · Memory | 15 | 7 | [H045](memory-write-review.md#local-search-after-restart), [H424, H605](memory-write-review.md), [H425](memory-removal.md), [H426, H427, H443](#added-on-december-19-and-23) |
| HM-25 · Migration and recovery | 11 | 6 | [H005](hermes-preview.md#browse-by-source-and-recorded-calls), [H162, H693](backup-rehearsal.md), [H642](hermes-preview.md), [H053, H084](#added-on-december-19-and-23) |
| **Total** | **220** | **109** | |

#### Added on December 19 and 23

Each row links to its check. Most of these checks fail without the change. H364 and H664 add checks only, because the behavior was already there. A row records one advance. It does not close the requirement.

**HM-22 · Approvals and network access**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H059](../tests/test_h059_inbound_policy_matrix.py) | In a group, an unpaired sender is held without a pairing record. Only a direct message asks to be paired. | Telegram gives a held sender no reply, and held messages use the owner's reply budget. |
| [H253](../tests/test_h253_credential_rotation.py) | Set credentials read as a mask in the admin settings views. Sending the mask back keeps the stored value. | Backups without a key, the partly shown values in `/api/admin/env`, and `nerva config set` given the mask. |
| [H270](../tests/test_h270_env_writer_allowlist.py) | Writers of hub environment values accept only declared names. MCP installs follow the same write policy. | Some names that affect execution, typed as secrets in a deep-link install. |
| [H274](../tests/test_h274_posture_flags.py) | Each safety switch is listed with its default and safe position. A typo that would leave the wider setting stops the start. | Settings that are not on/off switches, and runtime settings. |
| [H287](../tests/test_h287_desktop_caller_identity.py) | Each step of an approved desktop run acts for the agent that asked. A mismatched identity is refused before the screen is read. | Real desktop hosts. A sub-agent's terminal request is still refused at intake. |
| [H411](../tests/test_h411_wire_recovery.py) | A tool call sent twice in one response under one ID runs once. Each call in a turn has its own ID. | Repeats across responses and repair of malformed arguments. |
| [H481](../tests/test_h481_wrapper_prefix_floor.py) | Options such as `sudo -u root` no longer hide a catastrophic command from the terminal floor. | `rm` inside a command substitution, wrappers the floor does not know, and risk levels on approval cards. |
| [H483](../tests/test_h483_policy_preview.py) | `nerva kernel explain terminal.exec --command` previews the terminal floor's own refusal without running anything. | A local or SSH target can still refuse after approval. |
| [H486](../tests/test_h486_denial_counting.py) | A chat tool card that is rejected, or expires, counts once toward the stop on repeated denials. | A rejected image, video or speech card counts since December 24, but no test of this row shows it. Chat cards have no deadline unless you set one with `/approvals expire`. |
| [H495](../tests/test_h495_secret_canary.py) | The audit log and the signed intent log mask credentials before a row is sealed. | Queued task payloads, the data export, saved conversations and older rows. |
| [H496](../tests/test_h496_identity_credentials.py) | An owner credential shared with one guest is refused to every other guest. | A guest cannot hold a credential of its own. |
| [H497](../tests/test_pairing_code_lockout.py) | Five wrong pairing codes close code checks for one hour, also across a restart. | Code generation, code expiry and a cap on pending requests. |
| [H498](../tests/test_h498_managed_pin_beats_env_override.py) | An administrator's pin also holds where a reader takes an environment variable first. | Log file settings and fields in `agents.yaml`. |
| [H499](../tests/test_h499_env_write_denylist.py) | Every settings surface that stores environment values refuses one shared list of dangerous names. | The list is not complete. |
| [H500](../tests/test_h500_compromised_releases.py) | A known-compromised installed release is reported at every start until acknowledged. | New advisories arrive with a Nerva release. MCP and system packages are not checked. |
| [H505](../tests/test_h505_file_tool_confinement.py) | File tools refuse the hub's credential folders under a broad root. Write roots hold in every turn. | Other hub files under a root that covers the data folder. |
| [H506](../tests/test_h506_every_instruction_loader.py) | Nerva's own instruction loaders all keep the same hostile text from the model. | Files that external coding tools read themselves. |
| [H509](../tests/test_h509_network_signin_transport.py) | A browser relayed by a local port forward must use HTTPS to sign in. Its failed sign-ins count across the hub. | Some local proxies still look like this machine. |
| [H510](../tests/test_h510_rebound_host_probes_and_upgrades.py) | A rebound host name reads only a bare health answer and opens no socket. | A trial with a real browser and a real DNS rebind. |
| [H512](../tests/test_auth_audit_dedup.py) | Every failed sign-in is recorded. Identical repeated admissions are recorded once a minute. | Login start, session refresh and native app events. |
| [H514](../tests/test_h514_hook_action_contract.py) | A hook runs only under the action contract the owner approved, with the Action Kernel on or off. | With the kernel off, the hook's own row is the only audit record. |
| [H563](../tests/test_h563_a2a_hardening.py) | An untrusted A2A peer cannot block the inbox, probe peer IDs or send an unbounded body. | A separate listener for A2A. |
| [H570](../tests/test_h570_capability_consent.py) | An owner can grant only some of an extension's declared capabilities. What was left off cannot be reached. | A live Docker trial. |
| [H675](../tests/test_h675_review_parent_bound.py) | A background review gets only the tools that every agent answering its turn was offered. | `/refine`, and an owner setting for the review. |
| [H676](../tests/test_h676_unattended_approvals.py) | Requests from scheduled jobs, scripts and URL monitors are queued or refused. None is approved by policy alone. | Webhook, API and room requests, which use the ordinary inbound rules. |

**HM-07 · Model selection**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H277](../tests/test_h277_role_failures.py) | Auxiliary model roles and the approval judge were checked through empty answers and provider failure. | The main chat role, vision and video. |
| [H364](../tests/test_h364_effort_wire_sweep.py) | No request carries a reasoning level its model does not accept. | Choosing a model or level for a single chat message. |
| [H596](../tests/test_h596_credential_failure_classes.py) | A key refused for billing moves to the next key and rests for an hour. | Rest times are lost on a restart. Sign-in tokens do not rotate. |

**HM-04 · Chat continuity**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H081](../tests/test_h081_governed_reply_key.py) | An approved channel reply is tied to its task, so a retry does not send it twice. | Ordinary replies and job texts. Unsent replies are not resent after a restart. |

**HM-13 · Scheduled work**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H457](../tests/test_h457_source_taint_authorization.py) | A job turn that reads another job's output is treated as untrusted when it asks for an action. | The job's own earlier output and the owner's notes. |

**HM-10 · Skills**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H342](../tests/test_h342_skill_credential_files.py) | A skill's declared credential files are checked in its folder before it runs. | Passing approved values to isolated skill scripts. |
| [H349](../tests/test_h349_view_counts_as_use.py) | Reading a whole skill counts as a view and a use. | A sync decision that uses the counts. |
| [H403](../tests/test_background_review_lifecycle.py) | Background review summaries wait through a restart until they are shown. | Showing one without another chat turn. |

**HM-16 · External tools**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H030](../tests/test_h030_channel_tool_view.py) | `nerva inspect --channel` shows a channel's tools, why others are withheld and what needs setup. | Setup feedback for image, video, speech and MCP providers. |
| [H294](../tests/test_tool_rpc_h294_registration.py) | A tool name already in use is refused unless the registrar asks to replace it. | Built-in tools declare no availability checks. |
| [H301](../tests/test_h301_channel_toolsets.py) | Each channel can have its own tool list. Toolsets can include others, and cycles are refused. | A live Telegram trial. Direct tool actions ignore the list. |
| [H585](../tests/test_h585_tool_search_scale.py) | Ten plain requests find their tool among hundreds, and the prompt stays within its budget. | Some requests that hinge on a small word now miss their tool. Real models are untested. |
| [H664](../tests/test_h664_tool_offer_budget.py) | Each tool offer is measured against a 32K local model budget without dropping built-in tools. | With the task board on, the offer is too large for a 32K local model. |

**HM-06 · Profiles**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H248](../tests/test_h248_config_explain.py) | A setting changed and removed while the hub runs reads the same everywhere in the hub. The view names its source. | A separate `nerva` process after an invalid pin. |
| [H258](../tests/test_h258_settings_ladder.py) | Saved MCP servers get the loader's own spelling, unusable entries are set aside and a failed run rolls back. | Old SSE definitions are set aside, not converted. |
| [H264](../tests/test_h264_env_registry.py) | Each listed environment variable has its own description. | Defaults and types for many variables. |
| [H266](../tests/test_h266_layered_precedence.py) | A variable resolves in one order: managed pin, process environment, `.env` files, then keys stored by the hub. | A view that says when a restart is needed. |

**HM-09 · Memory**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H426](../tests/test_h426_memory_shutdown_drain.py) | Stopping the hub writes queued memory within a time limit and counts what was dropped. | Saving the transcript still runs during the turn. |
| [H427](../tests/test_h427_checkpoint_readback.py) | A checkpoint required before compression counts only after its copy was read back. | Extracting facts before compression, which needs an owner decision. |
| [H443](../tests/test_h443_reflection_review.py) | Nightly lessons from a conversation not known to be clean wait for approval. | Names and relations from such a conversation are dropped. |

**HM-25 · Migration and recovery**

| Requirement | What now holds | Still open |
| --- | --- | --- |
| [H053](../tests/test_h053_worktree_prune.py) | `/worktree prune` previews the untracked files it would archive and never deletes them. | Cleaning up merged branches and squash merges. |
| [H084](../tests/test_h084_rollback_stop_gate.py) | While the emergency stop or a kill switch for every agent or for your own actions is on, the hub does not update, roll back, restart itself, or reload skills or MCP servers. The refusal names the stop. The automatic rollback after a failed update waits until the stop is lifted. | Nothing in the repository. The restart from Telegram has not been tried on a real service install. |

For a first switch, try text chat and a copy of one project. Keep the original history and scheduled work available in the existing assistant until recovery and duplicate prevention pass with your own workflows.

**Step 06.** The [H162 recovery rehearsal](backup-rehearsal.md) passed for a full encrypted backup with two browser authentication modes and offline restore. Live replacement and native mobile remain unverified.

**Step 07.** H195 now includes independent text copies through a selected turn and reviewed Workshop moves. Adjacent local date headings and owner rename already exist. [Read state](hermes-preview.md#track-unread-replies) persists across restart and requires explicit review. Check background alerts separately. Filtering beyond loaded rows and full archive export remain open.

**Step 07.** H005 now supports [interactive inspection and source and call filters](hermes-preview.md#browse-by-source-and-recorded-calls). The December browsing check covers saved history only. Keep full archival export, deletion review and historical completeness separate.

H436 passed its [desktop paging trial](hermes-preview.md#find-an-older-message) with native and imported text. A separate restart trial returned 103 distinct matches across six pages. An empty profile could not reuse the previous cursor, and a guest could not fetch the next page. H437 now shares the same transcript checks with [paged local model search](hermes-preview.md#ask-a-local-model-to-search). In desktop Chat, a scripted loopback responder found an unopened imported message on page two without a session ID. The answer appeared on screen and stayed out of saved chat history. The question was retained. Guests could not use the tool. A real model's choice to follow a cursor and coverage across clients remain open. H693 passed the [offline desktop search recovery trial](backup-rehearsal.md#repair-chat-search-offline). A verified encrypted restore returned all 104 matches after index damage. Other derived stores remain outside this trial.

**Steps 06 and 07.** H141, H439 and H642 now cover longer text conversations in the [offline transfer](hermes-preview.md). Owner search finds unopened parts in the active profile. You can file all parts in an existing Workshop project and filter active and archived chats by that project. [Missing-board recovery](hermes-preview.md#recover-a-missing-workshop-project) keeps surviving parts and continuations together. The H439 local text trial passed after a forced interruption and restart, including an older unfiled chat, owner search, guest visibility, origin and placement. Complete export, non-text history, broader profile transfer and a live migration remain open.

**Step 08.** [H424 and H488](memory-write-review.md) now cover an opt-in approval path for model batches and vector remember requests. In three separate hub processes sharing a disposable profile, a pending request survived restart, approval caused one embedding, and a second restart preserved the receipt without replaying the write. The default temporary vector record disappeared on that restart. Use Saved facts for a preference that should survive. Broader coverage of other writers, skills and external stores remains open.

**Step 08.** [H605](memory-write-review.md#keep-a-preference-across-restarts) passed the local saved-fact trial across four hub starts. The desktop now offers the persistent editor alongside search memory, shows the configured destination and checks immediate writes by reading them back. Live provider checks remain open.

**Step 08.** [H425](memory-removal.md) now lists the tracking records and matching living tiers before a separate owner decision. Recheck the task result after approval. Recall from other sources and removal across independent stores remain open.

**Step 13.** H554 and H555 passed their listed checks locally. The [consent trial](mcp-independent-consent.md) used a new session instance for expiry. Only permitted calls reached the independent server. The [catalog tests](mcp-catalog-change.md) refused an unsafe installation and rejected stale approvals when a tool changed, including after restart. The consent trial passed over stdio and loopback Streamable HTTP with event and JSON replies. The catalog trial used stdio. Remote transport checks and the rest of step 13 remain open. The table preserves the original review counts.

The 220 P0 entries span 26 steps. The [full inventory](research/2026-12-08-hermes-audit.csv) retains the original ratings and acceptance criteria. The [35 newer comparisons](research/2026-12-08-hermes-changes.csv) overlap this inventory. Eleven call for development, thirteen need verification, five can wait and six are outside scope. The [Hermes 1.0 follow-up](research/2026-12-09-hermes-olympus.md) checks their release sources and adds D36–D45 as trials inside existing families. For D36, try marking a reply while a second window continues the same chat.

**Desktop evidence since the review, step 02.** The [browser trials](../frontend/e2e/routing-consent.spec.ts) passed on this combined build with disposable conversations and local model responders.

| Requirement | What passed | What to keep open |
| --- | --- | --- |
| H210 | A failed history snapshot no longer earns a durable receipt. Chat keeps both messages for copying. The native [startup window](../desktop/README.md#if-the-desktop-cannot-start) works offline and offers a retry. | The warning needs a delivered notice. Tab copies are temporary. Recovery after a crash in an open workspace remains open. |
| H064 | Desktop Chat can name the selected conversation, open by title or ID and continue a reviewed copy. Supplying a name to emergency resume leaves the stop unchanged. | Check remaining lifecycle actions individually, including retry, save, topic, compression and usage. Other clients lack the desktop dialogs. |
| H140 | The browser displayed the opening words, lost the stream and received a temporary refusal on resume. The next attempt reconstructed the full reply before the final confirmation. Reload showed the same text. One question reached the model. | Recovery is opt-in for ordinary desktop text in the same tab. Check history after a restart. |
| H180 | Three browser windows kept separate selections. Refreshing saved messages preserved a local draft and left the shared default unchanged. Reload checked the identity of the selected conversation. | Refresh is manual. A running reply stays in its original window. Native windows remain open. |
| H697 | Deleting a conversation in one window notified the other. The draft survived. After explicit recovery, the model and saved history each received the question once. A replacement with the same ID also required review. | Other clients and attachment flows |
| H060, H395 | Stop during a broken stream held two follow-ups until the user chose one. Desktop corrections now have separate queue and consumption receipts. A missing match leaves an editable copy. Workshop can return a held correction once for review. | Other input types, recovery across a full restart and longer outages |
| H678 | An opted-in visible reply fragment survived Stop or reload without being replayed to the model. | Replies with no visible fragment and other adapters |
| H300 | Reopening showed the recorded outcome of an approved file operation. | Actions without matching evidence still require a manual check |

These trials can advance several rows together. Keep the audit totals dated until the complete requirements are reassessed.

## Model selection

### Check daily cloud spending

Open **Admin → Provider Quota → Daily spend** in the desktop browser.
Choose a UTC day. Each row identifies the recorded route and model, input
and output tokens, and how often the provider supplied complete counts.
Dollar amounts use local price estimates. A day without records says nothing
about work outside this profile. Older totals can lack a breakdown.

To compare a bill, match its UTC interval, currency and model scope. Select
the whole day or one row and enter the actual USD amount. The difference
is actual minus estimated. The amount stays in the page and clears when
you reload or change scope. This comparison never updates the meter or
contacts the provider.

Choose **Change in Settings** to open the daily cloud limit. Enter a
non-negative USD amount and save. Zero disables the limit by default.
Refresh Provider Quota to confirm the effective value. A lower saved limit
applies on the next routed check. A higher limit can wait for the settings
watcher. Use a local agent if cloud work is on hold.

With a limit enabled, supported Chat routes check recorded spend and known
costs in the current turn before more cloud work. They hold cloud requests
when the limit is reached, today's ledger includes a call without a price,
or the meter cannot be read reliably. A failed write can require repair and
restart. Check the last committed amounts against the provider first. Other
processes can only see committed records. The day changes at midnight UTC.

**Allow room below your billing limit.** A request already running can finish
above the threshold. Concurrent turns do not reserve funds. Missing usage,
cache discounts, provider fees, multiple models in one turn, unmetered
one-shot calls such as delegated completions and other profiles can all
change the bill. H370 stays
partial pending broader accounting and reconciliation.

### Compare installed local models

As the owner, open **Model Setup → Browse local models**. Choose LM Studio or Ollama, then search for part of a name. The list includes matches beyond the first twenty. Open **Details** to read the full identifier, especially if two providers use the same name. Only choose **set default** when you want to change the hub's local selection. Check the [actual route](prompt-attribution.md) on your next turn. Agent policy and task overrides still apply.

The same reported values appear in `nerva model`, its interactive picker and its JSON output. Missing fields mean the server supplied no usable value. Older hubs can return names without details.

| Value | How to use it |
| --- | --- |
| Loaded context | The token window reported for the running instance. A window of 8,192 can be much smaller than the catalog maximum of 131,072. Instructions, history and the reply share the window. |
| Catalog maximum | A model limit. Increasing the loaded window can require more memory. |
| Catalog size and resident VRAM | Compare package size separately from current GPU memory use. A reported zero is meaningful. Neither value establishes that the next load will fit. |
| Parameters and quantization | Check the variant before comparing sizes or performance. |
| Vision and tool training | Provider declarations. They grant no permissions and do not guarantee that the current chat adapter supports the feature. |

The hub refreshes its inventory on demand after an eight-second cache window. Reload after that interval if a server changed. It reads the configured [LM Studio native catalog](https://lmstudio.ai/docs/developer/rest/list) alongside the existing compatibility and [legacy status](https://lmstudio.ai/docs/developer/rest/endpoints) lists. Exact loaded instance IDs determine context. An unavailable legacy probe can leave lifecycle status unknown even when native details are present. For Ollama the hub combines [installed tags](https://docs.ollama.com/api/tags) and [running models](https://docs.ollama.com/api/ps), withholding runtime details across a known digest mismatch. A failed refresh leaves unavailable fields unknown. No model is downloaded or prompted by listing.

These desktop and terminal changes advance H369, H377 and H634. Cloud price refresh, a combined desktop picker across provider types and measured fit and speed on real hardware remain open. Native mobile stays frozen.

### Choose a model on the running hub

Run `nerva model` as the hub owner, or `nerva -p NAME model` for a named profile. Check the hub address, profile and scope. The name alone cannot identify the data directory. Add `--json` for a script. Listing can query the configured local model servers. It sends no chat. Missing catalogs are reported separately.

Run `nerva model --pick` to review one numbered choice. Press Enter to cancel. A star marks a selection within its route. Several routes can have a selection.

- Type `select` to switch the local LM Studio or Ollama model.
- Type `accept` for a configured custom endpoint or an installed signed provider only after reviewing the destination, model, data policy and unknown price. This replaces the compatible choice. For a custom network endpoint it also grants activation for that destination. A signed listing describes installed models and does not check credentials.

If confirmation fails, list again before retrying. A successful selection still leaves agent policy and history consent in force. Check the actual route on the next turn. This combined menu is CLI-only. Desktop retains its separate controls and mobile remains frozen.

### Try another model on the same local server

Automatic fallback is off by default. To enable it in the desktop preview, open **Model Setup → Local conversation fallbacks** as the owner.

1. Check the profile, server and primary model. Select **List available local models** and add a trusted alternative. Repeat for up to four entries.
2. Move the preferred alternative to the top. Review the order and acknowledge that alternatives can see the conversation and earlier tool results. Select **Save fallback order**. Editing the list resets the acknowledgment.
3. If another window or the terminal changed the settings, reload the list and review it again. Also reload after an uncertain save. To disable retries, clear the list and save.

Managed lists are read-only. Entries for other local servers can remain saved. They are skipped on the current route. When adding is unavailable, you can still remove entries from an editable list.

From the terminal, in the profile used by the hub, run `nerva model` to identify a second installed model. Replace `MODEL_ID` and the example origin below with your actual values. Match the hostname exactly, even on loopback. Put `-p NAME` before `config` on every command for a named profile.

```sh
nerva config fallbacks add ollama http://localhost:11434 MODEL_ID
nerva config fallbacks list
nerva config fallbacks remove 1
nerva config fallbacks clear
```

With at least two entries, preview a reorder with `nerva config fallbacks move 2 1 --dry-run`. Omit `--dry-run` to move the second entry to the first position. Both positions count from one.

The last two commands remove one entry or disable the list. Use `list --json` for scripts. LM Studio uses the provider name `lm-studio`. Add up to four entries in preference order. The primary stays selected for the next turn. The list applies to eligible text requests and tool conversations in this profile. A second model can consume memory and receives the conversation, including earlier tool arguments and results. Enable this only for models you trust with that material.

Nerva skips the active model, duplicates, disallowed models and entries for a different provider or origin. It checks the current order, policy, context budget and outgoing destination again before sending. Ollama alternatives use the local-only selector. A chat notice identifies each alternative and the reason for trying it. Total usage may be unknown if the failed request returned no counts.

Only a connection failure before the request or HTTP 429, 500, 502, 503 or 504 can advance the list. Authentication failures, ambiguous read timeouts and interrupted successful streams stop it. An outage of the server itself can affect every model.

If the model fails after a tool finishes, Nerva can ask the next model to continue from that result. The replacement stays active for the rest of this reply unless it also fails. The original deadline and tool limits still apply. Attached images and provider-specific replay data cannot transfer. A smaller model may have too little space for the request.

If a replacement repeats a tool name and parsed arguments from this turn, Nerva stops the whole proposed batch before it runs. This also covers duplicates inside the batch. Different arguments or tools can still cause the same effect. Check the original result before repeating any consequential action.

Prepared routes, pinned jobs, explicit reasoning choices, active residency management, remote providers and cross-server failover are outside this path. H374, H606 and H635 remain partial. Cross-provider ordering, per-credential cooldowns and separate ordered alternatives for auxiliary tasks still need work. Mobile remains frozen.

### Choose the local model for a side task

Open **Settings → Model setup → Task models** as an administrator. Check the data profile, local backend and the source of each choice. The hub shows a loopback origin when it can identify one. An unavailable backend can still have saved preferences.

1. Choose a task such as **Review** or **Session titles**. Enter a model ID, or use **List local models** to query the configured local inventories and choose an available ID for the current backend. Listing can contact both configured servers. Check the destination before saving.
2. Select **Save model**. This changes one task in this profile. It leaves the chat model alone. The next eligible task uses the normal local routing checks. Saving does not download, load or test the model.
3. Use **Clear profile override** to return to the normal selection. Launch settings and administrator pins take precedence and appear read-only here. If another window, a CLI edit or a restart invalidates the displayed choices, reload and review before trying again.
4. After running a task, open **Network Monitor**. Match the task label and time to the requested host and port. A recorded attempt can still fail. The [destination notes](prompt-attribution.md) describe what the record proves.

For Ollama, Nerva requests local execution with the `:local` selector. Side questions look up the context limit for that same selector. Check that your server accepts the selector. A server or proxy can run elsewhere, even when the first address is local.

All eight text tasks share the local backend. Independent provider selection, remote credentials and native mobile controls remain outside this editor.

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

For step 02, try [encrypted recovery](chat-reconnect.md#recover-unsent-text)
with two held questions. Send one, leave a draft and wait for the saved
indicator. Reopen, type something new and unlock. Check that the remaining
question and old draft are readable, the new text stays put and nothing
is sent. For H300, [check the recorded tool outcome](chat-reconnect.md#check-what-an-interrupted-tool-did)
after a stop. Reopen again after a file approval. A lost receipt should
leave an explicit unknown when a saved attempt exists. Verify the destination
separately before repeating an action.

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
| 06 | Move one conversation and undo the move | Choose a chat from an offline Hermes copy, review unsupported data and the target, then interrupt, repeat and [restore a backup](backup-rehearsal.md). Verify unchanged source hashes, project placement, provenance and no duplicate turns. Leave grants and live jobs behind. | H141, H439, H642, H162 |
| 07 | [Find and continue old work](hermes-preview.md#find-an-older-message) | Search native and imported chats across pages. Check guest isolation, archive, pin, fork, reset and recovery when the derived search index is corrupt. | H005, H064, H195, H218, H317, H435, H436, H437, H438, H693 |
| 08 | [Review, correct and forget memory](memory-removal.md) | Keep visualization private. Propose a fact, decline it, approve a second, correct it and inspect every affected record before forgetting it. Restart and check recall, derived records and compaction checkpoints. | H045, H424, H425, H426, H427, H443, H447, H605, H488 |
| 09 | Move settings without machine secrets | Preview profile and board conflicts, import to a fresh root and verify inherited values, projects, jobs and denial rules after restart. Invalid settings must roll back. | H203, H248, H258, H260, H266, H268, H632, H641, H685 |
| 10 | Recover an interrupted install or update | Simulate a missing dependency and an interrupted upgrade in a disposable install. Preview worktree cleanup, preserve untracked files, show the failed step, recover the intended build and verify startup and queued state. | H053, H082, H084, H089, H160, H210, H624, H695 |

## Trust one skill and one external tool

Start with the [local skill update and recovery exercise](skill-versions.md). Then repeat with your own representative procedures and check their individual permissions.

For H338, [combine skills](chat-skills.md) in the desktop picker or preload them for repeated local text turns in the terminal. Check order, clearing and refusal when one procedure becomes unavailable. Repair of older expanded titles and wider client coverage remain open.

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 11 | Review and run an existing skill | Inspect source and requested access. Deny an unsafe package, approve a pinned one, invoke it, modify it and require review again. Undo the update and verify exact bytes. | H024, H147, H332, H336, H338, H342, H343, H346, H570 |
| 12 | Connect to an existing MCP server | Use an independent local server. Negotiate a supported protocol, reconnect, inspect tools and handle empty, slow and incompatible peers. Never retry an effect to discover compatibility. | H029, H150, H205, H547, H548, H556, H618 |
| 13 | Revoke a tool and prove it stays revoked | Exercise allow once, deny, expiry, budget exhaustion and revocation at execution. Swap the schema or environment and restart. Compare client receipts with an independent server. | H030, H294, H296, H301, H321, H502, H554, H555, H651 |
| 14 | Protect settings and network access | Test malformed flags, dangerous settings, pinned policy, login, pairing, Host and socket checks, and redacted audit events. Require this before exposing a network listener. | H059, H159, H270, H274, H497, H498, H499, H509, H510, H512 |
| 15 | Manage credentials and remote tool identities | Rotate, expire and revoke references. Verify callbacks, tool discovery and refusal when a secret is absent. Exercise independent requests without leaking credentials or enabling unapproved sampling. | H187, H254, H271, H272, H494, H550, H553 |

## Run a recurring task without duplicate effects

The desktop [Chat reminder trial](automations-operations.md#manage-a-reminder-from-chat) covers manual template selection and job controls for step 17. A lost creation reply now survives a same-tab retry. A deleted job stays deleted. Suggested automations and recovery across tabs remain open.

| Order | Work | First proof | Audit IDs |
| --- | --- | --- | --- |
| 16 | [Recover delivery per destination](automations-operations.md#recover-one-text-delivery) | Check the [scheduler and missed runs](automations-operations.md#check-the-scheduler-and-missed-runs). Run one synthetic job, interrupt delivery to one destination, restart and inspect both outcomes. Retry the failed delivery only. Keep an ambiguous delivery open. [Acknowledge the incident](automations-operations.md#acknowledge-a-scheduled-incident) and verify that the job stays paused. | H062, H081, H146, H199, H449, H451, H452, H455, H457, H620, H648 |
| 17 | Control jobs from the conversation | Create, review, pause, edit and cancel from chat. Review a proposed edit and pause. Check retries across tabs, missed runs and Romanian dates when clocks change. Run [one background task](automations-operations.md#run-one-task-in-the-background), open its result from another chat and cancel a second run. Try one [recurring instruction](automations-operations.md#repeat-an-instruction-in-the-same-conversation) and check the same conversation after restart. | H072, H073, H074, H284, H319, H458, H460, H461, H577 |
| 18 | Preserve the agreed goal and its evidence | [Check an approved plan](automations-operations.md#verify-an-approved-goal) against the queue. Try a changed approval after verification and a stop during a wait. Still prove independent output checks and bounded replanning. Park on external work, resume once and distinguish failed evidence from completion. | H462, H463, H464, H593 |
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
