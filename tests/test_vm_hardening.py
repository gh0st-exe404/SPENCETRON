"""Static checks of the security-review additions to the VM files: no bind rule in the bot units
(it would do nothing on Ubuntu 24.04 and make every upgrade ask for a desktop restart), the sshd
rule for bot accounts, and the Chromium upgrade on re-provision."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

VM = Path(__file__).resolve().parent.parent / "vm"


def directives(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")]


class UnitTests(unittest.TestCase):
    def test_bot_units_carry_no_bind_rule(self):
        """SocketBindDeny= needs systemd built with BPF_FRAMEWORK; Ubuntu 24.04's is not, so the
        lines were accepted and ignored. Any change to these two files makes provision.sh tell the
        user to restart every desktop (closing their browsers), for nothing. The local model port
        is guarded by the server (portguard.py) instead."""
        for name in ("spencetron-botd@.service", "spencetron-desktop@.service"):
            self.assertNotIn("SocketBindDeny", (VM / "systemd" / name).read_text(), name)

    def test_server_unit_is_not_restricted(self):
        text = (VM / "systemd" / "spencetron.service").read_text()
        self.assertNotIn("SocketBindDeny", text)


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.text = (VM / "provision.sh").read_text()

    def test_chromium_source_is_named_plainly(self):
        self.assertIn("Chromium comes from the third-party ppa:xtradeb/apps (only chromium is taken from it; "
                      "--browser none skips it)", self.text)

    def test_reprovision_upgrades_chromium_from_the_ppa_only(self):
        body = re.search(r"\nupgrade_chromium_ppa\(\) \{\n(.*?)\n\}\n", self.text, re.S)
        self.assertIsNotNone(body)
        body = body.group(1)
        self.assertRegex(body, r"timeout \d+ apt-get [^\n]*\\\n[^\n]* update ")
        self.assertIn("Dir::Etc::sourceparts=-", body)
        self.assertIn("APT::Get::List-Cleanup=0", body)
        self.assertRegex(body, r"timeout \d+ apt-get .*install .*--only-upgrade .*chromium")
        self.assertNotRegex(body, r"\b(exit|die)\b")         # never fatal
        self.assertIn("upgrade_chromium_ppa", self.text.replace(body, ""))

    def test_bot_accounts_cannot_log_in_over_ssh(self):
        self.assertIn("DenyGroups ngbots", self.text)
        self.assertIn("/etc/ssh/sshd_config.d/50-spencetron.conf", self.text)
        self.assertIn("sshd -t", self.text)


if __name__ == "__main__":
    unittest.main()


class DocsTests(unittest.TestCase):
    """What the docs tell the user matches what they see."""

    def test_local_model_troubleshooting_names_the_error_users_get(self):
        # The link stays while Ollama is closed: sshd takes the request and drops it, so the
        # model request fails with "Server disconnected", not "connection refused".
        guide = VM.parent / "mac" / "README.md"
        if not guide.is_file():
            self.skipTest("no macOS launcher in this checkout")
        mac = guide.read_text()
        row = next(line for line in mac.splitlines() if line.startswith("| A program using the local model fails"))
        self.assertIn("Server disconnected", row)
        self.assertIn("linked, Ollama is not running", row)
        self.assertIn("Server disconnected", (VM.parent / "README.md").read_text())

    def test_upgrade_notes_do_not_promise_more_than_the_upgrade_does(self):
        readme = (VM.parent / "README.md").read_text()
        notes = readme[readme.index("## Upgrade notes"):readme.index("## Upgrading from NeonGrid")]
        self.assertIn("nothing needs restarting", notes)
        # ... which holds because the bot units are unchanged (see UnitTests), so provision.sh
        # does not print its "restart the desktops" warning.
        self.assertIn("this update changes the sandbox of the bot desktops", (VM / "provision.sh").read_text())
