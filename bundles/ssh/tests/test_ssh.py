"""tn ssh copy (docs/tn.md §7.8).

The fake ssh runs the remote command for real, with /bin/sh, in a per-host fake home under the
test's state directory: the remote script is tested, never a real ssh or a real ~/.ssh.
"""

from __future__ import annotations

import os
import stat
import sys
import unittest

from tn.testing import TnTestCase

# Throwaway, made-up key material: not a real key.
# The header is split so secret scanners (gitleaks in test/pre-push) do not flag the fixture.
PRIV = ("-----BEGIN OPENSSH " "PRIVATE KEY-----\n"
        "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
        "-----END OPENSSH PRIVATE KEY-----\n")
BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"
PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE alex@example.com\n"
OTHER_PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOTHEROTHEROTHEROTHEROTHEROTHEROTHEROTH alex@example.org\n"

SSH_FAKE = r'''
import subprocess, sys
i = argv.index("--")
host, words = argv[i + 1], argv[i + 2:]
if host == "down":
    sys.stderr.write("ssh: connect to host down port 22: Connection refused\n")
    sys.exit(255)
home = state_dir / ("remote-" + host)
home.mkdir(exist_ok=True)
r = subprocess.run(["/bin/sh", "-c", " ".join(words)], input=stdin, text=True,
                   capture_output=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"})
sys.stdout.write(r.stdout)
sys.stderr.write(r.stderr)
sys.exit(r.returncode)
'''


@unittest.skipIf(sys.platform == "win32", "the remote side is a POSIX sh script")
class Copy(TnTestCase):
    def setUp(self):
        super().setUp()
        d = self.home / ".ssh"
        d.mkdir(mode=0o700)
        (d / "id_ed25519").write_text(PRIV)
        os.chmod(d / "id_ed25519", 0o600)
        (d / "id_ed25519.pub").write_text(PUB)
        self.fake("ssh", script=SSH_FAKE)

    def remote(self, host="box"):
        return self.state_dir / ("remote-" + host) / ".ssh"

    def seed_remote(self, host="box", priv="old private\n", pub=OTHER_PUB):
        d = self.remote(host)
        d.mkdir(parents=True)
        if priv is not None:
            (d / "id_ed25519").write_text(priv)
        if pub is not None:
            (d / "id_ed25519.pub").write_text(pub)
        return d

    def test_json_copies_both_files_with_private_modes(self):
        r = self.tn("ssh", "copy", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, [{"host": "box", "state": "copied", "backup": None}])
        d = self.remote()
        self.assertEqual((d / "id_ed25519").read_text(), PRIV)
        self.assertEqual((d / "id_ed25519.pub").read_text(), PUB)
        self.assertEqual(stat.S_IMODE(os.stat(d / "id_ed25519").st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(d / "id_ed25519.pub").st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["id_ed25519", "id_ed25519.pub"])

    def test_private_key_goes_on_stdin_never_argv(self):
        self.tn("ssh", "copy", "box")
        for rec in self.call_records("ssh"):
            self.assertNotIn(BODY, " ".join(rec["argv"]))
        self.assertIn(BODY, self.call_records("ssh")[-1]["stdin"])

    def test_json_never_prompts_ssh(self):
        self.tn("ssh", "copy", "box", "--json")
        self.assertIn("BatchMode=yes", self.call_records("ssh")[0]["argv"])

    def test_same_key_is_left_alone(self):
        self.seed_remote(priv=PRIV, pub=PUB.replace("alex@example.com", "other comment"))
        r = self.tn("ssh", "copy", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "same")
        self.assertEqual(len(self.call_records("ssh")), 1)      # the probe only

    def test_different_key_is_refused_without_force(self):
        d = self.seed_remote()
        r = self.tn("ssh", "copy", "box")
        self.assertExit(r, 1)
        self.assertIn("box already has a different ~/.ssh/id_ed25519", r.stderr)
        self.assertIn("--force", r.stderr)
        self.assertEqual((d / "id_ed25519").read_text(), "old private\n")

    def test_force_confirms_then_keeps_a_backup(self):
        d = self.seed_remote()
        r = self.tn("ssh", "copy", "box", "--force", "--json")
        self.assertExit(r, 2)
        self.assertEqual((d / "id_ed25519").read_text(), "old private\n")
        r = self.tn("ssh", "copy", "box", "--force", "--yes", "--json")
        self.assertExit(r, 0)
        backup = r.json[0]["backup"]
        self.assertTrue(backup.startswith("~/.ssh/id_ed25519.bak-"))
        stamp = backup.rsplit("bak-", 1)[1]
        self.assertEqual((d / "id_ed25519").read_text(), PRIV)
        self.assertEqual((d / ("id_ed25519.bak-" + stamp)).read_text(), "old private\n")
        self.assertEqual((d / ("id_ed25519.pub.bak-" + stamp)).read_text(), OTHER_PUB)

    def test_matching_pub_without_private_key_is_completed(self):
        self.seed_remote(priv=None, pub=PUB)
        r = self.tn("ssh", "copy", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "copied")
        self.assertEqual((self.remote() / "id_ed25519").read_text(), PRIV)

    def test_several_hosts_report_each_and_fail_if_one_fails(self):
        r = self.tn("ssh", "copy", "a", "down", "b", "--json")
        self.assertExit(r, 1)
        self.assertEqual([(x["host"], x["state"]) for x in r.json],
                         [("a", "copied"), ("down", "failed"), ("b", "copied")])
        self.assertIn("Connection refused", r.json[1]["error"])

    def test_unreachable_host(self):
        r = self.tn("ssh", "copy", "down")
        self.assertExit(r, 1)
        self.assertIn("cannot reach down over ssh (exit 255)", r.stderr)

    def test_dry_run_changes_nothing(self):
        r = self.tn("-n", "ssh", "copy", "box", "--json")
        self.assertExit(r, 0)
        self.assertIn("would: run ssh", r.stderr)
        self.assertNotIn(BODY, r.stderr)
        self.assertFalse((self.remote() / "id_ed25519").exists())

    def test_option_like_host_is_usage(self):
        r = self.tn("ssh", "copy", "-oProxyCommand=x")
        self.assertExit(r, 2)
        self.assertEqual(self.call_records("ssh"), [])

    def test_no_hosts_is_usage(self):
        self.assertExit(self.tn("ssh", "copy"), 2)

    def test_missing_local_key(self):
        (self.home / ".ssh" / "id_ed25519").unlink()
        r = self.tn("ssh", "copy", "box")
        self.assertExit(r, 1)
        self.assertIn("ssh-keygen -t ed25519", r.stderr)
        self.assertEqual(self.call_records("ssh"), [])

    def test_ssh_missing_exits_3(self):
        self.unfake("ssh")
        r = self.tn("ssh", "copy", "box")
        self.assertExit(r, 3)
        self.assertIn("run: dot apply ssh", r.stderr)

    def test_no_tty_needs_no_prompt_for_a_fresh_copy(self):
        r = self.tn("ssh", "copy", "box")          # no TTY, no --yes: nothing to confirm
        self.assertExit(r, 0)
        self.assertIn("box: copied", r.stderr)


if __name__ == "__main__":
    unittest.main()
