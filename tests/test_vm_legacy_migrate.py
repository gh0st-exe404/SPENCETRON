"""Upgrade of an installed NeonGrid (the product's old name) to Spencetron: vm/legacy-migrate,
its glue in vm/provision.sh and vm/session/home-migrate.sh. Runs on macOS/Linux without root.

The NeonGrid machine is rebuilt below a temp directory by the code NeonGrid really shipped: the
rename was mechanical (spencetron <-> neongrid in three spellings), so the old gridctl and the old
bot-defaults.sh are the current ones with the names put back. They write the per-bot conf/env
files, sudoers files, run directories and desktop defaults exactly as an existing installation
has them. legacy-migrate then runs with DRY_RUN=1 + LEGACY_ROOT=<that directory>: files are really
moved there, commands (systemctl, nft, usermod...) are only recorded.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
VM = REPO / "vm"
TOOL = VM / "legacy-migrate"
GRIDCTL = VM / "gridctl"
HOME_MIGRATE = VM / "session" / "home-migrate.sh"
BASH = shutil.which("bash")

OLD_UNITS = ["neongrid.service", "neongrid-firewall.service", "neongrid-firewall-check.service",
             "neongrid-firewall-check.timer", "neongrid-desktop@.service", "neongrid-botd@.service"]

# what NeonGrid's provision.sh wrote (first installation, later --allow-from)
OLD_ENV = """# NeonGrid control server settings (read by neongrid.service and gridctl).
NEONGRID_BIND=0.0.0.0
NEONGRID_PORT=7800
NEONGRID_DATA=/var/lib/neongrid
# Extra host names the UI may be opened under (comma separated). IP addresses,
# localhost and this machine's own host name are always accepted.
NEONGRID_ALLOWED_HOSTS=grid.neongrid.example
# Login. none = no login: the UI opens straight into the grid, and whoever can
# reach its port has full control of the bots (see NEONGRID_ALLOW_FROM).
# password = admin password, chosen on first use with the setup token; set it
# with "sudo bash /opt/neongrid/vm/provision.sh --auth password".
NEONGRID_AUTH=none
# Addresses (IPs / CIDRs, comma separated) that may reach the UI besides this machine.
#   sudo /opt/neongrid/vm/gridctl firewall-sync && sudo systemctl restart neongrid
NEONGRID_ALLOW_FROM=192.168.1.20
"""


def legacy(text: str) -> str:
    """The NeonGrid version of a current file."""
    return text.replace("SPENCETRON", "NEONGRID").replace("Spencetron", "NeonGrid").replace("spencetron", "neongrid")


def load_tool(root=None):
    loader = importlib.machinery.SourceFileLoader("legacy_migrate_under_test", str(TOOL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    env = {"DRY_RUN": "1"}
    if root is not None:
        env["LEGACY_ROOT"] = str(root)
    with mock.patch.dict(os.environ, env):
        loader.exec_module(module)
    return module


def snapshot(top: Path, skip=()) -> dict:
    """{relative path: content | link target | "<dir>"} of a tree."""
    result = {}
    for base, dirs, files in os.walk(str(top)):
        for name in dirs + files:
            full = Path(base) / name
            rel = str(full.relative_to(top))
            if any(rel == s or rel.startswith(s + "/") for s in skip):
                continue
            if full.is_symlink():
                result[rel] = "-> " + os.readlink(str(full))
            elif full.is_dir():
                result[rel] = "<dir>"
            else:
                result[rel] = full.read_bytes()
    return result


class LegacyCase(unittest.TestCase):
    """A temp machine with NeonGrid on it: bots ada (sudo on) and bob (internet off)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self._tmp.name)) / "machine"
        self.root.mkdir()
        self.work = Path(os.path.realpath(self._tmp.name))
        self.old_gridctl = self.work / "old-gridctl"
        self.old_gridctl.write_text(legacy(GRIDCTL.read_text()))
        self.old_defaults = self.work / "old-bot-defaults.sh"
        self.old_defaults.write_text(legacy((VM / "session/bot-defaults.sh").read_text()))

    def tearDown(self):
        self._tmp.cleanup()

    # --- building the old installation -------------------------------------------------
    def path(self, rel: str) -> Path:
        return self.root / rel.lstrip("/")

    def write(self, rel: str, text: str = "x\n") -> Path:
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def gridctl(self, script: Path, *args, stdin=None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("DRY_RUN", "GRIDCTL_ROOT", "LEGACY_ROOT")}
        env.update({"DRY_RUN": "1", "GRIDCTL_ROOT": str(self.root)})
        proc = subprocess.run([sys.executable, str(script), *args], input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, "%s %s: %s %s" % (script.name, args, proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def old_home(self, slug: str) -> Path:
        home = self.path("/home/bot-" + slug)
        home.mkdir(parents=True)
        proc = subprocess.run(
            [BASH, str(self.old_defaults)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            env={"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "NEONGRID_ALLOW_ROOT": "1",
                 "NEONGRID_THEME_DIR": str(self.work / "none"), "NEONGRID_ICON_DIR": str(self.work / "none")})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        profile = home / ".neongrid/chrome-profile/Default"
        profile.mkdir(parents=True)
        (profile / "Cookies").write_text("session cookies of %s\n" % slug)
        (home / ".neongrid/chrome-profile/SingletonLock").symlink_to("oldhost-123")
        (home / ".neongrid/inbox/report.pdf").write_text("uploaded by the user\n")
        (home / ".neongrid/terminal.log").write_text("$ ls\n")
        (home / "notes.txt").write_text("my own file about neongrid\n")
        return home

    def build_legacy(self, homes=True):
        self.write("/etc/neongrid/neongrid.env", OLD_ENV)
        self.write("/etc/neongrid/browser", "/usr/bin/chromium\n")
        self.write("/etc/neongrid/masked-user-managers", "20010\n20011\n")
        self.write("/etc/neongrid/.gridctl.lock", "")
        self.write("/etc/neongrid/xvnc-tcp-flags", "-localhost\n")
        self.gridctl(self.old_gridctl, "bot-create", "ada", "10")
        self.gridctl(self.old_gridctl, "bot-create", "bob", "11")
        self.gridctl(self.old_gridctl, "bot-sudo", "ada", "on")
        self.gridctl(self.old_gridctl, "bot-internet", "bob", "off")
        self.gridctl(self.old_gridctl, "bot-env", "ada", stdin="API_TOKEN=neongrid-secret-value\nGH_USER=ada\n")
        self.assertTrue(self.path("/etc/neongrid/bots/ada.conf").is_file())      # the old gridctl wrote old names
        self.assertTrue(self.path("/etc/sudoers.d/neongrid-bot-ada").is_file())
        self.write("/var/lib/neongrid/grid.db", "SQLite format 3\x00 bots providers api keys; neongrid\n")
        self.write("/var/lib/neongrid/brain/shared/company.md", "# Company\n")
        self.write("/var/lib/neongrid/bots/ada/brain/memory.md", "# Ada remembers\n")
        self.write("/opt/neongrid/vm/gridctl", "#!/usr/bin/python3\n")
        self.write("/opt/neongrid/vm/assets/wallpaper.png", "png")
        self.write("/opt/neongrid-src/vm/provision.sh", "old staging\n")
        self.write("/opt/neongrid-bootstrap.sh", "old bootstrap\n")
        self.write("/opt/neongrid.old.4242/README.md", "left by an interrupted update\n")
        for unit in OLD_UNITS:
            self.write("/etc/systemd/system/" + unit, "[Unit]\nDescription=NeonGrid\n")
        wants = self.path("/etc/systemd/system/multi-user.target.wants")
        wants.mkdir(parents=True)
        for name in ("neongrid.service", "neongrid-firewall.service", "neongrid-desktop@ada.service",
                     "neongrid-botd@ada.service", "neongrid-desktop@bob.service", "neongrid-botd@bob.service"):
            (wants / name).symlink_to("/etc/systemd/system/" + re.sub(r"@[a-z]+\.", "@.", name))
        timers = self.path("/etc/systemd/system/timers.target.wants")
        timers.mkdir()
        (timers / "neongrid-firewall-check.timer").symlink_to("/etc/systemd/system/neongrid-firewall-check.timer")
        self.write("/etc/systemd/system/systemd-resolved.service.d/neongrid.conf",
                   "[Service]\nExecStartPost=+-/opt/neongrid/vm/gridctl resolver-sync\n")
        self.write("/etc/sudoers.d/neongrid", "neongrid ALL=(root) NOPASSWD: /opt/neongrid/vm/gridctl\n")
        self.write("/etc/tmpfiles.d/neongrid.conf", "d /run/neongrid 0755 root root -\n")
        self.write("/etc/polkit-1/rules.d/49-neongrid.rules", "// NeonGrid\n")
        self.write("/etc/apparmor.d/neongrid-chromium", "profile neongrid-chromium /usr/lib/chromium/chromium {}\n")
        self.write("/etc/apparmor.d/local/neongrid-chromium", "# operator addition\n")
        self.write("/etc/opt/chrome/policies/managed/neongrid.json", '{"MetricsReportingEnabled": false}\n')
        self.write("/etc/chromium/policies/managed/neongrid.json", '{"MetricsReportingEnabled": false}\n')
        self.write("/etc/apt/preferences.d/neongrid-xtradeb", "Explanation: NeonGrid: take only Chromium\nPackage: *\n")
        self.write("/etc/.neongrid-dedicated", "")
        self.write("/etc/passwd",
                   "root:x:0:0:root:/root:/bin/bash\n"
                   "neongrid:x:997:996:NeonGrid control server:/var/lib/neongrid:/usr/sbin/nologin\n"
                   "bot-ada:x:1001:1001:NeonGrid bot ada:/home/bot-ada:/bin/bash\n"
                   "bot-bob:x:1002:1002:NeonGrid bot bob:/home/bot-bob:/bin/bash\n")
        self.write("/etc/group", "root:x:0:\nngbots:x:995:bot-ada,bot-bob\nneongrid:x:996:\n")
        if homes and BASH:
            self.old_home("ada")
            self.old_home("bob")

    # --- running the tool -----------------------------------------------------------------
    def tool(self, *args, expect=0, env_extra=None, root=True):
        env = {k: v for k, v in os.environ.items() if k not in ("DRY_RUN", "LEGACY_ROOT", "LEGACY_FAIL_AFTER")}
        env["DRY_RUN"] = "1"
        if root:
            env["LEGACY_ROOT"] = str(self.root)
        env.update(env_extra or {})
        proc = subprocess.run([sys.executable, str(TOOL), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, env=env, timeout=120)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, "exactly one JSON object on stdout: %r / %s" % (proc.stdout, proc.stderr))
        data = json.loads(lines[0])
        self.assertEqual(proc.returncode, expect, "%s -> %s\n%s" % (args, data, proc.stderr))
        data["_stderr"] = proc.stderr
        return data

    def migrate(self, **kwargs):
        return self.tool("run", "--src", str(REPO), **kwargs)

    def account_renamed(self):
        """What usermod/groupmod (only recorded in the dry run) do on a real machine."""
        passwd = self.path("/etc/passwd")
        passwd.write_text(passwd.read_text().replace(
            "neongrid:x:997:996:NeonGrid control server:/var/lib/neongrid",
            "spencetron:x:997:996:Spencetron control server:/var/lib/spencetron").replace("NeonGrid bot", "Spencetron bot"))
        group = self.path("/etc/group")
        group.write_text(group.read_text().replace("neongrid:x:996:", "spencetron:x:996:"))

    def old_named(self):
        """Everything on the machine that still carries the old name, in its path or its text.
        Not counted: the migration record, the compatibility link ~/.neongrid, and content that
        belongs to the user (secrets, database, own files)."""
        allowed_content = ("etc/spencetron/bots/ada.env", "var/lib/spencetron/grid.db", "home/bot-ada/notes.txt",
                           "home/bot-bob/notes.txt")
        hits = []
        for rel, value in snapshot(self.root, skip=("var/lib/spencetron-migration",)).items():
            if re.fullmatch(r"home/bot-[a-z]+/\.neongrid", rel):
                self.assertEqual(value, "-> .spencetron")
                continue
            if "neongrid" in rel.lower():
                hits.append(rel)
            elif isinstance(value, bytes) and b"neongrid" in value.lower() and rel not in allowed_content:
                hits.append(rel + " (content)")
            elif isinstance(value, str) and "neongrid" in value.lower():
                hits.append(rel + " " + value)
        return hits


class TestDetection(LegacyCase):
    def test_clean_machine_has_nothing_to_do(self):
        status = self.tool("status")
        self.assertEqual((status["action"], status["legacy"], status["state"]), ("none", [], "none"))
        self.assertEqual(self.tool("check")["action"], "none")
        result = self.migrate()
        self.assertEqual((result["migrated"], result["commands"]), (False, []))
        self.assertEqual(self.tool("finish")["commands"], [])
        self.assertEqual(snapshot(self.root), {})          # not even the state directory

    def test_spencetron_only_machine_has_nothing_to_do(self):
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\n")
        self.write("/etc/spencetron/bots/ada.conf", "DISPLAY_NUM=10\n")
        self.write("/var/lib/spencetron/grid.db", "db")
        before = snapshot(self.root)
        self.assertEqual(self.tool("status")["action"], "none")
        self.assertEqual(self.migrate()["commands"], [])
        self.assertEqual(snapshot(self.root), before)

    def test_neongrid_is_detected_with_its_bots_and_data(self):
        self.build_legacy(homes=False)
        status = self.tool("status")
        self.assertEqual(status["action"], "migrate")
        self.assertEqual(status["bots"], ["ada", "bob"])
        self.assertIn("/etc/neongrid", status["legacy"])
        self.assertIn("user neongrid", status["legacy"])
        self.assertIn("/etc/systemd/system/neongrid.service", status["legacy"])
        self.assertIn("/etc/neongrid/neongrid.env", status["legacy_data"])
        self.assertIn("/var/lib/neongrid/grid.db", status["legacy_data"])
        self.assertIn("/etc/neongrid/bots/ada.conf", status["legacy_data"])
        self.assertEqual(status["new_data"], [])

    def test_status_check_and_plan_change_nothing(self):
        self.build_legacy(homes=False)
        before = snapshot(self.root)
        for command in ("status", "check", "plan"):
            result = self.tool(command)
            self.assertEqual(result["commands"], [])
        self.assertEqual(snapshot(self.root), before)
        plan = " ".join(self.tool("plan")["plan"])
        for needle in ("ada, bob", "/etc/neongrid to /etc/spencetron", "nft table inet neongrid", "same uid/gid"):
            self.assertIn(needle, plan)

    def test_dry_run_without_a_root_never_migrates(self):
        # DRY_RUN=1 alone = the real machine, read-only: `run` only reports
        result = self.tool("run", "--src", str(REPO), root=False)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["commands"], [])
        self.assertIn("plan", result)

    def test_usage_and_root_requirement(self):
        self.assertIn("usage", self.tool(expect=2)["error"])
        self.assertIn("usage", self.tool("run", expect=2)["error"])
        self.assertIn("usage", self.tool("finish", "--now", expect=2)["error"])
        if os.geteuid() != 0:
            env = {k: v for k, v in os.environ.items() if k not in ("DRY_RUN", "LEGACY_ROOT")}
            proc = subprocess.run([sys.executable, str(TOOL), "status"], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, universal_newlines=True, env=env)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("must run as root", json.loads(proc.stdout)["error"])


@unittest.skipUnless(BASH, "bash not available")
class TestMigration(LegacyCase):
    def test_everything_is_kept_under_the_new_names(self):
        self.build_legacy()
        db = self.path("/var/lib/neongrid/grid.db").read_bytes()
        secrets = self.path("/etc/neongrid/bots/ada.env").read_bytes()
        conf = self.path("/etc/neongrid/bots/bob.conf").read_bytes()
        result = self.migrate()
        self.assertTrue(result["migrated"])
        self.assertEqual(result["bots"], ["ada", "bob"])
        self.assertNotIn("warnings", result)

        # data and settings: same bytes, new place
        self.assertEqual(self.path("/var/lib/spencetron/grid.db").read_bytes(), db)
        self.assertEqual(self.path("/var/lib/spencetron/brain/shared/company.md").read_text(), "# Company\n")
        self.assertEqual(self.path("/var/lib/spencetron/bots/ada/brain/memory.md").read_text(), "# Ada remembers\n")
        self.assertEqual(self.path("/etc/spencetron/bots/ada.env").read_bytes(), secrets)   # secrets are never edited
        self.assertEqual(self.path("/etc/spencetron/bots/bob.conf").read_bytes(), conf)
        self.assertEqual(self.path("/etc/spencetron/browser").read_text(), "/usr/bin/chromium\n")
        self.assertEqual(self.path("/etc/spencetron/masked-user-managers").read_text(), "20010\n20011\n")
        self.assertEqual(self.path("/etc/spencetron/xvnc-tcp-flags").read_text(), "-localhost\n")
        # "allow sudo" of ada survives as the file the new gridctl looks for
        self.assertEqual(self.path("/etc/sudoers.d/spencetron-bot-ada").read_text(),
                         "# Spencetron: passwordless sudo for this bot (toggled from the UI)\n"
                         "bot-ada ALL=(ALL:ALL) NOPASSWD: ALL\n")
        self.assertEqual(self.path("/etc/sudoers.d/spencetron-bot-ada").stat().st_mode & 0o777, 0o440)
        self.assertFalse(self.path("/etc/sudoers.d/spencetron-bot-bob").exists())
        # files that are only written on some provisioning runs were renamed, not dropped
        self.assertTrue(self.path("/etc/opt/chrome/policies/managed/spencetron.json").is_file())
        self.assertTrue(self.path("/etc/chromium/policies/managed/spencetron.json").is_file())
        self.assertEqual(self.path("/etc/apparmor.d/local/spencetron-chromium").read_text(), "# operator addition\n")
        self.assertIn("Spencetron: take only Chromium", self.path("/etc/apt/preferences.d/spencetron-xtradeb").read_text())
        self.assertTrue(self.path("/etc/.spencetron-dedicated").exists())
        # the bots' private /tmp moved along (the units bind-mount the new path)
        self.assertTrue(self.path("/var/lib/spencetron-tmp/ada/.X11-unix").is_dir())

        # the new gridctl reads the migrated machine: same bots, same switches
        bots = {b["slug"]: b for b in self.gridctl(GRIDCTL, "list")["bots"]}
        self.assertEqual(sorted(bots), ["ada", "bob"])
        self.assertEqual((bots["ada"]["display"], bots["bob"]["display"]), (10, 11))
        self.assertEqual(self.gridctl(GRIDCTL, "bot-status", "ada")["sudo"], "on")
        self.assertEqual(self.gridctl(GRIDCTL, "bot-status", "bob")["sudo"], "off")
        self.assertEqual(self.gridctl(GRIDCTL, "bot-status", "bob")["internet"], "off")
        access = self.gridctl(GRIDCTL, "access")
        self.assertEqual((access["port"], access["allow_from"], access["bind"]), (7800, ["192.168.1.20"], "0.0.0.0"))
        sync = self.gridctl(GRIDCTL, "firewall-sync")
        self.assertIn("table inet spencetron {", sync["ruleset"])
        self.assertNotIn("neongrid", sync["ruleset"])
        self.assertIn("tcp dport 7800", sync["ruleset"])

    def test_no_old_named_artifact_is_left(self):
        self.build_legacy()
        self.migrate()
        self.account_renamed()
        self.tool("finish")
        # the new desktop defaults are written at the next desktop start
        for slug in ("ada", "bob"):
            proc = subprocess.run(
                [BASH, str(VM / "session/bot-defaults.sh")], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                env={"HOME": str(self.path("/home/bot-" + slug)), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                     "SPENCETRON_ALLOW_ROOT": "1"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
        # (one hit is the user's own value: a host name that contains the old name)
        self.assertEqual(self.old_named(), ["etc/spencetron/spencetron.env (content)"])
        self.assertEqual([line for line in self.path("/etc/spencetron/spencetron.env").read_text().splitlines()
                          if "neongrid" in line.lower()], ["SPENCETRON_ALLOWED_HOSTS=grid.neongrid.example"])
        # in particular nothing systemd, sudo, polkit, D-Bus, AppArmor or the browser would still load
        for rel in ("/etc/neongrid", "/var/lib/neongrid", "/var/lib/neongrid-tmp", "/run/neongrid", "/opt/neongrid",
                    "/opt/neongrid-src", "/opt/neongrid-bootstrap.sh", "/opt/neongrid.old.4242",
                    "/etc/sudoers.d/neongrid", "/etc/sudoers.d/neongrid-bot-ada", "/etc/tmpfiles.d/neongrid.conf",
                    "/etc/polkit-1/rules.d/49-neongrid.rules", "/etc/dbus-1/system.d/neongrid-offline.conf",
                    "/etc/apparmor.d/neongrid-chromium", "/etc/opt/chrome/policies/managed/neongrid.json",
                    "/etc/systemd/system/systemd-resolved.service.d/neongrid.conf"):
            self.assertFalse(os.path.lexists(str(self.path(rel))), rel)
        self.assertEqual(sorted(p.name for p in self.path("/etc/systemd/system").rglob("*neongrid*")), [])
        status = self.tool("status")
        self.assertEqual((status["action"], status["legacy"], status["legacy_data"], status["state"]),
                         ("none", [], [], "complete"))

    def test_commands_stop_everything_before_anything_moves(self):
        self.build_legacy()
        commands = self.migrate()["commands"]

        def index(fragment):
            hits = [i for i, c in enumerate(commands) if fragment in c]
            self.assertTrue(hits, "%r not in %r" % (fragment, commands))
            return hits[0]

        # the server first (it must not act on bots while they are taken down), then every bot
        self.assertLess(index("systemctl stop neongrid.service"), index("systemctl stop neongrid-botd@ada.service"))
        for slug in ("ada", "bob"):
            self.assertLess(index("systemctl stop neongrid-botd@%s.service" % slug),
                            index("systemctl stop neongrid-desktop@%s.service" % slug))
            # regular stop first (the browser writes its profile), SIGKILL only for what is left
            self.assertLess(index("systemctl stop neongrid-desktop@%s.service" % slug),
                            index("systemctl kill --kill-whom=all --signal=SIGKILL neongrid-botd@%s.service" % slug))
            self.assertLess(index("systemctl stop neongrid-desktop@%s.service" % slug), index("pkill -KILL -U bot-" + slug))
        self.assertIn("systemctl stop neongrid-firewall-check.timer neongrid-firewall-check.service", commands)
        self.assertIn("systemctl stop 'neongrid-botd@*.service' 'neongrid-desktop@*.service'", commands)
        stopped = index("pkill -KILL -U neongrid")
        disabled = index("systemctl disable ")
        for name in ("neongrid.service", "neongrid-firewall.service", "neongrid-firewall-check.timer",
                     "neongrid-desktop@ada.service", "neongrid-botd@bob.service"):
            self.assertIn(name, commands[disabled])
        self.assertLess(stopped, disabled)
        self.assertLess(disabled, index("systemctl daemon-reload"))
        # the old table only goes once no bot process exists; the account is renamed, not recreated
        self.assertLess(stopped, index("nft delete table inet neongrid"))
        self.assertLess(index("nft delete table inet neongrid"), index("groupmod --new-name spencetron neongrid"))
        self.assertIn("usermod --login spencetron --home /var/lib/spencetron --comment 'Spencetron control server' neongrid",
                      commands)
        self.assertIn("apparmor_parser -R /etc/apparmor.d/neongrid-chromium", commands)
        self.assertIn("chown -R -h spencetron:spencetron /var/lib/spencetron", commands)
        self.assertLess(index("usermod --login spencetron"), index("chown -R -h spencetron:spencetron"))
        self.assertIn("usermod --comment 'Spencetron bot ada' bot-ada", commands)
        self.assertFalse([c for c in commands if c.startswith(("userdel", "groupdel", "useradd", "rm "))], commands)
        # never a new unit before provisioning installed it
        self.assertFalse([c for c in commands if "spencetron-desktop@" in c or "spencetron.service" in c], commands)

    def test_marker_records_the_enabled_desktops_and_a_copy_of_the_old_config(self):
        self.build_legacy(homes=False)
        self.path("/etc/systemd/system/multi-user.target.wants/neongrid-desktop@bob.service").unlink()
        self.migrate()
        state = self.path("/var/lib/spencetron-migration")
        self.assertEqual(state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((state / "enabled-bots").read_text(), "ada\n")
        self.assertTrue((state / "started").is_file())
        self.assertTrue((state / "phase1-done").is_file())
        self.assertFalse((state / "complete").exists())
        log = (state / "log").read_text()
        for needle in ("stopping the NeonGrid services", "deleting the nft table inet neongrid",
                       "renaming the service account neongrid to spencetron", "/etc/neongrid is now /etc/spencetron",
                       "verified: /var/lib/spencetron/grid.db", "NEONGRID_* keys", "sudo permission of bot ada kept"):
            self.assertIn(needle, log)
        self.assertEqual((state / "etc-neongrid.tar").stat().st_mode & 0o777, 0o600)
        with tarfile.open(str(state / "etc-neongrid.tar")) as archive:
            names = archive.getnames()
            self.assertIn("etc/neongrid/neongrid.env", names)
            self.assertIn("etc/neongrid/bots/ada.env", names)
            self.assertIn("etc/sudoers.d/neongrid-bot-ada", names)
            self.assertEqual(archive.extractfile("etc/neongrid/neongrid.env").read().decode(), OLD_ENV)

        # phase 2: only what was enabled is enabled and started, through the NEW gridctl
        self.account_renamed()
        finish = self.tool("finish")
        self.assertEqual(finish["commands"], [
            "systemctl enable spencetron-desktop@ada.service spencetron-botd@ada.service",
            "/opt/spencetron/vm/gridctl desktop-start ada"])
        self.assertEqual((finish["enabled"], finish["started"]), (["ada"], ["ada"]))
        self.assertTrue((state / "complete").is_file())
        self.assertFalse((state / "started").exists())
        self.assertEqual(self.tool("finish")["commands"], [])      # once

    def test_finish_with_no_start_enables_only(self):
        self.build_legacy(homes=False)
        self.migrate()
        finish = self.tool("finish", "--no-start")
        self.assertEqual(finish["commands"], [
            "systemctl enable spencetron-desktop@ada.service spencetron-botd@ada.service",
            "systemctl enable spencetron-desktop@bob.service spencetron-botd@bob.service"])
        self.assertEqual(finish["started"], [])
        self.assertEqual(self.tool("status")["state"], "complete")

    def test_finish_refuses_before_phase_one_is_through(self):
        self.build_legacy(homes=False)
        self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": "units"})
        self.assertIn("not through", self.tool("finish", expect=1)["error"])


@unittest.skipUnless(BASH, "bash not available")
class TestIdempotencyAndResume(LegacyCase):
    STEPS = ("begin", "stop", "units", "firewall", "sudoers", "system-files", "account", "dirs", "config",
             "account-cleanup", "homes")
    VOLATILE = ("var/lib/spencetron-migration/log", "var/lib/spencetron-migration/etc-neongrid.tar",
                "var/lib/spencetron-migration/started", "var/lib/spencetron-migration/phase1-done",
                "var/lib/spencetron-migration/complete", "var/lib/spencetron-migration/lock")

    def straight_run(self):
        self.build_legacy()
        self.migrate()
        self.account_renamed()
        self.tool("finish")
        return snapshot(self.root, skip=self.VOLATILE)

    def test_second_run_changes_nothing(self):
        want = self.straight_run()
        again = self.migrate()
        self.assertEqual((again["migrated"], again["commands"], again["steps"]), (False, [], []))
        self.assertEqual(self.tool("finish")["commands"], [])
        self.assertEqual(self.tool("check")["action"], "none")
        self.assertEqual(snapshot(self.root, skip=self.VOLATILE), want)

    def test_phase_one_twice_before_finish_is_harmless(self):
        self.build_legacy()
        self.migrate()
        once = snapshot(self.root, skip=self.VOLATILE)
        again = self.migrate()                       # e.g. provisioning failed later and is run again
        self.assertEqual(again["action"], "resume")
        self.assertNotIn("warnings", again)
        self.assertEqual(snapshot(self.root, skip=self.VOLATILE), once)
        # nothing is stopped twice: the old units are gone, the new ones may be running by now
        self.assertFalse([c for c in again["commands"] if c.startswith(("systemctl stop", "systemctl disable", "pkill"))],
                         again["commands"])
        self.assertEqual(self.tool("finish")["enabled"], ["ada", "bob"])

    def test_interrupted_after_any_step_then_run_again(self):
        want = self.straight_run()
        for step in self.STEPS:
            with self.subTest(interrupted_after=step):
                shutil.rmtree(str(self.root))
                self.root.mkdir()
                self.build_legacy()
                failed = self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": step})
                self.assertIn("interrupted after step '%s'" % step, failed["error"])
                status = self.tool("status")
                self.assertEqual((status["state"], status["action"]), ("started", "resume"))
                self.assertEqual(self.tool("check")["action"], "resume")       # never "refuse" half way
                # no bot data is ever in neither place
                for old, new in (("/var/lib/neongrid/grid.db", "/var/lib/spencetron/grid.db"),
                                 ("/etc/neongrid/bots/ada.env", "/etc/spencetron/bots/ada.env"),
                                 ("/home/bot-ada/.neongrid/chrome-profile/Default/Cookies",
                                  "/home/bot-ada/.spencetron/chrome-profile/Default/Cookies")):
                    self.assertTrue(self.path(old).is_file() or self.path(new).is_file(), (step, old))
                if step in ("account", "dirs", "config", "account-cleanup", "homes"):
                    self.account_renamed()              # usermod really ran before the interruption
                resumed = self.migrate()
                self.assertEqual(resumed["action"], "resume")
                self.account_renamed()
                finish = self.tool("finish")
                # the desktops are remembered although their old units were already gone
                self.assertEqual(finish["enabled"], ["ada", "bob"])
                self.assertEqual(snapshot(self.root, skip=self.VOLATILE), want)

    def test_interrupted_in_the_middle_of_a_directory_move(self):
        # /etc/spencetron exists already (an empty one, e.g. made by a tool that only wanted its
        # lock file) so the entries are moved one by one; half of them made it before the crash
        self.build_legacy(homes=False)
        self.tool("run", "--src", str(REPO), expect=1, env_extra={"LEGACY_FAIL_AFTER": "account"})
        self.path("/etc/spencetron/bots").mkdir(parents=True)
        self.write("/etc/spencetron/.gridctl.lock", "")
        self.write("/etc/spencetron/browser", "/usr/bin/google-chrome-stable\n")       # written by a newer run
        os.rename(str(self.path("/etc/neongrid/neongrid.env")), str(self.path("/etc/spencetron/neongrid.env")))
        os.rename(str(self.path("/etc/neongrid/bots/ada.conf")), str(self.path("/etc/spencetron/bots/ada.conf")))
        self.assertEqual(self.tool("check")["action"], "resume")
        result = self.migrate()
        self.assertNotIn("warnings", result)
        self.assertFalse(self.path("/etc/neongrid").exists())
        self.assertEqual(sorted(p.name for p in self.path("/etc/spencetron/bots").iterdir()),
                         ["ada.conf", "ada.env", "bob.conf", "bob.env"])
        self.assertIn("SPENCETRON_PORT=7800", self.path("/etc/spencetron/spencetron.env").read_text())
        self.assertFalse(self.path("/etc/spencetron/neongrid.env").exists())
        self.assertEqual(self.path("/etc/spencetron/browser").read_text(), "/usr/bin/google-chrome-stable\n")
        self.assertEqual(self.tool("finish")["enabled"], ["ada", "bob"])

    def test_a_file_that_exists_under_both_names_stops_the_run_and_loses_nothing(self):
        self.build_legacy(homes=False)
        self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": "account"})
        self.write("/var/lib/spencetron/brain/shared/company.md", "# another company\n")
        refused = self.migrate(expect=4)
        self.assertTrue(refused["refused"])
        self.assertIn("/var/lib/neongrid/brain/shared/company.md and /var/lib/spencetron/brain/shared/company.md both exist",
                      refused["error"])
        self.assertEqual(self.path("/var/lib/neongrid/brain/shared/company.md").read_text(), "# Company\n")
        self.assertEqual(self.path("/var/lib/spencetron/brain/shared/company.md").read_text(), "# another company\n")
        self.assertFalse(self.path("/var/lib/spencetron-migration/phase1-done").exists())
        # the operator decides, the next run goes through
        self.path("/var/lib/spencetron/brain/shared/company.md").unlink()
        self.migrate()
        self.assertEqual(self.path("/var/lib/spencetron/brain/shared/company.md").read_text(), "# Company\n")
        self.assertTrue(self.path("/var/lib/spencetron/grid.db").is_file())
        self.assertFalse(self.path("/var/lib/neongrid").exists())

    def test_running_from_the_old_install_folder_leaves_it_with_a_warning(self):
        self.build_legacy(homes=False)
        src = self.path("/opt/neongrid")
        (src / "vm/session").mkdir(parents=True)
        shutil.copy(str(HOME_MIGRATE), str(src / "vm/session/home-migrate.sh"))
        result = self.tool("run", "--src", str(src))
        self.assertTrue(src.is_dir())
        self.assertTrue(any("/opt/neongrid is the folder this installation runs from" in w for w in result["warnings"]))
        self.assertFalse(self.path("/opt/neongrid-src").exists())



class TestPreflight(LegacyCase):
    """Whatever would stop `run` half way is refused by `check`, before a single service is stopped."""

    def assert_refused_untouched(self, *needles, env_extra=None):
        before = snapshot(self.root)
        self.assertEqual(self.tool("status", env_extra=env_extra)["action"], "refuse")
        for command in (("check",), ("run", "--src", str(REPO))):
            refused = self.tool(*command, expect=4, env_extra=env_extra)
            self.assertTrue(refused["refused"])
            self.assertEqual(refused["commands"], [], command)
            for needle in needles + ("Nothing on this machine was changed.",):
                self.assertIn(needle, refused["error"], command)
        self.assertEqual(snapshot(self.root), before)       # not even the state directory
        return refused["error"]

    def link_away(self, rel: str, target_rel: str) -> Path:
        target = self.path(target_rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(str(self.path(rel)), str(target))
        self.path(rel).symlink_to(str(target))
        return target

    @unittest.skipUnless(BASH, "bash not available")
    def test_linked_data_directory_is_renamed_as_a_link_and_the_data_stays_put(self):
        self.build_legacy(homes=False)
        target = self.link_away("/var/lib/neongrid", "/data/grid")
        db = (target / "grid.db").read_bytes()
        self.assertEqual(self.tool("check")["action"], "migrate")
        result = self.migrate()
        self.assertNotIn("warnings", result)
        self.assertFalse(os.path.lexists(str(self.path("/var/lib/neongrid"))))
        self.assertEqual(os.readlink(str(self.path("/var/lib/spencetron"))), str(target))
        self.assertEqual((target / "grid.db").read_bytes(), db)                 # never moved off its disk
        self.assertEqual(self.path("/var/lib/spencetron/brain/shared/company.md").read_text(), "# Company\n")
        self.assertIn("chown -R -h spencetron:spencetron /var/lib/spencetron/", result["commands"])
        self.assertTrue(any("still leads to %s" % target in step for step in result["steps"]), result["steps"])
        self.assertTrue(self.path("/var/lib/spencetron-migration/phase1-done").is_file())
        again = self.migrate()
        self.assertEqual(again["action"], "resume")
        self.assertEqual(os.readlink(str(self.path("/var/lib/spencetron"))), str(target))
        self.account_renamed()
        self.assertEqual(self.tool("finish")["enabled"], ["ada", "bob"])
        self.assertEqual(self.tool("status")["action"], "none")

    @unittest.skipUnless(BASH, "bash not available")
    def test_linked_config_directory_is_renamed_as_a_link_and_backed_up_by_content(self):
        self.build_legacy(homes=False)
        target = self.link_away("/etc/neongrid", "/data/etc-grid")
        self.migrate()
        self.assertEqual(os.readlink(str(self.path("/etc/spencetron"))), str(target))
        self.assertIn("SPENCETRON_PORT=7800", (target / "spencetron.env").read_text())
        self.assertFalse(os.path.lexists(str(self.path("/etc/neongrid"))))
        with tarfile.open(str(self.path("/var/lib/spencetron-migration/etc-neongrid.tar"))) as archive:
            self.assertEqual(archive.extractfile("etc/neongrid/neongrid.env").read().decode(), OLD_ENV)

    def test_link_that_cannot_simply_be_renamed_is_refused_before_anything_changes(self):
        # the link leads nowhere
        self.build_legacy(homes=False)
        shutil.rmtree(str(self.path("/var/lib/neongrid")))
        self.path("/var/lib/neongrid").symlink_to("/nowhere/at/all")
        self.assert_refused_untouched("/var/lib/neongrid is a symbolic link (to /nowhere/at/all)",
                                      "does not lead to a directory")
        # a link AND something under the new name
        self.path("/var/lib/neongrid").unlink()
        self.write("/data/grid/grid.db", "db\n")
        self.path("/var/lib/neongrid").symlink_to(str(self.path("/data/grid")))
        self.path("/var/lib/spencetron/brain").mkdir(parents=True)
        self.assert_refused_untouched("/var/lib/neongrid is a symbolic link", "/var/lib/spencetron exists as well",
                                      "sudo mv /var/lib/spencetron /var/lib/spencetron.aside")

    def test_something_that_is_not_a_directory_is_refused_before_anything_changes(self):
        self.build_legacy(homes=False)
        self.write("/etc/spencetron", "a file somebody left\n")
        self.assert_refused_untouched("/etc/spencetron exists and is not a directory",
                                      "sudo mv /etc/spencetron /etc/spencetron.aside")

    def test_mounted_data_volume_is_refused_by_check_with_the_way_out(self):
        self.build_legacy(homes=False)
        mounted = {"LEGACY_MOUNTS": "/var/lib/neongrid"}
        error = self.assert_refused_untouched(
            "/var/lib/neongrid is a mount point", "Mount that volume at /var/lib/spencetron instead",
            "sudo umount /var/lib/neongrid", "/etc/fstab", "sudo rmdir /var/lib/neongrid", env_extra=mounted)
        self.assertNotIn("both a NeonGrid installation", error)
        # the same for the configuration and for the bots' /tmp base
        self.assert_refused_untouched("/etc/neongrid is a mount point", "sudo cp -a /etc/neongrid /etc/neongrid.copy",
                                      env_extra={"LEGACY_MOUNTS": "/etc/neongrid"})
        self.write("/var/lib/neongrid-tmp/ada/x", "")
        self.assert_refused_untouched("/var/lib/neongrid-tmp is a mount point",
                                      env_extra={"LEGACY_MOUNTS": "/var/lib/neongrid-tmp"})

    @unittest.skipUnless(BASH, "bash not available")
    def test_after_the_volume_was_mounted_at_the_new_place_the_migration_goes_through(self):
        # what the refusal above asks for: umount, mount at /var/lib/spencetron, rmdir the old mount point
        self.build_legacy(homes=False)
        os.rename(str(self.path("/var/lib/neongrid")), str(self.path("/var/lib/spencetron")))
        db = self.path("/var/lib/spencetron/grid.db").read_bytes()
        # without the mount it would be a second installation with a database of its own
        self.assertEqual(self.tool("status")["action"], "refuse")
        mounted = {"LEGACY_MOUNTS": "/var/lib/spencetron"}
        status = self.tool("check", env_extra=mounted)
        self.assertEqual((status["action"], status["relocated"]), ("migrate", True))
        result = self.migrate(env_extra=mounted)
        self.assertTrue(any("already mounted at /var/lib/spencetron" in step for step in result["steps"]))
        self.assertEqual(self.path("/var/lib/spencetron/grid.db").read_bytes(), db)
        self.assertTrue(self.path("/etc/spencetron/bots/ada.conf").is_file())
        self.assertFalse(self.path("/etc/neongrid").exists())
        # ... but never when the old side has a database too, or the new side has settings of its own
        for extra in ("/var/lib/neongrid/grid.db", "/etc/spencetron/spencetron.env"):
            with self.subTest(extra):
                shutil.rmtree(str(self.root))
                self.root.mkdir()
                self.build_legacy(homes=False)
                os.rename(str(self.path("/var/lib/neongrid")), str(self.path("/var/lib/spencetron")))
                self.write(extra, "something of its own\n")
                refused = self.tool("check", expect=4, env_extra=mounted)
                self.assertIn("both a NeonGrid installation", refused["error"])

    def test_file_under_both_names_is_found_by_check(self):
        self.build_legacy(homes=False)
        self.write("/var/lib/spencetron/brain/shared/company.md", "# another company\n")
        self.write("/etc/spencetron/xvnc-tcp-flags", "-something-else\n")
        self.write("/etc/spencetron/browser", "/usr/bin/google-chrome-stable\n")       # regenerated: no conflict
        self.write("/etc/spencetron/masked-user-managers", "20099\n")                  # merged: no conflict
        error = self.assert_refused_untouched(
            "/var/lib/neongrid/brain/shared/company.md and /var/lib/spencetron/brain/shared/company.md both exist",
            "/etc/neongrid/xvnc-tcp-flags and /etc/spencetron/xvnc-tcp-flags both exist", "ALSO:")
        self.assertNotIn("/etc/spencetron/browser", error)
        self.assertNotIn("masked-user-managers", error)

    def test_started_from_inside_a_unit_the_migration_stops_is_refused(self):
        self.build_legacy(homes=False)
        for unit in ("neongrid-desktop@ada.service", "neongrid-botd@bob.service", "neongrid.service",
                     "spencetron-desktop@ada.service"):
            with self.subTest(unit):
                self.write("/proc/self/cgroup", "0::/system.slice/system-x.slice/%s\n" % unit)
                self.assert_refused_untouched("this is running inside %s" % unit, "it would end itself half way",
                                              "over ssh", "wsl -d <distribution> -u root")
                self.path("/proc/self/cgroup").unlink()
        # cgroup v1 lines, a login session, a unit that only looks similar: not in the way
        self.write("/proc/self/cgroup", "12:pids:/user.slice/user-1000.slice/session-3.scope\n"
                                        "0::/system.slice/neongrid-backup.service\n1:name=systemd:/system.slice/ssh.service\n")
        self.assertEqual(self.tool("check")["action"], "migrate")

    def test_inside_a_bot_unit_on_a_machine_without_neongrid_is_nobodys_business(self):
        self.write("/proc/self/cgroup", "0::/system.slice/spencetron-desktop@ada.service\n")
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\n")
        self.assertEqual(self.tool("check")["action"], "none")

    @unittest.skipUnless(BASH, "bash not available")
    def test_problem_found_after_the_migration_began_does_not_claim_nothing_changed(self):
        self.build_legacy(homes=False)
        self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": "account"})
        self.write("/var/lib/spencetron/brain/shared/company.md", "# another company\n")
        for command in (("check",), ("run", "--src", str(REPO))):
            refused = self.tool(*command, expect=4)
            self.assertIn("both exist and differ", refused["error"])
            self.assertIn("The migration that was begun earlier stays as it is", refused["error"])
            self.assertNotIn("Nothing on this machine was changed", refused["error"])
            self.assertEqual(refused["commands"], [])
        # ... and a refusal that only a step runs into (something appeared meanwhile) says so as well
        tool = load_tool(self.root)
        self.path("/var/lib/spencetron/brain/shared/company.md").unlink()

        def late():
            raise tool.Refused("/x and /y both exist and differ.")
        tool.step_dirs = late
        with mock.patch.object(sys, "stderr"), self.assertRaises(tool.Refused) as caught:
            tool.cmd_run(str(REPO))
        self.assertIn("/x and /y both exist and differ. The migration had already begun when this was found "
                      "(step 'dirs')", str(caught.exception))
        self.assertIn("Nothing was deleted", str(caught.exception))


class TestUnitDropIns(LegacyCase):
    """What an operator added with `systemctl edit neongrid...` follows the unit to its new name."""

    PROXY = "[Service]\nEnvironment=HTTPS_PROXY=http://proxy.example:3128\n"

    def build_with_dropins(self):
        self.build_legacy(homes=False)
        self.write("/etc/systemd/system/neongrid.service.d/override.conf", self.PROXY)
        self.write("/etc/systemd/system/neongrid-desktop@.service.d/limits.conf", "[Service]\nMemoryMax=4G\n")
        self.write("/etc/systemd/system/neongrid-botd@ada.service.d/env.conf",
                   "[Service]\nEnvironment=NEONGRID_EXTRA=/opt/neongrid/extra\n")
        self.write("/etc/systemd/system/neongrid-firewall-check.timer.d/often.conf", "[Timer]\nOnUnitActiveSec=10s\n")
        self.write("/etc/systemd/system/neongridx.service.d/other.conf", "[Service]\n")      # not one of ours

    @unittest.skipUnless(BASH, "bash not available")
    def test_dropins_are_carried_over_unchanged_and_reported(self):
        self.build_with_dropins()
        result = self.migrate()
        unit_dir = self.path("/etc/systemd/system")
        self.assertEqual((unit_dir / "spencetron.service.d/override.conf").read_text(), self.PROXY)
        self.assertEqual((unit_dir / "spencetron-desktop@.service.d/limits.conf").read_text(), "[Service]\nMemoryMax=4G\n")
        self.assertEqual((unit_dir / "spencetron-firewall-check.timer.d/often.conf").read_text(),
                         "[Timer]\nOnUnitActiveSec=10s\n")
        self.assertIn("NEONGRID_EXTRA=/opt/neongrid/extra", (unit_dir / "spencetron-botd@ada.service.d/env.conf").read_text())
        self.assertEqual(sorted(p.name for p in unit_dir.glob("neongrid*")), ["neongridx.service.d"])
        steps = " | ".join(result["steps"])
        for name in ("neongrid.service.d", "neongrid-desktop@.service.d", "neongrid-botd@ada.service.d",
                     "neongrid-firewall-check.timer.d"):
            self.assertIn("/etc/systemd/system/%s now apply to the new unit" % name, steps)
        # only the one that names something that no longer exists needs the operator
        self.assertEqual(len(result["warnings"]), 1, result["warnings"])
        self.assertIn("/etc/systemd/system/spencetron-botd@ada.service.d/env.conf still mentions NeonGrid",
                      result["warnings"][0])
        commands = result["commands"]
        self.assertIn("systemctl daemon-reload", commands)
        # as they were, in the copy of the old configuration
        with tarfile.open(str(self.path("/var/lib/spencetron-migration/etc-neongrid.tar"))) as archive:
            self.assertEqual(archive.extractfile("etc/systemd/system/neongrid.service.d/override.conf").read().decode(),
                             self.PROXY)
        again = self.migrate()
        self.assertNotIn("warnings", again)
        self.assertEqual((unit_dir / "spencetron.service.d/override.conf").read_text(), self.PROXY)

    def test_a_forgotten_dropin_does_not_pass_verification(self):
        self.build_with_dropins()
        tool = load_tool(self.root)
        self.assertIn("/etc/systemd/system/neongrid.service.d", tool.leftovers())
        self.assertNotIn("/etc/systemd/system/neongridx.service.d", tool.leftovers())

    def test_dropin_that_exists_under_both_names_is_refused_by_check(self):
        self.build_with_dropins()
        self.write("/etc/systemd/system/spencetron.service.d/override.conf", "[Service]\nEnvironment=HTTPS_PROXY=\n")
        before = snapshot(self.root)
        refused = self.tool("check", expect=4)
        self.assertIn("/etc/systemd/system/neongrid.service.d/override.conf and "
                      "/etc/systemd/system/spencetron.service.d/override.conf both exist and differ", refused["error"])
        self.assertEqual(self.tool("run", "--src", str(REPO), expect=4)["commands"], [])
        self.assertEqual(snapshot(self.root), before)

    def test_uninstall_leaves_the_operators_dropins_and_says_so(self):
        self.build_with_dropins()
        purge = self.tool("purge")
        self.assertTrue(self.path("/etc/systemd/system/neongrid.service.d/override.conf").is_file())
        self.assertFalse(self.path("/etc/systemd/system/spencetron.service.d").exists())
        self.assertTrue(any("left in place (your own systemd drop-ins" in step and "neongrid.service.d" in step
                            for step in purge["steps"]), purge["steps"])


class TestBothPresent(LegacyCase):
    def build_both(self):
        self.build_legacy(homes=False)
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\nSPENCETRON_AUTH=none\n")
        self.write("/etc/spencetron/bots/zed.conf", "DISPLAY_NUM=10\nCDP_PORT=9310\nGEOMETRY=1440x900\nINTERNET=on\n")
        self.write("/var/lib/spencetron/grid.db", "the other grid\n")

    def test_refuses_and_touches_nothing(self):
        self.build_both()
        before = snapshot(self.root)
        status = self.tool("status")
        self.assertEqual(status["action"], "refuse")
        for command in (("check",), ("run", "--src", str(REPO))):
            refused = self.tool(*command, expect=4)
            self.assertTrue(refused["refused"])
            self.assertEqual(refused["commands"], [])
            for needle in ("both a NeonGrid installation", "/etc/neongrid/neongrid.env", "/etc/spencetron/spencetron.env",
                           "Nothing was touched", "sudo mv /etc/spencetron /etc/spencetron.aside"):
                self.assertIn(needle, refused["error"])
            self.assertIn("REFUSED", refused["_stderr"])
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.tool("finish")["commands"], [])
        self.assertEqual(snapshot(self.root), before)

    def test_any_single_piece_of_data_on_the_new_side_is_enough(self):
        for rel in ("/etc/spencetron/spencetron.env", "/etc/spencetron/bots/zed.conf", "/etc/spencetron/bots/zed.env",
                    "/etc/spencetron/setup-token", "/var/lib/spencetron/grid.db"):
            with self.subTest(rel):
                shutil.rmtree(str(self.root))
                self.root.mkdir()
                self.build_legacy(homes=False)
                self.write(rel, "data\n")
                self.tool("check", expect=4)

    def test_empty_new_directories_are_not_an_installation(self):
        # what a failed first attempt or a lock file leaves: nothing to lose, so migrate
        self.build_legacy(homes=False)
        self.path("/etc/spencetron/bots").mkdir(parents=True)
        self.write("/etc/spencetron/.gridctl.lock", "")
        self.path("/var/lib/spencetron/brain/shared").mkdir(parents=True)
        self.path("/opt/spencetron/vm").mkdir(parents=True)
        self.assertEqual(self.tool("check")["action"], "migrate")
        self.migrate()
        self.assertTrue(self.path("/var/lib/spencetron/grid.db").is_file())
        self.assertTrue(self.path("/var/lib/spencetron/brain/shared/company.md").is_file())
        self.assertTrue(self.path("/etc/spencetron/bots/ada.conf").is_file())

    def test_neongrid_installed_again_after_a_finished_migration_is_refused(self):
        self.build_legacy(homes=False)
        self.migrate()
        self.account_renamed()
        self.tool("finish")
        self.write("/etc/neongrid/neongrid.env", OLD_ENV)
        self.write("/var/lib/neongrid/grid.db", "a second old grid\n")
        self.tool("check", expect=4)
        self.assertEqual(self.path("/var/lib/neongrid/grid.db").read_text(), "a second old grid\n")


class TestConfigRewrite(LegacyCase):
    def test_env_keys_are_renamed_and_values_kept(self):
        self.build_legacy(homes=False)
        self.migrate()
        text = self.path("/etc/spencetron/spencetron.env").read_text()
        self.assertEqual(text, OLD_ENV
                         .replace("NEONGRID_", "SPENCETRON_")
                         .replace("# NeonGrid control server settings (read by neongrid.service",
                                  "# Spencetron control server settings (read by spencetron.service")
                         .replace("/opt/neongrid/", "/opt/spencetron/")
                         .replace("systemctl restart neongrid", "systemctl restart spencetron")
                         .replace("SPENCETRON_DATA=/var/lib/neongrid", "SPENCETRON_DATA=/var/lib/spencetron"))
        # a value that happens to contain the old name is the user's, not ours
        self.assertIn("SPENCETRON_ALLOWED_HOSTS=grid.neongrid.example\n", text)
        self.assertNotRegex(text, r"(?m)^\s*#?\s*NEONGRID_")
        self.assertFalse(self.path("/etc/spencetron/neongrid.env").exists())
        self.assertEqual(self.path("/etc/spencetron/spencetron.env").stat().st_mode & 0o777, 0o644)

    def test_rewrite_rules(self):
        tool = load_tool(self.root)
        rewrite = tool.rewrite_config_text
        self.assertEqual(rewrite("NEONGRID_PORT=7717\n"), "SPENCETRON_PORT=7717\n")
        self.assertEqual(rewrite("#NEONGRID_ALLOWED_HOSTS=\n# NEONGRID_ALLOW_FROM=\n"),
                         "#SPENCETRON_ALLOWED_HOSTS=\n# SPENCETRON_ALLOW_FROM=\n")
        # only the default data directory follows the rename; a custom one stays where it is
        self.assertEqual(rewrite('NEONGRID_DATA="/var/lib/neongrid/"\n'), "SPENCETRON_DATA=/var/lib/spencetron\n")
        self.assertEqual(rewrite("NEONGRID_DATA=/srv/neongrid-data\n"), "SPENCETRON_DATA=/srv/neongrid-data\n")
        # values, other variables and unknown lines are left alone
        keep = "OTHER=neongrid\nSPENCETRON_BIND=127.0.0.1\nNEONGRIDX=1\nfoo NEONGRID_PORT=1\n"
        self.assertEqual(rewrite(keep), keep)
        self.assertEqual(rewrite("NEONGRID_SESSION_KEY=required\n# cannot send the X-NeonGrid-Key header.\n"),
                         "SPENCETRON_SESSION_KEY=required\n# cannot send the X-Spencetron-Key header.\n")
        # both spellings set (hand-edited): the new one stays in force, the old line is switched off
        both = rewrite("SPENCETRON_PORT=8000\nNEONGRID_PORT=7717\n")
        self.assertEqual(both.splitlines()[0], "SPENCETRON_PORT=8000")
        self.assertTrue(both.splitlines()[1].startswith("# (not used"))
        self.assertEqual(len(re.findall(r"(?m)^SPENCETRON_PORT=", both)), 1)
        # idempotent
        for sample in (OLD_ENV, both, keep):
            once = rewrite(sample)
            self.assertEqual(rewrite(once), once)

    def test_path_values_follow_the_directories_that_were_renamed(self):
        rewrite = load_tool(self.root).rewrite_config_text
        for before, after in (
                ("NEONGRID_WEB=/opt/neongrid/web\n", "SPENCETRON_WEB=/opt/spencetron/web\n"),
                ("NEONGRID_ROOT=/opt/neongrid\n", "SPENCETRON_ROOT=/opt/spencetron\n"),
                ("NEONGRID_GRIDCTL=/opt/neongrid/vm/gridctl\n", "SPENCETRON_GRIDCTL=/opt/spencetron/vm/gridctl\n"),
                ('NEONGRID_SESSION_KEY="/etc/neongrid/session.key"\n', 'SPENCETRON_SESSION_KEY="/etc/spencetron/session.key"\n'),
                ("NEONGRID_LOG='/var/lib/neongrid/server.log'\n", "SPENCETRON_LOG='/var/lib/spencetron/server.log'\n"),
                ("NEONGRID_BOT_TMP=/var/lib/neongrid-tmp/x\n", "SPENCETRON_BOT_TMP=/var/lib/spencetron-tmp/x\n"),
                ("NEONGRID_RUN=/run/neongrid\n", "SPENCETRON_RUN=/run/spencetron\n"),
                # already under the new key (a hand-edited file, a second run)
                ("SPENCETRON_WEB=/opt/neongrid/web\n", "SPENCETRON_WEB=/opt/spencetron/web\n"),
                # not a path in one of those directories: the user's value, left alone
                ("NEONGRID_WEB=/opt/neongrid-custom/web\n", "SPENCETRON_WEB=/opt/neongrid-custom/web\n"),
                ("NEONGRID_PATHS=/srv/a:/opt/neongrid/web\n", "SPENCETRON_PATHS=/srv/a:/opt/neongrid/web\n"),
                ("NEONGRID_URL=http://host/opt/neongrid\n", "SPENCETRON_URL=http://host/opt/neongrid\n"),
                ("# NEONGRID_WEB=/opt/neongrid/web\n", "# SPENCETRON_WEB=/opt/neongrid/web\n"),
                ("OTHER=/opt/neongrid/web\n", "OTHER=/opt/neongrid/web\n")):
            self.assertEqual(rewrite(before), after)
            self.assertEqual(rewrite(after), after)

    @unittest.skipUnless(BASH, "bash not available")
    def test_values_that_still_point_into_an_old_directory_are_reported(self):
        self.build_legacy(homes=False)
        env = self.path("/etc/neongrid/neongrid.env")
        env.write_text(OLD_ENV + "NEONGRID_WEB=/opt/neongrid/web\nNEONGRID_GRIDCTL=/opt/neongrid/vm/gridctl\n"
                                 "NEONGRID_PATHS=/srv/a:/opt/neongrid/web\n")
        with self.path("/etc/neongrid/bots/bob.conf").open("a") as handle:
            handle.write("WRAPPER=/etc/neongrid/wrap.sh\n")
        result = self.migrate()
        text = self.path("/etc/spencetron/spencetron.env").read_text()
        self.assertIn("SPENCETRON_WEB=/opt/spencetron/web\n", text)
        self.assertIn("SPENCETRON_GRIDCTL=/opt/spencetron/vm/gridctl\n", text)
        self.assertIn("SPENCETRON_PATHS=/srv/a:/opt/neongrid/web\n", text)          # not ours to decide
        self.assertTrue(any("pointed into a NeonGrid directory" in step and "GRIDCTL, WEB" in step
                            for step in result["steps"]), result["steps"])
        warnings = result["warnings"]
        self.assertEqual(len(warnings), 2, warnings)
        self.assertIn("/etc/spencetron/spencetron.env: SPENCETRON_PATHS (mentions /opt/neongrid)", warnings[0])
        self.assertIn("the value was not changed", warnings[0])
        self.assertIn("/etc/spencetron/bots/bob.conf: WRAPPER (mentions /etc/neongrid)", warnings[1])
        self.assertIn("WRAPPER=/etc/neongrid/wrap.sh\n", self.path("/etc/spencetron/bots/bob.conf").read_text())

    def test_custom_data_directory_stays_and_changes_owner(self):
        self.build_legacy(homes=False)
        env = self.path("/etc/neongrid/neongrid.env")
        env.write_text(OLD_ENV.replace("NEONGRID_DATA=/var/lib/neongrid", "NEONGRID_DATA=/srv/grid"))
        self.write("/srv/grid/grid.db", "custom\n")
        result = self.migrate()
        self.assertIn("SPENCETRON_DATA=/srv/grid\n", self.path("/etc/spencetron/spencetron.env").read_text())
        self.assertEqual(self.path("/srv/grid/grid.db").read_text(), "custom\n")
        self.assertIn("chown -R -h spencetron:spencetron /srv/grid", result["commands"])
        self.assertTrue(any("/srv/grid" in w for w in result["warnings"]))

    def test_per_bot_conf_rewrite(self):
        self.build_legacy(homes=False)
        standard = self.path("/etc/neongrid/bots/ada.conf").read_bytes()
        self.assertEqual(standard, b"DISPLAY_NUM=10\nCDP_PORT=9310\nGEOMETRY=1440x900\nINTERNET=on\n")
        # a conf somebody annotated by hand
        self.path("/etc/neongrid/bots/bob.conf").write_text(
            "# NeonGrid bot bob, see /etc/neongrid/bots\nDISPLAY_NUM=11\nCDP_PORT=9311\nGEOMETRY=1280x800\n"
            "INTERNET=off\nNEONGRID_NOTE=keep\n")
        secrets = self.path("/etc/neongrid/bots/ada.env").read_bytes()
        result = self.migrate()
        # what gridctl wrote has no product name in it: byte-identical, variable names unchanged
        self.assertEqual(self.path("/etc/spencetron/bots/ada.conf").read_bytes(), standard)
        self.assertEqual(self.path("/etc/spencetron/bots/bob.conf").read_text(),
                         "# Spencetron bot bob, see /etc/spencetron/bots\nDISPLAY_NUM=11\nCDP_PORT=9311\n"
                         "GEOMETRY=1280x800\nINTERNET=off\nSPENCETRON_NOTE=keep\n")
        self.assertIn("per-bot settings rewritten: bob", result["steps"])
        # ... and the new gridctl still reads every value
        status = self.gridctl(GRIDCTL, "bot-status", "bob")
        self.assertEqual((status["display"], status["internet"]), (11, "off"))
        self.assertEqual(self.conf_geometry("bob"), "1280x800")
        # resource secrets: content of the user, moved byte for byte
        self.assertEqual(self.path("/etc/spencetron/bots/ada.env").read_bytes(), secrets)
        self.assertIn(b"neongrid-secret-value", secrets)

    def conf_geometry(self, slug):
        text = self.path("/etc/spencetron/bots/%s.conf" % slug).read_text()
        return re.search(r"(?m)^GEOMETRY=(.*)$", text).group(1)


class TestAccounts(LegacyCase):
    def test_both_accounts_exist_the_old_one_is_removed_after_the_chown(self):
        self.build_legacy(homes=False)
        with self.path("/etc/passwd").open("a") as handle:
            handle.write("spencetron:x:990:990:Spencetron control server:/var/lib/spencetron:/usr/sbin/nologin\n")
        with self.path("/etc/group").open("a") as handle:
            handle.write("spencetron:x:990:\n")
        commands = self.migrate()["commands"]
        self.assertFalse([c for c in commands if c.startswith(("usermod --login", "groupmod", "useradd"))], commands)
        chown = commands.index("chown -R -h spencetron:spencetron /var/lib/spencetron")
        self.assertLess(chown, commands.index("userdel neongrid"))
        self.assertLess(commands.index("userdel neongrid"), commands.index("groupdel neongrid"))

    def test_account_already_gone_is_created(self):
        self.build_legacy(homes=False)
        self.write("/etc/passwd", "root:x:0:0:root:/root:/bin/bash\n")
        self.write("/etc/group", "root:x:0:\nngbots:x:995:bot-ada,bot-bob\n")
        commands = self.migrate()["commands"]
        self.assertIn("groupadd --system spencetron", commands)
        self.assertTrue([c for c in commands if c.startswith("useradd --system --gid spencetron --home-dir /var/lib/spencetron")])
        self.assertLess(commands.index("groupadd --system spencetron"),
                        commands.index("chown -R -h spencetron:spencetron /var/lib/spencetron"))
        self.assertFalse([c for c in commands if c.startswith(("userdel", "groupdel"))], commands)

    def test_setup_token_goes_to_the_new_group(self):
        self.build_legacy(homes=False)
        self.write("/etc/neongrid/setup-token", "s3cret\n")
        commands = self.migrate()["commands"]
        self.assertEqual(self.path("/etc/spencetron/setup-token").read_text(), "s3cret\n")
        self.assertIn("chown root:spencetron /etc/spencetron/setup-token", commands)


@unittest.skipUnless(BASH, "bash not available")
class TestBotHomes(LegacyCase):
    def run_home(self, home: Path, expect=0):
        proc = subprocess.run([BASH, "-s"], input=HOME_MIGRATE.read_text(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              env={"HOME": str(home), "PATH": "/usr/bin:/bin", "SPENCETRON_ALLOW_ROOT": "1"})
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def new_defaults(self, home: Path):
        proc = subprocess.run([BASH, str(VM / "session/bot-defaults.sh")], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              env={"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                   "SPENCETRON_ALLOW_ROOT": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_old_home_is_what_neongrid_wrote(self):
        home = self.old_home("ada")
        self.assertTrue((home / "Desktop/neongrid-browser.desktop").is_file())
        self.assertIn("/opt/neongrid/vm/session/browser.sh", (home / "Desktop/neongrid-browser.desktop").read_text())
        self.assertIn("neongrid-browser.desktop", (home / ".config/mimeapps.list").read_text())
        self.assertTrue((home / ".config/neongrid-defaults-version").is_file())

    def test_state_directory_moves_and_old_paths_keep_working(self):
        home = self.old_home("ada")
        proc = self.run_home(home)
        self.assertIn("moved ~/.neongrid to ~/.spencetron", proc.stdout)
        self.assertEqual((home / ".spencetron/chrome-profile/Default/Cookies").read_text(), "session cookies of ada\n")
        self.assertEqual((home / ".spencetron/inbox/report.pdf").read_text(), "uploaded by the user\n")
        self.assertEqual((home / ".spencetron/terminal.log").read_text(), "$ ls\n")
        self.assertFalse(os.path.lexists(str(home / ".spencetron/chrome-profile/SingletonLock")))   # stale lock
        # a path from an old transcript or brain file still resolves
        self.assertEqual(os.readlink(str(home / ".neongrid")), ".spencetron")
        self.assertEqual((home / ".neongrid/inbox/report.pdf").read_text(), "uploaded by the user\n")
        self.assertEqual((home / "notes.txt").read_text(), "my own file about neongrid\n")

    def test_old_launchers_go_and_new_defaults_replace_every_reference(self):
        home = self.old_home("ada")
        (home / "Desktop/neongrid-my-own.desktop").write_text("[Desktop Entry]\nName=mine\n")   # not one of ours
        self.run_home(home)
        for rel in (".config/neongrid-defaults-version", ".config/autostart/neongrid-init.desktop",
                    ".config/autostart/neongrid-terminal.desktop", "Desktop/neongrid-browser.desktop",
                    "Desktop/neongrid-terminal.desktop", "Desktop/neongrid-bot-terminal.desktop",
                    ".local/share/applications/neongrid-browser.desktop"):
            self.assertFalse((home / rel).exists(), rel)
        self.assertTrue((home / "Desktop/neongrid-my-own.desktop").is_file())
        (home / "Desktop/neongrid-my-own.desktop").unlink()
        self.new_defaults(home)                       # what desktop-session.sh does right afterwards
        for rel in ("Desktop/spencetron-browser.desktop", ".config/autostart/spencetron-init.desktop",
                    ".config/autostart/spencetron-terminal.desktop", ".local/share/applications/spencetron-browser.desktop"):
            self.assertTrue((home / rel).is_file(), rel)
        self.assertIn("spencetron-browser.desktop", (home / ".config/mimeapps.list").read_text())
        leftovers = []
        for rel, value in snapshot(home).items():
            if rel in (".neongrid", "notes.txt"):
                continue
            if "neongrid" in rel.lower() or (isinstance(value, bytes) and b"neongrid" in value.lower()):
                leftovers.append(rel)
        self.assertEqual(leftovers, [])

    def test_idempotent(self):
        home = self.old_home("ada")
        self.run_home(home)
        self.new_defaults(home)
        once = snapshot(home)
        proc = self.run_home(home)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(snapshot(home), once)

    def test_missing_compatibility_link_is_created_by_a_later_run(self):
        home = self.old_home("ada")
        self.run_home(home)
        self.assertTrue((home / ".spencetron/.legacy-link").is_file())      # "this directory was ~/.neongrid"
        # interrupted between the move and the link, or the link got lost
        (home / ".neongrid").unlink()
        proc = self.run_home(home)
        self.assertIn("created the missing link ~/.neongrid -> ~/.spencetron", proc.stdout)
        self.assertEqual(os.readlink(str(home / ".neongrid")), ".spencetron")
        self.assertEqual((home / ".neongrid/inbox/report.pdf").read_text(), "uploaded by the user\n")
        self.assertEqual(self.run_home(home).stdout, "")
        # a home that never was a NeonGrid home gets no such link
        fresh = self.path("/home/bot-fresh")
        (fresh / ".spencetron/inbox").mkdir(parents=True)
        self.run_home(fresh)
        self.assertFalse(os.path.lexists(str(fresh / ".neongrid")))
        # something else took the name meanwhile: left alone
        (home / ".neongrid").unlink()
        (home / ".neongrid").write_text("a file\n")
        self.run_home(home)
        self.assertEqual((home / ".neongrid").read_text(), "a file\n")

    @unittest.skipIf(os.geteuid() == 0, "root can always create the link")
    def test_link_that_cannot_be_created_is_reported(self):
        home = self.path("/home/bot-ro")
        (home / ".spencetron").mkdir(parents=True)
        (home / ".spencetron/.legacy-link").write_text("")
        home.chmod(0o555)
        try:
            proc = self.run_home(home, expect=1)
        finally:
            home.chmod(0o755)
        self.assertIn("could not create the link", proc.stderr)
        self.assertNotIn("moved", proc.stdout)

    def test_empty_skeleton_of_the_new_directory_is_not_in_the_way(self):
        # the session scripts create ~/.spencetron/{inbox,chrome-profile,terminal.log} on their own
        home = self.old_home("ada")
        (home / ".spencetron/inbox").mkdir(parents=True)
        (home / ".spencetron/chrome-profile").mkdir()
        (home / ".spencetron/terminal.log").write_text("")
        self.run_home(home)
        self.assertEqual((home / ".spencetron/chrome-profile/Default/Cookies").read_text(), "session cookies of ada\n")
        self.assertTrue((home / ".neongrid").is_symlink())

    def test_two_directories_with_data_are_never_merged(self):
        home = self.old_home("ada")
        (home / ".spencetron/chrome-profile/Default").mkdir(parents=True)
        (home / ".spencetron/chrome-profile/Default/Cookies").write_text("a newer profile\n")
        before = snapshot(home, skip=(".config", "Desktop", ".local"))
        proc = self.run_home(home, expect=3)
        self.assertIn("both", proc.stderr)
        self.assertEqual(snapshot(home, skip=(".config", "Desktop", ".local")), before)
        self.assertEqual((home / ".neongrid/chrome-profile/Default/Cookies").read_text(), "session cookies of ada\n")

    def test_home_without_anything_old_is_untouched(self):
        home = self.path("/home/bot-new")
        home.mkdir(parents=True)
        self.new_defaults(home)
        before = snapshot(home)
        self.assertEqual(self.run_home(home).stdout, "")
        self.assertEqual(snapshot(home), before)
        self.assertFalse(os.path.lexists(str(home / ".neongrid")))

    def test_refuses_root(self):
        text = HOME_MIGRATE.read_text()
        self.assertIn('if [ "$(id -u)" = "0" ] && [ "${SPENCETRON_ALLOW_ROOT:-}" != "1" ]; then', text)
        # the migration tool hands it to the bot account, with nothing of root's environment
        tool = TOOL.read_text()
        self.assertIn('["runuser", "-u", user, "--", "env", "-i", "HOME=" + home', tool)

    def test_migration_reports_a_home_it_could_not_migrate(self):
        self.build_legacy()
        home = self.path("/home/bot-bob")
        (home / ".spencetron/chrome-profile").mkdir(parents=True)
        (home / ".spencetron/chrome-profile/Cookies").write_text("x")
        result = self.migrate()
        self.assertTrue(any("home of bot-bob" in w and "both" in w for w in result["warnings"]), result.get("warnings"))
        self.assertTrue((home / ".neongrid/chrome-profile/Default/Cookies").is_file())
        self.assertTrue(self.path("/home/bot-ada/.spencetron/chrome-profile/Default/Cookies").is_file())

    def test_desktop_session_migrates_the_home_before_it_creates_the_state_dir(self):
        text = (VM / "session/desktop-session.sh").read_text()
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        call = code.index("/opt/spencetron/vm/session/home-migrate.sh")
        self.assertLess(code.index('Xtigervnc ":${DISPLAY_NUM}"'), call)      # X still starts first
        self.assertLess(call, code.index('mkdir -p "${HOME}/.spencetron/inbox"'))
        self.assertLess(call, code.index("/opt/spencetron/vm/session/bot-defaults.sh"))
        self.assertTrue(HOME_MIGRATE.stat().st_mode & 0o100)


class TestUninstall(LegacyCase):
    def setUp(self):
        super().setUp()
        self.provision = (VM / "provision.sh").read_text()
        start = self.provision.index("do_uninstall() {")
        self.uninstall = self.provision[start:self.provision.index("\n}\n", start)]

    @unittest.skipUnless(BASH, "bash not available")
    def test_after_a_migration_the_uninstaller_covers_everything_that_is_left(self):
        self.build_legacy()
        self.migrate()
        self.account_renamed()
        self.tool("finish")
        purge = self.tool("purge")
        self.assertFalse(self.path("/var/lib/spencetron-migration").exists())      # record and config copy
        self.assertEqual(self.tool("status")["state"], "none")
        self.assertFalse([c for c in purge["commands"] if c.startswith(("userdel", "groupdel"))], purge["commands"])
        # what is on the machine now is exactly what do_uninstall removes by its new name
        removed_by_uninstaller = (
            ("etc/spencetron", '"$ETC_DIR"'), ("var/lib/spencetron", '"$DATA_DIR"'),
            ("var/lib/spencetron-tmp", "/var/lib/spencetron-tmp"),
            ("etc/sudoers.d/spencetron-bot-ada", "/etc/sudoers.d/spencetron-bot-*"),
            ("etc/opt/chrome/policies/managed/spencetron.json", "/etc/opt/chrome/policies/managed/spencetron.json"),
            ("etc/chromium/policies/managed/spencetron.json", "/etc/chromium/policies/managed/spencetron.json"),
            ("etc/dbus-1/system.d/spencetron-offline.conf", "/etc/dbus-1/system.d/spencetron-offline.conf"),
        )
        self.gridctl(GRIDCTL, "firewall-sync")      # provisioning has run: D-Bus policy, cron.deny...
        left_alone = ("etc/passwd", "etc/group", "etc/cron.deny", "etc/at.deny",
                      "etc/apt/preferences.d/spencetron-xtradeb",       # apt source of the browser: documented
                      "etc/.spencetron-dedicated",                      # the Windows installer's marker
                      "etc/apparmor.d/local/spencetron-chromium",       # operator's own additions
                      "home")                                          # userdel --remove
        for rel in snapshot(self.root):
            if any(rel == p or rel.startswith(p + "/") for p in left_alone):
                continue
            owners = [text for prefix, text in removed_by_uninstaller if rel == prefix or rel.startswith(prefix + "/")]
            if owners:
                self.assertIn(owners[0], self.uninstall, rel)
            else:
                # only empty directories may remain
                self.assertTrue(self.path(rel).is_dir() and not any(p.is_file() or p.is_symlink()
                                for p in self.path(rel).rglob("*") if not any(
                                    str(p.relative_to(self.root)).startswith(q) for q, _ in removed_by_uninstaller)
                                and not any(str(p.relative_to(self.root)).startswith(q) for q in left_alone)), rel)
        # bots: their accounts and homes go by group membership, which the migration did not change
        self.assertIn("grep -qx ngbots", self.uninstall)
        self.assertIn('userdel --remove "$slug"', self.uninstall)
        self.assertIn("userdel spencetron", self.uninstall)

    def test_uninstall_also_removes_a_neongrid_that_was_never_migrated(self):
        self.build_legacy(homes=False)
        purge = self.tool("purge")
        commands = purge["commands"]
        self.assertIn("systemctl stop neongrid.service", commands)
        self.assertIn("systemctl stop neongrid-desktop@ada.service", commands)
        self.assertIn("nft delete table inet neongrid", commands)
        self.assertIn("apparmor_parser -R /etc/apparmor.d/neongrid-chromium", commands)
        self.assertLess(commands.index("systemctl stop neongrid.service"), commands.index("userdel neongrid"))
        self.assertIn("groupdel neongrid", commands)
        left = [rel for rel in snapshot(self.root) if "neongrid" in rel.lower()]
        self.assertEqual(sorted(left), ["etc/.neongrid-dedicated", "etc/apt/preferences.d/neongrid-xtradeb"])
        self.assertEqual(self.tool("purge")["removed"], [])           # and again: nothing left to do

    def test_uninstall_after_an_interrupted_migration(self):
        self.build_legacy(homes=False)
        self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": "sudoers"})
        self.tool("purge")
        left = [rel for rel in snapshot(self.root) if "neongrid" in rel.lower() or "spencetron-migration" in rel]
        self.assertEqual(sorted(left), ["etc/.neongrid-dedicated", "etc/apt/preferences.d/neongrid-xtradeb"])

    def test_provision_uninstall_calls_the_purge_before_accounts_are_deleted(self):
        text = self.uninstall
        purge = text.index('python3 "$LEGACY_TOOL" purge')
        self.assertLess(text.index("systemctl stop spencetron.service"), purge)
        self.assertLess(purge, text.index('userdel --remove "$slug"'))      # old desktops are stopped first
        self.assertIn('if legacy_traces || [ -d "$LEGACY_STATE_DIR" ]; then', text)
        self.assertIn("|| warn", text[purge:purge + 200])                    # never aborts the uninstall
        self.assertNotIn("legacy_migration ", text)                          # (that one would `die`)
        # the masks of the bots' user managers: read before the purge removes /etc/neongrid with
        # the record of them, lifted afterwards
        read = text.index('masked_uids="$(masked_user_manager_uids)"')
        self.assertLess(read, purge)
        self.assertLess(purge, text.index("unmask_user_managers $masked_uids"))
        self.assertLess(text.index("unmask_user_managers $masked_uids"), text.index('rm -rf "$ETC_DIR"'))
        self.assertNotIn('"$ETC_DIR/masked-user-managers"', text)

    def test_two_installations_are_only_removed_when_that_was_asked_for(self):
        # the guard runs before anything of the uninstaller, with the error trap still armed
        dispatch = self.provision[self.provision.index('if [ "$OPT_UNINSTALL" -eq 1 ]; then'):]
        dispatch = dispatch[:dispatch.index("\nfi\n")]
        self.assertLess(dispatch.index("uninstall_guard"), dispatch.index("trap - ERR"))
        self.assertLess(dispatch.index("uninstall_guard"), dispatch.index("do_uninstall"))
        self.assertIn("--uninstall-both) OPT_UNINSTALL=1; OPT_UNINSTALL_BOTH=1; shift ;;", self.provision)
        self.assertNotIn("uninstall_guard", self.uninstall)
        # the tool's side of it
        self.build_legacy(homes=False)
        self.assertEqual(self.tool("uninstall-check")["action"], "uninstall")        # NeonGrid alone: as before
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\n")
        self.write("/var/lib/spencetron/grid.db", "the other grid\n")
        before = snapshot(self.root)
        refused = self.tool("uninstall-check", expect=4)
        for needle in ("both a NeonGrid installation (/etc/neongrid/neongrid.env", "/etc/spencetron/spencetron.env",
                       "would delete BOTH", "Nothing was changed", "--uninstall-both",
                       "sudo mv /etc/spencetron /etc/spencetron.aside"):
            self.assertIn(needle, refused["error"])
        self.assertEqual(refused["commands"], [])
        self.assertEqual(snapshot(self.root), before)

    @unittest.skipUnless(BASH, "bash not available")
    def test_a_half_migrated_installation_is_one_installation_for_the_uninstaller(self):
        self.build_legacy(homes=False)
        self.migrate(expect=1, env_extra={"LEGACY_FAIL_AFTER": "account"})
        os.rename(str(self.path("/etc/neongrid/bots/ada.conf")), str(self.path("/etc/neongrid/ada.conf.tmp")))
        self.path("/etc/spencetron/bots").mkdir(parents=True)
        os.rename(str(self.path("/etc/neongrid/ada.conf.tmp")), str(self.path("/etc/spencetron/bots/ada.conf")))
        self.assertEqual(self.tool("uninstall-check")["action"], "uninstall")


@unittest.skipUnless(BASH, "bash not available")
class TestProvisionGlue(LegacyCase):
    def setUp(self):
        super().setUp()
        self.text = (VM / "provision.sh").read_text()
        match = re.search(r"# >>> legacy_migration\n(.*?)# <<< legacy_migration\n", self.text, re.S)
        self.assertIsNotNone(match, "legacy_migration markers missing in provision.sh")
        self.block = match.group(1)

    def run_block(self, *calls, python_ok=True, expect=0):
        marker = self.work / "python-was-called"
        prelude = [
            "set -Eeuo pipefail",
            'die() { printf "DIE: %s\\n" "$*" >&2; exit 1; }',
            'warn() { printf "WARN: %s\\n" "$*" >&2; }',
            'log() { printf "LOG: %s\\n" "$*" >&2; }',
            self.block,
            'LEGACY_TOOL="%s"' % TOOL,
            ('python3() { : > "%s"; "%s" "$@"; }' % (marker, sys.executable)) if python_ok
            else 'command() { if [ "$2" = python3 ]; then return 1; fi; builtin command "$@"; }',
        ]
        script = "\n".join(prelude + list(calls)) + "\necho REACHED-THE-END\n"
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "DRY_RUN": "1", "LEGACY_ROOT": str(self.root), "LC_ALL": "C"}
        proc = subprocess.run([BASH, "-c", script, "provision.sh"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, env=env, timeout=120)
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        proc.python_called = marker.exists()
        if marker.exists():
            marker.unlink()
        return proc

    def test_fresh_machine_never_reaches_the_tool(self):
        # python3 may not even be installed yet on a fresh machine
        proc = self.run_block("legacy_migration check", 'legacy_migration run --src "%s"' % REPO,
                              "legacy_migration finish", "legacy_traces && exit 9 || true", python_ok=False)
        self.assertIn("REACHED-THE-END", proc.stdout)
        self.assertEqual(snapshot(self.root), {})

    def test_whole_flow_through_the_glue(self):
        self.build_legacy()
        proc = self.run_block("legacy_traces", "legacy_migration check", 'legacy_migration run --src "%s"' % REPO,
                              "legacy_traces   # the unfinished migration still counts", "legacy_migration finish",
                              "legacy_traces && exit 9 || true")
        self.assertTrue(proc.python_called)
        self.assertEqual(proc.stdout, "REACHED-THE-END\n")          # the JSON is not shown to the operator
        self.assertIn("migrate: stopping the NeonGrid services", proc.stderr)
        self.assertIn("migration from NeonGrid is complete", proc.stderr)
        self.assertTrue(self.path("/etc/spencetron/spencetron.env").is_file())
        self.assertTrue(self.path("/var/lib/spencetron-migration/complete").is_file())

    def test_refusal_ends_provisioning_with_a_clear_message(self):
        self.build_legacy(homes=False)
        self.write("/var/lib/spencetron/grid.db", "another grid\n")
        before = snapshot(self.root)
        proc = self.run_block("legacy_migration check", expect=1)
        self.assertNotIn("REACHED-THE-END", proc.stdout)
        self.assertIn("REFUSED", proc.stderr)
        self.assertIn("both a NeonGrid installation", proc.stderr)
        self.assertIn("DIE: installation stopped: see the message above. Nothing on this machine was changed.",
                      proc.stderr)
        self.assertEqual(snapshot(self.root), before)

    def test_refusal_of_something_run_would_have_hit_half_way_comes_from_check(self):
        # /var/lib/neongrid on its own volume: before the fix, `check` passed and `run` refused
        # after the services were stopped and the old units, firewall table and /opt were gone
        self.build_legacy(homes=False)
        before = snapshot(self.root)
        proc = self.run_block("export LEGACY_MOUNTS=/var/lib/neongrid", "legacy_migration check",
                              'legacy_migration run --src "%s"' % REPO, expect=1)
        self.assertIn("/var/lib/neongrid is a mount point", proc.stderr)
        self.assertIn("Nothing on this machine was changed.", proc.stderr)
        self.assertNotIn("stopping the NeonGrid services", proc.stderr)
        self.assertEqual(snapshot(self.root), before)

    def test_refusal_after_the_migration_began_does_not_say_nothing_was_changed(self):
        self.build_legacy(homes=False)
        self.run_block("export LEGACY_FAIL_AFTER=account", 'legacy_migration run --src "%s"' % REPO, expect=1)
        self.write("/var/lib/spencetron/brain/shared/company.md", "# another company\n")
        for call in ("legacy_migration check", 'legacy_migration run --src "%s"' % REPO):
            proc = self.run_block(call, expect=1)
            self.assertIn("both exist and differ", proc.stderr)
            self.assertIn("DIE: installation stopped: see the message above. The migration from NeonGrid has begun "
                          "and is not finished", proc.stderr)
            self.assertIn("Nothing was deleted", proc.stderr)
            self.assertNotIn("Nothing on this machine was changed", proc.stderr)
        # exit 4 of `run` never claims an untouched machine, whatever the marker says
        self.assertRegex(self.block, r'if \[ "\$1" = check \] && ! legacy_started; then\n\s+die "installation stopped: '
                                     r'see the message above\. Nothing on this machine was changed\."')

    def test_uninstall_guard(self):
        self.build_legacy(homes=False)
        self.assertIn("REACHED-THE-END", self.run_block("uninstall_guard").stdout)          # NeonGrid alone
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\n")
        self.write("/etc/spencetron/bots/zed.conf", "DISPLAY_NUM=10\n")
        before = snapshot(self.root)
        proc = self.run_block("uninstall_guard", expect=1)
        self.assertNotIn("REACHED-THE-END", proc.stdout)
        for needle in ("REFUSED", "would delete BOTH", "--uninstall-both",
                       "DIE: uninstall stopped: see the message above. Nothing on this machine was changed."):
            self.assertIn(needle, proc.stderr)
        self.assertEqual(snapshot(self.root), before)
        self.assertIn("REACHED-THE-END", self.run_block("OPT_UNINSTALL_BOTH=1", "uninstall_guard").stdout)
        self.assertEqual(snapshot(self.root), before)
        # Spencetron alone: python is not even needed
        shutil.rmtree(str(self.root))
        self.root.mkdir()
        self.write("/etc/spencetron/spencetron.env", "SPENCETRON_PORT=7717\n")
        proc = self.run_block("uninstall_guard", python_ok=False)
        self.assertIn("REACHED-THE-END", proc.stdout)

    def test_uninstall_lifts_the_user_manager_masks_of_a_neongrid_that_was_never_migrated(self):
        self.build_legacy(homes=False)                         # /etc/neongrid/masked-user-managers: 20010, 20011
        self.write("/etc/spencetron/masked-user-managers", "20011\n20013\nnot-a-uid\n20014")    # (no final newline)
        units = self.path("/etc/systemd/system")
        for uid in ("20010", "20011", "20012", "20013"):
            (units / ("user@%s.service" % uid)).symlink_to("/dev/null")
        (units / "user@20014.service").write_text("[Unit]\n# somebody's own unit file, not a mask\n")
        proc = self.run_block('uids="$(masked_user_manager_uids)"', 'echo "UIDS:" $uids',
                              'python3 "$LEGACY_TOOL" purge >/dev/null', "unmask_user_managers $uids",
                              "unmask_user_managers", "unmask_user_managers '' x 20012x")
        self.assertIn("UIDS: 20010 20011 20013 20014\n", proc.stdout)
        self.assertFalse(self.path("/etc/neongrid").exists())               # the record went with the purge
        left = sorted(p.name for p in units.glob("user@*.service"))
        self.assertEqual(left, ["user@20012.service", "user@20014.service"])    # not recorded / not a mask
        # nothing recorded anywhere: nothing to do
        shutil.rmtree(str(self.root))
        self.root.mkdir()
        self.assertEqual(self.run_block('echo "UIDS:[$(masked_user_manager_uids)]"').stdout,
                         "UIDS:[]\nREACHED-THE-END\n")

    def test_failed_step_ends_provisioning_and_says_how_to_continue(self):
        self.build_legacy(homes=False)
        proc = self.run_block("export LEGACY_FAIL_AFTER=units", 'legacy_migration run --src "%s"' % REPO, expect=1)
        self.assertIn("DIE: the migration from NeonGrid did not finish ('run' step, exit 1", proc.stderr)
        self.assertIn("run this script again", proc.stderr)
        self.assertNotIn("REACHED-THE-END", proc.stdout)

    def test_missing_python_is_an_error_only_when_there_is_something_to_migrate(self):
        self.build_legacy(homes=False)
        proc = self.run_block("legacy_migration check", python_ok=False, expect=1)
        self.assertIn("python3 (needed to migrate it) is missing", proc.stderr)

    def test_order_in_provision_sh(self):
        code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        check = code.index("\nlegacy_migration check\n")
        run = code.index('legacy_migration run --src "$SRC_DIR"')
        finish = code.index("\n    legacy_migration finish\n")
        no_start = code.index("legacy_migration finish --no-start")
        # refused before anything is written (wsl.conf is the first thing provisioning touches)
        self.assertLess(code.index('[ "$(id -u)" -eq 0 ] || die'), check)
        self.assertLess(check, code.index("wsl_conf_set /etc/wsl.conf boot systemd true"))
        self.assertLess(check, code.index("apt_update || die"))
        # migrated once the packages are known to be there, and before the first thing that
        # creates a Spencetron account, directory or env file
        self.assertLess(code.index("for required in python3 Xtigervnc"), run)
        self.assertLess(code.index("if [ ! -d /run/systemd/system ]; then"), run)
        for first_write in ("getent group spencetron >/dev/null || groupadd", 'install -d -m 0755 -o root -g root "$ETC_DIR"',
                            'if [ ! -f "$ENV_FILE" ]; then', "install_chromium_apparmor\n",
                            'log "installing code to $INSTALL_DIR"', "/etc/sudoers.d/spencetron\n"):
            self.assertLess(run, code.index(first_write), first_write)
        # desktops come back when the new units, the firewall and the server are in place
        for needed in ('install -m 0644 -o root -g root "$INSTALL_DIR/vm/systemd/$unit"', "systemctl daemon-reload",
                       "systemctl restart spencetron-firewall.service", "systemctl restart spencetron.service"):
            self.assertLess(code.index(needed), finish, needed)
        self.assertLess(finish, no_start)
        self.assertLess(no_start, code.index('echo " SPENCETRON is installed"'))
        # the tool is part of what gets installed (the uninstaller needs it later)
        self.assertIn('"$INSTALL_DIR/vm/legacy-migrate"', code)
        self.assertIn("-name 'legacy-migrate'", code)

    def test_tool_is_a_root_only_script_outside_sudoers(self):
        data = TOOL.read_bytes()
        self.assertTrue(data.startswith(b"#!/usr/bin/python3\n"))
        self.assertNotIn(b"\r\n", data)
        self.assertTrue(TOOL.stat().st_mode & 0o100)
        compile(data.decode(), str(TOOL), "exec")
        # the control server reaches root through gridctl only
        self.assertEqual(re.findall(r"NOPASSWD: (\S+)", self.text), ["/opt/spencetron/vm/gridctl"])
        self.assertNotIn("legacy-migrate", GRIDCTL.read_text())
        self.assertIn("vm/legacy-migrate", (REPO / ".gitattributes").read_text())

    def test_docs_have_the_upgrade_section(self):
        for name in ("README.md", "SPEC.md"):
            text = (REPO / name).read_text()
            self.assertIn("Upgrading from NeonGrid", text, name)
            section = text[text.index("Upgrading from NeonGrid"):]
            for needle in ("sudo bash vm/provision.sh", "/var/lib/spencetron-migration", "~/.spencetron"):
                self.assertIn(needle, section, "%s: %s" % (name, needle))
        readme = (REPO / "README.md").read_text()
        section = readme[readme.index("## Upgrading from NeonGrid"):]
        section = section[:section.index("\n## ", 5)]
        for needle in ("backup", "snapshot", "refuses", "--uninstall", "legacy-migrate plan"):
            self.assertIn(needle, section, needle)


if __name__ == "__main__":
    unittest.main()
