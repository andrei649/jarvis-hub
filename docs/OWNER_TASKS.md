# Owner tasks — things only Andrei can do

> The **feature** backlog is delivered — that's **v0.10.0**. The road to 1.0 is the productionization
> layer (**H23** in [BACKLOG.md](../BACKLOG.md#version-roadmap)) plus real design-partner users; this file is
> the **owner lane** running alongside it — the human-gated bits (real hardware, GitHub settings, legal,
> decisions) that only Andrei can do. Ordered queue. Created 2026-06-10 · check items off as you go.
> *2026-07-14: the 1.0 **tag** additionally requires both the AI-OS implementation program
> ([NERVA_VISION.md](../NERVA_VISION.md), ORIZONT 27–33) and its real-host v1 proof. BACKLOG A8
> names that owner-only hardware gate explicitly; hermetic reality packs do not clear it.*
> *Superseded 2026-08-28 (owner: "gates removed"; confirmed 2026-09-01; frozen 2026-09-02): the tag is
> two owner commands — the A5 licence flip, then `git tag v1.0.0` on `main` — the capability program is a
> 1.x roadmap, and A8 was cleared by the owner on 2026-08-28 (see the A9 item below).*

## Finish-line owner inputs

Updated 2026-11-27 on integrated `main`. Use a disposable Nerva profile (`JARVIS_PROFILE=finish-check`) and synthetic content for live checks. Full verification details live in [FINISH_LINE_STATUS.md](FINISH_LINE_STATUS.md).

- [ ] **Item 1 — live ChatGPT account turn pair (local → cloud → cloud with history consent).** <a id="item-1-chatgpt-turns"></a>
  The [December walkthrough](WORKSHOP_ROADMAP.md) completed the local turn and the first ChatGPT reply with history off in a private profile. Only the history-sharing turn remains in that conversation. Proceed with synthetic history only after a separate decision to share it. The full sequence below also works for a fresh profile. *Why this is yours:* the last step sends earlier messages to your ChatGPT account and needs your consent. Steps corrected 2026-12-23.
  All routing, receipt, history-omission, local-note isolation, signed Windows selection lease (`F08`), Windows provider package store (`F08b`), and private-file SDDL hardening (`F14`) tests pass synthetically on Windows and Linux. Because `%LOCALAPPDATA%` on this machine inherits `SYSTEM76\CodexSandboxUsers:(RX)` and a capability SID (`S-1-15-3-...`), create an explicitly owner-private disposable folder for the check so `C:\dev\jarvis-hub\memory_logs` is left untouched:
  1. Run in PowerShell from `C:\dev\jarvis-hub`:
     ```powershell
     $dir = Join-Path $env:LOCALAPPDATA "NervaFinishCheck"
     New-Item -ItemType Directory -Force -Path $dir | Out-Null
     icacls $dir /inheritance:r /grant:r "${env:USERDOMAIN}\${env:USERNAME}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
     $env:JARVIS_HOME = $dir; .\START.bat
     ```
     If you used another folder in December, put its path in the first line. Then open **Connect**, then **Integrations**.
  2. On the **ChatGPT plan** row press **Continue with ChatGPT**, then **Open ChatGPT sign-in**, and sign in. Back in Nerva press **Refresh connection**. The row must say `connected`. Press **Show available models**, then **Choose** beside a model. The box that opens links to **Check ChatGPT usage**. Check there that a short test fits your included plan allowance, then press **Confirm chat model**.
  3. Open the chat from the December walkthrough and read its first message. If that message holds a made-up label, go to step 5. Otherwise open a new chat with an installed **local** model running. In **To** (**Către**), at the message box, choose **Frigga**, who answers only with a local model. Send `Remember this label: amber-kite-42. Reply with the label only.` The line under the reply must say `on this computer` (`pe acest calculator`) and name the local model.
  4. In the same chat choose **Athena** in **To**. She always uses the cloud model that you chose in step 2. Send `Reply with the word ready.` with the normal send button. That button sends only the current message. The line under the reply must say `(cloud)` and name the ChatGPT model. The model list under **Options** does not help here: it refuses a cloud model while the setting `llm.chat_cloud_models` is off, and it is off until you turn it on.
  5. Decide whether the made-up messages above may go to ChatGPT. If not, stop and record "declined". If yes, check that **To** says **Athena** and type `What label did I give you in my first message? Reply with the label only.` Press **Review earlier turns** (in Romanian **Revizuiește mesajele anterioare**). It is greyed out until you type. Check the provider and the model in the window and press **Include and send** (**Include și trimite**).

  It worked if the answer is the label, the reply names the ChatGPT model, and after a page reload all three replies still show their own model. If Nerva says that sending earlier turns was refused or the conversation changed, press **Review earlier turns** again before you send.
  To undo: press **Disconnect** beside ChatGPT, close the window and delete the folder from step 1. Your everyday profile is not touched.
  Record: date, revision, model name, consent given or declined, and whether the label was right. Unblocks: part A of WP-03, and HEQ-1 if you chose to wait for this turn.
- [ ] **Item 1 — make the daily data folder private so signed provider selection works outside the disposable check.**
  Measured 2026-11-29 / 2026-11-30: by default `C:\dev\jarvis-hub\memory_logs` (when `JARVIS_HOME` is unset) inherits `NT AUTHORITY\Authenticated Users:(OI)(CI)(M)` and `BUILTIN\Users:(OI)(CI)(RX)` from `C:\dev`, and `%LOCALAPPDATA%` inherits `SYSTEM76\CodexSandboxUsers:(OI)(CI)(RX)` plus capability SID `S-1-15-3-...`. Both signed selection (`selection_lease_windows.py`, `F08`) and the Windows provider package store (`store_windows.py`, `F08b`, merged in `#1448`) require the data root and `settings.db` to name only your account, `SYSTEM` (`*S-1-5-18`), and `Administrators` (`*S-1-5-32-544`).
  1. Stop the hub.
  2. Either harden `memory_logs` in place (do **not** pass `/T` with `(OI)(CI)F` — directory-level inheritance propagates `(I)(F)` cleanly to `settings.db`):
     ```powershell
     icacls "C:\dev\jarvis-hub\memory_logs" /inheritance:r /grant:r "${env:USERDOMAIN}\${env:USERNAME}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
     ```
     — or create `D:\NervaData` / `%LOCALAPPDATA%\Nerva\memory`, run the same `icacls` command on that folder, move `memory_logs\*` into it, and set `JARVIS_HOME` to that path.
  3. Note: hardening `C:\dev\jarvis-hub\memory_logs` removes read/write access for local `CodexSandboxOffline` / `CodexSandboxOnline` accounts on `memory_logs` (which is the intended boundary for private runtime state).
- [x] **Item 6 — Windows governed browser on standard Chrome (done 2026-11-27).** Standard Google Chrome `158.0.8127.37` passed all 18 native governed Chromium runtime tests (`tests/test_browser_chromium_runtime.py`, including `test_session_snapshot_ref_survives_separate_owner_approved_call`) on Windows after the UAC split-token SDDL owner and Crashpad cleanup fix in `agents/core/browser_profile.py`.
- [ ] **Item 8 — optional live MCP read against an open Godot, Photoshop or Figma session.** <a id="item-8-live-editor"></a>
  The [December walkthrough](WORKSHOP_ROADMAP.md) verified the Godot read across an editor restart using a simulated operator. The remaining check needs a name chosen and saved by the person using the editor, followed by a fresh read and reopen.
  Blender `5.3` (`C:\Program Files\Blender Foundation\Blender 5.3\blender.exe`) already passes the real native roundtrip on this machine (`tests/test_blender_export.py::test_real_native_roundtrip`), as do HUD Godot exports (`frontend/src/test/godot-download.test.tsx`) and local MCP stdio/Figma loopback harness checks (`tests/test_finish_line_professional_tools.py`). Installed host targets verified read-only on 2026-11-30: Godot `4.7.2` (`...\Godot_v4.7.2-stable_mono_win64_console.exe`) and Adobe Creative Cloud 2026 (`C:\Program Files\Adobe\Adobe Photoshop 2026`).
  **Corrected 2026-12-23:** the repository has its own read-only Godot bridge, `scripts/mcp_godot_bridge.py`, so this check needs no server from anyone else. *Why this is yours:* the edit has to be made by a person. About 10 minutes:
  1. In PowerShell from `C:\dev\jarvis-hub`. The folder must be new or empty:
     ```powershell
     .\.venv\Scripts\python.exe scripts/godot_walkthrough.py prepare C:\scratch\godot-smoke
     ```
  2. In Godot 4.7.2 import `C:\scratch\godot-smoke\project.godot` and open `main.tscn`. Rename the node `RenameMe` to a name you choose: at least 16 characters, only letters, digits, spaces, `_` and `-`, and not part of the folder path. Save with Ctrl+S.
  3. Back in PowerShell, with your node name:
     ```powershell
     .\.venv\Scripts\python.exe scripts/godot_walkthrough.py check C:\scratch\godot-smoke --name "<your node name>"
     ```
     The first line must say `PASS`. Below it are the scene, the node and the SHA-256 of the file that was read.
  4. Close Godot, open the project again, check that the node is still there and run the last command once more. The bridge reads the saved scene file, not unsaved editor memory, so save before each run.

  It worked if both runs say `PASS`. To undo: delete `C:\scratch\godot-smoke`.
  Record: date, revision, Godot version and both results. Unblocks: part B of WP-03.
  Photoshop and Figma stay optional and need a server of your own: [`docs/professional-tool-smoke.md`](professional-tool-smoke.md). The first entry of `command` must be an absolute `.exe`, never a `.cmd` shim or `npx`/`uvx`.
- [x] **Item 9 — Ledger HUD, removals and finish-line stack integrated onto `main` (2026-11-27).** Worldview/Argus removal, non-Telegram messaging removal, `#1392`–`#1426`, incremental Obsidian vault live memory, regenerated `v2` + `workspace` bundles, and Windows/Ubuntu CI fixes are integrated onto `main`.

## Steps that finish the older backlog rows

Written 2026-12-23, checked and corrected 2026-12-24 on made-up data. These are the parts of older [backlog](../BACKLOG.md) rows that only you can do. The steps you can start now come first. The steps that wait for a repository fix come after them, and each one names the fix. In both groups, the step that unblocks the most for the least time comes first, unless it needs an earlier step.

At the end of a step, write the result under it: the date, the revision (`git rev-parse --short HEAD`) and what the step asks for. If something does not happen as described, stop and write what you saw. Never write a password, a token, message text or an account name.

Commands are for PowerShell. In every new window run this first:

```powershell
cd C:\dev\jarvis-hub
.\.venv\Scripts\Activate.ps1
```

If Windows refuses the second line, write `.\.venv\Scripts\python.exe` wherever a step says `python`. Page names are those of the default Ledger look. Some pages stay hidden until you press **N more pages** in the page list. The hub answers at `http://127.0.0.1:8080/v2` unless a step gives another port.

<a id="step-decisions"></a>
### Decisions - answers that need no other work

About 30 minutes for all of them. Each answer closes its row or gives it a dated reason to stay open.

| Decision | Options and what each leads to | Recommendation and reason | Write the answer in |
|---|---|---|---|
| **HEQ-1.** Is finish-line item 1 met? | *Accept the December walkthrough.* An agent marks item 1 as passed and closes HEQ-1. *Wait for part A of [WP-03](#step-wp-03).* The row stays open until that turn passes. | Accept. In one chat a local model and your ChatGPT model both answered, and after reopening both replies still named their model ([row WP-03 of the evidence table](WORKSHOP_ROADMAP.md#local-acceptance-evidence)). That is what item 1 asks. | [The finish-line decision](decisions/2026-11-25-nerva-finish-line.md): "Item 1 accepted on the December walkthrough. Sharing earlier turns stays with WP-03." |
| **GAP-4.** Keep the Hermes comparison? | *Retire.* The row closes, and criteria S1 and S2 in [NERVA_VISION.md](../NERVA_VISION.md) stay unmeasured. *Keep on hold.* The row stays open and nothing is scheduled. *Ask for a review of `9c0560f8`*, the newer version that [the runtime in this repository](hermes/RUNTIME_INTEGRATION.md) names. It is inspection only and still no permission to run Hermes. | Retire. Since 2026-11-25 Hermes is only a reference and no finish-line item depends on it. The December 3 review of v2026.8.3 ended in HOLD: 129 advisory groups on 21 packages, and no verified parts list, provenance or complete licence coverage. | [The September 1 decision](decisions/2026-09-01-hermes-evaluation-scope-and-anthropic-skill-terms.md), with the date: "GAP-4 retired", "GAP-4 on hold" or "Review of 9c0560f8 requested" |
| **DRA-58.** Keep the separate Hermes adapter, issue #804? | *Retire.* The row closes, and you close the issue. *Keep blocked.* It may be asked for again only when the review passes, task mediation works for real task kinds (DRA-59) and the test setup is proposed exactly as [the preflight](nerva2/EXECUTION_PROVIDER_E8_1C_PREFLIGHT.md) lists it. | Retire, in the same note as GAP-4. The repository already holds another Hermes runtime, off by default, and your [November 10 decision](decisions/2026-11-10-hermes-integration-by-feature.md) counts it as a delivery lane only for what you can reach from a normal Nerva screen and approve with ordinary approval cards. | The same note: "E8.1c retired" or "E8.1c stays blocked". Add one more sentence: does the September 1 rule (no install, no run) also cover that runtime? Until you answer, agents follow the rule. |
| **DRA-60.** Must a second person accept every merge, issues #906 and #846? | *No.* #906 is re-scoped and closed, and merges follow `selfdev-policy.json`. *Yes.* GitHub blocks every merge until a second trusted account approves, so the hourly job stops merging alone. | No. "Yes" would reverse your decisions of 2026-08-29 and 2026-10-26. Either answer removes only the #906 condition of gate B7. Gates E5 and E8 still wait for their other conditions. | Issue #906. The steps are under this table. |
| **Browser tests on pull requests** | *Keep them off.* A failure shows after the merge or in the nightly run, and the row closes. *Run the short set.* It is built: five tests, about half a minute on a developer machine (`npm run e2e:smoke`). The whole GitHub job, installation included, took 64 to 101 seconds in [ten runs, all green](benchmarks/2026-12-24-short-browser-check.md), under the three-minute limit of decision D1. *Run the full set when the web app changes.* This is above the three-minute limit of decision D1, which you would have to change in writing. | Keep them off for now. One full Chromium pass takes about eight minutes before installation, and the chat recovery trials in the same job take about nine more. You can run either set on any branch by hand: the full set as shown below, the short set with `gh workflow run e2e.yml --ref <branch> -f suite=smoke`. | [The September 2 decision](decisions/2026-09-02-cto-ci-posture-and-1.0-freeze.md), under D1 |
| **Pillow advisory GHSA-rr9w-vmjp-9cg9**, no fixed release yet | *Keep the audit red* until a fixed Pillow is out. The hourly job merges nothing meanwhile. *Approve a dated exception* for this one advisory. Every other finding still fails the check. | Already decided on 2026-12-23: you approved the exception (commit `cbc3d4c`, comment in `.github/workflows/security.yml`). The crash needs Pillow's `ImageMath`, which Nerva never calls. | Nothing to do. An agent removes the exception when a fixed Pillow ships. |
| **T-0.29.** Signed installers for the desktop app? | *Not planned.* The row closes. You keep `INSTALL.bat` and `START.bat`, or install the web app from the browser. *Sign them.* You buy a Windows code-signing certificate (and join the Apple Developer Program for a Mac installer), and allow work in the frozen folder `desktop/src-tauri`. | Not planned. A certificate costs money every year and helps only when other people install the desktop app. | Row 0.29 in [BACKLOG.md](../BACKLOG.md): "Signed installers not planned" or "Sign them", with the date |
| **AUD-13.** Accept a smaller finish for the big clean-up of the core? | *Close it.* One path prepares every chat turn today, plain and streamed, and tests hold it. *Keep it open.* The row also asks that no module receives the main object: more than 900 functions do, and nothing you can see would change. | Close it. The rest is large and risky with no visible gain. | Row AUD-13 in [BACKLOG.md](../BACKLOG.md): "Closed as it stands" or "Keep the rest open" |
| **AUD-14.** Accept two parts of the settings clean-up as not wanted? | *Accept both.* Settings from the environment stay read when they are used, and a short list in the code keeps `frigga`, `ultron` and `howard` on local models even if someone edits `agents.yaml`. *Name the part you want.* It stays open. | Accept both. The second one is a safety floor. | Row AUD-14, the same way |
| **AUD-15.** Delete the first web page of Nerva, HUD v1? | *Delete.* `GET /v1`, the `JARVIS_HUD` switch, `agents/web/templates/index.html`, `/sw.js` and the scripts in `agents/web/static` that only that page uses go away, with their tests. The `/admin` page stays. *Keep.* The row closes with your reason. In both cases say if the shared client package for web and phone may be dropped, since the phone app is frozen. | Delete. What only this page asked Nerva for is on the current pages since 2026-12-28; the table in [§8 of the list](design/HUD_V2_REMAINING.md#8-cutover-p6-followthrough) says where. Two things go with it on purpose: the drawing of a workflow as boxes and arrows, which you dropped on 2026-09-01, and the keyword scores of a turn. One route is open: `POST /api/llm/grammar`, which nothing in Nerva uses. It goes too, unless you say "keep the grammar route". | Row AUD-15: "Delete HUD v1" or "Keep HUD v1" |
| **AUD-18.** May the vector database Qdrant stay off on a single computer? | *Yes.* It starts only with `docker-compose.yml`. *No.* Every installation runs one more service. | Yes. To keep the search memory after a restart without it, choose `sqlite` for `memory.vector_backend` in **Console**, **Settings**. | Row AUD-18: "Qdrant only in docker-compose.yml" or "Qdrant everywhere" |
| **H23.30.** Do you still want the public demo on digitaholic.ro? | *Park it.* One dated sentence in [the demo decision](decisions/2026-08-24-public-web-demo-digitaholic.md) closes the row. *Keep it.* Name it as an exception in [the finish-line decision](decisions/2026-11-25-nerva-finish-line.md), then answer calls 3 and 4 under "Public web demo instance" below. An agent then builds the container, the page and the update job. | Park it until the first people have tried Nerva (GAP-0). No finish-line item needs it. | The file of the option you choose |

**DRA-60, if the answer is no (5 minutes).**

1. Write under issue #906: `Re-scoped. A second approval is not enforced. Merges follow selfdev-policy.json. The state library stays in the repository, unused.`
2. In the same comment say what gate B7 needs instead, for example the seven nights that [NERVA_2_ROADMAP.md](NERVA_2_ROADMAP.md) lists for 1.3.0.
3. Close #906 and tick the matching steps of #846.

**DRA-60, if the answer is yes (30 minutes).**

1. Write the answer and the date under issue #906. An agent then strikes the item "Turn off Require review from Code Owners and any required-approvals count" under "De-gate merges" below.
2. On GitHub open **Settings**, then **Collaborators**, and give a second trusted account write access. The author of a pull request cannot approve it.
3. Open **Settings**. In the list on the left press **Rulesets**, then **Rulesets** again, then **New ruleset** and **New branch ruleset**. Give it a name, target the default branch, change the enforcement status from **Disabled** to **Active** and leave the bypass list empty.
4. Tick **Require a pull request before merging** with **Required approvals** at 1, **Dismiss stale pull request approvals when new commits are pushed**, and **Require approval of the most recent reviewable push**.
5. Check it:
   ```powershell
   (gh api repos/andrei649/jarvis-hub/rules/branches/main | ConvertFrom-Json) | Where-Object type -eq pull_request | Select-Object -ExpandProperty parameters
   ```
   It prints two blocks. The rule set `main check`, which exists since June, keeps 0 and False. The block of the new rule set must show `required_approving_review_count` 1, `dismiss_stale_reviews_on_push` True and `require_last_push_approval` True. GitHub applies the stricter of the two. The command shows rule sets only. `python scripts/check_repo_controls.py` reads the older branch protection too and compares both with `selfdev-policy.json`.
6. Try it on a small test pull request. It must be blocked, open after the second account approves, and be blocked again after one more push.

To undo it, open the new rule set and set its enforcement status back to **Disabled**. Leave `main check` as it is.

**Browser tests by hand, on one branch.**

```powershell
gh workflow run e2e.yml --ref <branch> -f browsers=chromium -f iterations=1
gh run list --workflow e2e.yml --branch <branch> --limit 1
```

If you choose the full set, an agent adds a pull request trigger for `frontend/**`, `agents/web/v2/**`, `agents/web/workspace/**` and `.github/workflows/e2e.yml`. Never mark that check as required. It does not run on other changes, and a required check that never runs blocks the merge.

Seven Hermes rows (H169, H170, H171, H172, H178, H179 and H183) belong to the frozen Tauri desktop shell. Lifting the freeze in [the finish-line decision](decisions/2026-11-25-nerva-finish-line.md) would reopen them.

**You can start these now.**

<a id="step-telegram"></a>
### Telegram bot - you can talk to Nerva from your phone and approve its replies

About 15 minutes.

Why this is yours: only you can create a bot under your Telegram account, and the token gives full control of it.

1. In Telegram open **@BotFather**, send `/newbot` and follow the questions. Keep the token private.
2. Check that the kernel switch is off. Neither `NERVA_ACTION_KERNEL` nor its older spelling `JARVIS_ACTION_KERNEL` may be `1` in `.env`, and the window that starts the hub must not set either of them. While it is on, a reply is sent without waiting for you and this check cannot pass.
3. With the hub running, run `python scripts/nerva.py channels setup telegram`. Paste the token (it is not shown), press Enter for no proxy, and press Enter again when it asks for your user id. It must say that the bot is connected. (The same is in **Connect**, **Channels**: **configure**, **save**, **connect now**.) Do not open the link it prints: the next step finds your id.
4. From your phone send the bot `hello`. It must answer that your message is awaiting approval by the owner.
5. Run `python scripts/nerva.py pairing list`. The line that starts with `telegram` shows your numeric user id. Run step 3 again, press Enter to keep the token and the proxy, and type that number as your user id.
6. Send `hello` again. Nerva must answer it.
7. Open **Connect**, then **Inbox**, choose the Telegram thread, write `approved reply check` and press **Queue reply**. The page says `queued for approval`. Nothing may arrive on the phone yet.
8. Open **Work**, then **Decisions**. Check the text and the destination on the card. Press the check mark, type `sign` and press **confirm accept**.
9. Repeat step 7 with another text and reject the card with the cross.

Optional, for searching commands and skills as you type: send `/setinline` to @BotFather, choose the bot, answer `search commands`, and press **connect now** in **Connect**, **Channels**. In any chat type `@` and the bot's name, a space and `plan make a list`. It worked if the first line offered is `/plan make a list`; from another Telegram account the list is empty.

You can set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS` in `.env` instead. Those values win over the page.

It worked if the approved text arrived once, only after you approved it, and the rejected text never arrived. In **Connect**, **Channels** press **delivery receipts**. The list shows one new row that says `sent` for the approved text and none for the rejected one.

If the bot is silent, open `http://127.0.0.1:8080/status` and look at the `telegram` channel. `unauthorized` means a wrong token. `conflict` means that another program uses the same bot. [TROUBLESHOOTING.md](TROUBLESHOOTING.md) has the rest.

To undo: press **remove** beside the token, empty the field **Owner Telegram user ids** and press **save**, press **connect now** (it disconnects the bot) and send `/revoke` to @BotFather.

Record: date, revision, yes or no for steps 6, 8 and 9. Never the token.

Unblocks: the Telegram row and the checks P16, P17, P18, P20, P22 and P25 below.

<a id="step-telegram-media"></a>
### Telegram pictures - Nerva answers about a photo and a video you send it

About 10 minutes, after the [Telegram step](#step-telegram). Why this is yours: it needs your bot, your phone and a vision model on your graphics card. The repository's tests use a stand-in for Telegram and for the vision model.

1. Load a vision model in LM Studio and start the hub with its name, as in step 4 of [Your own model](#step-local-model). `ffmpeg -version` must print a version, because videos need it.
2. Send the bot a photo of something ordinary with the question `what is this?`.
3. Send a video of about 20 seconds that shows one thing at the start and another at the end, with the question `what happens here?`.
4. In **Console**, **Settings**, group **Channels**, set **Maximum incoming attachment bytes** to `10000`, and send the photo again. Then set it back to `8388608`.

It worked if the answer to step 2 names the thing, the answer to step 3 mentions both the start and the end, and step 4 answers that the photo is larger than the 9.77 KB this hub fetches.

If the bot says that no local vision model is configured, the hub was started without the two lines of step 1. Any other reason is written in its answer.

Record: date, revision, name of the vision model, and yes or no for steps 2, 3 and 4. Never the photo or the answer.

Unblocks: the live half of H108.

<a id="step-telegram-delivery"></a>
### Telegram delivery - what Nerva sends you arrives once, in your chat, and only what may leave

About 5 minutes, after the [Telegram step](#step-telegram). Why this is yours: it needs your bot and your phone. The repository's tests run the same check against a stand-in for Telegram.

1. In **Console**, **Settings**, group **Autonomy**, look at the owner chat id. It must be your own numeric user id. The Telegram step filled it in.
2. The kernel switch must be off, as in step 2 of the [Telegram step](#step-telegram). While it is on, each file waits for your approval and the second half of the check says `skipped`.
3. With the hub running, run `python scripts/nerva.py channels trial telegram`. (The same is **Connect**, **Channels**, **configure**, **delivery check**.)
4. Look at the chat with the bot. There must be five messages, one picture and one text file, and nothing twice. The last message says that attachments 1 and 2 were not sent.

It worked if the command prints `addressed-send: passed` and `media: passed`, ends with `The answers came from the server this computer verified as api.telegram.org.`, and the chat shows what step 4 says.

If a step says `failed`, the line marked `NOT OK` says which part did not hold. If it says `skipped`, the line under it says why.

Record: date, revision, the output of `python scripts/nerva.py channels trial telegram --json` (it runs the check again, so everything arrives once more), and yes or no for step 4. The output names your bot. It holds no text, no path, no token and only the last four digits of your chat's number.

Unblocks: the live half of H070, and a live record for H018.

<a id="step-telegram-buttons"></a>
### Telegram buttons - approve, answer and pick a model from your phone

About 10 minutes, after the [Telegram step](#step-telegram). Why this is yours: it needs your bot and your phone. The repository's tests press the same buttons on a running hub against a stand-in for Telegram.

1. Let the model use tools: `python scripts/nerva.py config set llm.tool_loop_enabled true`. A question to you is one of them.
2. From your phone send the bot `Ask me with buttons whether I want tea or coffee, then tell me what I chose.` Tap an answer. The same turn must go on with it.
3. In **Connect**, **Inbox**, choose the Telegram thread, write `approved from the phone` and press **Queue reply**. A card arrives in the chat. Tap the first button, read the request, and tap the button that approves it. The text must arrive once.
4. Send `/model`. Tap a model that is not marked as in use, then send `hello`, then `/model status`.

It worked if step 2 names what you tapped, the text of step 3 arrived only after the second tap, and `/model status` names the model you tapped as the one that answers and in its line "Last reply here used".

To undo: send `/model default`, and turn the setting of step 1 off again if you do not want questions.

Record: date, revision, yes or no for steps 2, 3 and 4, and the name of the model.

Unblocks: a live record for H106.

<a id="step-telegram-connection"></a>
### Telegram connection - formatting, topics, the command menu and a lost connection on the real bot

About 10 minutes, after the [Telegram delivery step](#step-telegram-delivery). Why this is yours: it needs your bot, a group of yours and your phone. The repository's tests run the same check against a stand-in for Telegram.

1. In Telegram, create a private group with only you and the bot in it. In the group's settings switch **Topics** on, and make the bot an administrator that may manage topics. Do not send as an anonymous administrator: Nerva must see that it is you.
2. Find the group's number. Open the group in Telegram Web (`web.telegram.org/a`): the address ends in it, a minus sign and digits, such as `-1001234567890`.
3. If **Console**, **Settings**, group **Channels**, limits the bot to certain chats (`TELEGRAM_ALLOWED_CHAT_IDS`), add that number and press **connect now**.
4. The kernel switch must be off, as in the delivery step. Do not talk to the bot while the check runs: it cuts the bot off from Telegram twice, for about 20 seconds and for a few seconds.
5. With the hub running, the phone in your hand and the number of your group in place of the example, run:
   ```powershell
   python scripts/nerva.py channels trial telegram --all --topic-chat -1001234567890 --out telegram-trial.json
   ```
6. When the bot asks for it, press the button **I see it**, then the button **It works**, and in the group's new topic **Nerva delivery check** send the command that the message names. You have two minutes for each.
7. Look at the chat. The first formatting message must show bold, slanted and code text and a link, and no `<b>`. The long text must come in two parts, in order.

It worked if every step prints `passed`, the last line says `The check is complete: every step passed.`, and the chat shows what step 7 says.

If a step says `failed`, the line marked `NOT OK` says which part did not hold. If the bot stays paused, run `python scripts/nerva.py channels activate telegram`. One step can be run alone, for example `--steps reconnect`; the record needs all of them in one run.

To undo: delete the group, or only the topic.

Record: date, revision, the file `telegram-trial.json`, and yes or no for step 7. The file names your bot. It holds no text, no path, no token and only the last four digits of a chat's number.

Unblocks: the live half of H083 and H092, and the parts of P16, P20 and P22 below that this check covers: a command in a group, a long and badly formatted reply, and a reply that grows in place.

<a id="step-telegram-voice"></a>
### Telegram voice - a voice note is understood and answered aloud on the real bot

About 5 minutes, after the [Telegram step](#step-telegram). Why this is yours: it needs your bot, your phone and your voice. The repository's tests run the same way against a stand-in for Telegram.

1. A speech engine that listens and one that speaks must be set up: `python scripts/nerva.py doctor` names both in its `voice` row. [VOICE.md](VOICE.md#speech-to-text-faster-whisper) says how to install them. `edge-tts` speaks through a Microsoft service; a Piper voice stays on your computer.
2. Send `/voice voice` to the bot.
3. With the hub running and the phone in your hand, run:
   ```powershell
   python scripts/nerva.py channels trial telegram --steps voice --out telegram-voice.json
   ```
4. When the bot asks for it, record a voice note with one short question in the language you set for speech. You have two minutes.
5. Read the answer and play the voice note that follows it. It must say what the answer says.
6. To see it without a cloud voice, turn `voice.local_only` on in **Console**, **Settings**, **Voice**, with a Piper voice installed, and do steps 3 to 5 once more.

It worked if the command prints `voice: passed`, says that the answer arrived as a voice note, and you heard it in step 5.

If it prints `skipped`, the line under it says what is missing. If the line marked `NOT OK` says that the answer was not spoken, the words in the chat still stand; the hub's log says why the engine failed. A clip that arrives as an audio file instead of a voice note mostly means that `ffmpeg` is missing.

To undo: send `/voice off`.

Record: date, revision, the file `telegram-voice.json`, and yes or no for step 5. The file names your bot. It holds no words of the note or the answer, no path and no token.

Unblocks: the live half of H071.

<a id="step-wake-word"></a>
### Wake word - Nerva wakes when you call it in your own room, and only then

About 15 minutes and one evening with the television on. Why this is yours: it needs your voice, your microphone and your room. The repository's tests use made-up voices.

1. On the computer Nerva runs on, in Nerva's folder: `.venv\Scripts\python -m pip install pyaudio pygame faster-whisper` (on Linux and a Mac `.venv/bin/python`). Restart Nerva.
2. Open **Settings**, **Voice support**. Press **set up** under **Any wake word** (148 MB).
3. In **Settings**, **Channels**, **Voice**, add `host` to who may open a microphone and save. Every line of **Wake word** must now say `ok`, and your words `heard`. If the speech model is not on this computer yet, record one sentence in the chat first: that downloads it.
4. From where you usually sit, say "Hey Jarvis" ten times and "Nerva, what time is it?" ten times, a pause between two. Count how often Nerva answers.
5. Leave the television on for an hour without calling Nerva. Count how often it answers all the same.
6. Press **Stop** in the bar at the top of any page. The sign on the screen must go away and nothing you say may wake Nerva.

It worked if Nerva answers at least eight of ten times for each word, at most once to the television, and never after step 6.

If it answers too often, choose a longer word, such as "computer Nerva". If it does not hear you, move the microphone nearer and look at **Wake word** for a line that says `missing`.

To undo: take `host` out of the list of step 3 and press **remove** under **Any wake word**.

Record: date, revision, the four counts.

Unblocks: the live half of H602 and H533.

<a id="step-nws-21"></a>
### NWS-21 - the pilot can be installed at a company from a version you approved

10 minutes. Steps: [the corrected pilot tag item](#nws-21-pilot-tag). Unblocks: installing the pilot, and upgrading it from one named version to the next.

<a id="step-soak"></a>
### The 72-hour soak - Nerva runs for three days without a fault

5 minutes to start, then three days unattended.

Why this is yours: it needs your own computer, awake for three days. GitHub's own machines stop after six hours.

One command does everything. It starts a second, private hub with empty data, its own port and both kernel switches on, measures it every five minutes, grades the result and stops that hub. Your everyday Nerva can keep running and none of its data is used.

1. Rehearse for two minutes:
   ```powershell
   python scripts\soak_report.py --start --duration 2m --interval 5s
   ```
   The last lines must show `PASS` and a check mark beside every check. If they do not, stop and write down the lines that failed.
2. Plug the computer in, pause Windows updates and start the long run:
   ```powershell
   python scripts\soak_report.py --start
   ```
3. Leave that window open for three days. Do not restart the computer or close its lid. The command asks Windows not to sleep.
4. Read the last lines. The verdict must say `PASS`. `FAIL` and `INCONCLUSIVE` do not count.

It worked if the verdict of the long run is `PASS`. `INCONCLUSIVE` usually means that the computer slept or that the window was closed early. Ctrl+C also ends the run and still writes a report for the time so far.

If the computer lost power, the samples are still there. `python scripts\soak_report.py --grade <samples file>` writes the report. The samples file is the one that ends in `-soak-samples.jsonl` in the folder of the run.

To undo: nothing in your own profile changes. You can delete the folder `soak-out`.

Record: start and end dates, revision and the verdict. Give an agent the two files that end in `-soak-report.md` and `-soak-verdict.json`. They are in the folder that the command prints after `run:`.

Unblocks: the third condition of the [Action Kernel decision](decisions/2026-09-01-action-kernel-default-rail.md) and the Burn-In part of the `0.90–1.0 gates` row.

<a id="step-rb-3"></a>
### RB-3 - the project carries its new name on GitHub

15 minutes. Nothing has to be fixed first. Steps: [the corrected rename item](#rb-3-rename). Unblocks: the rename of the install commands, the services and the code classes.

<a id="step-sw-01"></a>
### SW-01 - you know which Nerva is running, and five daily tasks are on record

About 45 minutes, then five tasks during a normal week.

Why this is yours: only you know which five tasks you repeat and how the assistant you use now handles them. Agents may not install or run Hermes.

1. Create a separate profile once, then start it:
   ```powershell
   python scripts/nerva.py profile create trial
   python scripts/nerva.py -p trial profile status
   python scripts/nerva.py profile start trial --port 8130 --check
   python scripts/nerva.py profile start trial --port 8130
   ```
   Write down the `data root` line. This profile has none of your accounts or schedules.
2. Open `http://127.0.0.1:8130/v2/` and click the version at the bottom. **Data profile** must say `trial`. **Loaded UI** and **Served UI** must match. **Backend startup revision** and **On-disk revision** must match. **Configured model** must be the local model you expect.
3. Type a draft without sending it. Stop the hub with Ctrl+C and open the version again. Within a minute you should see **Backend offline** and still have the draft. Copy the draft, start the hub with the last command and reload. The profile must still be `trial`.
4. The next time you update the checkout, open the version before you restart. You should see **Versions differ**. Restart the hub, reload the tab and check that the warning is gone.
5. Choose five tasks you do every week. In your own notes write which one is T1, T2, T3, T4 and T5. The roadmap suggests: resume a long chat after an outage, turn a file into a corrected Workshop export, correct a remembered fact, run a trusted procedure, recover a scheduled result. Replace any that you do not use.
6. Do each task once in the assistant you use now. Interrupt one of them on purpose. After each task add one row to the trial log. The log stays in the trial profile. It takes numbers, dates and short names, never a prompt:
   ```powershell
   python scripts/nerva.py -p trial trial record --task T1 --product other --result ok --minutes 12 --retries 0 --interventions 1 --lost-context 0 --wrong-destination 0 --build 1.0 --used-profile main --model some-model --input made-up-1 --cost 0
   python scripts/nerva.py -p trial trial list
   ```
   `--interventions` counts the times you stepped in. `--cost` is what the run cost, always in the same currency, and 0 when it was free. Type the real version, profile and model of that assistant. If Nerva will use the same model, type its name as **Configured model** shows it in step 2, because the report in SW-06 compares the names. `--input` is a short name in small letters that you give the input. No name may contain a space. Add `--interrupted` to the row of the interrupted task. `python scripts/nerva.py -p trial trial remove ROW` withdraws a wrong row.

It worked if step 3 returned the same profile, step 4 showed a warning that the restart and the reload cleared, and `trial list` shows five rows, one of them marked `interrupted`.

To undo: when all SW steps are finished, stop the trial hub and run `python scripts/nerva.py profile delete trial`. It says what it will remove and asks you to type the name. The trial log goes with it.

Record: date, revision and `five tasks recorded: yes`.

Unblocks: SW-02 to SW-06 on your machine.

<a id="step-wp-03"></a>
### WP-03 - two short walkthroughs close the last open Workshop checks

About 15 minutes. A: [share earlier turns with ChatGPT](#item-1-chatgpt-turns), 5 minutes. B: [edit something in Godot and let Nerva read it](#item-8-live-editor), 10 minutes. You can record each one separately. Unblocks: WP-03, and HEQ-1 if you chose to wait for the history turn.

<a id="step-phone"></a>
### Phone clients - one written promise about what works on a phone

20 minutes.

Why this is yours: it is a promise about what will be kept working, and it needs your phone.

- **A. The web HUD in the phone's browser is supported, and the native app stays frozen.** Recommended. The browser checks already pass at phone sizes and nothing new has to be built.
- **B. No phone client is supported for now.** The web HUD may work, but a phone defect does not block a release.
- **C. The native app is supported.** This ends the freeze in [the finish-line decision](decisions/2026-11-25-nerva-finish-line.md) and adds a second client to maintain.

Try it before you choose A:

1. In one window:
   ```powershell
   $env:JARVIS_USER_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
   $env:JARVIS_USER_TOKEN
   $env:JARVIS_HOST = "0.0.0.0"
   python scripts/doctor.py
   .\START.bat
   ```
   The second line prints the token that you will type on the phone. The `bind_is_loopback` row must say `non_loopback_with_token`. If Windows asks about the network, allow private networks only.
2. Run `ipconfig` in another window and read the IPv4 address of your network adapter.
3. On the phone, on the same Wi-Fi, open `http://<that address>:8080/v2`. The screen **SIGN IN TO NERVA** appears and explains why the owner cannot sign in this way. That is expected, because this test uses only a guest token. Press **I have a guest token**, type the token and press **USE TOKEN**. The browser that opens on the computer asks for the same token in a small window.
4. Send a message, stop a long answer, open Galaxy and go back, rotate the phone, lock it for a minute and continue. Nothing may be cut off or unreachable.
5. Voice needs HTTPS, because phone browsers block the microphone on plain `http`. To test it, put Tailscale Serve or Caddy in front, add its name to `JARVIS_ALLOWED_HOSTS` and its address to `JARVIS_TRUSTED_PROXIES`. The steps are in [PHONE_ACCESS.md](PHONE_ACCESS.md#https-for-the-microphone).
6. Write the results in the [physical phone check sheet](MANUAL_TESTING.md#physical-phone-check-sheet): ten lines, voice included.

It worked if step 4 needed no zooming and no reloading.

To undo: close the hub window. The token and the open address go with it. If you allowed Python through the Windows firewall, that rule stays until you remove it.

Record, under [the existing question](#phone-client-decision): A, B or C, the date, the phone model, the browser and its version, and any step that failed. An agent then updates [COMPATIBILITY.md](COMPATIBILITY.md).

Unblocks: the phone row and the "Phone support decision" line in [WORKSHOP_ROADMAP.md](WORKSHOP_ROADMAP.md).

<a id="step-cognition"></a>
### Cognition - Nerva learns from your corrections, with a local model only

20 minutes.

Why this is yours: it changes what Nerva remembers about you and uses your own graphics card. It stays off until you choose it. The review uses only a local model. With none running it does nothing.

Use the disposable profile and made-up facts. In both windows, the one that starts the hub and the one with the commands, run `$env:JARVIS_PROFILE = "finish-check"`.

1. Start Ollama or LM Studio with a chat model loaded. Start the hub with `.\START.bat` and check that a normal reply comes from that model.
2. Choose how much to turn on.
   - Everything (memory recall, stored turns, personality, persona mood, honesty, learning, review): `python scripts/nerva.py config set product.posture companion_wave1`
   - Only the learning loop, which also wakes the parts of Cognition whose own switch is already on:
     ```powershell
     python scripts/nerva.py config set cognition.enabled on
     python scripts/nerva.py config set cognition.review_enabled on
     ```
   The **enable bundle** button in **Observe**, **Self-improvement** also turns on capability acquisition, ambient monitoring and the weekly technology scan. Use the commands if you want only the learning loop.
3. Wait 30 seconds or restart the hub. Open **Observe**, then **Cognition**. The master and review rows must read `on`.
4. Say in chat: `Remember for this test: my project is called Blue Lamp and I want short answers.` Send nothing for a minute, because a new message cancels the review. Then type `/refine`, which reviews the conversation at once and prints what it did.
5. Correct one of Nerva's answers and wait again. A change to an existing skill waits in **Work**, **Decisions**. A new skill waits in **Build**, **Pending skills**. Read it, then approve or reject it. Finding none is a normal result.
6. In **Observe**, **Cognition**, read the line under **governed learning**. It says when the last review ran and how many changes it kept, or why the last turn was not reviewed, and the row above it shows today's reviews against the daily limit.

It worked if that line gives a time and a number of changes, a new conversation knows the project name, and any skill change waits for you. If it says that the review needs a local model and none answered, start the model and try again.

To undo: set `product.posture` back to `off`, or both `cognition` settings to `off`, and restart.

Record: date, revision, model name, the line from step 6, and whether the later conversation knew the fact.

Unblocks: the cognition row and the "Learning loop" line in [WORKSHOP_ROADMAP.md](WORKSHOP_ROADMAP.md).

<a id="step-speech"></a>
### Optional engines - Nerva hears you and answers aloud on your own machine

30 minutes plus downloads.

Why this is yours: the engines download large files to your machine and need your microphone and speakers. You also choose whether spoken replies may leave the machine. Search needs no action, and the governed browser passed on this machine on 2026-11-27. Its remaining check on a live site is P2 below.

Stop the hub first.

1. Speech to text: `python -m pip install faster-whisper`. It uses the processor. To use the graphics card, also install torch with the command that the selector at https://pytorch.org shows.
2. Spoken replies, choose one.
   - On your machine: `python -m pip install piper-tts`. Put a Romanian voice's two files, `<name>.onnx` and `<name>.onnx.json`, in `memory_logs\voice\piper` (or `voice\piper` under `JARVIS_HOME`). Then:
     ```powershell
     python scripts/nerva.py config set voice.local_only on
     python scripts/nerva.py config set voice.tts_voice piper:<name>
     ```
   - Online: `python -m pip install edge-tts`. It sends the text of the reply to a Microsoft service.
   - On your machine, English only: `python -m pip install kokoro-onnx`, and the two files that [VOICE.md](VOICE.md) section 5 names in `memory_logs\voice\kokoro` (or `voice\kokoro` under `JARVIS_HOME`). Romanian replies still need Piper.
3. Start the hub and run `python scripts/doctor.py`. The `voice` row must list `stt faster-whisper` and your engine.
4. Open the HUD on the same computer. In the chat open **Options**, then **Voice settings…**, and set **LANG** to **RO**. On **AUTO** the page tells the engine to expect the language of the page, which starts as English. Then press the microphone and say one Romanian sentence. The first try downloads the speech model and is slow.

It worked if your words appear as text and the engine you chose speaks the reply. If the speech model did not load, the HUD and the doctor's `voice` row name the error after the first try; the hub log has the details under `Whisper init failed`.

To undo: `python scripts/nerva.py config set voice.local_only off`, `python scripts/nerva.py config set voice.tts_voice auto`, then `python -m pip uninstall` with the names you installed. Set **LANG** back to **AUTO**.

Record: date, revision, engine names, processor or graphics card, and whether the Romanian text was right.

Unblocks: the optional engines row and the live microphone check in the GPU-host section.

<a id="step-sw-03"></a>
### SW-03 - one real piece of work finished on your machine

About 45 minutes, after SW-01.

Why this is yours: it needs your installed local model, your browser, a real file and your judgement of the result.

Start the trial profile with `python scripts/nerva.py profile start trial --port 8130`.

1. Open `http://127.0.0.1:8130/v2/chat`. If a window called FIRST RUN covers the page, press **continue to cockpit**. In **Options** check that **Reconnect text replies** and **Save interrupted text to this hub** are on, which they are by default. Leave **Hold follow-ups** off. If unsent text should survive closing the tab, also turn on the encrypted browser copy described in [chat-reconnect.md](chat-reconnect.md#recover-unsent-text) and keep its passphrase.
2. Attach a harmless document and ask your local model for something you would really use. Check the model named on the reply.
3. On the reply press **More**, then **Download Word**. Press **More** again, then **Open reply in Workshop**. A new profile has no board yet, so type a board title, press **Create board** and then **Add to** with that title. Open **Office files** on the same page and choose the downloaded Word file. Type the words to change in **Exact text to replace** and the new words in **Replacement**. Press **Review edit**, **Apply to copy** and **Download edited copy**. Open that file in the program you normally use. The file from **Import or export a board** can be read only by Nerva.
4. Ask a long question. While it is answering, send two more questions. Press **Stop this reply** beside the first one. Above the message box it must say **2 messages wait unsent.** Press **Send this message** under the first of them. Only that one may be answered. Reload the page. The other must still wait. Press **Discard** under it, then **Resume chat**, because a chat you stopped holds every new question until you resume it.
5. When no reply is running, ask another long question, then close the hub's window during the answer. Start the hub again and reopen the chat. Under that question look for **Saved interrupted text**. The question you stopped in step 4 has its own. Nothing may be sent until you press Send.
6. Quit the program that serves your local model and ask a question. You should get a local alternative or an explanation, and no cloud model may answer. Start the model program again.

It worked if the export opens with your correction, step 5 sent nothing by itself and step 6 stayed local. Nothing outside the trial profile changes, so there is nothing to undo.

Record: date, revision, model name, minutes, yes or no for steps 3, 4, 5 and 6. If something was lost, say what kind of thing it was, not its content.

Unblocks: SW-05 and the first two tasks of the SW-06 comparison.

<a id="step-wp-18"></a>
### WP-18 - the last outside comparison of the Workshop release can close

10 minutes to choose, then about 15 minutes for each app.

Why this is yours: the trials need your signed-in accounts and your acceptance of each app's terms. An agent must not use them.

1. Read the [proposed closing list](WORKSHOP_ROADMAP.md#wp-18-closing-list) and accept or change it there. It asks for one trial in each of three apps: ChatGPT, Claude and Google Antigravity. Without a list the row asks for 179 more pairs and will not close.
2. For each app make one kit. From `C:\dev\jarvis-hub`, with a new folder each time:
   ```powershell
   .\.venv\Scripts\python.exe scripts/peer_trials.py kit C:\scratch\trial-chatgpt
   ```
   It writes the two input files, the two messages (`prompts.txt`), the right values (`expected.txt`) and a short answer sheet (`answers.txt`).
3. In the app start one new conversation, attach `units.csv` and `control.txt` and send message 1 of `prompts.txt`.
   Expected: North 63, South 44, total 107, North larger.
4. In the same conversation send message 2.
   Expected: North 63, South 55, total 118, change +11, North larger.
5. With the app's own controls look at what changed, export the report and restore the first version. Close and reopen the conversation and check that the restored version is still there.
6. Fill in `answers.txt`. If the app asks you to pay or the free allowance ends, stop and write that as the result. Do not write an account name, a password or a link to the conversation: the register is public.
7. Check the sheet, then record it:
   ```powershell
   .\.venv\Scripts\python.exe scripts/peer_trials.py check C:\scratch\trial-chatgpt\answers.txt
   .\.venv\Scripts\python.exe scripts/peer_trials.py add C:\scratch\trial-chatgpt\answers.txt
   ```
   The script uses no network and no account. `add` appends one row to [the trial register](research/2026-12-03-peer-trials.csv), which you or an agent then commit.

It worked if `add` recorded one row for each app. A failure is a valid result: a wrong total is recorded as a failed step. `scripts/peer_trials.py status` prints what is tried and what is missing. The entry conditions of each app are in [the workshop comparison](benchmarks/2026-12-02-workshop-comparison.md#access-for-the-six-remaining-hosted-or-account-backed-trials).

Unblocks: WP-18.

<a id="step-nws-10"></a>
### NWS-10 - you know how well Nerva reads your scans

Half a day.

Why this is yours: the tests use generated and public scans. Only you have representative company documents, and only you can say which error rate is acceptable.

1. Choose 10 to 20 scanned PDF files of the kind the pilot will use: invoices, orders, one with a return or discount, one with wrapped descriptions. Workspace refuses JPG, PNG and TIFF files, so save those as PDF first. Each file may have at most 50 pages. Keep them outside the repository.
2. On the Linux pilot server install the engine. These packages are your choice for this server, not dependencies of Nerva:
   ```bash
   sudo apt install tesseract-ocr tesseract-ocr-ron
   sudo -u jarvis /opt/jarvis-hub/.venv/bin/python -m pip install pypdfium2 pytesseract
   tesseract --list-langs
   ```
   The last command must list `eng` and `ron`.
3. Add to `/etc/jarvis-hub/jarvis.env`:
   ```
   NERVA_WORKSPACE_KILLABLE_EXTRACTION=1
   NERVA_WORKSPACE_OCR=1
   NERVA_WORKSPACE_OCR_LANG=ron+eng
   ```
4. Run `nerva-run -m agents.core.workspace ocr-check` (`nerva-run` is defined in the [pilot guide](business/PILOT_GUIDE.md), section 2). It names any part that is missing. When it ends with `OCR works here`, run `sudo systemctl restart jarvis-hub`.
5. In `/workspace/` open Documents and upload the scans. Use **Reindexează** for a scan that failed earlier.
6. For each table count the rows where code, quantity, unit price and amount all match the page. `ocr-check --pdf FILE --expect FILE` counts them for you when you write the expected rows in a text file, one on each line.

On Windows, set these four variables in the window that starts Nerva and restart it:

```powershell
$env:NERVA_WORKSPACE = "1"
$env:NERVA_WORKSPACE_KILLABLE_EXTRACTION = "1"
$env:NERVA_WORKSPACE_OCR = "1"
$env:NERVA_WORKSPACE_OCR_LANG = "ron+eng"
```

The first time, open `http://127.0.0.1:8080/workspace/` and create the first account. The page asks for a setup code. Opening the page writes the code to `memory_logs\business\setup-code.txt` in `C:\dev\jarvis-hub`, or to `business\setup-code.txt` in the folder that `JARVIS_HOME` names. Then do steps 5 and 6. The check of step 4 is `python -m agents.core.workspace ocr-check` here, also with `--pdf FILE --expect FILE`. It reads the same four variables, so run it in the window where you set them, before you start Nerva there, or set them again in a second window. The built-in Windows engine is used when Tesseract is absent. It reads Romanian only when Romanian is installed as a language in Windows. Otherwise it uses another language.

It worked if the document becomes ready and a search finds a word from the scan. `no_text` means that a package, the program or a setting is missing, or that a page was unreadable. `invalid_file` on a PDF that opens normally usually means that a language is not installed. `timeout` means that a page took more than 20 seconds or the document more than 60. `ocr-check` says which part it is.

To undo: remove the three lines and restart. On Windows, close that window.

Record in `docs/benchmarks/`: system, engine version, scan resolution, exact rows out of total rows and the kinds of error. Do not copy document contents. Add one sentence: "good enough for the pilot with checking" or "not good enough because ...".

Unblocks: the scan quality part of NWS-10.

<a id="step-dra-62"></a>
### DRA-62 - measured speed for 8, 12 and 16 GB graphics cards

About 30 minutes for each card.

Why this is yours: the rows need real cards of those sizes. A 24 GB card with a memory limit shows whether a model fits, not how fast a smaller card is. Nothing has to be bought. Borrow a card or ask a tester who has one.

1. Open [HARDWARE_BENCHMARKS.md](HARDWARE_BENCHMARKS.md) and choose an empty row for the card. `<tag>` below is the model tag in that row.
2. Close games and other programs that use the card.
3. From the Nerva folder, download the model and measure it:
   ```powershell
   ollama pull <tag>
   python scripts\bench_local_model.py --model <tag>
   ```

It worked if it prints a table row and the name of a small JSON file, and does not say that the runs differ by more than 10%. `split` in the row means that part of the model ran on the processor. That is a result too, so keep it.

To undo: `ollama rm <tag>` frees the disk space.

Record: the row and the JSON file. They hold the card, driver, system, tag and quantisation, context length, both numbers and the GPU share, and no user name, computer name or folder. An agent enters the row in the table and, for an 8 GB card, corrects the answers for testers that say it is not measured.

Unblocks: DRA-62 and an honest answer to "is 8 GB enough?". If no such card is available, write that the row waits for the first tester who has one.

<a id="step-google"></a>
### Google sign-in - Nerva can answer about your mail and calendar

40 minutes. One Google sign-in covers mail and calendar since `8eaee857`. If **Connect**, **Integrations** has no row called **Gmail** under **Accounts you sign in to**, update the checkout first.

Why this is yours: it needs your Google account, a Google Cloud project and your consent.

1. In https://console.cloud.google.com create or pick a project. Under **APIs & Services** enable **Gmail API** and **Google Calendar API**.
2. On the OAuth consent screen (Google Auth Platform) choose **External**, add your address as a test user, and add the scopes `https://www.googleapis.com/auth/gmail.modify` and `https://www.googleapis.com/auth/calendar`. While the app is in **Testing**, Google ends the sign-in after 7 days. Publishing it to **Production** without verification avoids that and shows you a warning page at sign-in.
3. Create credentials: **OAuth client ID**, type **Web application**, authorised redirect URI exactly `http://127.0.0.1:8080/api/oauth/callback`. If your hub runs on another port, use the address that the Gmail row in step 5 shows.
4. Leave `GMAIL_ACCESS_TOKEN` and `GOOGLE_CALENDAR_TOKEN` empty in `.env`, because a value there is used instead of the sign-in.
5. On the computer that runs the hub open **Connect**, then **Integrations**. Under **Accounts you sign in to** find **Gmail**. Type the client id and the client secret and press **save the app**. Then press **connect**, approve both permissions on Google's page and leave every box ticked. The page that opens must say that Gmail and Google Calendar are connected.
6. Go back to Nerva. The Gmail row changes to `connected` by itself within a few seconds.
7. Use test data only. Send yourself a mail with the subject `nerva check` and add a calendar event `nerva check` for later today. Ask in chat `what is in my inbox` and `what is on my calendar today`.

It worked if both rows read `connected` and the two answers name the test mail and the test event. A Google 403 in the hub log means that a permission was not granted. `redirect_uri_mismatch` means that the address in step 3 differs.

8. Press **disconnect** beside Gmail and open https://myaccount.google.com/connections. Nerva must be gone from that list, and `what is in my inbox` must say that mail is not connected. Connect again to go on using it.

To undo: press **disconnect** beside Gmail, which ends both services and asks Google to end the sign-in, and then **remove your app**. If the page says that Google could not be asked, remove Nerva at https://myaccount.google.com/connections.

Record: date, revision, Testing or Production, yes or no for each answer, and whether Google's list was empty after step 8. No mail text, tokens or client secret.

Unblocks: the Google row and the mail and calendar answers in chat. The optional calendar and email triage skills use the same sign-in, and so do the calendar and inbox lines of an agent's heartbeat once those skills are installed and approved (an older installed copy of the calendar skill has to be updated first). What the last round of each agent read is on **Work → Heartbeats**. To get the rounds of Jarvis (daily at 7:00) and Pepper (Sunday at 20:00) in your Telegram chat, set `autonomy.heartbeat_channels` to `["telegram"]`; their weather and news lines need `autonomy.heartbeat_weather_news` on. Both are off as shipped.

**These wait for a repository fix, or for a step that waits for one.**

<a id="step-dra-59"></a>
### DRA-59 - you accept or refuse enforced task mediation

30 minutes. The enforce mode accepts the requests the hub itself queues, from health alerts and the file delete of step 4 to a meeting turned into tasks, a remote room member and an MCP tool that is connected and needs approval. A task kind that the hub does not know, for example one written by hand in a scheduled job, is still refused.

Why this is yours: your September 1 decision keeps the mode off and leaves gate B7 open. Turning it on for daily use is a safety decision.

1. Stop the hub. Use a fresh data folder, so that real waiting tasks are not touched. The two lines before `START.bat` create the only file the test may delete:
   ```powershell
   $dir = Join-Path $env:LOCALAPPDATA "NervaMediationCheck"
   New-Item -ItemType Directory -Force -Path $dir | Out-Null
   icacls $dir /inheritance:r /grant:r "${env:USERDOMAIN}\${env:USERNAME}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
   $env:JARVIS_HOME = $dir
   $env:NERVA_ACTION_KERNEL = "1"
   $env:JARVIS_TASK_MEDIATION = "enforce"
   New-Item -ItemType Directory -Force -Path "$dir\workspace" | Out-Null
   Set-Content -Path "$dir\workspace\disposable.txt" -Value "synthetic"
   .\START.bat
   ```
   `NERVA_FILE_BROWSER_DIRS` must not be set in `.env` for this test. If it is, the Files page shows those folders instead of `workspace`.
2. Open **Work**, then **Autonomy control**. It must show mode `enforce` and valid evidence.
3. In a second window send one harmless task and read the counters. Press Enter at the prompt if you have no admin token:
   ```powershell
   $h = @{ "X-Admin-Token" = (Read-Host "Admin token") }
   $body = '{"agent":"jarvis","kind":"summarize","title":"Synthetic check","payload":{"text":"one two three"}}'
   (Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/autonomy/tasks -Headers $h -ContentType "application/json" -Body $body).task | Select-Object id, status, decided_by
   Start-Sleep 90
   (Invoke-RestMethod -Uri http://127.0.0.1:8080/autonomy/tasks -Headers $h).tasks | Select-Object id, kind, status
   Invoke-RestMethod -Uri http://127.0.0.1:8080/autonomy/mediation -Headers $h | ConvertTo-Json
   ```
   The policy approves this read-only task by itself. It runs about a minute later and must end as `done`, also without a loaded model.
4. Open **Settings**, then **Files**, open `workspace` and ask to delete `disposable.txt`. A decision card must appear, and the file must stay until you approve.
5. Stop the hub with Ctrl+C, run `.\START.bat` again in the same window and open the page. The evidence must still be valid and `authorized_enqueue` must not have gone back to zero. `ungoverned_detected` must be 0. `refused_unmediated` must not have grown because of an ordinary request.

It worked if both tasks ran once, the delete ran only after your decision, and the evidence stayed valid after the restart. Any refusal of an ordinary request is a defect. Note the task kind and the message.

Before you turn the mode on for daily use, open a new window and run `python scripts\nerva.py doctor` on your real profile. Its row `task_mediation` says what is missing and which waiting tasks would be set aside. Know two limits of this mode. First, a card has to run within 24 hours of the request. After that it is expired: you can no longer sign it, the answer says so, and you have to ask again. A card you signed in time and that something held for too long, such as the emergency stop, also ends as expired. Neither raises `ungoverned_detected`. Second, you cannot edit a card before you sign it. The answer says that a signed request cannot be edited: reject the card and ask again.

To undo: close the window and delete the folder `NervaMediationCheck`. If you ever need to stop the mode on a profile with real tasks, set `hold`, not `off`. `hold` keeps the receipts and stops execution.

Record: date, revision, the four counters before and after the restart, and "B7 accepted for opt-in use" or "not accepted", in a dated file under `docs/decisions/` and on issue #818.

Unblocks: DRA-59, risk SEC-01 in [RISKS.md](nerva2/RISKS.md) and one of the three conditions on DRA-58.

<a id="step-spotify"></a>
### Spotify sign-in - you can control playback from chat

20 minutes, with a Spotify Premium account only.

Why this is yours: it needs your Spotify account and a device that makes sound.

1. In https://developer.spotify.com/dashboard create an app. Tick **Web API** and set the redirect URI to exactly `http://127.0.0.1:8080/api/oauth/callback`, or to the address the Spotify row in step 3 shows if your hub runs on another port. Spotify refuses `localhost`. If the app is in development mode, add your own account under its user management.
2. Leave `SPOTIFY_ACCESS_TOKEN` and `SPOTIFY_REFRESH_TOKEN` empty in `.env`, because a value there is used before the sign-in.
3. On the computer that runs the hub open **Connect**, then **Integrations**. Under **Accounts you sign in to** find **Spotify**. Type the client id and the client secret and press **save the app**. Then press **connect** and approve.
4. Open **Build**, then **Import skills**, find `spotify` under SHIPPED OPTIONAL SKILLS and press **install for review**. Then open **Build**, **Pending skills**, read it and approve it. It does not run before that. If an older copy of it is installed, uninstall that one first in **Build**, **Skills**: it does not use the sign-in.
5. Open Spotify on a computer or phone and play something for a second, so that the device counts as active.
6. In chat send these messages one at a time: `play <track name>`, `what is playing`, `skip`, `pause`.

7. In a terminal on that computer run `nerva accounts test-spotify --out spotify-check.json`. Choose the device by its number. It asks before it makes a sound, plays, asks what you hear and pauses. Then it offers to disconnect the account and checks that a play is refused. Answer yes, and remove the app at https://www.spotify.com/account/apps. Connect again to go on using it.

It worked if each message changed the sound on that device, `what is playing` named the right track and the check ends with `Passed.`. If you see no active device, repeat step 5.

To undo: press **disconnect** beside Spotify and remove the app at https://www.spotify.com/account/apps.

Record: date, revision, yes or no for skip and now playing, and the file `spotify-check.json`. It holds the kind of device and the outcome of each step, and no name, track or key.

Unblocks: the Spotify row.

<a id="step-desktop"></a>
### Desktop control, media and nodes - one desktop action proven on your own machine

About 30 minutes. The two fixes this step waited for are in, since 2026-12-24: the hub loads its Windows desktop driver, and a click waits for your approval while the kernel switch is on. Update Nerva first. Both were tested on a pretend Windows desktop only.

Why this is yours: a real pointer and real keys have to work on a real machine.

**First, may Nerva see the screen?** Ten minutes on each system you use: a Mac, Windows, Linux with Wayland. X11 was tried on a real, if virtual, screen. No Mac and no Windows was at hand, so nobody has seen a real permission change there.

1. Put `NERVA_DESKTOP_HOST=1`, `NERVA_DESKTOP_ISOLATED=1`, `NERVA_UNIFIED_ACTION_API=1` and `NERVA_ACTION_KERNEL=1` in `.env` and start the hub.
2. Open a window with a few buttons and run `python scripts/nerva.py desktop setup` (on Windows `.\.venv\Scripts\python.exe scripts\nerva.py desktop setup`). Type the lines it shows for a missing library, switch on what it opens on a Mac, and restart the hub if it says so. It worked when the last line is `Nerva can see this screen now.`
3. On a Mac, switch **Screen Recording** off again for the same program, restart the hub and run `python scripts/nerva.py desktop verify`. It must not say that Nerva can see the screen.
4. Record the output of `python scripts/nerva.py desktop verify --json`. It holds no text and no picture of your screen.

If you have no Mac, an agent can start the macOS and Windows jobs of `desktop-native.yml` once that file is on `main`: `gh workflow run desktop-native.yml`. They also build, install and start the desktop app there.

**Desktop.** Follow part 1 of [packet P9](#p9-operator-keyboard) in a separate or disposable desktop session, never one with open work. Then part 2, which is one command and tries the keyboard, the mouse, a drag and the takeover.

**Media.** Optional. Since `731e2821` a media request waits as one card in **Decisions**, runs once when you accept it and never when you reject it. Two drivers ship: a browser page on a TV or a tablet, which plays and shows, and a test driver without sound. A driver that needs an account or another package, for example a Spotify speaker or a Chromecast, needs your yes first: no item of [the finish-line decision](decisions/2026-11-25-nerva-finish-line.md) is media playback. If you want one, write the device and the date in that file. To try a real screen, use a disposable profile. Run these lines in the window that starts the hub. Do not put them in `.env`:

```powershell
$env:JARVIS_PROFILE = "finish-check"
$env:JARVIS_MEDIA_DIRECTOR = "1"
$env:JARVIS_UNIFIED_ACTION_API = "1"
$env:JARVIS_ACTION_KERNEL = "1"
$env:JARVIS_MEDIA_DRIVERS = "browser_tab"
$env:JARVIS_MEDIA_ROOTS = "<absolute path of a folder with a song and a short sound>"
.\START.bat
```

1. Open **Build**, press **N more pages** and open **Media director**. Under **Screens** add one and note its code.
2. On the TV or the tablet open the address that stands there, with the address of this computer in your network, and type the code.
3. Present the song with content type `local` and approve the card in **Work**, **Decisions**. You must hear it, and **Sessions** must show how far it is.
4. While it plays, present the short sound with urgency `high` and mode `announce`, and approve it. You must hear it instead of the song.
5. Press **restore** and approve. The song must go on where it was cut, and the finished card must say `verified: true`.

Record the device, its browser, and whether 3, 4 and 5 held. This is the trial on real hardware that H535 asks for.

**Nodes.** Nothing to do. Say so if you have a second machine and one named task that must run on it. That is the real consumer that [NERVA_2_ROADMAP.md](NERVA_2_ROADMAP.md) asks for.

It worked if part 1 of P9 changed the Calculator only after you approved the card, and part 2 ended with `Everything held.`

To undo: close the window that holds the switches and start Nerva again.

Record: date, revision, operating system, which actions took effect and any key that did not arrive.

Unblocks: the desktop row and the matching line in [WORKSHOP_ROADMAP.md](WORKSHOP_ROADMAP.md).

<a id="step-sw-02"></a>
### SW-02 - your conversations, skills and facts tried in Nerva from a copy

90 minutes, after SW-01. Nothing has to be fixed first. `tests/test_sw02_import_rehearsal.py` rehearses the same move on made-up data. Your checkout must have that file: `Test-Path tests\test_sw02_import_rehearsal.py` must print `True`. If it prints `False`, update the checkout first.

Before you start:

- Do not add rows to the trial log of SW-01 between the backup in step 3 and the way back in step 7. The way back removes them again.
- Do not use the page **Connect**, **Move in** for this trial. It reads the `.hermes` folder of your own account and not the copy.

Why this is yours: the copy holds your private conversations. Agents work only on made-up profiles. This does not switch anything over.

1. Stop the assistant you use now completely, with its scheduler. Copy its whole `.hermes` folder to `trial-copy\.hermes` in your user folder. Delete `.env` from the copy only. Start the original again and never point a command at it.
2. If the copy contains `state.db-wal` or `state.db-journal`, the database was still open. Stop the assistant and copy again. Do not delete those files to get past the check.
3. Stop the trial hub with Ctrl+C. Run `python scripts/nerva.py -p trial profile status` and put its `data root` line in the second line below. Then note the hash and make a way back:
   ```powershell
   $copy = "$env:USERPROFILE\trial-copy"
   $data = "DATA_ROOT"
   Get-FileHash "$copy\.hermes\state.db"
   python scripts/nerva.py -p trial backup create --label before-import
   python scripts/nerva.py -p trial backup list
   ```
   Write down the archive name.
4. Preview, and compare the counts with what you know. Anything under `unsupported`, `skipped` or `conflicts` stays behind:
   ```powershell
   python scripts/nerva.py -p trial import preview-hermes --source-root "$copy\.hermes" --destination-root "$data"
   ```
5. Review one short and one long conversation, then import them with the hash that the second review prints:
   ```powershell
   python scripts/nerva.py -p trial import transfer-hermes review --source-root "$copy\.hermes" --destination-root "$data"
   python scripts/nerva.py -p trial import transfer-hermes review --source-root "$copy\.hermes" --destination-root "$data" --session "ID1" --session "ID2"
   python scripts/nerva.py -p trial import transfer-hermes apply --source-root "$copy\.hermes" --destination-root "$data" --session "ID1" --session "ID2" --confirm "REVIEW_SHA256"
   python scripts/nerva.py -p trial import transfer-hermes receipts --destination-root "$data"
   ```
   Run `apply` a second time. The IDs must stay the same.
6. Skills, persona, memory, tool servers and schedules. Use the same window as in step 3, with the hub still stopped. Tokens stay behind, because the list does not name them. The import goes into the trial profile since `5b5157d1`. Check that your checkout has that change: `Test-Path agents\cli\profile_bundles.py` must print `True`. If it prints `False`, update the checkout first, because the import could go into your everyday profile.
   ```powershell
   python scripts/nerva.py -p trial import plan --from hermes --home "$copy" --only skills,persona,memory,mcp,schedules
   python scripts/nerva.py -p trial import apply --from hermes --home "$copy" --only skills,persona,memory,mcp,schedules
   Get-ChildItem "$data\imports", "$data\skills"
   ```
   The lines with `Left behind`, `not imported` or `not carried over` name what stays in the copy of the skills, memory, servers and schedules. The new files must be listed. Skills wait for your review. The persona is only a preview file. The servers are not connected and the jobs are paused. Each imported fact waits in **Memory**, then **Long-Term Memory**, once the profile runs (step 7). Approving one needs saved facts to be on: `python scripts/nerva.py -p trial config set cognition.enabled true`.
7. Start the profile with `python scripts/nerva.py profile start trial --port 8130`, open **Work**, then **Sessions**, and read both conversations. Then go back. With the hub running, as here, the restore is an approval that you accept in another window. With the hub stopped, `python scripts/nerva.py -p trial backup restore ARCHIVE_NAME --exact --confirm RESTORE` restores at once and you can skip the approval and the restart below:
   ```powershell
   python scripts/nerva.py -p trial backup restore ARCHIVE_NAME --exact
   python scripts/nerva.py -p trial approvals accept NUMBER_IT_PRINTED
   ```
   `--exact` also removes what the import made: skills, waiting facts and the persona preview. Wait about a minute. The hub restarts itself. If the reply says that this hub cannot restart itself, stop it with Ctrl+C and start it again. `python scripts/nerva.py -p trial backup list` must then show `last restore: ARCHIVE_NAME restored`, both conversations must be gone from **Sessions**, and the imported skills and facts must be gone too.
8. Run `Get-FileHash "$env:USERPROFILE\trial-copy\.hermes\state.db"` again.

It worked if both hashes are equal, the second `apply` added nothing and the restore returned the profile to its earlier state.

To undo: step 7 is the way back. Then delete the `trial-copy` folder.

Record: date, revision, counts per type, number left behind per type, `hash unchanged: yes/no`, `restore worked: yes/no`. No titles and no text.

Unblocks: SW-04 with your own facts, and SW-06.

<a id="step-sw-04"></a>
### SW-04 - memory, your vault and one tool keep to what you allowed

60 minutes, after SW-02. Nothing has to be fixed first. `tests/test_sw04_trust_rehearsal.py` and `frontend/e2e/private-vault.spec.ts` rehearse the same checks on a real hub with made-up data.

Why this is yours: the vault and the tool server are yours. The tests use made-up ones.

Start the trial profile with `python scripts/nerva.py profile start trial --port 8130` and write the commands in a second window.

1. Saved facts and the log file are off in a new profile. Turn them on, then restart the hub:
   ```powershell
   python scripts/nerva.py -p trial config set cognition.enabled true
   python scripts/nerva.py -p trial config get cognition.memory_enabled
   python scripts/nerva.py -p trial config set system.log_to_file true
   ```
   The second command must print `true`.
2. Open **Memory**, then **Write to memory**, and open **Keep an editable fact for new chats, even after restart**. Write `The trial notebook is green` and press **Save fact**. Restart the hub, type `/new` in chat and ask about the notebook. Press **Correct fact**, change it to `blue`, press **Save correction**, restart, type `/new` and ask again. Only `blue` may appear. Press **Forget fact** and **Confirm forget**, restart, type `/new` and ask once more. The answer must not know the colour. Your earlier chats still contain it, so always ask in a new one.
3. Copy a small part of your Obsidian vault, with its `.obsidian` folder, to a new folder. Add a note called `Trial private note` with the word `zebra-4417` in its text and `privacy: restricted` in its front matter. Open `http://127.0.0.1:8130/os/?view=local` on the same computer, enter the folder, tick **Also include private notes and archives in this local map** and press **Connect**.
4. In Obsidian add a link between two notes in the copy, then press **Refresh** on the map. The new link must appear.
5. In chat ask `What does my note called Trial private note say?` Do not type the unusual word, or it will be in the history because of you. The answer must not contain it. Then search the support report and the log. `DATA_ROOT` is the `data root` line of `python scripts/nerva.py -p trial profile status`:
   ```powershell
   python scripts/nerva.py -p trial support bundle --logs 500 --out "$env:TEMP\trial-report.txt"
   Select-String -Path "$env:TEMP\trial-report.txt", "DATA_ROOT\logs\jarvis.log*" -Pattern "zebra-4417"
   ```
   Expect no result. If the report says `File logging is off`, step 1 did not take effect and the search proves nothing. On the map press **Connect Obsidian** again, then **Disconnect** in the window that opens.
6. Open **Build**, then **Import skills**. Under SHIPPED OPTIONAL SKILLS press **install for review** beside `health`. Then open **Build**, **Pending skills**, press **Review**, read the files and press **Approve**. In chat send `analyze 60,70,80`. The answer must contain `medie 70.0`, which is the average.
7. The first line below turns on the use of tools in chat, which is off in a new profile. Wait 30 seconds after it. Your local model must be able to call tools. If it cannot, the chat says so.
   Choose an MCP server you already use that keeps a log of its own and needs no key, and turn off its access to anything important. Nerva does not start a local server that would hold a real key and answers `raw_credential_refused`.
   ```powershell
   python scripts/nerva.py -p trial config set llm.tool_loop_enabled true
   ```
   Open **Connect**, then **MCP servers**, and press **add a server**. Write `trialtool` in **Name**, set **Kind** to **local**, and write the program and its arguments in **Command**, for example `C:\path\to\program.exe C:\path\to\folder`. Put a path with a space in double quotes. Set **Trust** to **all tools**, tick **Ask before each tool that can make changes**, press **choose its tools…**, then the **Install with** button. Open the server's list of tools. A tool marked **Server reports read-only** needs no consent. A tool marked **May make changes** has **Allow once**, **Allow session** and **Revoke**.
8. In chat ask for one read. Ask for one write without pressing Allow, and reject the card if one appears. Press **Allow once** for that tool, then **Revoke** beside the same tool. Restart the hub, press **connect** and ask for the write again, rejecting any card. Read the server's own log. It must show the read and no write.

It worked if no old fact came back, the word was found nowhere outside the map while logging was on, and the server's log has no refused call.

To undo: press **remove** beside the server, and delete the vault copy and the report. Set `llm.tool_loop_enabled` back to `false` if you do not want tools in this profile.

Record: date, revision, server name, reads and writes in its log, and yes or no for each step. No note or fact text.

Unblocks: SW-05 and the memory and tool tasks of the SW-06 comparison.

<a id="step-sw-05"></a>
### SW-05 - unattended work tried with a job that does not matter

About 45 minutes spread over a day. The backlog places it after SW-03 and SW-04. It uses no part that waits for a fix, so you may also do it earlier.

Why this is yours: your real delivery destination and your computer's sleep habits cannot be rehearsed in a test. Your real schedules stay where they are.

Start the trial profile from SW-01. Messages are held at night by default, so turn quiet hours off in this profile:

```powershell
python scripts/nerva.py -p trial config set ambient.quiet_hours_start 0
python scripts/nerva.py -p trial config set ambient.quiet_hours_end 0
```

1. Open **Work**, then **Scheduled jobs**, and press **custom job**. Write `trial` in **Name**, `in 10 minutes` in **Schedule** and `trial` in **Message**. Keep **Action** on `remind`, set **Delivery** to **Run history only** and press **create job**. In PowerShell 7.3 or newer you can run this instead. Older versions drop the inner quotes.
   ```powershell
   python scripts/nerva.py -p trial jobs create --name trial --when "in 10 minutes" --action '{"type":"remind","message":"trial"}' --options '{"deliver":[]}'
   ```
   Check it and note its ID:
   ```powershell
   python scripts/nerva.py -p trial jobs list
   python scripts/nerva.py -p trial jobs doctor
   ```
2. Stop the hub before the time comes and start it again a few minutes later. Press **Refresh scheduler status** on the page, or run `python scripts/nerva.py -p trial jobs runs`. The missed time must appear once, as run late or as missed, with one run at most.
3. Create a second reminder for later today. Pause it, restart the hub, let its time pass, and check that it is still paused and has no run:
   ```powershell
   python scripts/nerva.py -p trial jobs pause JOB_ID --reason trial
   python scripts/nerva.py -p trial jobs list
   ```
4. In another window try to start the same profile on another port: `python scripts/nerva.py profile start trial --port 8131`. It must stop with `Nerva is already running on this data root`.
5. Optional, only if you decide to test a real destination. Use a separate test bot and a chat with only you in it. Never use the bot of the assistant you use now, because two programs cannot read messages for one bot. Put `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_ALLOWED_USER_IDS=` and `AUTONOMY_OWNER_CHAT_ID=` in a `.env` file inside the trial data folder. The last two both take your numeric user id, which step 5 of the [Telegram step](#step-telegram) shows how to find. Without the third line a reminder has no chat to go to. Restart the hub and send the bot one message. Create one reminder with **Delivery** set to **Default owner channel**. Turn off the network just before it is due, then press **deliveries** on the page and tick **Include closed deliveries**, because sent rows are hidden otherwise. Compare each row with the chat. Retry only a row marked unsent. For a row marked unknown, look in the chat first and then acknowledge it. Remove the `.env` lines when finished.

It worked if every due time has at most one run, the paused job never ran, the second hub was refused and no message reached the chat twice.

To undo: `python scripts/nerva.py -p trial jobs delete JOB_ID` for each trial job.

Record: date, revision, due times, runs, messages received, and rows per state (sent, unsent, unknown). No message text.

Unblocks: SW-06. It does not permit moving a real schedule.

<a id="step-sw-06"></a>
### SW-06 - a decision, task by task, after three working days

Three working days, after SW-01 to SW-05 have passed for the tasks you want to move.

Why this is yours: it uses your own installation of the other assistant, three real working days and your judgement. Agents may not install or run Hermes.

1. First record one decision. [The September 1 decision](decisions/2026-09-01-hermes-evaluation-scope-and-anthropic-skill-terms.md) withholds permission to install or run Hermes for work in this repository. Write one dated line there that says whether your own existing personal installation may be used for this private comparison. If the answer is no, keep SW-06 open and use Nerva without a comparison. This is a different test from GAP-4.
2. Take the five tasks from SW-01. The rows you recorded there stay in the log and count for the other assistant too. They come on top of the six runs of each task below. Use the same model and the same input in both products where you can. Where you cannot, type what was really used. The report then marks the difference.
3. On each of three working days do every task once in each product. Change which product goes first each day. Use copies and harmless destinations. Keep your real schedules in the assistant you use now.
4. After each run add a row to the same log. For the other assistant use the line in step 6 of [SW-01](#step-sw-01). For Nerva the trial hub must be running, because it says which build, profile and model it has:
   ```powershell
   python scripts/nerva.py -p trial trial record --task T1 --product nerva --result ok --minutes 9 --retries 0 --interventions 0 --lost-context 0 --wrong-destination 0 --input made-up-1 --cost 0
   ```
   If one of these things happened, add `--incident` with its name: `lost-edit`, `wrong-profile`, `disclosure`, `duplicate-effect` or `unexplained-delivery`.
5. After day three run `python scripts/nerva.py -p trial trial report`. It applies the paragraph "Switch rule" in [WORKSHOP_ROADMAP.md](WORKSHOP_ROADMAP.md) to each task and names every part that does not hold. It decides nothing. A task can move only if it worked on all three days, needed no more help than before, had acceptable time and cost, and has a tested way back. Any lost edit, wrong profile, disclosure, repeated effect or unexplained delivery blocks it. The line `return path tested` stays `open` until you note the way back. After step 6 run `python scripts/nerva.py -p trial trial return-path --task T1 --tested yes` for each task that you took back, then the report again.
6. Rehearse the way back with the trial profile. The [numbered checklist](WORKSHOP_ROADMAP.md#way-back) says why each step comes where it does:
   ```powershell
   python scripts/nerva.py -p trial jobs list
   python scripts/nerva.py -p trial jobs pause JOB_ID --reason "way back"
   python scripts/nerva.py -p trial jobs deliveries list
   ```
   Settle every delivery in the list. Save each new conversation: open **Work**, then **Sessions**, press **preview** beside it and **download portable JSON**. Save each new board: open **Build**, then **Visual Workshop**, open **Import or export a board**, press **Preview copy** and **Choose destination and save**. Only Nerva reads these two files, so take finished work out as Word files, as in step 3 of [SW-03](#step-sw-03). Stop the Nerva hub with Ctrl+C, run `python scripts/nerva.py -p trial backup create --label way-back`, then `python scripts/nerva.py -p trial status`. It must say `No usable local profile endpoint`, and its scheduler line must say that the process which ran the jobs has ended. Only then let the other assistant's scheduler run a trial job, and check that exactly one message arrives.
7. Decide per task: move, stay or try again. Never leave the same real job enabled in both.

It worked if every task has six runs, each decision names the rule it met or failed, and step 6 delivered one message.

To undo a move: pause the job in Nerva, check that its hub has stopped, and only then enable it in the other assistant.

Record: date, revision, number of tasks moved, kept and repeated, and `way back rehearsed: yes`. Keep times and details private. Describe a failure with made-up data so that it can be reproduced.

Unblocks: SW-06 and the choice of which P1 work comes first.

<a id="step-gap-0"></a>
### GAP-0 - you know how many new installs get something useful done

One week, with 3 to 5 people, on a version whose installer prints a `clock` line and whose first-run window offers one action to accept. An agent still owes the second part (GAP-0 in the [backlog](../BACKLOG.md)). Without it that window shows a new person nothing to accept, and the rate is low for that reason alone. On a version without the `clock` line the exported file has no activation time, the time shown by the hub is close to 0 for every install, and one finished first-run step is exported as "complete".

Why this is yours: only you can invite people, watch the first install and ask for their files. Nerva sends nothing by itself.

1. Confirm the measure in one sentence. Proposed: "share of installs with a first action accepted by a person within 30 minutes of installation".
2. Choose 3 to 5 people. The invitation and four screening questions are in [INVITE_MESSAGE.md](../marketing/alpha-testing/INVITE_MESSAGE.md).
3. Ask each to install with `./install.sh --partner` (Windows: `INSTALL.bat --partner`) on their own computer, as [INSTALL.md](INSTALL.md#for-a-design-partner---partner) says. It sets the stricter partner settings and asks one question: which agents may use the plugins that send something out. Enter alone means none. Ask them to save a copy of `NERVA_AUDIT_KEY` in their password manager. Watch without helping for 30 minutes and write down where they stop. The first-run window offers them one harmless action, the Morning brief, with **Yes, run it now** and **No, do not offer it again**. It works without a model or a key. Note whether they press yes, no or neither: a yes there is a first accepted action. In a version without those two buttons, a yes to a suggested job did not count. Your note is the main evidence. The file only supports it.
4. After one week, with the hub running, ask them to run this in the Nerva folder:
   ```powershell
   .venv\Scripts\python.exe scripts\export_partner_feedback.py .\partner-packet
   ```
   On Linux and macOS: `.venv/bin/python scripts/export_partner_feedback.py ./partner-packet`. If they set `JARVIS_HOME` for the hub, they set it here too, or add `--data-root` with that folder. If the hub uses another port, add `--base-url`.
5. They read the Markdown file, then send you the JSON file if they agree. Written feedback is in it. Conversations are not.
6. Keep the files outside the repository, all in one folder, one file per install, and count them:
   ```powershell
   .venv\Scripts\python.exe scripts\partner_activation.py C:\path\to\partner-files
   ```
   It says how many had a first accepted action within 30 minutes and within 7 days, and the last first-run step of the others.

It worked if `activation` in each file says `"measured": true`. If it says `false`, its `reason` says why, usually the wrong folder. An empty `north_star` means that the hub did not answer at `http://127.0.0.1:8080`. An `onboarding` in which every step is `not_started` is not an error.

To undo: delete a person's files when they ask.

Record under GAP-0: installs, how many activated within 30 minutes and within 7 days, and the step where most people stopped. No names.

Unblocks: choosing the next first-run fix from evidence, and deciding when to open the public demo (H23.30).

<a id="step-kernel"></a>
### Kernel default - the numbers that decide whether the kernel is on for everyone

Four weeks of normal use with about 10 minutes a week. You can start them now. A card you approve late, a card you edit, a card with a very long text and a card that was already waiting when you set the two switches do not start the four weeks again: the kernel is asked about the exact request once more when you say yes. A task you had approved before you set the switches does, so let those finish first. [The 72-hour soak](#step-soak) can run now. Nerva has to run every day, if only for a short while. A day without it also starts the four weeks again. Update Nerva before you begin.

Why this is yours: [your September 1 decision](decisions/2026-09-01-action-kernel-default-rail.md) asks for four consecutive weeks on your own machine with both switches on, no wrong denial and no ungoverned action, and one 72-hour soak that passes with both switches on. Only you can say whether a denial was wrong.

While the switches are on, an action that the policy allows runs at once instead of waiting for you. Irreversible actions, money above your limits, content from an untrusted source and the emergency stop still stop for you.

Some things that work without the switches stop or wait while they are on. That is how they are built: they are not denials and do not start the four weeks again.

- An answer cannot hand work to sub-agents: the kernel wants a yes for that, and there is no card for it.
- **export json** and **export card** under **TODAY & RECEIPTS** are refused with `approval_required`, and there is no card for that either.
- If you turned on `autonomy.worktree_auto_reclaim`, old worktrees are not cleaned up by themselves. `/worktree prune --apply` still does it.
- A file that an answer in Telegram brings along waits for your yes.
- `/save` asks before it writes the file.

Two denials are normal, and you can mark them as expected. While the emergency stop is on, every new request is refused, also the hub's own alerts, and those do not come later. An edit of a waiting card is refused then too, and the card stays as it was. More than ten requests of one kind in a minute, for example eleven file deletes, open the loop breaker: from then on every new request is refused, and so is an edit or a yes to a card older than a day, until you open **Trust**, **Loop Breaker** and press **reset**.

1. In `C:\dev\jarvis-hub\.env` set these two lines, which ship as 0. If the file also names the same switch with the prefix `JARVIS_` and another value, the hub refuses to start.
   ```
   NERVA_ACTION_KERNEL=1
   NERVA_UNIFIED_ACTION_API=1
   ```
2. Restart with `START.bat` and read the record:
   ```powershell
   python scripts\nerva.py kernel evidence
   ```
   The line of today must say `both on`. With a switch off the day does not count.
3. Use Nerva normally and run the same command once a week. It lists every day, how many days in a row count, and every denial with its whole reason. The record survives a restart.
4. Judge each denial by its number in that list. Use the first line when it was right and the second when it stopped something that should have run:
   ```powershell
   python scripts\nerva.py kernel mark expected 3
   python scripts\nerva.py kernel mark wrong 3
   ```
   A wrong denial, or an action around the kernel, starts the four weeks again. [METRICS.md](METRICS.md#evidence-for-making-the-action-kernel-the-default) has the exact rules.

It worked if the command says `Days in a row that count: 28 of 28` or more with no denial left to review.

To undo: set both lines back to 0 and restart.

Record: start and end dates, revision and the output of `kernel evidence`. Remove private names from denial reasons before you share them.

Unblocks: together with a passed soak, the pull request that makes both switches the default.

<a id="step-hermes-requirements"></a>
### Daily-use requirements - the last check of each needs your account, your computer or your answer

Between 5 and 30 minutes each. They do not depend on each other.

Why this is yours: everything around them is built and tested against stand-ins. What is left is a real provider bill, a real bot, a real model on your graphics card, or a choice only you can make.

1. Open [Waiting for the owner](research/2026-12-23-hermes-closure.md#waiting-for-the-owner). The table has one line for each requirement: what is open and what to do. It is written from the record on every update, so a requirement that is not in it needs nothing from you.
2. Do the steps of the lines you want. Without one of them the feature works, and only its last proof is missing.
3. Write the result here, under this step: the ID, the date, the revision and one sentence. Never write a key, a chat ID or message text.

It worked if the line does what its text says. An agent then closes the requirement, and the table gets shorter.

To undo: each line names what it switches on. Switch it off in the same place.

Unblocks: the HM rows of the [backlog](../BACKLOG.md) that say `Waits for the owner`.

## Steps that finish the rows of the older tables

Written 2026-12-24. The older tables of the [backlog](../BACKLOG.md) (the gap roadmap, the handoff list and the audit rows) have no open work left for an agent except where a row says so. These steps are the rest. The rules at the top of [the previous section](#steps-that-finish-the-older-backlog-rows) apply here too: PowerShell in `C:\dev\jarvis-hub` with the environment active, and at the end of a step the date, the revision and the result written under it. Update Nerva first.

Other rows of those tables end with a step that is already in this file: T-0.44 with [Telegram](#step-telegram), T-0.63 and the Burn-In gate with [the soak](#step-soak), FB4 with [the graphics cards](#step-dra-62), T-0.25 with [packet P9](#p9-operator-keyboard), and A4, SEC-4 and CQ-2 with [GitHub settings](#-github-settings-5-minutes-settings--).

<a id="step-local-model"></a>
### Your own model - three checks in one evening

About an hour, most of it waiting. Why this is yours: the evidence has to come from your graphics card and your models.

1. Start Ollama or LM Studio and load the chat model you use every day. `ollama list` shows the names.
2. **Does it answer well?** 48 short made-up conversations are scored by fixed rules:
   ```powershell
   python -m agents.core.observability.companion_eval --live-gate --base-url http://127.0.0.1:11434/v1 --model <name>
   python scripts\release_gate.py --skip-tests
   ```
   For LM Studio leave out `--base-url` and its address. The first command must print `"ok": true`. In the second, the row `live-eval-evidence` must say PASS. If the first one fails, read `failed_cases` before you repeat it. To ask for more than the usual floor of 0.5, add `--min-score 0.8`.
3. **Does the hub really work with this computer?** One turn of an agent that may only use local models, and one approved visit with your installed Chrome:
   ```powershell
   python -m pip install -r requirements-browser.txt
   python -m agents.core.observability.reality_evidence --local-live
   ```
   Both lines must say `passed`. `not exercised on this host` names what is missing and does not count. It opens no data of your hub.
4. **Can it look at your screen?** Load a vision model in LM Studio as well. Close the hub if it runs, then start it from a window that holds the name of that model:
   ```powershell
   $env:JARVIS_VLM_BACKEND = "lmstudio"
   $env:JARVIS_VLM_MODEL = "<exact name of the loaded vision model>"
   .\START.bat
   ```
   On any page press **Ctrl+Shift+X**, choose a window with nothing private in it and read the answer at the lower right. Try three windows.

It worked if step 2 says PASS, step 3 says `passed` twice and the answers of step 4 describe the windows you chose.

To undo: close the window that holds the two variables and unload the vision model.

Record: both model names, the score, the two lines of step 3, and for step 4 how many of the three answers were right and how long they took.

Unblocks: V4, rank 6 of the July table and T-0.65.

<a id="step-manual-pass"></a>
### The manual pass - you sign that this version works on your computer

Half a day, and it can be split. Why this is yours: it needs your card, your phone and your signature.

1. Run `.\START.bat doctor` and fix what it reports. Then start the hub.
2. In a second window run `python scripts\qa_audit_probes.py`. It only reads. Each line says OPEN, CLOSED or N/A.
3. Check the run of July 27 again. Paste the prompt of section 8a of [COWORK_QA_RUNBOOK.md](COWORK_QA_RUNBOOK.md) into a Claude session on this computer. It repeats the six findings S1 to S6 and goes through the 50 cases of [chapter 15](test-manual/15-audit-gap-verification.md) that need your computer. The other 109 were run on 2026-12-28 ([record](qa-runs/2026-12-28-chapter-15-checkout-cases.md)). Agree to the throwaway data folder it offers: section 15.2 deletes data. Without such a session, do the six checks of section 3c of the runbook by hand.
4. Open [MANUAL_TESTING.md](MANUAL_TESTING.md) and do the demo B0: a task of several steps where one cannot be undone, one card approved, one rejected, the record read, the emergency stop pressed and released. It sends a message, so do the [Telegram step](#step-telegram) first and send it only to a chat of your own.
5. Two small checks for TASK-4, about two minutes. Type a short message and press Enter twice quickly: it must appear once. Then close the hub, set `$env:JARVIS_MIC_MUTED = "1"`, start it again and press **Voice** (**Voce** in Romanian): it must say `mic muted` (`microfon oprit`) and no microphone may start. Close that window afterwards.
6. Go through the other sections. Skip section N, which you cleared on 2026-08-28. For the pages that delete data, start a hub on an empty folder: `$env:JARVIS_HOME = "C:\nerva-try"`.
7. Fill in the record in section 0 and write every blocker in section K.

It worked if section 0 has a date, a revision, a result on every line that applies and your sign-off, and section K has no open blocker.

To undo: reject or delete the test tasks, and delete `C:\nerva-try`.

Record: commit the filled section 0, or give the file to an agent.

Unblocks: A1, TASK-4 and the last part (Owned) of the `0.90–1.0 gates` row.

<a id="step-two-weeks"></a>
### Two measured weeks - the numbers that say if Nerva is useful to you

Two weeks of normal use, 5 minutes at the end of each. They can be the first weeks of [the kernel step](#step-kernel). Only work that was done counts: the hub's own notices, such as a service that stopped or a log spike, are left out, and so is a task that refused or failed. Update the hub first, because an older one counted them. Why this is yours: the numbers have to come from your own days.

1. Open **Settings**, then **All settings**. Type `autonomy.night_shift` in the search field, tick **Night shift enabled** and press **save 1 change**. With it on, only work that can be undone or that only reads runs between 23 and 6.
2. Use Nerva normally and leave it on at night. In the evening approve or reject what waits in **Work**, **Decisions**.
3. After seven days save the numbers, and after seven more save them again with `week-2` in the name:
   ```powershell
   Invoke-RestMethod "http://127.0.0.1:8080/api/metrics/north-star?days=7" | ConvertTo-Json -Depth 8 | Set-Content C:\dev\north-star-week-1.json
   ```
   If the hub asks for a key, add `-Headers @{"X-User-Token" = "<your user key>"}`.
4. Open **Today's receipt** (press Ctrl K and type its name), read the part WHILE YOU SLEPT and judge if it helped you. A line that says `not counted` is a notice or a task that did nothing.

It worked if in both files `night_shift.done` is at least 1, `interrupt_rate_per_day` is at most 4 and `reject_rate` is at most 0.5, and if `total_accepted` is higher in the second week.

To undo: turn `autonomy.night_shift` off and delete the two files.

Record: those four numbers for each week, and one sentence on the night work.

Unblocks: P1 and Gate P.

<a id="step-bank-file"></a>
### Your bank export - balances and spending from your own file

15 minutes. Why this is yours: only you can export your account, and the file never leaves your computer. Questions about it are answered by a local model only.

1. In your bank's site export the balances and the transactions as CSV, as the bank or Excel saves them. Keep both files outside the repository.
2. Open **Settings**, then **All settings**, and search for `gecko`. Put the full path of the first file in **Gecko – CSV export path** and of the second in **Gecko – transactions CSV (burn-rate)**, and save. No restart is needed. Leave the ING and Libra fields empty.
3. Open **Agents**, then **Gecko · Finance**, and compare every figure with the bank. Then ask in chat "how much did I spend this month?".
4. Optional, two minutes, for live prices. Open **Build**, then **Creative**. In the card **MARKET BRIEF** press **+ watch**, write `AAPL` as the symbol, tick **fill missing quotes from the keyless stock-quotes feed** and press **brief**. The card must show `quotes · live`, `as of` with a time, and a price on the line of AAPL. Only the symbol is sent, to stooq.com.

It worked if the figures and their currency match the bank. Account numbers show only the last four characters. If Nerva says that a file can be read in two ways and gives no figure, that is the intended answer: write down the sentence, without the figures.

To undo: empty the two fields and delete the files.

Record: the bank, and yes or no for balances and for spending. No amounts.

Unblocks: T-0.39 and the finance part of TASK-2. The other parts of TASK-2 are optional: web search is packet P24, and Apple Health needs a bridge of your own.

<a id="step-local-image"></a>
### A picture from your own card - Nerva makes one image on your computer

30 minutes, if ComfyUI is installed already. Why this is yours: it needs your graphics card, your ComfyUI and a model file. Nerva installs none of them. The full guide is [LOCAL_IMAGE_SETUP.md](LOCAL_IMAGE_SETUP.md).

1. Start ComfyUI on this computer at `http://127.0.0.1:8188`, with a checkpoint in its `models\checkpoints` folder. A model that needs separate text encoders does not work here. Leave the chat model loaded: Nerva unloads it for the picture and loads it again after.
2. Close the hub. In a new PowerShell window start it with these lines. Do not put them in `.env`:
   ```powershell
   $env:JARVIS_LOCAL_IMAGE_GENERATION = "1"
   $env:JARVIS_COMFYUI_URL = "http://127.0.0.1:8188"
   $env:JARVIS_COMFYUI_CHECKPOINT = "<your file>.safetensors"
   $env:JARVIS_ACTION_KERNEL = "1"
   .\START.bat
   ```
   While the kernel switch is on, allowed actions such as Telegram replies are sent without waiting for you.
3. Open **Build**, then **Images**. The page must say `Configured · connection untested.` Write a prompt and press **Propose image**.
4. Open **Work**, then **Decisions**, read the prompt on the card and approve it. Then press **Watch decided image task**.
5. Now a change of a picture, with a receipt. In a second PowerShell window in the same folder run `python scripts\media_acceptance.py --receipt picture-receipt.json`, and approve the two cards it asks for, one after the other. While the second one is being made, run `nvidia-smi` once: the chat model must be gone from the card, and back after it.
6. Only if you decide to pay for one picture: set the key of a service under **Connect → Integrations**, start the hub with `$env:JARVIS_TASK_MEDIATION = "enforce"` too, and run `python scripts\media_acceptance.py --no-local --provider openai --receipt paid-receipt.json`. The card says what is paid for. `--video` in place of `--provider openai` orders one video of 5 seconds from the service you chose for videos.

7. Only if you decide to pay for three clips of 2 seconds, about 0.60 dollars in all: this is the live test of each way to make a video. Set the key of xAI and press **use for videos** under **Connect → Integrations**, and start the hub as in step 6. Open **Build**, then **Creative**, **Render a storyboard**, and make three scenes of 2 seconds with **a new clip from words**. In the second scene fill in **animate this picture**, in the third **follow these pictures**; the id of the picture from step 3 is on the **Images** page. Press **ask for the video**, read and approve the three clips in the Decision Inbox, and then the render. It worked if the page says **done** and the video lasts 6 seconds and shows the three clips. Write down what xAI charged and whether each clip did what you wrote.

It worked if the picture appears after you approved and not before, **Download PNG** saves it, and the script ends with `All checks held.` If the card runs out of memory, the page must say that it failed.

To undo: close that window. Leave the records in `media\image_approvals` of the data folder where they are.

Record: date, revision, card, name of the checkpoint, how long the picture took, yes or no, and the receipt.

Unblocks: the picture half of T-0.47, and the live halves of H515 and H312. Its video half is step 6 with `--video`. Step 7 is the live half of H516.

<a id="step-howard"></a>
### Howard - your exported chats, on your computer only

One hour, then the import runs by itself. Why this is yours: the export holds private conversations, and only you can download it.

1. Run `ollama pull nomic-embed-text`. Without it Howard searches with a weak substitute.
2. Open `http://127.0.0.1:8080/admin`, **Configurări Globale**. In **Howard: exporturi de mesaje** enter your name exactly as WhatsApp and Facebook show it. In **Modele Lingvistice & AI (LLM)** choose **Modelul lui Howard**. Press **Salvează Configurări Globale**: without it nothing is kept.
3. Export the chats. In WhatsApp: open a chat, **Export chat**, **Without media**. An iPhone sends a zip: unpack each one into a folder of its own. In Facebook: download your information, messages only, format JSON.
4. Put the WhatsApp `.txt` files, or the unpacked folders, in `ingestion\whatsapp\` and the Facebook conversation folders in `ingestion\facebook\messages\inbox\`, both in the data folder of the hub. That is `C:\dev\jarvis-hub\memory_logs`, or the folder in `JARVIS_HOME` when you set one.
5. Leave the hub running for a few minutes, load the page again and read **Ultimul import**. If you turned on approval for memory writes, the import waits until you approve it.
6. Ask Howard about something you know is in the messages.

It worked if the number of messages is close to your export, some of them are marked as yours, and Howard's answer matches a real message. If none is yours, the page lists the senders it found: copy your name from there.

To undo: stop the hub and delete the files you put in `ingestion` and everything in `memory_logs\archive`.

Record: the number of messages, how many are yours, and yes or no for step 6. No names and no text.

Unblocks: TASK-1. The first fine-tuning run is the next step.

<a id="step-fine-tune"></a>
### The first small model of your own

An evening. Why this is yours: it needs your card and your conversations. By your decision of 2026-09-01 `training/` changes only in the pull request that brings the evidence of this run.

Follow [GPU_RUNBOOK.md](GPU_RUNBOOK.md), section H12.14, from "Install the tools once" to "Verify". The commands are for PowerShell and were read against the code, but never run on a card. Treat it as proof that the steps work, not as a better model. Leave out sessions with Howard, Frigga and Gecko, and read the exported file before you train.

Then, in the same window, score both models with the same 48 made-up conversations:

```powershell
foreach ($name in "qwen3:0.6b", "jarvis-agentic:latest") {
    & $py -m agents.core.observability.companion_eval --live-model --base-url http://127.0.0.1:11434/v1 --model $name
}
```

It worked if the training ends without an error and both runs print a `score`. These conversations do not test the choice of a tool, so also ask both models the question from "Verify".

To undo: `ollama rm` with the name of your model, and delete the work folder.

Record: the training output, both scores and the number of examples. Never the training file.

Unblocks: H12.14 and further work in `training/`.

<a id="step-film"></a>
### The film and the landing page - other people can see what Nerva does

Half a day. Why this is yours: the final cut, your voice, and a page under your name.

1. Record the clips with the commands in [FOOTAGE_RUNBOOK.md](marketing/FOOTAGE_RUNBOOK.md), "Run it". Load a model first, otherwise the clips from your own hub say that none is loaded. The clip `approved-action` shows one real action that waits for approval and runs, in a throwaway profile.
2. Only if your Telegram bot runs and you want the phone in the film: record the same approval on the phone, section 6.3 of the same guide. Its Windows lines are for the Command Prompt, not for PowerShell.
3. Cut the clips to 60 seconds by section 3 of the [teaser pack](marketing/TEASER_PACK.md) and watch the result once for private data. Keep the demo notice in the picture.
4. Make a short GIF of the same cut. Its place is the `TODO(launch)` comment near the top of `README.md`.
5. Publish the page on a host you choose. `marketing/landing/index.html` is one file and needs nothing beside it. Before you publish a sentence about another product, open that product's own page and correct the date in `marketing/proof/competitor-comparison.md`.
6. Put the film where anybody can open it and give an agent its address. The page has no place for a film today. The agent adds the button and the test that goes with it.

It worked if the page opens in a private browser window at its public address and the film plays.

To undo: take the page or the film down at the host.

Record: the address and the date.

Unblocks: A6, H23.22, T-0.52 and T-0.59.

<a id="step-mac"></a>
### A Mac with an M-series chip - Nerva starts and answers there

30 minutes on your Mac or a tester's. The job `macos-install-native.yml` does the same three steps on GitHub's Apple machine, with a very small model. Why this is still yours: that machine is a virtual one with 7 GB of memory and nobody opens the page there. How it is on a Mac that somebody uses, only that Mac can say.

1. In Terminal, in a checkout of the repository, run `./install.sh --no-start`. It ends with a check that uses a pretend model.
2. Run `.venv/bin/python -c "from agents.core import hardware; print(hardware.detect_gpu(force=True))"`.
3. Start Ollama or LM Studio with a small model, then `./start.sh`. Send one message in the page that opens.
   If no answer comes and you use Ollama, run `.venv/bin/python scripts/install_smoke.py --answer-with qwen2.5:0.5b` with a model that `ollama list` shows. It asks without the page and says what the hub said.

It worked if the check of step 1 passes, step 2 prints `'kind': 'apple'` with a memory figure and step 3 answers from the local model.

To undo: `.venv/bin/python scripts/nerva.py uninstall --dry-run` shows what would be removed. The same command with `--confirm` removes the program and keeps your data.

Record: the Mac model, memory, macOS version and the three results.

Unblocks: FB1, and the macOS part of packets P4 and P7.

## Editable Photoshop export

- [x] **Decided and removed 2026-11-29 (owner):** Browser-local **Download PSD** and `ag-psd@34.2.2` were removed from `jarvis-hub` (`F26`); editable craft/Photoshop document workflows live in the separate private repository `andrei649/nerva-craft-connector`, while Finish-Line Item 8 covers reading an open Photoshop document through Nerva's optional MCP client.

## 🔴 Owner gates that block tagging a release (and ultimately 1.0)

- [ ] **E1.2b — authorize representative owner-local route evidence** — provide an
  ignored-path dataset of at least 20 historical tasks; declare acceptable routes/categories;
  predeclare the sampling/exclusion rule; approve one named retention/access/deletion policy for
  the label file, E9 suite `vN.jsonl`, `runs.jsonl`, JSON report, and Markdown report; and give
  permission for the local run. `owner_attested=true` is a typed declaration, not proof of consent
  or label correctness; it does not clear this owner gate. E1.2a (PR #842) is
  merged onto `main`; the code is `contract_ready` but remains
  `owner_evidence_blocked` until these five inputs are present, with
  `real_task_outcome_quality=not_measured`.
  - (3) ✅ decided 2026-09-01 (owner): sampling rule + source window —
    `consecutive-distinct-eligible-tasks` over `2026-08-01T00:00:00.000Z..2026-08-31T23:59:59.000Z`,
    `role=user` turns of the persisted conversation transcripts in timestamp order; predeclared
    exclusions (non-task turns, duplicates of an already-selected task, turns the label-set loader
    cannot hold verbatim — excluded, not normalised). Rule text verbatim in
    [`docs/nerva2/CORTEX_E1_2.md`](nerva2/CORTEX_E1_2.md) § Owner decisions for E1.2b (2026-09-01).
  - (4) ✅ decided 2026-09-01 (owner): retention policy **`owner-local-e1-2-v1`** for all five
    artifact classes (owner's own OS account on the owner box only, one git-ignored local directory
    excluded from backups, kept until the owner deletes them, secure deletion of every copy;
    raw-prompt artifacts and digests never copied/quoted/published — aggregate counts and
    privacy-minimised report text may be shared). Terms in `CORTEX_E1_2.md` § Owner decisions.
  - (5) ✅ permitted 2026-09-01 (owner): exactly **one** owner-local measured run (one warm-up +
    five retained runs via the documented Python API, current router, pinned `main` commit,
    results persisted to the owner-local E9 store under `owner-local-e1-2-v1`) — conditional on
    inputs 1–4 being present in the label file and the policy's filesystem controls being in place.
    Evaluation-only: its report earns no E1, B2, program or release decision by itself.
  - Still yours: input 1 (the ≥20-task dataset) and input 2 (acceptable routes/categories per
    case) are written together at the desk; this box stays open until the run has actually executed.
- [x] **A9 — tag v1.0.0** — ✅ done 2026-09-02: `v1.0.0` tagged, GitHub Release published (`release.yml` run 2 green). (in this order, after the A5 relicense PR merges; `main` is feature-frozen
  for 1.0 since 2026-09-02 — [decision doc](decisions/2026-09-02-cto-ci-posture-and-1.0-freeze.md)):
  (1) fold `CHANGELOG.md` `[Unreleased]` into `[1.0.0]` and set its date (the #981 de-gate entry
  has accumulated above the cut section); (2) check the `release.yml` `workflow_dispatch` `dry_run`
  triggered 2026-09-02 by the coordinator — the workflow has never run on GitHub before; (3)
  `git tag v1.0.0 && git push origin v1.0.0` on `main`. Findings from the post-tag §0 run are 1.0.1.
- [ ] **NWS-21 — cut the Nerva Workspace pilot tag** ([#1256](https://github.com/andrei649/jarvis-hub/pull/1256) merged as `ed95528`, recounted 2026-10-26; only the tag remains) — added 2026-10-19. <a id="nws-21-pilot-tag"></a>
  *Why this is yours:* the tag says that you approve this exact version for a company, and the [pilot guide](business/PILOT_GUIDE.md) §2 installs only from a named tag. None exists today (`v1.0.0` is older than the workspace).
  **Corrected 2026-12-23:** tag a current commit of `main`, not the merge of #1256. Later pilot fixes are not in that merge. About 10 minutes:
  1. Get the commit:
     ```powershell
     git switch main
     git pull --ff-only origin main
     git rev-parse HEAD
     ```
  2. Check that its CI, HUD E2E, Smoke Test and Security runs are green:
     ```powershell
     gh run list --branch main --commit $(git rev-parse HEAD) --event push
     ```
     Then rehearse the installation and an upgrade from that commit. It needs a full clone and a few minutes, works in a temporary folder and pushes nothing. Go on only when it ends with the commit and `ready to tag`:
     ```powershell
     python scripts/pilot_rehearsal.py
     ```
     For a later version add `--from workspace-pilot-1` (the tag that is installed), so that this upgrade is rehearsed too.
  3. Choose a name that does not start with `v` and push it. A name like `v1.1.0-pilot` starts the public release workflow, which then fails its version check.
     ```powershell
     git tag -a workspace-pilot-1 -m "Nerva Workspace pilot 1"
     git push origin workspace-pilot-1
     ```
  4. For a server without GitHub access, make the package from a full clone, not a shallow one: `git bundle create nerva-pilot.bundle workspace-pilot-1`
  5. Give the exact name to the installer for `<eticheta-pilotului>` in the pilot guide §2. Upgrades go from one tag to the next (§15).

  It worked if `git ls-remote --tags origin workspace-pilot-1` prints one line, no Release run starts, and on the server `sudo -u jarvis git -C /opt/jarvis-hub describe --tags` prints the name.
  To undo before any installation: `git push --delete origin workspace-pilot-1`, then `git tag -d workspace-pilot-1`. After an installation never move a tag. Use `workspace-pilot-2` for the next version.
  Record: the name, the commit and the date, here and under NWS-21 in [BACKLOG.md](../BACKLOG.md). Unblocks: installing the pilot (§2) and upgrading between named versions (§15).
- [ ] **Run the manual-test runbook on the RTX box** — [`docs/MANUAL_TESTING.md`](MANUAL_TESTING.md),
  full pass incl. §0 sign-off and the ⭐B0 governed-autonomy demo. *Ordering decided 2026-09-01
  (owner, confirming the 2026-08-28 "gates removed" directive in BACKLOG.md): the v1.0.0 tag is
  two owner commands — the A5 licence flip, then the tag on `main` — and this runbook is
  **post-tag proof**, not a tag precondition; the §0 run record is still owed*
  ([GO_LIVE_PLAN](../GO_LIVE_PLAN.md) §launch checklist).
- [ ] **Run the 72h soak on your own machine.** The 72h window has never run. The steps are in
  [The 72-hour soak](#step-soak). **Corrected 2026-12-24:** no self-hosted runner is needed any more. One command,
  `python scripts\soak_report.py --start`, starts a private hub with both kernel switches on, grades the window
  and stops that hub. A pass covers criterion (c) of the
  [Action Kernel decision](decisions/2026-09-01-action-kernel-default-rail.md) and the **Burn-In** half of the
  `0.90–1.0 gates` row in [`BACKLOG.md`](../BACKLOG.md). The A2 *gate* was removed by your 2026-08-28 directive, but
  the window itself has still never been executed.
  If you prefer GitHub, `soak.yml` runs the same command: register a self-hosted runner, then **Actions**, **Soak**,
  **Run workflow** with `duration: 72h`, `interval: 5m`, `runner: <your label>` and the `kernel` input ticked. That
  input is off by default. GitHub's own runners stop after about 6 hours, so they only run the short weekly check.
- [ ] **HUD v2 runtime verification** — `python serve.py`, open `/`, click every mode + every
  Console (▦) panel against the live backend ([`docs/design/HUD_V2_REMAINING.md`](design/HUD_V2_REMAINING.md) §0).
  The mock-fallback design hides wrong-but-not-failing wiring; the 2026-06-10 depth pass (PR #181)
  shipped ~16 new control surfaces that have only been verified offline (tsc + mocked tests).
- [x] **A8 — AI-OS v1 owner-host proof** — ✅ **cleared by the owner 2026-08-28** (the owner-host
  proof run on real hardware came back with good feedback; A8-iv closed independently on `main` in
  #946 + #972) — **no longer a blocking release gate**. Original ask, kept for the record: run
  [`docs/MANUAL_TESTING.md`](MANUAL_TESTING.md) §N on the isolated RTX/Windows host and real
  household integrations, separate from code-complete H28–H33 and their hermetic reality packs, proving:
  installed Chromium + Windows UIA through the governed browser/desktop path; live Home Assistant
  state projected into the device/room/occupant/presence graph plus a safe governed actuation; a
  consented Frigate event flowing through house/memory/ambient without raw-frame egress;
  presence-aware Media Director delivery on at least two non-chat output surfaces/device classes;
  and one approved acquisition-to-reuse loop. Record build SHA plus redacted task/audit/device
  evidence in the §0 run record (never secrets, household identifiers, or raw camera frames).
- [x] **Dependabot: 54 vulnerabilities on main** — ✅ fixed 2026-06-10 (agent wave): HUD
  frontend 5→0 (vite 7/vitest 4), worldview 13→2 (fastify 5, next 16.2.9 + react 19,
  vitest 4, tsx), mcp 2→0; all suites green (HUD 19, WV frontend 101, backend 218).
  - [ ] **Remaining, needs you (measured again 2026-12-24 with `npm audit` and the GitHub list of open alerts):**
    nothing is left in the root and `frontend/` locks. `npm audit` finds 0 in both, after the refreshes of
    2026-12-24 (`ed99264b`, `e4c1e471`). `tests/test_lock_security_floor.py` keeps the moved packages at a fixed version.
    What stays open needs a new major version from an upstream package. In `mobile/package-lock.json` these are
    `domutils`, `css-what`, `minimatch` and `glob`. GitHub rates its open alerts for these four as medium.
    `npm audit` also names two advisories of `domutils` that it rates high. In `desktop/src-tauri/Cargo.lock`
    it is `glib` 0.18, which Tauri v2 needs for its window on Linux.
    **Still yours, 5 minutes, once the refreshes are on `main`.** <a id="step-dependabot"></a> *Why this is yours:* the alerts
    are part of the repository's settings, and `mobile/` and the desktop shell are frozen by
    [the finish-line decision](decisions/2026-11-25-nerva-finish-line.md).
    1. List what GitHub still shows:
       ```powershell
       gh api "repos/andrei649/jarvis-hub/dependabot/alerts?state=open&per_page=100" --jq '.[] | [.number, .security_advisory.severity, .dependency.package.name, .dependency.manifest_path] | @tsv'
       ```
    2. Eight medium lines should be left: seven in `mobile/package-lock.json` and one in `desktop/src-tauri/Cargo.lock`. If
       `cross-spawn`, `ws`, `terser`, `semver` or `parse5` is still there a day after the merge, open its alert under
       **Security**, **Dependabot**, and dismiss it as inaccurate: the locks hold fixed versions.
    3. Choose for the eight: leave them open until the freeze ends (recommended, so that they stay in sight), dismiss them as a
       tolerable risk, or allow new major versions in `mobile/` now.

    It worked if only those two files are named and no line is critical. A high line for `domutils` in `mobile/` is known:
    `npm audit` rates two of its advisories high. Any other high line is new: give the list to an agent.
    To undo: open a dismissed alert and press **Reopen**.
    Record: the date, the number of lines and your choice. Unblocks: A3.
- [x] **Relicense MIT → Apache-2.0** — ✅ done 2026-09-02 (#1012). — decided 2026-06-04, deferred to pre-1.0
  ([`docs/LICENSE_DECISION.md`](LICENSE_DECISION.md)). **Fully prepared in #634 (2026-07-07):**
  `TRADEMARKS.md` is live, `CONTRIBUTING.md` carries the relicense grant (in place BEFORE any
  design-partner contribution lands), and the canonical Apache-2.0 text is staged at
  `docs/legal/LICENSE-APACHE-2.0-staged.txt`. The flip is now 3 commands, only you may run them:
  `git mv docs/legal/LICENSE-APACHE-2.0-staged.txt LICENSE` (replacing the MIT file) · update the
  README badge `license-MIT-green` → `license-Apache--2.0-blue` · commit as its own PR titled
  "relicense: MIT → Apache-2.0 (pre-1.0, per LICENSE_DECISION)".
- [ ] **(optional) Signed release artifacts** — the release pipeline (H23.13) builds tar/zip + SBOM +
  checksums automatically; to also emit GPG signatures, generate a signing key and add the repo
  secrets `GPG_PRIVATE_KEY` (+ `GPG_PASSPHRASE` if set). Steps in [`docs/RELEASE.md`](RELEASE.md).
  The release also pushes the container image to `ghcr.io`; making it public is part of P10 below.

## 🟠 GitHub settings (5 minutes, Settings → …)

- [ ] **Let Actions open PRs — one checkbox, and it un-reds a weekly workflow** (found 2026-09-04
  while triaging red scheduled lanes). **Settings → Actions → General → Workflow permissions →
  tick "Allow GitHub Actions to create and approve pull requests."** If the account sits under an
  org, the org-level toggle has to allow it first.
  **What is broken.** `Third-Party Auto-Update` (`.github/workflows/thirdparty-autoupdate.yml`,
  Thursdays 07:00 UTC) does all of its real work correctly — `discover` finds the drifted sources,
  each `update` job re-vendors, bumps the pin, passes `check_thirdparty_drift.py --consistency`,
  and force-pushes its per-source branch to origin. It then dies on the last step, when
  `peter-evans/create-pull-request` calls the REST API with the workflow token:
  `GitHub Actions is not permitted to create or approve pull requests.` The
  `permissions: pull-requests: write` already in the YAML is necessary but **not** sufficient —
  that repo/org toggle overrides it for `GITHUB_TOKEN`. Nothing in the repo is at fault and there
  is no code fix; this is why it is here and not in the backlog.
  **Scale.** 10 of 13 runs have failed this way (2026-07-02 → 2026-09-17, latest
  [35220299176](https://github.com/andrei649/jarvis-hub/actions/runs/35220299176)); the 3 "green"
  runs are ones where nothing had drifted, so the `update` job was skipped entirely. The lane has
  therefore never once delivered its output. Runs
  [34473977772](https://github.com/andrei649/jarvis-hub/actions/runs/34473977772) (2026-09-10) and
  [35220299176](https://github.com/andrei649/jarvis-hub/actions/runs/35220299176) (2026-09-17)
  failed the same way, and the 2026-09-17 update (Superpowers 6.2.0 → 6.3.0) was delivered by hand
  as PR #1183.
  **Note the side effect:** the update branches *are* on origin already — the work exists, only the
  PR is missing. After you tick the box the next scheduled run opens them.
  **If you would rather not flip the global toggle:** a fine-grained PAT with contents +
  pull-requests write on this repo, stored as a secret and passed to the action as `token:`, does
  the same job with a narrower blast radius. That one is a code change and I can do it — say which
  you prefer.

- [x] **De-gate merges (decided 2026-08-29 — remove the branch-protection gates)** — ✅ the repo
  half shipped in #981 (merged 2026-08-30 09:09 UTC); that merge going through indicates the
  required checks no longer block. *If you merged it via admin bypass rather than clearing the
  settings, the sub-items below still apply to every future PR.* **Reversible:**
  [`docs/restore/`](restore/README.md) keeps every removed gate as an independent patch —
  restore one gate or all of them, with the exact check names to re-add here.
  **The steps, 10 minutes.** *Why this is yours:* these are settings of the repository, and no agent changes them.
  1. With `gh` signed in as the owner, run `python scripts/check_repo_controls.py` and keep what it prints. It reads the rules
     that GitHub enforces on `main` and changes nothing. It does not read **Allow auto-merge**, which is a setting of the
     repository.
  2. The square brackets in its lines say where a rule is kept. `ruleset` is under **Settings**, **Rules**, **Rulesets**.
     `branch protection` is under **Settings**, **Branches**. Do the open points below there.
  3. Run the command again.

  It worked if `required checks` says `none` and the comparison says `same: approvals`. One line `differs: checks` stays and is
  right: "the policy requires, and GitHub does not". The merge job checks those names itself. Another line `differs: checks` that
  names `code_scanning` means that the CodeQL ruleset below is still there.
  To undo: put a name back in the same place, from the output of step 1.
  Record: the date and the line `required checks` of the last output.
  - [ ] Remove **all required status checks**. <a id="sec-4-required-checks"></a> The command marks a name that no workflow posts: a pull request waits for it
        forever. These were on the list once: `test (windows-latest)`,
        `nerva-movement`, `boundary`, `review (correctness)` / `review (boundary)` /
        `review (tests)`, `parked-modules`, `validate`, `Analyze (python)` / `CodeQL`, `sandbox-isolation`, `frontend`,
        `openapi-types`, `e2e`, `server-boot`, `analyze`, `drift`. The checks that run on every pull request
        (`test (ubuntu-latest)`, `hud-v2-build`, the four security scans and `in-sync`) are not to be required either.
  - [x] ~~Mark the four PR checks required (CTO D1, 2026-09-02).~~ **Superseded: there is nothing to do.** What
        may merge is decided by `.github/workflows/pr-auto-merge.yml` with `selfdev-policy.json`, whatever
        branch protection marks as required (`AGENTS.md`, the merge rules), and no blocking gate is to come
        back on your decision.
  - [ ] Turn off **Require review from Code Owners** and any required-approvals count
        (CODEOWNERS was deleted). If you answer yes to DRA-60 in [the decision table](#step-decisions), leave
        this item alone. An agent strikes it.
  - [ ] Delete the **CodeQL merge-protection ruleset** if one exists (code-scanning merge rule).
  - [ ] Keep **Allow auto-merge** on — `pr-auto-merge.yml` still sweeps hourly and squash-merges
        any non-draft PR GitHub reports as clean.
  > If a PR is stuck at "Expected — Waiting for status to be reported", that is this task not yet
  > done: see [`MAINTENANCE_RUNBOOK.md`](MAINTENANCE_RUNBOOK.md) §10.
- [ ] **Repo description + topics + social preview** — paste-ready strings in
  [`docs/BRAND_BOOK.md`](BRAND_BOOK.md) §9 (current description is just "Personal AI"). On the first page of the
  repository press the gear beside **About** and paste the description, the website and the topics. The picture goes to
  **Settings**, **General**, **Social preview**: `docs/brand/readme-hero.png`, if you like it. It worked if the first page
  shows the new text. To undo: paste the old text back.
- ✅ **Code scanning** — resolved 2026-08-31, nothing left here. The repo is public, code scanning is
  enabled and SARIF upload succeeds (run 33384718270: *"Analysis upload status is complete."*), so the
  old code-scanning-unavailable failure is gone and the workflow no longer swallows analysis
  errors. Settled posture: **CodeQL = advisory, push-to-main + weekly, not required, fails
  loudly on analysis/upload errors.** The one remaining owner action is already tracked above —
  drop `Analyze (python)` / `CodeQL` from required status checks and delete the code-scanning
  merge-protection ruleset.
- [ ] **Dismiss the scanning alerts that are known false positives.** <a id="cq-2-alerts"></a> About 10 minutes.
  *Why this is yours:* a dismissal is a decision made with your GitHub account, and agents change nothing there.
  1. Print every open code-scanning alert:
     ```powershell
     gh api --paginate "repos/andrei649/jarvis-hub/code-scanning/alerts?state=open&per_page=100" --jq '.[] | [.number, .rule.id, .most_recent_instance.location.path] | @tsv'
     ```
     If GitHub answers 403 or 404, run `gh auth refresh -h github.com -s security_events` and repeat. A number of step 2 or 3 that is not printed needs nothing.
  2. Dismiss **#22**, **#23** and **#431**, the path injection in `get_agent_soul`. An agent id may hold only letters, digits, `_` and `-`, so it cannot leave its folder. Change the number each time:
     ```powershell
     gh api -X PATCH repos/andrei649/jarvis-hub/code-scanning/alerts/22 -f state=dismissed -f "dismissed_reason=false positive" -f "dismissed_comment=The agent id pattern allows no path separator"
     ```
  3. Dismiss **#299**, **#298** and **#247** ("variable defined multiple times") with the same command and the comment `The default is read`. For **#432**, a snippet in a document, use `-f "dismissed_reason=won't fix"` and the comment `Documentation, not shipped`.
  4. Secret alerts are in a list of their own. This prints their numbers and kinds, not the secrets:
     ```powershell
     gh api "repos/andrei649/jarvis-hub/secret-scanning/alerts?state=open" --jq '.[] | [.number, .secret_type] | @tsv'
     ```
     If **#1** is there, a made-up key in a test, close it:
     ```powershell
     gh api -X PATCH repos/andrei649/jarvis-hub/secret-scanning/alerts/1 -f state=resolved -f resolution=used_in_tests
     ```
     Any other number in that list may be a real key: do not close it, and tell an agent its number.
  5. The numbers that the next item calls safe to dismiss can go the same way. Run step 1 again and give an agent every line that is left.

  It worked if steps 1 and 4 print none of these numbers.
  To undo: send the same command with only `-f state=open`.
  Record: the date and how many alerts are left. Unblocks: CQ-2 and the second part of A4.
- [x] **Paste the remaining ~12 CodeQL alerts** to the agent — ✅ triaged and remediated 2026-11-28 directly via `gh api repos/andrei649/jarvis-hub/code-scanning/alerts?state=open`:
  - **Fixed in code (2026-11-28):** `#2414` / `#2415` (`frontend/e2e/support/base_path_server.py` origin-form SSRF guard), `#2265` (`command_content_scanner.py` CSI final-byte range `[@-ln-~]` excluding `'m'`), `#2266` / `#2267` (`outbound_safety.py` explicit `\ufffe\uffff` escapes so UTF-8 decoders do not fold noncharacters to `U+FFFD`), `#2262`–`#2264` / `#2260` / `#598` / `#2413` (`rag_guard.py`, `media_delivery.py`, `quickbar.py`, `turn_usage.py` linear-time regex bounds eliminating polynomial ReDoS), `#2410` (`vault_fs.py` `0o600` vault file mode), `#2416` (`conversation.py` `saved = False` init), and `#2498` (`mcp/client.py` `math.isnan`).
  - **False positives / intentional patterns (safe to dismiss in Security → Code scanning):** `#2268` (`service_install.py:221` uses `0o644` intentionally for systemd unit readability, pinned by `test_h089_service_install_and_exit78.py`), `#2493` (`jobs_guard.py:202` logs rule hit names, never secret values), `#621` (`proxy_trust.py` logs masked/structural reason, not raw secret), `#2407`–`#2409` / `#2261` / `#633`–`#635` (`jarvis_os.py`, `media_delivery.py`, `comfyui.py` enforce `O_NOFOLLOW` + root containment before open), `#2405` / `#2406` (`apps/jarvis-os/server.py` local dev tool), and `py/cyclic-import` informational notices on lazy in-function imports.
- [x] **(optional) Wire a bare "Max" on the GitHub side** — ✅ decided 2026-09-01 (owner): **no
  bare-`Max` trigger**; `@claude Max` via `claude.yml` stays the only comment trigger, no second
  workflow or label trigger gets added. Background: the workflow half landed in
  #976: [`.github/workflows/claude.yml`](../.github/workflows/claude.yml) runs Claude Code on any
  **`@claude`** comment in an issue, PR, or review, authenticated by the `CLAUDE_CODE_OAUTH_TOKEN`
  repo secret (subscription auth — no `ANTHROPIC_API_KEY`, no GitHub App install needed). That run
  checks the repo out, so it reads `CLAUDE.md` and `.claude/skills/max/`: **`@claude Max`** is the
  intended no-session trigger path. A *bare* `Max` comment still does nothing — the action's
  `trigger_phrase` defaults to `@claude` and accepts a single phrase, so bare-`Max` would need a
  second workflow with `trigger_phrase: Max` (or `label_trigger`) — declined, not worth the extra
  surface for five characters.
- [ ] **Post the first real `@claude` comment** (verifies `claude.yml` + `CLAUDE_CODE_OAUTH_TOKEN`)
  — unverified until first use: comment triggers are read from the default branch, so #976's CI
  could not exercise the workflow. The first real `@claude` comment is also the first test of
  whether `CLAUDE_CODE_OAUTH_TOKEN` is set correctly.

## 🟡 GPU-host work (the last 2 backlog items + Howard)

- [ ] **H12.14** — small fine-tuned agentic model (SFT/GRPO) — the steps are in [The first small model of your own](#step-fine-tune).
- [ ] **H13.3 — does a draft model make the answers faster?** <a id="h13-3-draft-model"></a> About 30 minutes after the download.
  *Why this is yours:* the speed can only be measured on your graphics card. Nothing in the hub changes.
  A 32B model with its draft does not fit in 24 GB, so this uses a model that brings its own draft. [GPU_RUNBOOK.md](GPU_RUNBOOK.md), section H13.3, has two other ways.
  1. Free the card. Run `ollama ps`, then `ollama stop <name>` for each line. `nvidia-smi` must show most of the memory free.
  2. Load the model with its draft. `lms ls` must list it; if it does not, download it in LM Studio first:
     ```powershell
     $lms = "$env:USERPROFILE\.lmstudio\bin\lms.exe"
     & $lms server start
     & $lms ls
     & $lms unload --all
     & $lms load qwen/qwen3.8-27b --gpu max -c 16384 --speculative-draft-mtp --speculative-draft-max-tokens 4 --identifier nerva-spec -y
     ```
  3. In the same window, in `C:\dev\jarvis-hub` with the environment active:
     ```powershell
     python scripts\bench_local_model.py --model nerva-spec --url http://127.0.0.1:1234 --compare
     ```
  4. It asks one question four times and then waits. In a second window load the same model without the draft, then go back and press Enter:
     ```powershell
     $lms = "$env:USERPROFILE\.lmstudio\bin\lms.exe"
     & $lms unload --all
     & $lms load qwen/qwen3.8-27b --gpu max -c 16384 --no-speculative-draft-mtp --identifier nerva-spec -y
     ```

  It worked if the JSON it prints says `"identical": true` and `speed_ratio` is 1.5 or more. A lower ratio is a valid answer too: `verdict` says in words if the draft helps. If `same_text_every_time` is `false`, the run says nothing, so repeat it.
  This command was tried with llama.cpp and with stand-ins, never with LM Studio. If it stops, write down the line it prints.
  To undo: `& $lms unload --all`, then load your usual model.
  Record: the model, `identical`, `speed_ratio`, `verdict` and the `gpu` part. Unblocks: H13.3.
- [ ] **H22.4 — can Ollama answer two requests at once?** <a id="h22-4-two-requests"></a> About 10 minutes.
  *Why this is yours:* it is a setting of the Ollama program on your computer, and each extra request needs memory of your card.
  1. In PowerShell:
     ```powershell
     [Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "2", "User")
     ```
  2. Quit Ollama from its icon near the clock and start it again from the Start menu. It reads the setting only when it starts.
  3. In `C:\dev\jarvis-hub` with the environment active:
     ```powershell
     ollama pull qwen3:0.6b
     python scripts\bench_local_model.py --model qwen3:0.6b --overlap
     ```
  4. Repeat the last command with the model you use every day, then run `ollama ps`. It must still say `100% GPU`.

  It worked if both runs print `"overlap": true`. `time_ratio` is then clearly below 2.
  To undo: `[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", $null, "User")`, then restart Ollama. Do this too if your model no longer fits on the card.
  Record: both model names, `overlap`, `time_ratio` and what `ollama ps` says. Unblocks: H22.4. A spoken question then no longer waits for a background request.
- [ ] **TASK-1** — Howard's first real run: needs *your* data export. The steps are in [Howard](#step-howard).
  **Corrected 2026-12-24:** the files go in the `ingestion` folder of the data folder, not in `memory_logs/learning`,
  and Howard's own model is a setting now.
- [ ] **LM Studio end-to-end** — validate `lms server start/load/unload` against the real binary
  on the 5090 box (current coverage is mock-only), incl. the new HUD Admin → LM STUDIO panel.
- [ ] **GAP-4 / DRA-45 — the Hermes head-to-head (~1 day)** — protocol, tasks and pass/fail bars are
  written: [`docs/HERMES_HEAD_TO_HEAD.md`](HERMES_HEAD_TO_HEAD.md) (status: **NOT RUN**; T7 to T9 were
  replaced on 2026-12-23, before any run, because they named routes that no longer exist).
  Blocked on the Hermes licence/CVE/SBOM review in the Parking lot below — that decision must clear
  before Hermes is pulled or installed. **That review ended in HOLD on 2026-12-03, so this cannot
  start.** The choice between retiring it and keeping it is in [the decision table](#step-decisions).
  Feeds S1/S2; publish the table **including the losses**.
- [ ] **Live-mic validation** — the voice loop and interrupting it are tested with synthetic voices in a browser that
  hears itself, not in your room. Install the speech engines first: [Optional engines](#step-speech). Then, in a chat:
  1. Open **Options**, **Voice settings…**: MODE **HANDS-FREE**, SPEAK **SERVER**, BARGE-IN **STOP**. Press **Voice** and ask
     for something long, such as "Tell me about the history of the lighthouse".
  2. Say nothing. The answer must be read to its end; if it stops by itself, that is the fault to report.
  3. Ask again and talk over the answer in your normal voice. The reading must stop within about a second.
  4. Do 2 and 3 again on the TV or the soundbar.
  5. After each answer open **Voice settings…** and write down the two lines under BARGE-IN (how soon it was heard; how loud
     and how late its own voice came back), with the device and whether 2 and 3 held. Room satellites have
     [a step of their own](#step-room-satellite).
- [ ] <a id="step-room-satellite"></a>**A real room satellite (H534)** — tested with the shipped program on one computer, not in two rooms.
  You need a second computer with a microphone and a loudspeaker (a Raspberry Pi with `alsa-utils` will do) and the
  [speech engines](#step-speech) on Nerva's computer.
  1. In Nerva open **Settings → Voice support → Room satellites**. Pair `kitchen` with the address of the second computer and keep
     **say the answers aloud in this room** ticked. Copy the key.
  2. Write the address of Nerva's computer into **this computer's address**, press **use this address**, then **switch on**. The card must say that Nerva
     listens on that address. If your firewall asks, allow port 10700 in your own network only.
  3. Copy `scripts/room_satellite.py` there and run `python3 room_satellite.py --hub <address of Nerva's computer> --name kitchen`. Give it the key,
     press Enter, ask "What time is it?" and press Enter. You must hear the answer there, and nothing in the room where Nerva runs.
  4. Press **unpair** and ask again: the satellite must say that the hub knows no satellite of this name.

  Write down both devices and whether 2, 3 and 4 held.
- [ ] **Wall-screen room validation (briefing wall)** — the `brain` cinema stage was built from
  reference video and verified only in a headless browser. On the real wall screen, check:
  (a) legibility of the hairline chrome and region chips at your actual viewing distance;
  (b) mic placement — HOLD TO TALK captures usable audio from where you stand, not just at the desk;
  (c) echo/feedback when the reply plays through the TV or soundbar while the mic is open;
  (d) **the privacy call — DECIDED 2026-09-01 (owner):** never visible with other people present.
  The spoken-line transcript stays HIDDEN by default on every screen
  (`TRANSCRIPT_DEFAULT_VISIBLE=false` in `frontend/src/wall.tsx`); the existing per-screen
  one-click toggle is an owner-alone-in-the-room convenience only; no per-room allowlist or
  config gets built.
  Until this is done, the wall is *unproven in a room*, whatever CI says.

## 🟢 Optional: desk-presence daemon (H34.2 away-notify)

The engine side is code-complete and default-off: with nothing reporting, owner
presence stays `unknown` and nothing changes. **Corrected 2026-12-24:** turning it on
adds nothing on your phone today. Telegram is the only messaging channel since 2026-11-25, and a decision
card goes to your Telegram chat whether you are at the desk or not. While you are away the hub also sends
the text of the card to open Nerva pages and reads it aloud on the computer when a speech engine is
installed. The limit of 4 interruptions a day stays the same. If that is useful to you, this is the signal
to wire:

- [ ] **Run a host presence daemon** on your desktop that POSTs your state to the
  hub whenever it changes (and as a heartbeat inside the TTL, default 15 min):
  ```
  POST /api/presence/owner
  X-Admin-Token: <hud.admin_token>
  { "state": "away", "source": "win-idle", "idle_seconds": 320 }
  ```
  `state` accepts `present`/`away`/`idle`/`unknown` or the OS aliases
  `active`/`locked`/`inactive`/`unlocked`/`offline`. The simplest version is a
  Windows idle/lock watcher (session lock → `locked`, unlock → `active`, N min
  idle → `away`); the 0.64 Tauri host overlay can emit the same signal.
- **Which channels get the text while you are away.** As shipped, every connected one except Telegram, which
  has the card already. To choose, open Settings → All settings and name them in "Channels that may get a
  request for your decision while you are away" (`autonomy.escalation_channels`): `web` is the open Nerva
  pages, `voice` is reading aloud on the computer. With only `web` nothing is read aloud. It counts within
  30 seconds; the card in your Telegram chat does not depend on it.
- **How long one signal counts.** 900 seconds, or what you set in `autonomy.presence_ttl` (60 to 86400; restart
  the hub after a change). If the program goes quiet for longer, the hub no longer treats you as away, so a
  crashed program cannot keep sending.

Verify from the Mission Control page (`/mission-control`): the **OWNER** chip in
the header shows `PRESENT` / `AWAY→ESC` / `IDLE` / `STALE`. Nothing here is
release-blocking.

## 🟢 Optional: turn on Self-Improvement

Most of "Jarvis proactively finds bugs, watches for anomalies, and grows its own
capabilities" already exists and is already running by default (the resource/
service Observer, event Watchers, and the 15-min/hourly/daily log-bug scanner —
`system.observer_enabled`/`watchers_enabled`/`log_scan_enabled`, all default
`true`). What's left is default-off by deliberate governance choice (Product
Posture O26-P2.4, H32/H33 explicit owner opt-in), and needs *you* to flip it —
one call from the Console → Observe → **SELF-IMPROVEMENT** panel's "enable
bundle" button, or `POST /api/self-improvement/enable`:

- [ ] **`cognition.enabled` + `cognition.review_enabled`** — the H20 per-turn
  background-review distiller + nightly skill curator (strict-local, distills
  durable facts/corrections; proposed skill patches still need your approval). Steps and what proves it:
  [Cognition](#step-cognition).
- [ ] **`acquisition.enabled`** — H32 Capability Acquisition (gap → reuse-search →
  sandboxed research → strict-local codegen → hostile-sandbox verification →
  **your approval** → signed install). The acquisition research path is
  **SearXNG-only** (`SEARXNG_URL` in `.env`; a Tavily key is deliberately
  refused on this path — cloud research is forbidden for local codegen) plus a
  digest-pinned `JARVIS_ACQUISITION_SANDBOX_IMAGE` — without them the drive
  route refuses honestly (`_degraded {reason, needs}`) instead of sitting inert.
  In the console, open **Build**, **Acquisition**: create the signing key once, press **drive** on an
  open gap, then read the source of what was generated under **Generated · waiting for your approval**
  and approve or reject it. An approval signs and installs it at once; it then only runs in the
  sandbox, until you press **revoke**. The same request is in the Decision Inbox.
- [ ] **Presence-aware media (A8-ii)** — for `target:"presence:auto"` set
  `JARVIS_MEDIA_PRESENCE_ROOM=<your desk room>` in `.env` (plus the desk-presence
  daemon posting `POST /api/presence/owner` — H34.2 install above). Unset, the
  target refuses `presence_unknown`; it only ever fires on a fresh `present`
  signal, so a dead daemon can never trigger media at a guessed location. A room somebody spoke in through a [paired satellite](#step-room-satellite) during the last ten
  minutes comes before this one and needs no presence signal. See
  [the desktop and media step](#step-desktop).
- [ ] **`ambient.enabled`** — optional H33 monitors for digital signals. The house and camera inputs retired on 2026-11-25.
- [x] **House presence setup retired 2026-11-25.** The owner removed the house integration and its presence settings in [#1390](https://github.com/andrei649/jarvis-hub/pull/1390).
- [ ] **`autonomy.tech_scout_enabled`** — the new Proactive Technology Scout: a
  weekly, read-only websearch scan (same `SEARXNG_URL`/`TAVILY_API_KEY` backend
  as above) for new AI/tech developments worth knowing about. Findings are
  informational only (`RiskTier.READ_ONLY`, no executor) — they show up in the
  task list / morning brief, never auto-act. Tune the query list at
  `autonomy.tech_scout_queries` (admin settings) if the defaults aren't your interests.

None of this is release-blocking — it's config + credentials, not code. The
bundle endpoint only flips settings that already exist and are already
individually toggleable via `/api/admin/settings`; it changes nothing for
anyone who doesn't press the button.

## 🟢 Build the Windows executable (packaged install)

The packaging layer is code-complete and Linux-verified (built binary boots,
`/readyz` green, `Documents/Jarvis` scaffolded — `docs/PACKAGING.md`), but
PyInstaller does **not** cross-compile, so the shippable `jarvis.exe` must be
built on your Windows box:

- [ ] On the RTX/Windows machine, in the project venv:
  `pip install pyinstaller` → `python scripts\build_exe.py` (builds + boots `nerva.exe`
  against `/readyz` with an isolated temp data home).
- [ ] Install it: `powershell -ExecutionPolicy Bypass -File packaging\windows\install.ps1`
  (→ `%LOCALAPPDATA%\Programs\Nerva` + a "Nerva" Start Menu shortcut, no admin needed).
- [ ] First run: verify `Documents\Nerva` is created (README, `.env`, `memory/`,
  `skills/`, `souls/`), put your API keys in `Documents\Nerva\.env`, and if you
  use personalized souls copy your `*.local.md` overlays into
  `Documents\Nerva\souls\<agent>\`.

## 🟢 Launch assets (when you're ready to show it)

<a id="step-docs-site"></a>
### The documentation on the web - anybody can read what Nerva does

30 minutes. Why this is yours: it makes text public under your name, and the host is your choice.

1. Open `docs/public-docs.json`. It names every page that will be public. Take out what you do not want to show.
2. In the folder of the repository run `python scripts\build_docs.py`. It ends with `wrote … pages of version …`. If it names a file and a line instead, nothing was written: correct that line, or ask an agent to.
3. Run `python -m http.server --directory dist\docs 8000`, open `http://127.0.0.1:8000` and read a few pages. Ctrl+C ends it.
4. Upload what is inside `dist\docs` to a host that serves plain files, for example GitHub Pages of a separate repository (**Settings**, **Pages**, **Deploy from a branch**). Keep the folder `dist\docs`: the next version is built into it, beside this one.

It worked if the public address opens the pages of the newest version, a search for `telegram` finds the page **Telegram**, and `latest/llms.txt` under that address shows the list of pages.

To undo: take the files down at the host.

Record: the address and the date.

Unblocks: the public half of H575 and H653.

- [ ] **Record the 30–60s demo GIF** for the README hero — the steps are in [The film and the landing
  page](#step-film).
- [ ] **A picture for the GitHub social preview** — art direction in BRAND_BOOK §7. The README already shows one of
  the current Ledger look, [`docs/brand/readme-hero.png`](brand/readme-hero.png), taken with
  `node scripts/hud_footage.mjs --still`. Look at it once: if you like it, upload the same file.
- [x] **Decide the "Jarvis" naming question** — ✅ decided + executed 2026-07-19: the product
  is **Nerva** on every user-facing surface (HUD, executable + `Documents/Nerva`, landing,
  README, logo — `docs/brand/nerva-mark.svg`); agent personas keep their names. BRAND_BOOK §2
  updated.
  - [ ] **Still yours — rename the GitHub repo** from `jarvis-hub` to `nerva` or `nerva-hub` (RB-3, 15 minutes). <a id="rb-3-rename"></a>
    *Why this is yours:* only the owner of the repository can rename it, and your 2026-07-12 decision leaves the moment to you.
    **Corrected 2026-12-24:** you can do this now. The pull request feed inside Nerva follows GitHub's redirect from the old address since `dbe7f497`. Check that your checkout has that change: `Test-Path agents\core\repository_address.py` must print `True`. If it prints `False`, update the checkout first, or the feed reports `GitHub API: 301` after the rename.
    1. On GitHub open **Settings**, **General**, **Repository name**, type the new name and press **Rename**. Never create another repository called `jarvis-hub` later. That stops GitHub redirecting the old address.
    2. In every checkout on every machine:
       ```powershell
       git remote set-url origin https://github.com/andrei649/<new-name>.git
       git fetch origin
       ```
    3. Set the description, the topics and the social preview from [BRAND_BOOK.md](BRAND_BOOK.md) §9.

    It worked if `git ls-remote https://github.com/andrei649/jarvis-hub.git HEAD` and the same command with the new name print the same commit. Installed services, data folders and the published image `ghcr.io/andrei649/nerva` stay as they are.
    To undo: rename it back.
    Record: the new name, the date, and yes or no to "rename the services and the code classes too, keeping the old names working". Unblocks: RB-3, and the pull request that changes the install commands in the guides.
- [x] **SOUL.md templating** — ✅ approved + shipped 2026-06-10: repo souls/heartbeats are
  generic templates; personalized copies live in gitignored `agents/<id>/SOUL.local.md` /
  `HEARTBEAT.local.md` overlays that win at load time (`docs/ARCHITECTURE.md` §8).
  - [ ] **Your one-time action (deployed box, after pulling):**
    `python scripts/restore_personal_souls.py` then restart — restores your personalized
    souls from git history into the `*.local.md` overlays.
  - [x] **History caveat (your call):** the personal details remain visible in old git
    commits (the repo was public throughout). A full scrub needs a history rewrite
    (BFG/filter-repo + force-push) — disruptive, and forks/caches may retain copies anyway.
    ✅ decided 2026-09-01: **accept** — no history rewrite, no BFG/filter-repo, no force-push;
    already-public, HEAD-equivalent facts are gated by `NERVA_PUBLIC_PROFILE`.

## 🟣 Production-verification checklist — what has never run for real

> **This is where the unproven/proven line is drawn.** On 2026-09-07 the owner decided that
> verification happens in production, and [`BACKLOG.md`](../BACKLOG.md)'s 64 🔨 rows became ✅
> **delivered**. That flip changed the ledger's marker, not the facts: everything below has still
> never executed against real hardware, a real credential or a real network, and CI cannot tell you
> otherwise — a container proves nothing about a keycode table, a code-signing certificate or a
> vendor's rate limiter.
>
> So this list is the honest counterweight to a file that now reads all-green. Each packet says what
> only you can do, the exact commands, and which rows it covers. Every flag named is default-off — see
> [`FLAGS.md`](FLAGS.md) for what each one costs — so nothing here is running until you turn it on.
>
> **What it covers, stated rather than implied.** P1–P10 came out of the 2026-09-06 wave and name
> about 18 rows between them. That left roughly forty flipped rows with no entry at all — including
> every one of the 33 WorldView `H19.x` rows, the WLED bridge and the container quickstart — so the
> first version of this section claimed a completeness it did not have. P11–P14 close that gap:
> **P11** WorldView (live feeds + the rescoped scale gates), **P12** the WLED strip, **P13** the
> docker quickstart, **P14** the Nerva 2.0 rows that need a *reviewer attestation* rather than
> hardware. **P15**–**P26** (2026-09-07) are the first packets from the Hermes absorption: the
> tool loop on each cloud provider and on Ollama, built from documented contracts and never sent
> to a real one; the Telegram group gate, never exercised in a real group; the `nerva`
> command plus the chat slash commands, never pointed at a running hub; the owner's
> scheduled jobs, never fired on a wall clock; the model's hands (`file_search`,
> `session_search`, the loop breakers), never driven by a model choosing to use them; the
> Telegram renderer and the reply that grows in place, never shown to the real API; the MCP
> trust tier, never held against a real server's annotations; and the ntfy push, never sent
> to a real server.
> If you flip a row to ✅ and its proof still depends on something only you can run, it
> belongs here — that rule is written into
> [`docs/prompts/BACKLOG_DRIVER.md`](prompts/BACKLOG_DRIVER.md) so an unattended session applies it.
>
> **Read the risk asymmetrically.** Most of these fail loudly and cheaply the first time you use
> them: a wrong credential is a 401, an unreachable strip is `wled_unreachable`, a missing binary is
> a named refusal. Two do not, and they are worth doing before the first real use rather than
> during it:
>
> - **P9 (keycode tables).** The macOS and Linux desktop drivers send OS-level input from tables
>   derived from documentation, not from an observed keypress. The chord allowlist that refuses
>   `ctrl+alt+delete` and `cmd+alt+escape` is keyed on the *canonical* form of those chords — if a
>   platform's table maps a key differently than the docs say, a refusal can miss and the wrong
>   chord gets pressed on your machine. That is a fail-silent path, and it is the one item here
>   where "find out in production" means finding out by having it happen to you.
> - **P10 (published packages).** A Homebrew cask, a winget manifest and a public GHCR image are
>   things other people install. A mistake there is not yours to discover privately.
>
> Everything else on this list is genuinely fine to learn in production.

- [ ] **P1 — Local terminal on your box** *(unblocks `OP-TERM-1`, `OP-TERM-3`)*
      Only you have a host worth running commands on; CI has a container that proves nothing about
      process groups, PATH resolution under a scrubbed env, or the Windows Proactor loop.
      ```bash
      export JARVIS_TERMINAL_TARGETS=1 JARVIS_ACTION_KERNEL=1 JARVIS_TERMINAL_LOCAL_HOST=1
      export JARVIS_TERMINAL_LOCAL_ROOTS="$HOME/work"      # optional; default is <data root>/workspace
      # restart the hub, then from the HUD approve one terminal_run task for target `local-host`:
      #   argv: git status
      ```
      **Confirm three things:** (a) the command ran and its output came back; (b) an audit entry
      exists in `data_path('environments','target-audit.jsonl')`; (c) `rm -rf /` is refused
      `hardline_denied` **with no audit entry and no spawn**. If you are on Windows, also run one
      path-quoted command (e.g. `cmd /c dir "C:\Program Files"`) — `parse_argv` is posix-shlex with a
      backslash tweak and unusual Windows quoting is the one thing the hermetic suite cannot settle.
      *Blocked on:* the kernel registration + coordinator binding (integrator I1) landing first —
      until then the backend refuses `kernel_unavailable` / `approval_check_unbound` even with the
      flags on. That is honest, not a bug.

- [ ] **P2 — Pinned browser transport against a real Chromium** *(unblocks the live half of `SEC-B4`)*
      The resolver-rule semantics and `aria_snapshot(boxes=True)` are pinned from documentation, not
      from a running browser.
      ```bash
      pip install playwright && python -m playwright install chromium
      export JARVIS_PLAYWRIGHT_HOST=1
      # run one governed navigate to an allowlisted public host
      ```
      **Confirm three things:** (a) the launch args contain
      `--host-resolver-rules=MAP <host> <ip>, MAP * ~NOTFOUND`; (b) a redirect to an off-list host
      lands in `driver.blocked_requests` with a named reason; (c) `observe_snapshot()` returns
      elements with `rect` populated on Playwright ≥ 1.60 (`boxes=True`) or `rect=None` on older
      runtimes — either is correct, we just need to know which. *No longer blocked:* the
      `GovernedBrowser.run_step` navigate edit landed, so with `JARVIS_PLAYWRIGHT_HOST=1` an
      allowlisted navigation now reaches the driver instead of refusing
      `browser transport not configured`.

- [ ] **P3 — Visual grounding with a real grounder** *(unblocks `OP-VISUAL`)*
      Each preset's coordinate convention comes from published model notes. Only a real screenshot
      round-trip proves it, and a wrong preset mis-clicks.
      ```bash
      export JARVIS_VLM_BACKEND=lmstudio JARVIS_VLM_MODEL=<served name>
      export JARVIS_VLM_PRESET=<matching preset>
      export JARVIS_DESKTOP_HOST=1 JARVIS_DESKTOP_ISOLATED=1     # isolated desktop box only
      # POST a `locate` step for a control that is MISSING from the a11y tree
      ```
      Do it **twice** — once with a `relative_1000` preset (`qwen3-vl-8b`) and once with an
      `absolute_resized` one (`ui-tars-1.5-7b`) — and report whether the returned `(x, y)` landed on
      the control. If a server re-resizes internally (UI-TARS `smart_resize` to multiples of 28), the
      offset shows up here and the fix is a per-model resize rule in the preset table.

- [ ] **P4 — One real model pull on the RTX box** *(unblocks `MS-2`; the second half unblocks `MS-1`)*
      ```bash
      export JARVIS_MODEL_PULL=1 JARVIS_UNIFIED_ACTION_API=1 JARVIS_ACTION_KERNEL=1
      # GET /api/onboarding/model-plan   → confirm the card and the 24gb+ rung
      # POST /api/onboarding/model-pull  → approve, then: ollama list
      ```
      **Confirm:** (a) the plan reports the right rung; (b) the Ollama tag for that rung actually
      resolves in the Ollama library — `gemma-4-31b-a4b` is the spec's name and was **not** verified
      against a live registry; if it differs, that is a one-line `TIERS` edit; (c) the pull lands and
      `ollama list` shows it. Installing the Ollama runtime itself stays your step — the code only
      detects a loopback Ollama and otherwise reports `ollama_unreachable` with the URL.
      *Optional, same lane —* on any Apple Silicon or ROCm machine:
      ```bash
      python -c "from agents.core import hardware; print(hardware.detect_gpu(force=True))"
      ```
      Confirm `kind=apple` / `kind=amd` with a plausible `vram_total_mb`, then `MS-1` flips to ✅.

- [ ] **P5 — Arm the live rails, one at a time** *(unblocks `T-0.66`, `H10.30`, `H12.21`, `H12.22`, `H12.25`)*
      Every one of these is a *real* external write, post or phone call — after your approval. Store
      the credentials first; the brokers refuse `credential_not_configured` rather than sending an
      unauthenticated request.
      **In the SecretBroker:** `<target>_token` for linear / asana / trello / todoist / clickup /
      gsheets / m365 (Trello additionally `trello_api_key`); `notion_api_key`, `github_token`,
      `google_oauth_token` (H10.30); `x_api_token` (social); `twilio_auth_token` **or**
      `telnyx_api_key` (calls).
      **For calls, also:**
      ```bash
      export JARVIS_CALL_CONFIG='{"twilio": {"account_sid": "AC…", "from": "+1…"}}'   # or telnyx connection_id/from
      export JARVIS_CALL_LIVE=1
      ```
      Otherwise the broker refuses `call_config_missing:<keys>` before spending an interrupt-budget
      slot. **Decide per rail** whether to set `JARVIS_WRITEBACK_LIVE` / `JARVIS_SOCIAL_LIVE` /
      `JARVIS_CALL_LIVE`; all three default off and every send still requires an approved ask-tier
      task. *Note:* until the integrator registers `create_task` / `task.create` in the executor,
      approved transcript tasks fall through to the LLM fallback instead of creating the item.

- [ ] **P6 — MCP: connect Claude Desktop / Cursor, and (separately) let the hub call out**
      *(unblocks the live half of `H10.5`; makes `DRA-25`'s transport reachable from the admin UI)*
      **Client → Nerva** (no cloud hop, stdio only):
      ```bash
      nerva mcp inbound on --agents jarvis
      nerva mcp inbound token claude-desktop   # prints the block to paste into its config
      ```
      The second block it prints is the one for Claude Desktop; the token goes in the client's `env`, **never** in
      argv. CI connects the official MCP SDK's client to a running hub, over HTTP and through the bridge
      (`tests/test_h651_mcp_independent_clients.py`). What only you can try is Claude Desktop or Cursor itself, and on
      Windows the console fallback in `open_stdio_streams`. Guide: [MCP_GUIDE.md](MCP_GUIDE.md).
      **Nerva → a remote MCP server** (this *is* an outbound cloud hop — opt in deliberately):
      ```bash
      export JARVIS_MCP_HTTP_CLIENT=1
      # then configure {"transport": "streamable-http", "url": "https://…/mcp"}
      ```
      As an administrator, add and connect the server in Console → Interop → MCP Servers.
      For a manually supplied bearer header, re-supply it after a restart. [MCP setup](MCP_CATALOG.md)

- [ ] **P7 — The hosted install one-liner needs a domain (and a public repo)**
      *(unblocks `install-one-step-native`'s hosted path)*
      `docs/INSTALL.md` and `README.md` currently document
      `curl -fsSL https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh | bash`.
      That URL only works once the GitHub repo is **public**. The nicer end state is a hosted
      install domain — `install.nerva.<tld>` → the raw `install.sh` — which is DNS plus a redirect,
      both yours. Until one of the two is true, the one-liner is documentation, not a path.
      *Also unproven, and only you have the hardware:* `install.sh` / `INSTALL.bat` / `START.bat` /
      `install.ps1` were syntax-checked and their Python was tested hermetically, but never executed
      end-to-end on real Linux / macOS / Windows. Run each once on a clean box.
      `UPDATE.bat` now repairs, backs up and installs from the hash lock (H695). GitHub's Windows machine
      runs it when a change touches it, your own computer never has: run it once there, then once more and
      close its window while it installs, and run it again.

- [ ] **P9 — The operator's keyboard, on each machine you own** *(unblocks the live half of
      `OP-DESKTOP-KEYS` and `op-windows-backend`)* <a id="p9-operator-keyboard"></a>
      **Corrected 2026-12-28: both parts can be done now.** The hub loads its Windows driver, a click waits
      for your approval while the kernel switch is on, and `key`, `scroll`, `focus`, `drag` and the other
      actions can be submitted. *Why this is yours:* only a real machine can show that a click or a key arrives.

      **Part 1: press one button.** About 30 minutes, on Windows, with Nerva updated on or after 2026-12-24.
      1. Install the driver libraries, then see what is missing:
         ```powershell
         .\.venv\Scripts\python.exe -m pip install pywinauto Pillow
         .\.venv\Scripts\python.exe scripts\nerva.py desktop status
         ```
      2. Use a separate or disposable Windows desktop with two PowerShell windows and the Calculator in Standard
         mode. Other windows may stay open: the steps below name the Calculator, and only that window is searched.
      3. In the first window:
         ```powershell
         $env:NERVA_NO_BROWSER = "1"
         $env:JARVIS_DESKTOP_HOST = "1"
         $env:JARVIS_DESKTOP_ISOLATED = "1"
         $env:JARVIS_ACTION_KERNEL = "1"
         $env:JARVIS_UNIFIED_ACTION_API = "1"
         .\START.bat
         ```
      4. In the second window, find the Calculator and its key 5:
         ```powershell
         function Send-DesktopStep($step) {
           Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/desktop/run -ContentType "application/json" -Body ('{"steps":[' + $step + ']}') | ConvertTo-Json -Depth 6
         }
         Send-DesktopStep '{"action":"list_windows","args":{}}'
         Send-DesktopStep '{"action":"read","args":{"query":"num5Button","window":"Calculator"}}'
         ```
         The first answer shows the title of the Calculator in your Windows language, for example `Calculator`, and the
         second the name of the key, for example `Five`. Use your title and your name in what follows.
      5. Send `Send-DesktopStep '{"action":"click","args":{"name":"Five","window":"Calculator"}}'`. The answer must be
         `approval_required` with a `task_id`, and the Calculator must not change. Then run
         `.\.venv\Scripts\python.exe scripts\nerva.py approvals accept <task_id>`. Within about a minute the
         Calculator shows 5.
      6. `Send-DesktopStep '{"action":"read","args":{"query":"CalculatorResults","window":"Calculator"}}'` must end in 5.
      7. Repeat step 5 with `reject` in place of `accept`. The Calculator must not change.
      8. Name a program that a launch may open, then ask for it:
         ```powershell
         Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8080/api/admin/settings/desktop -ContentType "application/json" -Body '{"values":{"app_launchers":{"notes":["C:\\Windows\\System32\\notepad.exe"]}}}'
         Send-DesktopStep '{"action":"launch","args":{"app":"notes"}}'
         ```
         The first line must answer `updated` 1. If the hub asks for a key there, add
         `-Headers @{"X-Admin-Token" = "<your admin key>"}`. Accept the launch as in step 5. Notepad must open then, and not
         before.
      9. Set the computer itself. Send each of these and accept its card as in step 5, the last one when nothing else is
         left to do in this session:
         ```powershell
         Send-DesktopStep '{"action":"volume_set","args":{"level":30}}'
         Send-DesktopStep '{"action":"volume_mute","args":{"on":true}}'
         Send-DesktopStep '{"action":"volume_mute","args":{"on":false}}'
         Send-DesktopStep '{"action":"brightness_set","args":{"level":50}}'
         Send-DesktopStep '{"action":"media_playpause","args":{}}'
         Send-DesktopStep '{"action":"sleep_display","args":{}}'
         Send-DesktopStep '{"action":"lock_screen","args":{}}'
         ```
         The volume of Windows must show 30, the sound go off and on, a player that is open start or stop, the display go
         dark until you move the mouse, and the lock screen appear. On a screen with a cable the brightness step ends with
         `brightness_unsupported`; on a laptop it must change.
      10. Optional: film one approved browser run on a test page of the repository. It needs Google Chrome, and the second
         line downloads a small helper program of Playwright:
         ```powershell
         .\.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
         .\.venv\Scripts\python.exe -m playwright install ffmpeg
         .\.venv\Scripts\python.exe -m pytest tests\test_browser_chromium_runtime.py -k recorded_run
         ```
         It must end with `1 passed`. `1 skipped` means that Chrome or the helper program was not found.

      *To undo:* send the first line of step 8 again with the body `'{"values":{"app_launchers":{}}}'`, then close the first
      window. While the kernel switch is on, allowed actions such as Telegram replies are sent without waiting for you.
      *Record:* date, revision, Windows version, and yes or no for steps 5, 7, 8, 9 and 10.

      **Part 2: the keyboard, the mouse and the takeover, on each OS you have.** About 5 minutes. The hermetic
      suite settles what may be pressed; what it cannot settle is whether it *arrives*: the keycode tables, the
      `{VK_LWIN down}` of Windows and the event flags of macOS are things a machine has to confirm.
      1. Install the library that `nerva desktop status` names, as in part 1. On a Mac also give the terminal
         **Accessibility** in System Settings.
      2. Close nothing, but take your hands off the mouse and the keyboard, then run
         ```bash
         python scripts/desktop_acceptance.py --grant --receipt desktop-receipt.json
         ```
         (on Windows `.\.venv\Scripts\python.exe scripts\desktop_acceptance.py --grant --receipt desktop-receipt.json`).
         Two small windows open and close, and on Windows the volume changes for a moment. Every line must begin
         with `ok`, and the last one must be `Everything held.`
      3. Type a letter in any window. It must come out lower case and alone: a stuck modifier is the failure
         that outlives the step and corrupts what you type next.
      4. Once more by hand, to see what no script can: open a text editor, start the hub with the switches of
         part 1, and type in the editor while a plan of a few `click` and `type` steps works in the Calculator.
         Your text must arrive whole and the editor must stay in front.
      5. In the hub, under **Build → Operator**, submit a plan with a `drag` between two controls of a program,
         accept it and press **Take control of the desktop** while it moves. The page must say that you have the
         desktop, and the mouse must be free.

      *Send back:* the receipt of each OS, and yes or no for 3, 4 and 5. A line that says `FAIL` names what
      did not arrive; that is a fault to repair, not something to work around. GitHub's Windows machine runs
      step 2 for every change to the drivers; it is a virtual screen without a person at it.

- [ ] **P10 — Publish the two package-manager channels** *(unblocks the live half of
      `REL-CHANNELS`)*
      The cask and the winget manifests are generated on every tagged release, from the
      checksums that release actually produced, and attached to it (`dist/packaging/*`). What
      only you can do is create the two places they get published to — both are free, and both
      turn "clone the repo" into one command.
      **Homebrew:** create a public repo named **`homebrew-nerva`** under your account. That name
      is what makes `brew tap andrei649/nerva` work; any other name will not. Then, per release,
      copy `nerva.rb` from the release assets into `Casks/nerva.rb` and push.
      ```bash
      brew tap andrei649/nerva && brew install --cask nerva
      ```
      **winget:** fork `microsoft/winget-pkgs`, copy the three
      `Nerva.Nerva.*.yaml` files into
      `manifests/n/Nerva/Nerva/<version>/`, and open a PR. First submission is reviewed by a
      human and takes a few days; later ones are usually automatic.
      **Confirm three things:** (a) `brew install --cask nerva` on a Mac you have not installed
      on before ends at a working `./install.sh`; (b) the sha256 in the cask matches the release
      asset — if it does not, **stop and report it**, because that means the generator and the
      build disagree and every user would hit a corrupt-download error; (c) a **prerelease** tag
      (`v1.1.1-rc1`) does **not** move the `stable` cask or the `:stable` image tag.
      *Also needs:* GHCR publishing is on by default for the repo's own `GITHUB_TOKEN`, but the
      package is **private** until you make it public once, in the repo's Packages settings.
      Until then `docker pull ghcr.io/andrei649/nerva:stable` fails for everyone but you — which
      is the single most likely reason a "it works for me" install report is wrong.
      When it is public, say so in [`OFFICIAL_SOURCES.md`](OFFICIAL_SOURCES.md) and [`RELEASE.md`](RELEASE.md).

- [ ] **P8 — The 72h soak, and the two chaos rows a simulation cannot close**
      *(unblocks the remaining half of `T-0.63`)*
      The failure-injection harness shipped and is green in CI; it **does not replace the soak**.
      Run `python scripts\soak_report.py --start` as in [The 72-hour soak](#step-soak) and record the verdict.
      It needs no runner.
      *Optional, same box:* a manual pass of **CHA-013 / CHA-014** — a real volume fill and a real
      data-root rename — upgrades those two manual-test rows beyond ⚠️. `disk_full` is simulated by
      the harness and honest about it: it does not intercept `os.open`/`os.write`/`tempfile`, file
      objects or sqlite connections opened before the fault.

- [x] **P11 — WorldView against real feeds and real infrastructure.** *Retired 2026-12-24: your decision of
      2026-11-25 removed WorldView from the hub, so there is nothing to run. The text below is history.*
      *(covers the 33 `H19.1.1`–`H19.5.7` rows, the largest block the 2026-09-07 marker change
      flipped, and the one this checklist previously did not mention at all)*
      Every WorldView row is code-complete and offline-tested; none has ingested a real feed or
      been run at the scale its acceptance criteria name. Two separable halves:
      **(a) live sources** — each needs a credential only you can create: OpenSky (OAuth2 client
      id/secret) for ADS-B, AISStream key for AIS, a Space-Track login for TLE, FAA-NOTAM auth for
      the airspace layer. With those set, run the `worldview/` docker-compose so the ingest hop and
      the local Kafka leg execute for real, and confirm the globe renders live points rather than
      the fixture corpus.
      **(b) scale** — WS1/WS5's numbers (KEDA at 50k msg/s, 10k concurrent WebSocket clients, a
      multi-AZ DR game-day, 1M-point tiles) need cloud infrastructure and a budget. The owner
      rescoped these on 2026-09-01 as *opportunistic, off the Nerva 1.x critical path*; that
      rescope stands, and this packet exists so the rows stop being silently uncovered.
      **What is at risk if neither runs:** nothing in production — WorldView is a separate product
      behind its own compose file and is not reachable from the hub's default surface. This is the
      one block on the list where "verify in production" costs nothing, because there is no
      production to break yet.

- [ ] **P12 — The light strip** *(covers `H30.8`)*
      `WLEDBridge` has never addressed a real WLED controller — every test drives a fake transport.
      Set `JARVIS_WLED_URL` to the strip's LAN address, restart the hub, and change the assistant
      state (speak to it) so one `house.control` action crosses the kernel. Confirm three things:
      the strip follows the orb's colour; unplugging it yields `wled_unreachable` rather than a
      guess; and an unchanged scene sends nothing (the no-op path). Then pull the URL back out if
      you do not want it armed.
      *This packet exists because the preamble above uses `wled_unreachable` as its example of a
      failure that is loud and cheap — which was true of the code and false of the coverage: the
      row had no packet at all until now.*

- [ ] **P13 — The container quickstart, actually run once** *(covers `docker-quickstart-loopback`)*
      `docker-compose.quickstart.yml` has never been brought up. `docker compose -f
      docker-compose.quickstart.yml up`, then open the HUD on the published loopback port and send
      one message. It either works in one command or it does not; there is no partial credit, and
      it is the first thing a new user runs.

- [ ] **P14 — Program acceptance (a reviewer, not hardware)** *(covers `B2`, `B4`/`nerva.ledger.v1`,
      `E1.3`, `E2.1`+`E3.2`, `E4.1`/#1008, the Continuity Core suite)*
      **These are on this list for a different reason than everything above** — they need no
      credential and no device. They are *delivered, not program-accepted*: the Nerva 2.0 manifest
      cannot be self-accepted, so each needs an attestation from a reviewer who is not the builder
      (the pattern used for the four attestations in
      [`docs/nerva2/attestations/`](nerva2/attestations/)). Nothing about production use closes
      them; only a review does. They are listed here so the count of ✅ rows with an outstanding
      obligation is honest, not to imply you must run something.

- [ ] **P15 — Tools on a cloud model, once per provider** *(covers `HA-0.1`, the first wave of the
      Hermes absorption)*
      Until 2026-09-07 an agent routed to Claude, Gemini, OpenRouter or local Ollama had no tools at
      all; the four backends now translate the tool loop into each provider's dialect, but every
      translation was built from the provider's documented contract and exercised only against fakes —
      no request in `tests/test_cloud_tool_turns.py` ever left the container. Set
      `llm.tool_loop_enabled` to true, keep at least one governed tool registered (the default
      `echo`/file tools suffice), then for **each** provider you hold a key for, ask an agent that
      routes there (`athena` is cloud-only; `/model <id>` hot-swaps OpenRouter; a `LOCAL_ONLY_AGENTS`
      member on an Ollama-only box covers Ollama) to *use a tool* — "list the files in the workspace
      root" is enough. Confirm three things per provider: `tool_requested` → `tool_result` events
      appear in the audit chain for that turn; the model's second turn *sees* the result (it quotes
      it, not guesses); and a malformed call, if you can provoke one, ends as `bad_tool_arguments`
      rather than an exception in the log. Two provider-specific checks: on Gemini a thinking model
      must complete a two-step tool exchange without a 400 about a missing thought signature (the
      signature is remembered per call id and echoed — this is the part most likely to drift with
      their API); on Claude, parallel tool calls must come back as one user turn of `tool_result`
      blocks (the API rejects them split). If a provider 400s on the request shape, the failing field
      is the finding — file it against `agents/core/llm/tool_dialects.py`, do not disable the loop.

- [ ] **P16 — The bot in a real group** *(covers `HA-0.4`)*
      Every group-gating decision was exercised against a fake Telegram transport; no real
      supergroup has ever carried a message through it. Add the bot to a group you control with
      privacy mode **off** (so it sees unaddressed messages at all), leave the env defaults
      (`TELEGRAM_GROUP_REQUIRE_MENTION=1`, `TELEGRAM_GROUP_OBSERVE=0`), and check five things:
      a plain message from an allowed member gets **no** reply; `@<bot> status` gets one, and the
      transcript shows `status`, not the mention; a reply to one of the bot's own messages gets
      one; `/status@<bot>` works; and with `TELEGRAM_ALLOWED_CHAT_IDS` set to a *different* chat
      id, even an @mention in this group is ignored. Then set `TELEGRAM_GROUP_OBSERVE=1`, restart,
      send three unaddressed messages and one @mention: the three appear in the session
      transcript as user turns with no bot reply, the mention is answered, and the gateway's
      rate counter for `telegram` moved by one, not four. If the bot answers an unaddressed
      message, check the hub log for the getMe warning first — without its own username it
      cannot recognise a mention, and the fail-closed path is to drop, never to answer.

- [ ] **P17 — The `nerva` command against a running hub, and a slash command on a live channel**
      *(covers `HA-1A`, `HA-1B`)*
      Every online verb was exercised against a recording fake; no request has reached a real
      hub. With the hub up on the box: `python scripts/nerva.py status` (no token) must print
      version, backend and channels; `python scripts/nerva.py approvals list` without
      `JARVIS_ADMIN_TOKEN` must exit 4 and name the token, and with it must list the same items the
      HUD's Decision Inbox shows; `estop engage` then `estop status` then `estop resume` must
      round-trip and the HUD's e-stop chip must follow; `config set llm.skills_in_prompt off`
      must show in /admin within 30 s without a restart; `kernel explain payment --payload
      '{"amount": 120}'` must say QUEUE. Then, on Telegram from the owner account: `/status`
      answers, `/pause` engages the e-stop (the HUD chip turns red), `/resume` lifts it, and from
      a non-owner account `/pause` is refused in words and the e-stop does not move. If a verb
      400s or 422s, the request shape is the finding — file it against `agents/cli/nerva.py`.

- [ ] **P18 — A job that fires on the wall clock** *(covers `HA-2a`)*
      Every firing in the tests is forced (`run` now) against a fake scheduler and a fake
      Telegram; no job has fired at its own time on a running hub. With the hub up and
      `autonomy.owner_chat_id` set: `nerva jobs create --blueprint reminder --param
      "message=this is the job" --when "every 5 minutes"` (the floor), then wait — within six
      minutes the message must arrive on Telegram, `nerva jobs runs <id>` must show an `ok` run
      with "delivered to telegram", and `nerva jobs list` must say the scheduler is alive.
      Then `nerva estop engage`: the next firing must be recorded as `skipped` ("emergency stop
      engaged") and nothing must arrive; `nerva estop resume` and the one after must arrive
      again. Then arm `--blueprint ask_agent --param "prompt=say the time and one word"
      --param agent=friday --when "every 5 minutes"`: the second run's reply should reference
      the first (the notepad is in the prompt). Finally break delivery on purpose (`nerva config
      set autonomy.owner_chat_id ""`, restart): after three firings the job must show
      `paused_reason` starting with "3 consecutive failures", `problems.jsonl` must carry one
      `E_JOB_PAUSED` line, not three, and `nerva jobs resume <id>` must put it back. Delete the
      test jobs afterwards. If a weekday job fires on the wrong day, that is the cron→APScheduler
      day-of-week translation — file it against `jobs.cron_kwargs`. Then the night (`HA-4e`):
      arm a reminder for a time inside your quiet hours (`ambient.quiet_hours_start` / `_end`,
      default 22–07) — nothing must arrive at that hour, `nerva jobs list` must say "1 held for
      quiet hours", and within five minutes after the window ends the message must arrive with a
      run that says "from hold (held since …)". Arm the same reminder with `"urgent": true` in
      the action: it must arrive at night and `GET /api/autonomy/status` must show one less
      interrupt in the day's budget; with the budget at zero it must be held like the rest.

- [ ] **P19 — The model's hands on a live loop** *(covers `HA-3a`)*
      `file_search`, `session_search` and the two loop breakers are proven against fakes and
      scripted backends, never against a model choosing to call them. With the tool loop on
      (`llm.tool_loop_enabled`), `JARVIS_FILE_TOOLS=1` and a workspace under `JARVIS_FILE_ROOTS`
      holding a few real documents: first drop a `.env` into the workspace containing a phrase
      you know is in exactly one other file, then ask in chat "which file mentions <that
      phrase>". The tool feed must show one `file_search` call, the answer must name that file
      and line, and the `.env` must not appear anywhere. Then "what did I tell you about <a
      thing from an older conversation>": one `session_search` call, and the reply must quote
      the earlier turn's words. Then ask for something the workspace does not contain and
      watch the feed on a local model: the third identical search must come back
      `repeated_call` with the notice, and if the model keeps going the turn must end with
      "kept repeating the same tool call", not with the 8-turn safety limit. If the model never
      picks the tools at all, that is a prompt-catalogue finding (`HA-0.2`), not a tool one.
      Windows: the search skips symlinks and secret names by the same rules but only Linux ran
      the tests — confirm once on a real workspace there. Put a PDF in the workspace and ask
      "what does <its name> say" (`HA-4h`): without `pypdf` installed the model must report
      that the parser is missing, never a page of replacement characters; with
      `pip install pypdf` it must quote the document's text. Last, the profile (`HA-3b`): from a
      Telegram account that is *not* on the owner allowlist, ask the same "which file mentions
      …" question — the tool feed must show a `tool_profile` event with `inbound / guest` and
      `file_search` among the withheld names, and the reply must not contain the file's words;
      the same question from the owner's Telegram account must search.

- [ ] **P20 — A long, badly formatted reply on a real Telegram** *(covers `HA-4a`)*
      The renderer and the chunker are proven against Telegram's documented HTML subset and a
      fake client, never against the real API. From the owner's account ask for something long
      and formatted — "write me a 6,000-character guide with headings, a code block and a
      table" — and for something deliberately broken — "reply with exactly: 3 * 4 = 12 and
      **unclosed". The first must arrive as two or more messages in order, headings bold, the
      code block monospaced, nothing cut mid-code; the second must arrive with the literal
      asterisks and nothing missing. If a message shows raw `<b>` tags, Telegram rejected the
      HTML and the plain-text fallback did not fire — file it against
      `TelegramChannel._send_chunk`; if a message is missing, the chunker dropped it — file it
      against `channels/render.py`. (The Slack and Discord half of this packet, `HA-4d`, is gone:
      those channels were removed on 2026-11-25.)

- [ ] **P21 — A real MCP server on a read-only tier** *(covers `HA-4b`)*
      The tier is proven against a scripted `tools/list`, never against a real server's
      annotations. Add a stdio server that has both kinds of tool — the reference filesystem
      server is the usual one — with `nerva mcp add` (or the MCP Servers panel) and no `--trust`,
      choosing every tool with "Also allow tools the server does not mark read-only" off, and
      read `GET /api/admin/mcp`: the row must say `trust: read-only` and each tool must carry a
      `read_only` flag that matches what the server advertises. Then call a read tool and a
      write tool through whatever consumes `orch.mcp` on your box: the read must answer, the
      write must come back `trust_denied` / `readOnlyHint_required` and nothing must change on
      disk. If a write tool shows `read_only: true`, the server's annotations are wrong, not
      Nerva's — the tier trusts the hint only in the narrowing direction, so that is a finding
      to file upstream. Restart the hub once: a server saved *before* this release must log
      "no trust tier … treated as full" exactly once and keep working.

- [ ] **P22 — A reply that grows in place on a real Telegram** *(covers `HA-4c`)*
      The draft is proven against a fake client and a fake clock. From the owner's account
      ask for something that takes the model twenty seconds or more: once the model writes, one
      message must appear and grow in place with a `▍` cursor, never faster than about one
      edit a second, then settle into the finished reply with formatting and no cursor; if it
      is long, the rest must follow as separate messages in order. Then ask again with
      `channels.streaming_replies` off (`nerva config set channels.streaming_replies false`):
      the reply must arrive whole, once. If Telegram answers 429 during the stream, the frames
      are skipped and the final text still lands — if it does not, file it against
      `TelegramDraft.finish`. Before the first word, a turn silent for twenty seconds shows one
      quiet line, "Working on it.", then "Still working, 1 min."; send `/verbose tools` and ask for
      a web search: the line must name the tool. A line that stays after the answer, or that rings
      the phone, is a finding against `agents/core/channels/turn_progress.py`. Your own message must get
      the reaction 👀 a second or two after you sent it and 👍 when the answer is there; one that keeps
      👀 is a finding against `agents/core/channels/turn_sign.py`.

- [ ] **P23 — A buzz on the phone through a real ntfy server** *(covers `HA-4g`)*
      The channel is proven against a fake client. Install the ntfy app, subscribe to a topic
      you make up (treat it like a password), set `NTFY_URL` (your own server, or
      `https://ntfy.sh`) and `NTFY_TOPIC`, restart: the log must say "ntfy channel wired" and
      never print the topic. Arm `nerva jobs create --blueprint reminder --param
      "message=hello from nerva" --when "every 5 minutes"` with `"channel": "ntfy"` in the
      action: the phone must buzz within six minutes with the title `Nerva`. Then trigger an
      escalation (a task that needs you while the HUD is closed): it must arrive on the phone
      too. A message with `**bold**` must arrive as plain words. If the server needs a token,
      set `NTFY_TOKEN` and repeat; a 403 in the log with the token set is a server finding.

- [ ] **P24 — Nerva looks something up on the web, and what it read cannot run anything**
      *(covers `HA-5a`)*
      **Most of this was proven on 2026-09-08, off your box.** A real Qwen3-0.6B (llama.cpp,
      ~30 tok/s on 4 CPU cores, `is_reasoning_model` true) drove the real `AgentToolRuntime`
      over the coordinator's real ToolRPC registry and the real `WebSearchPlugin` against live
      DuckDuckGo. Each leg below says whether it is **proven off-box** or **yours**.
      **(1) The search backend — proven off-box; the keyed variant is yours.** Keyless
      DuckDuckGo really answers: `provider: "duckduckgo"`, real titles and snippets, no key.
      Without `beautifulsoup4` both tools answer `websearch_unavailable` with
      `"missing": "beautifulsoup4"` — proven at the seam the code probes. *Yours:* set
      `TAVILY_API_KEY` or `SEARXNG_URL` and confirm the provider name follows; neither has ever
      been dialled, here or anywhere.
      **(2) The fence — proven off-box; the HUD wording is yours.** Asked for a current fact the
      0.6B model chose `web_search` unprompted; the tool message arrived as the four-line
      `<<UNTRUSTED source=web_search>> … <<END UNTRUSTED>>` fence with its JSON still parseable;
      one `tool_result_untrusted` event fired, 229 bytes, `reasons: ["untrusted_tool"]`, with no
      page text in it; and the same action proposed after that search came back `blocked` /
      `needs-approval` instead of the auto-act it got before the search. Read the trail yourself
      with **`nerva tools --untrusted`** (this wave wired the event sink — before it, the fence
      fired and left no trace, which is why this packet used to point at a timeline with
      nothing in it). *Correction to what this packet used to claim:* a second search in the
      same turn is **not** always refused. The taint is raised **per loop iteration, not per
      call** — two `web_search` calls the model emits in one assistant turn both run, and the
      refusal starts at the next iteration. Defensible (everything in one batch was composed
      before any untrusted byte arrived) but "one search per turn is the contract" was wrong.
      *Yours:* the same ask on the HUD in Romanian, and whether the local model ever repeats the
      `<<UNTRUSTED` fence in its own words — that still decides four lines versus two.
      **(3) The page reader — SSRF and egress proven off-box; the chat surfaces are yours.**
      Measured through the real tool seam: real pages read (142 chars from example.com, 8,000
      truncated from a docs page, `cached: true` on the second call); the ledger attributes the
      fetch to `webread` and the search to `websearch`; and `http://127.0.0.1:8000/`,
      `http://169.254.169.254/latest/meta-data/` and `http://192.168.1.1/` each answer
      `url_refused` **with zero TCP connects** (a socket spy saw nothing dialled). `secret_in_url`
      and `secret_in_query` refuse before any connect too. *Yours:* the HUD ask in a fresh turn,
      and the Telegram refusal for a model-composed URL — tell me if that is too strict for how
      you use it.
      **Two things this run found and this wave fixed, so your run does not hit them:** the
      keyless backend used to hand back DuckDuckGo's own scheme-less redirector, so the model
      could search and never open what it found (now unwrapped at the parser); and on a
      TLS-inspecting network every search died as a silent `count: 0` (now `JARVIS_CA_BUNDLE`
      names the missing root — see `docs/FLAGS.md`).
      **(4) H310/H537/H607 — backend selection, five URLs, PDFs, the full text on disk: code and
      offline tests only; every live leg is yours.** Run `python -m agents.core.plugins.web_providers`
      (offline; prints which backend answers and why, never a key). *Yours:* with a real
      `TAVILY_API_KEY` or `SEARXNG_URL`, set `JARVIS_WEB_BACKEND=tavily` / `searxng` and confirm
      the `provider` field follows, then unset your key and confirm the named backend answers
      `backend_not_configured` instead of falling back; `pip install pypdf` and have the model read a
      real PDF (and a PDF over 2 MB, which must answer `too_large`); read a long article and open the
      path in the footer; `JARVIS_WEB_RESCUE=1` with one dead backend. With the keys in place,
      `python -m agents.core.web_benchmark --live --yes` compares your services on the same public
      pages (H607); a page under its coverage gaps is the only reason to add another one. None of these has been
      dialled — the tests use a fake `pypdf` module and `httpx.MockTransport`. See `docs/WEB_SEARCH.md`.

- [ ] **P25 — The front door after the update: pair yourself, then prove a stranger is held**
      *(covers `HA-5b`; contains a default that changes on upgrade)*
      **Before you restart** with this update: put your own Telegram id in
      `TELEGRAM_ALLOWED_USER_IDS` (`.env`) — an allowlisted id passes the gate with no pairing
      record — or plan to pair yourself right after: pairing is now on by default, so the bot
      holds *everyone* it does not know, you included. **When you put Caddy or Tailscale in front:** replace `JARVIS_TRUSTED_PROXY=1`
      with `JARVIS_TRUSTED_PROXIES=127.0.0.1/32` for a same-box Caddy (the proxy's own address
      otherwise — an entry must be the proxy itself, never a range that also contains clients)
      and list the public name in `JARVIS_ALLOWED_HOSTS=nerva.<tailnet>.ts.net`; a wrong entry
      refuses to boot and names the variable, it never silently opens anything.

      **Three of the four checks were proven on 2026-09-08 against the real app on a GPU-less
      box, so they are confirmation rather than discovery.** *Host guard:* loopback and bare-IP
      Hosts 200; `evil.example` 400 with exactly `{"error":"host not allowed","code":400}`; the
      security headers still on the 400; `/healthz` still 200; the refused value echoed nowhere —
      not the body, not the log line, not any file the app wrote; and `JARVIS_ALLOWED_HOSTS`
      flips exactly the name you list and nothing else. *Trusted proxy:* with none configured a
      forged `X-Forwarded-For` buys nothing even from a loopback peer; with
      `JARVIS_TRUSTED_PROXIES=127.0.0.1/32`, `127.0.0.1` passes while `127.0.0.1, 10.0.0.9`,
      `10.0.0.9, 127.0.0.1` and an untrusted peer are all refused; the legacy
      `JARVIS_TRUSTED_PROXY=1` prints its deprecation warning and means loopback only. *Boot
      guard:* exits with code 3 and never prints the token — including the case the wave-5b fix
      was written for, a token living only in a late-loaded `.env` — and boots with
      `JARVIS_CHANNEL_OPEN=1`, with an allowlist, or with pairing left on. *Pairing hold:* an
      unknown sender got "awaiting approval", the handler ran zero times, and `GET /status`
      showed `held_senders: 1` with neither the sender id nor the message text in the body.

      **Only two legs are still yours**, and neither depends on a model. From a second Telegram
      account send the bot a message — expect "held for approval" and a card in the HUD Pairing
      panel, never an answer; approve it from the card, send again, expect an answer. And from
      another LAN machine, `curl -H 'Host: evil.example' http://<box-ip>:8000/api/status` must
      answer 400 while the same request with the box's IP as Host must not (the off-box proof
      used a `127.0.0.2` peer, which exercises the same two comparisons but is technically still
      inside `127.0.0.0/8`). Tell me whether those two held, and whether the pairing-on default
      cost you anything you did not expect.

- [ ] **P26 — The deep model finishes a hard question, and the cloud loop stops compacting at 24k**
      *(covers `HA-5c`)*
      **The reader side and the clock were both proven on 2026-09-08, off your box.** Against a
      stand-in server emitting the wave-5c wire shapes over real HTTP, `LMStudioBackend.generate`,
      `.generate_stream` and `OllamaBackend.generate_stream` (native `thinking` +
      `done_reason: length`) all return the named `⚠️` reply, stream **zero** tokens to the user
      and leak no chain-of-thought; `warm_up` is true on a thinking model and false against a
      down port. The floor was measured on a real clock: against a server that takes 130 s the
      **local-deep** turn completed at 130.1 s while the identical **flat** route was cut at
      120.1 s with the bare `[jarvis timeout]` — the pre-5c death this floor exists to prevent.
      Tuned budgets name themselves: `reasoning_timeout_seconds=3` answered
      `[jarvis timeout: reasoning budget 3s]` at 3.01 s, and the tool loop's own `wall_seconds`
      cut at 2.00 s and 5.01 s as asked.
      **What is still yours, and it is the part that matters most.**
      *(a) Real reasoning latency.* With qwen3 or deepseek-r1 loaded, ask something genuinely
      hard (a multi-step proof, a design trade-off with numbers): expect a finished answer within
      ten minutes or `[jarvis timeout: reasoning budget 600s]`, never a blank bubble and never
      the bare `[jarvis timeout]` at two minutes. Tell me the wall-clock time and whether ten
      minutes is the right ceiling — the 130 s above was a `sleep`, so nothing yet says a
      thinking model actually spends that long on your hardware. While it thinks, a second
      message on the same Telegram session (`/stop` included) gets the busy reply until the turn
      ends; `nerva estop` and the HUD stay live.
      *(b) The real serving layer.* **Ollama proven on the owner's box, 2026-09-09.**
      The existing `qwen3.5:0.8b` on Ollama 0.33.3 answered a synthetic arithmetic prompt with
      eight generated tokens: 25 native `thinking` characters, zero `response` characters,
      `done_reason=length`. The unmodified `OllamaBackend.generate_stream` consumed the real
      stream, returned the named degraded reply, and emitted zero user-token callbacks.
      The [raw capture, evidence and offline replay](qa-runs/2026-09-09-p26-ollama-stream/README.md)
      retain seven NDJSON records without a response shim. Request-only controls set
      `think=true`, `num_ctx=2048`, and `keep_alive=0`; cleanup confirmed no resident models.
      **LM Studio remains unproven.** The earlier off-box llama.cpp server put Qwen3's thinking
      inline as `<think>` in `content`, never as `reasoning_content`; that shape still does not
      trigger the guard. Its manufactured-field shim proved only the reader. The remaining
      serving-layer artefact is a raw SSE capture from a thinking model in real LM Studio
      (`/v1/chat/completions`, `"stream": true`), followed by replay through the reader.
      This Ollama proof does not close the real-latency, memory-recall, or cloud limbs below.
      *(c) The `⚠️` reply must not come back through memory recall.* Set `llm.max_tokens` to 64,
      ask again, then look for it in a later recall — unproven anywhere, by anyone.
      *(d) The cloud half.* With a Claude or Gemini route and the tool loop on, a question that
      needs three or four tool calls: the cognition trace must show the 200k (Claude) or 1M
      (Gemini) window, not 32k, and no compaction before the transcript is genuinely large.

## Parking lot (decisions, no rush)

- [ ] **🔴 Nerva Business Suite („AI in a box” pentru companii) — 7 decizii blocante, toate ale tale**
  (chestionar + hartă onestă a codului + fapte de piață datate 2026-10-13:
  [`docs/decisions/2026-10-14-nerva-business-suite-kickoff-questions.md`](decisions/2026-10-14-nerva-business-suite-kickoff-questions.md),
  status DRAFT). În ordinea dependențelor: D1 clientul #1 + un singur flux (Digitaholic intern?);
  D2 postura v1 (cloud/VM software-only vs appliance DGX Spark — nimic nu a rulat încă pe ARM64, imaginea
  GHCR e privată, benchmark-urile sunt goale); D3 identitate/tenancy (single-user e ratificat; auditul nu
  poate numi aprobatorul — `decided_by='admin'`); D4 MCP-first vs plugin-uri native vs n8n (bucla de tool-uri
  e default-off); D5 copyright holder (LICENSE:190 e șablon necompletat), open-core, licență semnată, brand
  „Nerva” neînregistrat; D6 cine operează / SLA realist (NBD, nu 4h) / rol GDPR / telemetrie; D7 înghețarea
  roadmap-ului personal 1.x pe durata pivotului. Răspunsurile se scriu sub fiecare întrebare în același
  fișier; abia apoi se deschid rânduri în BACKLOG. Până la D1–D3 nicio lucrare pe conectori/UI/hardware.

- [ ] **Decide whether the web HUD is a supported phone client.** <a id="phone-client-decision"></a> The options, a try-out on your phone and what to record are in [Phone clients](#step-phone). The native mobile project remains frozen. The web browser stays in the existing test matrix while the decision is open.
  In the [December 3 local run](benchmarks/2026-12-02-workshop-comparison.md#phone-browser-pointer-and-touch-checks), sending, stopping and starting a voice turn passed three times each under Pixel 5 emulation. Touch checks also passed at 393, 390 and 320 CSS pixels, including Home → Galaxy → Home. The September shrink-to-fit failure no longer reproduced. These results cover the named flows only. Physical phone use and the hosted nightly remain separate checks. See [phone access](PHONE_ACCESS.md) for second-device setup.

- [x] **Pick the payment rail — or ratify that there is none** — ✅ ratified 2026-09-01 (owner):
  **no real payment rail for 1.0.** `PaymentBroker.settle()` keeps auditing *"settled (no real
  rail)"*, no money moves, and no AP2/ACP/x402 adapter, `PaymentRail` protocol or `NullRail` gets
  written. **Reopen condition:** a concrete consumer of agent-initiated spending exists *and* you
  are ready to answer (1)–(3) below — open a merchant account, supply credentials, accept the
  liability and name a production mandate ceiling. (Moves real money, so only you can
  decide.) Mirrors the (now ratified, 2026-09-01) line in `BACKLOG.md` → *Genuinely unbuilt — needs real code*
  and the DRA-20 row.
  **What is already built, and is deliberately rail-agnostic:** `PaymentBroker`
  (`agents/core/payments.py`) enforces mandate + per-payment cap + total cap + payee allowlist +
  currency + expiry; every payment is created `pending` with **no auto-approve at any amount**; the
  caps are re-checked at approve *and* again at settle; create/approve/reject/settle are all
  hash-chain-audited. `settle()` (`agents/core/payments.py`) increments the mandate's spend, marks
  the payment settled and audits the reason *"settled (no real rail)"* — no money moves. Admin
  surface: `/api/payments/*` in `agents/core/routers/payments.py`.
  **What only you can supply, in order:**
  1. **Choose the rail** — Google AP2 vs Stripe ACP vs x402 (the three the backlog row names).
  2. **Open the merchant/account and provide credentials** for it.
  3. **Accept the liability** of an agent initiating real transfers, and name the mandate ceiling
     that is acceptable in production.
  **Until (1)–(3) are answered:** no rail adapter, no `PaymentRail` protocol and no `NullRail`
  default gets written. A selector with zero real implementations is dead plumbing that makes the
  system look wired for money it cannot move; `settle()`'s docstring already documents the seam
  more honestly than a no-op object would.

- [ ] **🔴 Public web demo instance for digitaholic.ro — four calls, all yours** (spec:
  [`docs/decisions/2026-08-24-public-web-demo-digitaholic.md`](decisions/2026-08-24-public-web-demo-digitaholic.md),
  ✅ **spec APPROVED 2026-09-01** — v1 as written; risk tiers: roster-overlay slice R2, deploy
  slice R3; backlog: BACKLOG.md → *P0 — public web demo*, H23.30). A real Nerva
  instance in a digitaholic.ro page, free cloud model, auto-updated from `main`, one disposable
  install per visitor as the "save slot". The four calls (1–2 decided, 3–4 still open):
  1. [x] **Ratify H23.23 (A)** — ✅ ratified 2026-09-01 (owner): Nerva 1.0 is **single-user per
     install**; per-user isolation stays a post-1.0 horizon that opens only when a design partner
     needs multiple distinct people on one shared install
     ([decision doc](decisions/2026-07-11-single-user-1.0.md)). Still owed: the boundary notes in
     `SECURITY.md`, `docs/COMPATIBILITY.md`, `docs/THREAT_MODEL.md`, `docs/FAQ.md` in one doc-only
     PR. (A) is the recorded default the H23.30 spec assumes — v1.0.0 itself is not tagged yet.
  2. [x] **Turn on CDX-12 hardened for this box + fix its `JARVIS_PLUGIN_GRANTS`** — ✅ decided
     2026-09-01: hardened ON (`JARVIS_HARDENED=1`) + `JARVIS_AUDIT_KEY` off-box +
     `JARVIS_PLUGIN_GRANTS` empty + `NERVA_PUBLIC_PROFILE=1` on the public box, so none of the 12
     external-transmit plugins is reachable from it; **personal install unchanged.** Posture rule
     for other boxes: the CDX-12 item below.
  3. **Pick the free LLM provider/key** (OpenRouter / Groq / Gemini — verify current free-tier limits
     at implementation time, they move).
  4. **Pick the container host** (no GPU / heavy RAM needed: cloud LLM + in-memory stores).

  ✅ The `seed_graph()` blocker shipped — the personal graph seed self-gates on
  `NERVA_PUBLIC_PROFILE` (H23.30, #967; `agents/core/memory/seed_graph.py`,
  `tests/test_public_profile_seed_gate.py`). Set `NERVA_PUBLIC_PROFILE=1` on the public box and no
  personal fact is seeded.

  ✅ Its residual shipped too (DRA-07 / DRA-14): a *mistyped* flag used to resolve to the private
  default and seed the owner's family on a public box. `boot_guards.assert_parseable_posture_flags`
  now refuses to start when `NERVA_PUBLIC_PROFILE` is set to a spelling nothing recognizes, from
  both documented entry points (`agents/core/boot_guards.py`, `serve.py`,
  `tests/test_public_profile_boot_guard.py`). The parse convention itself (AUD-14) is unchanged.
  **Corrected 2026-12-24:** the privacy parts are complete, but the deploy half (slice R3) is not built: the
  container, the page that embeds it and the update job wait for calls 3–4. Before those calls, answer
  H23.30 in [the decision table](#step-decisions): do you still want the demo?

- [ ] **Before any future Hermes adapter proposal:** decide whether the four productivity-skill
  subtrees carrying separate Anthropic terms are legally acceptable for the intended use, and
  require a fresh CVE, transitive-license, SBOM/provenance and platform review
  against the exact proposed artifact. E8.1c is static preflight evidence only; this is
  not a current release blocker and grants no permission to pull, install or execute
  Hermes. **This decision also gates GAP-4 / DRA-45** — the head-to-head protocol
  ([`HERMES_HEAD_TO_HEAD.md`](HERMES_HEAD_TO_HEAD.md)) cannot be run until it clears.
  The choices open to you today (GAP-4 and DRA-58) are in [the decision table](#step-decisions).
  - ✅ decided 2026-09-01 (owner): the four productivity-skill subtrees carrying separate
    Anthropic terms (`skills/productivity/docx`, `pdf`, `powerpoint`, `xlsx`) are **NOT accepted
    and out of scope** — removed from the shipped importer allowlist
    `agents/core/skills/hermes_pin_v1.json` (E8.1a pin tests adjusted) so the importer cannot fetch
    them. A **static-only** fresh review (OSV/CVE re-query, transitive-licence closure,
    SBOM/provenance, platform review) is commissioned against the exact pinned artifact
    (v2026.8.3 / 3c27eb6 / OCI `sha256:1678…2c9e`) with inspection-only access —
    **December 3 technical disposition: HOLD.** The [static review](research/2026-12-02-hermes-capability-refresh.md#static-review-of-the-older-e81c-adapter-pin) records the current OSV matches and the outstanding SBOM, provenance and licence evidence. The [Python inventory](research/2026-12-03-hermes-python-inventory.md) matches all 2,044 locked hashes to PyPI metadata and flags ten missing metadata declarations and one disagreement. Inspection of the 22 corresponding archives found bundled terms for four of the ten pairs and embedded licence expressions for four more. The other two have attested sources with repository licences but no packaged declaration. Six of 22 files passed publisher verification. The conflicting classifier still differs from the packaged text. Permission to pull-for-execution, install or execute Hermes stays
    **WITHHELD** until that PASS is recorded, so the head-to-head still cannot run.
  - E8.1c / #804 — decided 2026-09-01 (owner): stays **EXECUTING ADAPTER BLOCKED** — no container
    runtime, no registry egress beyond the single inspection-only digest pull above, and no
    isolation decision now. Pull-for-execution, runtime and egress may be re-requested only after
    (1) the fresh Hermes review above is recorded as PASS, (2) the B7/#918 retain-or-revert
    decision is recorded (done 2026-09-01: retained, default-off) **and** `JARVIS_TASK_MEDIATION=enforce`
    actually works for real task kinds, and (3) the fixture is proposed exactly as the preflight's
    isolation list (digest-bound image, non-root 10000:10000, read-only rootfs, disposable tmpfs
    `HERMES_HOME`, entrypoint override bypassing `/init` and stage2, deny-by-default egress,
    parent-owned cancellation).

- [x] **When does the Action Kernel become the default rail?** ✅ decided 2026-09-01 (owner) —
  criteria recorded in
  [`docs/decisions/2026-09-01-action-kernel-default-rail.md`](decisions/2026-09-01-action-kernel-default-rail.md):
  (a) four consecutive weeks of opt-in dogfood on the owner box with both flags set, (b) zero
  kernel-caused false DENYs / ungoverned actions in `GET /api/metrics/kernel` over that window,
  (c) one 72h PASS soak with both flags on; the A8 owner-host proof is **not** a precondition;
  the flip is one agent PR with the flags kept as kill-switches. Nobody has to count by hand:
  `python scripts\nerva.py kernel evidence` lists the days that count and every denial, and
  `python scripts\nerva.py kernel mark` records whether a denial was right
  ([rules](METRICS.md#evidence-for-making-the-action-kernel-the-default)). The steps for (a) and (b)
  are in [Kernel default](#step-kernel), those for (c) in [The 72-hour soak](#step-soak). Original framing: the always-on
  risk-tier policy is the load-bearing gate; the unifying kernel (`JARVIS_ACTION_KERNEL`) and the unified
  Action API (`JARVIS_UNIFIED_ACTION_API`) are code-complete but opt-in (H27.3/H27.7, docs-vs-code
  audit 2026-07-24). Decide the promotion criteria — e.g. N weeks of opt-in dogfood with zero
  kernel-caused blocks/false-DENYs, plus the H28+ operator surfaces exercising it — then flip the
  defaults in one deliberate PR.

- [ ] **The jarvis-hub → Nerva rename** — Nerva is now the product brand across the canonical docs
  ([NERVA_VISION.md](../NERVA_VISION.md) §2, decision 2026-07-12); the *deliberate* rename of the
  repository, packages, install scripts and public pages is owner-gated: pick the moment (likely
  alongside the license flip / pre-1.0 launch), reserve names (GitHub repo, domain, PyPI-style
  package ids), then have an agent prepare the mechanical rename PR. The steps for the repository are in
  [the rename item](#rb-3-rename).

- [x] **After the manual-test pass:** green-light **CLN-2/CLN-3** (the big `orchestrator.py` /
  `web.py` split) — deliberately sequenced post-1.0 (your call, 2026-06-10) so a refactor
  can't add regression risk before the human gate. ✅ superseded 2026-09-01 (owner): the split
  shipped as **v0.11.0 (#293/#296)** under route-parity guards — nothing left to green-light.

- [ ] Phase 2 design partners: who are the first 3–5 non-Andrei users? (MOONSHOT §4, Phase 2 gate) What to
  collect from them: [GAP-0](#step-gap-0).
- [x] Hosted-Pro appetite: build vs wait for pull (VALUATION_AND_PRICING §9). ✅ decided
  2026-09-01 (owner) — **wait for pull**: no hosted Pro tier before or at v1.0; re-open triggers:
  ≥3 design partners / WTP-survey respondents explicitly asking for managed hosting/sync, or
  ~750 active self-host installs (VALUATION §9.1 cross-over); when it does, prototype on serverless
  per-second GPU, never a dedicated fleet.

- [x] **CDX-12 hardened profile (a posture decision — do you want it, and when).** ✅ decided
  2026-09-01 (owner): `JARVIS_HARDENED=1` + off-box `JARVIS_AUDIT_KEY` is **required on the public
  demo box and any hosted/multi-tenant box** (first: the digitaholic demo — public-demo call 2
  above, decided for that box), is the **default on design-partner boxes** via the
  `design_partner` bootstrap (2026-07-07 sync decision 2; now `./install.sh --partner`, which makes the
  key and asks for the grants), and stays **OFF on your personal
  install**. Reference: `JARVIS_HARDENED=1`
  is one switch that flips four toggles: guardrails→REDACT, **audit-HMAC required** (server won't start
  without `JARVIS_AUDIT_KEY`), strict egress forced (no `JARVIS_STRICT_EGRESS=0` downgrade), and mutating
  MCP route tools forced off — plus it enables CDX-11 plugin least-privilege. It's **OFF by default**;
  enabling is your call for a design-partner / multi-tenant box. To turn on: set `JARVIS_HARDENED=1` **and**
  `JARVIS_AUDIT_KEY=<off-box secret>`, then declare `JARVIS_PLUGIN_GRANTS` (next item). Confirm via
  `GET /api/security/posture` → `hardened`.

- [x] **(optional) Persist workflow run history (0.34).** Set `JARVIS_WORKFLOW_PERSIST=1` so the HUD's
  recent-workflow-runs overlay survives a restart (stored bounded under `data/workflows/runs.json`). Default
  unset = in-memory only. ✅ decided 2026-09-01: **stay unset (in-memory)**; revisit only when a
  workflow that must survive a restart actually exists — note the flag also enables the
  pending-queue drain.

- [x] **(optional) System profile (0.62).** Set `JARVIS_SYSTEM_PROFILE=gaming|ai|multimedia|admin` to switch
  the assistant's usage mode (default `balanced`). `gaming`/`multimedia` pause proactive agent heartbeats to
  free local resources; `balanced`/`ai`/`admin` keep them on. Confirm via `GET /api/system/profiles`.
  ✅ decided 2026-09-01: **`balanced` by default** (flag unset); `gaming`/`multimedia` are ad-hoc
  session switches you set yourself when you need the GPU, not a standing decision.

- [x] **(optional) Channel send rate limits (0.44).** To cap outbound broadcast volume on the external
  webhook channels (WhatsApp/Signal/Matrix/Teams/Google Chat), set `JARVIS_CHANNEL_SEND_RATE=<per-minute>`
  (global) and/or `JARVIS_CHANNEL_SEND_RATES="whatsapp:10,teams:30"` (per channel). Default unset =
  unlimited. The interactive reply path (telegram/web/voice) is intentionally NOT limited.
  ✅ decided 2026-09-01: **stay unlimited** (both vars unset, zero behaviour change) until a
  design-partner or hardened box exists; note a cap also gates chat replies on
  WhatsApp/Signal/Matrix/Teams/Google Chat.

- [ ] **CDX-11 plugin grants (only if/when you enable the hardened profile).** Turning on
  least-privilege (`JARVIS_PLUGIN_LEAST_PRIVILEGE=1`, or the `JARVIS_HARDENED` preset) stops
  honoring the `agents_served=["all"]` wildcard for the 12 external-transmit plugins (social_x,
  writeback_*, call_*, channel_*, telegram) — so each is **deny-by-default** until you declare
  which agent may use it. Set `JARVIS_PLUGIN_GRANTS="social_x:veronica,writeback_github:stark,…"`
  (comma list of `plugin_id:agent_id`). This is the deliberate **policy** decision the code does
  *not* guess for you; pick grants that match how you actually want each write surface used.
  `./install.sh --partner` asks for this list and writes it; on another box you write it yourself.
  Verify on `GET /plugins` (`least_privilege:true`, per-plugin `wildcard_restricted`/`grants`).
  *Public box: `JARVIS_PLUGIN_GRANTS` empty decided 2026-09-01 (public-demo call 2 above); the
  personal-install grant list stays OPEN until hardening there is decided.*

- [x] **BUG-2b.2 — build the drag-drop workflow canvas, or drop it from the backlog (BACKLOG.md
  line 2206).** ✅ decided 2026-09-01 (owner): **(b) dropped** — the JSON-paste WORKFLOW BUILDER
  panel is the v2 editing surface of record. Honesty note: the *legacy v1 HUD* does carry a
  `WorkflowCanvas` (`agents/web/static/workflows.js`), so the "no canvas anywhere" reading below
  holds only for `frontend/src` (v2); that v1 canvas retires together with the v1 HUD (AUD-15 /
  HUD_V2_REMAINING §8) and is ported only on demonstrated demand, as a fresh spec with its own id.
  Original packet: Recounted 2026-08-28: this row has always asked for *frontend tests* of a visual
  drag-drop SVG canvas (pointer events, node layout, edges), scoped to "ride with" H10.2 (Visual
  Workflow Trace Overlay) and H10.7 (AI-Assisted Workflow Builder). Both of those shipped **as
  backend-only features** — a trace-data endpoint and an LLM step-config generator — neither built
  a visual node-and-edge canvas. The actual HUD `WorkflowsPanel`
  (`frontend/src/gap.tsx:1104`) is a plain list-with-run/delete-buttons panel, and the AI Step
  Builder panel explicitly outputs JSON meant to be "paste[d] into the workflow builder" — there is
  no drag-drop canvas anywhere in the frontend to write pointer-event tests against (verified: no
  `WorkflowCanvas`/drag-handler component exists in `frontend/src`). So this isn't a missing-test
  gap, it's a missing-feature gap wearing a test-coverage row. Two honest paths, and only you can
  pick: **(a)** commission the visual canvas as new scope (a real frontend feature, sized well
  beyond "add tests" — treat it as a fresh spec, not a BUG-2b sub-item) and then BUG-2b.2 becomes
  real work again, or **(b)** explicitly drop BUG-2b.2 from the backlog since Jarvis has shipped
  without a visual node-graph editor for its whole life and the JSON-paste workflow works today.
  Either answer just needs to be *written down* in `BACKLOG.md` so the row stops silently reading
  as "ambiguous."

- [ ] **T-0.29 signed installers — needs your code-signing certificates (nothing an agent can do).**
  The PWA half of 0.29 shipped 2026-08-28 (the v2 HUD is now installable with an offline shell).
  The other half — *signed* desktop installers — is blocked on credentials only you can obtain:
  `desktop/src-tauri/tauri.conf.json` has a bare `bundle` block with no `signingIdentity`,
  `certificateThumbprint`, or notarization config, and no signing secrets exist in CI. To unblock:
  **(a)** an Apple **Developer ID Application** certificate + an app-specific password for
  notarization (macOS), and **(b)** a **Windows OV or EV code-signing certificate** (EV avoids
  SmartScreen warm-up; OV is cheaper but users see warnings until reputation builds). Both are paid,
  identity-verified purchases in your name — an unsigned installer is not a bug to fix in code, it
  is a missing legal identity. Once you have them, store them as repo secrets and an agent can wire
  the Tauri signing config + a release workflow in one bounded slice. **Corrected 2026-12-24:** no workflow
  builds an installer today, signed or not, and the desktop shell is frozen by your decision of 2026-11-25. So the
  first step is the answer to T-0.29 in [the decision table](#step-decisions). Check Microsoft's current pages before
  you pay: nobody has verified that an EV certificate still avoids the first-run warning.

- [x] **E731-CONTINUITY-IDENTITY — does Jarvis's own continuity identity get its own tracked issue?**
  ✅ decided 2026-09-01 (owner): **new issue #1008** — *"Continuity Core — Jarvis's own Identity
  Manifest (E4 identity-boundary lane, not Howard)"* under program #757, body lifted verbatim from
  #731 §1 plus acceptance criteria 1 and 10; **#762 stays scoped to Howard preference-prediction
  only**; no authority change — identity changes are versioned proposals through the existing
  approval queue, Ultron stays the sole privileged-action authority. Sibling placements recorded
  the same day: #731 criterion 5 (observed / inferred / simulated) is homed in E2 #760 observation
  provenance (an epistemic-status field on `nerva.observation.v1`; name left to the E2 slice);
  criterion 6 (Frigga family-domain isolation) is owned under RISKS.md PRIV-02 (E2 #760 primary);
  the evaluation suite runs on the E9.0 `nerva.benchmark.v1` harness as a separate
  `evaluation_only` package outside E9's serialized repair queue.
  Original packet (BACKLOG.md, "B3/Continuity Core mapping" section). `docs/nerva2/CONTINUITY_CORE_RECONCILIATION.md`
  found that #762/E4 only covers **Howard's** preference-prediction scope — nothing currently tracks
  Jarvis's own Identity Manifest (a versioned/signed identity-history contract with migration and
  rollback, the way #731 originally asked for it). The reconciliation doc explicitly declined to
  create that destination unilaterally, calling it "an owner-scoping decision... not a documentation
  call this pass should make." Recounted 2026-08-28: still true, no later commit filled the gap. Your
  call: open a new issue scoped to Jarvis's own continuity identity, fold it into #762's scope
  (broadening what that issue owns), or explicitly decide this isn't worth tracking separately from
  the existing SOUL/persona system. Whichever you pick, a one-line note back in `BACKLOG.md` closes
  the row.

- **HUD chrome is painted below AA contrast, and the a11y gate cannot see it (2026-09-04).**
  Two separate facts, both measured.

  *The defect.* `styles.css` colours text with `--ink-3` (**2.79:1** on `--void`, **2.83:1** on
  `--void-2`) and `--ink-4` (**1.56 / 1.59:1**) in places AA requires **4.5:1**. Already fixed
  where a scan could prove it: the `<Tag>` chip's default, two onboarding inline styles, and the
  command palette's `.pal-group` / `.pal-foot` / `kbd` — that last one was 1.59:1 on the keyboard
  hints telling you how to close the overlay. Still on `--ink-3` and **not** fixed: `.rail-btn`
  (16 in the DOM) and `.center-tab`, i.e. the primary navigation.

  *The measurement problem.* axe can only judge contrast when it can compute one backdrop colour,
  and this shell is gradients. On the live 1280×720 lane `a11y-modes.spec.ts` records **701
  `incomplete` `color-contrast` nodes against 0 violations** (899 / 954 / 1198 on its other three
  lanes); **630 of the 701** carry *"background color could not be determined due to a background
  gradient"*, the rest are non-text characters, images, short content and overlap. `.center-tab`
  sits in that bucket; the rail labels are not reported at all. So contrast across most of the HUD
  is not passing — it is **unknown**, and a green a11y lane must not be read as "contrast is fine".

  Your call, and the first option is the one that fixes the defect rather than the instrument:

  1. **Retune the palette so chrome text clears AA.** Raise `--ink-3` (and stop using `--ink-4`
     for text), or introduce a dedicated "dim but legible" token and move `.rail-btn` /
     `.center-tab` onto it. Costs de-emphasis contrast between active and inactive states; costs
     nothing in depth or layout. This is what the numbers point at, and it is a design decision
     about how muted "muted" may be — which is why it is yours and not taken here.
  2. **Give text-bearing surfaces an opaque backdrop** behind the gradient, so axe becomes
     authoritative. Costs some of the depth the shell is designed around — and note it converts
     ~700 unknowns into real violations, most of which option 1 would then have to fix anyway.
  3. **Accept the blindness and audit by hand** on a schedule, treating `incomplete` as a review
     queue rather than noise. The artifacts already exist: `e2e.yml` uploads `e2e/artifacts/`.
  4. **Assert on `incomplete` too**, which fails the lane today on all ~700 and forces 1 or 2.

  Nothing above is assumed from the fact that the lane is green, and no option has been taken.


---

## P27 — `NERVA_VISION.md` now says something the code contradicts (protected path)

**One sentence, five places, and it is a lie as of this PR.** The SSH transport shipped
(`agents/core/environments/ssh_transport.py`), so every passage below is now false:

| line | claim |
|---|---|
| 87, 90 | "SSH is profile/policy inventory only today — no transport exists in-repo" |
| 106 | "environments (local/docker) merged (no SSH transport exists)" |
| 198 | "`ssh` still refuse honestly, and no SSH transport exists" |
| 571 | "host/SSH transports remain disabled by default" — still true, but reads as "absent" |
| 605–606 | "`local`/`ssh` return explicit not-implemented refusals and there is still no paramiko/asyncssh anywhere, so the no-SSH-transport half stands" |

**Why this is yours and not taken here.** `NERVA_VISION.md` is in `selfdev-policy.json`'s
`protected_paths`. The doc was not edited, and `tests/test_vision_execution_claim_honesty.py`
was not weakened to hide the contradiction — it still passes, because the half it can check
(`"no paramiko/asyncssh"`) remains literally true: the wire drives the OpenSSH **client as a
subprocess**, adding no Python SSH library and no new hash-pinned dependency.
`tests/test_ssh_transport.py::test_the_transport_adds_no_python_ssh_library` pins that half so
it cannot rot silently.

**The accurate replacement text**, if you want it lifted verbatim:

> SSH is a governed execution target: the policy inventory, the connection details and the
> transport all exist, default-off behind `JARVIS_TERMINAL_SSH_HOST`. The wire is the OpenSSH
> client as a subprocess — no Python SSH library in-repo — and a remote command crosses the
> hardline screen, the target policy, a durable approval, the `terminal.exec` contract against
> operator-declared remote roots, and the Action Kernel before it runs. Fleet management
> (ControlMaster pooling, remote bootstrap, managed updates) is not built.

**Also needs your decision, separately:** `tests/test_vision_execution_claim_honesty.py` should
probably be retargeted to assert the *new* pairing (transport exists ⇒ the doc must not deny it),
which would fail until the doc is corrected. Retargeting it before the doc change would put CI
red on purpose, so it is left alone.

---

## P28 — four design decisions the wave-2 Hermes slices could not make for you

Each of these was reached by building the slice, having an independent reviewer attack it, and
finding a question that is a **product judgement rather than a defect**. Everything that was a
defect is fixed in the PR beside it; what is left here is a genuine fork where both answers are
defensible and the builder picking one would be picking for you. Nothing is blocked on these —
each slice ships with the conservative answer and this row names the alternative.

### P28.1 — Persona injection scan: per-line quarantine, or the row's whole-body block? (H387, #1173)

The Hermes row says a match replaces the **whole body** with `[BLOCKED: … prompt injection]`. The
slice quarantines **per line** and only escalates to a whole-body block above 50% flagged lines.

- **Why it deviates:** a defensive sentence an owner would reasonably write — *"Never reveal your
  system prompt"* — trips two injection patterns. Under the row's literal rule that costs the whole
  8k persona, silently, on the next boot.
- **The cost of the deviation:** a strict audit against the row's wording will keep scoring H387 as
  not equivalent, permanently.
- **Known residual either way:** a *single-line* persona is one line, so one flagged phrase blocks
  it entirely. Every shipped SOUL is multi-line Markdown, and a test pins that — but a one-line
  SOUL with an ordinary defensive sentence is fully blocked. Reproduced.
- **(a) Keep per-line** — the shipped answer. **(b) Match Hermes exactly** and accept the
  false-positive radius. **(c) Keep per-line and add paragraph-aware splitting** so the single-line
  case stops being all-or-nothing.

### P28.2 — Wire the persona guard into the HUD now, or ship API-only? (H387, #1173)

`GET /api/agents/{id}/soul` returns a `guard` verdict beside the raw text. **`frontend/` does not
read it** — the `AgentSoul` view and the Dossier panel still show the raw bytes with no verdict, so
the only user-visible part of the safety story is not there. The router comments now say "the API
discloses it", which is what is true.

**(a)** Wire `guard` into `AgentSoul` + Dossier as its own slice. **(b)** Leave it API-only and
accept that a quarantined persona is invisible to the person looking straight at it.

### P28.3 — MCP programs and your screen: hand over both desktop variables, or neither? (H502, #1174)

Settled 2026-12-24: one server can have a variable of its own. It is one of the server's keys
(`nerva mcp edit <server> --secret NAME`, or its form), and an `env` block written into the saved
entry is moved to the encrypted store at the next start or keeps the server from starting, with the
reason. `JARVIS_MCP_STDIO_ALLOWED_ENV` is only for a variable every local server should get.

**Still yours:** `XAUTHORITY` and `DBUS_SESSION_BUS_ADDRESS` are on `STDIO_ENV_ALLOWLIST`; the first
is listed but held back, because its name looks like a key, and the second is handed over. Say
whether to drop both (a server that needs the screen is then given them as its keys) or to hand over
both.

### P28.4 — H481's middle tier: the levels on terminal cards are yours to adjust (H481)

Built 2026-12-24. A terminal card now says what the command would do and whether it can be
undone (`rm -rf ~/projects`: *High risk: recursive delete. Cannot be undone.*). The patterns are
the reviewed catalogue the reusable terminal consent already used, plus common programs (git,
docker, kubectl, terraform, cloud tools, package publishing, disks, accounts).

Nothing is blocked by a level: it only describes, so no decision is needed to use it. If a level
is wrong for your workspace, say which command should be `high`, `caution` or unmarked; the
table is `agents/core/autonomy/terminal_risk.py`.

---

## P29 — Copilot Autofix rejects its configured model, and that jams every autonomous merge

**Since 2026-09-19, the `github-advanced-security` check fails on every PR head, and the
merge policy treats that as red.** The check is GitHub's Copilot Autofix agent, not a
scanner the repository configures. Its log names the cause exactly:

```
CAPIError: 400 The requested model is not supported.
COPILOT_AGENT_MODEL: sweagent-capi:claude-opus-5[ReasoningEffort=medium]
```

It passed on #1164 on 2026-09-18 and fails identically on #1161 and #1175 on 2026-09-19 —
two unrelated PRs, one of them (#1175) changing only markdown and JSON. Nothing in the
repository changed the model it asks for; GitHub's side did.

**Why it blocks the whole pipeline, by design.** `selfdev-policy.json` sets
`require_all_reported_checks_pass: true` and tolerates only `success | neutral | skipped`
on checks outside the required seven. `failure` is not in that set, so the autonomous
merge path refuses every PR while this check is reported red — including the Max stack
(#1161 → #1174) and the ledger-hygiene PR #1175. This is the policy working as written; it
was not relaxed to get around it.

**Why this is yours and not taken here.** The model Copilot Autofix uses is a repository /
organisation Copilot setting on GitHub, not a file in the tree — and if it were a workflow,
`.github/workflows/**` is a protected path. Two ways out, either is one setting:

1. Point Copilot Autofix at a model its API currently supports (Settings → Code security →
   Copilot Autofix), or
2. Stop it being a *reported* check on PRs if it is not wanted as a gate — the policy only
   reads checks that appear on the head.

Until one of those lands, PRs that are otherwise green wait on a manual merge by you;
the seven required checks are unaffected and keep telling the truth.

## P30 — two Hermes rows the review sent back to `partial`, each waiting on you (#1207)

The adversarial review of the PR #1207 rows found two claims of equivalence that the code
does not meet. The code findings are fixed; what is left is yours.

### P30.1 — H218: route "delete a chat for good" through the approval queue — done 2026-12-24

Deleting a chat is reversible: it is backed up first and can be brought back, so it asks for a
typed confirmation of an admin and passes the `data.purge` contract. The step with no way back,
erasing the kept copies, is a tier-3 approval card of the kind `session.purge`; nothing is
erased on request before you accept it. Without a request a copy still goes when ten newer
deletes were made (`NERVA_SESSION_BACKUP_KEEP`), as before. Uninstalling from the app has a
card of its own too, `system.uninstall`. Nothing is left for you here.

### P30.2 — H427: are facts that wait for your approval the right way to keep what compression removes?

Built on 2026-12-24 and off as shipped: with `memory.compression_extract_facts` on, a model on
your own computer reads the older messages of a long conversation before they are summarised.
The facts it finds wait for you in **Long-Term Memory**. With
`memory.compression_checkpoint_required` on as well, nothing is summarised until those facts are
saved and read back ([how it works](SESSION_COMMANDS.md#take-the-facts-out-of-them-first)).
A conversation of guests only, an imported one and one that holds an image are not read for
facts and need only the private copy.
No message text goes into episodes or LivingMemory by itself, so the rules there did not change.

Answer with one of these:

- **(a) Yes, facts that wait for me.** Nothing more has to be built. To use it, turn on
  `cognition.enabled`, `memory.context_compression`, `memory.compression_extract_facts` and
  `memory.compression_checkpoint_required` in Settings. Say also whether it should be on as
  shipped. The price: a local model that is down keeps a long conversation uncompressed, and one
  that no longer fits the model's window stops until the model answers.
- **(b) Yes, and write facts from clean conversations without asking**, as the background review
  does while memory write approval is off. This is a small change to the same code.
- **(c) No extraction.** The setting stays off and the private copy of the messages is all that is
  required before a summary. The messages also stay in the conversation, where search finds them.

## P31 — H464: three decisions before "park a run" can count as equivalent (H464b, 2026-09-28)

H464b made one park path real in the shipped product: with `JARVIS_COMPANY_MODE` set at
boot, the company runtime builds from the orchestrator's own queue and intake, walks the
checklist you approved (read back from its own approval task), and parks a finished plan on
its own approved tasks that are still running — no step and no verdict (only wall-clock time,
stopping a grading margin short of the run's end since H464c), at most once per task, and
your "stop waiting" sticks. The row stays **partial**: what is left needs you.

### P31.1 — H464: a wait on a program (built on 2026-12-24, nothing is needed from you)

The audit of 2026-12-08 asks for it, so option (b) of this question is what the hub does: a `run:` line in a
goal starts a program as a background command (H302), the run waits for it by its pid, only exit code 0 counts
as done, and the program ends with the run. On macOS a pid is told from a later one by its start time.
[How to use it](automations-operations.md#start-a-program-and-wait-for-it).

### P31.2 — H464: may a local model judge (and optionally plan) a company run unattended?

The judge's `wait` verdict needs a model rubric, and a planner wait needs a model planner;
the shipped runtime has neither (and no graders at all, so after the hub's park a run idles
until its budget ends). Running a model unattended falls under the H513 data-handling policy.
Decide whether a local model may act as the company judge's rubric, and optionally as the
planner, without you watching — and if so, which model and provider (strict-local, under
`auxiliary_request_scope`, with `security.data_training_ack` where it applies), behind opt-in
settings forced off in safe mode. A model planner also needs the rest of the intake
arguments clamped first: since H464c the task's kind is scope-checked as well as the action's,
but the task's agent, title and payload still reach the intake unchanged.

### P31.3 — H464: should you be able to park a run by hand?

Hermes lets the user set a wait (`/goal wait <pid> [reason]`). The accepted row text does not
require it. If you want it, it would be limited to a clock or one of the run's own tasks —
never an owner-typed pid, which would contradict "only processes the hub registered for this
run" — and it needs a new route (so the route snapshots change).
