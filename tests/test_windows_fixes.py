"""Windows installer / launcher fixes (review findings 50, 51, 53, 54, 57).

The PowerShell logic itself is covered by windows/tests/*.ps1 (run on Windows);
here: static guarantees that hold on every platform, and the embedded Linux
bootstrap executed for real where GNU userland is available.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WINDOWS = REPO / "windows"
BASH = shutil.which("bash")


def read(name):
    return (WINDOWS / name).read_text(encoding="ascii")


def strip_comments(text):
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def function_body(text, name):
    match = re.search(r"^function %s\b.*?^}" % re.escape(name), text, re.S | re.M)
    assert match, name
    return match.group(0)


def bootstrap_text():
    match = re.search(r"\$BootstrapScript = @'\n(.*?)\n'@", read("Install-Spencetron.ps1"), re.S)
    assert match
    return match.group(1) + "\n"


def gnu_userland():
    if not BASH or not sys.platform.startswith("linux"):
        return False
    try:
        return subprocess.run(["sed", "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0
    except OSError:
        return False


class TestInstallerNoWindowsDrives(unittest.TestCase):
    """#50 / #51 / #57: nothing may depend on /mnt/c or on wslpath output."""

    def setUp(self):
        self.text = read("Install-Spencetron.ps1")
        self.code = strip_comments(self.text)

    def test_no_drvfs_or_wslpath_dependency(self):
        self.assertNotIn("wslpath", self.code.lower())
        for line in self.code.splitlines():
            if "/mnt/" in line:
                # only explanatory messages may mention it
                self.assertRegex(line, r"^\s*('|\")", line)
        self.assertNotIn("/mnt/", bootstrap_text())

    def test_repository_is_streamed_over_stdin_through_cmd(self):
        body = function_body(self.text, "Send-RepoToDistro")
        self.assertIn("'tar.exe -cf - '", body)
        self.assertIn("> \"%SPENCETRON_TAR%\"", body)
        self.assertIn("'tar -xf - -C ' + $LinuxWork", body)
        self.assertIn("< \"%SPENCETRON_TAR%\"", body)
        self.assertIn("< \"%SPENCETRON_BOOT%\"", body)
        # binary data never goes through a PowerShell pipeline
        self.assertNotRegex(body, r"\|\s*(&\s*)?'?wsl")
        self.assertIn("cmd.exe", function_body(self.text, "Invoke-CmdLine"))
        # staging area inside the VM is root-only, not the world-writable /tmp or /var/tmp
        self.assertIn("$LinuxWork = '/opt/spencetron-src'", self.text)
        self.assertNotIn("/var/tmp", self.code)
        self.assertNotIn("/tmp/", bootstrap_text())

    def test_source_is_resent_for_the_retry_after_the_systemd_restart(self):
        body = function_body(self.text, "Invoke-WslProvision")
        self.assertIn("Send-RepoToDistro $Distro", body)
        install = function_body(self.text, "Install-ViaWsl")
        self.assertEqual(install.count("Invoke-WslProvision $distro $provisionArgs"), 2)

    def test_lockdown_is_verified_and_opt_out_is_explicit(self):
        self.assertIn("[switch]$KeepWindowsDrives", self.text)
        self.assertIn("$KeepDrivesOption = '--wsl-keep-windows-drives'", self.text)
        body = function_body(self.text, "Complete-WslLockdown")
        for needle in ("/etc/wsl.conf", "'drvfs', '/proc/mounts'", "WSLInterop", "'--terminate', $Distro"):
            self.assertIn(needle, body)
        self.assertIn("Complete-WslLockdown $distro $Settings", function_body(self.text, "Install-ViaWsl"))

    def test_console_and_wsl_encoding(self):
        for name in ("Install-Spencetron.ps1", "Start-Spencetron.ps1"):
            text = read(name)
            self.assertIn("$env:WSL_UTF8 = '1'", text, name)
            self.assertIn("[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)", text, name)
            self.assertIn("Replace([string][char]0, '')", text, name)  # UTF-16 answers of old wsl.exe
            first_wsl_call = text.index("'wsl.exe'")
            self.assertLess(text.index("$env:WSL_UTF8 = '1'"), first_wsl_call, name)


class TestDedicatedDistro(unittest.TestCase):
    """#53"""

    def setUp(self):
        self.text = read("Install-Spencetron.ps1")

    def test_default_is_a_dedicated_distribution(self):
        self.assertIn("[string]$Distro = 'Spencetron'", self.text)
        self.assertIn("$DefaultDistro = 'Spencetron'", self.text)
        self.assertIn("[string](Get-Setting $raw 'distro' 'Spencetron')", read("Start-Spencetron.ps1"))
        body = function_body(self.text, "New-GridDistro")
        self.assertIn("'--install', '-d', $BaseDistro, '--name', $Name, '--no-launch'", body)
        self.assertIn("Test-WslSupportsName $WslVersion", body)
        self.assertIn("System.Version(2, 4, 4)", self.text)

    def test_existing_base_distro_is_never_exported_or_unregistered(self):
        body = function_body(self.text, "New-GridDistro")
        guard = body.index("if (Test-DistroInstalled $BaseDistro) {")
        stop = body.index("Stop-Install", guard)
        for destructive in ("'--export'", "'--import'", "'--unregister'"):
            self.assertGreater(body.index(destructive), stop, destructive)
        # the only other unregister is the explicit, guarded uninstall
        self.assertEqual(self.text.count("'--unregister'"), 2)
        uninstall = function_body(self.text, "Uninstall-FromWsl")
        self.assertLess(uninstall.index("if (-not $dedicated) {"), uninstall.index("'--unregister'"))

    def test_foreign_distro_needs_force_before_anything_changes(self):
        install = function_body(self.text, "Install-ViaWsl")
        self.assertLess(install.index("Assert-DistroUsable $distro"), install.index("Set-DistroVersion2 $distro"))
        self.assertLess(install.index("Assert-DistroUsable $distro"), install.index("Save-GridConfig"))
        guard = function_body(self.text, "Assert-DistroUsable")
        for needle in ("$DedicatedMarker", "'/etc/spencetron'", "if (-not $Forced) {", "-Force"):
            self.assertIn(needle, guard)
        self.assertNotIn("Read-Host", self.text)  # fails closed, also without a console

    def test_full_shutdown_only_when_nothing_else_runs(self):
        body = function_body(self.text, "Restart-Distro")
        self.assertLess(body.index("Get-RunningDistros"), body.index("'--shutdown'"))
        self.assertLess(body.index("Stop-Install"), body.index("'--shutdown'"))

    def test_uninstall_exists(self):
        for needle in ("[switch]$Uninstall", "[switch]$RemoveDistro", "'--uninstall'",
                       "sudo bash /opt/spencetron/vm/provision.sh --uninstall"):
            self.assertIn(needle, self.text)
        body = function_body(self.text, "Remove-WindowsSide")
        self.assertNotIn("-Recurse", body)  # never deletes the distribution's disk below the app folder


class TestRerunKeepsSettings(unittest.TestCase):
    """#54"""

    def setUp(self):
        self.text = read("Install-Spencetron.ps1")

    def test_saved_settings_are_loaded_and_explicit_options_win(self):
        self.assertIn("$PSBoundParameters", self.text)
        main = function_body(self.text, "Invoke-Main")
        self.assertIn("Read-SavedSettings $ConfigPath", main)
        self.assertIn("Resolve-InstallSettings $BoundParameters $saved", main)
        config = function_body(self.text, "ConvertTo-ConfigObject")
        for key in ("mode", "distro", "sshHost", "sshPort", "address", "port", "withNode", "keepWindowsDrives",
                    "createdDistro"):
            self.assertRegex(config, r"\b%s\s+=" % key)

    def test_port_is_only_forced_when_given(self):
        body = function_body(self.text, "Get-ProvisionArgs")
        self.assertIn("if ($Settings.portExplicit) { $list += @('--port', [string]$Settings.port) }", body)
        self.assertIn("SPENCETRON_PORT", function_body(self.text, "Get-WslServerPort"))

    def test_autostart_is_not_removed_by_a_plain_rerun(self):
        self.assertIn("[switch]$NoAutostart", self.text)
        body = function_body(self.text, "Install-WindowsSide")
        self.assertIn("if ($action -eq 'remove' -and $hasStartup) {", body)
        self.assertEqual(body.count("Remove-Item"), 1)
        action = function_body(self.text, "Get-AutostartAction")
        self.assertIn("if ($wantOn -or $ShortcutExists) { return 'create' }", action)

    def test_keepalive_records_its_distribution(self):
        text = read("Start-Spencetron.ps1")
        start = function_body(text, "Start-KeepAlive")
        self.assertIn("-Value @([string]$process.Id, $Distro)", start)
        self.assertIn("Test-KeepAliveStale", start)
        self.assertIn("Stop-KeepAlive", start)
        self.assertNotIn("--terminate", start)  # the other distribution itself is left alone


class TestUpgradeFromNeonGrid(unittest.TestCase):
    """An installed NeonGrid is upgraded in place: nothing of it is destroyed."""

    UPGRADE_FUNCTIONS = ("Find-LegacyInstall", "Assert-LegacyNotAmbiguous", "Assert-UpgradeConfirmed",
                         "Test-LegacyInsideDistro", "Find-InDistro", "Test-NewWindowsSide", "Move-LegacyKeepAlive",
                         "Remove-LegacyWindowsSide", "Install-WindowsSide", "Complete-WindowsUpgrade",
                         "Get-WslServerPort", "Complete-WslLockdown", "Send-RepoToDistro", "Invoke-WslProvision")

    def setUp(self):
        self.text = read("Install-Spencetron.ps1")
        self.code = strip_comments(self.text)

    def test_legacy_installation_is_described(self):
        for needle in ("$LegacyName = 'NeonGrid'", "$LegacyAppDir = Join-Path $env:LOCALAPPDATA 'NeonGrid'",
                       "$LegacyDefaultDistro = 'NeonGrid'", "$LegacyDedicatedMarker = '/etc/.neongrid-dedicated'",
                       "'NeonGrid.lnk'", "'NeonGrid (background).lnk'"):
            self.assertIn(needle, self.text)
        main = function_body(self.text, "Invoke-Main")
        self.assertIn("Find-LegacyInstall", main)
        # only looked for when there is no Spencetron installation in the target of the run
        self.assertLess(main.index("if ($null -eq $settings -or -not $settings.sameTarget) {"),
                        main.index("Find-LegacyInstall"))
        find = function_body(self.text, "Find-LegacyInstall")
        self.assertIn("Read-SavedSettings $LegacyConfigPath", find)
        self.assertIn("Test-DistroInstalled $LegacyDefaultDistro", find)

    def test_upgrade_path_never_creates_exports_or_unregisters_a_distribution(self):
        for name in self.UPGRADE_FUNCTIONS:
            body = function_body(self.text, name)
            for destructive in ("'--unregister'", "'--export'", "'--import'", "'--install'", "New-GridDistro",
                                "Install-CatalogDistro"):
                self.assertNotIn(destructive, body, name)
        # the two places that can unregister: the temporary base distribution of a
        # fresh install on old WSL, and -Uninstall -RemoveDistro. Neither is reachable
        # while an upgrade is under way.
        self.assertEqual(self.text.count("'--unregister'"), 2)
        self.assertIn("'--unregister'", function_body(self.text, "New-GridDistro"))
        self.assertIn("'--unregister'", function_body(self.text, "Uninstall-FromWsl"))
        self.assertEqual(self.code.count("New-GridDistro $distro"), 1)
        install = function_body(self.text, "Install-ViaWsl")
        guard = install.index("if ($Settings.upgradeFrom -ne '') { Stop-ForMissingUpgradeDistro $distro }")
        self.assertLess(guard, install.index("New-GridDistro $distro"))
        self.assertIn("Stop-Install", function_body(self.text, "Stop-ForMissingUpgradeDistro"))
        # the existing distribution is provisioned under its own name
        self.assertIn("Invoke-WslProvision $distro $provisionArgs", install)
        self.assertNotIn("$LegacyDefaultDistro", install)
        self.assertNotIn("$DefaultDistro", install)

    def test_distribution_disk_is_never_deleted_or_moved(self):
        self.assertNotIn("vhdx", self.code)  # only ever mentioned in comments
        self.assertNotIn("Move-Item", self.code)
        self.assertNotIn("Rename-Item", self.code)
        # recursive deletes exist only for the installer's own temporary staging folder
        for line in self.code.splitlines():
            if "-Recurse" in line:
                self.assertIn("Remove-Item -LiteralPath $stage -Recurse", line)
        self.assertIn("$LegacyAppFiles = @('Start-NeonGrid.ps1', 'neongrid.ico', 'config.json', 'keepalive.pid')",
                      self.text)
        body = strip_comments(function_body(self.text, "Remove-LegacyWindowsSide"))
        self.assertNotIn("distro", body.lower())
        self.assertIn("foreach ($name in $LegacyAppFiles) {", body)
        # the old folder itself only goes when nothing is left in it
        empty = body.index("if (@(Get-ChildItem -LiteralPath $LegacyAppDir -Force).Count -eq 0) {")
        self.assertLess(empty, body.index("Remove-Item -LiteralPath $LegacyAppDir "))
        self.assertEqual(body.count("$LegacyAppDir -Force -ErrorAction"), 1)
        # every other mention of a "distro" folder: the empty-folder check of -Uninstall
        # and the import target of a fresh install
        for line in self.code.splitlines():
            if "'distro'" in line and "Remove-Item" in line:
                self.fail(line)
        uninstall = function_body(self.text, "Remove-WindowsSide")
        self.assertLess(uninstall.index(".Count -eq 0"), uninstall.index("Remove-Item -LiteralPath $folder"))

    def test_nothing_of_neongrid_is_removed_before_the_new_side_is_verified(self):
        # two callers only: the end of a verified upgrade, and -Uninstall
        self.assertEqual(self.code.count("Remove-LegacyWindowsSide"), 3)
        self.assertIn("Remove-LegacyWindowsSide", function_body(self.text, "Remove-WindowsSide"))
        done = function_body(self.text, "Complete-WindowsUpgrade")
        check = done.index("if (-not (Test-NewWindowsSide $Settings)) {")
        self.assertLess(check, done.index("return", check))
        self.assertLess(done.index("return", check), done.index("Move-LegacyKeepAlive"))
        self.assertLess(done.index("Move-LegacyKeepAlive"), done.index("Remove-LegacyWindowsSide"))
        self.assertLess(done.index("Remove-LegacyWindowsSide"), done.index("$Settings.upgradeFrom = ''"))
        verify = function_body(self.text, "Test-NewWindowsSide")
        for needle in ("'Start-Spencetron.ps1'", "Read-SavedSettings $ConfigPath"):
            self.assertIn(needle, verify)
        windows = function_body(self.text, "Install-WindowsSide")
        self.assertEqual(windows.count("Complete-WindowsUpgrade $Settings"), 1)
        for earlier in ("Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-Spencetron.ps1')", "Save-GridConfig $Settings",
                        "New-GridShortcut $paths[$key]", "catch {"):
            self.assertLess(windows.index(earlier), windows.index("Complete-WindowsUpgrade $Settings"), earlier)
        # a failure while creating shortcuts leaves the old ones alone
        catch = windows[windows.index("catch {"):windows.index("Complete-WindowsUpgrade $Settings")]
        self.assertIn("return", catch)
        # ... and all of that only after the Linux side was provisioned successfully
        main = function_body(self.text, "Invoke-Main")
        self.assertLess(main.index("Assert-UpgradeConfirmed $settings"), main.index("Install-ViaWsl $settings"))
        self.assertLess(main.index("Install-ViaSsh $settings"), main.index("Install-WindowsSide $result"))

    def test_upgrade_needs_a_yes_and_recommends_a_backup(self):
        body = function_body(self.text, "Assert-UpgradeConfirmed")
        self.assertIn("if ($Settings.upgradeConfirmed -or $Force) {", body)
        for needle in ("'    wsl --export ' + $Settings.distro", "Nothing was changed", "-Force", "snapshot"):
            self.assertIn(needle, body)
        self.assertLess(body.index("return"), body.index("Stop-Install"))
        for changing in ("Invoke-WslCaptured", "Invoke-Streamed", "Remove-Item", "Save-GridConfig", "Set-Content"):
            self.assertNotIn(changing, body)
        self.assertNotIn("Read-Host", self.text)
        # a NeonGrid found inside a distribution that was named by hand is asked about
        # before anything in it changes
        install = function_body(self.text, "Install-ViaWsl")
        ask = install.index("Assert-UpgradeConfirmed $Settings")
        for later in ("Set-DistroVersion2 $distro", "Save-GridConfig", "'touch', $DedicatedMarker", "Invoke-WslProvision"):
            self.assertLess(ask, install.index(later), later)
        # the started upgrade is remembered, so a re-run after a failure continues
        self.assertRegex(function_body(self.text, "ConvertTo-ConfigObject"), r"\bupgradeFrom\s+=")
        self.assertIn("upgradeConfirmed  = ($upgradeFrom -ne '')", function_body(self.text, "Resolve-InstallSettings"))
        for name in ("Install-ViaWsl", "Install-ViaSsh"):
            self.assertIn("upgradeFrom = $Settings.upgradeFrom", function_body(self.text, name), name)

    def test_old_and_new_installation_together_is_refused(self):
        body = function_body(self.text, "Assert-LegacyNotAmbiguous")
        for needle in ("Test-DistroInstalled $DefaultDistro", "Stop-Install", "Nothing was changed"):
            self.assertIn(needle, body)
        for name in ("Invoke-Main", "Invoke-Uninstall"):
            caller = function_body(self.text, name)
            self.assertLess(caller.index("Assert-LegacyNotAmbiguous $viaLegacy"), caller.index("$settings = $viaLegacy"), name)

    def test_linux_paths_work_before_and_after_the_migration(self):
        # the installer's own staging area does not depend on the installed name
        self.assertIn("$LinuxWork = '/opt/spencetron-src'", self.text)
        self.assertIn("$LinuxBootstrap = '/opt/spencetron-bootstrap.sh'", self.text)
        port = function_body(self.text, "Get-WslServerPort")
        for needle in ("'s/^SPENCETRON_PORT=//p', '/etc/spencetron/spencetron.env'",
                       "'s/^NEONGRID_PORT=//p', '/etc/neongrid/neongrid.env'"):
            self.assertIn(needle, port)
        self.assertLess(port.index("SPENCETRON_PORT"), port.index("NEONGRID_PORT"))
        lockdown = function_body(self.text, "Complete-WslLockdown")
        self.assertIn("@('/opt/spencetron/vm/gridctl', '/opt/neongrid/vm/gridctl')", lockdown)
        uninstall = function_body(self.text, "Uninstall-FromWsl")
        self.assertIn("foreach ($candidate in @($script, '/opt/neongrid/vm/provision.sh')) {", uninstall)
        self.assertIn("$LegacyDedicatedMarker", uninstall)
        self.assertIn("/opt/neongrid/vm/provision.sh --uninstall", function_body(self.text, "Uninstall-FromSsh"))
        guard = function_body(self.text, "Assert-DistroUsable")
        self.assertIn("$LegacyDedicatedMarker", guard)
        self.assertIn("Test-LegacyInsideDistro $Distro", guard)
        self.assertIn("@('/etc/neongrid', '/opt/neongrid')", function_body(self.text, "Test-LegacyInsideDistro"))

    def test_autostart_and_keep_alive_are_carried_over(self):
        windows = function_body(self.text, "Install-WindowsSide")
        self.assertIn("Get-AutostartAction $BoundParameters ($hasStartup -or $legacyStartup)", windows)
        keep = function_body(self.text, "Move-LegacyKeepAlive")
        self.assertIn("Copy-Item -LiteralPath $old -Destination $KeepAlivePidFile", keep)

    def test_uninstall_finds_an_installation_that_was_never_upgraded(self):
        body = function_body(self.text, "Invoke-Uninstall")
        self.assertIn("Find-LegacyInstall", body)
        self.assertIn("Remove-WindowsSide $own $legacy", body)
        # deleting the distribution still needs -RemoveDistro and a dedicated distribution
        wsl = function_body(self.text, "Uninstall-FromWsl")
        self.assertLess(wsl.index("if ($RemoveDistro) {"), wsl.index("'--unregister'"))
        self.assertLess(wsl.index("if (-not $dedicated) {"), wsl.index("'--unregister'"))

    def test_flow_test_covers_the_upgrade_scenarios(self):
        flow = (WINDOWS / "tests" / "Test-InstallFlow.ps1").read_text(encoding="ascii")
        for needle in ("New-LegacyDistro 'NeonGrid' $true", "New-LegacyDistro 'Grid2' $false", "mode = 'ssh'",
                       "10c re-run after the upgrade", "11b plain re-run continues and finishes",
                       "1 fresh install: no upgrade recorded", "the disk of the distribution is where it was",
                       "14 refuses, even with -Force", "17 uninstall",
                       "18 asks first, and says which settings it will use", "18d found inside the VM: asks first",
                       "18g the other installation is not touched", "18h unreachable VM",
                       "19 found through the NeonGrid settings: asks first", "19c -Uninstall -Mode ssh finds it too",
                       "19d no settings anywhere", "20 a fresh installation in its own distribution, without -Force"):
            self.assertIn(needle, flow)

    def test_ssh_mode_looks_into_the_vm_before_it_provisions_one_it_does_not_know(self):
        # vm/provision.sh upgrades a NeonGrid it finds, whatever address the VM was reached
        # under: the installer must find it too, and ask, before anything is copied
        probe = function_body(self.text, "Test-LegacyInsideVm")
        remote = re.search(r"\$remote = '([^']*)'", probe).group(1)
        self.assertEqual(remote, "if test -e /etc/neongrid || test -e /opt/neongrid ; then if test -d /etc/spencetron ; "
                                 "then exit 0 ; fi ; exit 42 ; fi ; exit 0")
        for changing in ("sudo", "rm ", "mv ", ">", '"'):         # read-only; no double quotes (5.1 mangles them)
            self.assertNotIn(changing, remote)
        self.assertIn("if ($code -eq 42) { return $true }", probe)
        self.assertLess(probe.index("if ($code -eq 42) { return $true }"), probe.index("if ($code -ne 0) {"))
        self.assertIn("Nothing was changed", probe)
        for changing in ("Save-GridConfig", "Remove-Item", "Set-Content", "scp.exe"):
            self.assertNotIn(changing, probe)
        self.assertEqual(self.code.count("Test-LegacyInsideVm"), 2)          # the function and its one caller
        main = function_body(self.text, "Invoke-Main")
        look = main.index("if (Test-LegacyInsideVm $candidate) {")
        self.assertLess(main.index("if ($settings.mode -eq 'ssh') {"), look)
        # found: this run is an upgrade that still needs its yes
        found = main[look:main.index("if ($null -ne $separate) {")]
        self.assertIn("$settings.upgradeFrom = $LegacyName", found)
        self.assertIn("$settings.upgradeConfirmed = $false", found)
        self.assertLess(look, main.index("Assert-UpgradeConfirmed $settings"))
        self.assertLess(main.index("Assert-UpgradeConfirmed $settings"), main.index("Install-ViaSsh $settings"))
        # the NeonGrid settings of an ssh installation follow the VM to its new address ...
        self.assertIn("if ($null -ne $found -and $found.source -eq 'config' -and $found.mode -eq 'ssh') {", main)
        self.assertIn("$renamed.sshHost = $settings.sshHost", main)
        self.assertIn("$moved.movedFrom = [string]$found.sshHost", found)
        self.assertIn("Get-Field $Settings 'movedFrom' ''", function_body(self.text, "Assert-UpgradeConfirmed"))
        # ... while the Windows side of a NeonGrid somewhere else is not this upgrade's to remove
        ours = function_body(self.text, "Test-LegacyWindowsSideOurs")
        self.assertIn("if ($other.mode -ne [string]$Settings.mode) { return $false }", ours)
        self.assertIn("if ($other.mode -eq 'wsl') { return ($other.distro -ieq [string]$Settings.distro) }", ours)
        done = function_body(self.text, "Complete-WindowsUpgrade")
        self.assertLess(done.index("if (Test-LegacyWindowsSideOurs $Settings) {"), done.index("Move-LegacyKeepAlive"))
        self.assertIn("if ($upgrading -and (Test-LegacyWindowsSideOurs $Settings)) {",
                      function_body(self.text, "Install-WindowsSide"))
        # a Spencetron installation that is already known is updated without the extra look
        self.assertLess(main.index("if ($null -eq $settings -or -not $settings.sameTarget) {"), look)

    def test_mode_ssh_without_a_host_asks_the_neongrid_settings_before_giving_up(self):
        for name, saved in (("Invoke-Main", "$saved"), ("Invoke-Uninstall", "$Saved")):
            body = function_body(self.text, name)
            first = body.index("try { $settings = Resolve-InstallSettings $BoundParameters %s }" % saved)
            self.assertLess(first, body.index("catch { $resolveError = $_ }"))
            self.assertLess(body.index("catch { $resolveError = $_ }"), body.index("Find-LegacyInstall"))
            self.assertIn("try { $viaLegacy = Resolve-InstallSettings $BoundParameters $found }", body)
            # nothing found that names a target: the original message
            give_up = body.index("elseif ($null -eq $settings) { throw $resolveError }")
            self.assertLess(body.index("if ($null -ne $viaLegacy -and $viaLegacy.sameTarget) {"), give_up)
            self.assertIn("if ($null -eq $settings -or -not $settings.sameTarget) {", body)
        self.assertIn("$legacy = ($null -ne $settings -and $settings.upgradeFrom -ne '')",
                      function_body(self.text, "Invoke-Uninstall"))

    def test_distribution_with_only_the_old_marker_is_not_an_installation(self):
        find = function_body(self.text, "Find-LegacyInstall")
        empty = find.index("if (-not $inside -and -not $new) {")
        self.assertLess(find.index("if (-not $old -and -not $new) { return $null }"), empty)
        self.assertLess(empty, find.index("return $null", empty))
        self.assertLess(find.index("return $null", empty), find.index("$migrated = (-not $inside)"))
        self.assertIn("$inside = (Test-LegacyInsideDistro $LegacyDefaultDistro)", find)
        for changing in ("Invoke-Streamed", "Remove-Item", "'touch'", "Save-GridConfig"):
            self.assertNotIn(changing, find)

    def test_readme_explains_the_upgrade(self):
        readme = (WINDOWS / "README.md").read_text(encoding="utf-8")
        self.assertIn("## Upgrading from NeonGrid", readme)
        section = readme.split("## Upgrading from NeonGrid", 1)[1].split("\n## ", 1)[0]
        for needle in ('wsl --export NeonGrid "$env:USERPROFILE\\NeonGrid-backup.tar"',
                       "powershell -ExecutionPolicy Bypass -File .\\windows\\Install-Spencetron.ps1 -Force",
                       "ext4.vhdx", "-Mode ssh", "-Distro", "%LOCALAPPDATA%\\NeonGrid", "-Uninstall"):
            self.assertIn(needle, section)


class TestPowerShellTestScripts(unittest.TestCase):
    def test_present_ascii_and_referenced(self):
        readme = (WINDOWS / "README.md").read_text()
        for name in ("Test-SpencetronScripts.ps1", "Test-InstallFlow.ps1"):
            text = (WINDOWS / "tests" / name).read_text(encoding="ascii")
            self.assertIn("Install-Spencetron.ps1", text)
            self.assertIn(name, readme)

    def test_scripts_can_be_dot_sourced_without_running(self):
        for name in ("Install-Spencetron.ps1", "Start-Spencetron.ps1"):
            text = read(name)
            guard = text.index("if ($MyInvocation.InvocationName -eq '.') { return }")
            exits = [m.start() for m in re.finditer(r"^\s*exit \S+\s*$", text, re.M)]
            self.assertTrue(exits, name)
            # (the installer's embedded bash bootstrap has its own "exit" lines)
            ps_exits = [pos for pos in exits if "$BootstrapScript = @'" not in text[:pos] or "\n'@" in text[:pos]]
            self.assertTrue(all(pos > guard for pos in ps_exits), name)


class TestReadme(unittest.TestCase):
    def test_windows_readme_matches_the_behaviour(self):
        text = (WINDOWS / "README.md").read_text()
        for needle in ("Spencetron", "-Force", "-KeepWindowsDrives", "-NoAutostart", "-Uninstall", "-RemoveDistro",
                       "wsl --update", "read and **write**", "config.json"):
            self.assertIn(needle, text)
        self.assertNotIn("the installer needs `/mnt/c`", text)
        self.assertNotIn("-Distro MyUbuntu", text)


@unittest.skipUnless(BASH, "bash not available")
class TestBootstrapScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ng-bootstrap-")
        self.boot = os.path.join(self.tmp, "bootstrap.sh")
        with open(self.boot, "w", newline="\n") as handle:
            handle.write(bootstrap_text())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_boot(self, *args):
        return subprocess.run([BASH, self.boot] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)

    def test_syntax_and_usage_errors(self):
        self.assertEqual(subprocess.run([BASH, "-n", self.boot]).returncode, 0)
        self.assertEqual(self.run_boot().returncode, 1)
        proc = self.run_boot("wat", os.path.join(self.tmp, "nothing"))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("unknown mode", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "nothing")))

    def test_incomplete_source_is_reported_and_removed(self):
        work = os.path.join(self.tmp, "src")
        os.makedirs(work)
        proc = self.run_boot("staged", work)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("did not arrive completely", proc.stderr)
        self.assertFalse(os.path.exists(work))

    @unittest.skipUnless(gnu_userland(), "needs GNU sed/find (the bootstrap only ever runs on Ubuntu)")
    def test_staged_run_normalises_crlf_passes_options_and_cleans_up(self):
        work = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(work, "vm", "systemd"))
        os.makedirs(os.path.join(work, "web"))
        out = os.path.join(self.tmp, "out")
        os.makedirs(out)
        provision = ("#!/bin/bash\r\n"
                     "here=\"$(cd \"$(dirname \"$0\")\" && pwd)\"\r\n"
                     "printf '%s\\n' \"$@\" > \"$NG_OUT/args\"\r\n"
                     "cp \"$here/gridctl\" \"$here/systemd/x.service\" \"$here/../web/app.js\" \"$here/../web/logo.png\" \"$NG_OUT/\"\r\n"
                     "exit \"${NG_RC:-0}\"\r\n")
        binary = bytes(range(256)) + b"line\r\n\x00more\r\n"
        for rel, data in (("vm/provision.sh", provision.encode()), ("vm/gridctl", b"#!/usr/bin/env python3\r\nx = 1\r\n"),
                          ("vm/systemd/x.service", b"[Unit]\r\nDescription=x\r\n"), ("web/app.js", b"a\r\nb\r\n"),
                          ("web/logo.png", binary)):
            with open(os.path.join(work, rel), "wb") as handle:
                handle.write(data)
        env = dict(os.environ, NG_OUT=out, NG_RC="0")
        proc = subprocess.run([BASH, self.boot, "staged", work, "--port", "7800", "--with-node"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(Path(out, "args").read_text().split(), ["--port", "7800", "--with-node"])
        self.assertEqual(Path(out, "gridctl").read_bytes(), b"#!/usr/bin/env python3\nx = 1\n")
        self.assertEqual(Path(out, "x.service").read_bytes(), b"[Unit]\nDescription=x\n")
        self.assertEqual(Path(out, "app.js").read_bytes(), b"a\nb\n")
        self.assertEqual(Path(out, "logo.png").read_bytes(), binary)  # binary files are not rewritten
        self.assertFalse(os.path.exists(work))  # source tree removed afterwards

        # the exit code of provision.sh (3 = "restart the distribution") is passed through
        os.makedirs(os.path.join(work, "vm"))
        Path(work, "vm", "provision.sh").write_text("exit 3\n")
        Path(work, "vm", "gridctl").write_text("x\n")
        proc = subprocess.run([BASH, self.boot, "staged", work], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(os.path.exists(work))


if __name__ == "__main__":
    unittest.main()
