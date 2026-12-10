# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
#
# GreenSight IT - install what is missing, then start the chosen part (Windows 10/11).
# Normally started by the double-click files:
#   simulator\RUN_DEMO_WINDOWS.cmd                  -Mode Demo            (TEST: server + simulator + agent on this PC)
#   simulator\RUN_DEMO_AND_SHARE_WINDOWS.cmd        -Mode Demo -Share
#   pilot\server\START_SERVER_WINDOWS.cmd           -Mode Server          (REAL PILOT: server + dashboard)
#   pilot\server\START_SERVER_AND_SHARE_WINDOWS.cmd -Mode Server -Share   (+ public link for agents/viewers anywhere)
#   pilot\server\START_SERVER_LAN_WINDOWS.cmd       -Mode Server -Lan     (agents on your network, HTTPS)
#   pilot\client\START_AGENT_WINDOWS.cmd            -Mode Agent           (REAL PILOT: agent on a monitored PC)
# Installs only uv (per user; it provides Python 3.12, psutil and cryptography for GreenSight alone)
# and, with -Share, cloudflared. Works from any folder.
param(
    [ValidateSet("Demo", "Server", "Agent")][string]$Mode = "Demo",
    [switch]$Share, [switch]$Lan, [switch]$NoAgent, [int]$Port = 0,
    [string]$Server = "", [string]$Token = "", [string]$Ca = "", [string]$AgentArgs = ""
)
$ErrorActionPreference = "Continue"   # native tools write progress to stderr; failures are checked explicitly

function Step($n, $text) { Write-Host ""; Write-Host "[$n] $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "    OK  $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    !!  $text" -ForegroundColor Yellow }
function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Q($text) { "'" + ($text -replace "'", "''") + "'" }   # single-quote a value for a PowerShell command line
function Stop-Here($text) { Write-Host $text -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User") +
        ";$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:LOCALAPPDATA\Microsoft\WinGet\Links"
}

# ---------------------------------------------------------------- 0. find the project folder (works from any folder)
$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } elseif ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { "" }
function Test-Root($d) { $d -and (Test-Path -LiteralPath (Join-Path $d "launch.py")) -and (Test-Path -LiteralPath (Join-Path $d "server\server.py")) }
function Find-Root {
    foreach ($start in @($ScriptDir, (Get-Location).ProviderPath) | Where-Object { $_ } | Select-Object -Unique) {
        $d = $start
        for ($i = 0; $i -lt 4 -and $d; $i++) { if (Test-Root $d) { return (Resolve-Path -LiteralPath $d).ProviderPath }; $d = Split-Path -Parent $d }
        $hit = Get-ChildItem -LiteralPath $start -Filter "launch.py" -File -Recurse -Depth 2 -ErrorAction SilentlyContinue |
               Where-Object { Test-Root $_.DirectoryName } | Select-Object -First 1
        if ($hit) { return $hit.DirectoryName }
    }
    return $null
}
$Root = Find-Root
if (-not $Root) { Stop-Here "Could not find the GreenSight IT files (launch.py). Download or extract the whole project, then run this from inside it." }
Set-Location -LiteralPath $Root
$Launch  = Join-Path $Root "launch.py"
$Runtime = Join-Path $Root ".runtime"
$Creds   = Join-Path $Runtime "credentials.json"
$Status  = Join-Path $Runtime "launch_status.json"
Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue   # files from a download

$title = @{ Demo = "DEMO / TEST (simulator)"; Server = "REAL PILOT - server and dashboard"; Agent = "REAL PILOT - agent on this computer" }[$Mode]
Write-Host "GreenSight IT - $title" -ForegroundColor White
Write-Host "Folder: $Root"

# ---------------------------------------------------------------- 1. uv (and through it, Python 3.12)
Step 1 "Checking uv (installs Python for GreenSight without touching any other Python on this computer)"
Refresh-Path
if (-not (Have "uv")) {
    if (Have "winget") {
        Write-Host "    Installing uv with winget..."
        winget install --id=astral-sh.uv -e --silent --accept-source-agreements --accept-package-agreements | Out-Host
        Refresh-Path
    }
    if (-not (Have "uv")) {
        Write-Host "    Installing uv with the official installer (https://astral.sh/uv)..."
        powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" | Out-Host
        Refresh-Path
    }
}
if (-not (Have "uv")) { Stop-Here "uv could not be installed. Install it from https://docs.astral.sh/uv/ and run this again." }
Ok ("uv " + (uv --version))

Step 2 "Python 3.12 and packages (psutil, cryptography)"
uv python install 3.12 | Out-Host
uv run --no-project --python 3.12 --with psutil --with cryptography python -c "import sys, psutil, cryptography; print('    Python', sys.version.split()[0], '| psutil', psutil.__version__, '| cryptography', cryptography.__version__)" | Out-Host
if ($LASTEXITCODE -ne 0) { Stop-Here "Python packages could not be prepared (check the internet connection)." }
Ok "Python ready"
$Py = "uv run --no-project --python 3.12 --with psutil --with cryptography python"

# ---------------------------------------------------------------- AGENT mode: runs in this window
if ($Mode -eq "Agent") {
    Step 3 "Connecting this computer to a GreenSight server"
    $localServer = Test-Path -LiteralPath $Creds
    if (-not $Server) {
        $hint = if ($localServer) { " [Enter = the server on this computer]" } else { "" }
        $Server = (Read-Host "    Server address, e.g. https://xyz.trycloudflare.com or https://192.168.1.50:8443$hint").Trim()
        if (-not $Server) { if ($localServer) { $Server = "http://127.0.0.1:8765" } else { Stop-Here "A server address is needed." } }
    }
    $isLocal = $Server -match "^https?://(127\.0\.0\.1|localhost)(:|/|$)"
    if (-not $Token -and -not ($isLocal -and $localServer)) {
        $Token = (Read-Host "    WRITE key (from the server's .runtime\credentials.json, GS_WRITE_TOKEN)").Trim()
        if (-not $Token) { Stop-Here "The write key is needed to send readings." }
    }
    if (-not $Ca -and $Server -like "https://*" -and $Server -notlike "*.trycloudflare.com*") {
        $Ca = (Read-Host "    LAN server: path to the server's server.crt [Enter = none]").Trim().Trim('"')
    }
    $cmdLine = "$Py $(Q $Launch) agent --server $(Q $Server)"
    if ($Token) { $cmdLine += " --token $(Q $Token)" }
    if ($Ca) { $cmdLine += " --ca $(Q $Ca)" }
    if ($Mode -eq "Agent" -and $isLocal) { $cmdLine += " --fast" }
    if ($AgentArgs) { $cmdLine += " $AgentArgs" }
    Ok "Starting the agent as '$env:COMPUTERNAME' (read-only). Keep this window open; Ctrl+C stops it."
    Invoke-Expression $cmdLine
    Read-Host "Agent stopped. Press Enter to close"
    exit 0
}

# ---------------------------------------------------------------- DEMO / SERVER: cloudflared, then a server window
if ($Share -and $Lan) { Stop-Here "Choose either -Share (Cloudflare) or -Lan (your network), not both." }
if ($Share) {
    Step 3 "cloudflared (public HTTPS link and QR code)"
    if (-not (Have "cloudflared") -and (Have "winget")) { winget install --id Cloudflare.cloudflared -e --silent --accept-source-agreements --accept-package-agreements | Out-Host; Refresh-Path }
    if (Have "cloudflared") { Ok "cloudflared ready" } else { Warn "cloudflared is not installed: continuing without a public link"; $Share = $false }
}

Step 4 $(if ($Mode -eq "Demo") { "Starting the server, dashboard and simulator (new window)" } else { "Starting the server and dashboard for real agents (new window)" })
if (-not $Port) { $Port = if ($Lan) { 8443 } else { 8765 } }
$args2 = "$($Mode.ToLower()) --port $Port"
if ($Share) { $args2 += " --tunnel" }
if ($Lan) { $args2 += " --lan" }
if ($Mode -eq "Demo" -and -not $NoAgent) { $args2 += " --with-agent" }
if (Test-Path -LiteralPath $Status) { Remove-Item -LiteralPath $Status -ErrorAction SilentlyContinue }
$serverCmd = "`$host.UI.RawUI.WindowTitle = 'GreenSight IT $($Mode.ToLower())'; Set-Location -LiteralPath $(Q $Root); $Py $(Q $Launch) $args2"
Start-Process powershell.exe -WorkingDirectory $Root -ArgumentList "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $serverCmd

# Ready = the launcher wrote .runtime\launch_status.json (server answering and the share step finished).
if ($Share) { Write-Host "    Creating the public link and QR code (can take 1-3 minutes)" -NoNewline }
$info = $null
for ($i = 0; $i -lt 240; $i++) {
    if (Test-Path -LiteralPath $Status) { try { $info = Get-Content -LiteralPath $Status -Raw | ConvertFrom-Json; break } catch { } }
    if ($i % 5 -eq 0) { Write-Host "." -NoNewline }
    Start-Sleep -Seconds 2
}
Write-Host ""
if (-not $info) { Stop-Here "The server did not finish starting. Look at the 'GreenSight IT $($Mode.ToLower())' window for the line starting with 'Error:'." }
if ($info.state -eq "error") { Stop-Here "GreenSight could not start: $($info.error)" }
Ok "Server running at $($info.local) (the dashboard opens in your browser)"
if ($Share) {
    if ($info.tunnel -eq "ok") { Ok "Public link ready: $($info.public)  (QR code page opens in your browser)" }
    else { Warn "The public link could not be created (see the server window). GreenSight runs on this computer only; try again later." }
}
if ($Lan) { Ok "LAN mode on port $Port. Allow it once in an administrator PowerShell: New-NetFirewallRule -DisplayName 'GreenSight $Port' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private" }

Write-Host ""
Write-Host "GreenSight IT is running." -ForegroundColor Green
Write-Host " - Keys: $Creds (read = viewers, write = agents, admin = settings). Never share the write or admin key."
if ($Mode -eq "Server") {
    Write-Host " - Add real computers: on each one run pilot\client\START_AGENT_WINDOWS.cmd and enter"
    Write-Host "   the server address $(if ($info.public) { $info.public } elseif ($Lan) { "https://<this-computer-IP>:$Port" } else { $info.local }) and the WRITE key."
}
Write-Host " - Dashboard link again at any time:  $Py launch.py dashboard"
Write-Host " - To stop: close the 'GreenSight IT $($Mode.ToLower())' window (or press Ctrl+C in it)."
Write-Host ""
Read-Host "Press Enter to close this setup window (GreenSight keeps running)"
