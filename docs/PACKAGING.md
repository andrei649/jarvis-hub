# Packaging — the Nerva executable & the owner's data folder

> How the repo becomes an installable app, and where a packaged install keeps
> the owner's personal state. Build tooling: `packaging/nerva.spec` +
> `scripts/build_exe.py` + `packaging/windows/install.ps1`.
>
> Installing **from source** is a different, one-step path — `install.sh` /
> `INSTALL.bat` → `scripts/bootstrap.py`, with `scripts/doctor.py` as the check-up:
> see [`INSTALL.md`](INSTALL.md). This page is only about the packaged executable.

## The two-folder model

A packaged install strictly separates **the app** (replaceable) from **your
data** (yours, survives upgrades/uninstalls):

| Folder | Contents | Lifecycle |
|---|---|---|
| install dir (e.g. `%LOCALAPPDATA%\Programs\Nerva`) | the executable + bundled read-only content: HUD assets, `agents.yaml`, SOUL/HEARTBEAT *templates*, bundled skills | replaced wholesale on upgrade; delete = uninstall |
| **`~/Documents/Nerva`** (the *user data home*) | `README.md` · `.env` (secrets/config) · `memory/` (every runtime store: settings.db, checkpoints, audit, autonomy, embeddings) · `skills/` (user-installed/generated) · `souls/<id>/SOUL.local.md` + `HEARTBEAT.local.md` (personal persona overlays) | created on first run; **never** touched by install/upgrade/uninstall; backup = copy the folder (a backup made by Nerva holds `memory/` only) |

Which setting, key and persona file is in which of the two, who writes it and when the hub
reads it: [`CONFIGURATION.md`](CONFIGURATION.md) (`nerva config map`).

Resolution lives in `agents/core/paths.py`:

- `user_home()` — `$JARVIS_USER_HOME` → that path; frozen executable → `~/Documents/Nerva`; plain dev checkout → `None` (everything below is inert, dev behavior unchanged).
- `data_root()` — `$JARVIS_HOME`/`$JARVIS_MEMORY_DIR` (unchanged, always win) → `<user home>/memory` when a user home is active → `<repo>/memory_logs` dev default.
- `app_root()` — `$JARVIS_APP_ROOT` → PyInstaller bundle dir (`sys._MEIPASS`) when frozen → repo root. Anchors every formerly CWD-relative read (skills, souls, heartbeats, `agents.yaml`), so the app runs from any working directory.
- `ensure_user_home()` — idempotent first-run scaffold (folders + README + `.env` copied from `.env.example`); runs at boot in `web.py`'s lifespan and in `serve.py`.

Precedence for personal content when a user home is active:

- **Skills:** bundled `skills/` load first, then `<home>/skills` — a same-named user skill wins. New generated/marketplace-installed skills are written to `<home>/skills` (they're personal content). CDX-8 quarantine, signing, and contracts apply identically in both roots.
- **Souls/heartbeats:** `<home>/souls/<id>/SOUL.local.md` → repo-local `SOUL.local.md` → shipped `SOUL.md` template (same for `HEARTBEAT.local.md`).
- **`.env`:** repo `.env` (dev) loads first and keeps precedence; `<home>/.env` fills unset keys — in a packaged install there is no repo `.env`, so the Documents copy is the config source.

## Building

One-folder (onedir) build — startup stays instant and bundled files remain
real, debuggable paths. PyInstaller does **not** cross-compile: build on the
OS you're shipping for (the Windows exe is built on the Windows box —
`docs/OWNER_TASKS.md`).

```bash
pip install -r requirements-beta.txt pyinstaller
python scripts/build_exe.py          # build + boot smoke test
python scripts/build_exe.py --no-smoke
```

The smoke test boots the built binary with an isolated temp
`JARVIS_USER_HOME`, polls `/readyz`, and verifies the first-run scaffold —
proving the bundle actually starts, not just that PyInstaller exited 0.

Output: `dist/nerva/` — the whole folder is the app (`nerva[.exe]` +
`_internal/`). Zip it, or on Windows run the installer:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\install.ps1 -Launch
```

which copies it to `%LOCALAPPDATA%\Programs\Nerva` (no admin needed), adds a
Start Menu shortcut and — with `-Launch` — starts `nerva.exe` and opens the
Command Center (`http://127.0.0.1:8080/v2`) once `/readyz` answers (`-NoBrowser`
to skip the browser). The bind stays loopback; a phone or second device is the
token-gated decision in [`PHONE_ACCESS.md`](PHONE_ACCESS.md). Frontend note: the HUD ships pre-built (`agents/web/v2`
is committed), so no Node toolchain is needed at package time.

## What deliberately does NOT ship

- `*.local.md` personal overlays (excluded by the spec even if present in the build checkout), `.env`, `memory_logs/` — personal data never enters a bundle.
- `tests/`, `worldview/`, `mobile/`, `frontend/` sources, dev requirements.
- Optional heavy deps (torch / faster-whisper / wake word) — same opt-in installs as the dev checkout; the packaged app degrades gracefully exactly like `serve.py` does.

## Upgrading / uninstalling

- **Upgrade:** rebuild, re-run the installer — it replaces the app folder; `Documents/Nerva` is untouched.
- **Uninstall:** delete the install folder (+ shortcut). Your data stays in `Documents/Nerva`.
- **Full reset:** stop Nerva, delete `Documents/Nerva/memory`.

## Switching to a source checkout

A source checkout can read the data folder of the packaged app, so the move is a copy. Use a
checkout of the same version or a newer one, because a newer Nerva may have changed the databases.

1. Stop Nerva, then copy the whole folder (`~/Documents/Nerva`). Keep the original until the copy works.
   On another computer also copy `~/.config/jarvis` (or `JARVIS_KEY_DIR`). It holds keys that Nerva keeps
   apart from the data: without them older backups may not open and the audit log's seal may not verify.
2. Install the checkout as in [`INSTALL.md`](INSTALL.md), without starting it: `./install.sh --no-start`,
   or answer no when `INSTALL.bat` asks.
3. Start it with `JARVIS_USER_HOME` set to the copy:

   ```bash
   JARVIS_USER_HOME="$HOME/nerva-copy" ./start.sh
   ```
   ```bat
   set "JARVIS_USER_HOME=C:\nerva-copy"
   START.bat
   ```
4. Compare a conversation, a saved file, the model provider and one of your skills with the original.

Two things on the source side win over the copy. A `.env` in the checkout wins over the copied one,
variable by variable and even when its line is empty, as most lines of `.env.example` are, so move the
values you need and remove the rest. `JARVIS_HOME` or
`JARVIS_MEMORY_DIR` in the environment replaces the copied `memory/`.

**A backup made by Nerva is not enough for this move.** `nerva backup create` and the Backup panel save
`memory/` only: conversations, saved files and settings, the choice of provider included. They leave out:

- `.env`, with the provider keys you wrote there. The restored Nerva names the provider but has no key for
  it. The keys you saved in the Integrations panel are in `memory/` and come along. If your `.env` sets
  `JARVIS_SECRET_KEY`, they open only with that same value.
- `skills/`, the skills you installed or Nerva wrote.
- `souls/`, your versions of the personas.
- `memory-profiles/`, your other profiles, when you made any. Each one has its own backups.

If a backup is all you have, restore it into a new empty folder ([how](backup-rehearsal.md#rehearse-offline)),
start the checkout with `JARVIS_HOME` set to that folder, and enter the missing keys again.

## Recovering a lost admin token

A packaged install ships only the app, not the Python that runs
`scripts/token_recover.py`. If a `JARVIS_ADMIN_TOKEN` you still hold works, there is nothing
to recover: use it. Otherwise, with the app stopped:

Every setting has two spellings since 2026-11-10: `NERVA_ADMIN_TOKEN` is the same setting as
`JARVIS_ADMIN_TOKEN`, and a `.env` made by a new install uses the `NERVA_` spelling. Wherever
these steps name a `JARVIS_…` setting, look for **both** spellings.

1. **First** remove every `JARVIS_ADMIN_TOKEN` and `JARVIS_USER_TOKEN` — and every
   `NERVA_ADMIN_TOKEN` and `NERVA_USER_TOKEN` — from **both** places the
   app reads them: the data home's `.env` (`~/Documents/Nerva/.env` by default,
   `<JARVIS_USER_HOME>/.env` when the data folder is moved) and the environment the app
   starts from (a wrapper script, a shortcut, a service definition; PHONE_ACCESS puts the
   phone's token there). The file removed in step 2 is also what records that those tokens
   were rotated away or revoked: without it a token left in either place, such as a lost
   phone's, works again (review-H273h m2, review-H273i m1).
2. If the app is bound to the network (`JARVIS_HOST=0.0.0.0` for phones), unset `JARVIS_HOST`
   (and `NERVA_HOST`) for now: with no token left, the app refuses to start on a network bind, by design.
3. Remove `security/tokens.db` under the data root: `~/Documents/Nerva/memory/security/tokens.db`
   by default, `<JARVIS_USER_HOME>/memory/security/tokens.db` when the data folder is moved,
   `$JARVIS_HOME/security/tokens.db` when `JARVIS_HOME` is set, and
   `$JARVIS_MEMORY_DIR/security/tokens.db` when `JARVIS_MEMORY_DIR` is (see Relocating data).
4. Start the app. On this machine it trusts the caller again, as on a fresh install, until a
   new admin token is minted from the HUD. Every issued user token went with the file: mint
   the phones' tokens again, put the new ones where step 1 took the old ones from, then set
   `JARVIS_HOST` back and restart.

## Relocating data

Set in the app's environment (or a wrapper script): `JARVIS_USER_HOME` moves
the whole data folder; `JARVIS_HOME` moves only the runtime stores (legacy,
still honored and always wins for `data_root()`).
