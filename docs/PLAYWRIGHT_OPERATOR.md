# Playwright Operator (H28.1)

The browser host stays off by default. Operator submits an exact `browser_run`
proposal through authenticated ToolRPC and shows its durable task and Decision
Inbox link. Execution requires owner acceptance, current mediation/registration/
worker evidence and exact per-step Kernel authority. A session ID is only a lookup
key; neither it nor page text grants permission.

## Local runtime prerequisites

Use `requirements-browser.txt` in an isolated hub Python environment. It pins
Playwright and psutil and uses an already installed Chrome/Chromium, without a
Playwright engine download. On this Mac the installed Chrome is under
`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`; Linux checks the
normal Chrome/Chromium executable names. Windows finds Chrome under Program Files or
the per-user install directory. On Windows, use an absolute, long-form local NTFS
path for `JARVIS_HOME`. The host gives its disposable Chrome profile and ownership
journal private ACLs. After an interruption it verifies the recorded process and
directory identities before closing Chrome and removing the profile. An identity
mismatch keeps the browser unavailable for new work.

Readiness requires `JARVIS_PLAYWRIGHT_HOST=1`, `JARVIS_UNIFIED_ACTION_API=1`, the
enabled Action Kernel, mediation in `enforce`, a current governed worker and trusted
browser registration, `JARVIS_PLAYWRIGHT_BROWSER=chromium`, optional libraries and
an installed engine. The server-owned `JARVIS_BROWSER_ALLOWED_DOMAINS` must contain
1–64 declared public domains. Unresolved native or journal cleanup blocks readiness.
These prerequisites are not activated by source installation.

`GET /api/browser/status` is a user-guarded read-only availability check. It does
not launch Chrome or resolve a site. Session/ref listing, task results and owner
close are admin-only (what the page itself showed is under "See the page beside the conversation"):
`GET /api/browser/sessions`, `GET /api/browser/tasks/{task_id}`
and `POST /api/browser/sessions/{session_id}/close`. A user-only token cannot read
those projections or stop a session. The owner projection contains bounded
origin/ref/status fields, not profile paths, raw task payloads or page dumps.

## One-shot and session use

The existing one-shot `{steps:[...]}` form starts with navigation and accepts
1–20 bounded `navigate`, `snapshot`, `extract`, `wait`, `click`, `type` and `submit`
steps, and the steps of "Dialogs, scripts and a look at the page" below. Operator **Run with approval** queues it for owner acceptance. Its fresh
temporary profile closes after the result.

`extract` on a text field or a text area returns what the field shows now, so a plan can
type into a form and read it back before (or without) a `submit`. The value of a password
field, of a field masked or hidden by its style (`-webkit-text-security`, `display`,
`visibility`, `opacity: 0`), and of a checkbox is not returned. A field the page only moves
out of view, or whose text has the colour of its background, is still read.

Session requests use strict `mode` values:

- `start` supplies a bounded navigation-first `steps` plan and creates one fresh
  session after the exact task is approved.
- `act` supplies its `session_id` and a new separately approved `steps` plan.
  Snapshot returns grounded `@eN` handles. Session click/type/submit/scroll/press
  use those handles, never a selector fallback; navigation, extract, snapshot,
  wait and back use their declared bounded fields. Strict no-argument console and
  get_images reads are session-only and need a separate approved read task.
- `close` supplies only the session ID through the same approved task protocol.
  The authenticated owner close control may also stop its owned fresh session.

Each call rechecks owner, agent, task fingerprint, registration key/UUID epoch,
source/configuration, worker and current Kernel. Mutations, including scroll,
press and back, require exact task-bound step receipts. The preview/check
allowlist does not replace the server policy. Ref use rechecks the exact live
node, visible frame/document/origin, role/name/effective native form target and
focus for keys; stale targets return `stale_browser_ref` before dispatch.
Navigation/back/frame replacement invalidate old references.

Sessions allow one operation at a time, one per owner/agent and four globally,
with a five-minute idle and a ten-minute absolute limit. Registration/configuration/
control changes, cancellation and expiry begin bounded native close. An unchanged
real registration survives reaper ticks and remains usable by a later approved call.

## Bounded untrusted observations

Operator can queue `console` and `get_images` as separate session read tasks. The
same approved owner, registration, worker, current session, scope and Kernel read
checks apply. They are unavailable to generic one-shot plans. Completed owner task
output is rendered as untrusted text, with React escaping; it is not persistent
preview-pane inspection or execution authority.

Console retains at most 32 records/8,000 encoded bytes and 512 text characters per
record. It exposes allowlisted level/text, bounded source origin and document epoch;
no handles, argument objects, stack paths, headers or storage. Frame attribution
is unknown, so any frame navigation conservatively clears retained records.

Image inventory inspects at most 100 native image nodes in 16 current pinned frames,
returns at most 24 visible rows/8,000 encoded bytes and reports truncation/known
omissions. Bounded alt/dimensions/source metadata and an optional grounded ref come
from one DOM observation; source changes make the ref stale before action. Unpinned
sources are not fetchable and create no new pins or fetches. Owner HTTP projection
is separately bounded to 16,000 bytes.

## Dialogs, scripts and a look at the page

A one-shot plan and a session take four more steps. Each stands on the approval card with every word it
uses. They run in the hub's own fresh browser only: a browser that you or a program attached is refused
them with `attached_browser_own_steps_only`.

| Step | What it does |
|---|---|
| `{"action": "dialog", "kind": "confirm", "message": "Delete 3 files?", "answer": "accept"}` | Answers the dialog that says exactly this. `kind` is `confirm`, `prompt` or `beforeunload` ("leave this page?"), `answer` is `accept` or `dismiss`; a prompt that is accepted may carry `text`. |
| `{"action": "read_js", "script": "document.title"}` | Reads the value of one expression. Chrome ends the script the moment it would change or send anything. |
| `{"action": "execute_js", "script": "document.title = 'x'; return document.title"}` | Runs a function body that may change the page. It counts as a mutation, like a click. |
| `{"action": "vision", "question": "Is there a captcha?"}` | Takes a picture of the visible page and asks the image model of this computer. |

**Dialogs.** A page that opens a dialog stands still until it is answered.

- In a session the dialog waits for you. The result shows its kind and words, a `snapshot` reads it again, and
  Operator shows it above the session's actions with **Ask to answer OK** and **Ask to answer Cancel**. Both
  raise a card. Until then every step but `dialog`, `snapshot`, `console` and `wait` is refused with
  `browser_dialog_open`. When the session ends, the browser closes with the dialog unanswered.
- In a one-shot plan put the `dialog` step right after the step that opens the dialog. The browser of such a plan
  closes when the plan ends, so a dialog that the plan has no step for cannot wait: it is closed with Cancel, or
  the page is left, and the result lists it under `dialogs_closed`.
- An `alert` has one answer. It is closed at once and listed there too.
- An approval holds for one dialog. When the open one says something else, or is a later one with the same words
  than the one you were shown, nothing is answered (`browser_dialog_changed`, or `browser_no_dialog` when yours was
  answered already).
- A dialog of more than 1,000 characters does not fit on a card, so it can only be dismissed
  (`browser_dialog_too_long`).

**Scripts.** A script has at most 4,000 characters and about three seconds, not counting a dialog of its own that
waits for you. At most 4,000 characters of what it returns are handed back, objects as JSON. It runs in the main
page, not in its frames, and can read what the page can: the cookies of this fresh browser that are not
`HttpOnly`, and what was typed into a field, a password field too. So read a script before you approve it. The
site rules hold for whatever it loads. `read_js` also refuses a few harmless reads that Chrome cannot tell from a
change, such as `localStorage` and `new URL(...)` (`browser_script_would_change_page`). A script that fails ends
the plan with `browser_script_failed` or `browser_script_timeout`. What an `execute_js` left waiting in the page, such
as a timer, can still act later, also after its time was up. A script that goes to another page or sends something has
to wait for it, or a `wait` step has to follow: between approved steps the page may load nothing. When the script
ended because its page was left, the result has `left_page`.

**A look at the page.** The picture goes to the vision model you set up (`NERVA_VLM_BACKEND`, `NERVA_VLM_MODEL`,
or the `NERVA_ROLE_VISION_*` names) and only when it runs on this computer; a remote one is refused with
`browser_vision_not_local` before a card is raised. So is a model that Ollama runs in its own cloud, told by its name
(`…-cloud`, `…:cloud`). The card names the model and its address, and the approval
does not hold for another one (`browser_vision_changed`). Nerva does not keep the picture. The answer has at most
2,000 characters and is as untrusted as the page. A plan can look three times.

When one of these steps ends a session's plan, the result says after which step (`stopped_at`), and the session
stays open. When Chrome itself ends, the result says `browser_disconnected`, and a new session can start.

## See the page beside the conversation

On the Conversation page, **Preview** opens a pane beside the chat. It shows what the hub's own browser had on
the page after the last approved step: a picture of the visible part, the title, the address and, under **Read
the words**, the text of the main page, up to 100,000 characters in parts of 8,000. It works for a page that stays
open and for a one-shot plan while it runs; when a plan is done its last picture can still be seen. A browser that you
attached is on your own screen and is not shown here.

- **Looking changes nothing.** The hub takes the picture after a step, while the approval of that step holds. The
  pane reads it from the hub's memory, so it starts no request to the site, keeps no page open and needs no approval. What
  the page did by itself after the last step is not in the picture.
- **Open a page** names the sites it may open and raises the card of a new session. A site that is not in
  `NERVA_BROWSER_ALLOWED_DOMAINS` is refused before there is a card (`browser_site_not_listed`), also when the agent
  asks. A page that stays open keeps to the site it was started on (`browser_session_other_site`).
- **Use the page** lists the elements of the last reading: click one, type into it, scroll, go back or read again.
  Each raises a card with exactly that step, whichever agent opened the page, and the page is read again after it. A page
  that changed since the picture is refused (`browser_session_changed`). A dialog of the page is answered here too, also
  one that opens while the page loads, when there is no picture yet.
- **Pause the page** holds it until you go on. **Close the page** ends its browser and drops the picture and the words.
- **After a restart** of Nerva its browser is closed. The pane says that the hub does not answer, asks again by
  itself, then says that the page was closed by the restart, and **Ask to open it again** raises a card for its address. What
  followed the `?` in an address is not kept, because it can hold a sign-in.

The picture and the words can show anything that the page does. Only the owner gets them. They are held in memory, one
of each for a page, never written to a file, a log or a model's context, and dropped ten minutes after the page has
closed. The routes are admin-only: `GET /api/browser/preview`, `GET /api/browser/preview/{page_id}/picture`,
`GET /api/browser/preview/{page_id}/text`, `DELETE /api/browser/preview/{page_id}` for a closed page, and
`POST /api/browser/sessions/{session_id}/steps`, which only raises a card.

The pane also shows a file: in **Settings → Files** open one and press **show beside the conversation**. Pictures, sounds and
videos up to 50 MB are shown as what they hold, whatever their name (`GET /api/files/media`); an SVG or an HTML file is
shown as text. The file is looked at every five seconds, and comes back by itself after a restart of Nerva.

Not part of it: a site of your home network or `localhost`, a window of its own, and tabs of a terminal.

## Record one run as a video

A one-shot run can be filmed. It is off unless the request says so: tick **Record this run as a
video** above the plan in Operator (owner only), or send `"record": true` beside `steps`. The box
clears once the request is queued. A session is refused with `browser_recording_one_run_only`.

The approval card is titled "Run approved browser plan and record it as a video" and carries a
privacy note: the video shows everything the visited pages display, such as names, messages and text
typed into them. The note is on the card in the Decision Inbox, the docket's open entry, Telegram,
`/approve`, `nerva approvals list`, terminal chat and an editor. A run whose card lost the note is
refused.

What it needs. Playwright films with its own small ffmpeg program. Installing Chrome or
`requirements-browser.txt` does not bring it, and another ffmpeg on the machine is not used. Nerva does
not download it: without it the request is refused with `browser_recording_ffmpeg_missing` before any
card is raised. To add it, run this once in the hub's Python environment. It downloads that helper
program, not a browser:

```
python -m playwright install ffmpeg
```

What you get. The finished run names the file, `browser_recordings/run-<task>-<id>.webm` in the data
folder, 800×450 at 10 frames a second, without sound. It shows the run's own page, not a window that
page opened. Operator lists the kept videos; **open** plays one and **delete**, pressed twice, removes
it. The routes are owner-only: `GET /api/browser/recordings`, and `GET` and `DELETE
/api/browser/recordings/{name}`. The agent's file tools refuse the folder.

- Size: the recorder is stopped when its file reaches 24 MB, while the run goes on, and the result says
  so. A file over 32 MB is not kept. At most 20 videos are kept; the next request is refused with
  `browser_recordings_full` until you delete one. Nothing is deleted for you.
- A run that fails part way keeps the video up to there. When the approval ends during the run, for
  example by the kill switch, no video is kept.
- When the recorder cannot start, no step runs (`browser_recording_unavailable`). When its file cannot be
  saved, the run's own result stands and says `browser_recording_failed`.
- While a run goes on, Playwright writes the video in the system's temporary folder and removes it
  when the browser closes. If the hub is killed in mid-run, a part of it can stay there.
- A data-folder backup made while a video exists holds a copy, which deleting the video does not remove.

## Use a browser you are signed in to

A plan normally runs in a fresh browser without any of your accounts. You can lend it a browser of your own
instead: you sign in there once, by hand, and an approved plan does its steps in it.

```
nerva browser attach --name work
```

This starts your Chrome or Chromium in a window, with a profile of its own that stays in the data folder
(`browser_profiles/profile-work`), and lends it to approved plans until you press Ctrl-C or close the window.
Sign in to the sites you need in that window. The next time you attach `work`, sites that remember you still
do. The folder holds those sign-ins: whoever can read it has them. It is not part of a backup, and a restore
leaves it alone. "Forget me" deletes it with the rest of the data folder.

| Option | What it does |
|---|---|
| `--name NAME` | What the browser is called on the approval card; lower-case letters, digits, `-` and `_` (default `browser`). Each name has its own profile. |
| `--profile FOLDER` | Keeps the profile in this folder. Chrome does not allow its own default profile folder for this. |
| `--cdp http://127.0.0.1:9222` | Connects to a Chrome you started yourself with a debugging port. Only a port of this computer is accepted. Nerva opens a tab of its own there and leaves the browser open at the end. Any program on the computer can use such a port, so close that Chrome when you are done. |
| `--headless` | No window. You cannot sign in or take over in one. |

Some sites do not let you sign in to a browser that a program started. Start Chrome yourself and use `--cdp`
for those.

**What it needs.** The hub needs the same as for its own browser runs (see "Local runtime prerequisites"):
`NERVA_PLAYWRIGHT_HOST=1`, `NERVA_UNIFIED_ACTION_API=1`, the Action Kernel, mediation in `enforce`,
`NERVA_BROWSER_ALLOWED_DOMAINS`, and `requirements-browser.txt` with Chrome on the hub's computer.
`NERVA_PLAYWRIGHT_HEADLESS` and `NERVA_BROWSER_ALLOW_PRIVATE_URLS` change nothing here. The computer you run
`attach` on needs the owner token, `requirements-browser.txt` and Chrome. It may be another one than the
hub's: then `NERVA_HUB_URL` must be an https address.

**What a plan does.** While a browser is attached, the agent may name it (`"browser": "work"`). The card says
which browser it is and that it is signed in to your accounts, and `/approve` in a chat takes it as any other
request. The approval is for these steps in this browser
as it is attached now: when it is gone, or was attached anew since, the plan is refused and needs a new card.
When the chat that asks has read text from outside, such as a web page or a task of another hub, the card says that
too, for a plan in a fresh browser as well. Read every step then: terminal chat, `nerva approvals list` and an editor
show them all on the card, the Docket and the Decision Inbox in the preview (`preview`, or Edit for the JSON). It runs only when a person accepted that card; a plan
that an outside caller asked for itself, such as a message in a channel, does not run and ends with
`browser_kernel_refused`.
The page stays between plans, so a plan need not begin with `navigate`. There is no session (`mode`) and no
video in an attached browser, and one plan at a time.

The sites are the ones of `NERVA_BROWSER_ALLOWED_DOMAINS`, with the website policy and the address check. They
are checked right before each step and again on the address the browser reports after it. When a click or a
redirect left them, nothing of that page goes to the agent, and the plan ends and names the site. The browser
itself is not fenced in as a fresh one is: the page that a click opens is loaded, and so is what an allowed page
loads from elsewhere. An element inside a frame of another page is refused. Addresses reach the agent without
what follows `?` or `#`. What pages say is untrusted text, as in a fresh browser. The launched browser refuses
downloads, yours in its window too; one you started keeps its own rule. While a step is under way, a box
in which its page asks to confirm something is answered with Cancel; at any other time it is yours to answer.

**Take it over.** `nerva browser take-over work`, or **Take over work** on Build → Browser broker.
Nothing is done in the browser while you have it, and the plan waits. A step that is just being carried out may
still finish within a few seconds. Sign in, answer the captcha, then hand it back, with a note for the agent if
you like. A click, a field or a `wait` that still looked for its element goes on looking after that. A plan
waits for as long as you took the browser for (10 minutes; `--minutes` up to 60), and 20 minutes in all. Then
it ends; it does not go on in a browser you have not handed back. Other approved tasks wait behind it
meanwhile.

```
nerva browser list                                  # what runs or waits in each
nerva browser take-over work --minutes 15
nerva browser hand-back work --note "signed in"
nerva browser stop work                             # ends the plan; the browser stays attached
nerva browser detach work
```

**What ends a plan.** Each reason is in the result, and nothing is sent after it:

| Reason | What happened |
|---|---|
| `browser_plan_stopped`, `browser_emergency_stop` | You stopped it, or the emergency stop did. |
| `browser_kernel_refused` | The Action Kernel refused a step, for example because the plan came from an outside caller. |
| `browser_approval_invalid` | The approval no longer holds, for example because Approval mode is off. |
| `attached_browser_detached`, `attached_browser_lease_expired` | The browser was detached, or its program gave no sign for 30 seconds. |
| `attached_browser_unavailable`, `attached_browser_changed`, `attached_browser_busy` | No such browser, attached anew since the card, or another plan has it. |
| `attached_browser_owner_only` | The request came from somebody who is kept apart from the owner, such as a guest or an outside client. They are not offered the attached browsers. |
| `attached_browser_site_refused` | The page is not on an allowed site; `site` names it. |
| `attached_browser_step_failed`, `attached_browser_no_answer`, `browser_timeout` | The step did not work, got no answer, or the plan took more than two minutes without your time. |
| `browser_handback_expired` | You did not hand the browser back in time. |
| `attached_browser_interrupted` | The hub ended while the plan ran. |

When a step was already with the browser, it may have been carried out, and the result says so. An answer that
comes late, twice, or from an earlier attachment is refused.

After a restart of the hub no plan goes on by itself. The program attaches the browser again by itself; ask for
the plan again. The key of an attachment is known only to the hub and the program, and no list or log shows it.

## Network and cleanup

All DNS answers must pass public policy. The same declared authority pins and
logical Host apply to navigation, frames, redirects and subresources; off-list,
private, unpinned and WebSocket destinations are blocked. Service workers and
WebRTC are disabled. LAN routing, owner cookies/logins and saved profiles are not
provided by the private-URL library flag.

A private ownership journal records the fresh profile/controller before launch,
then exact native PID and creation time. Verified close requires native process
exit, profile removal and settled journal/close ownership. Ambiguous restart
records remain quarantined; the server does not adopt an old profile or kill an
unverified process. Retained uncertainty blocks new execution until resolved.

## Local synthetic acceptance and remaining work

The reviewed Task31 `tests/test_browser_chromium_runtime.py` module has 35 cases, run with
isolated optional dependencies and installed local Chrome. It covers actual owner
ToolRPC/approval/worker/Kernel calls, cross-call refs, OOPIF/frame/focus/form semantics,
unchanged and changed registration, public pin/idle/redirect/WebSocket guards,
owner HTTP tiers, cancellation/native cleanup and exact journaled orphan reaping.
Fixtures use generated loopback pages and fresh profiles; their private test seam
cannot be supplied in a production request. Optional dependency skips establish
no native acceptance. These 35 cases are not a claim of 35 distinct launches.
Canonical integration additionally found an idle-journal assertion race; its settled
cleanup regression and subsequent runtime result are recorded separately.

The dialog, script, frame, vision and disconnect journeys run in a real Chrome in
`tests/test_h616_browser_chromium.py`, on a site that lives as long as one test, and in the workflow
`h246-chromium-native.yml`. So does the preview, in `tests/test_h308_page_preview_chromium.py`;
`frontend/e2e/preview-recovery.spec.ts` kills and restarts a hub behind the pane.

browser_exec, other engines, LAN sidecar and snapshot spill remain accepted follow-ups.
The owner-host external-site/headed journey and other platforms retain separate
acceptance. Low-level driver methods do not make those tools callable.

To see the approved path work in the Chrome of one computer, without a hub and without any site, run
`python -m agents.core.observability.reality_evidence --local-live chrome` in the environment that has
`requirements-browser.txt` (see `JARVIS_REALITY_HARNESS` in `docs/FLAGS.md`). It opens a page it serves
itself on 127.0.0.1; it says nothing about external sites or a visible window.

## Windows desktop host (H28.4)

The optional Windows desktop adapter is a separate, accessibility-first host seam for
`GovernedDesktop`. It remains disabled unless the owner opts into **both** host actuation
and an isolated desktop session:

```powershell
python -m pip install pywinauto Pillow
$env:JARVIS_DESKTOP_HOST = "1"
$env:JARVIS_DESKTOP_ISOLATED = "1"
```

With pywinauto installed and both switches on, the hub builds this driver itself for each
desktop run. `uiautomation` is not a substitute: the driver imports only pywinauto. When there is
no driver, the reason says which of these it is:

- `desktop_dependency_unavailable`: pywinauto is not installed in the hub's own Python environment.
- `desktop_host_disabled`: one or both switches are off.
- `desktop_driver_failed`: the driver could not be built. This is a fault to report, not a library
  to install; the hub log names the kind of error.

### Which program a launch opens

You choose it, in the admin setting `desktop.app_launchers` (Settings → All settings, or
`nerva config set desktop.app_launchers`). It maps an app key of the desktop allowlist (`browser`,
`calendar`, `editor`, `files`, `mail`, `music`, `notes`, `settings`, `terminal`) to a list: the
program's full path, then its fixed arguments. Backslashes are doubled, as JSON needs:

```json
{
  "editor": ["C:\\Program Files\\Editor\\editor.exe", "--new-window"],
  "settings": ["C:\\Windows\\explorer.exe", "ms-settings:"]
}
```

- The program is a path that starts with a drive letter and ends in `.exe`. A bare name, a network
  share (`\\server\share`) and a `.bat` or `.cmd` file are refused when you save; Windows opens
  batch files in a command shell. A drive letter you mapped to a share is not recognised as one.
  `${NAME}` is left as written, never replaced by an environment variable.
- The setting is empty until you fill it in. A launch with no program set is refused with
  `desktop_app_launchers_not_set` and a sentence that names the setting, before any card is raised.
- A launch still waits for your approval. The card names the app key, and the program that starts is
  the one set at the moment the approved step runs, so a change takes effect without a restart.
- The program starts without the hub's keys in its environment. When Windows cannot start it, the
  step says `app_launch_failed`.
- A profile bundle leaves the map out. A settings export carries it, and so does device sync when you
  turn it on, encrypted for your other devices. Neither sets it anywhere by itself: only an admin
  can import one.

To use the driver from your own code, construct and inject it only behind the governed Action
Kernel path:

```python
from agents.core.desktop_host import WindowsDesktopDriver

driver = WindowsDesktopDriver.from_env(
    app_launchers={
        "browser": ("C:\\Program Files\\Browser\\browser.exe", "--private"),
    },
)
```

The request may supply only the canonical launcher key (`browser` in the example); it
cannot supply a binary path, arguments, or a shell string. The configured argv is launched
with `shell=False`. Every step names a control or a window and never a place on the screen. `locate` searches the bounded Windows UI Automation snapshot
before considering an explicitly injected, provenance-marked **local** VLM locator. There is
no cloud VLM client in the driver.

`POST /api/desktop/plan` and the `desktop_plan` tool turn a request into one step: `{"kind": "launch", "app": "editor"}`
or `{"kind": "os_action", "action": "volume_set", "value": 30}`. The step can be sent to `/api/desktop/run` or
`desktop_run` exactly as it was returned. One that changes something always waits for your approval. A screenshot runs at
once from the route and waits for approval from the tool, which puts every call on a card. Nerva does not record the screen.

### Sound, brightness, media keys, the lock and the display

These steps change the computer itself. They name no window and do not take the front of the screen.

| Action | Arguments | What it does on Windows |
|---|---|---|
| `volume_set` | `level`, a whole number from 0 to 100 | Sets the volume of the output that plays media. The result says the level Windows reports after it, and whether the sound is off; setting a level does not switch it on. |
| `volume_mute` | `on`: `true` or `false` | Switches the sound off or on. |
| `brightness_set` | `level`, 0 to 100 | Sets a built-in screen. A screen on a cable is refused with `brightness_unsupported`. |
| `media_playpause`, `media_next`, `media_prev` | none | Presses the media key. Windows does not say whether a player took it. |
| `lock_screen` | none | Locks the computer. Steps after it can fail, so plan it last. |
| `sleep_display` | none | Switches the display off until the mouse or a key is used. Some laptops go to sleep with it, and Nerva with them. |

`{"level": 101}` and `{"level": "30"}` are refused before a card. A computer without speakers answers `no_sound_output`.
Launches and all of these exist only on Windows; on macOS and Linux they are refused with `unsupported_action` before a
card is raised, and the model is not offered them. A launch opens the program set for its key. The calls are tested against
a pretend Windows; on a real one, `scripts/desktop_acceptance.py` tries the volume and puts it back.

Accessibility output, typed text, local grounding output, and screenshot bytes are capped.
Screenshots are byte-checked before base64 encoding. Optional imports and backend startup are
lazy, so standard CI and default Jarvis startup require neither `pywinauto` nor Pillow. Raw
Windows, dependency, path, and window-title exceptions are reduced to bounded reason codes.

## What a desktop step can do (H307, H539)

A step is `{"action": ..., "args": {...}}`. `name` is the exact name of one control.

| Action | Arguments | Takes the front or the pointer |
|---|---|---|
| `observe`, `list_apps`, `list_windows`, `screenshot` | none | no |
| `read`, `locate` | `query` | no |
| `click` | `name` | no |
| `type` | `name`, `text` | no |
| `set_value` | `name`, `value`: a number for a slider or counter, else the whole content of a field | no |
| `scroll` | `name`, `direction` (`up`, `down`, `left`, `right`), optional `notches` (1 to 20, else 3) | no |
| `focus` | `name` | yes |
| `focus_app` | `window` | yes |
| `key` | `chord`, such as `ctrl+s` | yes |
| `double_click`, `right_click`, `middle_click` | `name` | yes |
| `drag` | `name`, `to`: two controls of the same window | yes |
| `launch` | `app` | the program decides; Windows is asked not to |
| `volume_set`, `lock_screen` and the others [above](#sound-brightness-media-keys-the-lock-and-the-display) | see there | no |

**One window.** Every step with a `name`, a `query` or a `chord` takes an optional `window`: the title, or the
whole `window` text that `list_windows` gives (`Note [#1a2b]`) when two windows have the same title. The control
is then looked for in that window and in a menu it has open, and nowhere else. The plan keeps to the window it
began with when the title changes, and stops with `window_closed` when it is closed. Without `window` the whole
desktop is searched, up to 200 controls; in one window up to 1,000. Up to that
number, what a step will act in is read before the plan and checked for text that tries to give orders.

**The front of the screen.** The actions with "yes" need `"foreground": true` in the step, which the card shows;
without it the answer is `foreground_grant_required` and no card is raised. The window is brought forward first,
and nothing is pressed when the system refuses that (`window_not_in_front`) or when another window lies over the
place (`element_covered`). The other actions use the accessibility interface. Their result says whether the front
stayed (`focus_kept`) and whether the pointer did (`pointer_kept`; it can also be you who moved it). When the
program that was used came to the front by itself, the step ends with `focus_stolen` and the plan stops there.
A step that carries `"foreground": true` goes on. When another program came to the front in that moment, `focus_kept`
is `null` and the plan goes on: the system does not say whether you called it or the step did.

**Shortcuts.** One that is known to close, hide or switch programs (`alt+f4`, `ctrl+w`, `alt+tab` and others in
`desktop_drivers/keys.py`) is refused with `chord_refused_by_policy`. The list cannot know what every program and
system does with a key; with the Windows key, for example, `cmd+d` hides all windows. Read the shortcut on the card.

| | Windows | macOS | Linux, X11 | Linux, Wayland |
|---|---|---|---|---|
| Read, click, type, set a value, scroll, focus a control | yes | yes | yes | with a portal of version 2 or libei |
| Key, drag, other clicks, bring a window forward | yes | yes | yes | not offered |
| `focus_kept`, `pointer_kept` | yes | yes | yes | `null`: the system does not say |
| Opens programs; sound, brightness, media keys, lock, display | yes | no | no | no |
| Tried on a real screen | not yet | not yet | yes, virtual | not yet |

Nerva brings no program of another maker for this. The drivers are its own code over the accessibility interface
of each system, so there is no binary to verify and no telemetry of one to switch off.

## Taking the desktop over (H612)

One plan works on the desktop at a time. `GET /api/desktop/session` says who has it and which step is going on,
without what is typed. All three routes need the owner.

- `POST /api/desktop/takeover` gives it to you. The step in progress is told to stop: a drag goes back to where
  it began and lets go of the button there, so that nothing is dropped on the way. Its row says `interrupted`, and
  the rows after it `not_run`. `released` in the answer says whether everything was let go within three seconds.
- Until the handback every plan is refused with `human_control`, before a card is raised, and one that you
  accepted earlier does nothing. This outlives a restart of the hub.
- `POST /api/desktop/handback` allows new plans. A plan that was stopped is not resumed.

A plan that is cancelled, breaks or gets no answer from a program within a minute lets go in the same way, and the
next one waits until it has. If the hub itself is killed in the middle of a drag, the button can stay down; one
click of your own ends that.

### Try it on your own screen

```bash
python scripts/desktop_acceptance.py --grant --receipt desktop-receipt.json
```

It opens two small windows, does all of the above in them with the driver of this computer, and closes them. It
uses switches and a data folder of its own, refuses a step for any other window, and takes about half a minute in
which you should leave the mouse alone. The receipt names the system, the library and the revision, and none of
your windows. It needs the library that `nerva desktop setup` shows for your system.

## Who a desktop run is for (H287)

An agent asks for a desktop run, and the run happens later, after you accept its card. The
accepted card records who asked: the agent, and whether the request came from a turn that read
untrusted content, such as a message from an outside channel. When the run starts, the Action
Kernel decides every step for that agent and that origin, the first look at the screen
included, and its audit entries name that agent rather than the default assistant. Because you
accepted these exact steps, a step the kernel would otherwise hold for approval still runs; a
step it refuses does not. A sub-agent asks as the agent it works for, and its card says so.

If the task that reaches the desktop names another agent or origin than the accepted card,
nothing is touched. The result is a failure with the reason `desktop_identity_mismatch`, given
before the screen is observed. A single step offered under another agent or origin is refused
with the same reason. You should not normally see it. It means the task changed between your
approval and the run, so do not retry it; ask again so that a fresh card is raised. An approved
terminal command is held to the same rule and fails with `terminal_request_changed`.
