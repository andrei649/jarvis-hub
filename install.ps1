<#
.SYNOPSIS
    Nerva - one-step native install (Windows 11, PowerShell).
.DESCRIPTION
    The PowerShell twin of install.sh and INSTALL.bat. From a checkout:

        powershell -ExecutionPolicy Bypass -File install.ps1

    or without one; it then fetches the code into $env:NERVA_DIR (default: nerva in your home folder):

        irm https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.ps1 | iex

    It finds Python 3.12+ and the code, and hands over to scripts\bootstrap.py: .venv, the
    hash-pinned packages, the install smoke. It never writes a bind other than 127.0.0.1 and never
    asks for a cloud key. Run it again any time: .venv is reused, or made new when it is broken.

    -NoStart     install only (also when nobody is at the keyboard)
    -SkipSmoke   environment and packages only
    -Unlocked    install from requirements-beta.txt instead of the hash-pinned lock
    -Partner     also put the stricter settings of a design-partner install in place (docs\INSTALL.md);
                 it asks one question, or takes -Grants "none" or -Grants "social_x:veronica"
    -Dev         also run the full offline test suite afterwards

    Plain ASCII on purpose: Windows PowerShell 5.1 reads a file without a mark in the old code page.
#>
param([switch]$NoStart, [switch]$SkipSmoke, [switch]$Unlocked, [switch]$Dev, [switch]$Partner, [string]$Grants)

$ErrorActionPreference = "Stop"
$RepoUrl = if ($env:NERVA_REPO_URL) { $env:NERVA_REPO_URL } else { "https://github.com/andrei649/jarvis-hub.git" }

# A program that writes to stderr is no failure here: its exit code says how it went.
function Invoke-Program([string]$Program, [string[]]$Arguments) {
    $ErrorActionPreference = "Continue"
    & $Program @Arguments | Out-Host
    return $LASTEXITCODE
}

function Test-Python([string]$Program, [string[]]$Before) {
    if (-not (Get-Command $Program -ErrorAction SilentlyContinue)) { return $false }
    $ErrorActionPreference = "Continue"
    & $Program @Before "-c" "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

Write-Host "============================================================"
Write-Host "  Nerva - install (PowerShell)"
Write-Host "============================================================"

# ---- 1. Python 3.12+ ----
$Python = $null
foreach ($try in @(@("py", "-3.12"), @("py", "-3"), @("python"), @("python3"))) {
    $before = @($try | Select-Object -Skip 1)
    if (Test-Python $try[0] $before) { $Python = $try[0]; $Before = $before; break }
}
if (-not $Python) {
    throw "Python 3.12 or newer was not found. Install it (winget install -e --id Python.Python.3.12), open a new window and run this again."
}
Write-Host "[1/3] Using $Python $Before"

# ---- 2. The code: beside this file, in the current folder, or fetched ----
$Root = $null
foreach ($place in @($PSScriptRoot, (Get-Location).Path)) {
    if ($place -and (Test-Path -LiteralPath (Join-Path $place "scripts\bootstrap.py"))) { $Root = $place; break }
}
if (-not $Root) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw "git was not found. Install it (winget install -e --id Git.Git), open a new window and run this again."
    }
    $Root = if ($env:NERVA_DIR) { $env:NERVA_DIR } else { Join-Path $HOME "nerva" }
    if (Test-Path -LiteralPath (Join-Path $Root ".git")) {
        Write-Host "[2/3] Updating the checkout in $Root..."
        $code = Invoke-Program "git" @("-C", $Root, "pull", "--ff-only")
    } else {
        Write-Host "[2/3] Fetching the code into $Root..."
        $code = Invoke-Program "git" @("clone", "--depth", "1", $RepoUrl, $Root)
    }
    if ($code -ne 0) { throw "git could not fetch the code (exit $code): the lines above say why." }
}
Set-Location -LiteralPath $Root

# ---- 3. The install itself ----
Write-Host "[3/3] Bootstrapping (.venv, hash-pinned packages, install smoke)..."
$arguments = @($Before) + @("scripts\bootstrap.py")
if ($SkipSmoke) { $arguments += "--skip-smoke" }
if ($Unlocked) { $arguments += "--unlocked" }
if ($Partner) { $arguments += "--partner" }
if ($Grants) { $arguments += "--grants=$Grants" }
$code = Invoke-Program $Python $arguments
if ($code -ne 0) { throw "The install stopped (exit $code): the bootstrap named the reason above. Fix it and run this again." }

if ($Dev) {
    $code = Invoke-Program ".venv\Scripts\python.exe" @("-m", "pytest", "-q")
    if ($code -ne 0) { Write-Host "[WARN] Some tests failed (see above). You can still start Nerva." }
}

Write-Host "Nerva is installed in $Root"
Write-Host "  Start:     START.bat   (opens http://127.0.0.1:8080/v2)"
Write-Host "  Check-up:  START.bat doctor"
Write-Host "  Update:    UPDATE.bat"
if (-not $NoStart -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
    & (Join-Path $Root "START.bat")
}
