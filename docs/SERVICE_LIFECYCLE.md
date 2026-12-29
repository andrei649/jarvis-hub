# Start, stop, restore and remove: every supported way to run Nerva

Nerva can run in the ways below. Use **one** of them on a data folder: a second hub on the same data does not start.
`nerva status` says which one runs. In every way a stop lets the hub finish what it is saying (10 seconds as shipped,
`JARVIS_SHUTDOWN_TIMEOUT`), and the service manager waits longer than that before it kills.

## With a service of the system

| | systemd, for the computer | `nerva service`, for you | NSSM, for the computer |
|---|---|---|---|
| **Runs on** | Linux | Linux (systemd), macOS (launchd), Windows (Task Scheduler) | Windows |
| **Template** | `deploy/systemd/jarvis-hub.service` | written by the command | `deploy/windows/install-service.ps1` |
| **Install** | [copy the unit](../deploy/systemd/README.md#install), then `sudo systemctl enable --now jarvis-hub` | `nerva service install --now` | `.\deploy\windows\install-service.ps1` (as administrator) |
| **Start** | `sudo systemctl start jarvis-hub` | `nerva service start` | `Start-Service JarvisHub` |
| **State** | `systemctl status jarvis-hub` | `nerva service status` | `Get-Service JarvisHub` |
| **Log** | `journalctl -u jarvis-hub -f` | `nerva service status` names it | not kept; `nerva logs`, with `system.log_to_file` on |
| **Stop** | `sudo systemctl stop jarvis-hub`; killed after 20 s | `nerva service stop` | `Stop-Service JarvisHub` |
| **Restart** | `sudo systemctl restart jarvis-hub` | `nerva service restart` | `Restart-Service JarvisHub` |
| **Backup** | `nerva backup create` ¹ | `nerva backup create` | `nerva backup create` ¹ |
| **Restore, running** | `nerva backup restore ARCHIVE`, then accept the card ¹ | `nerva backup restore ARCHIVE`, then accept the card | `nerva backup restore ARCHIVE`, then accept the card ¹ |
| **Restore, stopped** | stop, `nerva backup restore ARCHIVE --confirm RESTORE` ¹, start | stop, `nerva backup restore ARCHIVE --confirm RESTORE`, start | stop, `nerva backup restore ARCHIVE --confirm RESTORE` ¹, start |
| **Update** | [UPGRADE](UPGRADE.md) | [UPGRADE](UPGRADE.md) | [UPGRADE](UPGRADE.md) |
| **Remove the service** | [take the unit away](../deploy/systemd/README.md#uninstall) | `nerva service uninstall` | `.\deploy\windows\install-service.ps1 -Uninstall` |
| **Remove the data** | delete `/var/lib/jarvis-hub` and `/var/lib/jarvis-hub-forget-archives` | `./uninstall.sh --purge-data --confirm` (Windows: `UNINSTALL.bat /CONFIRM /PURGEDATA`) | delete the folder named with `-DataRoot` |

¹ As the account of the service and with its data folder, or the command works on another, empty one. Under systemd:

```bash
sudo -H -u jarvis env JARVIS_HOME=/var/lib/jarvis-hub /opt/jarvis-hub/.venv/bin/python /opt/jarvis-hub/scripts/nerva.py backup list
```

When the env file names a `NERVA_BACKUP_KEY` or `NERVA_KEY_DIR`, give it to the command in the same way. On Windows the
[guide](../deploy/windows/README.md#in-place-restore-h010) shows the same for an elevated PowerShell. While the hub runs, **Settings → Backup** does
the same and needs neither.

## As a container

Set `COMPOSE_FILE` in `.env` to the file you use ([CONTAINER](CONTAINER.md)). In the first two the service is called
`nerva`, in the third `jarvis`.

| | `docker-compose.quickstart.yml` | `docker-compose.windows.yml` | `docker-compose.yml` |
|---|---|---|---|
| **For** | Linux; Docker Desktop with host networking | Docker Desktop without it | Linux, with Qdrant, Neo4j, n8n and the coordinator |
| **Install and start** | `docker compose up --build -d` | `docker compose up --build -d` | `docker compose up --build -d` |
| **State** | `docker compose ps` | `docker compose ps` | `docker compose ps` |
| **Log** | `docker compose logs -f nerva` | `docker compose logs -f nerva` | `docker compose logs -f jarvis runtime-coordinator` |
| **Stop** | `docker compose stop`; killed after 20 s | `docker compose stop`; killed after 20 s | `docker compose stop`; killed after 20 s |
| **Restart** | `docker compose restart nerva` | `docker compose restart nerva` | `docker compose restart jarvis` |
| **Backup** | `docker compose exec nerva nerva backup create` | `docker compose exec nerva nerva backup create` | `docker compose exec jarvis nerva backup create`; not what is in Qdrant, Neo4j and n8n |
| **Restore, running** | `docker compose exec nerva nerva backup restore ARCHIVE`, then accept the card | `docker compose exec nerva nerva backup restore ARCHIVE`, then accept the card | `docker compose exec jarvis nerva backup restore ARCHIVE`, then accept the card |
| **Restore, stopped** | stop, `docker compose run --rm nerva nerva backup restore ARCHIVE --confirm RESTORE`, start | stop, `docker compose run --rm nerva nerva backup restore ARCHIVE --confirm RESTORE`, start | stop, `docker compose run --rm --no-deps jarvis nerva backup restore ARCHIVE --confirm RESTORE`, start |
| **Update** | `git pull --ff-only`, then `docker compose up --build -d` | `git pull --ff-only`, then `docker compose up --build -d` | `git pull --ff-only`, then `docker compose up --build -d` |
| **Remove the service** | `docker compose down` | `docker compose down` | `docker compose down` |
| **Remove the data** | `docker compose down -v` | `docker compose down -v` | `docker compose down -v` |

## What a restore does

While Nerva runs, a restore waits for your yes (`nerva approvals list`, or **Decisions** in the app). Then the hub
finishes what it is saying, restarts itself and puts the backup in place before it opens a single file. systemd, launchd
and Docker see the same process go on; under NSSM and the Task Scheduler the hub ends with status 75, which means "start
me again". A coordinator that runs beside the hub lets go of the data by itself and comes back afterwards.

Both ways keep the state from before as `jarvis-backup-prerestore-…`, so a restore can be undone by restoring that.
What comes back and what does not, and how to try a backup before you trust it: [Backup and recovery](backup-rehearsal.md).

## The coordinator

`jarvis-runtime.service` and the compose service `runtime-coordinator` run the heartbeat and the night work in a process
of their own. They are started, stopped and read like the hub, under their own name; it needs no backup of its own,
since it works on the same data. To switch it off without removing it, set `NERVA_RUNTIME_COORDINATOR=0` in the env file
and restart it. It then reads as stopped (`inactive` under systemd, with exit status 125) and is not started again and
again; in Docker its container stays up and does nothing.

## When it does not stay up

| Exit status | Meaning | systemd, launchd, NSSM, Task Scheduler | Docker |
|---|---|---|---|
| 0, or 143 | it was stopped | stays stopped | stays stopped |
| 75 | it wants to be started again | starts it | starts it |
| 78 | the configuration is refused, or five crashes in a row | stays stopped, with the reason in the log; launchd alone tries a refused configuration again every 10 seconds | tries again, with up to a minute between two tries; after five crashes it stays up and serves nothing |
| 125 | the coordinator is switched off | stays stopped | not used |
| anything else | a crash | starts it again after some seconds | starts it again |

## Other formats

These ways and the installers in [INSTALL](INSTALL.md) are all there is. There is no package for apt or dnf, no Nix flake
or NixOS module, no Helm chart and no Snap or Flatpak. They are not planned: each would be one more thing to keep working
on every release, for a product that one person runs on one computer. Nix for many computers was looked at and left out.
Adding one needs a decision of the owner of this project first, not only a pull request.
