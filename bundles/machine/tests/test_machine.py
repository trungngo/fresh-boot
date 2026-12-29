"""tn machine show | rename (docs/tn.md §7.9).

Root-owned paths are under a temporary ROOT (the plugin's module constant, patched), the fake
sudo runs its command as the test user, and hostname / hostnamectl / scutil are stateful fakes:
nothing touches the real machine.
"""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from tn.plugins import machine  # noqa: E402 - tn/plugins/__init__.py maps TN_PLUGIN_PATH
from tn.testing import TnTestCase

# Runs the command as the test user; the fakes stay first on PATH, /bin and /usr/bin come after
# them for cat, chmod, mv, mkdir (writing only under the patched ROOT).
SUDO = r'''
import os, subprocess, sys
env = dict(os.environ, PATH=os.environ["PATH"] + ":/usr/bin:/bin")
sys.exit(subprocess.run(argv, input=stdin, text=True, env=env).returncode)
'''
HOSTNAME = r'''
f = state_dir / "hostname"
if argv:
    f.write_text(argv[0])
else:
    print(f.read_text() if f.exists() else "old-box")
'''
HOSTNAMECTL = r'''
if argv[:1] == ["set-hostname"]:
    (state_dir / "hostname").write_text(argv[1])
'''
SCUTIL = r'''
import json
f = state_dir / "scutil.json"
d = json.loads(f.read_text()) if f.exists() else {"HostName": "old-mac"}
if argv[0] == "--set":
    d[argv[1]] = argv[2]
    f.write_text(json.dumps(d))
elif argv[1] in d:
    print(d[argv[1]])
else:
    sys.exit(1)
'''


@unittest.skipIf(sys.platform == "win32", "Linux and macOS only")
class Rename(TnTestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "root"
        (self.root / "etc").mkdir(parents=True)
        (self.root / "etc/hosts").write_text("127.0.0.1\tlocalhost\n127.0.1.1\told-box\n")
        for name, script in (("sudo", SUDO), ("hostname", HOSTNAME),
                             ("hostnamectl", HOSTNAMECTL), ("scutil", SCUTIL)):
            self.fake(name, script=script)
        for p in (mock.patch.object(machine, "ROOT", self.root),
                  mock.patch.object(machine, "IS_MAC", False)):
            p.start()
            self.addCleanup(p.stop)

    def systemd(self):
        (self.root / "run/systemd/system").mkdir(parents=True)

    def name(self):
        return (self.state_dir / "hostname").read_text()

    def test_linux_systemd_json(self):
        self.systemd()
        r = self.tn("machine", "rename", "web1", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, {"old": "old-box", "new": "web1", "changed": True,
                                  "steps": ["/etc/hosts", "hostnamectl set-hostname"]})
        self.assertEqual(self.name(), "web1")
        self.assertEqual((self.root / "etc/hosts").read_text(),
                         "127.0.0.1\tlocalhost\n127.0.1.1\tweb1\n")
        self.assertIn(["set-hostname", "web1"], self.calls("hostnamectl"))

    def test_hosts_is_written_before_the_hostname(self):
        self.systemd()
        self.tn("machine", "rename", "web1", "--yes")
        order = [rec["argv"][0] for rec in self.call_records("sudo")]
        self.assertEqual(order, ["sh", "hostnamectl"])

    def test_without_systemd_writes_etc_hostname(self):
        r = self.tn("machine", "rename", "web1", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json["steps"], ["/etc/hosts", "/etc/hostname", "hostname"])
        self.assertEqual((self.root / "etc/hostname").read_text(), "web1\n")
        self.assertEqual(self.name(), "web1")
        self.assertEqual(self.calls("hostnamectl"), [])

    def test_cloud_init_gets_preserve_hostname_once(self):
        self.systemd()
        (self.root / "etc/cloud").mkdir()
        (self.root / "etc/cloud/cloud.cfg").write_text("preserve_hostname: false\n")
        r = self.tn("machine", "rename", "web1", "--yes", "--json")
        self.assertIn("/" + machine.CLOUD_DROPIN, r.json["steps"])
        self.assertIn("preserve_hostname: true",
                      (self.root / machine.CLOUD_DROPIN).read_text())
        r = self.tn("machine", "rename", "web2", "--yes", "--json")
        self.assertNotIn("/" + machine.CLOUD_DROPIN, r.json["steps"])

    def test_same_name_changes_nothing(self):
        r = self.tn("machine", "rename", "old-box", "--json")
        self.assertExit(r, 0)
        self.assertFalse(r.json["changed"])
        self.assertEqual(self.call_records("sudo"), [])

    def test_confirms_without_yes(self):
        r = self.tn("machine", "rename", "web1")
        self.assertExit(r, 2)
        self.assertIn("pass --yes to confirm", r.stderr)
        self.assertEqual(self.call_records("sudo"), [])

    def test_declined_on_tty(self):
        r = self.tn("machine", "rename", "web1", tty=True, stdin="n\n")
        self.assertExit(r, 1)
        self.assertEqual(self.call_records("sudo"), [])

    def test_bad_names_are_usage(self):
        for bad in ("-web", "web-", "web_1", "a b", "x" * 64, "web..example"):
            self.assertExit(self.tn("machine", "rename", bad, "--yes"), 2)
        self.assertEqual(self.call_records("sudo"), [])

    def test_fqdn_is_accepted(self):
        self.systemd()
        r = self.tn("machine", "rename", "web1.example.com", "--yes")
        self.assertExit(r, 0)
        self.assertEqual(self.name(), "web1.example.com")
        self.assertIn("127.0.1.1\tweb1.example.com web1", (self.root / "etc/hosts").read_text())

    def test_dry_run_changes_nothing(self):
        self.systemd()
        before = (self.root / "etc/hosts").read_text()
        r = self.tn("-n", "machine", "rename", "web1", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertIn("would: run sudo hostnamectl set-hostname web1", r.stderr)
        self.assertEqual((self.root / "etc/hosts").read_text(), before)
        self.assertFalse((self.state_dir / "hostname").exists())

    def test_missing_sudo_exits_3(self):
        self.unfake("sudo")
        self.assertExit(self.tn("machine", "rename", "web1", "--yes"), 3)

    def test_tailscale_hint(self):
        self.systemd()
        self.fake("tailscale")
        r = self.tn("machine", "rename", "web1", "--yes")
        self.assertIn("tailscale set --hostname=web1", r.stderr)

    def test_macos_sets_the_three_names(self):
        with mock.patch.object(machine, "IS_MAC", True):
            r = self.tn("machine", "rename", "web1.example.com", "--yes", "--json")
            self.assertExit(r, 0)
            self.assertEqual(self.calls("scutil"), [
                ["--set", "HostName", "web1.example.com"],
                ["--set", "LocalHostName", "web1"],
                ["--set", "ComputerName", "web1"]])
            show = self.tn("machine", "show", "--json").json
        self.assertEqual(show["localhostname"], "web1")
        self.assertEqual((self.root / "etc/hosts").read_text(),
                         "127.0.0.1\tlocalhost\n127.0.1.1\told-box\n")     # untouched on macOS

    def test_show_json(self):
        r = self.tn("machine", "show", "--json", env={"MY_MACHINE": "U1"})
        self.assertExit(r, 0)
        self.assertEqual(r.json, {"hostname": "old-box", "machine": "U1"})


class HostsFile(unittest.TestCase):
    def test_comment_kept_on_a_loopback_line(self):
        self.assertEqual(machine.new_hosts("127.0.0.1 localhost old # me\n", "old", "new"),
                         "127.0.0.1\tlocalhost new # me\n")

    def test_line_added_after_localhost(self):
        self.assertEqual(machine.new_hosts("127.0.0.1 localhost\n::1 localhost\n", "x", "web1"),
                         "127.0.0.1 localhost\n127.0.1.1\tweb1\n::1 localhost\n")

    def test_empty_file(self):
        self.assertEqual(machine.new_hosts("", "x", "web1"), "127.0.1.1\tweb1\n")


if __name__ == "__main__":
    unittest.main()
