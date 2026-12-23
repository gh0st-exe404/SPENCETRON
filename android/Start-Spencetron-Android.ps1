<#
.SYNOPSIS
    Starts the SPENCETRON grid for the Android app natively on this Windows PC (no VM, no WSL)
    and tunnels it to a USB-connected phone.

.DESCRIPTION
    Runs local-server\run_local.py directly with this PC's own Python on 127.0.0.1:7727, using the
    PC's CPU, memory and disk. Programs get a folder each under
    %LOCALAPPDATA%\Spencetron-Android\bots; the grid database, brain files and logs live under
    %LOCALAPPDATA%\Spencetron-Android too.

    The app on the phone shows a simple mobile UI (Programs, Chat, Settings);
    http://127.0.0.1:7727/m/ in a PC browser shows the same UI, and /?ui=full opens the full
    upstream SPENCETRON UI. On a USB phone this script maps adb reverse tcp:7727 tcp:7727, so the
    app connects to http://127.0.0.1:7727.

    This is independent of the INTERSPENCE SPENCETRON WSL distribution ("Spencetron", port 7717),
    which this script never touches.

.PARAMETER InstallApk
    Also (re)installs dist\Spencetron-Android-1.0.2.apk on the connected phone (adb install -r).

.PARAMETER Stop
    Stops the local SPENCETRON server started by this script.

.PARAMETER Open
    Also opens the mobile UI in your default browser on this PC.
#>
[CmdletBinding()]
param(
    [int]$Port = 7727,
    [switch]$NoAdbReverse,
    [switch]$InstallApk,
    [switch]$Stop,
    [switch]$Open
)

$ErrorActionPreference = 'Stop'
$androidDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $androidDir
$localServer = Join-Path $repoRoot 'local-server\run_local.py'
$stateDir = Join-Path $env:LOCALAPPDATA 'Spencetron-Android'
$logDir = Join-Path $stateDir 'logs'
$pidFile = Join-Path $stateDir 'server.pid'
$url = "http://127.0.0.1:$Port/m/"

function Find-Python {
    foreach ($name in @('python.exe', 'python3.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            & $cmd.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $cmd.Source }
        }
    }
    $py = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($py) {
        & $py.Source -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { return $py.Source + '|-3' }
    }
    return $null
}

function Find-Adb {
    $candidates = New-Object System.Collections.Generic.List[string]
    $candidates.Add((Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools\adb.exe'))
    if ($env:ANDROID_HOME) { $candidates.Add((Join-Path $env:ANDROID_HOME 'platform-tools\adb.exe')) }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $cmd = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Get-RunningServerPid {
    if (-not (Test-Path -LiteralPath $pidFile)) { return $null }
    $raw = Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($raw -notmatch '^\d+$') { return $null }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$raw" -ErrorAction SilentlyContinue
    if ($proc -and $proc.Name -match '^python' -and $proc.CommandLine -match 'run_local\.py') { return [int]$raw }
    return $null
}

if ($Stop) {
    $running = Get-RunningServerPid
    if ($running) {
        Stop-Process -Id $running -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped the local SPENCETRON server (pid $running)."
    } else {
        Write-Host 'The local SPENCETRON server is not running (no matching pid file).'
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    $adb = Find-Adb
    if ($adb) { & $adb reverse --remove "tcp:$Port" 2>&1 | Out-Null }
    exit 0
}

if (-not (Test-Path -LiteralPath $localServer)) { throw "Local server not found: $localServer" }

# 1. Make sure Python + aiohttp are available (this PC's own Python, no VM).
$pythonSpec = Find-Python
if (-not $pythonSpec) { throw 'Python 3.10+ was not found. Install Python from python.org (or the Microsoft Store) and run this script again.' }
$pythonParts = $pythonSpec -split '\|'
$pythonExe = $pythonParts[0]
$pythonPrefix = @()
if ($pythonParts.Count -gt 1) { $pythonPrefix = @($pythonParts[1]) }
& $pythonExe @pythonPrefix -c "import aiohttp" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Installing the Python package aiohttp (one time, into your user profile)...'
    & $pythonExe @pythonPrefix -m pip install --user --quiet --disable-pip-version-check aiohttp
    if ($LASTEXITCODE -ne 0) { throw 'Could not install aiohttp. Run: python -m pip install --user aiohttp' }
}

# 2. Start the server unless it is already running.
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$running = Get-RunningServerPid
if (-not $running) {
    $outLog = Join-Path $logDir 'server.log'
    $errLog = Join-Path $logDir 'server-error.log'
    # Start-Process joins ArgumentList with spaces without quoting, so quote the script path
    # itself: the project folder may contain spaces (e.g. "Default Project").
    $argLine = (@($pythonPrefix) + @('"' + $localServer + '"', '--port', [string]$Port)) -join ' '
    $proc = Start-Process -FilePath $pythonExe -ArgumentList $argLine -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $outLog -RedirectStandardError $errLog
    Set-Content -LiteralPath $pidFile -Value $proc.Id -Encoding ASCII
    $running = $proc.Id
}

$ready = $false
$deadline = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $deadline) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/state" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
    Start-Sleep -Milliseconds 500
}
if (-not $ready) {
    $errFile = Join-Path $logDir 'server-error.log'
    if (Test-Path $errFile) { Get-Content $errFile -Tail 12 | ForEach-Object { Write-Host $_ } }
    throw "The local SPENCETRON server did not answer on http://127.0.0.1:$Port within 25 seconds."
}
Write-Host "SPENCETRON local grid is running natively on this PC (pid $running): http://127.0.0.1:$Port"
Write-Host "Data & program folders: $stateDir"

# 3. Tunnel the phone's port to this PC over USB and optionally reinstall the APK.
$adb = Find-Adb
$phoneConnected = $false
if ($adb) {
    $devices = & $adb devices 2>$null
    if (@($devices | Where-Object { $_ -match '^\S+\s+device\b' }).Count -gt 0) {
        $phoneConnected = $true
        if (-not $NoAdbReverse) {
            & $adb reverse "tcp:$Port" "tcp:$Port" | Out-Null
            Write-Host "USB tunnel ready: phone 127.0.0.1:$Port -> this PC 127.0.0.1:$Port"
        }
    } elseif (-not $NoAdbReverse) {
        Write-Host "No authorised ADB phone found. Connect it with USB debugging enabled, then run: adb reverse tcp:$Port tcp:$Port"
    }
}
if ($InstallApk) {
    if (-not $phoneConnected) { throw 'InstallApk needs an authorised ADB device.' }
    $apk = Join-Path $repoRoot 'dist\Spencetron-Android-1.0.2.apk'
    if (-not (Test-Path -LiteralPath $apk)) { throw "APK not found: $apk (build it with android\build-apk.ps1)" }
    & $adb install -r $apk
}
if ($Open) { Start-Process $url }

Write-Host ''
Write-Host "Phone:  open Spencetron - it connects to http://127.0.0.1:$Port and shows the simple mobile UI."
Write-Host "PC:     $url  (full upstream UI: http://127.0.0.1:$Port/?ui=full)"
Write-Host "Stop:   powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Stop"
