# Deployment & service templates

Run Nerva as a managed service that starts on boot, restarts on failure, and
stops **gracefully** (the H23.11 bounded shutdown drains in-flight requests before
exit). Pick your platform:

| Platform | Template | Guide |
|----------|----------|-------|
| Linux (systemd) | [`systemd/jarvis-hub.service`](systemd/jarvis-hub.service) + [`systemd/jarvis-hub.env`](systemd/jarvis-hub.env) | [systemd/README.md](systemd/README.md) |
| Windows (NSSM) | [`windows/install-service.ps1`](windows/install-service.ps1) | [windows/README.md](windows/README.md) |

Both wire the H23.11 operability knobs (`JARVIS_HOST` / `JARVIS_PORT` /
`JARVIS_SHUTDOWN_TIMEOUT` / `JARVIS_HOME`) and expose the health probes
`GET /healthz` (liveness) and `GET /readyz` (readiness) for an external monitor.

**Spelling of the pinned variables (RB-2).** `NERVA_<X>` is the preferred spelling of every
`JARVIS_<X>` variable, but both launchers *pin* the knobs above (and the runtime unit pins
`JARVIS_RUNTIME_LOG` / `JARVIS_RUNTIME_STATE`) under the `JARVIS_` spelling. Override a
pinned variable under that same spelling — in `jarvis.env`, or with the PowerShell
script's parameters. `NERVA_HOST` beside the unit's `JARVIS_HOST` is one variable set
twice with two values: the hub refuses to start and names it. That is exit status 78
from the hub and from the runtime supervisor, and neither unit (nor the NSSM service:
`AppExit 78 Exit`) restarts on it. Every boot guard's refusal is 78 too (H089): a
non-loopback bind without a token, an inbound channel nothing guards, a mistyped posture
flag, a hardened profile without its audit key, a refused profile name. A refusal that
comes from a `.env` file exits 1 and is retried (the file may have been caught mid-save,
or you are still editing it); it becomes 78 once the same refusal has persisted for 60 s
or three starts in a row. The sixth start after five crashes in a row is 78 as well (H082:
the crash cycle stops, naming its causes; under launchd it is 0, and in a container, which
restarts on every status, the hub stays up without serving). A port that is taken, an address
that is not up yet and a data root another hub holds are not crashes: those starts are retried
for as long as it takes. Every variable the launcher
does not pin can be written either way. The full list is in
[`docs/FLAGS.md`](../docs/FLAGS.md#variable-names--nerva_x-and-jarvis_x-are-one-variable-rb-2).

For supported OS / Python / runtime versions and the upgrade/deprecation contract,
see [`docs/COMPATIBILITY.md`](../docs/COMPATIBILITY.md).

**Start, stop, back up, restore, update and remove**, for each of these and for Docker, side by side:
[`docs/SERVICE_LIFECYCLE.md`](../docs/SERVICE_LIFECYCLE.md). It also says which other formats are not supported.

**In a container:** [`docs/CONTAINER.md`](../docs/CONTAINER.md), with the compose files in the root of the
repository and the start scripts in [`docker/`](docker/).
