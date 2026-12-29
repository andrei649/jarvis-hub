# Nerva — Upgrade Guide

> How to move to a newer version safely, and what to watch per release. See
> [`COMPATIBILITY.md`](COMPATIBILITY.md) for the SemVer contract + supported-version window
> and [`RELEASE.md`](RELEASE.md) for how releases are built/verified.

## Before you upgrade

Only the **latest minor line** gets fixes — upgrade forward rather than back-patching. A version `0.x`
could change anything between minor versions; from 1.0 on, [what a version promises](COMPATIBILITY.md)
says what may change. Read the version notes below before a minor bump.

## How to upgrade

**Windows (no terminal):** close Nerva and double-click **`UPDATE.bat`**. It repairs what an
earlier update left damaged, backs up the data, moves to the newest commit of the branch you
follow, installs the pinned packages, and starts the new version once on a temporary data folder.
If that fails, the version before it comes back. Then start Nerva with `START.bat`: that start
checks the new version on your data and goes back by itself if it does not come up.

- Changes of yours to the code stop the update, and it names the files. `UPDATE.bat stash` sets
  them aside in git first and prints the command that brings them back. Files git does not track
  stay where they are.
- `UPDATE.bat check` only says what is damaged, `UPDATE.bat repair` only repairs, and
  `UPDATE.bat test` runs the test suite after the update.
- With no signing key pinned (below), it takes the newest commit without checking a signature, as
  `git pull` does, and says so. With one pinned, an unsigned commit is refused.

**macOS and Linux:** the same program is `python3 scripts/update_repair.py --update`. Apple Silicon
(M-series) is supported. On macOS, CI runs only the parts that touch the system itself; the rest is
checked by the community, and a report from a real run on an M-series Mac is still wanted.

**Any OS (manual):**
```bash
# 1. (recommended) back up first — see below
git pull                                   # or download the release bundle (RELEASE.md)
source .venv/bin/activate                  # Windows: .venv\Scripts\activate
pip install -r requirements-beta.txt       # refresh dependencies
python -m pytest                           # optional: confirm green before relying on it
# 2. restart the server (see "Restart" below)
```

From a **release bundle** instead of git: [below](#from-a-release-archive).

**From Nerva itself (git checkouts, H624):** pin trust once, then plan, apply, and roll back.

```bash
nerva update trust --ssh-key ~/.ssh/release_signing.pub   # or --gpg-key key.asc --fingerprint <FPR>, or --pin <commit>
nerva update plan                                         # commits, files, lock, migrations, version from → to
nerva update apply                                        # queues an approval card; accept it in the approval queue
nerva update status                                       # trust, the update in flight, the receipts
nerva update rollback                                     # queues a card that returns to the commit before the last update
nerva update channel set origin/beta                      # queues a card: take updates from another branch (clear: back again)
```

- **Trust.** Nerva applies only a commit (or a tag pointing at it) whose signature verifies against
  the keys you pinned, or the one commit you pinned. SSH keys go into Nerva's own allowed-signers
  file and OpenPGP keys into a dedicated keyring, both under `<data root>/update/`; your global
  git and gpg configuration is not used, and the repository's own git config cannot choose the
  program that verifies. With no trust pinned every apply is refused. Changing trust is itself an
  approval card at the irreversible tier. A signed tag must carry its own name: a tag object
  re-pointed under another tag name is refused. The trust and the receipts under
  `<data root>/update/` are live state a backup restore never replaces (an older archive's copy is
  ignored); re-pin trust through its own card.
- **Update channel.** Updates come from the branch the checkout follows. To follow another branch of
  a remote the checkout knows, ask for it with `nerva update channel set <remote>/<branch>` or in
  Settings → Restart and update; it is an approval card. From then on "check now", the plan, the update
  from the approval card and `UPDATE.bat` all look at that branch. The choice is
  `<data root>/update/channel.json`, outside the code: an update, a rollback and a backup restore
  keep it. It does not change what is trusted, and the checkout stays on its own branch and is only
  moved forward. While your version has commits the chosen branch does not contain, no update is
  offered and nothing is reset. In a clone that does not hold the whole history, Nerva says that the
  number of commits behind is unknown instead of guessing it. `nerva update channel` shows the
  choice, `clear` takes it back.
- **Apply.** After you accept the card: HEAD, the target and its signature are re-checked, a full
  backup is created and verified, a receipt is written (`<data root>/update/receipts.jsonl`), the
  checkout is fast-forwarded to the verified sha (never a merge), `requirements-beta.lock` is
  installed with `--require-hashes --only-binary :all: --no-deps` if it changed (wheels only, so
  no package build script runs; a lock line with any pip option other than `--hash`, such as
  `--no-binary`, `--no-build-isolation`, `--index-url`, `-e`, or a direct URL, refuses the update —
  what still runs is the installed code itself, including any `.pth` file a wheel ships), and
  Nerva restarts. HEAD and the tree are re-read right before the fast-forward: a checkout that
  moved while the backup ran is not updated. Schema migrations run as each store opens.
  The log is shown live in Settings → Restart and update and on the Projects page, above the
  sessions, installer output included. It goes on after the restart until the update is verified
  or rolled back; the receipt keeps it, with the last 20 lines of each install. It then says which
  version runs and offers to reload the page. The pages of Nerva are part of the code: they change
  with the update and go back with a rollback. How it ended is also in the intent log, with
  the commit it left and the commit it went to.
- **Check after restart.** The restarted hub polls its own `/readyz` and checks it booted from the
  target commit and reports the target's version (`JARVIS_UPDATE_VERIFY_SECONDS`, default 180).
  The probe goes straight to loopback, never through `HTTP_PROXY`.
  If not, it returns to the previous commit, reinstalls the previous lock if it had changed and
  removes the packages the new lock added, stages the pre-update backup for restore when a
  migration may have run, and restarts. If the
  new code cannot start at all, `serve.py` does the same after `JARVIS_UPDATE_MAX_BOOTS`
  (default 3) failed starts. A rollback whose dependency reinstall fails (or whose backup could
  not be staged) ends **`rollback_incomplete`**, never `rolled_back`, and the receipt's
  `action_needed` names the exact command to run.
- **Possible migrations.** The plan and the card list every changed file that may migrate data:
  a migration-shaped name, a changed `.sql`, or a changed Python file under `agents/` whose
  contents (read from the target commit) hold `ALTER TABLE`/`CREATE TABLE`/`CREATE INDEX`,
  `user_version`, a schema-version constant, a migrations list or an SQLite connect — the stores
  declare their migrations inline. When the scan cannot run, a migration is assumed. The card
  says "none expected" only when no store code changed.
- **What the automatic rollback cannot do.** It runs in the release it rolls back from. A release
  whose `serve.py`, or whose `agents/core/hub_update_apply.py` and its imports, break before the
  boot guard runs cannot roll itself back through that module: `serve.py` then counts the boots
  with the standard library and, past `JARVIS_UPDATE_MAX_BOOTS`, runs `git reset --keep <from>`
  (no data restore, no dependency reinstall; the receipt ends `rollback_incomplete` when either was
  needed). When even `serve.py` does not run: stop Nerva and run
  `nerva update rollback --offline --yes`; if that does not import either, run
  `git reset --keep <from>` in the checkout (the receipt's `from`), reinstall
  `requirements-beta.lock`, and restore the pre-update backup if a migration ran.
  `nerva update status` shows this as `auto_rollback_limits`.
- **One at a time.** An update, a rollback and a repair hold a lock on the checkout
  (`nerva-update.lock` in its git folder) from before the backup until they are done. Another
  profile's hub, or a command at this computer, runs the same files: it is refused
  (`update_in_progress`) with the process that holds the lock and since when, and a Nerva that is
  started meanwhile does not start. The system frees the lock when that process ends, so there is no
  lock file to delete. While the update of one profile has not ended, no other profile can update: start
  that profile once, or, when its update was cut off, repair it. A repository sync does not pull
  while the lock is held. `nerva update rollback --offline`, `apply --offline`
  and `repair` also keep any hub from starting on this data until they have finished.
- **Proof of the restart.** The receipt records which process asked for the restart and when, which
  service manager runs Nerva, which process started in its place and from which commit, and when it
  answered ready. A restart on macOS and Linux keeps the process number, so every start has an
  identifier of its own. `nerva update status` and Settings → Restart and update show it, and say "no new process
  has answered yet" until one has. After a rollback the record names the start and its commit; it
  does not wait for ready.
- **Dirty tree.** Uncommitted changes refuse the update; `nerva update apply --stash` stashes them
  first (never discards them), and the receipt names the stash and the command that brings them back.
- **Requirements.** The hub must be able to restart itself (started by `serve.py`, a service with
  the restart marker) so the new code can be checked; containers update by image.
- **Not done by the updater:** rebuilding the HUD when a version changes `frontend/` and does not
  carry the built pages (the plan says so), the desktop shell (it shows the pages of the hub, and is
  installed on its own), release archives (above), and binding trust to a branch or tag
  pattern the owner pins (any trusted commit that fast-forwards HEAD is accepted).

### From a release archive

A copy that was unpacked from an archive has no history, so nothing can move it forward and Nerva
says so. The new version is unpacked over it. `python scripts/doctor.py` prints these commands with
your folder in them:

1. Stop Nerva, and make a backup (Settings → Backup).
2. Download `jarvis-<version>.tar.gz` (Windows: `.zip`) and `SHA256SUMS` from the
   [releases](OFFICIAL_SOURCES.md) and check them (`sha256sum -c SHA256SUMS`, and `gpg --verify` if
   signed, see [RELEASE.md](RELEASE.md)).
3. Unpack it over the folder:
   ```bash
   tar -xzf jarvis-<version>.tar.gz --strip-components=1 -C ~/nerva
   ```
   ```bat
   tar -xf jarvis-<version>.zip --strip-components=1 -C "C:\nerva"
   ```
4. Run the installer again: `./install.sh --no-start` or `INSTALL.bat --no-start`.

Your data (`memory_logs/`), `.env` and `.venv` are not in the archive and stay. Files of the program
that you changed yourself are replaced, and files that the new version no longer has stay behind.

### When an update was cut off (H624, H695)

The computer went off, the window was closed, or Nerva was killed while an update ran. **Start
Nerva again.** The start sees the update that did not finish, and before it loads anything else it
goes back to the version you had:

- the files git had half written go back to that version. Only what git itself wrote is replaced;
  a file you changed after the cut is kept and named in the log;
- your changes that the update had set aside come back into the files. If you changed other files
  since, they stay in `git stash list` and the receipt names them;
- the packages of the previous lock are installed again, the ones pip was cut off in included;
- your data stays as it is. The new version had not run on it, so there is nothing to restore.

The receipt then says `cut off while …` with the step: backing up, setting your changes aside,
writing the new files, installing packages, getting ready to restart, or going back to the previous
version. `nerva update status` and Settings → Restart and update show it. The update can be asked for
again.

If Nerva does not start at all, stop it and run the repair by hand. It works when Nerva's own
modules, its packages, pip or the whole `.venv` are damaged:

```bash
python3 scripts/update_repair.py --check     # name each damaged part, change nothing
python3 scripts/update_repair.py             # put it right     (Windows: UPDATE.bat repair)
nerva update repair                          # the same, while the command line still works
```

| Part | What the repair does |
| --- | --- |
| git | uses another git of this computer when the one on the PATH does not start; when there is none, says where to get one |
| environment | makes a new `.venv` when its Python does not start, and keeps the old one as `.venv.damaged-<time>` (as big as a whole install: delete it when you like, an uninstall removes it); puts a missing pip back |
| update | goes back from an update that was cut off, as above |
| files | puts back code files that are empty or cut short; `--files` also puts back missing ones |
| packages | installs what differs from the pinned lock, and again what has lost files |

It refuses while a hub runs, for this profile or another one. Three things stay with you: a
checkout you moved yourself after the cut is left as it is, a git lock file the update did not make
is named and not removed, and packages that have to be downloaded need the network. Behind a proxy
that only Nerva was told of (`NERVA_PROXY`, or its `.env` file), the repair may stop and give you the install command to run yourself
([PROXY.md](PROXY.md), "While Nerva is being repaired"). While the
emergency stop is on, the start does not go back by itself; the repair by hand does.

## Database migrations — automatic

Schema migrations apply **automatically** on first run after an upgrade: each local store
runs its own versioned migrations (the H23.7 framework) when it opens its database. There
is **no manual migration step**. Migrations are forward-only.

## Back up before upgrading (recommended)

Take a snapshot first so you can roll back: `POST /api/admin/backup` (encrypted
to `.tar.gz.enc`; keep a copy of the key its answer names). Because migrations are forward-only, a backup is your rollback path if a
new minor doesn't suit you.

## Restart

Stop the running server and start the new one. Shutdown is **graceful** (H23.11): `SIGTERM`
/ `systemctl stop` / closing the `START.bat` window drains in-flight requests and flushes
checkpoints before exiting, bounded by `JARVIS_SHUTDOWN_TIMEOUT`.

### Restart from the HUD: the control gate and the live log (H160)

Settings → Restart and update → **restart…** restarts a hub that `serve.py` started. The request
is the owner's (admin, same origin, confirmed) and still crosses the control gate as a
`host.control` action, whether or not `JARVIS_ACTION_KERNEL` is on:

- approval mode *auto*: the restart is allowed, recorded in the intent log, and starts at once;
- approval mode *ask* or *off*: nothing restarts yet. The restart is an approval card
  ("Restart Nerva"); accept it and the hub restarts once, at the next pass over accepted tasks
  (every minute by default; the night shift, when you turned it on, holds it until its window
  ends). Asking again shows the same card;
- a denial, or a gate that cannot decide, refuses the restart and says why. Restart Nerva the
  way it was started, or change what the reason names. With `JARVIS_ACTION_KERNEL` off, a hub
  whose approval policy did not load relies on your confirmation and the stops alone.

The log is live in the same panel and on the Projects page, above the sessions
(`GET /api/admin/ops/actions/stream`, admin only). The connection ends when the hub stops; the
page keeps the lines, connects again, and the hub that starts goes on with the same log. The
restart is finished when `/readyz` answers ready. If that takes longer than 3 minutes, or the
start comes more than 10 minutes after the stop, the log ends with "did not succeed" and the
reason. If Nerva itself was stopped in the middle of an update, the log of the next start says
at which step, and that nothing is running. The last log is kept for 15 minutes, and only the
last 200 lines of a long one.

### Restart from the HUD while a stop is engaged (H084)

Settings → Restart and update restarts a hub that `serve.py` started. While a stop is engaged
it does not: the panel says **not restarted** and names the stop. These are the stops that
also hold a `/restart` approval card from chat:

- the emergency stop: `/pause` in chat, `nerva estop engage`, or "Pause new autonomous
  work…" in Admin;
- the kill switch, when it halts every agent ("Stop all agents") or the owner's actions. A
  halt of one other agent does not hold a restart.

A stop that cannot be read counts as engaged. A hub that has no live kill switch (it is
still starting, or that part did not load) reads the kill switch's file (`kill_switch.json`
in the data root) instead: a missing file is no halt, and a file that cannot be read or is
damaged holds the restart. The stops are read again just before the hub
stops, so a stop engaged in the half second after the panel accepted the restart still
holds it: the hub keeps running, and the action's log
(`GET /api/admin/ops/actions/<id>`) says `not restarted`. There are two ways forward:

1. Restart Nerva the way it was started (the service manager, `START.bat`,
   `python serve.py`). The stop is still engaged after that restart.
2. Lift the stop, then restart from the HUD. The emergency stop: `/resume` in chat,
   `nerva estop resume`, or "Resume autonomy" in Admin. The kill switch: resume in
   Trust › Emergency stop. Work that the stop was holding runs again once it is lifted.

Each refusal is written to the audit log (`ops_restart_refused`).

### Updates, rollbacks and skill reloads while a stop is engaged (H084)

The same two stops, read the same way, hold the rest of the hub's maintenance:

- **A new request** (`/update` or `/restart` in chat, `nerva update apply`, `nerva update
  rollback`, the buttons in Settings → Restart and update) queues no approval card. The answer
  names the stop.
- **An approved card** waits while the stop is on. If the stop is engaged as the card runs,
  the update or rollback refuses before its first change. An update reads the stops again
  before each later step; caught there, it returns the checkout to the commit the hub is
  running and does not restart. A rollback reads them before its first change and before the
  restart, not in between: once the checkout has moved back it still reinstalls the previous
  packages and stages the data restore, so old code is never left on new packages, and then
  it does not restart. The automatic rollback below does the same.
- **The automatic rollback** after a failed update moves nothing: no checkout, no packages, no
  data restore, no restart. The update stays in progress, and `nerva update status`,
  `/update status` and the panel say that its rollback is held. Nerva keeps checking. If it
  becomes ready, the update is verified. If it still fails once the stop is lifted, it rolls
  back then. The same holds for the rollback at the start of a hub that does not come up: the
  first start after the stop is lifted does it. That start reads the stops from their files,
  without loading the new release, so a release that cannot be imported is still rolled back
  when no stop is engaged.
- **`/reload_skills` and `/reload_mcp`** leave the live skills and servers as they are, and
  the answer names the stop. A stop engaged while `/reload_mcp confirm` is already changing
  servers ends the reload there; the answer says that some servers may have changed.
- **An approved backup restore** may be staged, but the hub does not restart itself to apply it.

A stop that cannot be read counts as engaged. If the kill switch's own file is damaged, engage
the kill switch and resume it once in Trust, Emergency stop: that writes the file again.

`/pause off`, `/resume` and `/update status` always work. If the new code does not start and a
stop is engaged, no hub is there to lift it: stop the service and run `nerva update rollback
--offline --yes`. A person at the machine runs that command, so a stop does not hold it. It
restarts nothing and leaves the stop engaged. Then start Nerva again.

## Rollback

After an update made by Nerva: `nerva update rollback` (an approval card; `--restore-data yes|no`
chooses whether the pre-update backup is restored — by default only when a migration may have
run), or with the hub stopped `nerva update rollback --offline --yes`.

By hand:

1. Restore the pre-upgrade **backup** (covers data + settings at rest).
2. Check out the previous **git tag** / unpack the previous **release bundle**.
3. Reinstall deps for that version and restart.

## Version notes

Per-release notes for notable or breaking changes. The authoritative roadmap is the
**[version roadmap](../BACKLOG.md#version-roadmap)**; GitHub Releases carry
auto-generated changelogs.

| Version line | Notes |
| --- | --- |
| `0.x` (current) | Active pre-1.0 development. Minor bumps may change internal surfaces; data migrations are automatic and forward-only. No action needed beyond the steps above. |

*(As 1.0 nears, breaking changes between minors will be called out here explicitly.)*

### Company mode: runs in flight when you upgrade (H464c/H464d)

Only relevant if you turned company mode on (`JARVIS_COMPANY_MODE`). From this
version a work run is tied to the exact plan you approved: it records that plan's
fingerprint when it opens, and every sweep checks the plan against it. A run that
was already open before the upgrade has no such record, so it cannot prove its plan
is still the one you approved. **On its first sweep after the upgrade it stops, once,
and does nothing else** — no step is taken and nothing is queued. The company brief
and the HUD show it as *"stopped — it was opened before this version tied a run to
the plan you approved; approve the goal again to run it"* (the stored reason is
`plan not bound to its approval: no_approved_fingerprint`). To carry on, approve the
goal again from the inbox; the new run starts its checklist from the top. Finished
runs are not touched, and the ledger's schema upgrades itself (work_runs migration
v5).

**Rolling back** the code over an upgraded database is not supported this way:
older code reads every run opened by this version as tampered (its record carries a
field the older fingerprint does not cover), which is the safe direction but makes
those runs unusable. Restore the pre-upgrade backup instead, as described under
[Rollback](#rollback).
