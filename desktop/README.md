# Nerva desktop shell and floating chat (H178)

The Tauri host loads the existing local HUD at `http://127.0.0.1:8080/v2/`.

## The hub (H171)

The app owns the hub it starts, and only that one. On launch it:

1. reads its ownership record (`hub-ownership.txt` in the app's data directory, mode
   0600: pid, the process's start time, the interpreter path, the app's own pid and a
   per-launch nonce that only labels the launch in logs). If that process is still
   alive **with the recorded start time and executable**, it is the hub this app
   started before (the app crashed or was killed): the app adopts it again and never
   kills a healthy one. A record whose process is gone, or whose pid now belongs to
   something else, is dropped and touches nothing. A hub another running copy of the
   app owns is used, not adopted.
2. if something already listens on `127.0.0.1:8080` (you ran `start.sh`, a service),
   the app uses it and never stops it.
3. otherwise starts one: `<checkout>/.venv/bin/python serve.py` (Windows:
   `.venv\Scripts\python.exe`). The checkout is **named, never searched for**:
   - `NERVA_DESKTOP_HUB_DIR` (an absolute path), else
   - the one line of `hub-dir.txt` in the app's config folder (Linux
     `~/.config/com.jarvis.hub/`, macOS `~/Library/Application Support/com.jarvis.hub/`,
     Windows `%APPDATA%\com.jarvis.hub\`), else
   - for a development run only, the checkout the app was built in
     (`<checkout>/desktop/src-tauri/target/{debug,release}/<exe>`).

   The working directory is never used and nothing else above the app is searched (an
   AppImage runs from a mount under the shared temp folder, where anyone can plant a
   `serve.py`). Before starting, on every OS (including Windows), `serve.py`, `agents/`,
   `agents/web.py`, `.venv` and `.venv/bin` (Windows: `.venv\Scripts`) are canonicalized
   and must stay inside the canonicalized checkout directory, refusing symlinks and NTFS
   junctions that escape (`check_launch_containment`). On Linux and macOS, the checkout
   and every folder above it must also belong to you or root and be writable by nobody
   else (group or world; `/tmp` is refused), and the interpreter `.venv/bin/python`
   points to (often the system or a pyenv Python) must pass the same ownership check;
   Windows DACLs are not inspected beyond containment.
   If nothing qualifies, the app records the reason on stderr, shows setup guidance
   and waits for a hub you start. Without a `.venv` it refuses to guess a
   system Python (run `install.sh` first). `JARVIS_HUD=v2` is set as `start.sh` does,
   unless you chose a HUD, and `NERVA_DESKTOP_SHELL_PID` is the app's own pid: with it the
   hub's **Runtime details** and `nerva doctor` say that the desktop app started it. Output goes to `hub.log` in the app's log directory.
4. opens the HUD windows only once `GET /readyz` answers 200 (up to two minutes). An
   adopted hub that never becomes ready is stopped (reaped) and a fresh one started.

Quitting stops the hub the app owns (SIGTERM, then a kill after ten seconds). Before
each signal it checks again that the live process still has the recorded start time and
executable; for a hub adopted from an earlier launch a changed start time means the hub
is gone and nothing is signalled. A hub the app did not start keeps running.
`NERVA_DESKTOP_HUB=external` makes the app never start a hub and only wait for yours.
The app reads no hub credential: the hub reads its own `.env`, readiness is the
unauthenticated `/readyz`, and the HUD signs in as in a browser. The hub must listen on
port 8080 (the HUD origin is fixed).

The app itself still talks only to that local hub. To work on another Nerva hub, add it under
**Settings → Gateways** (H175): the local hub keeps its access key and passes the window's
requests on. See [`docs/GATEWAYS.md`](../docs/GATEWAYS.md).

## Start it from a terminal (H043)

```sh
nerva desktop            # python scripts/nerva.py desktop
```

starts the installed app and waits until it is up. It looks where the installers put it: `/usr/bin`,
`/Applications` and `~/Applications`, `%LOCALAPPDATA%\Nerva` and Program Files, and for a
`Nerva_*.AppImage` in `~/Applications` and `~/.local/bin`, the newest if there are several.
`--app PATH` names one kept elsewhere, and `--source` starts the one built in this checkout. It never builds.

The app is given `NERVA_DESKTOP_HUB_DIR`, the checkout the command belongs to, unless you set the
variable or have a `hub-dir.txt`. With `nerva -p NAME desktop` the hub it starts serves
that profile. The app takes any hub that already runs on port 8080, so when that is the hub of another
profile, the command says so and does not start the app.

It reports success (exit status 0) only when the app still runs, says its hub is ready, `/readyz`
answers and no window was refused; or when a copy was open already, which comes to the front.
Otherwise it names what happened. `--json` gives that name as `result`:

| `result` | What it means |
|---|---|
| `not_installed` | No app in the places above; they are listed. |
| `no_screen` | This terminal belongs to no graphical session. |
| `not_startable`, `app_ended` | The program could not be run, or ended before it was up. The last lines of its output are shown. |
| `hub_not_started`, `hub_not_ready` | The app is open without a hub, with the app's own reason. |
| `hub_on_another_port` | This installation's hub is not on port 8080, the only one the app uses. |
| `hub_of_another_profile` | With `-p NAME`: the hub on port 8080 belongs to another profile. |
| `no_such_profile` | With `-p NAME`: there is no such profile. |
| `window_not_opened` | The hub is ready and the window failed. |
| `not_ready_in_time` | Still not up after `--timeout` seconds (150). The app goes on. |

The app's own output is in `desktop-app.log`, beside `hub.log`. `--no-wait` starts it and checks
nothing. `.github/workflows/desktop-native.yml` builds, installs and starts the package this way on
Linux; its macOS and Windows jobs are started by hand and have not run yet.

## If the desktop cannot start

The desktop opens a small local window while it checks the service. Choose
**Română** or **English** there. The window works even if the service never
answers. In a browser alone, start the service before opening the HUD.

1. Expand **Check local setup**. With automatic startup, the window shows the
   location of `hub-dir.txt`. Put the full path of a trusted Nerva installation
   on one line. Changes to that file take effect on retry. If you set
   `NERVA_DESKTOP_HUB_DIR`, it takes precedence. Restart the app after changing
   an environment variable.
2. If you run the service separately, start it on port 8080. External mode
   always waits for you to start it. Leave other applications running.
3. If the check fails, choose **Try again**. Each click starts one attempt.
   While it runs, the button disappears. Each wait for readiness lasts up to
   two minutes. Replacing a failed, previously owned service can take another
   wait. Close the startup window to quit.
4. When ready, the desktop opens the workspace, prepares floating chat and
   follows any pending accepted link. If the workspace itself failed to open,
   retry or restart the app.

For launches managed by the app, the setup panel shows the local log location.
Before launching again the app moves `hub.log` to `hub.previous.log`, replacing
the older copy. Save any evidence you need before further attempts. A failed
rotation prevents that launch. Logs can contain private information. The
startup window never displays their contents.

To check a build, use a disposable profile with the service stopped. Wait for
the failure screen, switch languages, start the service and retry. Confirm both
windows work, then quit. An independently started service should still answer.
Repeat with automatic startup and an installation that exits early. Correct
the installation and retry. Check the previous log and confirm the app stops
its own service on quit. Also try closing during the initial wait.

This covers startup in the native desktop shell. For a reply interrupted
after opening Chat, see [conversation recovery](../docs/chat-reconnect.md).

## Quick Entry (H179)

A global hotkey, `CommandOrControl+Shift+Space` by default, shows the floating chat with
the cursor in its composer, from any app; pressing it again while the chat is in front
hides it. Nothing is sent until you press Enter, through the chat's normal path.
`NERVA_DESKTOP_QUICK_ENTRY=Control+Alt+K` picks another accelerator and `=off` turns it
off. An accelerator needs CommandOrControl, Control, Alt or Super (Shift alone would
capture typing) and cannot use Escape. When another program already holds it, or on
Wayland (compositors do not grant global shortcuts), Quick Entry stays off and the app
says so on stderr; `desktop_capabilities` reports `globalShortcut` truthfully.

The system gives the accelerator to this app alone, so no page gets it while the app runs,
neither in its own windows nor in a browser. Keep it different from the
[talk key](../docs/VOICE.md#stop-phrases-tones-and-the-talk-key-h532), `Ctrl+Shift+M` by default.

## Decision notifications (H181)

The main HUD window watches the pending approvals it can already read with your
session (`GET /autonomy/approvals`, every 20 s) and asks the shell (`desktop_notify`)
to show a native notification for each new one, unless the HUD is already in front.
Requests are validated (one kind, a bounded id, one bounded line of text with no
control or bidi characters and no `<`, `>` or `&`, which freedesktop servers read as
markup) and shown once per approval, at most six a minute and at most eight waiting for
a click; the rest stay in the inbox. The notification **only opens** the
Decision Inbox: clicking it, or its single "Review in Nerva" (`Revizuiește în Nerva` in
Romanian) action on Linux, brings the
main window to `/v2/console/decision-inbox`, where you approve or deny on the normal
card through the hub's normal decision route. There is no approve or deny button on a
notification. macOS and Windows show the notification without a click route yet.
`NERVA_DESKTOP_NOTIFICATIONS=off` silences them.

## `nerva://` links (H183)

The installer registers the `nerva` scheme (Linux and a Windows dev build also register
it at runtime); a second launch hands its link to the running app (single instance).
Every link is untrusted input: ASCII only, at most 34 KB, one known target, only that
target's parameters, each validated. A link only opens a HUD page in the main window:

- `nerva://open/chat`, `nerva://open/decision-inbox`, `nerva://open/mcp`
- `nerva://mcp/install?name=<catalog name>` opens the MCP install card for a reviewed
  catalog entry;
- `nerva://mcp/install?name=<name>&config=<base64 JSON>` opens it for a vendor's server
  (the Cursor/Hermes `config=` shape, at most 32 KB).

The install card shows exactly what would run (command line or HTTPS endpoint, env,
secret names) and installs only after you tick "I have read what will run" and press
Install; the hub writes only the plan whose digest was shown. A link never installs,
connects or starts anything, and the shell never logs a link's contents.

## Use

Choose **Float chat** (`Conversație plutitoare`) in the main HUD or tray menu. The floating window is frameless,
resizable and requests always-on-top where supported. Drag **NERVA · CHAT** to move it,
drag the bottom-right corner to resize, or choose **Reset layout** (`Resetează poziția și mărimea`) to recover it.
**Hide chat** (`Ascunde conversația plutitoare`) and the native close action hide the window; the tray brings it back.
**Open in app** / **Open Nerva** (`Deschide Nerva`) focuses the normal Chat view. Main-window close also hides to tray;
choose **Quit Nerva** (`Închide Nerva`) in the tray or the normal application Quit command to exit. Tray menu items,
listening indicator titles/tooltips, and notification fallback strings initialize from `NERVA_LANG` / `LC_ALL` /
`LANG` and update live whenever the HUD switches between English and Romanian.

Both windows use the same origin, persistent webview data store, existing HUD token
storage, `/memory` and `/chat/stream`. There is no second backend or session ID.
On focus/handoff and after another window completes a turn, persisted history refreshes;
a pending refresh cannot replace a streaming turn. Hidden windows keep a running turn.
One window at a time writes in a conversation. **Options → Open chat in the floating window** in the main window
moves the open chat, with its running reply, to the floating window; the shell denies every other new window.
**Open in app** or **Bring back here** returns the chat, the reply and the text typed there. **Open in app**, like
**Open Nerva** in the tray, does so even when the main window shows another chat, unless that would lose unsent text
or work there: then the floating window is shown again and the main one says why. In a chat that was not moved,
unsent text stays in its own window. See [the chat guide](../docs/chat-reconnect.md#open-the-same-chat-in-another-window).

Layout (physical coordinates and size) is stored in `floating-geometry.json` inside
Tauri's application config directory. Every show/reset clamps against current monitor
work areas; corrupt files fall back to default dimensions, scaled for Retina/DPI.
No conversation or token is written to this layout file.

## Host build

Install Rust and the platform prerequisites for Tauri v2. The checked-in Cargo.lock
pins dependencies and the icon is reused from the existing mobile asset.

```sh
cd desktop/src-tauri
cargo test --jobs 2
cargo check --jobs 2
cargo run --jobs 2
# Optional installer packaging with the separately installed Tauri CLI:
cargo tauri build
```

Build the HUD after frontend edits with `npm --prefix frontend run build` from the
repository root. Its tracked output is served by the backend. A development build
uses Tauri's local devUrl classification; release uses the explicitly scoped HTTP
origin capability. Both independently check the exact HUD URL and expected window.
Only `desktop_action` (finite show/hide/reset/handoff/drag/resize),
`desktop_capabilities`, `desktop_listening` (a HUD window reports one of five
listening states — plus optional `lang` — for the tray; it cannot open or close a mic) and `desktop_notify`
(main window only; see above) are exposed; no generic filesystem, shell, navigation,
capture or accessibility commands are granted. The global-shortcut, deep-link and
single-instance plugins are driven from Rust only: the webview gets none of their
JavaScript APIs. New windows are refused. The main window allows
only registered HUD modes, console index and console panels; the floating window allows
only `/v2`, `/v2/`, `/v2/chat` and `/v2/chat/`. Assets and unknown `/v2/*` paths are refused.

**Listening indicator (H222).** The tray icon says whether Nerva is listening while the
HUD windows are hidden or unfocused: the loudest state any HUD window reports (the hub's
voice pipeline and satellites, from `GET /api/voice/listening/stream`, or that window's
own mic). An open mic shows a menu-bar title — `● listening` / `● ascultă` or
`○ wake word` / `○ cuvânt de trezire` — on macOS
(and next to the icon on Linux; Windows has no tray titles); the tooltip names the state
in English or Romanian on macOS and Windows (Linux trays have no tooltip). It depends on a
window that still runs. On the hub's own computer the hub shows a sign of its own, in front of
every window and with none of these open (`agents/core/voice/cue.py`).

**Background throttling (H182).** Both windows run with webview background throttling
off, so a hidden HUD keeps reading a streaming reply (macOS 14+ honours the policy).
`NERVA_DESKTOP_BACKGROUND_THROTTLING=throttle` or `=suspend` asks for it back.

The native allowlist is generated from the frontend route registries. After adding or
removing a mode/panel, run from the repository root (Node 22.6+):

```sh
node --experimental-strip-types frontend/scripts/generate-desktop-routes.mjs
node --experimental-strip-types frontend/scripts/generate-desktop-routes.mjs --check
```

Commit `desktop/src-tauri/hud-routes.json` with the route change. The frontend
`desktop-route-sync` test checks the entire allowlist against current registry entries;
Rust tests exercise the real `tauri::Url` guard for every path and both window labels.

## Support and remaining work

Host compilation and native UI validation were performed on macOS; Windows/Linux
packaging and physical monitor disconnect/reconnect remain unverified. One native
capability object identifies Cocoa, Win32, X11 or Wayland. Wayland placement and
topmost requests are explicitly unsupported; the compositor controls them. Other
platforms request topmost but cannot promise priority over exclusive fullscreen apps.
Transparency, native frost, click-through, game-overlay watching, move-to-pointer and
underlying-window context capture are not implemented. No new autostart or wake-word
service is installed.

G22 remaining work: a per-profile hub pool (one hub per `JARVIS_PROFILE`, LRU eviction,
idle reaper) and a WebSocket handshake probe (H171); a persisted Quick Entry setting in
the HUD instead of an environment variable (H179); notification click routes on macOS
and Windows, per-kind toggles, a completion sound and a test button in a Notifications
settings page (H181); a separate dev scheme (H183). `cargo test` and `cargo clippy`
ran on Linux with the WebKitGTK development packages. The `.deb` was installed and started on a
virtual X11 screen on 2026-12-27: it started its hub and opened the main window. The tray,
hotkey, notifications and scheme registration were not exercised on a desktop. H178 remains partial against the full
Hermes overlay surface, and this feature is intentionally desktop-only.
