<#
.SYNOPSIS
    Install/uninstall Nerva as a Windows service via NSSM. (H23.15)

.DESCRIPTION
    Windows has no native "run this script as a resilient service" primitive, so
    we use NSSM (the Non-Sucking Service Manager, https://nssm.cc) -- the standard
    way to host a console app as a service. NSSM restarts on crash and stops the
    service by sending Ctrl-C to the console (AppStopMethodConsole), which reaches
    Python as SIGINT -> uvicorn drains in-flight requests within
    JARVIS_SHUTDOWN_TIMEOUT, then exits (graceful shutdown, H23.11).

.PARAMETER ServiceName
    The service's name. The hub's service is known as JarvisHub (the default) or Nerva.
    An install is refused while the hub is a service under another known name: both would
    start a hub, on one data folder. -Uninstall without it removes the one that is installed.

.PARAMETER InstallRoot
    The Jarvis checkout (contains serve.py and .venv\). Default: this repo root.

.PARAMETER DataRoot
    JARVIS_HOME -- where runtime state (DBs, tokens, logs) lives. Must be writable.

.PARAMETER Uninstall
    Remove the service instead of installing it.

.EXAMPLE
    # from an elevated PowerShell, in the repo root:
    .\deploy\windows\install-service.ps1 -InstallRoot C:\jarvis-hub -DataRoot C:\ProgramData\jarvis-hub

.EXAMPLE
    .\deploy\windows\install-service.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$ServiceName = "JarvisHub",
    [string]$InstallRoot = (Resolve-Path "$PSScriptRoot\..\.." ).Path,
    [string]$DataRoot    = "$env:ProgramData\jarvis-hub",
    [string]$BindHost    = "127.0.0.1",
    [int]   $Port        = 8080,
    [int]   $ShutdownTimeout = 10,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$nssmCmd = Get-Command nssm -ErrorAction SilentlyContinue
$nssm = if ($nssmCmd) { $nssmCmd.Source } else { $null }
if (-not $nssm) {
    Write-Error @"
NSSM not found on PATH. Install it first (it's a single .exe):
  winget install NSSM            # or: choco install nssm
  # or download from https://nssm.cc/download and put nssm.exe on PATH
Then re-run this script from an elevated PowerShell.
"@
    exit 1
}

# The names agents/core/service_status.py knows (WINDOWS_SERVICES). The registry key is there
# as long as the service is, also while Windows still waits to delete it.
$KnownNames = @("JarvisHub", "Nerva")
$installed = @($KnownNames | Where-Object { Test-Path "HKLM:\SYSTEM\CurrentControlSet\Services\$_" })

if ($Uninstall) {
    if (-not $PSBoundParameters.ContainsKey("ServiceName")) {
        if ($installed.Count -gt 1) {
            Write-Error "Both 'JarvisHub' and 'Nerva' are installed, and two hub services can start two hubs on one data folder. Say which one to remove: -Uninstall -ServiceName JarvisHub, or -Uninstall -ServiceName Nerva"
            exit 1
        }
        if ($installed.Count -eq 0) {
            Write-Host "Nothing to remove: no service named $($KnownNames -join ' or ') is installed. For another name, pass -ServiceName."
            exit 0
        }
        $ServiceName = $installed[0]
    }
    & $nssm stop   $ServiceName
    & $nssm remove $ServiceName confirm
    Write-Host "Removed service '$ServiceName'."
    exit 0
}

$other = @($installed | Where-Object { $_ -ne $ServiceName })
if ($other.Count -gt 0) {
    Write-Error "The hub's service '$($other[0])' is installed, and two hub services can start two hubs on one data folder. Nothing was changed. To go on as '$ServiceName', first run this script with -Uninstall -ServiceName $($other[0]); to keep it, pass -ServiceName $($other[0])."
    exit 1
}

$python = Join-Path $InstallRoot ".venv\Scripts\python.exe"
$serve  = Join-Path $InstallRoot "serve.py"
if (-not (Test-Path $python)) { Write-Error "venv python not found: $python  (run install first)"; exit 1 }
if (-not (Test-Path $serve))  { Write-Error "serve.py not found: $serve"; exit 1 }
New-Item -ItemType Directory -Force -Path $DataRoot | Out-Null

Write-Host "Installing service '$ServiceName' -> $python $serve"
& $nssm install $ServiceName $python $serve
& $nssm set $ServiceName AppDirectory $InstallRoot
& $nssm set $ServiceName Description "Nerva -- personal AI operating system (FastAPI)"
& $nssm set $ServiceName Start SERVICE_AUTO_START

# Operability env (H23.11). Loopback default; off-loopback needs a token / the
# explicit insecure-bind opt-in or serve.py refuses to boot (fail-closed).
# RB-2: these four are pinned under the JARVIS_ spelling (change them with this script's
# parameters). NERVA_<X> for one of them elsewhere in the service environment is one
# variable set twice, and the hub refuses to start.
& $nssm set $ServiceName AppEnvironmentExtra `
    "JARVIS_HOST=$BindHost" `
    "JARVIS_PORT=$Port" `
    "JARVIS_SHUTDOWN_TIMEOUT=$ShutdownTimeout" `
    "JARVIS_HOME=$DataRoot" `
    "NERVA_SERVICE_WRAPPER=nssm"

# Graceful stop: send Ctrl-C (-> SIGINT -> uvicorn drains), give it a margin over
# the app's own shutdown timeout before NSSM force-kills.
& $nssm set $ServiceName AppStopMethodConsole ([int](($ShutdownTimeout + 5) * 1000))
# Restart on unexpected exit, with backoff so a crash-loop doesn't thrash. H010: the hub
# exits 75 to restart itself (an approved in-place restore is applied at the next boot;
# NERVA_SERVICE_WRAPPER=nssm above tells serve.py to do that instead of spawning a
# successor), so Default stays Restart; a clean exit (0) is a stop and stays stopped.
& $nssm set $ServiceName AppExit Default Restart
& $nssm set $ServiceName AppExit 0 Exit
# RB-2/H089: 78 = the configuration is refused (a boot guard, one variable under both the
# NERVA_ and the JARVIS_ spelling, a .env refusal that persists 60 s or 3 starts): restarting cannot help.
# H082: or five crashes in a row; starting the service again tries once more.
& $nssm set $ServiceName AppExit 78 Exit
& $nssm set $ServiceName AppRestartDelay 5000

Write-Host "Starting '$ServiceName'..."
& $nssm start $ServiceName
Write-Host "Done. Manage with: nssm status $ServiceName  |  Services.msc  |  Get-Service $ServiceName"
Write-Host "Health: curl http://${BindHost}:$Port/readyz"
