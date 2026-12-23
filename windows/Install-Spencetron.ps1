<#
.SYNOPSIS
    Installs, updates or removes Spencetron: the Linux side in WSL2 (default) or in
    any Ubuntu 24.04 VM reachable over SSH, and the Windows launcher + shortcuts.

.DESCRIPTION
    -Mode wsl (default)
        Creates a DEDICATED WSL2 distribution (Ubuntu 24.04, named "Spencetron"),
        streams this repository into it, runs vm/provision.sh and creates
        Start Menu + Desktop shortcuts that open the UI. The distribution is
        locked down by provision.sh: Windows drives are not mounted and Windows
        programs cannot be started from inside it (see -KeepWindowsDrives).
        The installer never needs /mnt/c.
    -Mode ssh -SshHost user@address
        For an Ubuntu 24.04 VM in Hyper-V, VMware, VirtualBox or Parallels: copies the
        repository with scp, runs "sudo vm/provision.sh" over ssh and remembers
        the VM address for the launcher.

    Spencetron has no login: the UI opens straight into the grid. In WSL mode it
    only listens on 127.0.0.1 inside the distribution (this PC reaches it through
    WSL localhost forwarding). In ssh mode the VM only accepts connections from
    this PC: the address the installer's ssh connection comes from is written to
    SPENCETRON_ALLOW_FROM on the first installation (see -AllowFrom).

    Re-running the installer WITHOUT options updates the existing installation:
    mode, distribution, VM address, ports and options are read back from
    %LOCALAPPDATA%\Spencetron\config.json. Options given on the command line win.

    UPGRADING FROM NEONGRID (the previous name of Spencetron). When there are no
    Spencetron settings yet but a NeonGrid installation is found (its settings in
    %LOCALAPPDATA%\NeonGrid\config.json, or a WSL distribution called "NeonGrid"),
    the installer upgrades that installation in place and keeps everything:
    it provisions the EXISTING distribution / VM under its existing name (no
    second distribution, no rename, no export/import, never "wsl --unregister"),
    carries the saved settings over, and only after that worked replaces the
    NeonGrid shortcuts, autostart entry and launcher with Spencetron ones. The
    distribution's disk (it may live in %LOCALAPPDATA%\NeonGrid\distro) is never
    moved or deleted. The first such run changes nothing: it explains the upgrade,
    recommends a backup ("wsl --export") and asks you to run it again with -Force.

    Works with Windows PowerShell 5.1. Administrator rights are only needed if
    the WSL Windows feature itself still has to be installed.

.PARAMETER Distro
    WSL distribution to install into (default: Spencetron, created if missing).
    An existing distribution that Spencetron did not create is only used with -Force.
.PARAMETER Port
    Control server port. Only changed on the server when given explicitly
    (default 7717 on a new installation).
.PARAMETER Force
    Allow provisioning an existing WSL distribution that was not created by
    this installer. Confirms the upgrade of an existing NeonGrid installation.
    With -Uninstall: remove the Windows side even if the Linux side could not
    be removed.
.PARAMETER KeepWindowsDrives
    WSL only. Keep the Windows drives (/mnt/c) and Windows interop available in
    the distribution. Every bot can then read and WRITE your Windows files and
    run Windows programs as you. Not recommended.
.PARAMETER AllowFrom
    ssh mode only. Who may open the UI besides the VM itself: a comma separated
    list of IP addresses / CIDRs (for example 192.168.1.20,192.168.1.0/24), or
    "auto" for the address this PC connects from. Replaces the list stored in
    the VM. Without it the stored list is kept; on the first installation it is
    this PC's address. Use "-AllowFrom auto" after this PC's address changed.
.PARAMETER Autostart
    Start the VM side when you sign in (a Startup shortcut). Kept on re-runs.
.PARAMETER NoAutostart
    Remove the sign-in autostart.
.PARAMETER LocalLLM
    After a successful installation or update, start the local LLM guide
    (windows\Setup-LocalLLM.ps1: hardware check, Ollama, a model, the provider in
    Spencetron). The guide asks before it changes anything. Without this switch
    the installer never starts it.
.PARAMETER Uninstall
    Remove Spencetron: stops the keep-alive, runs the Linux-side uninstaller and
    removes the launcher, settings and shortcuts. Without Spencetron settings it
    removes a NeonGrid installation that was never upgraded the same way.
.PARAMETER RemoveDistro
    With -Uninstall: also delete the WSL distribution, with everything in it.
    Only done for a distribution this installer created.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\windows\Install-Spencetron.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\windows\Install-Spencetron.ps1 -Mode ssh -SshHost grid@192.168.64.12

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\windows\Install-Spencetron.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [ValidateSet('wsl', 'ssh')]
    [string]$Mode = 'wsl',
    [string]$SshHost = '',
    [string]$Distro = 'Spencetron',
    [ValidateRange(1, 65535)]
    [int]$Port = 7717,
    [ValidateRange(1, 65535)]
    [int]$SshPort = 22,
    [switch]$WithNode,
    [string]$AllowFrom = '',
    [switch]$Autostart,
    [switch]$NoAutostart,
    [switch]$NoShortcuts,
    [switch]$NoLaunch,
    [switch]$Force,
    [switch]$KeepWindowsDrives,
    [switch]$LocalLLM,
    [switch]$Uninstall,
    [switch]$RemoveDistro
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
# wsl.exe prints UTF-16 unless this is set (and old versions ignore it:
# Invoke-Captured copes with both).
$env:WSL_UTF8 = '1'

# Functions never see the script's own $PSBoundParameters: keep a copy.
$BoundParameters = @{}
foreach ($boundKey in $PSBoundParameters.Keys) { $BoundParameters[$boundKey] = $PSBoundParameters[$boundKey] }

$RepoRoot = Split-Path -Parent $PSScriptRoot
$AppDir = Join-Path $env:LOCALAPPDATA 'Spencetron'
$ConfigPath = Join-Path $AppDir 'config.json'
$KeepAlivePidFile = Join-Path $AppDir 'keepalive.pid'

# What an installation made under the previous product name looks like. The
# last NeonGrid release is this installer with other names: same config.json
# keys, same shortcuts, same marker (see "Upgrading from NeonGrid" in README.md).
$LegacyName = 'NeonGrid'
$LegacyAppDir = Join-Path $env:LOCALAPPDATA 'NeonGrid'
$LegacyConfigPath = Join-Path $LegacyAppDir 'config.json'
$LegacyDefaultDistro = 'NeonGrid'
$LegacyDedicatedMarker = '/etc/.neongrid-dedicated'
# The NeonGrid launcher files below $LegacyAppDir. Only these are ever removed
# there, by name: the folder may also hold the disk of the distribution
# (distro\ext4.vhdx), which is never deleted or moved.
$LegacyAppFiles = @('Start-NeonGrid.ps1', 'neongrid.ico', 'config.json', 'keepalive.pid')

$DefaultDistro = 'Spencetron'
$BaseDistro = 'Ubuntu-24.04'
$DefaultPort = 7717
$NamePattern = '^[A-Za-z0-9._-]+$'
$SshHostPattern = '^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$'
# "wsl --install --name" exists since WSL 2.4.4.
$MinWslForName = New-Object System.Version(2, 4, 4)
# Inside the VM. /opt is writable by root only, so no bot account can
# pre-create or swap these paths (unlike /tmp and /var/tmp).
$LinuxWork = '/opt/spencetron-src'
$LinuxBootstrap = '/opt/spencetron-bootstrap.sh'
# Left behind in /opt by an interrupted run of the NeonGrid installer.
$LegacyLinuxWork = '/opt/neongrid-src'
$LegacyLinuxBootstrap = '/opt/neongrid-bootstrap.sh'
# Written into a distribution this installer created (never present in a
# personal distribution).
$DedicatedMarker = '/etc/.spencetron-dedicated'
$KeepDrivesOption = '--wsl-keep-windows-drives'
# -AllowFrom: IPs / CIDRs only (it becomes part of a remote command line), or "auto".
$AllowFromPattern = '^[0-9A-Fa-f:./,]+$'
# Secret and data files (.env, databases, logs) never leave this PC: programs could read them in the VM.
$TarExcludes = @('.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '*.pyc', '.env', '.env.*', '*.db', '*.db-wal', '*.db-shm', '*.log')

function Write-Step([string]$Text) {
    Write-Host ''
    Write-Host ('>> ' + $Text) -ForegroundColor Cyan
}

function Write-Note([string]$Text) {
    Write-Host ('   ' + $Text) -ForegroundColor DarkGray
}

function Stop-Install([string]$Text) {
    throw $Text
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Runs a native program and captures its output without letting stderr text
# become a terminating error (Windows PowerShell 5.1 quirk).
function Invoke-Captured([string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $raw = & $Exe @Arguments 2>&1
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
    $lines = @()
    foreach ($item in @($raw)) {
        if ($null -eq $item) { continue }
        # wsl.exe may still answer in UTF-16: drop the interleaved NULs.
        $text = ([string]$item).Replace([string][char]0, '').TrimEnd()
        $lines += $text
    }
    return New-Object PSObject -Property @{ Code = $code; Lines = $lines; Text = ($lines -join "`n") }
}

# Quotes one argument for a Windows command line (our arguments never contain
# double quotes, so wrapping is enough).
function Format-Argument([string]$Value) {
    if ($Value -eq '') { return '""' }
    if ($Value -match '[\s;&|<>^$]') {
        # A trailing backslash would escape the closing quote.
        if ($Value.EndsWith('\')) { $Value = $Value + '\' }
        return '"' + $Value + '"'
    }
    return $Value
}

# Runs a native program attached to this console (live output, password
# prompts work) and returns its exit code. Start-Process is used instead of the
# call operator so the program's output never ends up in a function result.
function Invoke-Streamed([string]$Exe, [string[]]$Arguments) {
    $quoted = @()
    foreach ($argument in $Arguments) { $quoted += (Format-Argument $argument) }
    $process = Start-Process -FilePath $Exe -ArgumentList ($quoted -join ' ') -NoNewWindow -PassThru
    # Touching Handle makes ExitCode available after the process ends (5.1 quirk).
    $null = $process.Handle
    $process.WaitForExit()
    return $process.ExitCode
}

# Runs one cmd.exe command line (used for "<" and ">" redirection of binary
# data: a PowerShell 5.1 pipeline would re-encode the bytes). File names are
# passed through environment variables (%NAME%) so that no path, whatever
# characters it contains, is ever quoted or re-encoded on the way.
function Invoke-CmdLine([string]$CommandLine, [string]$WorkingDirectory) {
    $cmd = Join-Path $env:SystemRoot 'System32\cmd.exe'
    $process = Start-Process -FilePath $cmd -ArgumentList ('/d /s /c "' + $CommandLine + '"') `
        -WorkingDirectory $WorkingDirectory -NoNewWindow -PassThru
    $null = $process.Handle
    $process.WaitForExit()
    return $process.ExitCode
}

function Write-UnixFile([string]$Path, [string]$Text) {
    $unix = $Text.Replace("`r`n", "`n")
    [IO.File]::WriteAllText($Path, $unix, (New-Object Text.UTF8Encoding($false)))
}

# The Linux-side bootstrap. Generated here (with LF line endings) so it works
# even when the repository was checked out with CRLF line endings.
$BootstrapScript = @'
#!/bin/bash
# Generated by Install-Spencetron.ps1. Runs as root.
#   bootstrap.sh staged <dir>  [provision options]   source tree already unpacked in <dir>
#   bootstrap.sh tgz    <file> [provision options]   unpack <file> first
# The source tree is removed afterwards; the exit code is the one of vm/provision.sh.
set -eu
set -o pipefail
mode="${1:-}"
src="${2:-}"
[ -n "$mode" ] && [ -n "$src" ] || { echo "bootstrap: usage: staged <dir> | tgz <file>" >&2; exit 1; }
shift 2
work=""
cleanup() { [ -z "$work" ] || rm -rf "$work"; }
trap cleanup EXIT
case "$mode" in
    staged)
        work="$src"
        ;;
    tgz)
        # /opt is writable by root only: no other account can pre-create or swap this directory.
        work=/opt/spencetron-src
        rm -rf "$work"
        mkdir -m 700 "$work"
        tar -C "$work" --no-same-owner --no-same-permissions -xzf "$src"
        rm -f "$src"
        ;;
    *)
        echo "bootstrap: unknown mode: $mode" >&2
        exit 1
        ;;
esac
if [ ! -f "$work/vm/provision.sh" ]; then
    echo "bootstrap: the Spencetron source did not arrive completely ($work/vm/provision.sh is missing)" >&2
    exit 1
fi
# A Windows checkout may have CRLF line endings: normalise every text file
# (grep -I skips binary files such as images).
find "$work" -type f -exec grep -Iq $'\r$' {} \; -exec sed -i 's/\r$//' {} +
chmod 755 "$work/vm/provision.sh" "$work/vm/gridctl"
rc=0
bash "$work/vm/provision.sh" "$@" || rc=$?
exit "$rc"
'@

# ---------------------------------------------------------------------------
# Settings: saved config.json + command line -> effective settings (pure)
# ---------------------------------------------------------------------------

function Get-Field($Object, [string]$Name, $Default) {
    if ($null -eq $Object) { return $Default }
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name) -and $null -ne $Object[$Name] -and ([string]$Object[$Name]) -ne '') { return $Object[$Name] }
        return $Default
    }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -ne $property -and $null -ne $property.Value -and ([string]$property.Value) -ne '') { return $property.Value }
    return $Default
}

function ConvertTo-Bool($Value) {
    if ($Value -is [bool]) { return $Value }
    return (@('true', '1', 'yes') -contains ([string]$Value).ToLower())
}

function ConvertTo-PortNumber($Value, [int]$Default) {
    $number = 0
    if ([int]::TryParse(([string]$Value).Trim(), [ref]$number) -and $number -ge 1 -and $number -le 65535) { return $number }
    return $Default
}

# Validates a parsed config.json. Returns a hashtable, or $null when the
# content cannot be trusted (then the installer behaves like a first install).
function ConvertTo-SavedSettings($Raw) {
    if ($null -eq $Raw) { return $null }
    $mode = [string](Get-Field $Raw 'mode' '')
    if ($mode -ne 'wsl' -and $mode -ne 'ssh') { return $null }
    $saved = @{
        mode              = $mode
        distro            = [string](Get-Field $Raw 'distro' '')
        sshHost           = [string](Get-Field $Raw 'sshHost' '')
        sshPort           = (ConvertTo-PortNumber (Get-Field $Raw 'sshPort' 22) 22)
        address           = [string](Get-Field $Raw 'address' '')
        port              = (ConvertTo-PortNumber (Get-Field $Raw 'port' 0) 0)
        withNode          = (ConvertTo-Bool (Get-Field $Raw 'withNode' $false))
        keepWindowsDrives = (ConvertTo-Bool (Get-Field $Raw 'keepWindowsDrives' $false))
        createdDistro     = (ConvertTo-Bool (Get-Field $Raw 'createdDistro' $false))
        # Not empty while an upgrade from that product was confirmed but has
        # not finished yet (see Assert-UpgradeConfirmed).
        upgradeFrom       = [string](Get-Field $Raw 'upgradeFrom' '')
    }
    if ($saved.upgradeFrom -ne $LegacyName) { $saved.upgradeFrom = '' }
    if ($saved.distro -ne '' -and $saved.distro -notmatch $NamePattern) { $saved.distro = '' }
    if ($saved.sshHost -ne '' -and $saved.sshHost -notmatch $SshHostPattern) { $saved.sshHost = '' }
    if ($mode -eq 'wsl' -and $saved.distro -eq '') { return $null }
    return $saved
}

function Read-SavedSettings([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try {
        $raw = (Get-Content -LiteralPath $Path -Raw) | ConvertFrom-Json
    }
    catch {
        Write-Warning "Ignoring the damaged settings file $Path"
        return $null
    }
    $saved = ConvertTo-SavedSettings $raw
    if ($null -eq $saved) { Write-Warning "Ignoring the settings file $Path (unknown content)" }
    return $saved
}

# What to say when saved Spencetron settings name another target than this run.
function Get-RetargetWarning($Saved) {
    $old = "the VM $($Saved.sshHost)"
    if ($Saved.mode -eq 'wsl') { $old = "the WSL distribution '$($Saved.distro)'" }
    return "An existing Spencetron installation in $old is recorded in $ConfigPath. It is NOT touched, but after this run the Spencetron shortcut opens the new target instead. Bots and settings do not move with it."
}

# Merges what the user typed ($Bound: a copy of $PSBoundParameters) with what
# the previous run saved. Explicit options always win; saved values are only
# inherited for the SAME target (same mode and same distribution / VM).
function Resolve-InstallSettings($Bound, $Saved) {
    $inherited = @()
    $warnings = @()

    $modeBound = $Bound.ContainsKey('Mode')
    if ($modeBound) { $mode = [string]$Bound['Mode'] }
    elseif ($Bound.ContainsKey('SshHost') -and -not $Bound.ContainsKey('Distro')) { $mode = 'ssh' }
    elseif ($Bound.ContainsKey('Distro') -and -not $Bound.ContainsKey('SshHost')) { $mode = 'wsl' }
    elseif ($null -ne $Saved) { $mode = $Saved.mode; $inherited += "mode $mode" }
    else { $mode = 'wsl' }
    if ($mode -ne 'wsl' -and $mode -ne 'ssh') { throw "Unknown mode '$mode'." }

    $savedSameMode = ($null -ne $Saved -and $Saved.mode -eq $mode)
    $distro = ''
    $sshHost = ''
    $sameTarget = $false
    if ($mode -eq 'wsl') {
        if ($Bound.ContainsKey('Distro')) { $distro = [string]$Bound['Distro'] }
        elseif ($savedSameMode) { $distro = $Saved.distro; $inherited += "distribution $distro" }
        else { $distro = $DefaultDistro }
        if ($distro -notmatch $NamePattern) { throw "Invalid distribution name: '$distro'" }
        $sameTarget = ($savedSameMode -and $Saved.distro -ieq $distro)
    }
    else {
        if ($Bound.ContainsKey('SshHost')) { $sshHost = [string]$Bound['SshHost'] }
        elseif ($savedSameMode -and $Saved.sshHost -ne '') { $sshHost = $Saved.sshHost; $inherited += "VM $sshHost" }
        if ($sshHost -notmatch $SshHostPattern) {
            throw "-SshHost must look like user@address (for example grid@192.168.1.50). Got: '$sshHost'"
        }
        $sameTarget = ($savedSameMode -and $Saved.sshHost -ieq $sshHost)
    }

    $portExplicit = $Bound.ContainsKey('Port')
    if ($portExplicit) { $port = [int]$Bound['Port'] }
    elseif ($sameTarget -and $Saved.port -gt 0) { $port = $Saved.port; if ($port -ne $DefaultPort) { $inherited += "port $port" } }
    else { $port = $DefaultPort }
    if ($port -lt 1 -or $port -gt 65535) { throw "Invalid port: $port" }

    $sshPort = 22
    if ($Bound.ContainsKey('SshPort')) { $sshPort = [int]$Bound['SshPort'] }
    elseif ($sameTarget -and $mode -eq 'ssh') { $sshPort = $Saved.sshPort; if ($sshPort -ne 22) { $inherited += "SSH port $sshPort" } }

    $withNode = $false
    if ($Bound.ContainsKey('WithNode')) { $withNode = [bool]$Bound['WithNode'] }
    elseif ($sameTarget -and $Saved.withNode) { $withNode = $true; $inherited += 'with Node.js' }

    $keepDrives = $false
    if ($mode -eq 'wsl') {
        if ($Bound.ContainsKey('KeepWindowsDrives')) { $keepDrives = [bool]$Bound['KeepWindowsDrives'] }
        elseif ($sameTarget -and $Saved.keepWindowsDrives) { $keepDrives = $true; $inherited += 'Windows drives kept mounted' }
    }

    $createdDistro = ($mode -eq 'wsl' -and $sameTarget -and $Saved.createdDistro)

    # An upgrade that an earlier run was allowed to start for this target.
    $upgradeFrom = ''
    if ($sameTarget) { $upgradeFrom = [string](Get-Field $Saved 'upgradeFrom' '') }

    if ($null -ne $Saved -and -not $sameTarget) { $warnings += (Get-RetargetWarning $Saved) }

    return @{
        mode              = $mode
        distro            = $distro
        sshHost           = $sshHost
        sshPort           = $sshPort
        port              = $port
        portExplicit      = $portExplicit
        withNode          = $withNode
        keepWindowsDrives = $keepDrives
        createdDistro     = $createdDistro
        upgradeFrom       = $upgradeFrom
        upgradeConfirmed  = ($upgradeFrom -ne '')
        sameTarget        = $sameTarget
        inherited         = $inherited
        warnings          = $warnings
    }
}

# Options for vm/provision.sh. --port is only passed when the user asked for a
# port: otherwise provision.sh keeps the one already configured in the VM.
# $ProvisionText is the content of the vm/provision.sh being installed.
function Get-ProvisionArgs($Settings, [string]$ProvisionText) {
    $list = @()
    if ($Settings.portExplicit) { $list += @('--port', [string]$Settings.port) }
    if ($Settings.withNode) { $list += '--with-node' }
    if ($Settings.mode -eq 'wsl' -and $Settings.keepWindowsDrives) {
        if ($ProvisionText.Contains($KeepDrivesOption)) { $list += $KeepDrivesOption }
    }
    return $list
}

# ssh mode: the provision.sh option that says who may reach the UI (it has no
# login). The remote shell expands ${SSH_CLIENT%% *} to the address this PC's
# ssh connection comes from; sudo would drop the variable, so it is expanded
# before sudo runs. No quotes on purpose (the value is an IP address, and
# Windows PowerShell mangles embedded double quotes in native arguments).
#   -AllowFrom auto    replace the stored list with this PC
#   -AllowFrom <list>  replace the stored list with <list>
#   (nothing)          keep the stored list; first installation: this PC
function Get-AllowFromOption([string]$Value) {
    if ($Value -eq '') { return '--allow-from-default=${SSH_CLIENT%% *}' }
    if ($Value -eq 'auto') { return '--allow-from=${SSH_CLIENT%% *}' }
    if ($Value -notmatch $AllowFromPattern) {
        throw "-AllowFrom must be 'auto' or a comma separated list of IP addresses / CIDRs (for example 192.168.1.20,192.168.1.0/24)."
    }
    return ('--allow-from=' + $Value)
}

# 'create' | 'remove' | 'none' for the sign-in Startup shortcut. Without
# -Autostart/-NoAutostart an existing shortcut is refreshed, never removed.
function Get-AutostartAction($Bound, [bool]$ShortcutExists) {
    $wantOn = ($Bound.ContainsKey('Autostart') -and [bool]$Bound['Autostart'])
    $wantOff = ($Bound.ContainsKey('NoAutostart') -and [bool]$Bound['NoAutostart'])
    if ($wantOn -and $wantOff) { throw 'Use either -Autostart or -NoAutostart, not both.' }
    if ($wantOff) { return 'remove' }
    if ($wantOn -or $ShortcutExists) { return 'create' }
    return 'none'
}

function Get-TarExcludeArguments {
    $parts = @()
    foreach ($pattern in $TarExcludes) { $parts += ('--exclude ' + $pattern) }
    return ($parts -join ' ')
}

# ---------------------------------------------------------------------------
# WSL
# ---------------------------------------------------------------------------

# Distribution names out of "wsl -l -q" output (error texts contain spaces;
# distribution names never do).
function Select-DistroNames([string[]]$Lines) {
    $names = @()
    foreach ($line in @($Lines)) {
        if ($null -eq $line) { continue }
        $name = ([string]$line).Trim()
        if ($name -match $NamePattern) { $names += $name }
    }
    return $names
}

function Get-WslDistros {
    return (Select-DistroNames (Invoke-Captured 'wsl.exe' @('-l', '-q')).Lines)
}

function Test-DistroInstalled([string]$Distro) {
    return (@(Get-WslDistros) -contains $Distro)
}

function Get-RunningDistros {
    return (Select-DistroNames (Invoke-Captured 'wsl.exe' @('-l', '--running', '-q')).Lines)
}

# First version number in "wsl --version" output (the label is localised;
# the WSL version is always the first line). $null when there is none.
function ConvertFrom-WslVersionText([string[]]$Lines) {
    foreach ($line in @($Lines)) {
        if ($null -eq $line) { continue }
        if (([string]$line) -match '(\d+)\.(\d+)\.(\d+)') {
            return (New-Object System.Version([int]$Matches[1], [int]$Matches[2], [int]$Matches[3]))
        }
    }
    return $null
}

function Get-WslVersion {
    $result = Invoke-Captured 'wsl.exe' @('--version')
    if ($result.Code -ne 0) { return $null }
    return (ConvertFrom-WslVersionText $result.Lines)
}

function Test-WslSupportsName($Version) {
    if ($null -eq $Version) { return $false }
    return ($Version -ge $MinWslForName)
}

function Invoke-WslCaptured([string]$Distro, [string[]]$Command) {
    return Invoke-Captured 'wsl.exe' (@('-d', $Distro, '-u', 'root', '--exec') + $Command)
}

function Stop-ForMissingWsl {
    if (Test-IsAdmin) {
        Write-Step 'Installing / updating WSL itself'
        [void](Invoke-Streamed 'wsl.exe' @('--install', '--no-distribution'))
        Stop-Install (@(
            'WSL itself was just installed or updated (see the output above).',
            'Restart Windows, then run this installer again (no administrator needed).',
            "If this message comes back, run 'wsl --update' and check that virtualization is enabled in the BIOS/UEFI."
        ) -join "`n")
    }
    Stop-Install (@(
        'WSL is not installed on this PC, or it is too old ("wsl --version" does not work).',
        'It needs administrator rights once:',
        '  1. Open "Windows PowerShell" with "Run as administrator".',
        '  2. Run:  wsl --install --no-distribution      (or: wsl --update)',
        '  3. Restart Windows.',
        '  4. Run this installer again (no administrator needed).'
    ) -join "`n")
}

# Installs a distribution from the Microsoft catalog under its catalog name.
function Install-CatalogDistro([string]$Distro = 'Ubuntu-24.04') {
    $code = Invoke-Streamed 'wsl.exe' @('--install', '-d', $Distro, '--no-launch')
    if ($code -ne 0) {
        if (-not (Test-IsAdmin)) {
            Stop-Install (@(
                "wsl --install failed (exit code $code).",
                'If WSL itself is not installed yet, it needs administrator rights once:',
                '  1. Open "Windows PowerShell" with "Run as administrator".',
                '  2. Run:  wsl --install --no-distribution',
                '  3. Restart Windows.',
                '  4. Run this installer again (no administrator needed).'
            ) -join "`n")
        }
        Stop-Install "wsl --install failed (exit code $code). Run 'wsl --update', restart Windows and try again."
    }
    if (Test-DistroInstalled $Distro) { return }

    # Store-packaged distributions are only registered on first launch.
    if ($Distro -eq 'Ubuntu-24.04') {
        $launcher = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\ubuntu2404.exe'
        if (Test-Path $launcher) {
            Write-Note 'Registering the distribution (first launch, no user account is created)'
            [void](Invoke-Streamed $launcher @('install', '--root'))
        }
    }
    if (Test-DistroInstalled $Distro) { return }

    Stop-Install (@(
        "WSL reported success but '$Distro' is not registered yet.",
        'This normally means Windows must restart to finish enabling WSL.',
        'Restart Windows, then run this installer again.'
    ) -join "`n")
}

# Creates the distribution $Name from Ubuntu 24.04 without ever touching a
# distribution that already exists.
function New-GridDistro([string]$Name, $WslVersion) {
    if ($Name -ieq $BaseDistro) {
        Write-Step "Installing WSL distribution $BaseDistro (downloads about 500 MB)"
        Install-CatalogDistro $BaseDistro
        return
    }

    if (Test-WslSupportsName $WslVersion) {
        Write-Step "Creating the dedicated WSL distribution '$Name' (Ubuntu 24.04, downloads about 500 MB)"
        $code = Invoke-Streamed 'wsl.exe' @('--install', '-d', $BaseDistro, '--name', $Name, '--no-launch')
        if (Test-DistroInstalled $Name) { return }
        Write-Note "'wsl --install --name' did not create '$Name' (exit code $code); trying export/import instead"
    }

    # Older WSL: install the catalog distribution, copy it under our own name
    # and remove the temporary original. Only allowed when the catalog name is
    # free, because the original is unregistered afterwards.
    if (Test-DistroInstalled $BaseDistro) {
        Stop-Install (@(
            "Spencetron wants its own WSL distribution called '$Name', but this version of WSL can only create it",
            "through '$BaseDistro', which already exists on this PC and will not be touched.",
            'Do one of these:',
            "  - Update WSL ('wsl --update', needs WSL 2.4.4 or later), then run this installer again. (recommended)",
            "  - Install Spencetron into your existing distribution on purpose:  -Distro $BaseDistro -Force",
            '    (bots then live inside that distribution, next to your own files)'
        ) -join "`n")
    }
    Write-Step "Creating the dedicated WSL distribution '$Name' (Ubuntu 24.04, downloads about 500 MB)"
    Install-CatalogDistro $BaseDistro
    $tar = Join-Path $env:TEMP ('spencetron-base-' + [Guid]::NewGuid().ToString('N') + '.tar')
    $target = Join-Path $AppDir 'distro'
    try {
        Write-Note "Copying $BaseDistro to '$Name' (wsl --export / --import)"
        $code = Invoke-Streamed 'wsl.exe' @('--export', $BaseDistro, $tar)
        if ($code -ne 0) { Stop-Install "wsl --export $BaseDistro failed (exit code $code)." }
        if (-not (Test-Path -LiteralPath $target)) { [void](New-Item -ItemType Directory -Path $target -Force) }
        $code = Invoke-Streamed 'wsl.exe' @('--import', $Name, $target, $tar, '--version', '2')
        if ($code -ne 0) { Stop-Install "wsl --import $Name failed (exit code $code). Enable virtualization in the BIOS/UEFI and run 'wsl --update'." }
    }
    finally {
        Remove-Item -LiteralPath $tar -Force -ErrorAction SilentlyContinue
        # Created by this function a moment ago (it did not exist before).
        [void](Invoke-Captured 'wsl.exe' @('--unregister', $BaseDistro))
    }
    if (-not (Test-DistroInstalled $Name)) {
        Stop-Install "The distribution '$Name' is not registered after the import. Run 'wsl --update', restart Windows and try again."
    }
}

function Set-DistroVersion2([string]$Distro) {
    $result = Invoke-Captured 'wsl.exe' @('-l', '-v')
    foreach ($line in $result.Lines) {
        $pattern = '^\s*\*?\s*' + [regex]::Escape($Distro) + '\s+\S+\s+(\d)\s*$'
        if ($line -match $pattern) {
            if ($Matches[1] -eq '1') {
                Write-Step "Converting $Distro to WSL 2"
                $code = Invoke-Streamed 'wsl.exe' @('--set-version', $Distro, '2')
                if ($code -ne 0) {
                    Stop-Install "Could not convert $Distro to WSL 2 (exit code $code). Enable virtualization in the BIOS/UEFI and run 'wsl --update'."
                }
            }
            return
        }
    }
}

function Test-WslSystemd([string]$Distro) {
    $result = Invoke-WslCaptured $Distro @('test', '-d', '/run/systemd/system')
    return ($result.Code -eq 0)
}

function Test-InDistro([string]$Distro, [string]$Flag, [string]$Path) {
    return ((Invoke-WslCaptured $Distro @('test', $Flag, $Path)).Code -eq 0)
}

# wsl.conf changes apply when the distribution starts again.
function Restart-Distro([string]$Distro) {
    Write-Note "Restarting $Distro so the new /etc/wsl.conf applies"
    [void](Invoke-Captured 'wsl.exe' @('--terminate', $Distro))
    Start-Sleep -Seconds 8
    if (Test-WslSystemd $Distro) { return }
    # --terminate is normally enough; some WSL versions only re-read wsl.conf
    # after a full shutdown. That stops EVERY distribution, so it is only done
    # when nothing else is running.
    $others = @(Get-RunningDistros | Where-Object { $_ -ine $Distro })
    if ($others.Count -gt 0) {
        Stop-Install (@(
            "systemd is still not running in $Distro. WSL has to be shut down completely for the change to apply,",
            "but other distributions are running: $($others -join ', ').",
            'Save your work there, then run:',
            '    wsl --shutdown',
            'and run this installer again.'
        ) -join "`n")
    }
    Write-Note 'systemd is still not running; shutting WSL down completely (wsl --shutdown; nothing else is running)'
    [void](Invoke-Captured 'wsl.exe' @('--shutdown'))
    Start-Sleep -Seconds 8
    [void](Test-WslSystemd $Distro)
}

# First of $Paths that passes "test $Flag" inside the distribution, else $Default.
function Find-InDistro([string]$Distro, [string]$Flag, [string[]]$Paths, [string]$Default) {
    foreach ($path in $Paths) {
        if (Test-InDistro $Distro $Flag $path) { return $path }
    }
    return $Default
}

# Is a NeonGrid installation (not yet migrated by the new vm/provision.sh, or
# only half way) inside the distribution? Read-only.
function Test-LegacyInsideDistro([string]$Distro) {
    return ((Find-InDistro $Distro '-e' @('/etc/neongrid', '/opt/neongrid') '') -ne '')
}

# Stops with an explanation unless $Distro may be provisioned: it is ours
# (marker), it already contains Spencetron or NeonGrid, or the user said -Force.
function Assert-DistroUsable([string]$Distro, [bool]$Forced) {
    $probe = Invoke-WslCaptured $Distro @('true')
    if ($probe.Code -ne 0) {
        Stop-Install (@(
            "Cannot start $Distro (exit code $($probe.Code)):",
            $probe.Text,
            "Try 'wsl --update', make sure virtualization is enabled in the BIOS/UEFI, then run again."
        ) -join "`n")
    }
    if (Test-InDistro $Distro '-e' $DedicatedMarker) {
        Write-Note "$Distro is Spencetron's own distribution"
        return
    }
    if (Test-InDistro $Distro '-d' '/etc/spencetron') {
        Write-Note "$Distro already contains Spencetron: updating it"
        return
    }
    if (Test-InDistro $Distro '-e' $LegacyDedicatedMarker) {
        Write-Note "$Distro is the distribution the $LegacyName installer created"
        return
    }
    if (Test-LegacyInsideDistro $Distro) {
        Write-Note "$Distro contains ${LegacyName}: upgrading it"
        return
    }
    $what = @(
        '  - Linux accounts for the bots (bot-*), a "spencetron" service account and a sudoers rule',
        '  - systemd units, an nftables firewall table, a desktop (XFCE), VNC and a browser (extra apt source)',
        '  - systemd is enabled in /etc/wsl.conf; Windows drives (/mnt/c) and Windows interop are switched OFF',
        '    in it (keep them with -KeepWindowsDrives, which lets every bot read and write your Windows files)',
        '  - the distribution is restarted (open sessions in it are closed) and converted to WSL 2 if needed'
    )
    if (-not $Forced) {
        Stop-Install ((@(
            "The WSL distribution '$Distro' already exists and was not created by Spencetron.",
            'Nothing was changed. Installing into it would add, inside that distribution:'
        ) + $what + @(
            '',
            "Recommended: let Spencetron use its own distribution (run the installer without -Distro, or with -Distro $DefaultDistro).",
            "To really use '$Distro', run the installer again with:  -Distro $Distro -Force"
        )) -join "`n")
    }
    Write-Warning "Installing into the existing distribution '$Distro' because -Force was given. This adds:"
    foreach ($line in $what) { Write-Host $line -ForegroundColor Yellow }
}

# Streams the repository and the bootstrap into the distribution over stdin
# (no /mnt/c, no wslpath: works with the Windows drives unmounted).
function Send-RepoToDistro([string]$Distro) {
    $stage = Join-Path $env:TEMP ('spencetron-install-' + [Guid]::NewGuid().ToString('N'))
    [void](New-Item -ItemType Directory -Path $stage)
    try {
        $env:SPENCETRON_TAR = Join-Path $stage 'spencetron-src.tar'
        $env:SPENCETRON_BOOT = Join-Path $stage 'spencetron-bootstrap.sh'
        Write-UnixFile $env:SPENCETRON_BOOT $BootstrapScript

        # tar.exe runs inside the repository and writes to stdout: it never sees a path.
        $code = Invoke-CmdLine ('tar.exe -cf - ' + (Get-TarExcludeArguments) + ' . > "%SPENCETRON_TAR%"') $RepoRoot
        if ($code -ne 0) { Stop-Install "tar failed (exit code $code)." }

        [void](Invoke-WslCaptured $Distro @('rm', '-rf', $LinuxWork, $LinuxBootstrap, $LegacyLinuxWork, $LegacyLinuxBootstrap))
        $made = Invoke-WslCaptured $Distro @('mkdir', '-m', '700', $LinuxWork)
        if ($made.Code -ne 0) { Stop-Install ("Cannot create $LinuxWork inside ${Distro}:`n" + $made.Text) }

        $prefix = 'wsl.exe -d ' + $Distro + ' -u root --exec '
        $code = Invoke-CmdLine ($prefix + 'tar -xf - -C ' + $LinuxWork + ' --no-same-owner --no-same-permissions < "%SPENCETRON_TAR%"') $stage
        if ($code -ne 0) { Stop-Install "Copying the repository into $Distro failed (tar exit code $code)." }
        $code = Invoke-CmdLine ($prefix + 'dd of=' + $LinuxBootstrap + ' status=none < "%SPENCETRON_BOOT%"') $stage
        if ($code -ne 0) { Stop-Install "Copying the bootstrap script into $Distro failed (exit code $code)." }
    }
    finally {
        Remove-Item Env:\SPENCETRON_TAR -ErrorAction SilentlyContinue
        Remove-Item Env:\SPENCETRON_BOOT -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-WslProvision([string]$Distro, [string[]]$ProvisionArgs) {
    Send-RepoToDistro $Distro
    $command = @('-d', $Distro, '-u', 'root', '--exec', 'bash', $LinuxBootstrap, 'staged', $LinuxWork) + $ProvisionArgs
    $code = Invoke-Streamed 'wsl.exe' $command
    [void](Invoke-WslCaptured $Distro @('rm', '-rf', $LinuxWork, $LinuxBootstrap))
    return $code
}

# provision.sh switches the Windows drives and interop off in /etc/wsl.conf.
# Make sure that is really in effect before bots can run.
function Complete-WslLockdown([string]$Distro, $Settings) {
    if ($Settings.keepWindowsDrives) {
        Write-Warning 'Windows drives and Windows interop stay available inside the distribution (-KeepWindowsDrives): every bot can read and WRITE your Windows files and start Windows programs as you.'
        return
    }
    $configured = Invoke-WslCaptured $Distro @('grep', '-qiE', '^[[:space:]]*enabled[[:space:]]*=[[:space:]]*false', '/etc/wsl.conf')
    if ($configured.Code -ne 0) {
        Write-Warning (@(
            "This version of vm/provision.sh did not switch off the Windows drives / interop in /etc/wsl.conf of $Distro.",
            'Until that is done every bot can read and WRITE your Windows files (/mnt/c) and start Windows programs as you.',
            "To lock it down by hand: add  [automount] enabled=false  and  [interop] enabled=false  to /etc/wsl.conf, then 'wsl --terminate $Distro'."
        ) -join "`n")
        return
    }
    # /opt/spencetron after the new provision.sh ran; the old place is only a
    # fallback for a Linux side that (still) lives under its previous name.
    $gridctl = Find-InDistro $Distro '-x' @('/opt/spencetron/vm/gridctl', '/opt/neongrid/vm/gridctl') '/opt/spencetron/vm/gridctl'
    for ($attempt = 0; $attempt -lt 2; $attempt++) {
        # WSL 3 keeps the interop handler registered whatever wsl.conf says:
        # gridctl switches it off in the kernel (also done at every boot).
        [void](Invoke-WslCaptured $Distro @($gridctl, 'wsl-lockdown'))
        $drives = ((Invoke-WslCaptured $Distro @('grep', '-q', 'drvfs', '/proc/mounts')).Code -eq 0)
        $interop = ((Invoke-WslCaptured $Distro @('grep', '-qsx', 'enabled', '/proc/sys/fs/binfmt_misc/WSLInterop', '/proc/sys/fs/binfmt_misc/WSLInterop-late')).Code -eq 0)
        if (-not $drives -and -not $interop) {
            Write-Note 'Windows drives are not mounted and Windows interop is off inside the distribution'
            return
        }
        if ($attempt -eq 0) {
            Write-Note "Restarting $Distro so the Windows-drive / interop lock-down takes effect"
            [void](Invoke-Captured 'wsl.exe' @('--terminate', $Distro))
            Start-Sleep -Seconds 8
        }
    }
    Write-Warning "Windows drives or interop are still active inside $Distro. Run 'wsl --shutdown' once (this stops all WSL distributions), then start Spencetron again."
}

# ---------------------------------------------------------------------------
# Upgrade from NeonGrid (the previous product name)
# ---------------------------------------------------------------------------

# Looks for an installation made by the NeonGrid installer. Read-only.
# Returns saved settings (as ConvertTo-SavedSettings does, plus source /
# migrated) or $null:
#   source 'config'  its Windows-side settings exist (WSL or ssh mode)
#   source 'distro'  no settings, but a WSL distribution with the default name
#                    exists and holds NeonGrid (or what an upgrade made of it,
#                    Spencetron: then migrated = $true and nothing is left to
#                    confirm). A distribution that holds neither is not one.
function Find-LegacyInstall {
    $found = $null
    if (Test-Path -LiteralPath $LegacyConfigPath) { $found = Read-SavedSettings $LegacyConfigPath }
    if ($null -ne $found) {
        $found.source = 'config'
        $found.migrated = $false
    }
    else {
        if (-not (Get-Command 'wsl.exe' -ErrorAction SilentlyContinue)) { return $null }
        if (-not (Test-DistroInstalled $LegacyDefaultDistro)) { return $null }
        $migrated = $false
        # A distribution that does not start is not judged from here: the
        # installer then stops at it instead of installing somewhere else.
        if ((Invoke-WslCaptured $LegacyDefaultDistro @('true')).Code -eq 0) {
            $inside = (Test-LegacyInsideDistro $LegacyDefaultDistro)
            $old = ($inside -or (Test-InDistro $LegacyDefaultDistro '-e' $LegacyDedicatedMarker))
            $new = ((Test-InDistro $LegacyDefaultDistro '-d' '/etc/spencetron') -or (Test-InDistro $LegacyDefaultDistro '-e' $DedicatedMarker))
            # Somebody's own distribution that happens to have this name.
            if (-not $old -and -not $new) { return $null }
            # Only the marker of the NeonGrid installer is left: NeonGrid was
            # uninstalled from it (its uninstaller keeps the distribution).
            # Nothing to upgrade, and nothing that says an upgrade took place.
            if (-not $inside -and -not $new) {
                Write-Note "(The WSL distribution '$LegacyDefaultDistro' holds no $LegacyName installation any more. It is not used; delete it with:  wsl --unregister $LegacyDefaultDistro)"
                return $null
            }
            # Upgraded already: Spencetron inside, nothing left under the old names.
            $migrated = (-not $inside)
        }
        $found = @{
            mode = 'wsl'; distro = $LegacyDefaultDistro; sshHost = ''; sshPort = 22; address = 'localhost'; port = 0
            withNode = $false; keepWindowsDrives = $false; createdDistro = $false
            source = 'distro'; migrated = $migrated
        }
    }
    # Whatever that file says: nothing was confirmed for Spencetron yet.
    $found.upgradeFrom = ''
    return $found
}

function Get-TargetText($Settings) {
    if ($Settings.mode -eq 'wsl') { return "the WSL distribution '$($Settings.distro)'" }
    return "the VM $($Settings.sshHost)"
}

# How to name the same target on the command line.
function Get-TargetOption($Settings) {
    if ($Settings.mode -eq 'wsl') { return ('-Distro ' + $Settings.distro) }
    return ('-Mode ssh -SshHost ' + $Settings.sshHost)
}

# Both a NeonGrid installation and a distribution with Spencetron's default
# name exist and the user named neither: do not guess which one is meant.
function Assert-LegacyNotAmbiguous($Settings) {
    if ($BoundParameters.ContainsKey('Distro') -or $BoundParameters.ContainsKey('SshHost')) { return }
    if ($Settings.mode -eq 'wsl' -and $Settings.distro -ieq $DefaultDistro) { return }
    if (-not (Get-Command 'wsl.exe' -ErrorAction SilentlyContinue)) { return }
    if (-not (Test-DistroInstalled $DefaultDistro)) { return }
    Stop-Install (@(
        "Two installations were found and there are no Spencetron settings ($ConfigPath) that say which one is yours:",
        "  - a $LegacyName installation in $(Get-TargetText $Settings)",
        "  - a WSL distribution called '$DefaultDistro'",
        'Nothing was changed. Say which one you mean:',
        "  $(Get-TargetOption $Settings)      the $LegacyName installation (it is upgraded and keeps its bots)",
        "  -Distro $DefaultDistro      the '$DefaultDistro' distribution (the $LegacyName installation is not touched)"
    ) -join "`n")
}

function Stop-ForMissingUpgradeDistro([string]$Distro) {
    Stop-Install (@(
        "The $LegacyName installation that is being upgraded lives in the WSL distribution '$Distro',",
        'but WSL does not list a distribution with that name. Nothing was created or changed.',
        "Check with 'wsl -l -v' (is WSL working? was the distribution renamed or removed?), then run this installer again.",
        "To install a new, empty Spencetron instead, name its distribution yourself:  -Distro $DefaultDistro"
    ) -join "`n")
}

# The upgrade of an existing NeonGrid installation is announced and needs a
# "yes": -Force, or a Spencetron config.json that says an earlier run was
# allowed to start it (so a re-run after a failure simply continues). There is
# no prompt: the installer also runs without a console. Changes nothing.
function Assert-UpgradeConfirmed($Settings) {
    $target = Get-TargetText $Settings
    $kept = @(
        'Everything is kept: the bots (Linux accounts, home folders, brain files), the database,',
        'providers and API keys, resources, routines, firewall rules and running desktops.'
    )
    if ($Settings.mode -eq 'wsl') {
        $kept += @(
            "The distribution keeps its name '$($Settings.distro)' and its disk stays where it is. No second",
            'distribution is created; nothing is exported, imported, renamed or unregistered.'
        )
        $backup = @(
            'Recommended first: a backup of the whole distribution (it is stopped while the backup runs,',
            'and the file is as big as everything in the distribution):',
            ('    wsl --export ' + $Settings.distro + ' "$env:USERPROFILE\' + $Settings.distro + '-backup.tar"')
        )
    }
    else {
        $kept += 'The VM is provisioned in place over ssh, like a normal update.'
        $movedFrom = [string](Get-Field $Settings 'movedFrom' '')
        if ($movedFrom -ne '') {
            $kept += @(
                "The $LegacyName settings on this PC name the VM $movedFrom. $($Settings.sshHost) holds a $LegacyName",
                'installation and is treated as that installation under a new address: its saved options',
                "are used, and the $LegacyName shortcuts of this PC are replaced by Spencetron ones."
            )
        }
        $backup = @('Recommended first: a snapshot of the VM in your hypervisor.')
    }
    $kept += @(
        "Your settings move to $ConfigPath. Only after the Linux side was upgraded are the",
        "$LegacyName shortcuts, autostart entry and launcher replaced by Spencetron ones."
    )
    if ($Settings.upgradeConfirmed -or $Force) {
        Write-Step "Upgrading the existing $LegacyName installation in $target to Spencetron"
        foreach ($line in $kept) { Write-Note $line }
        if ($Settings.upgradeConfirmed) { Write-Note 'Continuing the upgrade an earlier run started.' }
        return
    }
    Stop-Install ((@(
        "An existing $LegacyName installation was found in $target.",
        "$LegacyName is now called Spencetron: installing Spencetron UPGRADES that installation in place."
    ) + $kept + @('') + $backup + @(
        '',
        'Nothing was changed. To upgrade now, run the installer again with the same options plus -Force:',
        '    powershell -ExecutionPolicy Bypass -File .\windows\Install-Spencetron.ps1 -Force'
    )) -join "`n")
}

# ssh mode: is a NeonGrid installation (not migrated yet) inside the VM?
# Read-only, no sudo. Asked once, before the first Spencetron run against a VM
# that no saved settings identify (a new address, lost settings), so that the
# upgrade is announced and confirmed like everywhere else. Stops when the VM
# cannot be reached: nothing was changed at that point.
function Test-LegacyInsideVm($Settings) {
    if (-not (Get-Command 'ssh.exe' -ErrorAction SilentlyContinue)) {
        Stop-Install "ssh.exe was not found. Install the 'OpenSSH Client' optional feature (Settings > Apps > Optional features)."
    }
    $sshHost = [string]$Settings.sshHost
    $sshPort = [string]$Settings.sshPort
    Write-Step "Looking for an existing $LegacyName installation in the VM $sshHost (you may be asked for the VM password)"
    # (No double quotes: Windows PowerShell mangles them in native arguments.)
    $remote = 'if test -e /etc/neongrid || test -e /opt/neongrid ; then if test -d /etc/spencetron ; then exit 0 ; fi ; exit 42 ; fi ; exit 0'
    $code = Invoke-Streamed 'ssh.exe' @('-p', $sshPort, $sshHost, $remote)
    if ($code -eq 42) { return $true }
    if ($code -ne 0) {
        Stop-Install (@(
            "Cannot look into the VM $sshHost (ssh exit code $code). Nothing was changed.",
            'Check that the VM is running, that "sudo apt install openssh-server" was done in it,',
            "and that 'ssh -p $sshPort $sshHost' works from this PowerShell window."
        ) -join "`n")
    }
    Write-Note "No $LegacyName installation in it"
    return $false
}

function Get-WslServerPort([string]$Distro, [int]$Fallback) {
    # The new name first; the old file answers while the Linux side has not
    # been migrated (yet).
    $places = @(
        @('s/^SPENCETRON_PORT=//p', '/etc/spencetron/spencetron.env'),
        @('s/^NEONGRID_PORT=//p', '/etc/neongrid/neongrid.env')
    )
    foreach ($place in $places) {
        $result = Invoke-WslCaptured $Distro @('sed', '-n', $place[0], $place[1])
        if ($result.Code -ne 0 -or @($result.Lines).Count -eq 0) { continue }
        $found = ConvertTo-PortNumber $result.Lines[@($result.Lines).Count - 1] 0
        if ($found -gt 0) { return $found }
    }
    return $Fallback
}

function Install-ViaWsl($Settings) {
    $distro = $Settings.distro
    foreach ($tool in @('wsl.exe', 'tar.exe')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            Stop-Install "$tool was not found. Spencetron needs Windows 10 version 2004 (build 19041) or later, or Windows 11."
        }
    }
    if ($RepoRoot.StartsWith('\\')) {
        Stop-Install "The Spencetron folder is on a network path ($RepoRoot). Copy it to a local drive (for example C:\Spencetron) and run the installer from there."
    }

    Write-Step 'Checking WSL'
    $wslVersion = Get-WslVersion
    if ($null -ne $wslVersion) { Write-Note "WSL version $wslVersion" }
    $created = $Settings.createdDistro
    if (Test-DistroInstalled $distro) {
        # Before anything is changed (also before a WSL 1 -> 2 conversion).
        Assert-DistroUsable $distro ([bool]$Force)
        # A NeonGrid installation that was not found through its Windows-side
        # settings (for example -Distro <name> after they were lost).
        if ($Settings.upgradeFrom -eq '' -and (Test-LegacyInsideDistro $distro) -and -not (Test-InDistro $distro '-d' '/etc/spencetron')) {
            $Settings.upgradeFrom = $LegacyName
            Assert-UpgradeConfirmed $Settings
        }
    }
    else {
        # An upgrade keeps the existing distribution. It never creates one.
        if ($Settings.upgradeFrom -ne '') { Stop-ForMissingUpgradeDistro $distro }
        if ($null -eq $wslVersion) { Stop-ForMissingWsl }
        New-GridDistro $distro $wslVersion
        $probe = Invoke-WslCaptured $distro @('touch', $DedicatedMarker)
        if ($probe.Code -ne 0) {
            Stop-Install (@(
                "Cannot start $distro (exit code $($probe.Code)):",
                $probe.Text,
                "Try 'wsl --update', make sure virtualization is enabled in the BIOS/UEFI, then run again."
            ) -join "`n")
        }
        $created = $true
    }
    if (Test-InDistro $distro '-e' $DedicatedMarker) { $created = $true }
    elseif (Test-InDistro $distro '-e' $LegacyDedicatedMarker) {
        # Created by the NeonGrid installer: still the installer's own
        # distribution. The old marker is left alone.
        $created = $true
        [void](Invoke-WslCaptured $distro @('touch', $DedicatedMarker))
    }
    Set-DistroVersion2 $distro

    # The target is settled: remember it now so that a re-run after a failed
    # provisioning continues with the same distribution and options.
    $result = @{
        mode = 'wsl'; distro = $distro; sshHost = ''; sshPort = 22; address = 'localhost'; port = $Settings.port
        withNode = $Settings.withNode; keepWindowsDrives = $Settings.keepWindowsDrives; createdDistro = $created
        upgradeFrom = $Settings.upgradeFrom
    }
    Save-GridConfig $result

    Write-Step 'Copying Spencetron into the distribution and provisioning it'
    Write-Note 'First run downloads a desktop, VNC and a browser: 5-15 minutes.'
    $provisionArgs = @(Get-ProvisionArgs $Settings (Get-Content -LiteralPath (Join-Path $RepoRoot 'vm\provision.sh') -Raw))
    if ($Settings.keepWindowsDrives -and -not ($provisionArgs -contains $KeepDrivesOption)) {
        Write-Warning "This version of vm/provision.sh has no $KeepDrivesOption option; -KeepWindowsDrives is ignored."
    }

    $code = Invoke-WslProvision $distro $provisionArgs
    if ($code -eq 3) {
        # provision.sh enabled systemd in /etc/wsl.conf; it applies after a restart.
        Restart-Distro $distro
        $code = Invoke-WslProvision $distro $provisionArgs
        if ($code -eq 3) {
            Stop-Install (@(
                'systemd does not start inside WSL.',
                "Update WSL with 'wsl --update' (version 0.67.6 or later is required), run 'wsl --shutdown' and try again."
            ) -join "`n")
        }
    }
    if ($code -ne 0) {
        Stop-Install "Provisioning failed (exit code $code). The error is in the output above; fixing it and re-running this installer is safe."
    }

    Complete-WslLockdown $distro $Settings

    $result.port = Get-WslServerPort $distro $Settings.port
    return $result
}

# ---------------------------------------------------------------------------
# SSH (Hyper-V / VMware / VirtualBox / Parallels VM)
# ---------------------------------------------------------------------------

function Install-ViaSsh($Settings) {
    $sshHost = $Settings.sshHost
    $sshPort = [string]$Settings.sshPort
    foreach ($tool in @('ssh.exe', 'scp.exe', 'tar.exe')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            Stop-Install "$tool was not found. Install the 'OpenSSH Client' optional feature (Settings > Apps > Optional features); tar.exe ships with Windows 10 1803 and later."
        }
    }
    if ($RepoRoot.StartsWith('\\')) {
        Stop-Install "The Spencetron folder is on a network path ($RepoRoot). Copy it to a local drive (for example C:\Spencetron) and run the installer from there."
    }
    $address = $sshHost.Split('@')[1]
    $provisionArgs = @(Get-ProvisionArgs $Settings (Get-Content -LiteralPath (Join-Path $RepoRoot 'vm\provision.sh') -Raw))
    $allowOption = Get-AllowFromOption $AllowFrom

    Write-Step 'Packing the repository'
    $stage = Join-Path $env:TEMP ('spencetron-install-' + [Guid]::NewGuid().ToString('N'))
    [void](New-Item -ItemType Directory -Path $stage)
    try {
        $env:SPENCETRON_TAR = Join-Path $stage 'spencetron-src.tgz'
        Write-UnixFile (Join-Path $stage 'spencetron-bootstrap.sh') $BootstrapScript
        $code = Invoke-CmdLine ('tar.exe -czf - ' + (Get-TarExcludeArguments) + ' . > "%SPENCETRON_TAR%"') $RepoRoot
        if ($code -ne 0) { Stop-Install "tar failed (exit code $code)." }

        Write-Step "Copying to $sshHost (you may be asked for the VM password)"
        Push-Location -LiteralPath $stage
        try {
            # Relative names: scp would read "C:\..." as a remote host called C.
            $code = Invoke-Streamed 'scp.exe' @('-P', $sshPort, 'spencetron-src.tgz', 'spencetron-bootstrap.sh', ($sshHost + ':'))
        }
        finally {
            Pop-Location
        }
        if ($code -ne 0) {
            Stop-Install (@(
                "scp to $sshHost failed (exit code $code).",
                'Check that the VM is running, that "sudo apt install openssh-server" was done in it,',
                "and that 'ssh -p $sshPort $sshHost' works from this PowerShell window."
            ) -join "`n")
        }

        $result = @{
            mode = 'ssh'; distro = ''; sshHost = $sshHost; sshPort = $Settings.sshPort; address = $address; port = $Settings.port
            withNode = $Settings.withNode; keepWindowsDrives = $false; createdDistro = $false
            upgradeFrom = $Settings.upgradeFrom
        }
        # The VM is reachable: remember it for re-runs even if provisioning fails.
        Save-GridConfig $result

        Write-Step 'Provisioning the VM (you may be asked for the sudo password)'
        Write-Note 'First run downloads a desktop, VNC and a browser: 5-15 minutes.'
        $remote = 'sudo bash ./spencetron-bootstrap.sh tgz ./spencetron-src.tgz ' + $allowOption + ' ' + ($provisionArgs -join ' ') + ' ; rc=$? ; rm -f ./spencetron-bootstrap.sh ./spencetron-src.tgz ; exit $rc'
        $code = Invoke-Streamed 'ssh.exe' @('-t', '-p', $sshPort, $sshHost, $remote)
        if ($code -eq 3) {
            Stop-Install 'systemd is not running in that machine. Spencetron needs a normal Ubuntu 24.04 VM (not a container).'
        }
        if ($code -ne 0) {
            Stop-Install "Provisioning failed (exit code $code). The error is in the output above; fixing it and re-running this installer is safe."
        }
    }
    finally {
        Remove-Item Env:\SPENCETRON_TAR -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $result
}

# ---------------------------------------------------------------------------
# Windows side: launcher, config, shortcuts
# ---------------------------------------------------------------------------

function ConvertTo-ConfigObject($Settings) {
    return (New-Object PSObject -Property @{
        mode              = [string]$Settings.mode
        distro            = [string]$Settings.distro
        sshHost           = [string]$Settings.sshHost
        sshPort           = [int]$Settings.sshPort
        address           = [string]$Settings.address
        port              = [int]$Settings.port
        withNode          = [bool]$Settings.withNode
        keepWindowsDrives = [bool]$Settings.keepWindowsDrives
        createdDistro     = [bool]$Settings.createdDistro
        upgradeFrom       = [string](Get-Field $Settings 'upgradeFrom' '')
    })
}

function Save-GridConfig($Settings) {
    if (-not (Test-Path -LiteralPath $AppDir)) { [void](New-Item -ItemType Directory -Path $AppDir -Force) }
    ((ConvertTo-ConfigObject $Settings) | ConvertTo-Json) | Set-Content -LiteralPath $ConfigPath -Encoding ASCII
}

function New-GridShortcut([string]$Path, [string]$Arguments, [string]$Description) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $AppDir
    $shortcut.Description = $Description
    $shortcut.WindowStyle = 7
    $icon = Join-Path $AppDir 'spencetron.ico'
    if (Test-Path -LiteralPath $icon) {
        $shortcut.IconLocation = $icon + ',0'
    }
    else {
        $shortcut.IconLocation = (Join-Path $env:SystemRoot 'System32\shell32.dll') + ',18'
    }
    $shortcut.Save()
}

# '' for a folder this account does not have (service accounts, broken
# folder redirection).
function Get-ShortcutPath([string]$Folder, [string]$Name) {
    $directory = [Environment]::GetFolderPath($Folder)
    if ([string]::IsNullOrEmpty($directory)) { return '' }
    return (Join-Path $directory $Name)
}

function Get-ShortcutPaths {
    return @{
        desktop  = Get-ShortcutPath 'Desktop' 'Spencetron.lnk'
        programs = Get-ShortcutPath 'Programs' 'Spencetron.lnk'
        startup  = Get-ShortcutPath 'Startup' 'Spencetron (background).lnk'
    }
}

function Get-LegacyShortcutPaths {
    return @{
        desktop  = Get-ShortcutPath 'Desktop' 'NeonGrid.lnk'
        programs = Get-ShortcutPath 'Programs' 'NeonGrid.lnk'
        startup  = Get-ShortcutPath 'Startup' 'NeonGrid (background).lnk'
    }
}

# Is the Spencetron Windows side really there (launcher + settings for this
# target)? Asked before anything of NeonGrid's Windows side is removed.
function Test-NewWindowsSide($Settings) {
    if (-not (Test-Path -LiteralPath (Join-Path $AppDir 'Start-Spencetron.ps1'))) { return $false }
    $check = Read-SavedSettings $ConfigPath
    if ($null -eq $check -or $check.mode -ne [string]$Settings.mode) { return $false }
    if ($check.mode -eq 'wsl') { return ($check.distro -ieq [string]$Settings.distro) }
    return ($check.sshHost -ieq [string]$Settings.sshHost)
}

# Does the NeonGrid Windows side (shortcuts, launcher, settings) belong to the
# installation that is being upgraded? Not when its settings name another WSL
# distribution or the other mode: that is a separate NeonGrid installation,
# which an upgrade of this one leaves alone. Without readable settings it
# does, and so does a VM under another address (ssh mode: one VM per PC; said
# before the upgrade was confirmed).
function Test-LegacyWindowsSideOurs($Settings) {
    $other = $null
    if (Test-Path -LiteralPath $LegacyConfigPath) { $other = Read-SavedSettings $LegacyConfigPath }
    if ($null -eq $other) { return $true }
    if ($other.mode -ne [string]$Settings.mode) { return $false }
    if ($other.mode -eq 'wsl') { return ($other.distro -ieq [string]$Settings.distro) }
    return $true
}

# The keep-alive the NeonGrid launcher started holds the same distribution
# alive: the Spencetron launcher takes it over (same file format) instead of
# starting a second one. If it already has its own, the old one is stopped.
function Move-LegacyKeepAlive {
    $old = Join-Path $LegacyAppDir 'keepalive.pid'
    if (-not (Test-Path -LiteralPath $old)) { return }
    if (-not (Test-Path -LiteralPath $KeepAlivePidFile)) {
        try {
            Copy-Item -LiteralPath $old -Destination $KeepAlivePidFile -Force -ErrorAction Stop
            Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
            return
        }
        catch { }
    }
    else {
        # Taken over by an earlier run already (same process): only the old record goes.
        $oldId = [string](Get-Content -LiteralPath $old -ErrorAction SilentlyContinue | Select-Object -First 1)
        $newId = [string](Get-Content -LiteralPath $KeepAlivePidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($oldId.Trim() -ne '' -and $oldId.Trim() -eq $newId.Trim()) {
            Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
            return
        }
    }
    Stop-GridKeepAlive $old
}

# Removes what the NeonGrid installer put on the Windows side: its shortcuts
# and its launcher files, each by name. Never a folder that has anything in
# it: the folder may hold the disk of the distribution (distro\ext4.vhdx),
# which must stay exactly where WSL registered it.
function Remove-LegacyWindowsSide {
    $paths = Get-LegacyShortcutPaths
    foreach ($key in @('desktop', 'programs', 'startup')) {
        if ($paths[$key] -ne '') { Remove-Item -LiteralPath $paths[$key] -Force -ErrorAction SilentlyContinue }
    }
    foreach ($name in $LegacyAppFiles) {
        Remove-Item -LiteralPath (Join-Path $LegacyAppDir $name) -Force -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path -LiteralPath $LegacyAppDir)) { return }
    if (@(Get-ChildItem -LiteralPath $LegacyAppDir -Force).Count -eq 0) {
        Remove-Item -LiteralPath $LegacyAppDir -Force -ErrorAction SilentlyContinue
    }
    else {
        Write-Note "$LegacyAppDir is kept: what is left in it (the disk of the distribution, if it is there) is not the installer's to move."
    }
}

function Install-WindowsSide($Settings) {
    Write-Step 'Installing the Windows launcher'
    if (-not (Test-Path -LiteralPath $AppDir)) { [void](New-Item -ItemType Directory -Path $AppDir -Force) }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-Spencetron.ps1') -Destination (Join-Path $AppDir 'Start-Spencetron.ps1') -Force
    $iconSource = Join-Path $PSScriptRoot 'spencetron.ico'
    if (Test-Path -LiteralPath $iconSource) { Copy-Item -LiteralPath $iconSource -Destination (Join-Path $AppDir 'spencetron.ico') -Force }

    Save-GridConfig $Settings
    Write-Note "Settings saved to $ConfigPath"

    $launcher = Join-Path $AppDir 'Start-Spencetron.ps1'
    $arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $launcher + '"'
    $upgrading = ([string](Get-Field $Settings 'upgradeFrom' '') -ne '')
    try {
        $paths = Get-ShortcutPaths
        $hasStartup = ($paths.startup -ne '' -and (Test-Path -LiteralPath $paths.startup))
        # The NeonGrid autostart entry counts as "autostart is on": it is
        # replaced by a Spencetron one (also with -NoShortcuts, which would
        # otherwise switch the autostart off as a side effect of the upgrade).
        $legacyStartup = $false
        if ($upgrading -and (Test-LegacyWindowsSideOurs $Settings)) {
            $legacyPaths = Get-LegacyShortcutPaths
            $legacyStartup = ($legacyPaths.startup -ne '' -and (Test-Path -LiteralPath $legacyPaths.startup))
        }
        $action = Get-AutostartAction $BoundParameters ($hasStartup -or $legacyStartup)
        if ($action -eq 'remove' -and $hasStartup) {
            Remove-Item -LiteralPath $paths.startup -Force -ErrorAction SilentlyContinue
            Write-Note 'Sign-in autostart removed'
        }
        if (-not $NoShortcuts) {
            foreach ($key in @('desktop', 'programs')) {
                if ($paths[$key] -ne '') { New-GridShortcut $paths[$key] $arguments 'Open Spencetron' }
            }
            Write-Note 'Created Desktop and Start Menu shortcuts'
        }
        if ($action -eq 'create' -and $paths.startup -ne '' -and (-not $NoShortcuts -or $legacyStartup)) {
            New-GridShortcut $paths.startup ($arguments + ' -NoBrowser') 'Start the Spencetron VM at sign-in'
            Write-Note 'Spencetron starts in the background when you sign in (remove with -NoAutostart)'
        }
    }
    catch {
        Write-Warning ("Could not create shortcuts: " + $_.Exception.Message)
        Write-Warning ("Start Spencetron with: powershell -ExecutionPolicy Bypass -File `"$launcher`"")
        if ($upgrading) {
            Write-Warning "The $LegacyName shortcuts and launcher were left in place. Run this installer again to finish the upgrade."
        }
        return
    }
    if ($upgrading) { Complete-WindowsUpgrade $Settings }
}

# Last step of an upgrade from NeonGrid, after the Linux side was provisioned
# and the Spencetron launcher, settings and shortcuts were written: the
# NeonGrid ones go, and the settings stop saying that an upgrade is under way.
# Safe to repeat.
function Complete-WindowsUpgrade($Settings) {
    if (-not (Test-NewWindowsSide $Settings)) {
        Write-Warning "The Spencetron launcher or its settings could not be verified in $AppDir. The $LegacyName shortcuts and launcher were left in place; run this installer again."
        return
    }
    if (Test-LegacyWindowsSideOurs $Settings) {
        Write-Step "Replacing the $LegacyName shortcuts and launcher"
        Move-LegacyKeepAlive
        Remove-LegacyWindowsSide
    }
    else {
        Write-Note "The $LegacyName shortcuts and settings on this PC belong to another $LegacyName installation: left alone"
    }
    $Settings.upgradeFrom = ''
    Save-GridConfig $Settings
    Write-Note "The upgrade from $LegacyName is complete"
}

# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------

function Stop-GridKeepAlive([string]$PidFile = '') {
    if ($PidFile -eq '') { $PidFile = $KeepAlivePidFile }
    if (-not (Test-Path -LiteralPath $PidFile)) { return }
    $first = (Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    $id = 0
    if ([int]::TryParse(([string]$first).Trim(), [ref]$id)) {
        $process = Get-Process -Id $id -ErrorAction SilentlyContinue
        if ($null -ne $process -and $process.ProcessName -eq 'wsl') {
            Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

# $Legacy: the uninstalled installation is (also) a NeonGrid one, so its
# Windows side goes too. The disk of a distribution is never touched here:
# files are removed by name and folders only when they are empty.
function Remove-WindowsSide([bool]$Own = $true, [bool]$Legacy = $false) {
    Write-Step 'Removing the Windows launcher, settings and shortcuts'
    $folders = @()
    if ($Legacy) {
        Remove-LegacyWindowsSide
        $folders += @((Join-Path $LegacyAppDir 'distro'), $LegacyAppDir)
    }
    if ($Own) {
        Remove-OwnWindowsSide
        $folders += @((Join-Path $AppDir 'distro'), $AppDir)
    }
    # The folder may still hold the disk of the distribution (distro\ext4.vhdx):
    # only empty folders are removed.
    foreach ($folder in $folders) {
        if ((Test-Path -LiteralPath $folder) -and @(Get-ChildItem -LiteralPath $folder -Force).Count -eq 0) {
            Remove-Item -LiteralPath $folder -Force -ErrorAction SilentlyContinue
        }
    }
}

function Remove-OwnWindowsSide {
    $paths = Get-ShortcutPaths
    foreach ($key in @('desktop', 'programs', 'startup')) {
        if ($paths[$key] -ne '') { Remove-Item -LiteralPath $paths[$key] -Force -ErrorAction SilentlyContinue }
    }
    foreach ($name in @('Start-Spencetron.ps1', 'spencetron.ico', 'config.json', 'keepalive.pid')) {
        Remove-Item -LiteralPath (Join-Path $AppDir $name) -Force -ErrorAction SilentlyContinue
    }
}

function Uninstall-FromWsl($Settings) {
    $distro = $Settings.distro
    if (-not (Get-Command 'wsl.exe' -ErrorAction SilentlyContinue) -or -not (Test-DistroInstalled $distro)) {
        Write-Note "The WSL distribution '$distro' does not exist (anymore): nothing to remove inside WSL"
        return
    }
    $dedicated = ($Settings.createdDistro -or (Test-InDistro $distro '-e' $DedicatedMarker) -or (Test-InDistro $distro '-e' $LegacyDedicatedMarker))
    if ($RemoveDistro) {
        if (-not $dedicated) {
            Stop-Install (@(
                "'$distro' was not created by the Spencetron installer, so -RemoveDistro will not delete it.",
                'Run -Uninstall without -RemoveDistro to remove only Spencetron from inside it.'
            ) -join "`n")
        }
        Write-Step "Deleting the WSL distribution '$distro' with everything in it"
        [void](Invoke-Captured 'wsl.exe' @('--terminate', $distro))
        $code = Invoke-Streamed 'wsl.exe' @('--unregister', $distro)
        if ($code -ne 0) { Stop-Install "wsl --unregister $distro failed (exit code $code)." }
        return
    }

    Write-Step "Removing Spencetron from inside '$distro'"
    # The Linux side is under /opt/spencetron, or still under its previous name
    # when it was never upgraded.
    $script = '/opt/spencetron/vm/provision.sh'
    $supported = $false
    foreach ($candidate in @($script, '/opt/neongrid/vm/provision.sh')) {
        if ((Invoke-WslCaptured $distro @('grep', '-qs', '-e', '--uninstall', $candidate)).Code -eq 0) {
            $script = $candidate
            $supported = $true
            break
        }
    }
    $problem = ''
    if (-not $supported) {
        if ((Test-InDistro $distro '-d' '/etc/spencetron') -or (Test-LegacyInsideDistro $distro)) { $problem = "The Spencetron version installed in '$distro' has no uninstaller ($script --uninstall)." }
        else { Write-Note 'Spencetron is not installed inside it' }
    }
    else {
        $code = Invoke-Streamed 'wsl.exe' @('-d', $distro, '-u', 'root', '--exec', 'bash', $script, '--uninstall')
        if ($code -ne 0) { $problem = "The Linux-side uninstaller failed (exit code $code); see the output above." }
    }
    if ($problem -ne '') {
        $hint = ''
        if ($dedicated) { $hint = "`n'$distro' is Spencetron's own distribution: -Uninstall -RemoveDistro deletes it completely." }
        if (-not $Force) {
            Stop-Install ($problem + $hint + "`nNothing was removed on the Windows side. To remove the Windows side anyway, add -Force.")
        }
        Write-Warning ($problem + $hint)
    }
    elseif ($dedicated) {
        Write-Note "The (now empty) distribution '$distro' is kept. Delete it with:  wsl --unregister $distro"
    }
    # Our own distribution has nothing left to run; a personal one is left alone.
    if ($dedicated) { [void](Invoke-Captured 'wsl.exe' @('--terminate', $distro)) }
}

function Uninstall-FromSsh($Settings) {
    Write-Step "Removing Spencetron from the VM $($Settings.sshHost) (you may be asked for the VM and sudo passwords)"
    $problem = ''
    if (-not (Get-Command 'ssh.exe' -ErrorAction SilentlyContinue)) {
        $problem = 'ssh.exe was not found.'
    }
    else {
        # (No double quotes: Windows PowerShell mangles them in native arguments.)
        $remote = 'if sudo test -f /opt/spencetron/vm/provision.sh || ! sudo test -f /opt/neongrid/vm/provision.sh ; then sudo bash /opt/spencetron/vm/provision.sh --uninstall ; else sudo bash /opt/neongrid/vm/provision.sh --uninstall ; fi'
        $code = Invoke-Streamed 'ssh.exe' @('-t', '-p', [string]$Settings.sshPort, $Settings.sshHost, $remote)
        if ($code -ne 0) { $problem = "The Linux-side uninstaller failed or is not available in the installed version (exit code $code)." }
    }
    if ($problem -ne '') {
        $manual = "In the VM, run:  sudo bash /opt/spencetron/vm/provision.sh --uninstall   (/opt/neongrid/... for a $LegacyName that was never upgraded; or simply delete the VM)."
        if (-not $Force) {
            Stop-Install ($problem + "`n" + $manual + "`nNothing was removed on the Windows side. To remove the Windows side anyway, add -Force.")
        }
        Write-Warning ($problem + "`n" + $manual)
    }
}

function Invoke-Uninstall($Saved) {
    # "-Mode ssh" without -SshHost names no VM unless saved settings do: when
    # the Spencetron ones do not, the NeonGrid ones are asked before giving up.
    $settings = $null
    $resolveError = $null
    try { $settings = Resolve-InstallSettings $BoundParameters $Saved }
    catch { $resolveError = $_ }
    # An upgrade from NeonGrid that never finished: both Windows sides exist.
    $legacy = ($null -ne $settings -and $settings.upgradeFrom -ne '')
    $own = $true
    if ($null -eq $settings -or -not $settings.sameTarget) {
        # No Spencetron installation in that target. A NeonGrid one that was
        # never upgraded is removed the same way, when it is what was asked for.
        $found = Find-LegacyInstall
        $viaLegacy = $null
        if ($null -ne $found) {
            try { $viaLegacy = Resolve-InstallSettings $BoundParameters $found }
            catch { $viaLegacy = $null }
        }
        if ($null -ne $viaLegacy -and $viaLegacy.sameTarget) {
            Assert-LegacyNotAmbiguous $viaLegacy
            $settings = $viaLegacy
            $legacy = $true
            # A Spencetron installation somewhere else keeps its launcher.
            $own = ($null -eq $Saved)
            Write-Note "Removing the $LegacyName installation in $(Get-TargetText $settings) (it was never upgraded to Spencetron)"
        }
        elseif ($null -eq $settings) { throw $resolveError }
    }
    if ($null -eq $Saved -and -not $legacy -and -not $BoundParameters.ContainsKey('Distro') -and -not $BoundParameters.ContainsKey('SshHost')) {
        Write-Note "No saved settings in $ConfigPath; assuming the default WSL distribution '$DefaultDistro'"
    }
    Write-Host 'SPENCETRON uninstaller' -ForegroundColor Cyan
    if ($own) { Stop-GridKeepAlive }
    if ($legacy) { Stop-GridKeepAlive (Join-Path $LegacyAppDir 'keepalive.pid') }
    if ($settings.mode -eq 'wsl') { Uninstall-FromWsl $settings } else { Uninstall-FromSsh $settings }
    Remove-WindowsSide $own $legacy
    Write-Host ''
    Write-Host 'SPENCETRON was removed.' -ForegroundColor Cyan
    if (Test-Path -LiteralPath (Join-Path $AppDir 'local-llm.json')) {
        Write-Warning 'The local LLM set-up (Windows firewall rules, OLLAMA_HOST, Ollama and its models) is separate and still in place. To undo it:  powershell -ExecutionPolicy Bypass -File .\windows\Setup-LocalLLM.ps1 -Remove'
    }
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

# -LocalLLM: the guide is a script of its own (it can also be run later). Its
# outcome never turns a finished installation into a failed one.
function Invoke-LocalLlmGuide {
    $guide = Join-Path $PSScriptRoot 'Setup-LocalLLM.ps1'
    if (-not (Test-Path -LiteralPath $guide)) {
        Write-Warning "-LocalLLM: $guide is missing; the local LLM guide was not started."
        return
    }
    Write-Step 'Local LLM guide (-LocalLLM)'
    & (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $guide
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "The local LLM guide did not finish (see above). Spencetron itself is installed. Run the guide again any time:  powershell -ExecutionPolicy Bypass -File `"$guide`""
    }
}

function Invoke-Main {
    if ($RemoveDistro -and -not $Uninstall) { Stop-Install '-RemoveDistro only works together with -Uninstall.' }
    if ($LocalLLM -and $Uninstall) { Stop-Install '-LocalLLM cannot be combined with -Uninstall. To undo the local LLM set-up run Setup-LocalLLM.ps1 -Remove.' }
    $saved = Read-SavedSettings $ConfigPath
    if ($Uninstall) {
        Invoke-Uninstall $saved
        return
    }

    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'vm\provision.sh'))) {
        Stop-Install "This script must stay inside the Spencetron folder (expected $RepoRoot\vm\provision.sh)."
    }
    # "-Mode ssh" without -SshHost names no VM unless saved settings do: when
    # the Spencetron ones do not, the NeonGrid ones are asked before giving up.
    $settings = $null
    $resolveError = $null
    try { $settings = Resolve-InstallSettings $BoundParameters $saved }
    catch { $resolveError = $_ }
    # Fail on contradicting options before anything is installed.
    [void](Get-AutostartAction $BoundParameters $false)

    # No Spencetron installation in the target of this run: is it a NeonGrid
    # installation? Then this run upgrades it, with the settings it saved.
    $legacy = $null
    if ($null -eq $settings -or -not $settings.sameTarget) {
        $found = Find-LegacyInstall
        $viaLegacy = $null
        if ($null -ne $found) {
            try { $viaLegacy = Resolve-InstallSettings $BoundParameters $found }
            catch { $viaLegacy = $null }
        }
        if ($null -ne $viaLegacy -and $viaLegacy.sameTarget) {
            Assert-LegacyNotAmbiguous $viaLegacy
            # (what the Spencetron settings, if any, said about another target)
            if ($null -ne $settings) { $viaLegacy.warnings = @($settings.warnings) }
            elseif ($null -ne $saved) { $viaLegacy.warnings = @(Get-RetargetWarning $saved) }
            $viaLegacy.upgradeFrom = $LegacyName
            # Found by its name only and already upgraded inside: nothing left to confirm.
            $viaLegacy.upgradeConfirmed = ($found.source -eq 'distro' -and $found.migrated)
            $settings = $viaLegacy
            $legacy = $found
        }
        elseif ($null -eq $settings) { throw $resolveError }
        else {
            # $separate: a NeonGrid installation this run has nothing to do with.
            $separate = $found
            if ($settings.mode -eq 'ssh') {
                # ssh mode: is the VM that was named a NeonGrid VM? vm/provision.sh
                # would upgrade it in place, so look before the first run against
                # it. The NeonGrid settings may know that VM under an address it
                # no longer has: then their options (ssh port, UI port) apply.
                $candidate = $settings
                $moved = $null
                if ($null -ne $found -and $found.source -eq 'config' -and $found.mode -eq 'ssh') {
                    $renamed = $found.Clone()
                    $renamed.sshHost = $settings.sshHost
                    $moved = Resolve-InstallSettings $BoundParameters $renamed
                    $candidate = $moved
                }
                if (Test-LegacyInsideVm $candidate) {
                    if ($null -ne $moved) {
                        $moved.warnings = @($settings.warnings)
                        $moved.movedFrom = [string]$found.sshHost
                        $settings = $moved
                        $legacy = $found
                        $separate = $null
                    }
                    $settings.upgradeFrom = $LegacyName
                    $settings.upgradeConfirmed = $false
                }
            }
            if ($null -ne $separate) {
                $settings.warnings += "An existing $LegacyName installation in $(Get-TargetText $separate) was found. It is NOT touched and NOT upgraded by this run. To upgrade it (and keep its bots), run the installer with:  $(Get-TargetOption $separate)"
            }
        }
    }
    elseif ($settings.upgradeFrom -eq '' -and (Test-Path -LiteralPath $LegacyConfigPath)) {
        Write-Note "(Settings of a separate $LegacyName installation exist in $LegacyAppDir. This run does not touch it.)"
    }

    Write-Host 'SPENCETRON installer' -ForegroundColor Cyan
    Write-Note "Source: $RepoRoot"
    Write-Note "Mode:   $($settings.mode)"
    if ($settings.mode -eq 'wsl') { Write-Note "Distro: $($settings.distro)" } else { Write-Note "VM:     $($settings.sshHost)" }
    if ($settings.inherited.Count -gt 0) {
        $origin = 'the previous run'
        if ($null -ne $legacy) { $origin = "the $LegacyName installation" }
        Write-Note ("Using saved settings from ${origin}: " + ($settings.inherited -join ', '))
    }
    foreach ($warning in $settings.warnings) { Write-Warning $warning }
    if ($AllowFrom -ne '') {
        [void](Get-AllowFromOption $AllowFrom)      # fail on a bad value before anything is installed
        if ($settings.mode -eq 'wsl') {
            Write-Warning '-AllowFrom is ignored in WSL mode: Spencetron only listens on 127.0.0.1 inside the distribution, so only this PC can reach it.'
        }
    }

    # Before anything is changed (in WSL mode Install-ViaWsl also asks when it
    # finds NeonGrid inside a distribution that was named on the command line;
    # in ssh mode the VM was looked into above).
    if ($settings.upgradeFrom -ne '') {
        if ($settings.mode -eq 'wsl' -and (Get-Command 'wsl.exe' -ErrorAction SilentlyContinue) -and -not (Test-DistroInstalled $settings.distro)) {
            Stop-ForMissingUpgradeDistro $settings.distro
        }
        Assert-UpgradeConfirmed $settings
    }

    if ($settings.mode -eq 'wsl') {
        $result = Install-ViaWsl $settings
    }
    else {
        $result = Install-ViaSsh $settings
    }
    Install-WindowsSide $result

    $url = 'http://' + $result.address + ':' + $result.port + '/'
    Write-Host ''
    Write-Host '==============================================================' -ForegroundColor Cyan
    Write-Host ' SPENCETRON is installed' -ForegroundColor Cyan
    Write-Host '==============================================================' -ForegroundColor Cyan
    if ($settings.upgradeFrom -ne '') {
        Write-Host "  Upgraded:     from $LegacyName, in place. Bots, brain files and settings were kept."
        if ($result.mode -eq 'wsl') {
            Write-Host "                The WSL distribution is still called '$($result.distro)'."
        }
    }
    Write-Host "  Open:         the 'Spencetron' shortcut on your Desktop, or $url"
    Write-Host '  Login:        none. The window opens straight into the grid; there is no'
    Write-Host '                password and no setup token.'
    Write-Host '                (Only if you switched the password login on yourself, "Login:" in the'
    Write-Host '                provisioning output above says so and the window asks for it.)'
    if ($result.mode -eq 'wsl') {
        Write-Host '  Reachable:    from this PC only (127.0.0.1 inside WSL, through localhost forwarding).'
    }
    else {
        Write-Host '  Reachable:    see "UI reachable from" in the provisioning output above.'
        Write-Host '                Anything that can connect from there controls the bots.'
        Write-Host '                Change it with:  Install-Spencetron.ps1 -AllowFrom <auto | ip,ip/cidr>'
    }
    Write-Host ''

    if (-not $NoLaunch) {
        $launcher = Join-Path $AppDir 'Start-Spencetron.ps1'
        & (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $launcher
    }
    if ($LocalLLM) { Invoke-LocalLlmGuide }
}

# Dot-sourcing (". .\Install-Spencetron.ps1") only loads the functions (tests).
if ($MyInvocation.InvocationName -eq '.') { return }

$exitCode = 0
$previousEncoding = $null
try {
    # Linux programs answer in UTF-8; Windows PowerShell would decode their
    # output with the OEM code page otherwise. There may be no console at all.
    try {
        $previousEncoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
    }
    catch { $previousEncoding = $null }
    Invoke-Main
}
catch {
    Write-Host ''
    $needsConfirm = ([string]$_.Exception.Message) -like '*Nothing was changed. To upgrade now*'
    if ($needsConfirm) { Write-Host 'SPENCETRON UPGRADE - CONFIRMATION NEEDED (nothing has been changed)' -ForegroundColor Yellow }
    elseif ($Uninstall) { Write-Host 'SPENCETRON UNINSTALL FAILED' -ForegroundColor Red }
    else { Write-Host 'SPENCETRON INSTALL FAILED' -ForegroundColor Red }
    if ($needsConfirm) { Write-Host $_.Exception.Message -ForegroundColor Yellow }
    else { Write-Host $_.Exception.Message -ForegroundColor Red }
    Write-Host ''
    $exitCode = 1
}
finally {
    if ($null -ne $previousEncoding) {
        try { [Console]::OutputEncoding = $previousEncoding } catch { }
    }
}
exit $exitCode
