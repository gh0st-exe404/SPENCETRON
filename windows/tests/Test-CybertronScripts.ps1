<#
.SYNOPSIS
    Self-test for the pure logic of Install-Cybertron.ps1 and Start-Cybertron.ps1.
    Needs no WSL and changes nothing outside %TEMP%:

        powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\tests\Test-CybertronScripts.ps1

    Exit code 0 = all checks passed.
#>
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$windowsDir = Split-Path -Parent $here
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

function Check-Throws([string]$Name, [scriptblock]$Block, [string]$Like) {
    $script:Checks++
    $message = $null
    try { [void](& $Block) } catch { $message = $_.Exception.Message }
    if ($null -eq $message -or $message -notlike $Like) {
        $script:Failures++
        Write-Host "FAIL  $Name (expected an error like '$Like', got '$message')" -ForegroundColor Red
    }
}

# --- both scripts parse ------------------------------------------------------
foreach ($name in @('Install-Cybertron.ps1', 'Start-Cybertron.ps1')) {
    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $windowsDir $name), [ref]$tokens, [ref]$errors)
    Check "$name parses" @($errors).Count 0
    foreach ($problem in @($errors)) { Write-Host ('      ' + $problem.ToString()) -ForegroundColor Red }
}

# --- installer ---------------------------------------------------------------
. (Join-Path $windowsDir 'Install-Cybertron.ps1')

Check 'dot-sourcing does not run the installer' (Test-Path Function:\Resolve-InstallSettings) $true

# wsl --version parsing (UTF-8, UTF-16 leftovers, localised labels, garbage)
Check 'version en' ([string](ConvertFrom-WslVersionText @('WSL version: 2.4.13.0', 'Kernel version: 5.15.167.4-1'))) '2.4.13'
Check 'version de' ([string](ConvertFrom-WslVersionText @('', 'WSL-Version: 2.3.26.0', 'Kernelversion: 5.15.167.4-1'))) '2.3.26'
Check 'version none' (ConvertFrom-WslVersionText @('Invalid command line option: --version', 'Copyright (c) Microsoft')) $null
Check 'name needs 2.4.4 (below)' (Test-WslSupportsName (New-Object Version(2, 4, 3))) $false
Check 'name needs 2.4.4 (equal)' (Test-WslSupportsName (New-Object Version(2, 4, 4))) $true
Check 'name needs 2.4.4 (2.10)' (Test-WslSupportsName (New-Object Version(2, 10, 0))) $true
Check 'name needs 2.4.4 (unknown)' (Test-WslSupportsName $null) $false

Check 'distro list' @(Select-DistroNames @('Ubuntu-24.04', ' Cybertron ', '', 'Windows Subsystem for Linux has no installed distributions.', 'docker-desktop')) @('Ubuntu-24.04', 'Cybertron', 'docker-desktop')

Check 'format plain' (Format-Argument 'abc') 'abc'
Check 'format space' (Format-Argument 'C:\Program Files\x') '"C:\Program Files\x"'
Check 'format trailing backslash' (Format-Argument 'C:\a b\') '"C:\a b\\"'
Check 'format empty' (Format-Argument '') '""'

# first install
$s = Resolve-InstallSettings @{} $null
Check 'fresh: mode' $s.mode 'wsl'
Check 'fresh: dedicated distro' $s.distro 'Cybertron'
Check 'fresh: port' $s.port 7717
Check 'fresh: port not forced' $s.portExplicit $false
Check 'fresh: no warnings' @($s.warnings).Count 0
Check 'fresh: provision args' @(Get-ProvisionArgs $s '--wsl-keep-windows-drives').Count 0

# plain re-run keeps everything (#54)
$saved = ConvertTo-SavedSettings (@{ mode = 'wsl'; distro = 'MyUbuntu'; sshHost = ''; address = 'localhost'; port = 7800; withNode = $true; createdDistro = $true } | ConvertTo-Json | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $saved
Check 'rerun: distro kept' $s.distro 'MyUbuntu'
Check 'rerun: port kept' $s.port 7800
Check 'rerun: port not passed to provision.sh' $s.portExplicit $false
Check 'rerun: withNode kept' $s.withNode $true
Check 'rerun: createdDistro kept' $s.createdDistro $true
Check 'rerun: same target' $s.sameTarget $true
Check 'rerun: provision args' @(Get-ProvisionArgs $s '') @('--with-node')
Check 'rerun: says what it inherited' (($s.inherited -join '|') -like '*MyUbuntu*7800*') $true

# legacy config written by the first version (no new keys)
$legacy = ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "Ubuntu-24.04", "sshHost": "", "address": "localhost", "port": 7717 }' | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $legacy
Check 'legacy: keeps Ubuntu-24.04' $s.distro 'Ubuntu-24.04'
Check 'legacy: not marked as created' $s.createdDistro $false

# upgrade from NeonGrid: its settings file has the same keys and is read the same way
Check 'upgrade: where NeonGrid lived' @($LegacyAppDir, $LegacyConfigPath, $LegacyDefaultDistro, $LegacyDedicatedMarker) @((Join-Path $env:LOCALAPPDATA 'NeonGrid'), (Join-Path $env:LOCALAPPDATA 'NeonGrid\config.json'), 'NeonGrid', '/etc/.neongrid-dedicated')
Check 'upgrade: only launcher files are ever removed from the old folder' @($LegacyAppFiles) @('Start-NeonGrid.ps1', 'neongrid.ico', 'config.json', 'keepalive.pid')
$old = ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "NeonGrid", "sshHost": "", "sshPort": 22, "address": "localhost", "port": 7800, "withNode": true, "keepWindowsDrives": true, "createdDistro": true }' | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $old
Check 'upgrade: old settings carried over' @($s.mode, $s.distro, $s.port, $s.portExplicit, $s.withNode, $s.keepWindowsDrives, $s.createdDistro, $s.sameTarget) @('wsl', 'NeonGrid', 7800, $false, $true, $true, $true, $true)
Check 'upgrade: an old file confirms nothing' @($s.upgradeFrom, $s.upgradeConfirmed) @('', $false)
Check 'upgrade: provision args' @(Get-ProvisionArgs $s '--wsl-keep-windows-drives') @('--with-node', '--wsl-keep-windows-drives')
$pending = ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "NeonGrid", "port": 7717, "upgradeFrom": "NeonGrid" }' | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $pending
Check 'upgrade: a started upgrade continues without asking again' @($s.upgradeFrom, $s.upgradeConfirmed) @('NeonGrid', $true)
$s = Resolve-InstallSettings @{ Distro = 'Other' } $pending
Check 'upgrade: ... but only for the same target' @($s.upgradeFrom, $s.upgradeConfirmed) @('', $false)
Check 'upgrade: unknown value in config.json is ignored' (ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "D", "upgradeFrom": "x; calc" }' | ConvertFrom-Json)).upgradeFrom ''
$pending.address = 'localhost'
Check 'upgrade: remembered in config.json' @((ConvertTo-ConfigObject $pending).upgradeFrom, (ConvertTo-ConfigObject $old).upgradeFrom) @('NeonGrid', '')
$oldSsh = ConvertTo-SavedSettings ('{ "mode": "ssh", "distro": "", "sshHost": "grid@10.0.0.5", "sshPort": 2222, "address": "10.0.0.5", "port": 7801 }' | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $oldSsh
Check 'upgrade: ssh settings carried over' @($s.mode, $s.sshHost, $s.sshPort, $s.port, $s.sameTarget) @('ssh', 'grid@10.0.0.5', 2222, 7801, $true)
Check 'upgrade: how the target is named' @((Get-TargetOption $s), (Get-TargetOption (Resolve-InstallSettings @{} $old)), (Get-TargetText $s)) @('-Mode ssh -SshHost grid@10.0.0.5', '-Distro NeonGrid', 'the VM grid@10.0.0.5')
$Force = $false
$s = Resolve-InstallSettings @{} $old
$s.upgradeFrom = 'NeonGrid'
Check-Throws 'upgrade: needs a yes, recommends the backup' { Assert-UpgradeConfirmed $s } '*existing NeonGrid installation*wsl --export NeonGrid *Nothing was changed*-Force*'
$s.upgradeConfirmed = $true
Check 'upgrade: a confirmed one goes on' @(Assert-UpgradeConfirmed $s 6>$null).Count 0

# explicit options win; another target inherits nothing and warns
$s = Resolve-InstallSettings @{ Port = 7900 } $saved
Check 'explicit port' @($s.port, $s.portExplicit, $s.distro) @(7900, $true, 'MyUbuntu')
Check 'explicit port args' @(Get-ProvisionArgs $s '') @('--port', '7900', '--with-node')
$s = Resolve-InstallSettings @{ Distro = 'Other' } $saved
Check 'other distro: port not inherited' $s.port 7717
Check 'other distro: withNode not inherited' $s.withNode $false
Check 'other distro: createdDistro not inherited' $s.createdDistro $false
Check 'other distro: warns' @($s.warnings).Count 1
$s = Resolve-InstallSettings @{ Distro = 'myubuntu' } $saved
Check 'distro names are case-insensitive' $s.sameTarget $true
$s = Resolve-InstallSettings @{ WithNode = $false } $saved
Check '-WithNode:$false wins' $s.withNode $false

# ssh
$savedSsh = ConvertTo-SavedSettings (@{ mode = 'ssh'; distro = ''; sshHost = 'grid@10.0.0.5'; sshPort = 2222; address = '10.0.0.5'; port = 7801 } | ConvertTo-Json | ConvertFrom-Json)
$s = Resolve-InstallSettings @{} $savedSsh
Check 'ssh rerun' @($s.mode, $s.sshHost, $s.sshPort, $s.port, $s.portExplicit) @('ssh', 'grid@10.0.0.5', 2222, 7801, $false)
Check 'ssh rerun: no keep-drives' $s.keepWindowsDrives $false
$s = Resolve-InstallSettings @{ SshHost = 'grid@10.0.0.9' } $saved
Check '-SshHost alone selects ssh mode' @($s.mode, $s.sshHost, $s.port, $s.sshPort) @('ssh', 'grid@10.0.0.9', 7717, 22)
Check '-SshHost on a wsl install warns' @($s.warnings).Count 1
$s = Resolve-InstallSettings @{ Mode = 'wsl' } $savedSsh
Check 'explicit -Mode wsl does not inherit from ssh' @($s.distro, $s.port, $s.sameTarget) @('Cybertron', 7717, $false)
$s = Resolve-InstallSettings @{ Distro = 'Cybertron' } $savedSsh
Check '-Distro alone selects wsl mode' $s.mode 'wsl'
Check-Throws 'ssh without host' { Resolve-InstallSettings @{ Mode = 'ssh' } $null } '*-SshHost must look like*'
Check-Throws 'ssh host injection' { Resolve-InstallSettings @{ SshHost = 'a@b;rm -rf /' } $null } '*-SshHost must look like*'
Check-Throws 'bad distro name' { Resolve-InstallSettings @{ Distro = 'My Ubuntu' } $null } '*Invalid distribution name*'

# keep-drives opt-out is only passed to a provision.sh that knows it
$s = Resolve-InstallSettings @{ KeepWindowsDrives = $true } $null
Check 'keep drives: passed' @(Get-ProvisionArgs $s 'x --wsl-keep-windows-drives) y') @('--wsl-keep-windows-drives')
Check 'keep drives: unknown option not passed' @(Get-ProvisionArgs $s 'old script').Count 0
$s = Resolve-InstallSettings @{ Mode = 'ssh'; SshHost = 'a@b'; KeepWindowsDrives = $true } $null
Check 'keep drives: wsl only' $s.keepWindowsDrives $false

# who may reach the UI (it has no login): ssh mode tells provision.sh
Check 'allow-from: default is a hint only' (Get-AllowFromOption '') '--allow-from-default=${SSH_CLIENT%% *}'
Check 'allow-from: auto replaces with this PC' (Get-AllowFromOption 'auto') '--allow-from=${SSH_CLIENT%% *}'
Check 'allow-from: explicit list' (Get-AllowFromOption '192.168.1.20,10.0.0.0/24') '--allow-from=192.168.1.20,10.0.0.0/24'
Check 'allow-from: no double quotes on the remote command line' ((Get-AllowFromOption '') -notmatch '"') $true
Check-Throws 'allow-from: injection' { Get-AllowFromOption '1.2.3.4;reboot' } '*-AllowFrom must be*'
Check-Throws 'allow-from: names are refused' { Get-AllowFromOption 'my-pc.local' } '*-AllowFrom must be*'

# damaged / hostile config.json is ignored
Check 'saved: unknown mode' (ConvertTo-SavedSettings ('{ "mode": "x" }' | ConvertFrom-Json)) $null
Check 'saved: null' (ConvertTo-SavedSettings $null) $null
Check 'saved: bad distro' (ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "a b; calc" }' | ConvertFrom-Json)) $null
$odd = ConvertTo-SavedSettings ('{ "mode": "wsl", "distro": "D", "port": "99999", "sshPort": "x" }' | ConvertFrom-Json)
Check 'saved: bad ports fall back' @($odd.port, $odd.sshPort) @(0, 22)
Check 'saved: bad port -> default' (Resolve-InstallSettings @{} $odd).port 7717

$tempConfig = Join-Path $env:TEMP ('cybertron-test-' + [Guid]::NewGuid().ToString('N') + '.json')
try {
    Set-Content -LiteralPath $tempConfig -Value '{ not json' -Encoding ASCII
    Check 'read: damaged file' (Read-SavedSettings $tempConfig 3>$null) $null
    $roundTrip = @{ mode = 'wsl'; distro = 'Cybertron'; sshHost = ''; sshPort = 22; address = 'localhost'; port = 7717; withNode = $false; keepWindowsDrives = $true; createdDistro = $true }
    ((ConvertTo-ConfigObject $roundTrip) | ConvertTo-Json) | Set-Content -LiteralPath $tempConfig -Encoding ASCII
    $back = Read-SavedSettings $tempConfig
    Check 'read: round trip' @($back.mode, $back.distro, $back.port, $back.keepWindowsDrives, $back.createdDistro) @('wsl', 'Cybertron', 7717, $true, $true)
    Check 'read: missing file' (Read-SavedSettings ($tempConfig + '.missing')) $null
}
finally {
    Remove-Item -LiteralPath $tempConfig -Force -ErrorAction SilentlyContinue
}

# autostart: never removed just because -Autostart was not repeated (#54)
Check 'autostart: plain re-run keeps it' (Get-AutostartAction @{} $true) 'create'
Check 'autostart: plain run does not add it' (Get-AutostartAction @{} $false) 'none'
Check 'autostart: -Autostart' (Get-AutostartAction @{ Autostart = $true } $false) 'create'
Check 'autostart: -NoAutostart' (Get-AutostartAction @{ NoAutostart = $true } $true) 'remove'
Check-Throws 'autostart: both' { Get-AutostartAction @{ Autostart = $true; NoAutostart = $true } $false } '*not both*'

Check 'tar excludes' (Get-TarExcludeArguments) '--exclude .git --exclude .venv --exclude node_modules --exclude __pycache__ --exclude .pytest_cache --exclude *.pyc'
Check 'port number' @((ConvertTo-PortNumber ' 7800 ' 1), (ConvertTo-PortNumber '' 2), (ConvertTo-PortNumber '0' 3)) @(7800, 2, 3)

# binary-safe redirection through cmd.exe, with a path PowerShell 5.1 could not round-trip through the OEM code page
$stage = Join-Path $env:TEMP ('cybertron-t' + [char]0x00E9 + [char]0x0436 + '-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $stage)
try {
    $source = Join-Path $stage 'src'
    [void](New-Item -ItemType Directory -Path (Join-Path $source 'vm'))
    [void](New-Item -ItemType Directory -Path (Join-Path $source '.git'))
    [void](New-Item -ItemType Directory -Path (Join-Path $source 'a\__pycache__'))
    $bytes = New-Object byte[] 4096
    for ($i = 0; $i -lt $bytes.Length; $i++) { $bytes[$i] = [byte]($i % 256) }
    [IO.File]::WriteAllBytes((Join-Path $source 'vm\blob.bin'), $bytes)
    [IO.File]::WriteAllText((Join-Path $source '.git\config'), 'x')
    [IO.File]::WriteAllText((Join-Path $source '.gitattributes'), 'x')
    [IO.File]::WriteAllText((Join-Path $source 'a\__pycache__\m.pyc'), 'x')
    [IO.File]::WriteAllText((Join-Path $source 'a\m.pyc'), 'x')
    [IO.File]::WriteAllText((Join-Path $source 'a\m.py'), 'x')
    $env:CYBERTRON_TAR = Join-Path $stage 'out.tar'
    $code = Invoke-CmdLine ('tar.exe -cf - ' + (Get-TarExcludeArguments) + ' . > "%CYBERTRON_TAR%"') $source
    Check 'tar via cmd: exit code' $code 0
    $out = Join-Path $stage 'out'
    [void](New-Item -ItemType Directory -Path $out)
    $env:CYBERTRON_OUT = $out
    # the same "< file" redirection that feeds wsl.exe, here into tar itself
    $code = Invoke-CmdLine 'tar.exe -xf - < "%CYBERTRON_TAR%"' $out
    Check 'untar via cmd stdin: exit code' $code 0
    $copy = Join-Path $out 'vm\blob.bin'
    Check 'binary file arrives' (Test-Path -LiteralPath $copy) $true
    if (Test-Path -LiteralPath $copy) {
        Check 'binary file is identical' ([Convert]::ToBase64String([IO.File]::ReadAllBytes($copy))) ([Convert]::ToBase64String($bytes))
    }
    Check 'excluded: .git' (Test-Path -LiteralPath (Join-Path $out '.git')) $false
    Check 'kept: .gitattributes' (Test-Path -LiteralPath (Join-Path $out '.gitattributes')) $true
    Check 'excluded: __pycache__' (Test-Path -LiteralPath (Join-Path $out 'a\__pycache__')) $false
    Check 'excluded: *.pyc' (Test-Path -LiteralPath (Join-Path $out 'a\m.pyc')) $false
    Check 'kept: *.py' (Test-Path -LiteralPath (Join-Path $out 'a\m.py')) $true
    Check 'failing command reports its exit code' (Invoke-CmdLine 'exit 7' $stage) 7

    $unix = Join-Path $stage 'boot.sh'
    Write-UnixFile $unix $BootstrapScript
    $written = [IO.File]::ReadAllBytes($unix)
    Check 'bootstrap has no CR' (@($written | Where-Object { $_ -eq 13 }).Count) 0
    Check 'bootstrap has no BOM' @($written[0], $written[1]) @(35, 33)
}
finally {
    Remove-Item Env:\CYBERTRON_TAR -ErrorAction SilentlyContinue
    Remove-Item Env:\CYBERTRON_OUT -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}

# --- launcher ----------------------------------------------------------------
. (Join-Path $windowsDir 'Start-Cybertron.ps1')
Check 'dot-sourcing does not run the launcher' (Test-Path Function:\Start-KeepAlive) $true

$KeepAlivePidFile = Join-Path $env:TEMP ('cybertron-test-' + [Guid]::NewGuid().ToString('N') + '.pid')
$ConfigPath = Join-Path $env:TEMP ('cybertron-test-' + [Guid]::NewGuid().ToString('N') + '.json')
try {
    $r = Read-KeepAliveRecord
    Check 'keepalive: no file' @($r.id, $r.distro) @(0, '')
    Set-Content -LiteralPath $KeepAlivePidFile -Value '4242' -Encoding ASCII
    $r = Read-KeepAliveRecord
    Check 'keepalive: old one-line file' @($r.id, $r.distro) @(4242, '')
    Set-Content -LiteralPath $KeepAlivePidFile -Value @('4242', 'Cybertron') -Encoding ASCII
    $r = Read-KeepAliveRecord
    Check 'keepalive: two-line file' @($r.id, $r.distro) @(4242, 'Cybertron')
    Set-Content -LiteralPath $KeepAlivePidFile -Value @('junk', 'Cybertron') -Encoding ASCII
    Check 'keepalive: junk pid' (Read-KeepAliveRecord).id 0
    Check 'keepalive: junk pid -> no process' (Get-KeepAliveProcess) $null
    # a live process that is not wsl.exe is never treated as (or killed as) the keep-alive
    Set-Content -LiteralPath $KeepAlivePidFile -Value @([string]$PID, 'Cybertron') -Encoding ASCII
    Check 'keepalive: reused pid of another program' (Get-KeepAliveProcess) $null
    Stop-KeepAlive
    Check 'keepalive: stop removes the file' (Test-Path -LiteralPath $KeepAlivePidFile) $false
    Check 'keepalive: this script survived Stop-KeepAlive' ($null -ne (Get-Process -Id $PID)) $true

    Check 'stale: same distro' (Test-KeepAliveStale 'Cybertron' 'cybertron') $false
    Check 'stale: other distro' (Test-KeepAliveStale 'MyUbuntu' 'Cybertron') $true
    Check 'stale: unknown (old file)' (Test-KeepAliveStale '' 'Cybertron') $true
    Check 'cmdline: ours' (Test-KeepAliveCommandLine '"C:\WINDOWS\system32\wsl.exe" -d Cybertron --exec sleep infinity') $true
    Check 'cmdline: unknown' (Test-KeepAliveCommandLine '') $true
    Check 'cmdline: a user shell' (Test-KeepAliveCommandLine 'wsl.exe -d Ubuntu') $false

    $c = Read-GridConfig
    Check 'config: defaults' @($c.mode, $c.distro, $c.address, $c.port) @('wsl', 'Cybertron', 'localhost', 7717)
    Set-Content -LiteralPath $ConfigPath -Encoding ASCII -Value '{ "mode": "wsl", "distro": "MyUbuntu", "sshHost": "", "sshPort": 22, "address": "localhost", "port": 7800, "withNode": false, "keepWindowsDrives": false, "createdDistro": true }'
    $c = Read-GridConfig
    Check 'config: installer keys are tolerated' @($c.mode, $c.distro, $c.port) @('wsl', 'MyUbuntu', 7800)
    Set-Content -LiteralPath $ConfigPath -Encoding ASCII -Value '{ "mode": "wsl", "distro": "a; calc", "port": 7717 }'
    Check-Throws 'config: bad distro' { Read-GridConfig } '*Invalid distribution name*'
}
finally {
    Remove-Item -LiteralPath $KeepAlivePidFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $ConfigPath -Force -ErrorAction SilentlyContinue
}

Write-Host ''
if ($script:Failures -gt 0) {
    Write-Host "$($script:Failures) of $($script:Checks) checks FAILED" -ForegroundColor Red
    exit 1
}
Write-Host "All $($script:Checks) checks passed" -ForegroundColor Green
exit 0
