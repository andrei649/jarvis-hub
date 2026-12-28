# Running Nerva as a Linux service (systemd)

`jarvis-hub.service` runs the hub under systemd so it starts on boot, restarts on
failure, and stops **gracefully** (SIGTERM → uvicorn drains in-flight requests
within `JARVIS_SHUTDOWN_TIMEOUT`, then exits — see H23.11). Logs go to the journal.

## Prerequisites

- Jarvis installed with its venv (`./install.sh` → `.venv/`), e.g. at `/opt/jarvis-hub`.
- A dedicated unprivileged user (recommended): `sudo useradd --system --home /var/lib/jarvis-hub --create-home jarvis`.

## Install

```bash
# 1. Edit the unit for your install: User/Group, WorkingDirectory, ExecStart path.
sudoedit /etc/systemd/system/jarvis-hub.service     # or cp from deploy/systemd/ first
sudo cp deploy/systemd/jarvis-hub.service /etc/systemd/system/

# 2. (optional) per-host overrides — tokens, JARVIS_HOME, off-loopback bind, etc.
sudo mkdir -p /etc/jarvis-hub
sudo cp deploy/systemd/jarvis-hub.env /etc/jarvis-hub/jarvis.env
sudoedit /etc/jarvis-hub/jarvis.env

# 3. ensure the data root, and the folder for the copy that "forget me" makes, are writable by the service user
sudo install -d -o jarvis -g jarvis /var/lib/jarvis-hub /var/lib/jarvis-hub-forget-archives

# 4. enable + start
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-hub
```

## Per-user service (no root): `nerva service install`

On a desktop or a single-user box the hub can run as a **systemd user unit** instead:

```bash
nerva service install --dry-run   # print the unit and the commands; write nothing
nerva service install --now       # ~/.config/systemd/user/jarvis-hub.service, enabled and started
loginctl enable-linger "$USER"    # keep it running after you log out
nerva service status              # how it and its hub fare, and why it keeps ending when it does
nerva service stop                # let the hub finish, then stop it; also: start, restart
nerva service list                # the services of all your profiles
nerva service show                # installed or not, and why the last runs ended
nerva service uninstall           # stop it and remove the file the install wrote
nerva service install --name nerva   # the same unit as nerva.service (see "Rename the services")
```

The unit runs this checkout's `serve.py` with the interpreter `nerva` runs under, as you,
with your data root. It does not restart on exit 78 (a refused configuration, or a crash
cycle, below). On macOS the
same verbs write a launchd agent (`~/Library/LaunchAgents/ai.nerva.hub.plist`, logs in the
data root's `logs/`), on Windows a task of the Task Scheduler
([`deploy/windows/README.md`](../windows/README.md)). `install` never replaces a file it did not write unless `--force`.

A named profile has a service of its own, on a port of its own:

```bash
nerva -p work service install --port 8081 --now    # jarvis-hub-work.service (macOS: ai.nerva.hub.work)
nerva -p work service status
```

It reads that profile's `.env` and nothing of your shell, and listens on this computer only. Remove it
before you rename or delete the profile; a service whose profile is gone ends with a message and is not
tried again.

`status` leaves with 0 when the hub is ready, 3 when the service is not installed or was stopped, and 1 for
anything else. A **restart loop** is named there, with the ending of each start and what to do: `stopped`
after five crashes (below), `crashing` while it is still tried again, or waiting for a port or a data folder
that something else holds. A service whose program cannot even be started leaves no record; then the count and
the exit status come from systemd, which tries it until you stop it. `nerva service start` watches the start and says how it went.

## Operate

```bash
systemctl status jarvis-hub
journalctl -u jarvis-hub -f          # live logs
sudo systemctl restart jarvis-hub
sudo systemctl stop jarvis-hub       # graceful: drains, then exits
nerva status                         # its service: line names systemd, the unit, pid and uptime
```

`nerva status` tells a hub this unit runs (`systemd — running as jarvis-hub.service`)
from one started by hand while the unit is installed (`… is installed but stopped; this
hub runs outside it`, or `… installed and active but not managing this hub` when the unit
runs another one). With no hub answering on this machine it still says whether the unit
is installed and stopped.

## Restore a backup

While the hub runs, restore on **Settings → Backup**, or as the service's account with its data folder, and accept the
card, with the number that the restore says in place of the 1. The hub restarts itself and systemd sees the same process
go on:

```bash
as_nerva() { sudo -H -u jarvis env JARVIS_HOME=/var/lib/jarvis-hub \
             /opt/jarvis-hub/.venv/bin/python /opt/jarvis-hub/scripts/nerva.py "$@"; }
as_nerva backup list
as_nerva backup restore ARCHIVE
as_nerva approvals accept 1
```

When the hub does not start any more, restore with both units stopped:

```bash
sudo systemctl stop jarvis-hub jarvis-runtime
as_nerva backup restore ARCHIVE --confirm RESTORE
sudo systemctl start jarvis-hub jarvis-runtime
```

If the env file sets `NERVA_ADMIN_TOKEN`, `NERVA_BACKUP_KEY` or `NERVA_KEY_DIR`, the function needs the same values
behind `env`. Every other step of the life of the service, beside the other ways to run Nerva:
[`docs/SERVICE_LIFECYCLE.md`](../../docs/SERVICE_LIFECYCLE.md).

## Rename the services

The units are called `jarvis-hub.service` and `jarvis-runtime.service`. Nothing requires another
name, and an update never renames them. If you want `nerva.service`, `nerva status` and `nerva service
show` / `uninstall` recognise it as well as the current one.

Both units work on the same data folder (`JARVIS_HOME=/var/lib/jarvis-hub`), so **stop, rename and
start them together**. Never copy a unit to its new name and leave the old one: that is two hubs,
or two runtime supervisors, on one data folder.

```bash
# 1. stop both and take them out of the boot
sudo systemctl disable --now jarvis-hub jarvis-runtime

# 2. rename both (move, do not copy)
sudo mv /etc/systemd/system/jarvis-hub.service /etc/systemd/system/nerva.service
sudo mv /etc/systemd/system/jarvis-runtime.service /etc/systemd/system/nerva-runtime.service

# 3. let each name the other name it must never run beside
sudo sed -i -E 's/^(Conflicts|After)=nerva\.service$/\1=jarvis-hub.service/' /etc/systemd/system/nerva.service
sudo sed -i -E 's/^(Conflicts|After)=nerva-runtime\.service$/\1=jarvis-runtime.service/' /etc/systemd/system/nerva-runtime.service

# 4. start both under the new names
sudo systemctl daemon-reload
sudo systemctl enable --now nerva nerva-runtime
nerva status                         # systemd — running as nerva.service
```

Leave out `jarvis-runtime` where you did not install it. If you changed a unit with
`systemctl edit`, move its folder too in step 2 (`jarvis-hub.service.d` to `nerva.service.d`,
`jarvis-runtime.service.d` to `nerva-runtime.service.d`). The data folder, `/etc/jarvis-hub` and the
service user keep their names: the units point at them. Afterwards read `nerva` for `jarvis-hub`
and `nerva-runtime` for `jarvis-runtime` in every `systemctl` and `journalctl` command of the
guides, and in your own monitors and scripts. To go back, do the same with the names swapped.

The per-user service is renamed by its own command: `nerva service uninstall`, then
`nerva service install --name nerva --now`. An install is refused while the hub is a service under the
other name, as a user or a system unit, and `--force` does not change that. If two are installed
anyway, `nerva status` says so, and the shipped units stop one when the other starts (systemd's
`Conflicts=`, between units of the same kind: a system unit cannot stop a user unit).

## Crashes

`Restart=on-failure` starts a hub that crashed again after 5 seconds (H089). An approved reply
the hub was delivering when it died is settled by its receipt, however long the hub was down:
sent if it provably had not left, marked done if it had, and failed, for you to decide, when
nobody can tell. Messages that reached the bot while the hub was down are caught up.

Every run records why it ended, in `lifecycle/` under the data root (H082): `nerva service
show` lists the last ones, and the hub names the previous one in the journal as it starts.
After two runs in a row that systemd started and that ended abnormally, the next starts wait
first: 30, 90 and 180 seconds, so a cause that passes by itself has time to pass. After five,
the next start stops with status 78 instead of crashing again, and prints the five causes.
Nothing is deleted. Fix the cause, then `sudo systemctl start jarvis-hub`: that start is let
through. A `systemctl stop`, a restart, or a run that lasted ten minutes ends the count.
A start that hangs until systemd gives up on it (`TimeoutStartSec=300`) counts as a crash:
its record says `its start timed out`. The hub cannot see who stopped it, so your own
`systemctl stop` more than four minutes into such a start is recorded the same way.

A port another program holds, a LAN or VPN address that is not up yet and a data root another
hub runs on are not crashes: systemd keeps trying every few seconds until the hub gets them,
and `nerva service show` lists those starts as one line with a count.

## Uninstall

```bash
sudo systemctl disable --now jarvis-hub
sudo rm /etc/systemd/system/jarvis-hub.service
sudo rm -rf /etc/jarvis-hub
sudo systemctl daemon-reload
```

This removes the service registration only — it does not touch `/var/lib/jarvis-hub`
(or wherever you pointed `JARVIS_HOME`), the copy of a forget in
`/var/lib/jarvis-hub-forget-archives`, the dedicated service user, or the install
directory's `.venv/`. For those: `./uninstall.sh` (software footprint; add `--purge-data`
to also erase your data) from the install directory, then remove the directory itself and
`sudo userdel jarvis` if you created the dedicated user.

## Health checks

The hub exposes machine-facing probes (H23.11) a monitor can poll:

- `GET /healthz` → `200` while the process serves (liveness).
- `GET /readyz`  → `200` once the orchestrator + agents are loaded, `503` while starting.

The unit is `Type=notify` (H283): the hub sends `READY=1` to systemd once its port is
bound and the orchestrator and its agents are loaded (the moment `/readyz` answers
200), so `systemctl start jarvis-hub` returns when it can serve, and units ordered
`After=jarvis-hub.service` wait for that; a bind that fails is never announced. It feeds
systemd's watchdog (`WatchdogSec=60`) with `WATCHDOG=1` every 30 s from its event loop:
if the loop hangs, the pings stop and systemd restarts the hub (`Restart=on-failure`).
On stop it sends `STOPPING=1` before draining. `systemctl status jarvis-hub` shows its
`STATUS=` line. `serve.py` (the unit's `ExecStart`) speaks the protocol; a raw
`uvicorn agents.web:app` does not, so keep `serve.py` in a `Type=notify` unit. Outside
systemd (no `NOTIFY_SOCKET`) none of this runs.

For a monitor outside systemd, the probes still work:

```bash
curl -fsS http://127.0.0.1:8080/readyz >/dev/null || systemctl restart jarvis-hub
```

To tell the model about the machine it runs on (a proxy, how credentials are handled
here, where the shared drives are), set `JARVIS_ENVIRONMENT_HINT` in the env file, in
double quotes, with `\n` for a line break (a quoted value may also span real lines).
Unquoted, systemd drops the backslash and the hub receives a plain `n`. It is given to
every agent as a description of the machine, not as instructions, at most 2,000
characters; `nerva prompt-size`, run with the same variable, counts it.

Nerva also detects that this unit supervises it (`NOTIFY_SOCKET`, and journal logging when
`JOURNAL_STREAM` names its own stderr, as systemd documents) and tells the model so in one
line of its own, before the hint and never under it; the HUD's host readiness card shows
the same facts (`GET /api/host/probe`, `identity`). On a bare host run by hand there is
nothing to say and no line is added. A `NOTIFY_SOCKET` that is not an absolute path or an
`@name` (what `sd_notify` can send to) does not count as supervision.

### Host-detection knobs (H283)

Set in `/etc/jarvis-hub/jarvis.env` (or the container environment); all optional, read
once at start.

| Variable | Effect |
|---|---|
| `JARVIS_ENVIRONMENT_HINT` | Your description of the machine, given to every agent (see above). |
| `JARVIS_CONTAINER` | Override container detection. A kind (`docker`, `podman`, `kubernetes`, `lxc`, `containerd`, `nspawn`) names it; `1`/`true`/`yes`/`on` says "some container"; `none`, `0`, `false`, `no`, `off`, `disable` or `disabled` says "not a container" (the model, the skill gates and the doctor's container-storage check all drop it). Any other word is ignored and the marker files decide. `/run/systemd/container` and `$container` count only when they name a container manager; `wsl` there is the WSL fact (not a container) and `proot` is neither. |
| `JARVIS_MACHINE_ID` | Your own machine name, used instead of `/etc/machine-id`. Only a keyed hash prefix is ever shown (HUD, probe); never the value, never the model. |

The `S6_VERSION` and `S6_CMD_ARG0` variables that s6-overlay's init exports make Nerva
report `s6`; there is no Nerva variable to set for that.

## Safe mode

To start without the owner's customizations (H275: skills that did not ship, saved MCP
servers, persona and heartbeat overlays, scheduled jobs, plugins and the rest), set
`JARVIS_SAFE_MODE=1` in `/etc/jarvis-hub/jarvis.env` and restart **both** units:

```bash
sudo systemctl restart jarvis-hub jarvis-runtime
```

Both units read that env file, and both need it: `jarvis-runtime` runs the heartbeats,
the owner jobs and the agents on the same data root as the hub, so a hub in safe mode
beside a normal runtime still fires them. `--safe-mode` on `serve.py`,
`scripts/runtime_supervisor.py` or `scripts/coordinator.py` sets the same variable for
that one process only. To leave safe mode, remove the line and restart both again.

## Notes

- The unit is **hardened** (`ProtectSystem=strict`, `NoNewPrivileges`, restricted
  address families, etc.). If you relocate `JARVIS_HOME`, add it to `ReadWritePaths=`.
- Default bind is loopback. To expose it, set `JARVIS_HOST` **and** provide an auth
  token (or `JARVIS_ALLOW_INSECURE_BIND=1`) — otherwise the app refuses to boot
  (fail-closed, H23.11). Prefer a reverse proxy (TLS) over a raw off-loopback bind.
