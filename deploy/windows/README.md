# Running Nerva as a Windows service

There are two ways. **For yourself, without an administrator:** `nerva service install --now` makes a task of the
Task Scheduler, `JarvisHub`, that starts the hub when you sign in. **For the whole computer:** the NSSM service
below, which starts with Windows, before anybody signs in. Use one of them: the first refuses while the second is
installed, since two could start two hubs on one data folder.

## The task: `nerva service`

```powershell
nerva service install --dry-run     # print the task; make nothing
nerva service install --now         # make it and start the hub
nerva service status                # how it and its hub fare, and why it keeps ending when it does
nerva service stop                  # let the hub finish, then stop it; also: start, restart
nerva service uninstall             # stop it and remove the task
nerva -p work service install --port 8081 --now     # a profile's own service, JarvisHub-work
```

The task runs as you, with your normal rights, and stores no password; you have to be signed in. It runs
`scripts\service_keeper.py`, which starts the hub again 5 seconds after a crash and at once when the hub asks for it,
and writes the hub's output to `logs\service.out.log` in the data folder. After five crashes in a row the hub stops
itself, `nerva service status` says so with the five causes, and `nerva service start` tries again. `nerva service
start` and `stop` also control the NSSM service where that is installed, from an elevated prompt.

## The NSSM service

Windows has no native "host this console app as a resilient service" primitive,
so we use **NSSM** (the Non-Sucking Service Manager) — the standard approach. It
auto-starts the hub on boot, restarts it on crash, and stops it **gracefully**
by sending Ctrl-C (→ SIGINT → uvicorn drains in-flight requests within
`JARVIS_SHUTDOWN_TIMEOUT`, then exits — see H23.11).

### Prerequisites

- Jarvis installed with its venv: `INSTALL.bat` (creates `.venv\`).
- NSSM on PATH: `winget install NSSM` (or `choco install nssm`, or grab `nssm.exe`
  from <https://nssm.cc/download>).
- An **elevated** PowerShell (Run as Administrator).

### Install

```powershell
# from the repo root, elevated:
.\deploy\windows\install-service.ps1 `
    -InstallRoot C:\jarvis-hub `
    -DataRoot    C:\ProgramData\jarvis-hub
```

This registers the `JarvisHub` service (auto-start), sets the operability env
(`JARVIS_HOST`/`JARVIS_PORT`/`JARVIS_SHUTDOWN_TIMEOUT`/`JARVIS_HOME`), wires a
graceful Ctrl-C stop, and starts it.

### Operate

```powershell
Get-Service JarvisHub
nssm status JarvisHub
Restart-Service JarvisHub
Stop-Service JarvisHub          # graceful: drains, then exits
```

### In-place restore (H010)

An approved `nerva backup restore` is staged and the hub restarts itself to apply it
before any store opens. Under this service the hub exits with code **75** after it has
drained; NSSM (`AppExit Default Restart`, `AppRestartDelay 5000`) starts it again and that
boot applies the restore. A clean exit (code 0, `Stop-Service`) is not restarted
(`AppExit 0 Exit`). The script sets `NERVA_SERVICE_WRAPPER=nssm` so serve.py knows it runs
under NSSM; **a service installed before this marker existed has no self-restart** — the
approval answers `restart: "manual"`, `nerva backup list` says "restart the hub/service to
apply it before <expires_at>", and the jarvis-runtime coordinator (if you run one) stays
paused for `JARVIS_RUNTIME_RESTORE_GRACE_SECONDS`. Re-run `install-service.ps1` once to add
the marker, or `Restart-Service JarvisHub` after each approved restore.

When the hub does not start any more, restore with the service stopped, in an elevated PowerShell in the folder of
Nerva and with the data folder of the service:

```powershell
Stop-Service JarvisHub
$env:JARVIS_HOME = "C:\ProgramData\jarvis-hub"
$env:JARVIS_KEY_DIR = "$env:SystemRoot\System32\config\systemprofile\.config\jarvis"
.\.venv\Scripts\python.exe scripts\nerva.py backup restore ARCHIVE --confirm RESTORE
Start-Service JarvisHub
```

The second `$env:` line names the folder where a service that runs as the system account keeps the key of its backups.
Leave it out when `.env` sets `NERVA_BACKUP_KEY`, or when the service runs as an account of yours.

Every other step, beside the other ways to run Nerva: [`docs/SERVICE_LIFECYCLE.md`](../../docs/SERVICE_LIFECYCLE.md).

The packaged `nerva.exe` (Start Menu) and `python serve.py` in a terminal restart by
starting a successor in a new console and exiting; the successor waits for the old
process to be gone (at most `JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS`, default 60) before
it applies the restore.

### Rename the service

The service is called `JarvisHub`. Nothing requires another name, and an update never renames it.
If you want `Nerva`, remove the old service first and install it again **with the same options**
(`-DataRoot`, `-Port`, `-BindHost`), so the hub finds its data:

```powershell
nssm get JarvisHub AppEnvironmentExtra      # note what you set; the script sets only its own five
.\deploy\windows\install-service.ps1 -Uninstall -ServiceName JarvisHub
.\deploy\windows\install-service.ps1 -ServiceName Nerva -InstallRoot C:\jarvis-hub -DataRoot C:\ProgramData\jarvis-hub
```

The script refuses to install one of these two names while a service with the other exists: two hub
services can start two hubs on one data folder. `nerva status` and `nerva service show` recognise both
names. Neither they nor the script look for a service under a name of your own choice.

### Uninstall

```powershell
.\deploy\windows\install-service.ps1 -Uninstall      # the one that is installed, JarvisHub or Nerva
```

With both installed it refuses and asks for `-ServiceName`. A service under a name of your own
needs `-ServiceName` too.

### Health check

```powershell
curl http://127.0.0.1:8080/readyz   # 200 once loaded, 503 while starting
```

> Default bind is loopback. To expose off-loopback, pass `-BindHost` **and**
> configure an auth token (or set `JARVIS_ALLOW_INSECURE_BIND=1`) — otherwise the
> app refuses to boot (fail-closed, H23.11). Prefer a reverse proxy with TLS.
