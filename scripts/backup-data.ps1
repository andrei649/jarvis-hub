<#
.SYNOPSIS
  Backup & restore Jarvis personal data (H12.15) — Windows / PowerShell.

.DESCRIPTION
  agents\data\ + memory_logs\ are git-ignored (local-first) and hold the ONLY
  real-data state: H8 personal memory, sessions/checkpoints, audit log,
  user-built workflows, and the ingested corpus. They are not in git and not on
  GitHub, so deleting the folder / reinstalling wipes them permanently. This
  gives you a local safety net.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\backup-data.ps1
  powershell -ExecutionPolicy Bypass -File scripts\backup-data.ps1 backup D:\Backups
  powershell -ExecutionPolicy Bypass -File scripts\backup-data.ps1 backup -Plain
  powershell -ExecutionPolicy Bypass -File scripts\backup-data.ps1 restore .\backups\jarvis-data-20260602-120000-a1b2c3.tar.gz.enc
  powershell -ExecutionPolicy Bypass -File scripts\backup-data.ps1 list

  Set $env:BACKUP_DIR to override the default destination (e.g. an external drive).

  A backup is sealed with the key the hub's own backups use, and the command names that key:
  keep a copy of it away from this machine. A -Plain copy (a .zip) needs no key, so whoever
  holds the file can read the stored credentials (H253).
#>
param(
  [string]$Action = "backup",
  [string]$Path = "",
  [switch]$Plain
)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$DataDirs = @("agents\data", "memory_logs") | Where-Object { Test-Path (Join-Path $Root $_) }
$Dest = if ($env:BACKUP_DIR) { $env:BACKUP_DIR } else { Join-Path $Root "backups" }
$Keep = 14

# create | restore, through the code that seals the hub's own backups; $true when it worked.
function Invoke-Sealed([string]$Verb, [string]$Target) {
  $python = @((Join-Path $Root ".venv\Scripts\python.exe"), (Join-Path $Root "venv\Scripts\python.exe")) |
            Where-Object { Test-Path $_ } | Select-Object -First 1
  if (-not $python) { $python = "python" }
  $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Target)
  Push-Location $Root
  try { & $python -m agents.core.checkout_backup $Verb $Root $full | Out-Host; return ($LASTEXITCODE -eq 0) }
  catch { Write-Host "$_"; return $false }
  finally { Pop-Location }
}

function Get-Copies {
  Get-ChildItem -Path $Dest -Filter "jarvis-data-*" -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like "*.zip" -or $_.Name -like "*.tar.gz.enc" } |
    Sort-Object LastWriteTime -Descending
}

switch ($Action) {
  "backup" {
    if ($Path) { $Dest = $Path }
    if (-not $DataDirs) { Write-Host "Nothing to back up yet (no agents\data or memory_logs)."; break }
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    if (-not $Plain) {
      if (-not (Invoke-Sealed "create" $Dest)) {
        Write-Host "No backup was made. A readable copy, with your credentials in it: backup-data.ps1 backup -Plain"
        exit 1
      }
    } else {
      $ts  = Get-Date -Format "yyyyMMdd-HHmmss"
      $out = Join-Path $Dest "jarvis-data-$ts.zip"
      $full = $DataDirs | ForEach-Object { Join-Path $Root $_ }
      Compress-Archive -Path $full -DestinationPath $out -Force
      Write-Host "OK Backup created: $out"
      Write-Warning "Not encrypted: whoever holds this file can read your stored credentials."
    }
    # Retention: keep the most recent $Keep.
    Get-Copies | Select-Object -Skip $Keep | Remove-Item -Force -ErrorAction SilentlyContinue
  }
  "restore" {
    if (-not (Test-Path $Path)) { Write-Host "Usage: backup-data.ps1 restore <archive>"; exit 1 }
    Write-Host "About to restore '$Path' into $Root"
    Write-Host "This OVERWRITES current agents\data\ and memory_logs\. Stop the hub first."
    $ans = Read-Host "Continue? [y/N]"
    if ($ans -ne "y" -and $ans -ne "Y") { Write-Host "Aborted."; exit 1 }
    if ($Path -like "*.enc") {
      if (-not (Invoke-Sealed "restore" $Path)) { exit 1 }
    } else {
      Expand-Archive -Path $Path -DestinationPath $Root -Force
    }
    Write-Host "OK Restored from $Path"
  }
  "list" {
    $items = Get-Copies
    if ($items) { $items | Select-Object Name, LastWriteTime, Length } else { Write-Host "No backups in $Dest" }
  }
  default { Write-Host "Usage: backup-data.ps1 [backup [dir] [-Plain] | restore <archive> | list]" }
}
