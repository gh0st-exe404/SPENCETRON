<#
.SYNOPSIS
    Runs the install / update / uninstall flow of Install-Spencetron.ps1,
    including the upgrade of an existing NeonGrid installation (WSL and ssh
    mode), against a simulated wsl.exe / ssh.exe. Needs no WSL, installs nothing
    and only writes below %TEMP%:

        powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\tests\Test-InstallFlow.ps1

    Exit code 0 = all checks passed.
#>
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$windowsDir = Split-Path -Parent $here
$sandbox = Join-Path $env:TEMP ('spencetron-flow-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path (Join-Path $sandbox 'tmp') -Force)
$realLocalAppData = $env:LOCALAPPDATA
$realTemp = $env:TEMP
$env:LOCALAPPDATA = Join-Path $sandbox 'appdata'
$env:TEMP = Join-Path $sandbox 'tmp'
$script:Failures = 0
$script:Checks = 0

function Check([string]$Name, $Actual, $Expected) {
    $script:Checks++
    $a = ($Actual | ConvertTo-Json -Compress -Depth 4)
    $e = ($Expected | ConvertTo-Json -Compress -Depth 4)
    if ($a -ne $e) {
        $script:Failures++
        Write-Host "FAIL  $Name`n      expected $e`n      actual   $a" -ForegroundColor Red
    }
}

. (Join-Path $windowsDir 'Install-Spencetron.ps1')

# A stand-in repository, so the test does not depend on the real vm/provision.sh.
$RepoRoot = Join-Path $sandbox 'repo'
[void](New-Item -ItemType Directory -Path (Join-Path $RepoRoot 'vm') -Force)
Set-Content -LiteralPath (Join-Path $RepoRoot 'vm\provision.sh') -Encoding ASCII -Value "#!/bin/bash`n# options: --port N --with-node --wsl-keep-windows-drives --uninstall`n"

# ---- the simulated WSL ------------------------------------------------------
$W = $null
function Reset-World($Version) {
    $script:W = @{
        version = $Version      # $null = WSL missing
        distros = @{}           # name -> @{ files = @{}; systemd = $false; pendingSystemd = $false; wslVersion = '2'; drvfs = $true; interop = $true; lockConfigured = $false; port = '7717' }
        running = @()
        log     = New-Object System.Collections.ArrayList
        provisionRuns = New-Object System.Collections.ArrayList
        provisionLocksDown = $true      # provision.sh writes [automount]/[interop] enabled=false
        provisionAppliesNow = $false    # ... and applies it without a restart
        systemdBroken = $false
        provisionFailCode = 0           # not 0: provision.sh fails with this code before it changes anything
        provisionKeepsLegacy = $false   # a provision.sh that leaves a NeonGrid Linux side under its old names
        sshRuns = New-Object System.Collections.ArrayList     # remote command lines given to ssh.exe
        sshProbes = New-Object System.Collections.ArrayList   # "is NeonGrid in that VM?" questions (read-only)
        vmLegacy = $false               # the VM behind ssh.exe holds a NeonGrid that was not migrated yet
        sshFailCode = 0                 # not 0: ssh.exe cannot reach the VM and ends with this code
    }
    # (test folders below the sandbox, never a real installation)
    Remove-Item -LiteralPath (Join-Path $env:LOCALAPPDATA 'Spencetron') -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $env:LOCALAPPDATA 'NeonGrid') -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $sandbox 'shell') -Recurse -Force -ErrorAction SilentlyContinue
}
function New-FakeDistro([string]$Name) {
    $W.distros[$Name] = @{ files = @{}; systemd = $false; pendingSystemd = $false; wslVersion = '2'; drvfs = $true; interop = $true; lockConfigured = $false; port = '7717' }
    return $W.distros[$Name]
}
# A distribution as the last NeonGrid release left it: provisioned, locked
# down, with a bot in it.
function New-LegacyDistro([string]$Name, [bool]$Dedicated) {
    $d = New-FakeDistro $Name
    $d.systemd = $true
    $d.lockConfigured = $true
    $d.drvfs = $false
    $d.interop = $false
    foreach ($path in @('/run/systemd/system', '/etc/neongrid', '/opt/neongrid', '/opt/neongrid/vm/provision.sh', '/opt/neongrid/vm/gridctl', '/home/bot-alpha/brain')) { $d.files[$path] = 1 }
    if ($Dedicated) { $d.files['/etc/.neongrid-dedicated'] = 1 }
    return $d
}
# The Windows side the NeonGrid installer left: launcher, settings, a running
# keep-alive record, shortcuts with autostart, and the disk of the distribution.
function New-LegacyWindowsSide($Config) {
    [void](New-Item -ItemType Directory -Path (Join-Path $LegacyAppDir 'distro') -Force)
    ($Config | ConvertTo-Json) | Set-Content -LiteralPath $LegacyConfigPath -Encoding ASCII
    foreach ($name in @('Start-NeonGrid.ps1', 'neongrid.ico')) { Set-Content -LiteralPath (Join-Path $LegacyAppDir $name) -Value 'old' -Encoding ASCII }
    Set-Content -LiteralPath (Join-Path $LegacyAppDir 'keepalive.pid') -Value @('999999', 'NeonGrid') -Encoding ASCII
    Set-Content -LiteralPath (Join-Path $LegacyAppDir 'distro\ext4.vhdx') -Value 'disk' -Encoding ASCII
    $paths = Get-LegacyShortcutPaths
    foreach ($key in @('desktop', 'programs', 'startup')) { Set-Content -LiteralPath $paths[$key] -Value 'old' -Encoding ASCII }
}
function Test-LegacyFile([string]$Name) { return (Test-Path -LiteralPath (Join-Path $LegacyAppDir $Name)) }
function Test-Shortcut([string]$Which, [string]$Key) {
    if ($Which -eq 'old') { $paths = Get-LegacyShortcutPaths } else { $paths = Get-ShortcutPaths }
    return (Test-Path -LiteralPath $paths[$Key])
}
function Find-Distro([string]$Name) {
    foreach ($key in @($W.distros.Keys)) { if ($key -ieq $Name) { return $W.distros[$key] } }
    return $null
}
function Invoke-FakeLinux($D, [string[]]$Command) {
    $c = $Command -join ' '
    switch -Regex ($c) {
        '^true$' { return @{ code = 0; out = @() } }
        '^test -[edxf] (\S+)$' { if ($D.files.ContainsKey($Matches[1])) { return @{ code = 0; out = @() } } else { return @{ code = 1; out = @() } } }
        '^touch (\S+)$' { $D.files[$Matches[1]] = 1; return @{ code = 0; out = @() } }
        '^mkdir -m 700 (\S+)$' { $D.files[$Matches[1]] = 1; return @{ code = 0; out = @() } }
        '^rm -rf (.+)$' { foreach ($p in $Matches[1].Split(' ')) { $D.files.Remove($p) }; return @{ code = 0; out = @() } }
        '^grep -qiE \S+ /etc/wsl\.conf$' { if ($D.lockConfigured) { return @{ code = 0; out = @() } } else { return @{ code = 1; out = @() } } }
        '^/opt/(spencetron|neongrid)/vm/gridctl wsl-lockdown$' { return @{ code = 0; out = @() } }
        '^grep -q drvfs /proc/mounts$' { if ($D.drvfs) { return @{ code = 0; out = @() } } else { return @{ code = 1; out = @() } } }
        '^grep -qsx enabled /proc/sys/fs/binfmt_misc/WSLInterop' { if ($D.interop) { return @{ code = 0; out = @() } } else { return @{ code = 1; out = @() } } }
        '^grep -qs -e --uninstall (\S+)$' { if ($D.files.ContainsKey($Matches[1])) { return @{ code = 0; out = @() } } else { return @{ code = 1; out = @() } } }
        '^sed -n s/\^SPENCETRON_PORT=//p /etc/spencetron/spencetron\.env$' {
            if ($D.files.ContainsKey('/etc/spencetron')) { return @{ code = 0; out = @($D.port) } }
            return @{ code = 2; out = @('sed: cannot read /etc/spencetron/spencetron.env: No such file or directory') }
        }
        '^sed -n s/\^NEONGRID_PORT=//p /etc/neongrid/neongrid\.env$' {
            if ($D.files.ContainsKey('/etc/neongrid')) { return @{ code = 0; out = @($D.port) } }
            return @{ code = 2; out = @('sed: cannot read /etc/neongrid/neongrid.env: No such file or directory') }
        }
        '^bash /opt/spencetron-bootstrap\.sh staged /opt/spencetron-src ?(.*)$' {
            $extra = $Matches[1]
            [void]$W.provisionRuns.Add($extra)
            if (-not $D.files.ContainsKey('/opt/spencetron-src') -or -not $D.files.ContainsKey('/opt/spencetron-bootstrap.sh')) { return @{ code = 127; out = @() } }
            if (-not $D.systemd) { $D.pendingSystemd = $true; return @{ code = 3; out = @() } }
            if ($W.provisionFailCode -ne 0) { return @{ code = $W.provisionFailCode; out = @() } }
            if ($D.files.ContainsKey('/etc/neongrid') -and $W.provisionKeepsLegacy) {
                # nothing is renamed inside
            }
            else {
                # the new provision.sh (vm/legacy-migrate) moves a NeonGrid Linux side to the
                # new names, the installer's marker included; the bots stay
                foreach ($old in @('/etc/neongrid', '/opt/neongrid', '/opt/neongrid/vm/provision.sh', '/opt/neongrid/vm/gridctl')) { $D.files.Remove($old) }
                if ($D.files.ContainsKey('/etc/.neongrid-dedicated')) {
                    $D.files.Remove('/etc/.neongrid-dedicated')
                    $D.files['/etc/.spencetron-dedicated'] = 1
                }
                $D.files['/etc/spencetron'] = 1
            }
            if ($extra -match '--port (\d+)') { $D.port = $Matches[1] }
            if ($W.provisionLocksDown -and $extra -notmatch '--wsl-keep-windows-drives') {
                $D.lockConfigured = $true
                if ($W.provisionAppliesNow) { $D.drvfs = $false; $D.interop = $false }
            }
            return @{ code = 0; out = @() }
        }
        '^bash /opt/(spencetron|neongrid)/vm/provision\.sh --uninstall$' {
            foreach ($old in @('/etc/spencetron', '/etc/neongrid', '/opt/neongrid', '/opt/neongrid/vm/provision.sh', '/opt/neongrid/vm/gridctl', '/home/bot-alpha/brain')) { $D.files.Remove($old) }
            return @{ code = 0; out = @() }
        }
    }
    throw "simulated Linux: unexpected command: $c"
}
function Invoke-FakeWsl([string[]]$A) {
    [void]$W.log.Add(($A -join ' '))
    $c = $A -join ' '
    if ($null -eq $W.version) { return @{ code = 1; out = @('The Windows Subsystem for Linux is not installed.') } }
    if ($c -eq '--version') { return @{ code = 0; out = @("WSL version: $($W.version).0", 'Kernel version: 6.6.87.2-1') } }
    if ($c -eq '-l -q') { return @{ code = 0; out = @($W.distros.Keys) } }
    if ($c -eq '-l --running -q') { return @{ code = 0; out = @($W.running) } }
    if ($c -eq '-l -v') {
        $out = @('  NAME      STATE     VERSION')
        foreach ($key in $W.distros.Keys) { $out += ('  ' + $key + '    Stopped    ' + $W.distros[$key].wslVersion) }
        return @{ code = 0; out = $out }
    }
    if ($c -match '^--install -d Ubuntu-24\.04 --name (\S+) --no-launch$') {
        if ([Version]$W.version -lt [Version]'2.4.4') { return @{ code = 1; out = @('Invalid command line argument: --name') } }
        [void](New-FakeDistro $Matches[1]); return @{ code = 0; out = @() }
    }
    if ($c -match '^--install -d (\S+) --no-launch$') { [void](New-FakeDistro $Matches[1]); return @{ code = 0; out = @() } }
    if ($c -match '^--export (\S+) ') { if ($null -eq (Find-Distro $Matches[1])) { return @{ code = 1; out = @() } }; return @{ code = 0; out = @() } }
    if ($c -match '^--import (\S+) .* --version 2$') { [void](New-FakeDistro $Matches[1]); return @{ code = 0; out = @() } }
    if ($c -match '^--unregister (\S+)$') { $W.distros.Remove($Matches[1]); return @{ code = 0; out = @() } }
    if ($c -match '^--set-version (\S+) 2$') { (Find-Distro $Matches[1]).wslVersion = '2'; return @{ code = 0; out = @() } }
    if ($c -match '^--terminate (\S+)$') {
        $d = Find-Distro $Matches[1]
        if ($null -ne $d) {
            if ($d.pendingSystemd -and -not $W.systemdBroken) { $d.systemd = $true; $d.files['/run/systemd/system'] = 1 }
            if ($d.lockConfigured) { $d.drvfs = $false; $d.interop = $false }
        }
        return @{ code = 0; out = @() }
    }
    if ($c -eq '--shutdown') { return @{ code = 0; out = @() } }
    if ($c -match '^-d (\S+) -u root --exec (.+)$') {
        $d = Find-Distro $Matches[1]
        if ($null -eq $d) { return @{ code = 1; out = @('There is no distribution with the supplied name.') } }
        $skip = 5
        return (Invoke-FakeLinux $d @($A | Select-Object -Skip $skip))
    }
    throw "simulated wsl.exe: unexpected arguments: $c"
}
function wsl.exe {
    $r = Invoke-FakeWsl ([string[]]$args)
    $global:LASTEXITCODE = $r.code
    foreach ($line in $r.out) { $line }
}
function Invoke-Streamed([string]$Exe, [string[]]$Arguments) {
    if ($Exe -eq 'scp.exe') { [void]$W.log.Add('scp.exe ' + ($Arguments -join ' ')); return 0 }
    if ($Exe -eq 'ssh.exe') {
        [void]$W.log.Add('ssh.exe ' + ($Arguments -join ' '))
        if ($W.sshFailCode -ne 0) { return $W.sshFailCode }
        $remote = $Arguments[$Arguments.Count - 1]
        if ($remote -like 'if test -e /etc/neongrid *') {
            # the installer looks into the VM: exit 42 = NeonGrid inside
            [void]$W.sshProbes.Add(($Arguments -join ' '))
            if ($remote -match 'sudo|rm |mv |>') { throw 'the look into the VM must be read-only' }
            if ($W.vmLegacy) { return 42 }
            return 0
        }
        [void]$W.sshRuns.Add($remote)
        # the new provision.sh migrates a NeonGrid it finds
        if ($remote -like 'sudo bash ./spencetron-bootstrap.sh *') { $W.vmLegacy = $false }
        return 0
    }
    if ($Exe -ne 'wsl.exe') { throw "unexpected program: $Exe" }
    return (Invoke-FakeWsl $Arguments).code
}
# Found by the installer's "is the OpenSSH client there?" check; never run
# (Invoke-Streamed above stands in for them).
function ssh.exe { throw 'ssh.exe must not be run directly' }
function scp.exe { throw 'scp.exe must not be run directly' }
# Shortcuts land below the sandbox, as plain files.
function Get-ShortcutPath([string]$Folder, [string]$Name) {
    $directory = Join-Path (Join-Path $sandbox 'shell') $Folder
    if (-not (Test-Path -LiteralPath $directory)) { [void](New-Item -ItemType Directory -Path $directory -Force) }
    return (Join-Path $directory $Name)
}
function New-GridShortcut([string]$Path, [string]$Arguments, [string]$Description) {
    Set-Content -LiteralPath $Path -Value $Arguments -Encoding ASCII
}
function Invoke-CmdLine([string]$CommandLine, [string]$WorkingDirectory) {
    [void]$W.log.Add('CMD ' + $CommandLine)
    if ($CommandLine -match '^tar\.exe -c(z)?f - .* \. > "%SPENCETRON_TAR%"$') {
        if ($WorkingDirectory -ne $RepoRoot) { throw 'tar must run inside the repository' }
        return 0
    }
    if ($CommandLine -match '^wsl\.exe -d (\S+) -u root --exec tar -xf - -C /opt/spencetron-src --no-same-owner --no-same-permissions < "%SPENCETRON_TAR%"$') {
        if (-not (Find-Distro $Matches[1]).files.ContainsKey('/opt/spencetron-src')) { return 2 }
        return 0
    }
    if ($CommandLine -match '^wsl\.exe -d (\S+) -u root --exec dd of=/opt/spencetron-bootstrap\.sh status=none < "%SPENCETRON_BOOT%"$') {
        if (-not (Test-Path -LiteralPath $env:SPENCETRON_BOOT)) { throw 'bootstrap file missing' }
        (Find-Distro $Matches[1]).files['/opt/spencetron-bootstrap.sh'] = 1
        return 0
    }
    throw "unexpected cmd line: $CommandLine"
}
function Test-IsAdmin { return $false }
function Start-Sleep { }

# Runs the installer's main function like the command line would.
function Invoke-Installer($Bound) {
    $script:BoundParameters = $Bound
    $script:Force = [bool]($Bound.ContainsKey('Force') -and $Bound['Force'])
    $script:Uninstall = [bool]($Bound.ContainsKey('Uninstall') -and $Bound['Uninstall'])
    $script:RemoveDistro = [bool]($Bound.ContainsKey('RemoveDistro') -and $Bound['RemoveDistro'])
    $script:NoShortcuts = [bool]($Bound.ContainsKey('NoShortcuts') -and $Bound['NoShortcuts'])
    $script:NoLaunch = $true
    $W.log.Clear()
    $W.provisionRuns.Clear()
    $W.sshRuns.Clear()
    $W.sshProbes.Clear()
    try {
        [void](Invoke-Main 6>$null 3>$null)
        return ''
    }
    catch {
        return $_.Exception.Message
    }
}
function Read-Config { return ((Get-Content -LiteralPath $ConfigPath -Raw) | ConvertFrom-Json) }
function Log-Has([string]$Pattern) { return (@($W.log | Where-Object { $_ -match $Pattern }).Count -gt 0) }

try {
    # 1. fresh PC with current WSL: dedicated distro via --name, systemd restart, lock-down restart
    Reset-World '2.5.9'
    [void](New-FakeDistro 'Ubuntu-24.04')          # the user's own distribution
    $W.distros['Ubuntu-24.04'].files['/home/me/work'] = 1
    $err = Invoke-Installer @{}
    Check '1 no error' $err ''
    Check '1 dedicated distro created' ($null -ne (Find-Distro 'Spencetron')) $true
    Check '1 used --name' (Log-Has '^--install -d Ubuntu-24\.04 --name Spencetron --no-launch$') $true
    Check '1 personal distro never addressed' (Log-Has '(-d|--terminate|--unregister|--export|--set-version) Ubuntu-24\.04( |$)(?!--name)') $false
    Check '1 personal distro untouched' @($W.distros['Ubuntu-24.04'].files.Keys) @('/home/me/work')
    Check '1 no wslpath, no /mnt' (Log-Has 'wslpath|/mnt/') $false
    Check '1 no --shutdown needed' (Log-Has '^--shutdown$') $false
    Check '1 provision ran twice (systemd restart) without --port' @($W.provisionRuns) @('', '')
    Check '1 marker written' (Find-Distro 'Spencetron').files.ContainsKey('/etc/.spencetron-dedicated') $true
    Check '1 staging cleaned up' ((Find-Distro 'Spencetron').files.ContainsKey('/opt/spencetron-src') -or (Find-Distro 'Spencetron').files.ContainsKey('/opt/spencetron-bootstrap.sh')) $false
    Check '1 lock-down in effect' @((Find-Distro 'Spencetron').drvfs, (Find-Distro 'Spencetron').interop) @($false, $false)
    $c = Read-Config
    Check '1 config' @($c.mode, $c.distro, $c.port, $c.createdDistro, $c.keepWindowsDrives) @('wsl', 'Spencetron', 7717, $true, $false)
    Check '1 launcher copied' (Test-Path -LiteralPath (Join-Path $AppDir 'Start-Spencetron.ps1')) $true
    Check '1 temp files removed' @(Get-ChildItem -LiteralPath $env:TEMP -Force).Count 0
    Check '1 fresh install: no upgrade recorded, nothing of NeonGrid created' @($c.upgradeFrom, (Test-Path -LiteralPath $LegacyAppDir), (Test-Shortcut 'old' 'desktop')) @('', $false, $false)
    Check '1 shortcuts, no autostart' @((Test-Shortcut 'new' 'desktop'), (Test-Shortcut 'new' 'programs'), (Test-Shortcut 'new' 'startup')) @($true, $true, $false)

    # 2. plain re-run = update of the same distro, nothing recreated, port untouched
    (Find-Distro 'Spencetron').port = '7800'     # changed inside the VM meanwhile
    $err = Invoke-Installer @{}
    Check '2 no error' $err ''
    Check '2 nothing installed' (Log-Has '^--install|^--import|^--unregister') $false
    Check '2 provision once, no --port' @($W.provisionRuns) @('')
    Check '2 no restart needed' (Log-Has '^--terminate') $false
    Check '2 config follows the real port' (Read-Config).port 7800

    # 3. explicit port is passed on and saved
    $err = Invoke-Installer @{ Port = 7900 }
    Check '3 no error' $err ''
    Check '3 --port passed' @($W.provisionRuns) @('--port 7900')
    Check '3 config port' (Read-Config).port 7900
    $err = Invoke-Installer @{}
    Check '3b later plain re-run keeps 7900 without forcing it' @(@($W.provisionRuns), (Read-Config).port) @(@(''), 7900)

    # 4. existing personal distro: refused without -Force, nothing changed
    Reset-World '2.5.9'
    $mine = New-FakeDistro 'Ubuntu-24.04'
    $mine.wslVersion = '1'
    $err = Invoke-Installer @{ Distro = 'Ubuntu-24.04' }
    Check '4 refused' ($err -like "*already exists and was not created by Spencetron*-Distro Ubuntu-24.04 -Force*") $true
    Check '4 not converted, not provisioned, not restarted' (Log-Has '--set-version|bash|--terminate|--shutdown|touch|mkdir') $false
    Check '4 no config written' (Test-Path -LiteralPath $ConfigPath) $false
    $err = Invoke-Installer @{ Distro = 'Ubuntu-24.04'; Force = $true }
    Check '4b -Force installs' $err ''
    Check '4b converted to WSL 2' $mine.wslVersion '2'
    Check '4b not marked as dedicated' @($mine.files.ContainsKey('/etc/.spencetron-dedicated'), (Read-Config).createdDistro) @($false, $false)
    $err = Invoke-Installer @{}
    Check '4c update needs no -Force (distro from config, /etc/spencetron present)' $err ''
    $err = Invoke-Installer @{ Uninstall = $true; RemoveDistro = $true }
    Check '4d -RemoveDistro refuses a personal distro' ($err -like '*was not created by the Spencetron installer*') $true
    Check '4d still registered' ($null -ne (Find-Distro 'Ubuntu-24.04')) $true
    Check '4d windows side kept' (Test-Path -LiteralPath $ConfigPath) $true
    $err = Invoke-Installer @{ Uninstall = $true }
    Check '4e uninstall without Linux uninstaller stops' ($err -like '*has no uninstaller*add -Force*') $true
    Check '4e windows side kept' (Test-Path -LiteralPath $ConfigPath) $true
    $mine.files['/opt/spencetron/vm/provision.sh'] = 1
    $err = Invoke-Installer @{ Uninstall = $true }
    Check '4f uninstall' $err ''
    Check '4f Linux side removed, distro kept and not terminated' @($mine.files.ContainsKey('/etc/spencetron'), ($null -ne (Find-Distro 'Ubuntu-24.04')), (Log-Has '^--terminate|^--unregister')) @($false, $true, $false)
    Check '4f windows side removed' (Test-Path -LiteralPath $AppDir) $false

    # 5. old WSL (no --name)
    Reset-World '2.3.26'
    [void](New-FakeDistro 'Ubuntu-24.04')
    $err = Invoke-Installer @{}
    Check '5 refuses to go through an existing Ubuntu-24.04' ($err -like '*already exists on this PC and will not be touched*wsl --update*') $true
    Check '5 nothing touched' (Log-Has '--export|--import|--unregister|--install|-d Ubuntu-24\.04 ') $false
    Reset-World '2.3.26'
    $err = Invoke-Installer @{}
    Check '5b export/import route' $err ''
    Check '5b order' @($W.log | Where-Object { $_ -match '^--(install|export|import|unregister)' } | ForEach-Object { $_.Split(' ')[0] }) @('--install', '--export', '--import', '--unregister')
    Check '5b only Spencetron remains' @($W.distros.Keys) @('Spencetron')
    Check '5b imported below the app folder' (Log-Has ('^--import Spencetron ' + [regex]::Escape((Join-Path $AppDir 'distro')) + ' ')) $true
    Check '5b created' (Read-Config).createdDistro $true

    # 6. failed provisioning is remembered: plain re-run continues with the same custom target
    Reset-World '2.5.9'
    $W.provisionLocksDown = $false
    $err = Invoke-Installer @{ Distro = 'Grid2'; Port = 7800; WithNode = $true; KeepWindowsDrives = $true }
    Check '6 ok' $err ''
    Check '6 args' $W.provisionRuns[1] '--port 7800 --with-node --wsl-keep-windows-drives'
    Check '6 drives kept on request' (Find-Distro 'Grid2').drvfs $true
    $err = Invoke-Installer @{}
    Check '6b re-run' @($err, @($W.distros.Keys), @($W.provisionRuns)) @('', @('Grid2'), @('--with-node --wsl-keep-windows-drives'))
    $c = Read-Config
    Check '6b config' @($c.distro, $c.port, $c.withNode, $c.keepWindowsDrives) @('Grid2', 7800, $true, $true)
    $err = Invoke-Installer @{ KeepWindowsDrives = $false }
    Check '6c opt-out can be withdrawn' @($err, @($W.provisionRuns), (Read-Config).keepWindowsDrives) @('', @('--with-node'), $false)

    # 7. WSL missing, not administrator: instructions, nothing run
    Reset-World $null
    $err = Invoke-Installer @{}
    Check '7 instructions' ($err -like '*WSL is not installed*wsl --install --no-distribution*') $true
    Check '7 nothing installed' (Log-Has '--install') $false

    # 8. dedicated distro: uninstall + remove
    Reset-World '2.5.9'
    $W.provisionAppliesNow = $true
    $err = Invoke-Installer @{}
    Check '8 install' $err ''
    Check '8 lock-down applied by provision.sh: no extra restart' @($W.log | Where-Object { $_ -match '^--terminate' }).Count 1
    Remove-Item -LiteralPath $ConfigPath -Force      # even with the settings lost ...
    $err = Invoke-Installer @{}
    Check '8b re-run without config finds its own distro' @($err, @($W.distros.Keys), (Read-Config).createdDistro) @('', @('Spencetron'), $true)
    $err = Invoke-Installer @{ Uninstall = $true; RemoveDistro = $true }
    Check '8c removed' @($err, $W.distros.Count, (Test-Path -LiteralPath $AppDir)) @('', 0, $false)

    # 9. systemd never comes up while other distributions run: no silent wsl --shutdown
    Reset-World '2.5.9'
    [void](New-FakeDistro 'Work')
    $W.running = @('Work', 'Spencetron')
    $W.systemdBroken = $true
    $err = Invoke-Installer @{}
    Check '9 asks instead of shutting everything down' ($err -like '*other distributions are running: Work*wsl --shutdown*') $true
    Check '9 no shutdown' (Log-Has '^--shutdown$') $false
    $W.running = @('Spencetron')
    $err = Invoke-Installer @{}
    Check '9b alone: shutdown is used' (Log-Has '^--shutdown$') $true

    # ---- upgrading an existing NeonGrid installation ---------------------------
    $changes = 'bash|mkdir|touch|rm -rf|--terminate|--shutdown|--install|--import|--export|--unregister|--set-version|scp\.exe|ssh\.exe|^CMD '
    $destructive = '--install|--import|--export|--unregister'

    # 10. WSL mode, default names: first run only explains, -Force upgrades in place
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    $old.port = '7800'
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7800; withNode = $true; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{}
    Check '10 first run stops and recommends a backup' ($err -like "*existing NeonGrid installation was found in the WSL distribution 'NeonGrid'*Everything is kept*wsl --export NeonGrid *Nothing was changed*-Force*") $true
    Check '10 nothing changed in WSL' (Log-Has $changes) $false
    Check '10 nothing changed on Windows' @((Test-Path -LiteralPath $AppDir), (Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'new' 'desktop')) @($false, $true, $true, $true, $false)
    $err = Invoke-Installer @{ Force = $true }
    Check '10b upgrade' $err ''
    Check '10b same distribution, no second one' @($W.distros.Keys) @('NeonGrid')
    Check '10b never created, exported, imported or unregistered' (Log-Has $destructive) $false
    Check '10b provisioned once inside the old distribution with the saved options' @(@($W.provisionRuns), (Log-Has '^-d NeonGrid -u root --exec bash /opt/spencetron-bootstrap\.sh staged /opt/spencetron-src --with-node$')) @(@('--with-node'), $true)
    Check '10b Linux side migrated, bot data still there' @($old.files.ContainsKey('/etc/spencetron'), $old.files.ContainsKey('/etc/neongrid'), $old.files.ContainsKey('/home/bot-alpha/brain')) @($true, $false, $true)
    Check '10b still the installer''s own distribution' @($old.files.ContainsKey('/etc/.spencetron-dedicated'), $old.files.ContainsKey('/etc/.neongrid-dedicated')) @($true, $false)
    $c = Read-Config
    Check '10b settings carried over' @($c.mode, $c.distro, $c.port, $c.withNode, $c.keepWindowsDrives, $c.createdDistro, $c.upgradeFrom) @('wsl', 'NeonGrid', 7800, $true, $false, $true, '')
    Check '10b Spencetron launcher and shortcuts, autostart kept' @((Test-Path -LiteralPath (Join-Path $AppDir 'Start-Spencetron.ps1')), (Test-Shortcut 'new' 'desktop'), (Test-Shortcut 'new' 'programs'), (Test-Shortcut 'new' 'startup')) @($true, $true, $true, $true)
    Check '10b NeonGrid shortcuts and launcher removed' @((Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'programs'), (Test-Shortcut 'old' 'startup'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-LegacyFile 'neongrid.ico'), (Test-LegacyFile 'config.json'), (Test-LegacyFile 'keepalive.pid')) @($false, $false, $false, $false, $false, $false, $false)
    Check '10b the disk of the distribution is where it was' @((Test-LegacyFile 'distro\ext4.vhdx'), (Get-Content -LiteralPath (Join-Path $LegacyAppDir 'distro\ext4.vhdx') -Raw).Trim()) @($true, 'disk')
    Check '10b running keep-alive taken over' ((Get-Content -LiteralPath $KeepAlivePidFile) -join '|') '999999|NeonGrid'
    $err = Invoke-Installer @{}
    Check '10c re-run after the upgrade is a normal update (no -Force)' @($err, @($W.distros.Keys), @($W.provisionRuns), (Log-Has $destructive)) @('', @('NeonGrid'), @('--with-node'), $false)
    Check '10c disk still there, config unchanged' @((Test-LegacyFile 'distro\ext4.vhdx'), (Read-Config).distro, (Read-Config).port, (Read-Config).upgradeFrom) @($true, 'NeonGrid', 7800, '')
    $old.files['/opt/spencetron/vm/provision.sh'] = 1
    $err = Invoke-Installer @{ Uninstall = $true }
    Check '10d a later uninstall leaves the disk and the distribution alone' @($err, (Test-LegacyFile 'distro\ext4.vhdx'), @($W.distros.Keys), (Log-Has '--unregister')) @('', $true, @('NeonGrid'), $false)

    # 11. the upgrade fails half way: nothing of NeonGrid is removed; a plain re-run finishes it
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $W.provisionFailCode = 1
    $err = Invoke-Installer @{ Force = $true; NoAutostart = $true }
    Check '11 provisioning failed' ($err -like '*Provisioning failed (exit code 1)*') $true
    Check '11 NeonGrid side complete' @((Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-LegacyFile 'keepalive.pid'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'startup'), (Test-LegacyFile 'distro\ext4.vhdx')) @($true, $true, $true, $true, $true, $true)
    Check '11 no Spencetron launcher or shortcut yet' @((Test-Path -LiteralPath (Join-Path $AppDir 'Start-Spencetron.ps1')), (Test-Shortcut 'new' 'desktop')) @($false, $false)
    Check '11 the started upgrade is remembered' @((Read-Config).distro, (Read-Config).upgradeFrom) @('NeonGrid', 'NeonGrid')
    $W.provisionFailCode = 0
    $err = Invoke-Installer @{}
    Check '11b plain re-run continues and finishes' @($err, @($W.distros.Keys), (Read-Config).upgradeFrom, (Test-LegacyFile 'config.json'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'new' 'desktop'), (Test-LegacyFile 'distro\ext4.vhdx')) @('', @('NeonGrid'), '', $false, $false, $true, $true)
    Check '11b autostart carried over (not asked to remove it this time)' (Test-Shortcut 'new' 'startup') $true

    # 12. custom distribution name, a personal distribution, Windows drives kept
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'Grid2' $false
    $old.port = '7811'
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'Grid2'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7811; withNode = $false; keepWindowsDrives = $true; createdDistro = $false }
    $err = Invoke-Installer @{}
    Check '12 asks first, with the right name' @(($err -like "*WSL distribution 'Grid2'*wsl --export Grid2 *-Force*"), (Log-Has $changes)) @($true, $false)
    $err = Invoke-Installer @{ Force = $true; NoAutostart = $true; NoShortcuts = $true }
    Check '12b upgrade' @($err, @($W.distros.Keys), @($W.provisionRuns), (Log-Has $destructive)) @('', @('Grid2'), @('--wsl-keep-windows-drives'), $false)
    $c = Read-Config
    Check '12b settings' @($c.distro, $c.port, $c.keepWindowsDrives, $c.createdDistro, $c.upgradeFrom) @('Grid2', 7811, $true, $false, '')
    Check '12b not turned into a dedicated distribution' $old.files.ContainsKey('/etc/.spencetron-dedicated') $false
    Check '12b -NoShortcuts -NoAutostart: old ones gone, none created' @((Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'startup'), (Test-Shortcut 'new' 'desktop'), (Test-Shortcut 'new' 'startup')) @($false, $false, $false, $false)
    # ... and when the NeonGrid settings are lost: found inside the named distribution
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'Grid3' $false
    $err = Invoke-Installer @{ Distro = 'Grid3' }
    Check '12c found inside the distribution: asks first' @(($err -like "*existing NeonGrid installation was found in the WSL distribution 'Grid3'*wsl --export Grid3 *-Force*"), (Log-Has $changes), (Test-Path -LiteralPath $ConfigPath)) @($true, $false, $false)
    $err = Invoke-Installer @{ Distro = 'Grid3'; Force = $true }
    Check '12d upgrade' @($err, @($W.distros.Keys), (Read-Config).distro, (Read-Config).upgradeFrom, $old.files.ContainsKey('/home/bot-alpha/brain')) @('', @('Grid3'), 'Grid3', '', $true)
    $err = Invoke-Installer @{}
    Check '12e re-run' @($err, @($W.distros.Keys)) @('', @('Grid3'))

    # 13. ssh / VM mode
    Reset-World '2.5.9'
    New-LegacyWindowsSide @{ mode = 'ssh'; distro = ''; sshHost = 'grid@10.0.0.5'; sshPort = 2222; address = '10.0.0.5'; port = 7801; withNode = $true; keepWindowsDrives = $false; createdDistro = $false }
    $err = Invoke-Installer @{}
    Check '13 asks first' @(($err -like '*existing NeonGrid installation was found in the VM grid@10.0.0.5*snapshot*Nothing was changed*-Force*'), (Log-Has $changes)) @($true, $false)
    $err = Invoke-Installer @{ Force = $true }
    Check '13b upgrade over ssh' $err ''
    Check '13b same VM, saved ssh port' @((Log-Has '^scp\.exe -P 2222 spencetron-src\.tgz spencetron-bootstrap\.sh grid@10\.0\.0\.5:$'), (Log-Has '^ssh\.exe -t -p 2222 grid@10\.0\.0\.5 ')) @($true, $true)
    Check '13b new provisioning, saved options, stored allow list kept' ($W.sshRuns[0] -like 'sudo bash ./spencetron-bootstrap.sh tgz ./spencetron-src.tgz --allow-from-default=* --with-node *') $true
    Check '13b no WSL distribution involved' @($W.distros.Count, (Log-Has '^-d |--install')) @(0, $false)
    $c = Read-Config
    Check '13b settings carried over' @($c.mode, $c.sshHost, $c.sshPort, $c.address, $c.port, $c.withNode, $c.upgradeFrom) @('ssh', 'grid@10.0.0.5', 2222, '10.0.0.5', 7801, $true, '')
    Check '13b Windows side replaced' @((Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'new' 'desktop'), (Test-Shortcut 'new' 'startup')) @($false, $false, $false, $true, $true)
    $err = Invoke-Installer @{}
    Check '13c re-run' @($err, $W.sshRuns.Count, (Read-Config).sshHost) @('', 1, 'grid@10.0.0.5')

    # 14. an old AND a new installation: no guessing
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $new = New-FakeDistro 'Spencetron'
    $new.files['/etc/spencetron'] = 1
    $err = Invoke-Installer @{ Force = $true }
    Check '14 refuses, even with -Force' ($err -like '*Two installations were found*-Distro NeonGrid*-Distro Spencetron*') $true
    Check '14 nothing changed' @((Log-Has $changes), (Test-Path -LiteralPath $ConfigPath), (Test-LegacyFile 'config.json')) @($false, $false, $true)
    $err = Invoke-Installer @{ Uninstall = $true }
    Check '14b uninstall does not guess either' @(($err -like '*Two installations were found*'), (Log-Has $changes), (Test-LegacyFile 'config.json')) @($true, $false, $true)
    $err = Invoke-Installer @{ Distro = 'NeonGrid'; Force = $true }
    Check '14c named: the NeonGrid one is upgraded, the other one is not addressed' @($err, (Read-Config).distro, (Log-Has '(-d|--terminate|--unregister) Spencetron( |$)'), $old.files.ContainsKey('/etc/spencetron')) @('', 'NeonGrid', $false, $true)
    # Spencetron settings exist for another target: the NeonGrid installation is left alone
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{ Distro = 'Spencetron' }
    Check '14d explicit new installation next to it' @($err, ($null -ne (Find-Distro 'Spencetron')), (Log-Has '(-d|--terminate|--unregister) NeonGrid( |$)')) @('', $true, $false)
    Check '14d NeonGrid side untouched' @((Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-Shortcut 'old' 'desktop'), $old.files.ContainsKey('/etc/neongrid')) @($true, $true, $true, $true)
    $err = Invoke-Installer @{}
    Check '14e plain re-run updates Spencetron only' @($err, (Read-Config).distro, (Log-Has '(-d|--terminate|--unregister) NeonGrid( |$)'), (Test-LegacyFile 'config.json')) @('', 'Spencetron', $false, $true)

    # 15. no NeonGrid settings left, only its distribution
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    $err = Invoke-Installer @{}
    Check '15 found by its name: asks first' @(($err -like '*existing NeonGrid installation*wsl --export NeonGrid *-Force*'), (Log-Has $changes)) @($true, $false)
    $err = Invoke-Installer @{ Force = $true }
    Check '15b upgrade' @($err, @($W.distros.Keys), (Read-Config).distro, (Read-Config).createdDistro) @('', @('NeonGrid'), 'NeonGrid', $true)
    Remove-Item -LiteralPath $ConfigPath -Force
    $err = Invoke-Installer @{}
    Check '15c settings lost after the upgrade: still the same distribution, nothing to confirm' @($err, @($W.distros.Keys), (Read-Config).distro, (Log-Has $destructive)) @('', @('NeonGrid'), 'NeonGrid', $false)
    # somebody's own distribution that is only called NeonGrid
    Reset-World '2.5.9'
    $mine = New-FakeDistro 'NeonGrid'
    $mine.files['/home/me/work'] = 1
    $err = Invoke-Installer @{}
    Check '15d not an installation: fresh install next to it' @($err, ($null -ne (Find-Distro 'Spencetron')), @($mine.files.Keys), (Read-Config).distro) @('', $true, @('/home/me/work'), 'Spencetron')
    # the settings name a distribution that is gone: nothing is created in its place
    Reset-World '2.5.9'
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{ Force = $true }
    Check '15e distribution missing: stops' @(($err -like '*does not list a distribution with that name*'), $W.distros.Count, (Log-Has $changes), (Test-Path -LiteralPath $ConfigPath), (Test-LegacyFile 'config.json')) @($true, 0, $false, $false, $true)

    # 16. a Linux side that keeps its old names: port and gridctl are still found
    Reset-World '2.5.9'
    $W.provisionKeepsLegacy = $true
    $old = New-LegacyDistro 'NeonGrid' $true
    $old.port = '7822'
    $old.drvfs = $true      # so that the lock-down has something to do
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{ Force = $true }
    Check '16 works before the Linux migration' @($err, (Read-Config).port, (Log-Has '--exec /opt/neongrid/vm/gridctl wsl-lockdown$'), (Log-Has '--exec /opt/spencetron/vm/gridctl ')) @('', 7822, $true, $false)

    # 17. -Uninstall of a NeonGrid installation that was never upgraded
    Reset-World '2.5.9'
    $old = New-LegacyDistro 'NeonGrid' $true
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{ Uninstall = $true }
    Check '17 uninstall' $err ''
    Check '17 its own uninstaller ran; the distribution is kept' @((Log-Has '^-d NeonGrid -u root --exec bash /opt/neongrid/vm/provision\.sh --uninstall$'), $old.files.ContainsKey('/etc/neongrid'), @($W.distros.Keys), (Log-Has '--unregister')) @($true, $false, @('NeonGrid'), $false)
    Check '17 NeonGrid Windows side removed, disk kept' @((Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-LegacyFile 'keepalive.pid'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'startup'), (Test-LegacyFile 'distro\ext4.vhdx')) @($false, $false, $false, $false, $false, $true)
    $err = Invoke-Installer @{ Uninstall = $true; RemoveDistro = $true }
    Check '17b only -RemoveDistro deletes the distribution' @($err, $W.distros.Count) @('', 0)

    # 18. ssh mode, the VM got a new address: NeonGrid is found by looking into the VM, and asked about first
    $vmChanges = 'scp\.exe|sudo bash|^CMD '
    Reset-World '2.5.9'
    $W.vmLegacy = $true
    New-LegacyWindowsSide @{ mode = 'ssh'; distro = ''; sshHost = 'grid@192.168.64.12'; sshPort = 2222; address = '192.168.64.12'; port = 7801; withNode = $true; keepWindowsDrives = $false; createdDistro = $false }
    $err = Invoke-Installer @{ Mode = 'ssh'; SshHost = 'grid@192.168.64.20' }
    Check '18 asks first, and says which settings it will use' ($err -like '*existing NeonGrid installation was found in the VM grid@192.168.64.20*name the VM grid@192.168.64.12*snapshot*Nothing was changed*-Force*') $true
    Check '18 nothing copied, nothing provisioned, nothing written' @((Log-Has $vmChanges), (Test-Path -LiteralPath $ConfigPath), (Test-LegacyFile 'config.json'), (Test-Shortcut 'old' 'desktop')) @($false, $false, $true, $true)
    Check '18 looked once, with the saved ssh port' @($W.sshProbes.Count, (Log-Has '^ssh\.exe -p 2222 grid@192\.168\.64\.20 if test -e /etc/neongrid ')) @(1, $true)
    $err = Invoke-Installer @{ Mode = 'ssh'; SshHost = 'grid@192.168.64.20'; Force = $true }
    Check '18b upgrade' $err ''
    Check '18b the new address, the saved ssh port and options' @((Log-Has '^scp\.exe -P 2222 spencetron-src\.tgz spencetron-bootstrap\.sh grid@192\.168\.64\.20:$'), ($W.sshRuns[0] -like 'sudo bash ./spencetron-bootstrap.sh tgz ./spencetron-src.tgz --allow-from-default=* --with-node *'), (Log-Has '192\.168\.64\.12')) @($true, $true, $false)
    $c = Read-Config
    Check '18b settings carried over to the new address' @($c.mode, $c.sshHost, $c.sshPort, $c.address, $c.port, $c.withNode, $c.upgradeFrom) @('ssh', 'grid@192.168.64.20', 2222, '192.168.64.20', 7801, $true, '')
    Check '18b Windows side replaced, autostart carried over' @((Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'startup'), (Test-Shortcut 'new' 'desktop'), (Test-Shortcut 'new' 'startup')) @($false, $false, $false, $false, $true, $true)
    $err = Invoke-Installer @{}
    Check '18c re-run is a normal update: the VM is not looked into again' @($err, $W.sshProbes.Count, $W.sshRuns.Count, (Read-Config).sshHost) @('', 0, 1, 'grid@192.168.64.20')
    # ... the NeonGrid settings are lost and the VM is named
    Reset-World '2.5.9'
    $W.vmLegacy = $true
    $err = Invoke-Installer @{ SshHost = 'grid@10.0.0.9' }
    Check '18d found inside the VM: asks first' @(($err -like '*existing NeonGrid installation was found in the VM grid@10.0.0.9*snapshot*Nothing was changed*-Force*'), (Log-Has $vmChanges), (Test-Path -LiteralPath $ConfigPath)) @($true, $false, $false)
    $err = Invoke-Installer @{ SshHost = 'grid@10.0.0.9'; Force = $true }
    Check '18e upgrade' @($err, (Read-Config).sshHost, (Read-Config).upgradeFrom, $W.sshRuns.Count) @('', 'grid@10.0.0.9', '', 1)
    # ... a VM without NeonGrid: a plain installation, no question
    Reset-World '2.5.9'
    $err = Invoke-Installer @{ SshHost = 'grid@10.0.0.9' }
    Check '18f fresh VM' @($err, $W.sshProbes.Count, $W.sshRuns.Count, (Read-Config).upgradeFrom) @('', 1, 1, '')
    # ... a separate NeonGrid in WSL keeps its Windows side when a NeonGrid VM is upgraded
    Reset-World '2.5.9'
    $W.vmLegacy = $true
    $old = New-LegacyDistro 'NeonGrid' $true
    New-LegacyWindowsSide @{ mode = 'wsl'; distro = 'NeonGrid'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $true }
    $err = Invoke-Installer @{ SshHost = 'grid@10.0.0.9'; Force = $true }
    Check '18g the VM is upgraded' @($err, (Read-Config).sshHost, (Read-Config).upgradeFrom) @('', 'grid@10.0.0.9', '')
    Check '18g the other installation is not touched: distribution, settings, shortcuts, autostart' @((Log-Has '(-d|--terminate|--unregister) NeonGrid( |$)'), $old.files.ContainsKey('/etc/neongrid'), (Test-LegacyFile 'config.json'), (Test-LegacyFile 'Start-NeonGrid.ps1'), (Test-Shortcut 'old' 'desktop'), (Test-Shortcut 'old' 'startup'), (Test-Shortcut 'new' 'startup')) @($false, $true, $true, $true, $true, $true, $false)
    # ... the VM cannot be reached: stops before anything is copied
    Reset-World '2.5.9'
    $W.sshFailCode = 255
    $err = Invoke-Installer @{ SshHost = 'grid@10.0.0.9' }
    Check '18h unreachable VM' @(($err -like '*Cannot look into the VM grid@10.0.0.9 (ssh exit code 255). Nothing was changed.*'), (Log-Has 'scp\.exe'), (Test-Path -LiteralPath $ConfigPath)) @($true, $false, $false)

    # 19. "-Mode ssh" alone: the VM comes from the NeonGrid settings
    Reset-World '2.5.9'
    New-LegacyWindowsSide @{ mode = 'ssh'; distro = ''; sshHost = 'grid@10.0.0.5'; sshPort = 22; address = '10.0.0.5'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $false }
    $err = Invoke-Installer @{ Mode = 'ssh' }
    Check '19 found through the NeonGrid settings: asks first' @(($err -like '*existing NeonGrid installation was found in the VM grid@10.0.0.5*-Force*'), (Log-Has $changes)) @($true, $false)
    $err = Invoke-Installer @{ Mode = 'ssh'; Force = $true }
    Check '19b upgrade' @($err, (Read-Config).sshHost, (Read-Config).upgradeFrom, $W.sshProbes.Count) @('', 'grid@10.0.0.5', '', 0)
    Reset-World '2.5.9'
    New-LegacyWindowsSide @{ mode = 'ssh'; distro = ''; sshHost = 'grid@10.0.0.5'; sshPort = 22; address = '10.0.0.5'; port = 7717; withNode = $false; keepWindowsDrives = $false; createdDistro = $false }
    $err = Invoke-Installer @{ Mode = 'ssh'; Uninstall = $true }
    Check '19c -Uninstall -Mode ssh finds it too' @($err, $W.sshRuns.Count, ($W.sshRuns[0] -like '*provision.sh --uninstall*'), (Test-LegacyFile 'config.json')) @('', 1, $true, $false)
    Reset-World '2.5.9'
    $err = Invoke-Installer @{ Mode = 'ssh' }
    Check '19d no settings anywhere: the message about -SshHost' @(($err -like "*-SshHost must look like user@address*Got: ''*"), (Log-Has $changes)) @($true, $false)
    $err = Invoke-Installer @{ Mode = 'ssh'; Uninstall = $true }
    Check '19e the same for -Uninstall' ($err -like '*-SshHost must look like user@address*') $true

    # 20. the empty distribution an uninstalled NeonGrid left behind is not an installation
    Reset-World '2.5.9'
    $left = New-FakeDistro 'NeonGrid'
    $left.files['/etc/.neongrid-dedicated'] = 1
    $err = Invoke-Installer @{}
    Check '20 a fresh installation in its own distribution, without -Force' @($err, ($null -ne (Find-Distro 'Spencetron')), (Read-Config).distro, (Read-Config).upgradeFrom) @('', $true, 'Spencetron', '')
    Check '20 nothing was put into the old distribution' @((Log-Has '^-d NeonGrid -u root --exec (bash|touch|mkdir|rm)'), @($left.files.Keys)) @($false, @('/etc/.neongrid-dedicated'))
}
finally {
    $env:LOCALAPPDATA = $realLocalAppData
    $env:TEMP = $realTemp
    Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host ''
if ($script:Failures -gt 0) {
    Write-Host "$($script:Failures) of $($script:Checks) checks FAILED" -ForegroundColor Red
    exit 1
}
Write-Host "All $($script:Checks) checks passed" -ForegroundColor Green
exit 0
