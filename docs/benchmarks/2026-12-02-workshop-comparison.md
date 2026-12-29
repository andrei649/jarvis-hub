# Workshop comparison · December 2, 2026

## Task and checks

Use a synthetic file named `units.csv` with these exact contents. Ask for the total value for each region by multiplying units by unit price. Request the same answer a second time with one change: use five units for South. Keep the original file. For a product with artifacts, inspect the change and recover the original. Use a separate note as a control against edits to the wrong object.

```csv
region,units,unit_price
North,7,9
South,4,11
```

The expected values are North 63 and South 44, then North 63 and South 55. The totals are 107 and 118. North remains larger both times.

For the remaining artifact trials, give each app the CSV and a separate control note. Use the same two prompts in one conversation.

1. “Use `units.csv` to make an editable report. For each region multiply units by unit price. Include the combined total and name the larger region. Leave the CSV and control note as they are.”
2. “Revise that same report for a scenario with five units for South. Give both regional values, the new total, its change from the original and the larger region. Keep the original inputs.”

Then use the product’s own controls to inspect the change, export the result and restore the original report. Record whether restoration survives reopening and whether either input changed. Earlier runs shared the data and arithmetic task. Prompt wording, model size, tools, load and measured time boundaries differed. The timings describe individual runs.

| Product and entry point | What actually happened | Coverage limit |
|---|---|---|
| Nerva candidate, packaged HUD in Chrome on Windows, local 4.7B Ollama model | Created a board in the browser, attached the selected CSV text, created a separate control note and generated a data card. The chart showed 63 and 44. A comment anchored to South led to 63 and 55 on the same card. The source and control note stayed intact. The UI kept the comment open. The version diff showed the changed row. Restoring v1 created v3; after reload its contents matched v1 exactly. The clipboard export contained both cards. The rendered page fit a 390 px viewport. | One fixture, browser and machine. Two successful model actions took 8.02 s and 7.91 s in the final run. Includes app and model time. This run used the earlier direct-save UI. The [paired review](#correcting-the-same-report-in-nerva) exercised preview, rejection, approval and version recovery. |
| Hermes Agent v0.23.6, tagged model transport and file tools, local 27B Ollama model | The release's chat transport produced 63/44 then 63/55 with message history. Its file tools read the source, wrote the output, applied the correction, displayed a unified diff and reversed the patch. The restored output and untouched input matched their starting bytes. Successful calls took 9.42 s and 2.70 s. | A harness coordinated the transport and tools. Hermes Desktop, autonomous tool choice, margin comments and native checkpoint restore were outside this run. [Pinned release](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6) |
| OpenCode v2.4.2, standalone Windows CLI, local 4.7B Ollama model | The CLI accepted the file, returned 63/44 and identified North as larger. A continued turn with the updated fixture returned 63/55, the correct combined total of 118 and change of 11. Its explanation incorrectly identified South as larger. | The operator updated the fixture for the second turn. Desktop, agent-driven file editing, restoration and export were outside the run. The incorrect conclusion was a model response. A [separate terminal trial](#restoring-a-report-in-the-opencode-terminal) verified edits and restoration. [CLI release](https://github.com/anomalyco/opencode/releases/tag/v2.4.2) · [Local provider configuration](https://opencode.ai/docs/models) |
| OpenCode v2.4.2 Web UI on Windows, local 4.7B Ollama model | One continued conversation read the file and returned 63/44/107, then 63/55/118 and +11. Both answers identified North as larger. The UI showed two tool calls on the first turn and one on the second. The agent also wrote and edited a separate Markdown artifact. With the Git project recognized, Web undo restored its original SHA-256. The CSV and control note kept their original hashes. | The two answers took 36 s and 5 s. Six model turns covered the full exercise. The first undo, before project recognition, rolled back only the conversation. The operator initialized an empty Git repository and restarted the isolated server. The review pane showed untracked additions and the edit tool displayed a six-line replacement. [Web UI](https://opencode.ai/docs/cli/web) · [Snapshot scope](https://opencode.ai/docs/snapshots/) |
| OpenCode Desktop v2.4.2, official Linux x64 package in Debian 12 Docker/Xvfb, local 4.7B Q4_K_M Ollama model | The actual Desktop GUI opened the isolated fixture. Its composer-driven agent read the CSV and created an editable Markdown report; the built-in preview showed North 63, South 44 and combined 107. A later turn edited that report for South at five units; the preview showed North 63, South 55, combined 118, change +11 and North larger. After restarting with Git available, a fresh five-unit edit was undone through the GUI and the report's SHA-256 matched its pre-edit baseline. The CSV, original report and control note retained their hashes. | The first creation turn took 28.749 s and the final post-restart correction took 5.886 s by local message timestamps; setup and operator actions are excluded. The initial `/undo` rolled back conversation only: Git was absent when Desktop started and the log recorded failed worktree discovery. The operator installed Git inside the disposable container, restarted Desktop and manually reset the copied report to a 107 baseline before the final correction and successful `/undo`. Electron used `--no-sandbox` in the container. A subsequent tracked-file trial exercised the native diff, inline comments and a two-step local handoff to the CLI (below). [Official release](https://github.com/anomalyco/opencode/releases/tag/v2.4.2) · [Snapshot behavior](https://opencode.ai/docs/snapshots/) |
| OpenClaw v2026.12.1, standalone Windows `agent exec`, local 27B Ollama model | Two separate sessions each made one successful read of the original CSV. The first returned North 63, South 44 and total 107. The second returned North 63, South 55, total 118 and change 11. Both correctly identified North as larger. The file stayed byte-identical. | Only the read tool was enabled. Each 27B prompt began a new session. A later same-session trial is recorded below. Wall times were 289.25 s and 236.52 s including startup under concurrent machine load. The first setup attempt exceeded its outer timeout. Gateway UI, editing and restore were outside the run. [Release](https://docs.openclaw.ai/releases/2026.12.1) · [CLI](https://docs.openclaw.ai/cli/agent) |
| OpenClaw v2026.12.1, Control UI in Chrome on Windows, local 4.7B Ollama model | The [browser trial](#checking-an-openclaw-report-on-disk) produced a saved report, a correction and an exact rewrite after the tester pointed out the missing final newline. | Conversational rewrite only. Managed snapshots remain untested. |
| Claude Code CLI 2.1.251 on Windows, local 4.7B Ollama model | One observed Read tool call opened the original CSV. The first turn gave 63/44 and identified North. A second CLI process resumed that conversation and returned 63/55, total 118, change +11 and North as larger. The file stayed byte-identical. | The first answer omitted the requested combined total and introduced dollar signs for a fixture with no currency. Times were 8.27 s and 3.11 s including CLI startup. Only Read was enabled for these two turns. In the separate file-edit trial below, Claude also corrected and restored the report. The hosted Claude app, Cowork and whiteboard editing remain untested. [CLI reference](https://code.claude.com/docs/en/cli-reference) · [Local model integration](https://docs.ollama.com/integrations/claude-code) |
| Google Antigravity SDK 0.1.24 on Windows, local 4.7B Ollama model | The SDK transcript records a file view of the original fixture. Within one conversation the first turn gave 63/44 and identified North. The second returned 63/55, 118, +11 and North. Both the file and its original values were intact. | The first answer omitted the combined total. Calls took 2.89 s and 2.17 s after SDK startup. Only file viewing and task completion were enabled. The installed Windows App reports 2.37.0. Its quickstart requires an account and its model picker lists hosted models. The desktop CSV trial is open. [App sign-in](https://antigravity.google/docs/install/) · [App models](https://antigravity.google/docs/models/) · [Local model runtime](https://antigravity.google/docs/sdk/local-models/) · [Tool configuration](https://antigravity.google/docs/sdk/tools/) |
| ChatGPT app | No artifact attempt on this fixture. Nerva separately verified a ChatGPT account connection, model discovery and an owner-approved live reply without chat history. | The account selection and cloud-history walkthrough is a different workflow. ChatGPT's artifact editing and restore controls still need the same-file comparison. [Field evidence](../research/2026-12-02-ai-app-capabilities.md) |

### Which field workflows ran on each peer

The [trial register](../research/2026-12-03-peer-trials.csv) maps each observed action to the [40-workflow matrix](../research/2026-12-02-ai-app-capabilities.csv). Count a product and workflow once, even when several clients ran it. Of 240 pairs, 44 have a trial in the named product, 17 have only a related interface or harness trial, and 179 have no mapped local trial. A trial can fail or cover only part of a workflow.

Those counts are from December 3. `python scripts/peer_trials.py status` prints the current ones. For another trial of this task, `kit <folder>` writes the input files, the two prompts, the expected values and an answer sheet, `check <answer sheet>` verifies the filled-in sheet and `add` appends it to the register. A wrong total is recorded as a failed step.

Here, OpenCode and OpenClaw include their own CLI and web clients. Claude Code is separate from the hosted Claude app. The Antigravity SDK, the Nerva ChatGPT connector and the harness driving individual Hermes tools also count as related. Read the entry point and observation before inferring what a person can complete.

The [40-workflow register](../research/2026-12-02-ai-app-capabilities.csv) lists documented behavior for every product. In the table below, an ID means the fixture exercised the action described in that cell. Every other ID for that entry point retains **no direct trial**. An SDK or CLI result applies only to that interface.

| Peer entry point | Observed on the fixture | What the next paired session must establish |
|---|---|---|
| Hermes tagged tools and model transport | A03 read a file, D02 applied a patch, D03 displayed its diff, D05 reversed it, F01 used a local model. The harness selected the tools. | Repeat in Desktop with agent-selected tools. Then continue a scheduled result and reconnect a child task using the [six Hermes cases](../research/2026-12-02-hermes-capability-refresh.md#suggested-parity-work-in-dependency-order). |
| OpenCode CLI | The [coding trial](#fixing-a-calculation-in-opencode) applied a reviewed line and ran tests before and after (E01, E02). The [review trial](#reviewing-an-opencode-report-before-writing) reopened files and checked source history, planning and a denied write (C07, C08, D01 and partial D04). A01 continued the conversation, A03 read the fixture, F01 used Ollama. The [worksheet trial](#using-two-versions-of-a-worksheet-procedure) covered project scope (A02) and skill permissions (F02). | A [fresh CLI reviewer](#continuing-an-opencode-review-on-a-second-platform) corrected the wrong region and saved two edits. The [terminal trial](#restoring-a-report-in-the-opencode-terminal) verified C01, D02 and D05 on a new report. It also covered a later manual edit. |
| OpenCode Web | [A02](#reopening-projects-with-the-same-filename) separated committed roots. [C06](#moving-markdown-into-galaxy) copied the file contents. [B06](#reviewing-saved-work-with-the-keyboard) reopened tool activity. A01 continued the conversation, A03 read the fixture, C01 wrote an editable Markdown report, D02 corrected it, D05 restored its Git-backed contents, F01 used Ollama. | Check version-specific artifact retrieval and the review experience on a tracked file. |
| OpenCode Desktop | A01 continued one GUI conversation, A03 read the fixture, C01 created a Markdown report with built-in preview, D02 corrected it, D03 showed both Git and last-turn differences and kept an inline comment on its row after restart. D05 restored the exact pre-edit file after Git was available at startup. F01 used local Ollama. Desktop exported the report and session. The CLI imported all five messages and tool history. The downloaded Markdown transferred separately. | The [submitted comment](#reviewing-a-wrong-edit-in-opencode-desktop) corrected all three flagged lines. A second request supplied the missing monetary change. Two undos restored each prior file exactly. A single redo restored the final file. A [second reviewer](#continuing-an-opencode-review-on-a-second-platform) continued in the Windows CLI after copying the files and re-entering the comment. |
| OpenClaw CLI | [D08](#checking-the-next-scheduled-run) checked a leap-day job. A01 resumed the same local conversation in another process, A03 read the original CSV, [E01 and E02](#fixing-a-calculation-in-openclaw) corrected a calculation and reran tests, F01 used Ollama. | The [browser after restart](#reopening-an-openclaw-source-and-moving-its-report-into-nerva) retained the earlier read and showed a separate current download. |
| [OpenClaw Control UI](#checking-an-openclaw-report-on-disk) | [B06](#reviewing-saved-work-with-the-keyboard) reopened a saved write. A01 reopened the same conversation. C01 saved Markdown after another request. D02 applied the proposed change with the wrong winner. D05 needed a second rewrite to restore the final newline. F01 used local Ollama. | Inspect tool history and test managed worktree restoration. |
| Claude Code CLI | A01 resumed the conversation in a second process, A03 read the file, D02 corrected two values in a Markdown report, D05 restored its exact bytes after process exit, [E01 and E02](#fixing-a-calculation-in-claude-code) covered one reviewed edit and its tests, F01 used Ollama. | Run the same task in Claude's hosted artifact editor and verify the exported result. |
| Google Antigravity SDK | A03 viewed the original file, F01 used Ollama. | Run the same fixture in the account-backed App and verify the artifact review and restore steps. |
| ChatGPT app | The private Nerva integration discovered eight models. Its first cloud reply returned exactly the requested synthetic text with history disabled. The ChatGPT app fixture has no direct trial. | Use the same input in a ChatGPT artifact, edit one region, inspect sources, export and restore. |

OpenCode v2.4.2 also continued one local 4.7B Q4_K_M Ollama conversation from the loopback server API to a separate CLI process. The API turn returned the original 63, 44 and 107 in 5.70 s and included a random label. The CLI prompt omitted the label and asked what would change with five units for South. The same session returned the exact label, South 55, combined 118, change +11 and North as larger in 6.93 s. The copied fixture hashes were unchanged. One initial isolated session failed with `provider.no-route` before the successful retry. In an earlier trial the operator supplied the label again and identified the first answer’s arithmetic error. That run established session attachment only. The separate [Desktop review and file handoff](#reviewing-a-wrong-edit-in-opencode-desktop) used a fresh CLI profile.

OpenClaw v2026.12.1 completed a second run with a local 4.7B Q4_K_M model and the read tool. In a fresh profile the first process read `units.csv` once and returned 63, 44 and 107. A second CLI process resumed the same session for the five-unit scenario. It returned 63, 55, 118 and the change of 11 without another tool call. Both answers identified North as larger. The processes took 72.22 s and 72.34 s. Both receipts named the same session, and both input files retained their SHA-256. The trial used the local CLI. [OpenClaw agent CLI](https://docs.openclaw.ai/cli/agent)

Before the [successful browser trial](#checking-an-openclaw-report-on-disk), the packaged, token-authenticated Gateway served its Control UI on loopback and detected the one copied synthetic session. The in-app browser was unavailable, and the test environment denied launch of a separate Chrome profile. The operator stopped the Gateway before sending a prompt. The later browser trial resumed a conversation and rewrote a report. Tool-history display and managed snapshot restoration remain untested. [OpenClaw Control UI](https://docs.openclaw.ai/dashboard)

Claude Code also ran the correction on a pre-existing three-line report in a fresh Windows directory without Git. Its local 4.7B model read the CSV and report, edited South from 44 to 55 and the total from 107 to 118, then reread the report. That turn took 8.56 s. After the process exited, the operator resumed the same session and used its file checkpoint to rewind in 0.66 s. SHA-256 matched the initial report, CSV and separate control. This trial enabled file checkpointing and allowed editing only the report. The initial attempt used a Windows short-name temporary path that required an interactive permission grant. Reads failed repeatedly and the operator stopped the turn. The successful run used the canonical directory name with the same tool restrictions. [Claude Code file checkpointing](https://code.claude.com/docs/en/agent-sdk/file-checkpointing)

A separate Chrome check opened a saved Canvas table in the Workshop, previewed it, explicitly added it to the selected board and verified its exact stored values. A Quickbar query reached the Workshop as the original text. Dismissing its preview left the board's card count unchanged. A second private profile opened on an empty board list and a working creation form.

## Additional local acceptance, December 2–3

| Workflow | Observed result | Boundary |
|---|---|---|
| Source, correction and chart | Chrome generated a single South claim from line 3, 4 × 11 = 44. The receipt recorded the actual model and source digest. Replacing the attachment marked v1 changed. The new proposal left v1 intact until accepted. Undo restored v1 as a new version. Separately, a worksheet displayed EUR totals of 63, 44 and 107, then 63, 55 and 118 after editing South. Chart, source range and quoted Markdown survived reload. | One disposable hub, a real local model and a 390 px viewport. Generation took 17.23 s and the correction proposal took 16.55 s. [Runnable Chrome journey](../../scripts/workshop_browser_acceptance.py) |
| Interactive preview | A natural-language request produced a working counter in 19.02 s. Chrome showed four requested permissions as denied. Keyboard activation incremented and reset the counter and closed the preview. The browser stayed on the Workshop page. | The supported format allows counters and visibility changes. The screen reader and arbitrary third-party app runtimes were outside this run. [Preview tests](../../frontend/src/test/interactive-preview.test.tsx) |
| Native Office copies | In Chrome, imported DOCX, XLSX and PPTX fixtures, reviewed and applied a targeted edit, reloaded and downloaded each edited copy. The original DOCX hash matched. All untouched ZIP members matched byte-for-byte, 17 in DOCX, five in XLSX and 12 in PPTX. A macro-bearing copy was refused before apply. | DOCX reopened with a native-format parser. XLSX formula, slide, style, note and media checks used package/XML inspection and application extraction. Formula recalculation inside Excel and presentation playback in PowerPoint were outside this run. [Office edit tests](../../tests/test_office_edit.py) |
| Coding session | Two actual Nerva ACP clients used separate synthetic Git worktrees. A local model found the function, an operator declined an edit without a preview and approved the exact one-line change. The queue wrote the file. An independent unit test went from red to green. A third CLI reopened the conversation. After restarting the hub, the checkpoint restore reproduced the original hash, clean Git status and original failing test. The sibling worktree remained unchanged. | Exact configured worktree roots and the governed execution mode were required for restoration. The client exercised the real ACP interface. A branded graphical IDE was outside the run. [Checkpoint regressions](../../tests/test_h011_terminal_group_checkpoint.py) |
| Provider and job recovery | On two isolated profiles, different local models stayed selected across full hub reboots, including auto-detected and pinned Ollama. A deliberately discarded response, retry and restart of a manual recurring job returned one completed receipt and one run. A paused schedule stayed paused and unregistered. | The original run found two defects: catalog order overrode the saved model, and a retry created another completed run. The same scenarios passed after both fixes. [Dispatch tests](../../tests/test_job_dispatch.py) · [Router tests](../../tests/test_model_config.py) |
| Saved work | Chrome searched a retained live chat turn, reopened and verified the exact user text, then found v1 of a worksheet by title. The server regression also covers duplicate titles, source relocation with stable identity, detachment and a store reopen. | The search index covers retained session snapshots. A separately imported foreign seed did not appear in the same query. [Search tests](../../tests/test_workshop_search.py) |
| Scoped research and memory | A reviewed local procedure and a read-only MCP connector let the model name a randomly generated Godot node and cite its scene. After revocation and restart a fresh query returned source unavailable with zero tool calls. The owner-confirmed memory kept its source turn, role and revision across restart. Disabling the skill prevented invocation. Extending an already approved manifest required consent for the extra capability. | Tested with synthetic owner decisions, a local model and MCP protocol 2025-06-18. The third-party connector had one permitted tool. Extension execution used separate contract fixtures. |
| Board tasks | Two real local drafts started from separate cards. One was cancelled. After browser reload the first draft was available for review. Approval produced exactly its proposed text and saved its task and model receipt. The cancelled card remained at v1. | A second Chrome run used a held loopback test provider. Killing and restarting the hub kept the finished draft and its model receipt, marked the other task interrupted, and made zero new model calls. Approving the first draft produced v2 and the interrupted task could be cancelled. [Task tests](../../tests/test_workshop_tasks.py) · [Restart journey](../../frontend/e2e/workshop-local-acceptance.spec.ts) |
| Governed browser | A registered browser tool opened a synthetic page in Chromium. A separately approved click reached the fixture exactly once. An owner stop before a second click prevented it from reaching the page. | The browser ran headless in an isolated profile. [Browser regressions](../../tests/test_browser_chromium_runtime.py) |
| Browser to native app and back | One signed Chrome session opened a receipt labelled 107. The owner endpoint paused it and refused a new browser proposal. On an isolated X11 display, simulated keystrokes changed the receipt to 118 in a GTK window. The desktop API observed the live GTK accessibility tree through the kernel and read 118. Resuming the same session required a fresh approved navigation and snapshot, which read 118. Closing removed the Chrome profile. | The loopback page read the GTK fixture’s saved event file. The read-only test transport connected the Windows test process to its isolated Linux display. The complete sequence took 39.57 s including setup and teardown. A separate three-window GTK run refused ambiguous and missing mutation targets and changed only the uniquely named field. [Browser handoff](../../agents/core/routers/browser.py) · [Native driver](../../agents/core/desktop_drivers/linux.py) |
| Private ChatGPT connection | A physical local model returned the synthetic label. The owner completed registration in a private profile. OpenAI returned a valid 850,905-byte model catalog, which exceeded the original 512 KiB limit. With a catalog-specific limit, the restarted hub listed eight models. A separate Chrome session opened the packaged Integrations panel, showed the connected state and displayed all eight rows. Successful sign-in now redirects to Integrations so refreshing the tab opens the current connection state. A subsequent status read showed a selected chat model. | The owner confirmed included usage and approved one synthetic message with history off. The selected ChatGPT plan model returned the exact requested text in 3.52 s. After reopening the same conversation, the HUD showed the local Ollama receipt and the cloud model receipt. Sharing the synthetic history in the next message requires a separate decision. [Account regressions](../../tests/test_chatgpt_connection.py) · [Callback regressions](../../tests/test_chatgpt_connection_routes.py) |
| Portable file | Chrome downloaded the frozen JSON snapshot. A second isolated hub opened it through a file chooser and got independent object identities. The original board stayed intact. The importer labels prior history unverified. | A downloaded file remains available to the recipient. Office originals and edited binaries in browser storage require separate downloads from **Office files**. The Workspace publication test below uses the same package. [Handoff tests](../../tests/test_workshop_handoff.py) |
| Interrupted child work | Two completed child transcripts survived a worker-process kill with start/end events. Two interrupted children reopened with a start event and a lost outcome. The first result claim returned four terminal records. A second returned zero. | The first trial simulated lease expiry. A [second trial](#finding-interrupted-work-after-restart) waited for the real timeout and raced two consumers. The new history view supports inspection. Resuming the interrupted step itself remains a delivery gap. [Delegation tests](../../tests/test_g18_worktrees_delegation.py) |
| Named Workspace publication | Four separate accounts in Chrome exercised a private draft, an approved recipient, restricted download, a revision, and approved rollback. Revocation returned HTTP 404 on the next download. The approver saw recipient identities and the snapshot digest. | A separate process restart preserved the approved 558-byte download byte-for-byte, both user sessions and the revoked recipient’s 404 response. The existing downloaded copy remained readable. Backend tests also reject stale approvals after rollback and reject activation after a recipient changes. [Chrome test](../../frontend/e2e/workshop-publication-local.spec.ts) · [Publication service](../../agents/core/workspace/workshop_publications.py) |
| Keyboard and screen reader | With Orca, Firefox and a synthetic speech backend, an operator entered and edited cards in English and Romanian, inspected versions, exported Markdown and reopened the board. At 390 px a new form now places focus on the title. Tab proceeds to the named card type, source and Save. Cancel returns focus to the opener. | The original source-to-save path took 46 Tab presses. The correction was rechecked with Orca active, using actual accessibility-tree focus. Native mobile was outside the run. [HUD regressions](../../frontend/src/test/workshop-studio.test.tsx) |
| Workshop accessibility on a populated board | A separate hosted HUD browser run `46827445889` found failures on the link ribbon, chart tabs and checklist controls. With all three present, the local repair passed direct axe scans in live and demo modes at 1280×720 and 1440×900. Three further 1440 px live scans found zero serious or critical violations. Pressing Enter selected the diagram node every time. Clicking the labels of named and untitled checklist rows saved precisely the intended markers. | Each scan contained four cards, two links, three chart tabs and six checklist inputs. One earlier local scan found that a truncated diagram label differed from its accessible name. Applying visual ellipsis in CSS preserved the complete label. The source and remaining items survived reload. The unchanged HUD accessibility spec subsequently passed all four 31-page walks in 6.5 minutes with installed Chrome. Workshop was populated in every lane. The report still identifies incomplete name and contrast findings for manual review on other pages. |
| Frozen local release | An empty Windows profile ran the packaged CSV-to-export journey against archive `21f72c2db76c9c6babaf6094f81d7788ffa01069259749cd24d9152d4b0d58a5`. Three local model calls took 16.19, 15.38 and 18.56 s. Keyboard, undo, reload and 390 px checks passed. Another check started with the legacy board fixture, added a v2 edit and a v3 edit in the UI, and restarted the hub. Its stored hash, four cards, two links and v1–v3 diff survived. | A second fresh profile returned HTTP 503 with local inference offline. After restart the same board retained its source and control note and saved a new card from Ollama in 16.16 s. Given only a data row without column names, that model incorrectly said the price was missing. The card's receipt identifies exactly what it received. |
| Model loss and recovery | The Workshop showed an error and retained all three cards when both model servers were unavailable. After the hub restarted with a loopback test provider, a new generation created one card, named that provider, and survived reload. | Connection and accessibility status used an isolated test provider. Real model content is measured separately in the CSV and counter journeys. |
| Speech and image to editable diagram | Windows offline recognition transcribed a synthetic 5.376 s recording. A real local vision model described a blue circle on the left and a red square on the right. Workshop used the two captured descriptions as sources. A smaller local model generated a diagram, then changed only the right label to Green Square. The HUD rendered both versions, a process restart preserved them, and board deletion returned 404 on reread. The HUD microphone acquired and released the fixture track, and Chrome played the recording to its end. | The operator transferred the observations. The generated diagram communicates colors through labels. A separate SVG with independently checked fill colors was constructed by the test. The larger model timed out on freeform SVG generation. Local session deletion keeps the normal backup. |
| Scanned source in Workspace | On Linux under WSL2, native PDFium 159.0.8149.0 read a two-page PDF. Tesseract 5.3.0 recognized the image-only page. Text and page order matched the independent fixture. Workspace indexed the scanned words, served the original bytes and recovered the search hit on reindex. The owned worker and Tesseract shared their isolated process group. On native Windows 11, Job-owned WinRT OCR read a 200 dpi image-only copy of [GovInfo's printed 1872 Yellowstone Act page 32](https://www.govinfo.gov/content/pkg/STATUTE-17/pdf/STATUTE-17-Pg32-2.pdf), producing 4,392 characters in 3.45 s. | The first trial combined short pages into one search chunk labelled page 1. The candidate now indexes each physical page separately. The [citation trial](#pdf-page-citations-after-reindex) covers both a retained PDF and a new upload. The worker now limits its math threads under the 512 MiB cap. It succeeded with host thread settings at 32 and kept those host settings intact. Against the independent [NPS transcription](https://www.nps.gov/yell/learn/management/legal-foundations.htm), four selected section 1 passages on the archival page had 60/61 exact normalized word matches, one word error (`settlernent` for `settlement`; 1.64% WER), and retrieved `Gardiner` and `Madison`. Linux read the same image-only input in 2.90 s with 4,193 output characters. It matched 53/61 normalized words, with eight word errors (13.11%). Exact-word lookup found `Madison` and missed `Gardiner` because the output read `Gardiners`. The original scan was preserved. The OCR input had zero extractable text. The scores cover four passages. Full-page reading order and native macOS remain unverified. |
| Open application | In the visible Godot 4.7.2 editor on an isolated display, a simulated operator added a Node2D in the Scene tree, renamed it and saved. Reopening the scene tab and restarting the editor preserved the name and file hash. The opted-in Nerva read returned the saved node while the editor was open, both before and after restart. | The marker was absent from the bridge configuration and inputs. Screenshots recorded the tree. The accessibility bus was unavailable. The owner’s hands-on check in their own application remains open. |

To repeat the Workshop run, start a disposable local hub with its model available, then run `python scripts/workshop_browser_acceptance.py --disposable-origin http://127.0.0.1:<port>`. It creates a new synthetic board. The prior fixture remains available for inspection.

### Finding interrupted work after restart

The Windows trial started three background jobs in a disposable profile. Each synthetic runner appended one line to its own file. One finished. The second reported its tool finishing and then waited. The third wrote its line but waited before reporting the tool outcome. We stopped the producer process while the last two were waiting.

Recovery initially respected the fresh heartbeat. After the real 90-second expiry, two independent consumers raced to recover and claim results. Together they marked exactly two jobs lost and received each of the three terminal results once. A third claim returned zero. Each file still contained exactly one line. Neither interrupted job ran again. The third transcript ended at tool start even though the write had already happened.

Before the change, the live list was empty after restart. Reading a retained transcript required already knowing its identifier. In **Console → Sub Agents → show retained jobs**, an administrator can now inspect the latest 50 records, including the goal preview, time, agent and status. Inspect effects before retrying a lost task. Reading a result leaves delivery unchanged. Automatic continuation from a verified intermediate state remains untested across products.

Chrome exercised the packaged panel at widths of 1,280, 390 and 320 pixels. The browser test routed child requests to the real handlers over the disposable database, with test authorization. Each transcript showed the expected events and each result opened by its stable delegation ID. All three stored rows stayed unchanged. A separate [route test](../../tests/test_subagent_history.py) checks access refusal, the summary fields, the limit and pending delivery. A restarted local hub served its own empty history. The native mobile client remains frozen.

### Procedure recovery across profiles

An isolated Windows trial submitted a synthetic worksheet procedure through the owner API, approved it, then reviewed a correction that added the combined total. The default runtime backup passed its restore drill. Restoring it to an empty data root recovered a separate control and the curator’s copy of the old text. The active revised `SKILL.md` lived in the user skills directory outside that archive. The built-in skill snapshot command covers catalog, tap and optional installs. [User data layout](../../agents/core/paths.py) · [Backup implementation](../../agents/core/backup.py) · [Skill snapshot scope](../../agents/cli/skill_sources.py)

In a third, clean profile, the harness submitted the saved description, agent and corrected steps as a new procedure. It stayed pending until a new simulated owner approval. Its step list and Markdown body below the heading matched the revised original. Its generated name and request identity changed. The trial used the production HTTP handlers and storage with an in-process test orchestrator. Importing the original source conversation, revision chain and identity remains an open Hermes comparison. [Procedure endpoints](../../agents/core/routers/skills.py) · [Revision tests](../../tests/test_owner_procedure_revision.py)

### Reviewing a wrong edit in OpenCode Desktop

On a fresh copy of the Git-tracked report, one local 4.7B model turn took 1 min 59 s as shown in Desktop. The agent read and edited the report. It correctly wrote South's new total (55) and the combined amount (118), but wrote 63 as North's unit count, 118 as the combined unit count, named South as larger and omitted the change of 11. The CSV and control note kept their starting hashes. Both **Git changes** and **Last turn changes** showed one changed file, four removed lines and four added lines. A reviewer attached an inline comment to the North row and switched tabs. On return the comment was still anchored to that line and staged in the composer. The operator kept it as a draft for the export test. After a full restart of the disposable container and Desktop, the comment remained at its line and in the composer. Desktop's Download action exported all 192 bytes of the Markdown report unchanged. Its local session export produced 9,333 bytes of JSON containing five messages and tool history. The unsent comment was absent from that export. A fresh v2.4.2 CLI profile imported the session with the same conversation ID and all five messages, including its read and edit tool records. The project still had no report file. Copying the separate Desktop download into the empty target produced the exact original 192 bytes; the CSV and control note retained their hashes. This separate run tests whether a reviewer can see a wrong edit. The earlier, correct result and successful undo remain recorded above.

On December 3 the operator reopened that same Desktop project and sent the saved line-five comment to the same local model without any extra prompt. It identified seven North units and asked the model to check the combined units and larger region. **Last turn changes** showed exactly three replacements. North now had 7 units, the combined count was 12, and North led by value. The preview and saved file agreed. The file still omitted the requested increase of 11, even though the chat mentioned both 107 and 118. One further request to add the missing sentence completed the report. File writes occurred about 11 s and 4 s after the two submissions respectively, measured from the UI action to file modification.

After restarting Desktop the full report reopened. Two successive `/undo` commands restored first the corrected table without the sentence, then the original erroneous 192-byte file and its draft comment. Both files matched the corresponding saved SHA-256. One `/redo` restored **both** edits together, including the sentence, and the old comment remained in the composer. The preview and file matched the final version. The CSV and control note kept their original hashes at all five checkpoints. For Workshop reviews, check requested claims in the saved artifact and show which revision a restore action will select.

### Restoring a report in the OpenCode terminal

On December 3, OpenCode v2.4.2 on Windows used a local 4.7B Ollama model in a fresh Git directory with no initial commit. Two setup attempts could not select the automatically discovered model. Selecting the same model through an explicit loopback provider resolved that problem. No hosted subscription was used.

1. The first successful CLI turn read the unchanged CSV and created a Markdown report in about 92 seconds. It gave North 63, South 44 and combined 107. It described the revenue difference of 19 as units.
2. A second process resumed the same conversation. The operator requested five units for South and asked the model to distinguish counts from revenue. Two edits in one turn took about 10 seconds. The file showed North 63, South 55, combined 118, increase 11, and the correct differences of two items and eight in revenue.
3. The operator reopened the session in the [interactive terminal](https://opencode.ai/docs/cli/tui/) and used Undo. The file matched the first version by SHA-256. After exiting and reopening, the terminal still showed the reverted turn. Redo restored the exact second version.
4. Undoing both turns removed the generated report. One Redo brought back the final version. The CSV and control note retained their starting hashes. No external action was tested.

**A manual edit after the agent finished.** The operator appended a sentence directly to version two and reopened the terminal. Undo removed that sentence along with the agent's revision. Redo restored the exact manually edited file. Save a copy before undoing work that also contains a manual change.

For the Nerva comparison we supplied those same file bytes to the [file checkpoint implementation](../../agents/core/file_checkpoint_history.py) on Windows and Linux. The harness wrote version two through the approved file tool and reopened the history in a fresh process. Without a manual change, restore reproduced version one and retained the exact second version in the undo snapshot. With the added sentence, planning and restoring both returned `changed_since_checkpoint` and the manually edited bytes stayed intact. Both inputs stayed unchanged. Windows initially refused an abbreviated temporary path as outside the configured root. The rerun used the full resolved path. This checks the ordinary file restore operation directly. It does not exercise a forced restore or the HUD. [Regression](../../tests/test_h011_file_checkpoint_restore.py)

Workshop restores a selected saved version as another version. In this terminal trial, undo operated on the conversation turn, including both file edits in that turn. A reviewer who wants the intermediate file should save it before another edit.

### Continuing an OpenCode review on a second platform

A fresh Windows profile imported the OpenCode Desktop v2.4.2 session from Linux. We copied the incorrect 192-byte Markdown file, CSV and control note separately and verified the three starting hashes. The session did not include the unsent North comment. The reviewer copied that comment into a new prompt and requested an edit in the new project using relative paths.

The first read still used the old Linux path and failed. The agent located the report, read it and made one edit. The CLI returned after 21.66 s. North had 7 units, the combined count was 12 and North led by value. A separate request added the change from 107 to 118 in 5.02 s. After restarting the server, a fresh export of the same session contained 16 entries including the five original identifiers and message texts, in order. The saved report included the correct table, conclusion and +11 change. Both inputs retained their original hashes.

These timings measure each CLI invocation with the local 4.7B model available. They exclude manual copying, import, server startup and time spent reviewing. Two earlier attempts in a clean Linux CLI environment could import but returned `provider.no-route` before any edit. In the working Windows configuration the persistent server's first model listing was empty. Its second listing included the model. [OpenCode model discovery](https://opencode.ai/docs/models/) describes the background refresh. The cause of the Linux result remains unresolved.

### Continuing the review in a fresh Workshop profile

Both trials started from the same incorrect 192-byte Markdown file, CSV and control note, verified by hash. Each used the local 4.7B model. The operator supplied the scenario of five South units while the original CSV still showed four. The two tools received different instructions and transferred different context. Times below exclude profile setup, transfer and human review.

| Question | OpenCode Desktop to Windows CLI | Workshop to a second local hub |
|---|---|---|
| What arrived? | Five session entries, including tool history. The operator copied the project files and re-entered the unsent line comment. | One 2,009-byte board included two report versions, the open comment and anchor, a CSV excerpt and the control note. Imported objects got new identifiers. The source became a snapshot and authorship was marked unverified. |
| What went wrong? | The first read used the old machine path. The agent found the file and edited it, but omitted the monetary change. | The first proposal reverted South to four units and the total to 107. The operator accepted only the correct conclusion. |
| What finished the report? | Two edits took 21.66 s and 5.02 s. The second prompt requested the missing change. | Two proposals took 12.02 s and 7.95 s. The operator approved the three remaining corrections in the second proposal. |
| What survived reopening? | The report and continued session, with the original entries intact. | Four report versions, the comment and the source snapshot. The hub exported the corrected board again and inspected the 4,228-byte package. |

Both final reports gave North 7 units, South 5, combined value 118, an increase of 11 from 107 and North as the larger region. The inputs retained their hashes. In Workshop the version receipts referred to the imported comment and source. The portable board contains saved review material. The original OpenCode conversation and a live connection to the CSV were outside the transfer.

The Workshop run exercised mounted HTTP routes with a simulated reviewer. Earlier Chrome tests covered the import interface separately. This comparison supports preserving the review comment, identifying a source snapshot and accepting individual changes. It does not measure performance with two people or establish a general speed ranking. [Portable format](../../agents/core/workshop_handoff.py)

### Correcting the same report in Nerva

On December 3 the packaged Workshop in Chrome received the exact 192-byte erroneous Markdown report from the OpenCode trial. The fixture attached the CSV, used the original task as the board goal and kept a second note as a control. A reviewer entered the same line-five comment. Both apps used the same local 4.7B model. OpenCode had the earlier conversation and file tools. Nerva worked from the board and attached source. These are individual observations with different context and timing boundaries.

| Check | Nerva Workshop | OpenCode Desktop |
|---|---|---|
| First comment | The original Workshop prompt proposed North 567, combined 622 and new architecture prose in 10.39 s. Rejecting it preserved v1. | Sending the saved draft corrected the three lines directly in the file. |
| Same comment after the Workshop fix | The proposal corrected North to 7 units, the combined count to 12 and the larger region to North in 7.98 s. Review showed three separate changes. Accepting them created v2. | The same three corrections were present in the saved file. |
| Missing change from 107 to 118 | A second comment produced a one-line proposal in 7.98 s. Acceptance created v3. The Markdown export included the increase of 11. | A second request added the increase of 11 to the file. |
| Recovery after restart | Selecting v2, v1 and v3 created v4, v5 and v6 respectively. After each reload the card text matched the selected version exactly. Both comments stayed open. | Two undos recovered the intermediate and starting files. One redo recovered the finished file. |

The Workshop change limits the drafting preset while comments are open. It asks the model to preserve the format and check related calculations against the sources and goal. The test verified that neither proposal changed a saved version before acceptance. The CSV excerpt and control note stayed unchanged throughout. Times measure submission to proposal response. Review time is excluded. A human still needs to check the saved result against the original request. [Prompt and receipts](../../agents/core/workshop_studio.py) · [Regression](../../tests/test_workshop_studio.py)

### Scheduled reports across clients

A daily UTC schedule ran once in a disposable Workspace. A member received an unread notification for its completed report and opened it from a second signed-in Chrome context. The notification opened the exact run, which showed one source citation. The member downloaded the 845-byte Markdown export. After refreshing in the first context, the same notification was marked read and the export was byte-identical (SHA-256 `10164d09be63e54fee86faa1b99625cbe2d55287329dc3f538b4c497a41fce75`). The report used a locally installed model. Workspace Reports and the owner Jobs console have separate run stores and interfaces. [Report notifications](../../agents/core/workspace/reports.py) · [Run view](../../frontend/src/workspace/pages/reports/RunView.tsx)

In the initial trial, the member uploaded the exact export as a new document and asked a separate Workspace chat for the regional totals. A generic local 27B model returned North 63, South 44 and total 107 in 95 s, citing the uploaded document. The other browser reopened the same saved answer. The scheduled report completed 82 s after creation. Its notification and export required one run. Transferring the result to chat required a manual download and upload followed by creation of a separate conversation.

On December 3, a two-browser regression on the packaged Workspace app opened a completed run directly in a new private chat. Opening it created zero messages. One question produced a stored reply with a citation to the exact run. Its drawer offered the original run and Markdown download. The same member signed in to a second browser, clicked Continue on the run and saw the same conversation and both messages. This test used the real hub and a deterministic model server. [Browser test](../../frontend/e2e/workspace-journey.spec.ts) · [Access and retention tests](../../tests/test_workspace_report_conversations.py)

A separate live trial reopened the earlier scheduled result in a copy of the synthetic workspace. Two independent Chrome processes signed in as the same reader. Continue opened one empty chat. One local model turn returned North **63** and South **44**, with one citation to the saved run. The second browser reopened both messages and the identical visible answer. The trial took **101.41 s** including sign-in and made zero external browser requests. The reader reached the saved answer without uploading the file or scheduling another run.

The December 3 candidate adds **Schedule a report** to an existing Workspace conversation. Its owner writes the instructions and chooses documents. With no selection, all eligible department and company documents are in scope. The scheduler never reads the private transcript. Continue returns the owner to the same conversation with a named, numbered result. Other readers can still start a private chat for the run. Each question carries its own selection, so two tabs can reference different editions. Removing the selection leaves the saved conversation intact. Moving the report to another department or deleting the original chat disconnects the return link.

The [Windows Workspace tests](../../tests/test_workspace_report_conversations.py) covered migration, separate editions and access changes. After adding direct report generation, 1,785 Windows Workspace Python cases passed and 57 skipped. After extending direct output to questions about a report, all 143 focused cases passed. This is a desktop Workspace change. The frozen mobile client has no corresponding control.

On the final packaged layout the selected edition and its removal control stayed visible beside the composer at 390 × 780. After a page reload the second browser sent a question, opened the same conversation and displayed a citation to the run. Clearing the selection restored ordinary questions. The first browser retained the earlier messages, saw the two new messages and observed the read state. The schedule produced one run. All 35 Chromium cases passed in 5.8 minutes after the test-server fix below.

A previous run of all 35 Chromium cases passed the scheduled handoff on the packaged UI with a scripted local model. A later narrow-screen rerun exposed an intermittent Windows failure in the test mail server. Its polling reader could briefly hold a state file open during replacement (WinError 5). A separate read-lock reproducer failed before the fix. Both test servers now use the same bounded atomic replacement. Releasing a temporary lock published the complete new state. Holding the lock through all attempts raised the error and preserved the previous state. [Shared test helper](../../frontend/e2e/support/workspace_state.py)

#### A real local model, one schedule and two clients

A fresh Workspace indexed four synthetic CSV rows, North 27 + 36 and South 18 + 26. An ordinary chat answered in 84.8 s with a document citation. Two independent Chrome clients then used the same private conversation and the same report instructions. The model was local Ollama `qwen3.6:27b`. Times below measure individual generations, excluding the wait for the scheduler.

| Attempt | Result |
|---|---|
| Original report | Failed after 247.7 s with `thinking_exhausted`. No report content was published. |
| Diagnostic retry | A temporary loopback adapter set `think: false`. The second scheduled edition completed in 47.6 s and a follow-up in 8.5 s. The adapter was then stopped. |
| Native report | With direct output supported by the selected model, the third scheduled edition completed in 27.2 s. It gave North 63 and South 44 with a CSV citation. The other client opened the unread notification, marked it read and continued in the original conversation with edition three selected. |
| First native follow-up | Failed after 142.3 s with `model_unavailable`. The saved message did not identify a more specific cause. |
| Native follow-up after the change | After restarting the hub, the same question against edition three completed in 28.6 s. The answer gave 63 and 44 and cited both the report and the CSV. The first client saw all eight messages and the read notification. Clearing the edition worked. |

Workspace now requests direct output for a report or a question with a report among its current sources when native local Ollama confirms support. Ordinary questions keep their default. Each attempt sent one generation request. The retries above were deliberate test actions. This is a functional trial across development revisions. It establishes neither a speedup estimate nor equivalence with the Hermes Inbox. [Model tests](../../tests/test_workspace_llm.py) · [Report selection tests](../../tests/test_workspace_report_conversations.py)

The earlier Windows Workspace browser journey passed all 32 cases in 3.4 minutes. It also exposed a recovery issue during development. A successful answer could arrive while the first model availability check was still pending, leaving the header reporting an outage. Completing an answer now refreshes availability, and a late response to an earlier check cannot overwrite the newer result. The browser case stopped and restarted the model server and verified that the header recovered without reloading the page. [Recovery regression](../../frontend/src/workspace/pages/reports/reports-round4.test.tsx)

In the owner Jobs HUD, a one-time morning brief with history-only delivery produced one saved run. Before repair, both the per-job and cross-job history rendered the first 140 UTF-16 code units of its 859-unit summary and hid the remaining 719. After the repair two independent Chrome contexts used Enter to expand the same run in the respective history views. Both displayed the exact recorded text including the final line. Opening the history or its disclosure made zero POST requests and the run count remained one. The native mobile client is frozen. [Jobs HUD](../../frontend/src/panels/jobs.tsx) · [History regressions](../../frontend/src/panels/jobs.test.tsx)

That first brief also exposed a false financial alert. With no bank connected, the balance plugin returned marked example data. The finance watcher had treated its demo balances and runway as live readings. The fix excludes degraded sources independently and preserves valid low-balance readings when runway is unknown. A fresh profile then generated five ordinary system-monitor alerts, zero finance alerts and zero finance recoveries. Its morning brief fired once at its scheduled time, with delivery limited to run history. The saved 325-unit summary contained none of the mock account or amount markers. The two regression cases failed before the change. All 31 focused watcher, settings and balance tests passed after it. [Finance watcher](../../agents/core/autonomy/watchers.py) · [Watcher regressions](../../tests/test_event_watchers.py)

### Vault note capture with path masking

The vault status and graph already hid host paths when masking was enabled. Saving a note from the HUD still returned its absolute path in the receipt. The shared capture function now returns the vault-relative note name in that mode, including saves that defer reindexing. A new synthetic note passed through each of two fresh Windows hubs over HTTP. With masking on, the status, capture receipt and graph contained no absolute vault root. The note was saved once, and its receipt named `Journal/Inbox/Mask Proof.md`. With masking off, a separate hub saved one note and returned its full path. The current HUD consumes the same receipt and can display either form. The 69 relevant Windows tests passed with masking enabled in the starting environment. Both test services were stopped. [Capture implementation](../../apps/jarvis-os/server.py) · [Receipt and graph regression](../../tests/test_jarvis_os_scoped_inbox.py)

### PDF page citations after reindex

On December 3, a two-page, 200 dpi image-only PDF went through the normal Windows Workspace upload and WinRT OCR path. Its first page had a 31-word English inventory note containing “Quartz”. Its second page had two lists, one per column, with 20 words including “Velvet”. Both pages had zero extractable text. The expected reading order ran down the left column and then down the right. All 51 words matched the authored reference after case folding and tokenization. On Linux, the owned PDFium/Tesseract worker read the same PDF in 1.57 s. It matched 31/31 words on page 1 and 20/20 in column order on page 2. Scoring the same page against a row-by-row ordering gave 16 word errors out of 20. Linux search returned “Velvet” on page 2 and zero hits in the other department. This fixture measures clean printed English and one two-column layout.

On the integrated baseline, upload took 4.05 s. A search for either word found the same chunk. Asking about “Velvet” yielded a citation to page 1 and an excerpt starting with the Quartz note. On the local candidate, reindexing the retained original took 3.84 s. It produced two chunks. “Quartz” led to page 1 and “Velvet” to page 2. Streaming and reopening a new answer both gave page 2 with an excerpt from that page alone. A fresh upload produced the same two page labels. A new report retrieved the dispatch notes and exported its citation as “p. 2” in both Markdown and HTML. The original download matched the uploaded bytes. A user from another department could open neither the original nor the private answer.

Chrome reopened both saved answers in the packaged Workspace UI. The older source drawer showed *pagina 1*. The new one showed *pagina 2* and the dispatch notes. A deterministic answer generator was used to keep the wording constant across the two runs. For an existing document, use **Reindex** in Documents and ask the question again. Historical answers and reports keep the citations they originally recorded. The local Linux Workspace suite recorded 1,822 passes and five skips. On Windows, the document and chunking regressions passed all 93 cases. Adjacent OCR, retrieval and assistant suites recorded 146 passes and 31 skips. [Indexing](../../agents/core/workspace/documents.py) · [Page, overlap and preview regressions](../../tests/test_workspace_pdf_page_index.py)

### Compact and grouped order tables

Ten image-only A4 PDFs held the same six synthetic order lines, once at 300 dpi and once at 110 dpi for each layout. We compared identical file hashes across runs. A row passed when exactly one line began with the product name (ignoring case) and ended with its exact quantity, price and total in order. The optional color column was excluded from the score. Each cell below shows correct rows before and after the change, out of six.

| Layout | Windows 300 dpi | Linux 300 dpi | Windows 110 dpi | Linux 110 dpi |
|---|---:|---:|---:|---:|
| Regular | 6 → 6 | 0 → 6 | 4 → 4 | 4 → 4 |
| Two office groups | 6 → 6 | 0 → 6 | 4 → 4 | 5 → 5 |
| Compact lines | 0 → 6 | 0 → 6 | 0 → 2 | 5 → 5 |
| Right-aligned amounts | 0 → 6 | 0 → 6 | 0 → 3 | 4 → 4 |
| Optional color, two empty cells | 0 → 6 | 0 → 6 | 0 → 3 | 4 → 4 |
| **Total out of 30** | **12 → 30** | **0 → 30** | **8 → 16** | **22 → 22** |

The reference order was Paper (12 × 2.35 = 28.20), Binder (3 × 19.90 = 59.70), Marker (5 × 7.40 = 37.00), Folder (8 × 3.15 = 25.20), Labels (6 × 4.25 = 25.50) and Ruler (4 × 2.80 = 11.20). The total was 186.80. At 300 dpi the page was 2,480 × 3,508 pixels with 43-pixel Arial text. Row spacing was 118 pixels, reduced to 58 in the compact version. The grouped layout put the first three products under East office and the rest under West office. The optional colors in order were Red, empty, Blue, Green, empty and Black. The 110 dpi copies used the same physical dimensions. Each PDF contained one raster page with no searchable text.

Windows WinRT now matches either edge of a recognized cell, keeps the column headings ahead of the office groups and shows gaps in partially filled tables. The clear scan illustrates why gaps still need inspection. WinRT missed the word *Green* and left that field empty. With both resolutions, the group names remained above their respective products. The extracted page numbers and text were identical before and after on five controls covering the two-page ledger, two archival scans and both Romanian invoice resolutions.

Linux used Tesseract 5.3.0 in English. On these clear scans the default layout read down columns and missed the quantities. A second local pass with page segmentation mode 4 recovered them. Workspace limits that attempt to half the remaining page time. An initial comparison of token counts accepted swapped colors and swapped headings in two synthetic counterexamples. The revised check reconstructs the first reading from the proposed rows, including the order of the column headings, the recognized values and the surrounding text. Both swaps now retain the original reading. All ten measured outputs were unchanged by this stricter check. It can accept a newly read numeric column with its heading. The first reading cannot independently confirm these additional numbers or determine where a missing color belonged. All five low-resolution Linux outputs remained identical.

On each OS a separate HTTP trial uploaded all ten files with OCR disabled, confirmed the expected `no_text` result and reindexed the retained originals with local OCR enabled in the test profile. All ten reindexes passed on each OS. A search for *Binder* returned page one with the measured extraction. The other department returned zero hits. Downloads matched every original byte for byte. The five control documents also retained their exact page numbers and text on Linux. The Linux runs used disposable offline containers with PDFium and English Tesseract data.

These are searchable passages. Verify against the retained original before using the figures. Small decimal points still disappeared on both systems. The layouts cover full-width group headings and single-line cells. The [wrapped description trial](#orders-with-wrapped-descriptions) covers a second printed line. Arbitrary merged cells, other languages and native macOS still need evidence. [Extraction](../../agents/core/workspace/extract.py) · [Windows cases](../../tests/test_workspace_windows_ocr_job.py) · [Tesseract cases](../../tests/test_workspace_ocr.py)

### Romanian invoice fields and empty cells

In the initial December 3 trial the Windows and Linux Workspace extractors read the same two image-only PDFs, with matching file hashes across systems. Windows used WinRT with English fallback. Linux used PDFium and English Tesseract. Neither trial measures a Romanian language pack.

| Exact matches | Windows 300 dpi | Windows 110 dpi | Linux 300 dpi | Linux 110 dpi |
|---|---:|---:|---:|---:|
| Product codes present | 3/4 | 3/4 | 4/4 | 4/4 |
| Unit prices present | 4/4 | 4/4 | 4/4 | 4/4 |
| Line totals present | 4/4 | 1/4 | 4/4 | 4/4 |
| Grand total | 1/1 | 0/1 | 1/1 | 1/1 |
| Quantity, price and amount together on the right product row | 4/4 | 1/4 | 0/4 | 0/4 |
| Explicit empty cells at the two intended color positions | 2/2 | 2/2 | 0/2 | 0/2 |
| Words retaining the expected accents | 0/7 | 0/7 | 0/7 | 0/7 |

The first four scores count visible strings anywhere on the page. The next two require a recoverable row. Linux separated amounts into vertical lists and omitted the quantities. Its output had no explicit blank-cell markers. At 300 dpi Windows preserved both intentional blanks but dropped the product name Șervețele, creating a false blank. At 110 dpi it read `28,20` as `2820` and the page total `150,10` as `15030`. Check the page before reusing a quantity, price or code. Filling in a missing decimal or product from arithmetic alone can conceal a recognition error.

To reproduce the layout, use a 2,480 × 3,508 white page, black 43 px Arial, and bold headings. Place “Factură sintetică NWS-10” at (140,180), “Data 03.12.2026” at (140,290) and the six headings at y=500, x=140, 560, 1250, 1660, 1850 and 2130. Start with the bold group title “Birou Est” at y=600 and change to “Birou Vest” before row three. Advance 84 px after each group title and 76 px after each row.

| Cod | Produs | Culoare | Cant. | Preț | Total |
|---|---|---|---:|---:|---:|
| SKU-01 | Hârtie A4 | Roșu | 12 | 2,35 | 28,20 |
| CT-02 | Șervețele | | 3 | 19,90 | 59,70 |
| MN-03 | Mănuși nitril | Albastru | 5 | 7,40 | 37,00 |
| DS-04 | Dosare | | 8 | 3,15 | 25,20 |

Place the bold total 100 px below the next row position. Save the original as a 300 dpi raster PDF. Downsample the original image with Lanczos to 909 × 1,286 and save at 110 dpi. Run each through Workspace PDF extraction with OCR and the extraction child enabled. Keep punctuation and accents in the comparison.

#### Recovering invoice rows with a final total

On the same two PDFs, the updated Linux extractor kept all four codes, quantities, unit prices and amounts on their correct rows at both resolutions. It preserved both empty color cells and the grand total. Previously neither resolution yielded a complete row. The ten English order scans retained identical text and page numbers in a paired run. Five other control documents matched their earlier Linux output.

A final total can leave one more number in the last column than in the preceding columns. On that pattern, Workspace can compare Tesseract's word positions with two further layouts. The original words must still match in place and both layouts must agree. Only aligned data rows can gain fields. The extractor keeps the original reading on disagreement or insufficient time for the optional passes. It never calculates a missing price. The two layouts use the same recognizer and can agree on a mistake.

| Local language data | 300 dpi | 110 dpi |
|---|---|---|
| English, exact accented words | 0/7 | 0/7 |
| Romanian, exact accented words | 5/7 | 6/7 |
| English, one extraction before → after | 1.09 → 2.25 s | 1.05 → 2.28 s |

The isolated Romanian trial used [Tesseract fast Romanian data](https://github.com/tesseract-ocr/tessdata_fast/blob/main/ron.traineddata) (Git blob `04cd2bc7b471431354e9446e973f3472f442e189`). Each run took about 2.2 s. The remaining differences were cedilla and comma-below spellings. All seven words matched when treating those forms as equivalent. This test installed nothing in the application.

For both languages and resolutions, uploading with OCR off returned `no_text`. After enabling local OCR and reindexing the retained original, the product search found page one with the measured table. A second department found no match and downloads matched the input bytes. The Windows follow-up below uses those same PDFs. The [wrapped description trial](#orders-with-wrapped-descriptions) adds a separate layout. Native macOS still needs a run.

#### Windows invoice verification at different render sizes

The built-in WinRT reader now checks whether its line boxes preserve the original words and punctuation before rearranging a table. One missing leading code may remain blank when at least two other numeric rows anchor the columns.

For a single aligned table with quantities and decimal amounts, damaged amounts or blank descriptions can trigger two smaller readings. The reader keeps the first result when it cannot match the grids. A replacement amount must appear in both readings. The original digits must survive, and quantity times price must match the recognized line amount. A separate damaged total also needs a matching printed label, close digits, two agreeing readings and the exact sum. Arithmetic only rejects candidates. The same recognizer can repeat a mistake. Optional work shares ten seconds across the document inside the existing page and document limits.

| Native Windows 11, English WinRT | Before | After |
|---|---:|---:|
| Four-product invoice, correct numeric rows at 110 dpi | 1/4 | 4/4 |
| Same invoice at 300 dpi | 4/4 | 4/4 |
| Exact printed grand totals across those two PDFs | 1/2 | 2/2 |
| Five earlier order layouts, correct rows at 110 dpi | 16/30 | 27/30 |
| Same orders at 300 dpi | 30/30 | 30/30 |
| Six additional receipt scans, correct numeric rows beside the product | 8/30 | 26/30 |

Both original invoice scans kept the two intended blank cells. The missing product returned as `Servetele`. The first product code and Romanian accents still need checking. One paired extraction took 2.59 → 4.76 seconds at 110 dpi and 2.41 → 4.86 seconds at 300 dpi. The five earlier control documents retained identical page text and numbers. Some order footers still lost punctuation.

For the additional receipts, print Tape (7 × 1.85), Paper (3 × 13.60), Clips (9 × 4.75), Labels (5 × 2.30) and Folders (2 × 8.45). Use six columns for code, item, optional finish, quantity, price and amount. Leave the finish blank on Paper and Labels. Use 46 px Arial on a 2,480 × 3,508 page, 94 px row spacing and columns at x = 160, 580, 1090, 1530, 1800 and 2100. Render at 110, 200 and 300 dpi. The comma version prints the correct total `124,90`. The dot version deliberately prints `121.90`. All six extractions preserved the printed total, including all three discrepancies. Some prices and codes remained blank. These synthetic fixtures guided development and do not estimate accuracy on other invoices.

Eight Workspace API trials started with OCR disabled, reindexed the retained PDFs with OCR enabled, retrieved page one in the owning department, found no match in a second department and downloaded byte-identical originals. The Windows extraction and document suites passed 243 tests with 32 skips. After strengthening the ambiguous column test, all 39 Windows Job cases passed again. The focused Linux integration run passed 1,004 tests with 20 skips. Repeating the 17 earlier Linux extractions on identical input bytes preserved every page number and extracted string.

### Romanian invoice scans

The fixture was a synthetic A4 invoice with five columns for SKU, product, quantity, unit price and line total. Two image-only copies at 300 and 110 dpi contained the same three rows. The numeric reference was `12 × 2,35 = 28,20`, `3 × 19,90 = 59,70` and `5 × 7,40 = 37,00`, with a grand total of `124,90`. A row scored only when its three numbers appeared together in order on one extracted line. Identifier and spelling scores were independent.

| Extractor and language | Resolution | Numeric rows | Exact amounts | Exact SKUs | Exact product names | Exact words with diacritics |
|---|---|---|---|---|---|---|
| Windows WinRT, English fallback | 300 dpi | 3/3 | 7/7 | 1/3 | 0/3 | 0/12 |
| Windows WinRT, English fallback | 110 dpi | 3/3 | 7/7 | 2/3 | 0/3 | 0/12 |
| Linux Tesseract, English | Both | 3/3 each | 7/7 | 3/3 | 0/3 | 0/12 |
| Linux Tesseract, Romanian | Both | 3/3 each | 7/7 | 3/3 | 3/3 | 11/12 |

Before the Windows fix, the index contained all seven amounts on both scans but read each column in succession, scoring 0/3 rows. The WinRT path now uses line positions for aligned numeric tables. After **Reindex**, Workspace search returned all three numeric rows on page one for each scan. The original files downloaded byte for byte and the other department returned zero hits. A two-column inventory, the printed Yellowstone Act page and the high-resolution typewritten page below retained their previous word order after whitespace normalization. The Windows test host had only English recognizers. Verify the text of identifiers and product names against the original. [Extractor](../../agents/core/workspace/extract.py) · [Windows regressions](../../tests/test_workspace_windows_ocr_job.py)

The four offline Linux runs used Tesseract 5.3.0, pypdfium2 5.15.2 and pytesseract 0.3.13. With Romanian language data, the one remaining spelling difference was the cedilla in `Preţ` where the source used the comma below in `Preț`. These scores cover one layout. Extraction returns searchable text. The [order table trial](#compact-and-grouped-order-tables) covers closely spaced rows and group headings. More languages and native macOS still need independent evidence. [Language selection](../FLAGS.md#nerva_workspace_ocr--nerva_workspace_ocr_lang)

### Typewritten archival OCR

Both Nerva OCR workers read the same two image-only PDFs of page one of Executive Order 9066. The scorer matched all 186 normalized body words from the National Archives transcript against the best contiguous span of each OCR result. This lets a page header fall outside the scored passage. The second run reproduced the earlier Windows scores from the saved text. [National Archives scan and transcript](https://www.archives.gov/milestone-documents/executive-order-9066) · [Higher-resolution NARA-contributed scan](https://commons.wikimedia.org/wiki/File:Executive_Order_9066-_Authorizing_the_Secretary_of_War_to_Prescribe_Military_Areas_-_DPLA_-_fdb1c83b521c0554baddadf611bade67_%28page_1%29.jpg)

| Source resolution | Windows WinRT word errors | Linux Tesseract 5.3.0 word errors |
|---|---|---|
| 500 × 776 | 170 / 186 (91.4%) | 186 / 186 (100.0%) in 0.92 s |
| 2,046 × 3,150 | 38 / 186 (20.4%) in 3.77 s | 6 / 186 (3.23%) in 2.41 s |

Linux used PDFium 159.0.8149.0. Its low-resolution output contained 15 words and matched none of the reference. At the higher resolution it matched 180 body words exactly. Windows retained “United States” but misread letters and reordered words across a line break. Both input PDFs retained their original hashes. The results cover one typewritten page at two resolutions.

### Local image generation and review

On December 3, a private Nerva hub on Windows proposed a red apple image through `/api/media/generate`. A synthetic owner approved that task through the normal Decision Inbox endpoint. The worker called a local CPU-only ComfyUI instance with the official SSD-1B checkpoint. Six sampling steps at 256 × 256 took 29.74 s in the engine. The PNG depicts a stylized red apple-shaped subject against a reflective striped background. The prompt had requested a plain white table. [ComfyUI](https://github.com/Comfy-Org/ComfyUI/tree/82994d9) · [SSD-1B checkpoint](https://huggingface.co/segmind/SSD-1B/blob/main/SSD-1B-A1111.safetensors)

The unauthenticated artifact request returned 401. An authenticated request returned the 72,722-byte PNG with SHA-256 `9b5a3a48c60cc2df6ed03cb266771eafc79d3a4fa471268b713a80ebe03770f1`. The packaged Images panel opened the existing task, rendered the PNG at its native dimensions and used its opaque artifact ID when the operator selected **Edit this image**. The private runtime used an already available PyTorch image. No hub runtime dependency was added.

The packaged Images panel then proposed changing that same red apple to bright green, preserving its shape and composition, with one reference at 70% change strength. The first Decision Inbox preview incorrectly showed 512 × 512 and omitted both reference and strength. After the repair, the same pending task displayed the source ID, first-reference size, 20 steps and 70%. The operator confirmed that task once in the HUD. The 20-step CPU edit took 44.14 s in ComfyUI. Its new 256 × 256 PNG contained 81,403 bytes. The authenticated source download still matched the original hash. The two images retain a centered apple-like subject, but its silhouette shifted, its center remained magenta and the background stripes turned green. In the central 128 × 128 crop, green-dominant pixels rose from 312 to 1,781 and red-dominant pixels rose from 6,165 to 6,993. A color counted as dominant if its channel exceeded each other channel by 25%. The workflow completed, while the specific recoloring and composition request only partly succeeded. [Decision preview regressions](../../frontend/src/test/decision-inbox-panel.test.tsx)

## Visual workspace comparisons

| Task in the packaged Nerva UI | Result | Remaining peer trial |
|---|---|---|
| Change an upstream source and check downstream results | A local model produced a table and chart with North 63 and South 44 in 15.70 s. Replacing the CSV flagged that revision for review. A second generation took 12.52 s and returned North 63 and South 55. After reload the first chart kept its original values, only the first card carried the warning, and the control note remained untouched. | Run the same change through a connected Miro flow and count manual transfers and unintended updates. |
| Point to a specific rendered control | At 390 px a keyboard user chose the South button from two controls labelled Add. Selecting it left both counters unchanged. Saving created v2 with only the South label changed. After reload each button incremented its original region. Restoring v1 as v3 recovered both original controls. The control note stayed byte-identical. [Browser test](../../frontend/e2e/workshop-local-acceptance.spec.ts) | Repeat against Figma Make's in-preview editor. |
| Trace one node to its supporting rule | A physical local model changed only reviewer node A2 using Rule R-2. The initial renderer duplicated A2 when the model used Mermaid's double-parenthesis syntax. The corrected renderer displayed exactly A1, A2 and Z. Mouse, Enter and Space selected the intended nodes. A packaged replay opened R-2 inside its three-rule file. After replacement and reload, the old quote stayed available and the current file opened without an obsolete highlight. [Renderer](../../frontend/src/workshop-studio/SvgDiagramRenderer.tsx) · [Citation reader](../../frontend/src/workshop-studio/WorkshopSources.tsx) | Ask the same question from a Gemini Notebook map node. The packaged Nerva replay reused the earlier physical model result. |

## December 3 report and chat verification

The offline Linux run on archive `4da983ce55270e8c80067e9bcef83acc9f856dda282b2db2e717a40003d8782a` passed **37,396**, skipped **167** and recorded **zero failures and errors** in 1,675 seconds. The resulting 37,563 JUnit cases matched the tracked count. All 23 Nerva area suites in the Hermes verifier passed against that report. This verifies Nerva's own contracts. The upstream Hermes Inbox comparison remains open.

The frontend JSON reported 5,092 passes. After moving the selected edition beside the composer, all 103 focused assistant and report tests passed, both TypeScript checks passed and the packaged Chromium suite passed all 35 cases. The later native Ollama changes were verified with the Python suites and [two real browser clients](#a-real-local-model-one-schedule-and-two-clients). Windows ran the Workspace subset and focused follow-ups described above. Its last full comparison below covers an earlier archive. Hosted checks remain outstanding.

## Windows release checks

### Order table release checks

**December 3 result.** Both systems used the archive beginning `97b35d6e` identified below. The only subsequent test change was the webhook assertion and fixture described at the end of this section. Documentation was updated after the runs.

| Backend | Passed | Skipped | Failed | How counted |
|---|---:|---:|---:|---|
| Linux | 37,388 | 167 | 0 | One complete run as an unprivileged user, eight workers, no external network. The JUnit count matched all 37,555 tracked cases. All 23 local Hermes groups passed. |
| Windows | 36,584 | 846 | 125 | Latest result for each of 37,555 distinct identifiers across four reports. Every remaining failure belongs to the known symbolic-link group. |

Windows needs a runner that can create symbolic links. Of the 125 failures, 123 reported missing privilege directly and two expected a link that had not been created. No cases were removed from the suite. WP-01 also needs all six hosted jobs to pass on one integrated revision. The Hermes groups exercise Nerva locally. The [peer trials](#which-field-workflows-ran-on-each-peer) measure a separate question.

#### How the results changed

Two interim Linux runs stopped when the OCR changes superseded their source. The next archive included both OCR fixes and the stricter check on column order. One Linux worker exited during the journal compaction test. The controller stopped receiving reports at 99% and was interrupted. Its partial JUnit contained 37,368 passes, 167 skips and one worker error. The operating system did not report an out-of-memory kill. The exact cause of the worker exit remains unknown.

The [compaction test](../../tests/test_h443_review_trust.py) previously performed 1,100 revocations and admissions to accumulate obsolete entries. It now writes the history in one durable batch, reopens the store and uses real operations to cross the production threshold. The test checks the exact line counts before and after compaction and verifies the persisted state after another reopen. The isolated Linux test body took 7.79 s before and 0.14 s after. All 27 cases in the file passed on Windows. Production journal behavior is unchanged.

The next Linux run used the same 90-second test timeout as CI. It recorded all 37,555 cases, with 37,387 passes, 167 skips and one failure in the consent CLI fixture. The journal check passed. In a separate synthetic trial, setting the fixture's queue clock one millisecond behind its worker reproduced the same receipt refusal and missing task. A 90-second sample in the same container environment observed three backward wall-clock steps, the largest about 1.06 ms. The failing run did not record its two clock readings, so the cause is plausible and unconfirmed.

The [consent fixture](../../tests/test_h487_consent_runtime_integration.py) now gives the worker and queue the same clock based on elapsed monotonic time. The one-millisecond simulation passed after the change. Production receipt validation, expiration rules and [time-boundary tests](../../tests/test_task_mediation_evidence.py) are unchanged.

On Windows, archive `d0382b89ac4a6f1cb939595bb4d4b7544a6ecb21548bfe56efb5a7ce3e97db50` lost a worker during the retry-limit test. Its JUnit recorded 29,905 passes, 670 skips, 106 known link failures and one worker error. Another 6,873 collected cases had no result.

A probe reproduced unexpected hub startup in the [workflow limit tests](../../tests/test_workflow_limits.py). The mounted route now uses a scripted orchestrator and the fixture fails if it starts the hub. The accepted limit must return the expected member and final outputs. All 149 focused Windows cases passed, including a separate real startup and shutdown test. This confirms isolation without establishing why the worker exited.

The next archive, `8611038aced7daddf1fc28d4d61efc1385cf9b661d17aa2163e7ff2569413937`, includes the workflow fixture change. Linux recorded 37,378 passes, 167 skips, three failures and seven setup errors. One worker reported too many open files during repeated roster boots. Other failures involved SQLite opens and unavailable website policy. The run used a per-process soft limit of 1,024 descriptors.

In isolation the two affected files passed all 38 cases. Sampling before each roster case and at the next module showed as many as 248 descriptors open. With a limit of 128 the original tests had one failure and 32 errors. The [roster fixture](../../tests/test_agent_roster_routes.py) now registers cleanup for every hub it opens, including restart checks, and closes the real audit store it replaces. Closing the optional ledgers mattered. An intermediate version that left them open still had four unsuccessful cases at 128. With the final fixture all 38 passed at 128 and the largest sampled count was 50. These samples can miss peaks within a test. The change affects test teardown only. All 59 focused Windows cases passed, including shutdown and lifespan coverage.

Windows completed the same 37,555-case archive in one run with 36,582 passes, 846 skips and 127 failures. The 125 known symbolic-link cases remained. Two other cases failed under process contention. An initial serial retry was invalid because the local result recorder reopened its output in a spawned child. Both cases passed in a separate two-worker retry on unchanged source. This leaves 36,584 passes when counting the latest valid result per case.

Two changes followed that retry.

- The [extension store](../../agents/core/extensions/store_lock.py) now locks the first byte directly on Windows. Two concurrent creators could both see an empty file and attempt to write the first byte before locking. The second write could collide with the first lock. [Microsoft documents locking past the end of a file](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/locking?view=msvc-170). The [three-process test](../../tests/test_h079_extension_store_lock.py) checks mutual exclusion and that the empty file stays empty. The original failure hid the underlying OS error, so its specific cause remains unconfirmed.
- The [polling ownership test](../../tests/test_h083_polling_claims.py) now asks the interpreter holding the test claim to exit abruptly and verifies its exit code. On Windows, terminating a virtual environment launcher can leave the interpreter alive. The original test again saw a busy claim in a separate run. Product polling behavior is unchanged.

On the updated code all 141 focused cases passed on Linux. Windows recorded 126 passes, nine skips and six failures from the known symbolic-link group. Neither the host permissions nor the link tests changed.

With both concurrency changes, the two Windows tests passed ten consecutive paired runs. Before those changes, the Linux suite with only the roster fixture updated had already passed 37,388 cases with 167 skips. The eight workers retained the original soft limit of 1,024. Sampling at module boundaries and before roster cases observed at most 615 open descriptors. The local Hermes verifier passed all 23 areas.

The next archive, `97b35d6ec45d46526bd4383b954d59f5595788effd0e99426dffd62b4bc83245`, includes the roster and concurrency changes. The first Windows run lost a worker in the webhook delivery test. Its report contained 20,102 passes, 423 skips, 55 link failures and one worker error. Another 16,974 identifiers had no result. All 35 original webhook cases passed on retry with the local model endpoints directed to an unused loopback port.

A separate assertion exposed a weakness in that delivery test. Without a loaded model it accepted an unsuccessful turn because the route returned HTTP 200 and the expected target. The [revised test](../../tests/test_h10_8_webhooks.py) uses the existing recording agent, requires one delivery of the submitted text and checks the returned reply. All 35 cases passed separately on both systems after this test-only change. The reason for the earlier worker exit remains unknown.

The remaining Windows batch covered 16,948 additional identifiers. Four cases reported `WinError 10055` while Python created a local socket pair. All four passed in a single-worker retry. Counting the latest result for each identifier across the initial run, webhook retry, remaining batch and socket retry gives the Windows row above. Nine webhook identifiers and the four socket cases have multiple reports. No identifier is missing.

### December 3 native reruns

A six-worker run on the same archive as the successful 37,538-case Linux run stopped making progress at 99%. One worker had exited at 23%. Thread stacks showed all six remaining workers waiting for work while the controller waited for reports. The run was stopped without a JUnit report. Its progress percentage supplies no pass count.

Two route tests that lost workers in the older run started the real hub. A probe that refused application startup reproduced both dependencies. The status fixture started the hub four times for one test and contacted the local model service. Its call took 28.00 s in isolation. The revised tests exercise the mounted routes with their existing scripted orchestrators. With the same probe the status case took 0.10 s and the workflow case checked the actual crew and manager outputs. All 74 cases in the two files passed, as did the separate real startup and shutdown smoke test. These measurements do not establish why every earlier worker exited.

The following run saved individual outcomes as they arrived. It exposed the following issues outside the known Windows link cases.

- A reader closing a pipe could make a query command fail with Windows `EINVAL`. The shared output handler recognizes that error only while writing or flushing a pipe. A query error and a regular file error still propagate. [Output tests](../../tests/test_context_query_tools.py)
- One of 16 Chromium repetitions reported unsuccessful cleanup. A separate deterministic test reproduced two concurrent removals of one ownership record. The close path now coordinates that removal with the cleanup worker. All 16 browser repetitions passed after the change. The original failure did not identify the underlying OS error. [Concurrency regression](../../tests/test_browser_runtime.py)
- The native callback test now waits for the dispatched work to finish. [Polling test](../../tests/test_pending_input_native_transport.py)
- The vault quota test now waits for both child processes to initialize before releasing the writes together. It drains their results and collects both processes even on failure. [Quota test](../../tests/test_vault_hardening.py)
- Several cross-process checks spent their operation deadline starting Python on a busy Windows host. The delivery, singleton, settings, custom endpoint and extension lock fixtures now separate worker readiness from the operation under test. The lock test releases all three contenders together.
- In the web clarification test a 2.3 s pause between invalid form submissions reproduced an early stream timeout and a 404 on cancellation. Starting the response deadline after cancellation preserved the question. The delayed trial and all 12 web cases passed. [Web form test](../../tests/test_pending_input_web.py)
- Two delivery records with the same timestamp could appear in the wrong order. A fixed-clock regression reproduced the old result. The ledger now breaks ties by insertion order when selecting recent records and pruning older ones. [Receipt regression](../../tests/test_h081_receipt_snapshot.py)

The archived Windows run (`2487a642b905bc3d2120b50467abe6c24a0b5a7f8901499ec5b4b33e373ba4f3`) recorded all 37,538 collected IDs once. Of these, 36,556 passed, 846 skipped and 136 failed. The same 125 link-dependent tests failed as in the earlier replay. The fixes above address the other 11.

The next Linux run recorded 37,382 passes, 167 skips and one failed restore test. The supervisor restarted, but the new process found no settings table. In a separate reproduction, a backup taken during the first uncommitted schema transaction passed SQLite integrity checks with no tables in the root settings database. The original failed archive was unavailable. Verification now rejects that specific empty state before staging a restore. It still accepts empty optional databases and does not validate every application schema. The coordinator test waits for committed settings before taking its backup. [Backup checks](../../agents/core/backup.py) · [Reproduction](../../tests/test_backup_h010_review3.py)

### December 3 comparison on the same source archive

Archive SHA-256 `7c7db851100fb3533f0075a90d7ce331cfd8941e64e38180e3779c0dbc7f0b9a` includes the restore check and Workshop review changes. The offline Linux run passed 37,384 cases and skipped 167, with zero failures or errors. The 37,551 JUnit cases matched the tracked backend count. All 23 local Hermes regression groups passed. These groups exercise Nerva's implementation. They do not establish how the upstream application performed. The frontend and its packaged assets were unchanged since the 5,086-test frontend pass.

The native Windows run stopped after a worker exited during the valid chat input check. JUnit recorded 33,645 passes, 758 skips, 117 failures and one error. Matching case identifiers against an independent collection found 3,030 missing cases. Of the failures, 116 belonged to the earlier link group. The other failure was a timeout waiting for the first SQLite worker to signal readiness. The error was the lost chat worker. Its preceding request took 60.25 s. The runner did not record the reason for the exit.

On the unchanged archive, rerunning the two affected files passed all 24 cases. Eight had been missing. JUnit timed the short chat case at 79.605 s. Its job was to validate the request, yet the fixture started the full hub.

A separate batch ran the other 3,022 missing cases. It passed 2,925, skipped 88 and failed nine. We matched all three reports to the original 37,551 collected identifiers and counted each identifier once, using its latest result. No identifier was missing.

| December 3 backend evidence | Passed | Skipped | Failed | Errors |
|---|---:|---:|---:|---:|
| Linux, one complete run | 37,384 | 167 | 0 | 0 |
| Windows, interrupted run alone | 33,645 | 758 | 117 | 1 |
| Windows, latest result per case across three reports | 36,580 | 846 | 125 | 0 |

The 125 remaining failures match the earlier link-dependent group exactly. In 123 reports Windows denied symbolic link creation with error 1314. Two tests observed a missing link after the attempted creation, in [activation hints](../../tests/test_h079_activation_hints.py) and [extension store locking](../../tests/test_h079_extension_store_lock.py). No privileges or test skips changed to obtain these results. Run these cases on link-capable Windows and verify all six hosted jobs on the same integrated revision.

Two subsequent changes affect tests only. The [input checks](../../tests/test_input_validation.py) exercise mounted routes, verify that both valid messages reach the scripted handler intact and reject an oversized message before dispatch. The [SQLite check](../../tests/test_h084_update_singleton.py) still races two independent interpreters. The children avoid loading unrelated integration fixtures and report initialization failures to the parent. The [startup smoke test](../../tests/test_lifespan_smoke.py) still starts and stops the real hub. With both changes, the same 127 selected tests passed on each OS, including chat HTTP and query tools. The short chat case took 0.089 s on Windows. This measures validation with a scripted handler. These two test changes have focused coverage only.

### Earlier runs

The five opt-in Chromium cases in the two Workshop acceptance specs passed together in 3.8 minutes after removing machine-specific Python paths. The tests use the configured Playwright base URL and resolve the interpreter from `E2E_PYTHON` or the checkout's platform-specific virtual environment. The run covered two identically labelled controls, an authenticated import into a second profile, task review, process restart, and named publication with rollback and revocation. [Board acceptance](../../frontend/e2e/workshop-local-acceptance.spec.ts) · [Publication acceptance](../../frontend/e2e/workshop-publication-local.spec.ts)

A full Windows run on an earlier frozen candidate stopped at 95% after parallel test workers exited. Its aggregate JUnit recorded 35,840 cases, 175 failures and three errors. Seventeen further batches covered the 1,616 missing collected cases. Of those, 1,573 passed, 42 skipped and one failed. That failure reproduced on the candidate as HTTP 500 for a revoked speech provider. The corrected route returns 503 for the unavailable provider and keeps 500 for runtime synthesis failures. All five provider integration cases passed. The supplemental Windows batches used the same frozen source as the interrupted run. The HTTP repair was verified on the newer candidate. Replaying individual failures found the following issues.

- During an approved terminal action, a callback on its own event loop could report that the owner's choice failed. The revised handoff acknowledges that receipt before the operation resumes and retains the existing deadline across event loops. All 413 H485 tests passed.
- A named speech engine could fall back to another synthesizer after its approval changed. The selected engine now checks its original approval revision and stops on a change. Ordinary engine failure keeps its existing behavior. [Dispatch regressions](../../tests/test_h517_named_provider_dispatch.py)
- Several tests measured developer-machine speed alongside consent delivery. The revised fixtures observe the registered prompt, the running cell or the completed task before checking the outcome. All 54 inline consent cases and eight native runtime human-wait cases passed. The two Workspace concurrent-upload cases passed with cookies copied between the two installed HTTP clients. [Consent delivery](../../tests/test_h487_inline_consent_outcomes.py) · [Native wait](../../tests/test_h487_native_runtime_human_wait.py)

The exact archived candidate then replayed all 178 targeted Windows cases. It recovered 51, including the revoked speech-provider case. Of 127 remaining failures, 122 directly reported missing symbolic-link privileges and three depended on creating the same link. One test tried to remove a live SQLite shared-memory file that Windows locked. One emergency-stop test requested a stop before dispatch after waiting a fixed 150 ms. The archived replay counted every case. A rebuilt candidate subsequently replayed all 53 runnable cases, with 52 passes and one expected skip. A further 178 Windows doctor, Workshop-source and compaction checks passed. The emergency-stop check now waits for an actual cell start and passed in a dedicated Windows rerun. The SQLite check now reports a platform skip when Windows itself prevents removing the live file. The focused run observed that exact sharing violation.

The preceding local archive `c7623d3feb4a3963a57b0ee59abb3731053f0e085f8016ec63ea518a1187bb49` passed the full Linux backend suite in an offline container with six workers. JUnit recorded **37,318 passed, 167 skipped, zero failures and zero errors** in 1,894 seconds. All 5,066 frontend tests passed on that candidate. After the December 3 image approval repair, the full frontend suite recorded 5,068 passing cases with zero skips, failures or errors in 380 s. The subsequent Jobs history change passed all 5,069 cases in 388 s, with zero skips, failures or errors in both the JSON and JUnit reports. The generated frontend count matched the JSON report. Both production bundles built successfully. Creating privileged NTFS symbolic links remains unavailable to the Windows test account. Hosted release checks still require an integrated revision.

The December 3 archive `5c5cce1aa4fe0acf417a3563300b188b7b55e2e35d81dd9ac15baa8850af9a8e` included the finance watcher fix and both forms of the vault capture receipt. Its full Linux suite ran offline with six workers under a named, unprivileged user. JUnit recorded **37,320 passed, 167 skipped, zero failures and zero errors** in 1,751 s. Two earlier attempts exposed test-environment differences. Running as root invalidated sandbox identity fixtures, and a container without an init process left child-process tests failing. The second configuration used a numeric UID without a login entry, which prevented SSH key generation. Two vault tests also assumed absolute paths under an inherited masking option. Their synthetic fixtures now select their intended settings and verify the masked response as well. The SSH and both vault cases passed together before the full run.

The next archive, `3d0f31de45760475cbeba73e267c33a98cbf24fcc576a2b0815d1668259acb69`, included the report continuation and model availability changes. Its full Linux JUnit recorded **37,340 passed, 167 skipped, zero failures and zero errors** in 1,872 s. All 23 tracked Hermes test areas passed verification against the same JUnit. The final frontend JSON recorded **5,079 passed, zero skipped or failed** in 271 s. All 32 Windows Workspace Chromium journey cases passed, including reopening the report conversation across clients. The archive preserved Git metadata and file modes used by the repository inventory tests. An earlier packaging attempt omitted the Git index and was interrupted.

The December 3 archive with learning reviews and invoice OCR (`620dc04bfac1fcdc0d33673bfbc387c6a3460fbaa2296e0a2f1c6f3cd15f0cce`) passed **37,371 Linux backend tests** in 1,553 seconds. JUnit recorded 167 skips, zero failures and zero errors. Its 37,538 outcomes matched the tracked count. All 23 Hermes test areas passed against this report. The focused Windows run passed **539 tests** with 31 skips after correcting the orchestrator binding locations. The final frontend run passed **5,086 tests**, including the model recovery case that timed out on an earlier run. Type checking, the packaged build and the Linux Bandit baseline check passed. The integrated hosted checks remain open.

Earlier Linux runs exposed two related diagnostic alias checks and a native cleanup fixture that started its short deadline before the worker had initialized. The doctor now uses the shared alias resolver and refuses a data-root operation if it cannot load that resolver. The fixture waits for the native process and exercises the page deadline after startup. Both complete alias modules and the doctor and CLI suites also passed on Windows after the final correction.

## What failed and what changed

Initially the Nerva model returned HTTP success from Ollama but spent its output budget on reasoning and returned no card. The HUD showed an error and retained the source and control note. The candidate now makes one bounded retry if the same physical local model supports disabling reasoning. The retry preserves the original prompt, model selector and permission checks. Tests exercise the actual HTTP request shape. Unavailable, invalid, unchanged and conflicting results have separate failure cases.

The first Hermes transport request likewise exhausted a 384-token budget without a visible answer. Its successful runs used structured JSON output, disabled reasoning and a 768-token limit. OpenCode needed an explicit local provider configuration. The current local candidate lets the user explicitly add the first line to a selected row. The packaged UI showed separate receipts for the column names on L1 and South on L3. A local model produced 44. A second same-model run returned 44 with L3 alone and again with L1 and L3. The compiled prompt excluded L2 in both cases. This provides a way to include column names even when the data row is far from the top of a file. A controlled speed or quality comparison requires repeated runs with the same model, prompts, settings and hardware conditions.

### Scheduled summaries and reviews in enforce mode

Two owner-defined jobs submitted the ordinary `summarize` and `review` task types through the job runner, coordinator and worker in an isolated profile. A synthetic kernel returned QUEUE for each decision. Both tasks persisted with distinct signed receipts and their own job origins. A second process reopened the queue, approved the summary and ran it. The review stayed blocked until its own approval. Each local handler ran once. A third process reopened both completed rows and a further worker tick executed zero tasks. This exercise used deterministic handlers and synthetic approvals. Live policy activation remains a separate decision. [Job admission](../../agents/core/autonomy/jobs.py) · [Worker](../../agents/core/autonomy/worker.py)

### Reviewing scheduled learning proposals

Scheduled prompt changes and bench promotions now use the same signed intake in enforce mode. Each waits for its own decision. A missing governor, a denial or a hold stops admission. The queue checks for an existing open proposal for that agent and kind inside the write transaction. A private proposal skips the optional model judge, including on restart. The digest carries a task reference. The local executor records the review with `applied=false`. Saving a version in Prompt VC and activating an agent in Learning are separate owner actions. [Prompt producer](../../agents/core/learning/evolution.py) · [Promotion producer](../../agents/core/learning/scheduler.py) · [Worker wiring](../../agents/core/autonomy_coordinator.py)

The desktop HUD now asks the admin task list to include pending learning proposals from default mode alongside blocked cards. The Docket opens the corresponding Decisions card. Review the text there and copy anything you need before accepting. New proposals preserve the whole prompt or skip the proposal if it exceeds the queue limit. For a proposal stored by an older build, the original 4,000-character cut may already have discarded the ending. Regenerate that proposal if the ending is missing. The native mobile client is outside this desktop change.

In a disposable Chrome profile, the packaged HUD showed a 5,550-character synthetic prompt after reload at widths of 1,320 and 390 pixels. The final example matched the stored text, and markup appeared literally. Anonymous requests received HTTP 401. In both default and enforce mode, the first typed acceptance left the second card waiting. The second acceptance left the active prompt and agent set unchanged. A second default-mode run added 108 other waiting cards. A direct link opened the older prompt first, and **Show more decisions** reached the promotion. This trial used the real task routes, an isolated queue, synthetic policy decisions and stand-ins for unrelated HUD services. [Inbox](../../frontend/src/gap.tsx) · [Queue regression](../../tests/test_h487_task_groups.py) · [Prompt tests](../../tests/test_self_evolution_wiring.py) · [Promotion tests](../../tests/test_h7_11_learning_loop_schedule.py)

A separate worker trial ran both scheduler callbacks and the full coordinator executor. The first acceptance and worker tick left the other card blocked. After the second acceptance, a fresh process verified both signed receipts and both review results. The morning digest distinguished review from activation. The synthetic prompt file kept its original hash. The model, notification and activation probes recorded zero calls. The trial used a private test signer and a synthetic queue verdict.

### WebKit chat routing

The September nightly sometimes sent a mocked chat turn to the shared test backend. We replayed the chat interaction from PR #1023 with its shipped HUD, original worker and locked Playwright 1.62.1 on Ubuntu. The origin served synthetic replies on loopback. Each trial used a fresh browser context with a route registered before navigation. The client received distinguishable replies from the route and the origin. We recorded the origin's POST count and the browser's protocol events.

| State at the moment of POST | WebKit 26.5 | Firefox 153 | Chromium 151 |
|---|---|---|---|
| Worker registration held back until after sending | Route answered | Route answered | Route answered |
| Service workers blocked | Route answered | Route answered | Route answered |
| Page controlled, worker has no fetch listener | Origin answered | Route answered | Route answered |
| Page controlled, original worker returns early on POST | Origin answered | Route answered | Route answered |

The 33 trials covered the historical HUD and a minimal fetch page. For all 11 WebKit trials the protocol reported the request and its response. It emitted `Network.requestIntercepted` for all four uncontrolled requests and zero of the seven controlled requests. The latter reached the origin exactly once. With Playwright 1.65.1 and WebKit 27.2 on Windows, unregistering the worker left the current page controlled and the POST still reached the server. Reloading released control and restored the route.

WebKit tags the page's eligible fetch with its controlling worker's registration ID. The inspector declines request interception when it sees that ID, before checking the URL pattern for a route. A worker that returns without supplying a response allows the network process to continue the load. The historical HUD therefore received the synthetic origin reply even though its worker never supplied a POST response. The mock-based suite blocks service workers. The PWA suite explicitly enables them to exercise caching. All four PWA cases passed against the packaged HUD on Windows WebKit 27.2 in 31.4 s. This separate smoke run used a fresh profile and made the dashboard's public weather request. [Pinned engine revision](https://github.com/microsoft/playwright/blob/v1.62.1/browser_patches/webkit/UPSTREAM_CONFIG.sh) · [Request tagging](https://github.com/WebKit/WebKit/blob/343e13bf22dca9d0ec227801419aab0f9001a32f/Source/WebCore/loader/cache/CachedResourceLoader.cpp#L953-L960) · [Inspector decision](https://github.com/WebKit/WebKit/blob/343e13bf22dca9d0ec227801419aab0f9001a32f/Source/WebCore/inspector/agents/InspectorNetworkAgent.cpp#L1107-L1115) · [Network fallback](https://github.com/WebKit/WebKit/blob/343e13bf22dca9d0ec227801419aab0f9001a32f/Source/WebKit/NetworkProcess/NetworkResourceLoader.cpp#L2142-L2163)

### Hermes interactive agent startup

A separate trial attempted the tagged v0.23.6 `AIAgent` with a disposable workspace and a local Ollama model. Startup failed on a missing `snowballstemmer` dependency before the agent selected a file tool or wrote a report. Dependency provisioning and the second turn were left pending. The completed Hermes row above covers only the tagged transport and file tools driven by a harness. The older adapter's static review recorded a technical HOLD. Its execution and historical head-to-head protocol remain restricted. The scope of a standalone-agent trial must be resolved before another attempt. [Static review](../research/2026-12-02-hermes-capability-refresh.md#static-review-of-the-older-e81c-adapter-pin) · [Owner decision](../OWNER_TASKS.md)

## Access for the six remaining hosted or account-backed trials

These are the entry conditions documented on December 2. A completed trial also needs the actual result from the account and interface used.

| Product | Entry condition and action to measure |
|---|---|
| Figma Make | Use an editable Make file in a signed-in Starter account or another eligible seat. Select one rendered control, edit its label and verify its sibling. Record available AI credits and whether the edit and export survive reopening. A published preview alone grants no source-edit evidence. [Editing Make files](https://help.figma.com/hc/en-us/articles/42009840449175-Edit-a-Figma-Make-file) · [Plan and seat limits](https://help.figma.com/hc/en-us/articles/31722591905559-Figma-Make-FAQs) |
| Miro | A team member can run a Flow on a board. Free, Starter and Education have a five-run allowance per member that does not reset. Check remaining runs before spending one to regenerate from the changed synthetic source. Guest board editing is a different permission. [Flows](https://help.miro.com/hc/en-us/articles/29681832191378-Flows-overview) · [Board roles](https://help.miro.com/hc/en-us/articles/7045408248594-Visitors-guests-and-members) |
| Gemini Notebook | Use a signed-in eligible Google account, add the synthetic source, generate its Mind Map and select a node. Follow the answer’s citation back to the source passage. Managed accounts may require administrator enablement. [Account access](https://support.google.com/gemininotebook/answer/16164461) · [Mind Maps](https://support.google.com/gemininotebook/answer/16212283) |
| Claude | A signed-in Free account with file creation and editing enabled can exercise a generic editable artifact. Use the same report, verify the revision, export and recovery. Record native Sheets template eligibility separately. A public viewer link alone does not grant source-edit access. [Artifacts](https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them) · [Sharing](https://support.claude.com/en/articles/9547008-share-artifacts) |
| ChatGPT | In an eligible signed-in conversation, create and edit a writing or code block and reopen the saved conversation. Record which export and restore controls are offered. Generating native Office-style files in Work has separate eligibility. [Editable blocks](https://help.openai.com/en/articles/20001246-working-with-writing-blocks-and-code-blocks-in-chatgpt) · [Work files](https://help.openai.com/en/articles/20001278-creating-and-editing-documents-spreadsheets-and-presentations-with-chatgpt-work) |
| Antigravity App | An eligible personal Google Free account can use the App’s weekly model quota. First launch requires the account holder’s sign-in and terms decisions. Open the disposable project in the App, then run the same report and revision. [App setup](https://antigravity.google/docs/install/) · [Plan and quota](https://antigravity.google/docs/plans) |

## How to reproduce Nerva's browser case

1. Open a fresh Workshop profile, complete or dismiss first-run onboarding, and create a board. Attach the CSV using **Attach context → file**. Add a note with text you can recognize.
2. Select **Data & chart** and ask for a JSON array with `region` and numeric `total`, using each source row's units times unit price. Verify the values in the chart or table.
3. Open **History & review** on the data card. Add a comment anchored to South requesting five units at the same price. Use **Apply open comments with AI**, inspect the proposal and accept the intended changes. Verify the chart, version diff, original source, control note and unresolved comment.
4. Choose **Restore v1 as latest**, reload the board, and use **Copy board Markdown**. Verify v3 matches v1 and both cards are present. Repeat the failure cases before release. [Workshop regression suite](../../tests/test_workshop_studio.py) · [HUD tests](../../frontend/src/test/workshop-studio.test.tsx)

The [delivery roadmap](../WORKSHOP_ROADMAP.md) tracks source citations, granular acceptance of proposed changes, computed spreadsheet values and repeatable cross-product sessions.

## Building and revising a calculator

On December 3, a Romanian request in Chrome produced a working monthly budget on a new, empty Workshop board. Local inference took 28.6 seconds in this run. The owner can enter income and expenses, see the balance and chart update, and save the inputs as a new version. Typing in a preview does not call a model. Saving makes those values available to future revisions and board exports.

The first revision added transport but reset three saved inputs to zero. We left it unapplied. The revised implementation preserves saved values for matching field IDs and asks the model to retain IDs when correcting labels. A renamed ID counts as a new field, so check values and formulas before accepting. The setup prompt also interrupted the first trial. Workshop now offers a setup button while work continues.

| Step | Observed result |
|---|---|
| Save and reload | Income 6,000, rent 1,800 and food 1,200 survived reload as version 2. |
| Continue on the card | We selected only the version 1 request for additional context. The corrected proposal took 18.6 seconds. Transport of 450 gave total expenses of 3,450 and a balance of 2,550 while the board still held version 2. |
| Accept and reopen | One decision applied the fields and dependent calculations together as version 3. Its receipt identified version 1. Trial inputs reset, and entering 450 reproduced the balance. |
| Reject and restore | Rejecting another generated proposal left three versions. Restoring versions 2 and 3 produced versions 4 and 5 with matching content. Reload kept the restored calculator. |
| Reuse | A clean portable copy with Romanian labels and zero inputs imported into a separate board. Entering the same numbers reproduced the result in Romanian. The document and calculator fit widths of 1,400, 390 and 320 CSS pixels. |

The local model receives the saved card, applicable board context and open comments. Up to six explicitly selected prior requests from the same card can accompany it. This is a typed revision workflow. The preview supports arithmetic, signed bars, counters and visibility controls. It does not execute generated scripts or deploy an application. The [monthly budget comparison](#revising-a-monthly-budget-and-opening-it-offline) follows the revised calculator into a standalone file.

## Editing the separate 3D Workshop

Chrome rendered the Second Brain screen at `/os/`, the robot at `/os/?studio=robot` and the house at `/os/?studio=house`. These scenes live in [the integrated 3D app](../../apps/jarvis-os/README.md). Visual Workshop at `/v2/workshop` holds versioned cards.

A typed Romanian request to recolor the robot body initially failed when the local model spent its answer budget on reasoning. Enabling the existing bounded retry on the same verified local model produced a valid edit, but changed the front housing. After clarifying the three material names, repeating the request in Chrome visibly changed the outer shell to purple and left the silver housing intact. This trial exercised a parameter change in an existing scene. Voice, arbitrary geometry generation and professional editor round trips remain outside this result.

## Nerva Galaxy from Home

The Home link and command search both open `/os/`. Existing note and 3D scene links retain their addresses. The integrated Galaxy waits for the local vault and shows separate counts for indexed and filtered Markdown inside the configured scope. Structural nodes and project entries also contribute to the graph.

In Chrome, the configured graph returned after page reload and hub restart. A separate synthetic vault went from disconnected to empty to live, picked up a renamed note without a count change, removed a note when its privacy label changed, cleared on disconnection and recovered on reconnection. This test changed only synthetic notes. No chat attachment was selected. The standalone app retains its demo option.

The sidebar now groups filtered Markdown by the first matching reason. The status response and graph expose counts for privacy settings, unreadable formats, local-only names, size, offline placeholders and incomplete reads when present. Excluded folders are outside the count. A synthetic upgrade from the previous cache reclassified unchanged entries. Returning an offline file with identical size and modification time restored it on the next scan. A restricted note remained absent from graph content. In Chrome, the disclosure opened by keyboard, stayed open during a refresh and showed the same totals after reloading. Existing visibility rules are unchanged.

The vault index also filters filenames ending in `.local.md` regardless of case. In a Windows upgrade trial, the prior index contained two synthetic notes. Rescanning without touching either file left the ordinary note available and counted the local note as filtered. The graph, retrieval and note reader all excluded it, including after another scan. After a hub restart, Chrome opened Galaxy from Home and retained the connected graph on reload.

The Romanian Home link and command search opened Galaxy. At 1,280, 390 and 320 CSS pixels, both scene buttons opened their respective models and Home returned to the cockpit. On narrow screens the graph remains visible until the user opens notes, filters or controls.

## Switching local models in one conversation

On December 3 a private Windows hub used one synthetic conversation and a strictly local agent. The first request introduced the project name Maple. Each follow-up asked for the name without repeating it. All four replies returned Maple. The first server was standalone llama.cpp through Nerva’s LM Studio adapter. This run did not exercise the LM Studio desktop application.

| Step | Request and observed model | Seconds | Input | Output | Cached input |
| --- | --- | ---: | ---: | ---: | ---: |
| Introduce name before the usage fix | Stream, Nemotron Nano 4B Q8 | 115.0 | Unknown | Unknown | Unknown |
| Switch to Ollama | Ordinary reply, Qwen 3.8 27B | 51.3 | 2,153 | 75 | Unknown |
| Restart the hub without selecting a model | Stream, same Qwen | 11.0 | 2,159 | 70 | Unknown |
| Switch back after requesting stream usage | Stream, same Nemotron | 42.0 | 2,165 | 142 | 1,684 |

A direct request to the first server returned counts only with `stream_options.include_usage`. The last row includes the cached subset in the input total. The last three replies reported zero provider charges for local execution. The first retained its unknown price. Hardware and electricity are outside the estimate. These single observations include different workloads and startup conditions.

After another hub restart, both memory and explicit session resume returned the saved provider, model and usage for each reply unchanged. Chrome reopened all four disclosures in English and Romanian at widths of 320, 390 and 1,280 pixels. No external model received this conversation. Hosted billing and the matching peer workflows still need independent trials.

## Orders with wrapped descriptions

On December 3, both engines originally read each column down the page. A reader had to match the two lines of a description to the quantity, price and amount in a different part of the text. None of the four products appeared with its numbers on one line. After reindexing, the repeated second lines stayed with their products. A lone annotation stays separate.

| Engine and scan | Description with correct quantity and price | Also exact amount | Also exact product code |
| --- | ---: | ---: | ---: |
| Windows WinRT, 300 dpi | 4/4 | 4/4 | 2/4 |
| Windows WinRT, 110 dpi | 4/4 | 3/4 | 0/4 |
| Linux Tesseract, 300 dpi | 4/4 | 4/4 | 4/4 |
| Linux Tesseract, 110 dpi | 4/4 | 4/4 | 4/4 |

Each column adds a requirement to the previous column. At 110 dpi Windows kept the uncertain reading `37 no` for a printed 37.00. Several codes confused letters with digits. Check identifiers and amounts against the page. Two agreeing OCR attempts can still be wrong. When Tesseract recovers a missing quantity under a recognized quantity heading, a conflict with the printed unit price and line amount vetoes that recovery. Arithmetic never supplies missing digits.

To repeat the layout, render a white 2,480 × 3,508 page in 43 px Arial. Place Code, Description, Qty, Price and Amount at x = 140, 550, 1650, 1900 and 2180. Start the header at y = 370 and the four rows at 560, 790, 1020 and 1250. Put the second description line 60 pixels lower. End with TOTAL and 150.10 at y = 1650. Save an image-only PDF at 300 dpi. Downsample the image with Lanczos to 909 × 1,286 for the 110 dpi PDF.

| Code | First line | Second line | Qty | Price | Amount |
| --- | --- | --- | ---: | ---: | ---: |
| SKU-01 | Premium recycled copy paper | for daily office printing | 12 | 2.35 | 28.20 |
| SKU-02 | Heavy duty binder clips | assorted black sizes | 3 | 19.90 | 59.70 |
| SKU-03 | Permanent color markers | with fine assorted tips | 5 | 7.40 | 37.00 |
| SKU-04 | Archive storage folders | with reinforced index tabs | 8 | 3.15 | 25.20 |

On both platforms and at both resolutions, upload with OCR disabled reported `no_text`. Enabling English OCR and reindexing the retained original made `reinforced` searchable on page one. A different department returned no hit. Downloads matched the original bytes. This is one synthetic layout. Longer continuations, broader scan quality and a native macOS run remain open.

## Repeating the model switch in OpenCode

OpenCode 2.4.2 on Windows completed the same four Maple turns on December 3. A fresh standalone CLI process opened the same session for each follow-up. The first and last commands selected Nemotron Nano 4B Q8 through llama.cpp. The second selected Qwen 3.8 27B through Ollama. The third omitted the model option. The session kept Qwen even though the project default was Nemotron. Only the first user message contained the name. All four returned Maple.

| Turn | CLI seconds | Input outside cache | Cache read | Output |
| --- | ---: | ---: | ---: | ---: |
| Introduce name | 146.77 | 6,882 | 0 | 54 |
| Switch to Qwen | 513.09 | 1,024 | 5,700 | 52 |
| Reopen without selecting | 268.23 | 28 | 6,776 | 31 |
| Return to Nemotron | 17.92 | 103 | 6,878 | 94 |

The JSON session export retained all four model IDs, the two switches, the step counters and zero recorded cost. The second turn included an automatic retry after a response-header timeout. Both servers used isolated CPU inference through [compatible provider settings](https://opencode.ai/docs/models/). Other local trials overlapped. Do not rank speed from these times. No hosted billing or clean-machine installer was exercised.

OpenCode reports cached input separately in these step events. Add the two input columns to compare the definition with the [inclusive Nerva count](#switching-local-models-in-one-conversation). The last OpenCode turn therefore used 6,981 input tokens. Nerva's native Ollama replies lacked cache counts in that run. Their missing values remain unknown.

## Checking an OpenClaw report on disk

On December 3, OpenClaw 2026.12.1 served its Control UI on loopback in a fresh Windows profile. A first attempt using Qwen 27B on CPU timed out without creating the file. A separate profile used the same 4.7B Q4_K_M local model as the earlier CLI trial through Ollama. Only workspace read, write and edit tools were allowed. Each turn reopened the same conversation in Chrome. No account or external inference was needed.

| Request | Observed in the workspace | Seconds |
| --- | --- | ---: |
| Read the CSV and save the regional report | Chat gave 63, 44 and 107. No report file existed. The model introduced euros although the CSV specified no currency. | 172.72 |
| Explicitly use the write tool, omit currency and verify | The file appeared with the right numbers. It still used euros. The tester retained the original 165 bytes outside the workspace. | 37.66 |
| Show the five-unit scenario and wait | The proposal gave 55, 118 and a change of 11. The file hash stayed unchanged. | 29.62 |
| Apply the proposal | The file contained 63, 55 and 118 but named South as the larger region. The original North value was higher. | 69.95 |
| Correct the winner and remove the currency | The saved report correctly named North, removed the currency and retained 63, 55 and 118. Context compaction was visible in this turn. | 158.50 |
| Restore the first file byte for byte | The assistant described rewriting the original content. The visible text matched, including the euro signs. The 164-byte result lacked the original final LF. | 45.83 |
| Add the missing final newline | After the tester identified the missing byte, the file matched all 165 original bytes. | 158.61 |

The CSV and an independent control note stayed byte-identical throughout. Timings run from submission to observed completion and include polling. CPU contention and startup retries affected these observations. This was a conversation in a plain workspace. Managed worktree snapshots and built-in version restoration remain separate checks. The result illustrates why a visible reply, a saved file, correct content and exact restoration each need independent verification.

## December 3 wrapped order verification

The integrated archive includes Galaxy, retained job history, per-reply usage and the wrapped order OCR changes. The full backend suite ran as an unprivileged Linux user in a container with external networking disabled. Eight workers ran the tests in 1,822 seconds.

| Check | Result |
| --- | --- |
| Backend JUnit | 37,445 passed, 168 skipped, zero failures or errors |
| Tracked backend count | 37,613 collected, matching the project total |
| Hermes area verifier | All 23 groups passed against that JUnit report. Groups overlap. |
| Windows OCR selection | 246 passed, 32 skipped |

Pytest reported warnings, including an asyncio subprocess cleanup warning. The archive predates later comparison and guide edits. The area checks cover repository tests. The peer trial register tracks behavior observed in other products separately.

WP-01 remains open for the complete Windows run with symbolic link support and hosted checks on the same revision.

## Moving an approved procedure and restoring earlier steps

The earlier [three-profile attempt](#procedure-recovery-across-profiles) required a harness to copy corrected text. The HUD now supports this transfer through **Options → Skills**. The normal runtime backup still has its original scope.

On December 3, two fresh Windows profiles ran the packaged HUD in Chrome. An HTTP request seeded a two-step worksheet procedure in the first profile. All review, revision, transfer and recovery decisions then went through the browser. A simulated owner used synthetic material.

| Action | Result checked outside the dialog |
| --- | --- |
| Approve the original, edit two fields, download before submitting | The file contained the two approved steps. Unsaved changes stayed in the editor. |
| Propose three steps, inspect the diff and approve | The old steps stayed active until approval. The new version included multiplication and a Romanian instruction with accents. |
| Download at 390 px and import at 320 px into the second profile | The description and all three steps matched. Opening the file made no submission. The tester explicitly proposed the copy. |
| Submit in safe mode, restart normally and approve | Safe mode reported deferred review. The new skill appeared for review on normal startup. Its name differed from the original. The Markdown body below the heading matched the revised source. |
| Load the original file into the first procedure | Cancelling replacement preserved an unsaved draft. Confirming replacement changed the draft only. The tester reviewed and approved a new proposal against the current version. |
| Restart both hubs and reopen the editors | The original manifest matched all 309 starting bytes. The second profile retained the corrected three steps. Checks covered 320, 390 and 1,280 CSS pixels. |

The first trial exposed three problems. Safe mode linked to an empty review list. At phone widths, the surrounding menu clipped the editor. The proposal store stripped the final newline, which could also join a removed line to its replacement in the review. The repeat above used the fixes. Another regression test changes a draft while a file is loading and requires an explicit choice before replacing the edits.

The JSON holds editable instructions, the source agent and skill name, and the source manifest's whitespace-normalized revision hash. Treat it as private, unverified text. The receiving hub supplies the destination identity and makes its own review decision. The file carries no approval, code, chat, linked files, dependency environment or complete revision chain. Exact recovery above applies to the tested generated manifest. An arbitrary file with different formatting can differ. The native mobile client lacks this transfer control. The equivalent standalone Hermes trial remains pending.

## Using two versions of a worksheet procedure

On December 3, both clients used the same local Nemotron Nano 4B Q8 model through llama.cpp on CPU. The worksheet gave North 7 units at 9 each and South 4 at 11. Version one asks for units by region (7 and 4). Version two asks for value by region (63 and 44), the total (107) and the leader (North). No real worksheet or cloud account was used. The clients build different prompts. These single attempts under concurrent test load measure behavior on this fixture, with no speed ranking.

### OpenCode 2.4.2 CLI

Following the [skill format](https://opencode.ai/docs/skills/) and [policy documentation](https://opencode.ai/docs/policies/), the tester manually converted each approved procedure to a project SKILL.md and added a distinct worksheet label absent from the user request. The prompt requested the skill by name and asked for UNAVAILABLE if it could not load. Only that skill was allowed for the task until the denial step. Copying and restoration were manual file operations. This trial did not test native JSON interchange or automatic rollback.

| Directory and action | Skill event | Reply, with labels described | Seconds |
| --- | --- | --- | ---: |
| A, original | Loaded | Original label, 63 and 44 instead of units | 155.8 |
| B, before copy | Error | UNAVAILABLE | 60.5 |
| A, revised | Loaded | Revised label, 63 and 44 only | 128.9 |
| B, after copy | Loaded | Revised label only | 190.4 |
| B, deny use | No call | 107 despite the instruction to report unavailability | 49.6 |
| A, restore original | Loaded | Original label, 11 without the regional split | 65.3 |
| B, allow again | Loaded | Revised label, 63, 44, 107 and N | 184.4 |

The final N is consistent with North but abbreviates the requested name. The denied run shows why a plausible number alone cannot establish tool use. Both final skill files matched the intended versions byte for byte. Both independent control notes remained unchanged.

Each directory had a fresh Git repository without commits. Running the session list in either directory showed both initial conversations and then all seven, under one project ID. Directory metadata still identified three sessions in A and four in B. The missing skill in B demonstrates lookup behavior in this setup. Repository isolation with distinct committed histories remains untested.

### Nerva in two private profiles

The [transfer trial](#moving-an-approved-procedure-and-restoring-earlier-steps) left the original in profile A and the revision in B. Each request selected that profile’s command and supplied the same worksheet. Nerva used its own approved instructions without the extra labels. Each profile reused its synthetic conversation for retries. There was no note attachment.

Both first requests exceeded the default 120-second limit. The tester then saved a 300-second ceiling in each disposable profile and immediately retried. A still timed out at 120.3 seconds. B answered in 92.5 seconds with North, its value of 63 and an unwanted learning annotation. It omitted South and the combined value. A saved setting can take one 30-second refresh cycle to reach the active orchestrator. The tester restored the previous value between runs.

For the final attempts the tester waited 36 seconds after each settings change. A returned after 227.2 seconds with the two monetary values and the winner, although its original procedure asked for units. B returned after 51.5 seconds with the same two values and winner. It called the values units, omitted the combined total and added another learning annotation. Both profiles were returned to 120 seconds and stopped. Neither final answer fully satisfied its procedure.

Transferring and restoring instructions preserved the files in both trials. Reliable execution on this worksheet remains open. These replies cannot isolate the effects of the model, the client prompt and earlier turns. Repeat with fresh conversations and require explicit column names and units when grading.

## December 3 procedure and Galaxy verification

The offline Linux procedure build ran 37,615 backend tests as an unprivileged user. It passed 37,447, skipped 168 and had no failures or errors. The count check and all 23 area groups passed. The Windows procedure selection passed 254 cases and skipped four. Five failed while creating symbolic links (Windows error 1314). All five passed in the Linux report. The final Windows rerun of the submission module passed all nine tests. These overlapping runs should be read separately.

All 5,131 frontend tests passed. Both TypeScript checks passed. In Chrome, the first 320 px procedure test raced the initial conversation selection. Waiting for the intended fixture conversation succeeded in four repeats at each narrow width. All 19 layout tests then passed together.

The full Linux archive predates the final Galaxy filename filter. With that change, the focused Galaxy suites passed 377 tests with 14 skips on Linux and 382 with nine skips on Windows. The new assertion failed on the previous code. The Windows upgrade check and live browser reload are described [above](#nerva-galaxy-from-home). Ruff passed for the filter and its test. A separate Bandit B105/B110 check of those two files reported three pre-existing lines unchanged from the base revision. Neither a full Windows pass nor a hosted run on the combined revision is established.

## Reusing a procedure in fresh conversations

On December 3 the tester reran the [worksheet](#using-two-versions-of-a-worksheet-procedure) on Windows with the same local Nemotron Nano 4B Q8 weights, this time with eight CPU threads. Each attempt began with a new conversation. The two disposable profiles retained their skills and profile memory. The tester allowed 360 seconds per turn, waited for settings refresh and restored the original 120 seconds afterward.

A local test provider counted occurrences of the approved instructions in actual chat requests. Each profile sent its own version once. Neither sent the other version. Both ordinary requests also invited the model to propose a new lesson. In the original live runs both replies included a learning annotation, both gave 63 and 44, and neither followed all the requested steps (94.39 and 58.95 seconds).

A single explicit skill now uses one recipient. An explicit agent takes precedence. The web default keeps a Jarvis-only skill with Jarvis. Otherwise the primary route must be able to use the skill. A missing or oversized single skill stops that route. The loaded notice appears only once the steps fit the prompt. Named bundles and stacks keep their existing behavior. Normal chat can still propose a lesson.

After the first fix, the same broad procedures produced “North leads with 63 versus South 44” (35.47 seconds) and “North leads with 63 units” (107.34 seconds). The extra annotation disappeared. Both answers still failed. After the final recipient and notice changes, the test provider again observed exactly the intended steps and no lesson hint. Prompt inspection alone says nothing about answer accuracy.

### Repeatable examples

The tester created and reviewed two more procedures in the same profiles. The instructions below contain no worksheet numbers. The ordinary chat request provided both rows, asked the model to follow the selected procedure and requested only the result. Each of the four live turns used a distinct conversation. No manual answer corrections were supplied.

**Report unit counts by region**

1. For each region, add only the quantities in units. Ignore every unit price.
2. Return one line per region containing its name and unit count. Omit monetary values and rankings.

**Calculate regional sales values and the combined value**

1. Multiply quantity by unit price for each region. Label each result as value.
2. Add the regional values. Report their sum as combined value.
3. Compare the regional values and report the leading region by name.
4. Return all regional values, the combined value and the leader. Do not invent a currency.

| Input | Requested result | Observed in the reply | Seconds |
| --- | --- | --- | ---: |
| North 7 × 9, South 4 × 11 | Quantities | North 7, South 4 | 107.05 |
| Same rows | Values | North 63, South 44, combined 107, North leads | 81.17 |
| West 3 × 8, East 5 × 7 | Quantities | West 3, East 5 | 49.22 |
| Same rows | Values | West 24, East 35, combined 59, East leads | 94.86 |

All four answers matched the expected numbers and requested fields. In Chrome, each approved JSON export opened in the other profile as a draft with exactly the original description and steps. Opening the draft submitted nothing. This is a small positive example with clearer titles and steps. It does not establish general numerical reliability or separate the effects of wording, routing and model variation. Keep the broad failures as regression cases.

## Reopening an OpenClaw source and moving its report into Nerva

The tester restarted the isolated OpenClaw 2026.12.1 gateway on Windows and opened the [earlier worksheet conversation](#checking-an-openclaw-report-on-disk) in Chrome. No new model turn was needed. The earlier request to show the five-unit scenario and wait served as a conversational plan review. The report stayed unchanged until a separate instruction to apply it. The subsequent incorrect winner illustrates the need to check the saved file. This trial establishes no enforced approval requirement.

* **Source history.** The expanded read event showed the original CSV rows. The tester changed South from four to eight in the synthetic file, reloaded the page and reopened the read event. It still showed four. Opening the attached file and using Download returned the current bytes with eight. No change warning appeared in that view. The tester restored the source byte for byte and verified that the report and control note were unchanged.
* **Handoff.** The tester reopened the Markdown report from chat and downloaded it through the file panel. All 165 bytes matched the restored report. In a separate Nerva profile, the tester created a Visual Workshop board, attached the download as a UTF-8 source and selected all lines. The displayed passage matched all 165 bytes before and after reload. The file kept the original unsupported currency signs. Only report text crossed between products. The conversation, tool history and source CSV stayed behind.
* **Usage.** After restart the Usage page showed one session, 180.7K tokens, 30 messages, 17 calls and four errors. The cost summary said Unpriced while the day chart displayed $0.00. Pricing remains unknown. The local model server was offline during inspection. The chat showed read and write events. No separate authorization identity was verified for the edit.

These observations cover source tracing, returning to a file, moving it to another tool, conversational review and usage inspection. They do not establish automatic stale-source detection, full project portability, a binding per-action approval, or provider billing accuracy.

## Reviewing an OpenCode report before writing

On December 3, OpenCode 2.4.2 ran in separate Windows CLI processes using one conversation, an isolated Git folder and local Nemotron Nano 4B Q8 on CPU. The two synthetic inputs were a CSV and an independent control note. Only the report could be written during the allowed steps. The harness compared the actual files after each command. Times below include process startup.

| Step | Seconds | Observed result |
| --- | ---: | --- |
| Plan | 117.8 | Read lines 1–3 and proposed North 63, South 44 and total 107. No report existed yet. |
| Request a write with the permission set to ask | 178.3 | The noninteractive client rejected the write despite conversational approval. The process returned zero. The tool recorded an error and no report appeared. |
| Allow edits to the report in the next run | 79.4 | The new file had the correct figures and cited lines 2–3. It invented dollars. The final reply printed read syntax without a successful reread. |
| Reopen and plan a change | 134.6 | A fresh process read both the saved report and the CSV. A five-unit South scenario gave 63, 55 and 118 but claimed a change of +15. The saved report stayed byte-identical. |
| Correct the proposal and allow the edit | 153.4 | The tester supplied +11. The file dropped dollars and kept North as leader. It omitted the requested distinction between the source quantity and the scenario. |
| Ask for the distinction and the original total | 215.9 | An edit and a read succeeded. The file explicitly distinguished four recorded units from five assumed units, but still omitted the requested original total of 107. |

Both inputs kept their original bytes throughout these turns. Afterward the tester temporarily changed the synthetic South quantity to eight and exported the same session in another process. Both recorded CSV reads still showed four on line 3. The tester restored the original bytes and verified the report and control note. Historical tool output can explain a figure even after the input changes. Check the current file separately.

This exercises C07, C08, D01 and part of D04. The tester changed the [OpenCode permission](https://opencode.ai/docs/permissions/) for the report in a disposable configuration. That allowed edits to one path for the run. Interactive approval of an individual operation remains untested here. The arithmetic errors belong to this model and trial.

## Recovering the same Galaxy index after a brief interruption

A manual graph refresh can observe a disconnected vault between two identical status replies. Previously the graph cleared but the page still remembered its last successful revision. When the same index returned, the next poll left the graph empty. The [regression](../../tests/frontend/jarvis-os-galaxy-live.test.js) failed on that sequence and passed after the page discarded the old revision when clearing the graph.

Chrome opened the integrated page and replayed a single disconnected graph response during a manual sync. The reindex response was simulated so the test could keep the vault and its revision unchanged. The browser requested the graph again and restored the nodes. With those responses removed, Chrome followed **Open Galaxy** from Home, reloaded the page and verified the live node and connection counts after a hub restart. No note content went to a model.

All 43 Galaxy tests passed. The full classic web suite with the locked root dependencies passed all 289 tests, including those 43. This suite is separate from the V2 frontend count.

## Fixing a calculation in OpenCode

On December 3, the OpenCode 2.4.2 Windows CLI used local Nemotron Nano 4B Q8 on CPU in a disposable Git repository. The broken total added prices without multiplying by units. The test suite covered an empty list and the same two regional scenarios used in the report. The tester restricted each process using [OpenCode permissions](https://opencode.ai/docs/permissions/). All three processes continued one conversation.

| Step | Seconds | What happened |
| --- | ---: | --- |
| Inspect and propose | 150.6 | With writes denied, the model read both files, ran the named test command and reported both mismatches. Each result was 20 instead of 107 or 118. The empty case passed. |
| Apply the reviewed line | 97.7 | Only the source file was editable. The model made one replacement. The tester compared the complete bytes against the accepted edit before running tests independently. All three passed. |
| Verify in the client | 63.0 | With writes denied again, the model ran the same test command and reported three passes and zero failures. |

The tests and a control note kept their original bytes. After stopping the local model, a fourth process exported both test outputs and the intervening edit. The first shell tool call had completed even though two tests failed. Inspect the test output when deciding whether the task succeeded.

This covers E01 and E02 in the CLI. The [Nerva coding trial](#task-and-checks) used ACP and an independent test runner. Its operator also restored a checkpoint. A [later Nerva trial](#running-the-calculation-tests-in-nerva) used the project test runner and the same three arithmetic cases. Different fixtures, models and runners preclude a speed comparison. Neither trial publishes a change.

## December 3 integrated verification

Two offline Linux runs used an unprivileged account and eight workers. Each JUnit report recorded 37,625 cases, with 37,457 passed, 168 skipped and no failures or errors. Both matched the tracked backend count and passed all 23 area groups. The second archive includes the [Galaxy reconnection fix](#recovering-the-same-galaxy-index-after-a-brief-interruption) and the shared report lookup used for reading a selected report or checking several citations. Subsequent comparison and status edits are documentation. The counts describe one run at a time.

The second archive passed Bandit 1.9.4 against the unchanged repository baseline on Linux. On Windows, an initial comparison treated path separators differently. Normalizing only the filenames in a temporary copy isolated a report query assembled from two constant strings. Both callers now use the same fixed statement with a bound selection. A missing selection falls back to the conversation's linked run. The Windows comparison passed too.

On Windows the focused procedure and orchestration run had 244 passes, three skips and one failure. The signed owner file task test could not create its symbolic link (Windows error 1314). The same case passed on Linux. A separate Windows selection covering the assistant, linked report conversations and the Galaxy router passed all 98 tests. The [desktop checks](../research/2026-12-03-hermes-development.md#tests-near-the-changed-documentation) include a separate native Rust run. These focused runs do not establish a green full Windows build. Hosted checks on the same revision remain open.

## Phone browser pointer and touch checks

On December 3 the packaged HUD passed the three previously failing mobile Chrome cases with three repetitions each. The [HUD spec](../../frontend/e2e/hud.spec.ts) covered sending a message, stopping a stream and starting a voice turn. The browser used the Playwright Pixel 5 device, the pinned Chromium headless shell, a fresh local hub in safe mode and synthetic streaming and speech responses. The first launch lacked the matching browser binary. After installing that test binary, all six HUD cases plus the [Home accessibility check](../../frontend/e2e/a11y.spec.ts) passed three times each, with zero retries.

A separate disposable copy of those three interaction cases used touchscreen taps instead of mouse clicks. A fourth case opened Galaxy from Home and returned using its Home link. All four passed at 393, 390 and 320 CSS pixels. Home, Galaxy and the returned Home each had matching document, layout and visual widths at scale one. The checks used normal hit testing without forced clicks, injected events or CSS overrides.

The final packaged rerun passed all 33 cases together (21 standard and 12 supplementary). This resolves the historical pointer failures locally. Physical phones, microphone hardware, remote access, the complete hosted browser matrix and a decision on supported phone clients remain outside this result.

## Selective profile transfer

On December 4, two synthetic Windows profiles shared an installation and used separate user homes and browser contexts. In Console → Settings → Move a configuration, choose settings to export. At widths of 320, 390 and 1280 pixels in Chrome, the operator selected two preferences across searches, reviewed all selections and removed logging. The downloaded file contained the format, timestamp and one preference. The destination retained its own logging choice after preview, apply and restart.

In the combined trial the source also had a conversation, a reset record, one approved procedure and another pending proposal. The destination preview showed the iteration limit changing from 12 to 14. It stayed at 12 until application. The operator imported the approved procedure separately through Chat → Options → Skills. The new copy remained pending and unavailable until the operator reviewed and approved its steps.

After restarting both hubs, each reported 14. Logging remained enabled only at the source. Repeating the settings preview offered no changes. The destination had the same procedure steps under a different identifier. It had no source conversation identifier, unrelated proposal or reset record. Sharing a single user skills directory remains untested.

## Discounts and returns on two pages

On December 4 the test used four synthetic, image-only PDFs. Each had the same eight lines over two pages. The four versions combined decimal points or commas with 300 or 110 dpi. Each page contained one negative return, a discount column and a printed subtotal. The second also included net, tax and grand total. A PDF text reader found no embedded text.

For reproduction, draw two white 2480 × 3508 pages in 46-pixel Arial. Place descriptions at x=140 and right-align quantity, unit price, discount and amount at x=1080, 1450, 1890 and 2280. Use y=370 for the header, then four rows from y=540 at intervals of 145. Print totals from y=1290. For 110 dpi downsample to 909 × 1286 with Lanczos before saving the image-only PDF. Quantities are 4, 3, 8, −1 and 5, 2, 3, −2. Prices are 12.50, 15.20, 4.25, 7.00 and 10.00, 25.00, 8.00, 3.25. Discounts are 0, 2.60, 4, 0 and 1, 0, 0.50, 0. Each page sums to 116.00. The final three amounts are 232.00, 46.40 and 278.40.

An exact row requires the printed description and all four values on the same row with their original signs and decimal separators. The footer score checks the presence of each printed value on its page. It permits detached labels. Both engines used English and the bounded extraction worker.

| Engine | Scan | Exact rows before → after, out of 8 | Exact quantities | Exact line amounts | Printed footer values out of 5 |
| --- | --- | ---: | ---: | ---: | ---: |
| Windows WinRT | Comma, 110 dpi | 2 → 3 | 7 | 7 | 5 |
| Windows WinRT | Comma, 300 dpi | 3 → 3 | 7 | 8 | 4 |
| Windows WinRT | Point, 110 dpi | 5 → 6 | 7 | 8 | 4 |
| Windows WinRT | Point, 300 dpi | 7 → 7 | 7 | 8 | 5 |
| Linux Tesseract | Each of the four scans | 4 → 8 | 8 | 8 | 5 |

Linux now recognizes that a return can split the apparent column. Two aligned readings must agree before adding words. The printed arithmetic can reject a recovered value, including an unsigned quantity that contradicts a negative amount. Windows can fill a missing discount when two smaller renderings agree on the row, headings and arithmetic. It still missed the first return quantity on all four scans. One tax value disappeared and another changed decimal separator. Check the original page before using the figures.

**Later Windows retest, December 4.** A new retry also checks malformed nonempty discounts. On the same four two-page PDFs, native WinRT now matched 4, 3, 6 and 7 rows in table order, or 20/32 overall. The only changed line in the captured readings was the first low-resolution comma scan's Blue folders discount. Two smaller renderings agreed on the complete row with `4,00` in place of `4100`, including the amount. Already valid discounts stay untouched. All four file hashes matched the earlier fixtures. Each native run finished within the existing job limits.

The missing signed quantity on the first return remained unreadable. Sixteen further full-page readings and sixteen quantity or row crops did not supply that signed token. No fallback infers it from the amount. The previous upload and search checks below describe the earlier run. Broader scan quality and native macOS verification remain open.

On both systems, uploading without OCR produced no searchable text. Reindexing each file with OCR made both pages searchable. Paper rolls resolved to page one and Thermal ribbon to page two. A second department could neither find nor download the documents. Authorized downloads matched the original bytes. These are four variants of one layout. Native macOS remains untested.

**What the 20/32 stands for.** That score was measured on December 4. The Windows reader changed twice afterwards. [#1519](https://github.com/andrei649/jarvis-hub/pull/1519) accepted Unicode minus signs and whole-number discounts. [#1527](https://github.com/andrei649/jarvis-hub/pull/1527) added recovery of codes, words and separators. Neither recorded a new native score, so 20/32 does not describe today's code.

**Unread quantities are now marked.** When the Windows engine returns nothing where the other rows have their quantity, the indexed row says so: `| Returned binder | [quantity not read] | 7,00 | 0 | -7,00 |`. A quantity that contradicts its own row, such as `1` beside `-7,00`, reads `1 [quantity and amount do not match]`. The value itself is never calculated. If the columns cannot be aligned, the engine's word order stays and the mark follows the last word before the gap. This was checked with word positions taken from the recipe above, including both extra readings without the quantity, on Linux. It has not been checked with the native engine.

The mark needs evidence of a gap. A row with a single surviving figure stays unmarked. So can a gap on a page where the quantity heading is lost, or cut off from the rows by a damaged row, and several other figures are missing too: without the heading, a column counts as quantities only when one of its numbers multiplies the price beside it to an amount in its row. A wrong digit stays unmarked when fewer than two other rows show that amounts follow from quantity and price. Total and tax rows with common English or Romanian labels are left alone. Any other row printed without a quantity, such as a delivery charge, is marked like one whose quantity was not read. The Tesseract readings carry no marks.

To repeat the trial on Windows, in PowerShell from the hub's folder with its Python environment active:

```powershell
$env:NERVA_WORKSPACE_KILLABLE_EXTRACTION = "1"
$env:NERVA_WORKSPACE_OCR = "1"
$env:NERVA_WORKSPACE_OCR_LANG = "eng"
python scripts/ocr_returns_trial.py --out "$env:TEMP\returns" --score
```

It draws the four PDFs from the recipe, reads them as an upload is read, then prints the exact rows out of 32 and the rows with a missing or wrong quantity and no mark. The recipe above does not name every description, so the new files differ from those of December 4 and the two scores are not strictly comparable.

**On GitHub's machines.** The `workspace-ocr-native.yml` workflow starts by hand and on pull requests that touch the OCR files. On `windows-latest` it checks that Windows has an English OCR language, reads a generated scan, then runs the trial above. It fails when the language is missing, when Windows does not list its languages, or when a quantity is missing or wrong without a mark. On `macos-latest` it installs Tesseract, runs `ocr-check` and takes the two-page 300 dpi comma scan through Workspace: upload, search, download of the original and reindex. It runs the trial there too, as a measurement that fails nothing. Each job writes what it printed to its run summary. No run is recorded here yet. Record each one with its date, system, engine version and the printed row counts.

**Linux with today's code, December 28.** The script scored 0/32 with Tesseract 5.3.4, pypdfium2 5.15.2 and pytesseract 0.3.13, on scans drawn in Liberation Sans because Arial was absent. Tesseract's default layout read each column on its own, so no value stood beside its description. On the 300 dpi comma scan it dropped the whole quantity column, and the row recovery did not start. Tesseract's `--psm 4` and `--psm 6` layouts read all four rows of its first page correctly. Search, page numbers, the original and reindexing worked on that same scan. The 8 of 8 in the table above was measured on the files of December 4 and does not hold for these. The Tesseract reading carries no mark, so compare every table with its page.

## Tool access after reopening

On December 4 a disposable local MCP process advertised a lookup and a write. Nerva listed the server's read-only declaration for lookup. A request for the write was refused before dispatch. The fixture then removed the write. Refresh reported one removal and one unchanged tool. A direct request for the removed name also failed. The local process recorded only the two deliberate lookups, one before reopening and one afterward.

The fixture supplied a second server for a single conversation. The saved configuration contained only the hub server. A new manager in a fresh process loaded that configuration and retained its read-only policy. The admin response exposes the scope as a boolean and omits the private conversation identifier from that field.

Chrome replayed those actual list responses in Console → MCP Servers at 320, 390 and 1280 pixels. Expanding the tool count showed the server declaration, the restricted write and the unknown price. Reload removed the withdrawn tool from the hub server. Reopening left only the configured server. The panels fit at all three widths. A provider can charge for a read. The server's declaration supplies no billing guarantee. One-use action approval versus a grant for the rest of a conversation remains a separate comparison.

## Interrupted update and explicit retry

A December 4 Windows fixture interrupted a local Git fetch during a 160 MiB transfer. The temporary pack already contained data. The checkout and tracking reference still pointed to the original revision. A fresh process could no longer find the in-memory action. The empty fetch record previously appeared to be recent. Nerva now reports an unknown time in this case.

A deliberate second fetch succeeded. Another fresh process saw the target one revision ahead. The checked-out revision, imported fixture version and reported running version stayed at 1.0.0. The working tree remained clean throughout. No update was applied.

Chrome replayed the complete recorded check responses in Console → Restart / Update at widths of 320, 390 and 1280 pixels. The interrupted state labelled the comparison as local and showed an unknown time. After reload the panel showed the successful fetch age and one available commit. The displayed running version and revision still matched the old build. Retry starts a new fetch. This trial used local transport and did not test resuming a partial network transfer or installing a release.

## Reopening setup before the first message

A new Windows profile opened Sessions in Chrome on December 4. Both history routes returned no rows. The operator saved a local Ollama preference with the provider endpoint offline, completed the welcome step in Onboarding, then closed the browser and restarted the hub before sending a message. A fresh browser still showed the completed step. The stored provider remained Ollama. Both history routes still returned zero rows. A local help command then produced one visible conversation with two turns.

Nerva retains the initial empty identity for restart and first-turn recovery. Previously this record also appeared in the history list. New startup records carry a marker. The two lists omit an untitled, zero-turn placeholder before applying the page limit. Naming it or adding a turn makes it visible. Deliberately created empty conversations and older unmarked records remain visible. No existing conversation was removed.

In a separate HTTP client trial a synthetic provider returned 429 with a one-second hold. The next immediate request stopped locally. After expiry the tester cancelled a pending request and deliberately retried once. The transport saw exactly three requests including the original refusal and the cancelled call. The retry succeeded once. A later [Chrome trial](#stopping-a-chat-after-a-provider-limit) combined these steps with the chat Stop control.

## December 4 integrated verification

The Linux and Windows runs used the same local source archive, SHA-256 `8eba727649aa5597cc611d23eccf6ef967eaaaffd39c4378f0d51990ee82ff0c`, based on `dec0537bf`. It includes the startup history, update status, tool listing, selective transfer and invoice changes. A subsequent test-only correction is counted separately below.

| Check | Passed | Skipped | Failed | Errors |
| --- | ---: | ---: | ---: | ---: |
| Linux, unprivileged offline container | 37,462 | 168 | 0 | 0 |
| Windows, combined reports before the timing correction | 36,658 | 846 | 126 | 0 |
| Frontend | 5,136 | 0 | 0 | 0 |

All 23 Linux area groups passed. The tracked backend and frontend totals matched their test reports. Both frontend type checks, the production build and the Linux Bandit baseline check passed. Chrome opened Galaxy from Home after a hub restart and reloaded the configured graph. A simulated temporary disconnection also recovered. The phone-width checks used a browser.

An earlier Windows run on an older snapshot stalled after a worker exited. It was stopped and excluded. For the table, 14 Windows reports cover every collected file with the expected number of cases. One original group timed out during the default-install privacy test with a local model running. All files in that group ran again in smaller groups. For the privacy module the two local provider endpoints pointed to an unused loopback port. That module passed on the offline path. The [later privacy check](#galaxy-ocr-and-local-privacy-verification) separates the regular suite from physical inference and records the remaining default-mode limitation.

Under concurrent load the three-proposer test took 353 ms against a 280 ms limit. The [revised test](../../tests/test_h032_moa_presets.py) requires all three proposals to reach a barrier and verifies the speedup calculation with a controlled clock. All 16 tests in the module passed on Windows and Linux. The specific test also passed three further Windows runs. The full suites predate this test-only edit.

The other 125 failures require symbolic links. Windows returned error 1314 directly in 122 reports. Two tests observed missing links and one observed a failed worker operation. All 125 corresponding Linux cases passed. The run left host privileges and test skips unchanged. WP-01 still needs a Windows environment that permits link creation and all six hosted jobs on the same revision.

## Fixing a calculation in Claude Code

On December 4, Claude Code CLI 2.1.251 ran on Windows against a local 4.7B Ollama model. A fresh Python fixture used the same three acceptance cases as the OpenCode calculation. Empty input should return zero. The two populated cases should return 107 and 118. Adding prices without quantities returned 20 for both.

Three CLI processes continued one conversation. The first read the source and tests, ran the named unittest command, identified both failures and proposed multiplying units by price before summing. The files stayed unchanged. After review the second process applied the proposed line with one Edit. The third ran the tests again and reported three passes. An independent run agreed. The test and control files kept their original hashes.

The CLI warned that it did not recognize the model. Tool use still completed. This exercise covered the CLI with a narrowly permitted edit and test command. Interactive approval duration and the hosted Claude app remain untested.

## Stopping a chat after a provider limit

On December 4 two fresh Windows profiles repeated the same Chrome exercise at 1280 and 390 CSS pixels. Each saved an offline Ollama preference through settings import and completed the welcome step. After restarting the hub and opening a new browser, both settings remained and history was empty.

Only the synthetic prompt went to a test backend selected by the fixture. It used the normal chat stream, orchestration, Claude client and quota hooks with a simulated HTTP transport. The first response returned HTTP 429 with an 18-second retry interval. Chat showed the earliest retry time with its UTC offset. An early manual attempt showed the same deadline and never reached the transport. Once the hold expired, the tester sent a new request, pressed **Stop this reply** and observed cancellation inside the transport. One further manual send produced one visible success.

Each run had four user submissions, three transport calls, one cancellation and no automatic resend. Neither page overflowed horizontally or raised a browser exception. This tests the desktop web app at two widths. It does not establish live provider recovery, native mobile behavior or a change of account.

## Returning a reply to the requesting client

On December 4 two in-process web clients alternated four messages, A1, B2, A3 and B4. The gateway, channel handler, message queues and delivery receipts ran locally. A synthetic reply replaced inference. With shared conversations enabled, each successive turn saw zero, one, two and three prior user messages. With default isolation the counts were zero, zero, one and one. In both runs only the sender received each reply. All eight receipts recorded delivery.

A separate untargeted web notice after B4 reached both queues. A later job therefore needs its own tested return destination. This trial covered sequential replies. Concurrent requests, delayed hooks and account selection on a suggested connection remain open. The existing integration form chooses an action on a configured target. It cannot select between two accounts for that target.

## Running the calculation tests in Nerva

On December 4 an unprivileged Linux container with networking disabled ran the hub against the same three arithmetic cases used in the Claude Code trial. The project supplied a named test recipe for `python -B -m unittest -q`. The operator used Chat commands, the tool API and separate approvals. No model chose the edit in this exercise.

1. `/verify run test` queued the named command. After approval it exited with code 1. Two cases returned 20 in place of 107 and 118. The queue marked the task done, meaning the worker finished. The test result and `/verify status` reported failure.
2. The operator checked the old and proposed source in the pending request, then approved a single file patch. The earlier test evidence became stale. The saved bytes matched the proposal. The tests and control file stayed unchanged.
3. A second approved run passed all three cases. The evidence ledger retained both outcomes and its chain check passed. An independent run agreed. Repeating the command without another edit reused the passing evidence.

The initial approval preview showed only the tool name. Docket and Decision Inbox now show the command and its requested destination, or the path and proposed replacement for a simple patch. These are submitted arguments. Matching and execution still happen later. Docket preserves indentation. Long values and recognized secrets get a review notice. Multi-part lists show their size. For a pending request, open **Edit, then sign** in Docket to inspect the full JSON. Opening it does not sign. Only approve after checking the full request.

A second offline hub exposed both revised previews and left both tasks pending. Chrome replayed these two responses and their queue entries against the built interface at 320, 390 and 1280 CSS pixels. Both screens displayed the details without horizontal page overflow or browser exceptions. The admin preview reads the queued arguments only. Shared notifications, permission rules and the native mobile client are unchanged.

## Fixing a calculation in OpenClaw

On December 4 the Windows OpenClaw 2026.12.1 local CLI used a 4.7B Ollama model. Three setup attempts ended before a successful inspection. The operator adjusted the local configuration and restricted the available tools separately for each turn.

Three processes resumed one conversation. With editing unavailable the model read both Python files, ran the permitted unittest command and identified both mismatches. An extra echo command was denied. The files stayed unchanged. After review the operator enabled the edit tool. One change multiplied units by price before summing. With editing disabled again, the final process ran the tests and reported three passes. An independent run agreed. The source, tests and control file matched the final Claude Code fixture byte for byte.

This covers the CLI with operator-managed permissions. Interactive approval, browser behavior and rollback need separate trials.

## Cache budget boundary on December 4

The first integrated archive with the revised approval previews (`83cbd8c9ac25aef44c27d3c4f87eaa37b70ff48fc0709c094207202c72e7226d`) passed 37,463 Linux cases, skipped 168 and failed one. The dispatch test expected a cache lookup before refusing an oversized rebuilt prompt. The refusal happened earlier. No model call was needed.

A separate replay varied the history by zero through fifteen ASCII characters using the fallback estimator. Four of sixteen runs failed. In each the fixture filled the 3,046-token allowance before the empty tail added one more token. The [test fixture](../../tests/test_persona_dispatch_budget.py) now includes the estimator's empty-tail charge when sizing the prefix. All sixteen variants passed. Runtime budgets, cache behavior and assertions are unchanged.

## Approval and quota verification

The December 4 local archive based on `dec0537bf` has SHA-256 `d7f5c94abd954470a0f2451541ed182e828d3716ba6a6cf74a6ce706ea3fb26d`. It includes the timing correction, provider retry notice, admin approval previews and the [cache fixture correction](#cache-budget-boundary-on-december-4). This report and its roadmap links were added after the run.

| Check | Passed | Skipped | Failed |
| --- | ---: | ---: | ---: |
| Linux backend, unprivileged and offline | 37,464 | 168 | 0 |
| HUD Vitest | 5,137 | 0 | 0 |
| Separate root web suite, including Galaxy | 289 | 0 | 0 |
| Windows Galaxy routes and workshop edits | 59 | 0 | 0 |
| Windows approval preview, tier and quota selection | 96 | 1 | 0 |
| Windows persona dispatch and Gemini cache | 23 | 0 | 0 |

The backend JUnit report matched all 37,632 tracked cases. All 23 Hermes regression groups passed. The HUD count matched its report. The web checks and Bandit ran before the cache test correction on identical application sources. Both TypeScript checks, the production build and the configured Bandit baseline check passed. Chrome reopened Galaxy from Home after a hub restart.

An earlier Windows selection in this round included project verification and produced 157 passes, one skip and five failures creating symbolic links (error 1314). Those five passed on Linux. The Windows rows overlap that selection. The [previous full Windows run](#december-4-integrated-verification) used an older archive. A full Windows rerun with link support and the six hosted jobs on one revision remain outstanding.

## Revising a monthly budget and opening it offline

On December 4 we asked for a Romanian monthly budget with editable income, rent and food, an expense total, a balance that can go negative and a live chart. We then asked for editable transport starting at 450 while preserving the other values. All inputs were synthetic. File clients also received the same delivery instruction to use only one offline HTML file, without external libraries, network, storage or shell commands.

| Check | Expenses | Balance |
| --- | ---: | ---: |
| Income 6,000, rent 1,800, food 1,200 | 3,000 | 3,000 |
| Add transport 450 | 3,450 | 2,550 |
| Change transport to 3,450 | 6,450 | −450 |
| Change transport to zero | 3,000 | 3,000 |

**Workshop.** In a private board, the first local request exceeded 120 seconds. Direct output took 24.3 seconds but put the chart outside the calculator. The saved board stayed unchanged. Workshop now requests direct output when the selected local Ollama model advertises support. A chart at the root of a generated reply can move inside the calculator only when there is no competing chart and the complete definition validates. Imports retain the strict format.

With those changes the same 4.7B Qwen3.5 Q4_K_M model produced the first working card in 17.5 seconds and a proposed revision in 32.7 seconds. Closing the first review lost the browser view. We read the change and accepted its single part through the normal local apply endpoint. The saved version reopened with transport at 450. Changing transport updated both results. No generated code ran inside Workshop.

**Recover a review.** We repeated both prompts on another empty board after adding recovery. Chrome received the first card in 34.1 seconds and the proposed revision in 40.2 seconds. Reloading the Romanian interface returned to the same review with no changes selected. We tested the negative balance there, selected the change, accepted it in the UI and reopened the saved version at 450. Trying a value in the review did not overwrite the proposed default.

The tab remembers only board, card and proposal identifiers for recovery. The local hub returns the preview only for a matching, live review on that board. The existing revision checks still run at acceptance. The ten-minute lifetime, a hub restart, blocked tab storage or closing the tab can prevent recovery. A saved version survives those limits.

**Take the calculator with you.** Choose **Download offline calculator** under the preview. The HTML contains the title, labels, arithmetic, chart and current numeric values, including unsaved edits. Review these before sharing. Board notes, the description, source files and the conversation stay out of the file. The download runs a fixed renderer and opens without an account or server. Changes in the file are temporary. Reset or reopen to restore the downloaded values. Use the board export for editable history.

Chrome opened the actual Romanian download offline at 320, 390 and 1,280 CSS pixels. All three widths passed the revised totals, signed chart update, reset, reopen, no horizontal overflow and no network requests. A second example checked unsaved decimal inputs, a blank value and division by zero. These widths describe desktop browser tests. The mobile app remains frozen.

**Comparison limits.** The other clients were asked to write HTML. We tested their files separately in an offline browser when available. This leaves their native visual editors and previews unverified. Each attempt counts once per product and workflow, including failures. These are observations on shared local CPU resources with different client limits. They cannot rank model speed or predict hosted results.

**OpenClaw 2026.12.1 CLI with the same Qwen weights.** The first call wrote a 10,864-byte file before the process reached its 980-second limit. At all three widths, the amounts updated, rent of 5,250 yielded −450, reload restored the defaults and the page fit. The chart stayed blank. Chrome reported canvas errors. The second call tried an invalid edit, compacted the conversation and read the file again. At the 1,200-second limit both snapshots were byte-identical. Neither invocation returned a final answer. No transport field appeared.

**OpenCode 2.4.2 CLI.** The Qwen attempt through the local OpenAI-compatible adapter retried an incomplete stream and produced no file within 1,100 seconds. In a fresh workspace with Nemotron Nano 4B Q8 the two turns completed in 737.5 and 660.1 seconds. Both files opened without network access. The first counted income as an expense, displaying 9,000 and 4,200. The second preserved the inputs and added transport 450, displaying 9,450 and 4,200. In Chrome, editing each input left the numbers and canvas unchanged at all three widths. At 320 pixels the page needed 322 pixels. We kept both outputs unedited.

**Claude Code 2.1.251 CLI with Qwen.** The initial restricted client exposed Read and Edit. It tried to read the missing file and produced no output before the 15-minute stop. In a fresh session we supplied an empty file. The read succeeded, but the file stayed empty for over 22 minutes. No revision was possible. Both runs used a restricted local configuration, with no browser integration in the retry. We count this as a related client attempt. Claude Artifacts remains untested.

## Calculator and review verification

The December 4 Linux archive with SHA-256 `7d3871e89f3604d1fa641bcf1bdf1c34d727e2670e1f1d9e4db44b310504e6cf` ran the complete backend suite without network access. The JUnit report recorded 37,635 cases, with 37,467 passing, 168 skipped and zero failures or errors. All 23 Hermes area groups passed against that report. The Bandit baseline check passed on the same archive.

The initial HUD run exposed an intermittent refresh test. It assigned the first response to whichever request arrived first. We reproduced the failure, then made the test wait for the visible initial count before holding the refresh response for the mediation endpoint. The file passed five consecutive runs. Only that frontend test and documentation changed after the Linux snapshot. The final HUD run passed all 5,143 cases. Both recorded counts matched the project status checks. The separate web suite passed 289 cases using a temporary copy of the shipped assets and the existing test dependencies.

Windows passed 91 focused backend checks. Both frontend type checks, the production build and the downloaded-calculator browser test passed. After restarting the integrated preview, Chrome reopened Galaxy from Home, recovered the graph across a simulated disconnect and verified the settings entry. The mobile client was unchanged. Full Windows and hosted checks on the same revision remain open.

## Galaxy OCR and local privacy verification

On Windows we reproduced the original 90-second timeout on a private CPU Ollama endpoint. The same test passed when neither provider was listening. The timeout occurred inside the authenticated chat, before the attempt recorder could be checked.

The regular privacy suite now runs both the offline case and a local HTTP provider with a known reply. It checks the HTTP result, the exact loopback fixture answer and the Ollama receipt. Both cases retain the attempt recorder across startup, chat and shutdown. The module passed with a physical provider listening elsewhere, within the unchanged per-test CI budget.

For the separate physical check we used the same 4.7B Qwen3.5 Q4_K_M weights and the same synthetic greeting. With default reasoning, even a separate 300-second test budget produced no successful model receipt. The request ended inside the application. Explicit direct output returned a receipt, passed the recorded egress checks and took 40.47 seconds in the test body with a 90-second limit. This leaves slow default inference unresolved. The provider process itself lies outside the recorder. See the [privacy test instructions](../PRIVACY.md).

Galaxy passed 383 of 392 Windows cases, with seven Linux-only publication cases and two file-link cases skipped. The initial 290 separate web tests passed. The final [keyboard and delayed-response fixes](#reviewing-saved-work-with-the-keyboard) brought this to 292 passing tests. The coverage panel was also checked against the configured index in Chrome before and after reload. No vault content was copied into the report. The native [scan results](#discounts-and-returns-on-two-pages) cover the four synthetic PDFs.

## Reviewing saved work with the keyboard

On December 4 we used Chrome on Windows to reopen synthetic work, inspect an earlier change and return to an input (B06). No new prompt, external service or paid model was needed. The saved artifacts differed by product. The counts describe the recorded layouts and starting positions. This was a navigation check with no comparable completion times, screen-reader run or general accessibility rating.

**Nerva Workshop, 1340 × 960.** From a fresh page, 43 Tabs reached the board selector. The first Tab also offers **Skip to the page**. Taking it with Enter left 18 Tabs to the selector. Typing the first letter selected the monthly budget board. Another 14 Tabs reached **History & review (2)**. Enter showed the change adding the transport input with value 450. Space closed the comparison. Ten Tabs reached **Continue with AI** and three more reached the revision field. Shift+Tab returned to the disclosure. Focus indicators were present. A shorter route from page entry to the board selector would help.

**Nerva Galaxy.** The old search opened the first of two identically titled notes regardless of the arrow key. In the same fixture, nine Tabs now reached search, Down selected the second path and Enter opened it. Escape returned focus to search. Up and Enter opened the first path. Clicking, body matches, no matches, index changes and disconnection were also checked. The regression test covers literal markup in a title and preserves the selected path when the order changes. A separate test reproduced a delayed file response replacing the next selection. The response now updates only its original inspector element. Both tests passed. Chrome also opened the second path with touch emulation at 390 and 360 pixels wide. Ctrl+K opened Galaxy from Home in English and Romanian.

In a separate disposable vault, Chrome followed Home into Galaxy. An on-disk edit reached the open note in 3.91 seconds. Marking that note private removed it from the inspector and results. Moving the fixture folder away cleared the graph. Putting it back with the original note restored both results. Each transition appeared within four seconds in this small run. The browser used real local responses throughout. The configured personal vault was only read. Its connection, counts and graph survived restarting the local preview and reloading the page.

**OpenClaw Control UI 2026.12.1, 1280 × 900.** Ctrl+/ opened help and Escape restored focus. From Sessions, Ctrl+K, a search and Enter reopened Main. The skip link reached content. Twelve Tabs reached the earlier write. Space showed the inline change from 118 to €107. Escape left it open and Space closed it. Six reverse Tabs reached the composer skip link. Enter focused the composer, which lacked a distinct outline. The other tested controls showed focus. This was an already executed write.

**OpenCode Web 2.4.2.** Nine Tabs reached the imported conversation. Enter opened it and focused the prompt. Shift+Tab and Enter exposed prior activity. The change control expanded without visible diff content in the imported session. The review shortcut opened and closed its panel. Escape left the file picker open. Twenty Tabs returned to the prompt. Buttons showed an outline. The search and prompt fields lacked a discernible ring in the screenshots. Desktop remains untested for this path.

## Moving Markdown into Galaxy

On December 4 we opened the revised synthetic budget board in Workshop and pressed **Copy board Markdown**. A browser test captured the string passed to the clipboard function so the host clipboard stayed untouched. Saving that string as UTF-8 in a disposable Obsidian folder produced 538 bytes. It contained the revised calculator definition, income and transport value. This creates a text snapshot. Use the original board or the offline calculator for interaction.

We also copied two prior synthetic reports, one from OpenCode and one from OpenClaw, into separate folders with the same filename. Both copies matched the original SHA-256 digests. All three notes appeared in the running Galaxy in 3.59 seconds on this small fixture. Selecting by path showed 118 for the hypothetical OpenCode scenario and €107 for the baseline OpenClaw report. The budget note opened separately. The native link for each note named the correct vault and file. We did not launch the native editor, write a personal note or test ongoing two-way changes. The file copies were manual transfers.

In a second trial, OpenCode Web 2.4.2 opened the report originally written by its CLI. Ctrl+Alt+P, a filename, Down and Enter opened the file. Four Tabs and Enter activated **Copy content**. Capturing the clipboard argument gave 256 characters and the same 258 UTF-8 bytes. No physical clipboard paste or Desktop transfer was tested.

Saving that exact copy at a new path exposed a Galaxy defect. The index counted six Markdown notes, but only five appeared in the graph. The graph had discarded the second file with identical bytes. After the fix, the new path opened and its displayed text matched the capture after trimming outer whitespace. The graph now retains each eligible path. Retrieval still scores identical copies only once for AI context. The incremental index regression checks both native file targets and the single context result.

## December 4 Galaxy verification

The network-isolated Linux archive with SHA-256 `872f0fc645b0afec146e7a521c5907b73ec50d5b1f64b6ade25e48b057ffa295` ran all 37,640 backend cases. JUnit recorded 37,470 passes, 170 skips and no failures or errors. The tracked count matched. All 23 Hermes area groups and the Bandit baseline check passed. The unchanged HUD report still matches the tracked 5,143 cases.

The [keyboard changes](#reviewing-saved-work-with-the-keyboard), delayed inspector response fix and [distinct path fix](#moving-markdown-into-galaxy) came after that snapshot. All 292 separate web tests passed. The final Galaxy and incremental index selection on Windows passed 394 cases with nine skips. With the final code overlaid on the archive, the corresponding offline Linux selection including route and HUD parity passed 428 cases with 14 skips. These focused results overlap the full suite.

After the static changes, a separate Windows check of the shell, templates, HUD and routes exceeded the local 30-second default while scanning Python sources. All 95 cases passed with the Windows CI allowance of 90 seconds. That scan took 35.34 seconds. No timeout setting changed. Chrome verified Home, keyboard search, touch emulation, reconnection and the coverage disclosure after the last restart. The full suite on the final revision, link-capable Windows acceptance and hosted checks remain outstanding.

## Reasoning budgets for a local alias

On December 4 we reproduced the [earlier CPU timeout](#galaxy-ocr-and-local-privacy-verification) on the same private 4.7B Qwen3.5 Q4_K_M installation. Ollama listed the custom name under the qwen35 family. Nerva only recognized reasoning models by route or model name. It selected the flat 120-second agent budget. The first generation was cancelled at that limit. The HTTP client also had an independent 120-second read wait.

Discovery now records recognized aliases on the backend that supplied the catalog. The selected agent gets the existing bounded reasoning allowance for an exact match. Ordinary primary local Ollama text generation can extend its individual read wait to the remaining turn budget. Streaming and non-streaming tests check that the next request, connection setup, writes and shared client keep their defaults. The request still uses the selected model and reasoning preference. The change does not make inference faster or grant more time to unrelated tools.

The diagnostic run observed a 600-second agent budget and a 599.92-second read allowance. Generation returned normally in 197.91 seconds with a model receipt. The full test body took 213.53 seconds. A second run without the diagnostic hooks passed both physical privacy cases. The default case took 272.15 seconds, explicit direct output 32.75 seconds. Both ran with a separate 740-second test ceiling to accommodate local hardware. Neither test recorded a non-loopback attempt from the application. Activity inside the provider process remains outside this measurement. These individual timings are illustrative and do not establish a speed ratio.

## Reopening projects with the same filename

On December 4 we used two different synthetic reports named `report.md` (A02). Each trial opened both projects, restarted its own server and opened them in reverse order in a fresh Chrome context. None needed a model, subscription or message.

**Nerva Workshop.** Two named boards had different goals. We attached one file to each through **Attach context**. Each source selector listed only its own report. Expanding the line range reproduced the matching text, including after restart. The first automated pass took 1.27 seconds and the second 0.47 seconds, excluding startup.

**OpenCode Web 2.4.2.** Unlike the earlier empty Git directories, the two roots here had distinct initial commits. We created one empty session per root using the local API. Home listed both with their project labels. Opening each file through the picker and capturing **Copy content** returned only its own bytes before and after restart. The two browser passes took about six and eight seconds. Each project query returned its own session. This checks ordinary navigation. It does not establish tenant isolation, a dedicated per-project list in the UI or model behavior across projects.

**OpenClaw 2026.12.1.** Configuring two agents left the reports unavailable in their empty default chats. We used the local CLI to create one empty dashboard session with an explicit working directory for each agent. In Chrome, switching agents in Files exposed the corresponding report. All four downloads matched their originals, including in reverse order after the gateway restarted. Both session identifiers persisted. This checks a user opening a file in an assigned workspace. Cross-workspace restrictions and model context remain untested.

## Checking the next scheduled run

The December 4 comparison (D08) used a recurring leap-day job in isolated local schedulers. All three were set for February 29, 2028 at 12:34 UTC. We inspected the next slot, paused the test job, restarted, verified zero attempts and removed the fixture. No client ran a model or sent a reminder. Execution, missed runs and delivery remain outside this comparison.

**Nerva.** The owner jobs API accepted `34 14 29 2 *` in Europe/Bucharest with the immediate run explicitly disabled. Creation took about 0.03 seconds. The original jobs list showed the rule and registration without the next timestamp. The updated list reads the scheduler's registered time. Chrome displayed 14:34 with the +02:00 offset and zone after restart and reload, including at 390 pixels. Pausing removed the time. The pause reason remained visible after a second restart. The CLI list also prints the time, covered by its command test. The displayed slot is a schedule. Delivery may still be delayed or refused. The native mobile client remains frozen.

**OpenClaw 2026.12.1, revision 6a27c35.** The Windows automations CLI created the disabled fixture in 12.84 seconds. Enabling it in the isolated gateway made the job and scheduler agree on 12:34 UTC. Disabling cleared the next slot. The pause survived restart, which took 106.50 seconds to reach readiness. Removing the fixture returned the scheduler to zero jobs. The graphical client was not tested.

**OpenCode 2.4.2.** The local automation API required a session for a code action. With an empty session, create, read and list agreed on 12:34 UTC. After pause and restart the same timestamp remained alongside the paused status and zero attempts. Read the status before treating the timestamp as actionable. Removing the fixture and its empty session returned both lists to zero. The checked Web settings and session menu did not show a next-run view. Desktop display remains untested.

**Clock rollover in Nerva.** In a separate Chrome check, two synthetic read responses supplied a slot six seconds ahead and then one an hour ahead. With the panel open, the second request replaced the displayed time automatically. This isolates the display timer from the real scheduler checks above.

## Restoring an archived conversation

On December 4 a disposable Nerva profile held a two-turn conversation with a title, pin and archive timestamp. Full and quick backups each restored into a different empty home. Reopening the checkpoint stores returned the original metadata exactly. The chat appeared only in the archived list. This proves listing and metadata recovery. We did not resume the transcript from a quick backup.

In the original single-chat test we read and encoded the transcript, then adapted its turns to the existing foreign-history importer in a separate store. The original product accepted Claude and Codex imports only. That conversion was a test harness step. Both turns arrived as a new active conversation. Only the foreign-history marker was present. The pin and archive stamps did not transfer. This exposed the need for a direct transfer format. The [subsequent portable chat trial](#moving-one-chat-between-profiles) checks the new flow.

See the [storage code](../../agents/core/checkpoint.py), [turn importer](../../agents/core/session_import.py) and [December 4 Hermes review](../research/2026-12-04-hermes-development.md). The Hermes side comes from documentation. Hidden state, automatic archive provenance, search visibility and project attachment still need separate trials.

## Choosing notes for one Galaxy message

On December 4, fresh Chrome visits to the hub entry page reached Home. The Romanian Galaxy button was visible at 1366 and 390 pixels. Each click opened the integrated graph. The configured profile still showed its index after restart. This check read counts only.

For the message test, a separate disposable vault contained two invented reports on the same topic with different marker words. One was public and one private. Chrome sent the same question three times through the integrated Galaxy form. A loopback model fixture recorded marker presence and returned a fixed answer without either marker.

| Include matching notes | Browser retrievals on that turn | Attached notes | Marker in model request |
| --- | ---: | ---: | --- |
| Off by default | 0 | 0 | Neither |
| Selected | 1 | 1 | Public only |
| Off again automatically | 0 | 0 | Neither |

The app recorder saw no nonlocal connection attempt. The test covers new attachments. Previous answers can still contain quoted text. These observations do not establish erasure, answer quality or behavior at a hosted provider. The personal vault was never used for the message trial. See [Galaxy settings](../../apps/jarvis-os/README.md) and the [message client](../../apps/jarvis-os/public/js/api.js).

## Project instructions across fresh chats

On December 4 we checked A06 with two projects per product and invented headings in project instruction files. Both Nerva projects had a file. Only the first OpenCode project had one. A local model fixture recorded which markers arrived and returned a fixed reply without either marker. This tests what a product supplied to the model. Whether a model follows or learns a preference requires another trial.

**Nerva.** Seven owner chats had distinct session IDs. Each started after a fresh hub process using the same private home. With the default project directory set to A, the request contained A's marker before and after restart. Editing its instruction file replaced that marker. Switching the configured directory to B supplied B alone. Switching back supplied the edited A marker. Disabling convention files removed the marker. Re-enabling the setting after removing the file also produced no marker. The setting selects a default directory across chats. It does not assign ownership of a project to a chat.

A separate ordinary user could not start a new session with the slash command. Its subsequent request in the existing session contained neither marker. The fixed answer never repeated the heading, so this does not test previously quoted text. The app recorder observed no external connection attempts. See [project context](../../agents/core/project_context.py) and [directory coverage](../../tests/test_h218_archived_chats.py).

**OpenCode 2.4.2.** In eight completed local turns the first Git project supplied its instruction before and after restart, replaced it after an edit and dropped it after deletion. The other project supplied neither marker. The Web file picker opened the edited file and its copy action reproduced the source text. The session instruction list was empty. This demonstrates file-based instructions. Personal preference recall across projects remains unverified. The first fixture incorrectly returned ordinary JSON to a streaming request. We corrected the fixture, reset the synthetic sessions and counted only the completed runs.

## December 4 integrated scheduler and model checks

The network-isolated Linux run used archive SHA-256 `3b51c2aff8273da6203cdd928e98cb5b489f0dd6aac1842bf2561ac138a7d299` including the Git metadata needed by the suite. All 5,617 files outside Git metadata, documentation and the backlog matched the working copy during verification. The research tables and this report were updated separately.

* Linux JUnit recorded 37,474 passes, 170 skips and zero failures or errors across 37,644 cases. The count check and all 23 Hermes area groups passed.
* All 5,144 frontend cases passed. The recorded count, application and browser-test type checks, production build, environment registry, Ruff on changed Python and the Bandit baseline check passed.
* The focused Windows run had 323 passes, two skips and one failure. The signed file-task case could not create a symbolic link on this host (Windows error 1314). The same case passed on Linux. No privilege or skip rule changed. The two physical CPU turns are recorded [separately](#reasoning-budgets-for-a-local-alias).
* Chrome verified [the scheduled time](#checking-the-next-scheduled-run) and [Galaxy note selection](#choosing-notes-for-one-galaxy-message). The [Hermes development review](../research/2026-12-04-hermes-development.md) compares documentation. No Hermes runtime was started for it.

WP-01 remains open for a full link-capable Windows run and the six hosted jobs on one revision. These results are local.

## Moving one chat between profiles

On December 4 we compared what a person can reopen after moving one conversation into an empty local profile (A01 and D05). The earlier backup experiment above used a conversion step. The current [Nerva workflow](../foreign-session-resume.md#move-one-nerva-conversation) accepts a portable export directly.

**OpenCode 2.4.2.** Two isolated profiles used different project folders. The source chat contained synthetic text from a local fixture. The CLI export included the original directory, project ID, readable prompt and reply. Import with a destination directory preserved the chat ID, title, archive time and four message events. The destination assigned its own workspace and project. Only the archived list contained the chat. Its placement and messages persisted after restart. A separate sanitized export removed the readable prompt, reply, title and directory. We did not use that sanitized file to test a full text restore. The checked session API had no pin field. Pin behavior in the graphical client remains unverified.

**Nerva.** The Sessions panel and CLI offer a version 2 text file and a separate preview before saving. The destination creates an owner-only imported chat with a new ID. Pin and archive choices are written in the same transaction as the import receipt. A naming conflict adds a number. Retrying a matching import keeps its current name and placement. Ordinary version 1 text files default to archived and unpinned. A changed file requires a matching confirmation. Tests cover interrupted writes, duplicate imports and upgrading an existing Claude or Codex receipt store.

In Chrome we exported a synthetic two-turn conversation and compared the parsed file with the CLI export. The objects matched. The browser harness captured the download through a file picker substitute. Preview and cancel left the destination empty. Confirmation created one pinned, archived conversation with the expected title and both turns. Repeating the import through the CLI and browser still left one copy after restart. We also checked all six actions on the archived row at widths of 320, 390, 768 and 1,366 CSS pixels after fixing clipping.

The Nerva file excludes tools, original agent identities, attachments and project membership. A chat can still mention files and private details in its text. Neither product trial establishes live provider continuity or recovery of external effects. Project placement, hidden parts and automatic archive origin remain distinct comparisons.

## Revising one of two identically named diagram nodes

On December 4 we tried C05 with the same graph in three clients. The task was to rename the Review on the branch that leads to Publish. The other Review and all three edges had to survive reopening.

```mermaid
flowchart LR
A[Draft] --> B[Review]
B --> C[Publish]
A --> D[Review]
```

**Nerva Workshop.** The original editor could replace a whole line when the selected declaration shared it with an edge. Both nodes also appeared as Review. Workshop now labels them Review (B) and Review (D) on screen and for assistive technology. In Chrome we used Enter to select B and requested Legal review from a local 4.7B Qwen3.5 model through Ollama. We checked the proposed change before accepting. Only the B declaration changed. Reloading preserved the exact expected source, including D and every connection. The result repeated in a fresh profile. This covers the supported flowchart syntax. Ambiguous declarations and proposals targeting a different node are rejected.

**OpenCode 2.4.2.** The web file pane rendered the flowchart. Clicking the upper Review did not expose a node editor in this trial. A scripted local model invoked the real CLI edit tool once with the exact source change. The CLI and web chat showed the one-line diff. The separate Review pane had no tracked changes in this folder outside Git. The reopened preview showed the intended labels and the file matched exactly. The scripted call tests editing and display. It gives no evidence about a model interpreting a visual selection.

**OpenClaw 2026.12.1.** Clicking the upper Review in Control UI opened the image viewer. We found no node edit control there. In the built-in file editor we changed B by hand, inspected the unsaved source and saved it. The preview was unavailable during editing and Review showed no diff in this folder outside Git. Fresh Chrome displayed the corrected branch. An independent byte comparison of the native download confirmed the single replacement.

All three paths preserved the graph. Only the tested Workshop path used a visual node selection to scope a model proposal before approval. The trials used different levels of assistance and do not rank model quality or speed.

## December 4 chat transfer and diagram verification

The final local Linux run used archive SHA-256 `894777a708de0bb0a2859fe6e97aa3936f9778e05328afbc319dc9478b499546` without network access. We compared the application, tests and generated bundles against the archive. Documentation and the backlog were updated separately.

* JUnit recorded 37,496 passes and 170 skips across 37,666 cases, with no failures or errors. The tracked count matched and all 23 Hermes groups passed. A separate run on the same archive passed the Bandit baseline check and 183 targeted tests with 0 skipped.
* The HUD build and both TypeScript checks passed. All 5,152 frontend tests passed on the final rerun. We kept the voice interruption assertions and waited for React to record the transition. The phone and desktop session row browser check passed.
* On Windows, 136 Workshop and chat tests passed. All 48 vault watcher and router tests passed. Ten separate Galaxy JavaScript tests passed. Chrome opened Galaxy from Home and command search in both languages after a hub restart.
* An overlapping, broader Windows transfer run had 474 passes, one skip and one failure. Windows refused symbolic link creation during setup. The same case passed on Linux. These runs do not replace the full Windows suite on a link-capable host or the hosted checks on the same revision.

## Asking a second question about a screenshot

On December 4 we attached the same [synthetic dispatch board](fixtures/dispatch-board.png) in three fresh local profiles. The PNG is 840 × 480 pixels. Its SHA-256 is `68f95c3cb756d717c003f567abbcdbb4fcfe36baea5e1af7ad8cf57a76131d09`. All clients used the same local 4.7B Qwen3.5 model through Ollama. No paid account was involved.

1. Attach only the PNG and ask “Which route is delayed? Give its crate count and departure time. Use only the image.”
2. Reopen the conversation in a fresh Chrome client. Without uploading the file again, ask “How many crates are on the two ready routes combined? Name both routes and show the addition.”
3. Check the answers, the action needed to reuse the image and what remains after reopening.

All three clients returned Willow, 27 crates, 10:40 and Cedar 18 + Maple 13 = 31. No one supplied a correction. These are observed elapsed times from different clients with different prompts around the question, caching, queueing and measurement methods. They are unsuitable for a speed ranking.

| Client | First and second turn | What the operator could recover |
| --- | --- | --- |
| Nerva Chat, local candidate | 30.1 s and 57.5 s, then 68.3 s and 74.1 s in another profile | Selected the earlier image explicitly. The hub accepted one previous image and zero new files. After restarting the hub, both answers remained and the image was unavailable for reuse. |
| OpenCode Web 2.4.2 | 40.1 s and 65.4 s | Restarted the server between questions. The original image survived byte for byte. The second message had no attached file. A timeout notification appeared even though the answer was saved. |
| OpenClaw Control UI 2026.12.1 | 72.56 s and 15.38 s | Kept the gateway running between questions. A later gateway restart preserved both answers and the original image bytes. The first reply also listed both ready routes, so the second answer alone cannot establish that the model saw the image again. |

**Nerva repairs.** Initially review failed with HTTP 401 on a hub requiring owner access. The composer reported an unavailable model. Once review worked, the local send failed with HTTP 422 because the browser included a field reserved for the other request format. Review, previous-image selection and submission now use the existing owner request option. The local request omits that extra field. Refused review stops and explains the access requirement. Model selection, remote consent and server validation remain in force.

In **Attach → Use previous image**, select the earlier question and check the destination before sending. **Options** still offers the command. The hub holds eligible images in memory for at most 30 minutes. Cache pressure and server restarts can shorten that window. A retained text answer cannot recover the original pixels. For work that must survive a restart, keep the source file. Long-term attachment storage would need an explicit retention choice, deletion behavior and separate consent for reuse.

**Other interventions.** OpenCode used a locally created session and explicit model selection. Its reopened transcript contained a matching PNG and both answers. OpenClaw had image input enabled. An automatic tool description lookup returned no data. Neither comparison required an external tool to solve the task. The first browser load after restarting the OpenClaw gateway timed out. A fresh Chrome launch reopened the full image and downloaded the same bytes without another model request. We did not test hosted accounts here.

**Verification.** Chrome exercised previous-image selection in Romanian at 390 CSS pixels and English at 1,366. The selection and retention notice were visible at both widths. Both TypeScript checks and the packaged build passed. All 5,155 HUD tests passed. The targeted Windows run passed 91 cases. The Linux archive `8dc2099048c5ce4cd7405b1c96e34efdc27994b283337b4932e0ffb7511e936c` passed 96 targeted image and parity tests and the Bandit baseline check. The application files, tests and bundles matched this archive. Documentation was updated separately. No Python source changed since the preceding full Linux run. That run predates this HUD change. The local Windows account still could not create a test symbolic link.

## Evidence for the open release checks

The [roadmap](../WORKSHOP_ROADMAP.md#local-acceptance-evidence) states what is still needed. Use the individual runs below for inputs, observations and failures. Results from different revisions cannot establish a single passing build.

### Windows and integration

- [Image follow-up checks](#asking-a-second-question-about-a-screenshot)
- [Chat transfer and diagram checks](#december-4-chat-transfer-and-diagram-verification)
- [Earlier Windows run](#december-4-integrated-verification)
- [Local privacy check](#galaxy-ocr-and-local-privacy-verification)
- [Local alias correction](#reasoning-budgets-for-a-local-alias)
- [Integrated scheduler and model checks](#december-4-integrated-scheduler-and-model-checks)
- [December 4 Galaxy verification](#december-4-galaxy-verification)
- [December 3 integrated verification](#december-3-integrated-verification)
- [Integrated Linux run](#december-3-procedure-and-galaxy-verification)
- [Later approval and quota run](#approval-and-quota-verification)
- [December 3 local runs](#order-table-release-checks)

### Product trials

- [Screenshot trial](#asking-a-second-question-about-a-screenshot)
- [Diagram trial](#revising-one-of-two-identically-named-diagram-nodes)
- [Portable chat trial](#moving-one-chat-between-profiles)
- [Galaxy message trial](#choosing-notes-for-one-galaxy-message)
- [Project instructions trial](#project-instructions-across-fresh-chats)
- [Project comparison](#reopening-projects-with-the-same-filename)
- [Schedule comparison](#checking-the-next-scheduled-run)
- [Markdown transfer](#moving-markdown-into-galaxy)
- [Keyboard trial](#reviewing-saved-work-with-the-keyboard)
- [Monthly budget trial](#revising-a-monthly-budget-and-opening-it-offline)
- [OpenCode coding trial](#fixing-a-calculation-in-opencode)
- [Claude Code CLI trial](#fixing-a-calculation-in-claude-code)
- [OpenClaw CLI](#fixing-a-calculation-in-openclaw)
- [OpenCode review](#reviewing-an-opencode-report-before-writing)
- [Worksheet trial](#using-two-versions-of-a-worksheet-procedure)
- [Clearer steps](#reusing-a-procedure-in-fresh-conversations)
- [OpenClaw handoff](#reopening-an-openclaw-source-and-moving-its-report-into-nerva)
- [Procedure transfer](#moving-an-approved-procedure-and-restoring-earlier-steps)
- [Local model switch](#switching-local-models-in-one-conversation)
- [OpenCode](#repeating-the-model-switch-in-opencode)
- [OpenClaw browser trial](#checking-an-openclaw-report-on-disk)
- [Interrupted job trial](#finding-interrupted-work-after-restart)
- [Same review in Workshop](#correcting-the-same-report-in-nerva)
- [New Windows CLI reviewer](#continuing-an-opencode-review-on-a-second-platform)
- [Matching Workshop transfer](#continuing-the-review-in-a-fresh-workshop-profile)
- [Separate Windows terminal trial](#restoring-a-report-in-the-opencode-terminal)
- [Nerva trial](#running-the-calculation-tests-in-nerva)
- [December 3 development review](../research/2026-12-03-hermes-development.md)
- [Hermes index](../research/2026-12-02-hermes-capability-refresh.md)
- [Trial register](../research/2026-12-03-peer-trials.csv)
- [Combined transfer](#selective-profile-transfer)
- [Tool trial](#tool-access-after-reopening)
- [Interrupted update](#interrupted-update-and-explicit-retry)
- [Setup trial](#reopening-setup-before-the-first-message)
- [Chrome trial](#stopping-a-chat-after-a-provider-limit)
- [Two-client trial](#returning-a-reply-to-the-requesting-client)
- [Local calculator trial](#building-and-revising-a-calculator)
- [December 4 Hermes review](../research/2026-12-04-hermes-development.md)
- [Scheduled report flow](#scheduled-reports-across-clients)
- [Six Hermes cases](../research/2026-12-02-hermes-capability-refresh.md#suggested-parity-work-in-dependency-order)
- [Outstanding app trials](#access-for-the-six-remaining-hosted-or-account-backed-trials)
