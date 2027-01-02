"""tn ssh copy-id and copy-key (docs/tn.md §7.8).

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
class CopyKey(TnTestCase):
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
        r = self.tn("ssh", "copy-key", "box", "--json")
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
        self.tn("ssh", "copy-key", "box")
        for rec in self.call_records("ssh"):
            self.assertNotIn(BODY, " ".join(rec["argv"]))
        self.assertIn(BODY, self.call_records("ssh")[-1]["stdin"])

    def test_json_never_prompts_ssh(self):
        self.tn("ssh", "copy-key", "box", "--json")
        self.assertIn("BatchMode=yes", self.call_records("ssh")[0]["argv"])

    def test_same_key_is_left_alone(self):
        self.seed_remote(priv=PRIV, pub=PUB.replace("alex@example.com", "other comment"))
        r = self.tn("ssh", "copy-key", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "same")
        self.assertEqual(len(self.call_records("ssh")), 1)      # the probe only

    def test_different_key_is_refused_without_force(self):
        d = self.seed_remote()
        r = self.tn("ssh", "copy-key", "box")
        self.assertExit(r, 1)
        self.assertIn("box already has a different ~/.ssh/id_ed25519", r.stderr)
        self.assertIn("--force", r.stderr)
        self.assertEqual((d / "id_ed25519").read_text(), "old private\n")

    def test_force_confirms_then_keeps_a_backup(self):
        d = self.seed_remote()
        r = self.tn("ssh", "copy-key", "box", "--force", "--json")
        self.assertExit(r, 2)
        self.assertEqual((d / "id_ed25519").read_text(), "old private\n")
        r = self.tn("ssh", "copy-key", "box", "--force", "--yes", "--json")
        self.assertExit(r, 0)
        backup = r.json[0]["backup"]
        self.assertTrue(backup.startswith("~/.ssh/id_ed25519.bak-"))
        stamp = backup.rsplit("bak-", 1)[1]
        self.assertEqual((d / "id_ed25519").read_text(), PRIV)
        self.assertEqual((d / ("id_ed25519.bak-" + stamp)).read_text(), "old private\n")
        self.assertEqual((d / ("id_ed25519.pub.bak-" + stamp)).read_text(), OTHER_PUB)

    def test_matching_pub_without_private_key_is_completed(self):
        self.seed_remote(priv=None, pub=PUB)
        r = self.tn("ssh", "copy-key", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "copied")
        self.assertEqual((self.remote() / "id_ed25519").read_text(), PRIV)

    def test_several_hosts_report_each_and_fail_if_one_fails(self):
        r = self.tn("ssh", "copy-key", "a", "down", "b", "--json")
        self.assertExit(r, 1)
        self.assertEqual([(x["host"], x["state"]) for x in r.json],
                         [("a", "copied"), ("down", "failed"), ("b", "copied")])
        self.assertIn("Connection refused", r.json[1]["error"])

    def test_unreachable_host(self):
        r = self.tn("ssh", "copy-key", "down")
        self.assertExit(r, 1)
        self.assertIn("cannot reach down over ssh (exit 255)", r.stderr)

    def test_dry_run_changes_nothing(self):
        r = self.tn("-n", "ssh", "copy-key", "box", "--json")
        self.assertExit(r, 0)
        self.assertIn("would: run ssh", r.stderr)
        self.assertNotIn(BODY, r.stderr)
        self.assertFalse((self.remote() / "id_ed25519").exists())

    def test_option_like_host_is_usage(self):
        r = self.tn("ssh", "copy-key", "-oProxyCommand=x")
        self.assertExit(r, 2)
        self.assertEqual(self.call_records("ssh"), [])

    def test_no_hosts_is_usage(self):
        self.assertExit(self.tn("ssh", "copy-key"), 2)

    def test_missing_local_key(self):
        (self.home / ".ssh" / "id_ed25519").unlink()
        r = self.tn("ssh", "copy-key", "box")
        self.assertExit(r, 1)
        self.assertIn("ssh-keygen -t ed25519", r.stderr)
        self.assertEqual(self.call_records("ssh"), [])

    def test_ssh_missing_exits_3(self):
        self.unfake("ssh")
        r = self.tn("ssh", "copy-key", "box")
        self.assertExit(r, 3)
        self.assertIn("run: dot apply ssh", r.stderr)

    def test_no_tty_needs_no_prompt_for_a_fresh_copy(self):
        r = self.tn("ssh", "copy-key", "box")          # no TTY, no --yes: nothing to confirm
        self.assertExit(r, 0)
        self.assertIn("box: copied", r.stderr)


@unittest.skipIf(sys.platform == "win32", "the remote side is a POSIX sh script")
class CopyId(TnTestCase):
    def setUp(self):
        super().setUp()
        d = self.home / ".ssh"
        d.mkdir(mode=0o700)
        (d / "id_ed25519.pub").write_text(PUB)
        self.fake("ssh", script=SSH_FAKE)

    def auth(self, host="box"):
        return self.state_dir / ("remote-" + host) / ".ssh" / "authorized_keys"

    def test_json_appends_the_key_with_private_modes(self):
        r = self.tn("ssh", "copy-id", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, [{"host": "box", "key": "~/.ssh/id_ed25519.pub",
                                   "state": "added"}])
        self.assertEqual(self.auth().read_text(), PUB)
        self.assertEqual(stat.S_IMODE(os.stat(self.auth()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.auth().parent).st_mode), 0o700)
        self.assertEqual(len(self.call_records("ssh")), 1)      # one connection: one password

    def test_second_run_is_same_and_writes_nothing(self):
        self.tn("ssh", "copy-id", "box")
        r = self.tn("ssh", "copy-id", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "same")
        self.assertEqual(self.auth().read_text(), PUB)

    def test_key_with_options_and_another_comment_counts_as_present(self):
        self.auth().parent.mkdir(parents=True)
        key = " ".join(PUB.split()[:2])
        self.auth().write_text('from="10.0.0.0/8" %s laptop\n' % key)
        r = self.tn("ssh", "copy-id", "box", "--json")
        self.assertEqual(r.json[0]["state"], "same")

    def test_appends_after_a_file_without_final_newline(self):
        self.auth().parent.mkdir(parents=True)
        self.auth().write_text(OTHER_PUB.rstrip("\n"))
        r = self.tn("ssh", "copy-id", "box")
        self.assertExit(r, 0)
        self.assertEqual(self.auth().read_text(), OTHER_PUB + PUB)

    def test_identity_option_takes_a_private_key_path_with_pub_beside(self):
        (self.home / ".ssh" / "work").write_text("private\n")
        (self.home / ".ssh" / "work.pub").write_text(OTHER_PUB)
        r = self.tn("ssh", "copy-id", "box", "-i", "~/.ssh/work", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["key"], "~/.ssh/work.pub")
        self.assertEqual(self.auth().read_text(), OTHER_PUB)

    def test_falls_back_to_rsa(self):
        (self.home / ".ssh" / "id_ed25519.pub").unlink()
        (self.home / ".ssh" / "id_rsa.pub").write_text("ssh-rsa AAAAB3NzaC1yc2EAAAADAQAB alex\n")
        r = self.tn("ssh", "copy-id", "box", "--json")
        self.assertEqual(r.json[0]["key"], "~/.ssh/id_rsa.pub")

    def test_no_public_key(self):
        (self.home / ".ssh" / "id_ed25519.pub").unlink()
        r = self.tn("ssh", "copy-id", "box")
        self.assertExit(r, 1)
        self.assertIn("ssh-keygen -t ed25519", r.stderr)
        self.assertEqual(self.call_records("ssh"), [])

    def test_not_a_public_key(self):
        (self.home / ".ssh" / "id_ed25519.pub").write_text("hello\n")
        self.assertExit(self.tn("ssh", "copy-id", "box"), 1)

    def test_dry_run_only_checks(self):
        r = self.tn("-n", "ssh", "copy-id", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "added")
        self.assertIn("would: run ssh", r.stderr)
        self.assertFalse(self.auth().exists())

    def test_dry_run_reports_same(self):
        self.tn("ssh", "copy-id", "box")
        r = self.tn("-n", "ssh", "copy-id", "box", "--json")
        self.assertEqual(r.json[0]["state"], "same")
        self.assertNotIn("would: run", r.stderr)

    def test_several_hosts(self):
        r = self.tn("ssh", "copy-id", "a", "down", "--json")
        self.assertExit(r, 1)
        self.assertEqual([(x["host"], x["state"]) for x in r.json],
                         [("a", "added"), ("down", "failed")])

    def test_unreachable(self):
        r = self.tn("ssh", "copy-id", "down")
        self.assertExit(r, 1)
        self.assertIn("ssh exit 255", r.stderr)

    def test_usage_and_missing_ssh(self):
        self.assertExit(self.tn("ssh", "copy-id"), 2)
        self.assertExit(self.tn("ssh", "copy-id", "-x"), 2)
        self.unfake("ssh")
        r = self.tn("ssh", "copy-id", "box")
        self.assertExit(r, 3)
        self.assertIn("run: dot apply ssh", r.stderr)

    def test_old_copy_name_is_gone(self):
        self.assertExit(self.tn("ssh", "copy", "box"), 2)


class Host(TnTestCase):
    def hosts(self):
        return self.home / ".ssh" / "config.d" / "hosts"

    def config(self):
        return self.home / ".ssh" / "config"

    def test_new_json_writes_the_block_and_the_include(self):
        r = self.tn("ssh", "host", "new", "web1", "203.0.113.10", "-u", "deploy", "-p", "2222",
                    "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, {"name": "web1", "address": "203.0.113.10", "user": "deploy",
                                  "port": 2222, "identity": None, "state": "added",
                                  "file": "~/.ssh/config.d/hosts", "included": True})
        text = self.hosts().read_text()
        self.assertIn("Host web1\n  HostName 203.0.113.10\n  User deploy\n  Port 2222\n", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.hosts()).st_mode), 0o600)
        self.assertEqual(self.config().read_text(), "Include config.d/*\n")

    def test_include_goes_above_an_existing_config_once(self):
        self.config().parent.mkdir()
        self.config().write_text("Host old\n  HostName 198.51.100.1\n")
        self.tn("ssh", "host", "new", "a", "203.0.113.1")
        self.tn("ssh", "host", "new", "b", "203.0.113.2")
        self.assertEqual(self.config().read_text(),
                         "Include config.d/*\n\nHost old\n  HostName 198.51.100.1\n")

    def test_symlinked_config_is_left_alone(self):
        (self.home / ".ssh").mkdir()
        target = self.tmp / "dotfiles-config"
        target.write_text("Host x\n")
        self.config().symlink_to(target)
        r = self.tn("ssh", "host", "new", "a", "203.0.113.1", "--json")
        self.assertExit(r, 0)
        self.assertFalse(r.json["included"])
        self.assertIn("add this line at its top yourself: Include config.d/*", r.stderr)
        self.assertEqual(target.read_text(), "Host x\n")

    def test_same_again_is_same_and_different_needs_force(self):
        self.tn("ssh", "host", "new", "web1", "203.0.113.10")
        r = self.tn("ssh", "host", "new", "web1", "203.0.113.10", "--json")
        self.assertEqual(r.json["state"], "same")
        r = self.tn("ssh", "host", "new", "web1", "203.0.113.99")
        self.assertExit(r, 1)
        self.assertIn("web1 is already -> 203.0.113.10", r.stderr)
        r = self.tn("ssh", "host", "new", "web1", "203.0.113.99", "--force", "--json")
        self.assertEqual(r.json["state"], "updated")
        self.assertEqual([x["address"] for x in self.tn("ssh", "host", "ls", "--json").json],
                         ["203.0.113.99"])

    def test_hand_added_options_survive_an_update(self):
        self.tn("ssh", "host", "new", "web1", "203.0.113.10")
        self.hosts().write_text(self.hosts().read_text().replace(
            "HostName 203.0.113.10", "HostName 203.0.113.10\n  ForwardAgent yes"))
        self.tn("ssh", "host", "new", "web1", "203.0.113.11", "--force")
        self.assertIn("  ForwardAgent yes", self.hosts().read_text())

    def test_ls_text_and_empty(self):
        r = self.tn("ssh", "host", "ls")
        self.assertIn("No hosts named yet", r.stderr)
        self.tn("ssh", "host", "new", "db", "2001:db8::5", "-i", "~/.ssh/db_key")
        r = self.tn("ssh", "host", "ls")
        self.assertEqual(r.stdout.splitlines()[0].split(),
                         ["NAME", "ADDRESS", "USER", "PORT", "IDENTITY"])
        self.assertIn("2001:db8::5", r.stdout)

    def test_rm_confirms(self):
        self.tn("ssh", "host", "new", "a", "203.0.113.1")
        self.tn("ssh", "host", "new", "b", "203.0.113.2")
        r = self.tn("ssh", "host", "rm", "a")
        self.assertExit(r, 2)
        r = self.tn("ssh", "host", "rm", "a", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertTrue(r.json["removed"])
        self.assertEqual([x["name"] for x in self.tn("ssh", "host", "ls", "--json").json], ["b"])

    def test_rm_unknown_lists_choices(self):
        self.tn("ssh", "host", "new", "a", "203.0.113.1")
        r = self.tn("ssh", "host", "rm", "zz", "--json")
        self.assertExit(r, 2)
        self.assertEqual(r.error["choices"], ["a"])

    def test_bad_values_are_usage(self):
        for argv in (["bad name", "203.0.113.1"], ["web*", "203.0.113.1"],
                     ["a", "203.0.113.1; rm"], ["a", "203.0.113.1", "-p", "0"],
                     ["a", "203.0.113.1", "-u", "x y"]):
            self.assertExit(self.tn("ssh", "host", "new", *argv), 2)
        self.assertFalse(self.hosts().exists())

    def test_dry_run_writes_nothing(self):
        r = self.tn("-n", "ssh", "host", "new", "a", "203.0.113.1", "--json")
        self.assertExit(r, 0)
        self.assertFalse(self.hosts().exists())
        self.assertFalse(self.config().exists())


@unittest.skipIf(sys.platform == "win32", "the remote side is a POSIX sh script")
class CopyHosts(TnTestCase):
    def setUp(self):
        super().setUp()
        self.fake("ssh", script=SSH_FAKE)
        self.tn("ssh", "host", "new", "web1", "203.0.113.10", "-u", "deploy")
        self.local = (self.home / ".ssh" / "config.d" / "hosts").read_text()

    def remote(self, host="box"):
        return self.state_dir / ("remote-" + host) / ".ssh"

    def test_copies_the_file_and_adds_the_include(self):
        r = self.tn("ssh", "copy-hosts", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, [{"host": "box", "state": "copied"}])
        d = self.remote()
        self.assertEqual((d / "config.d" / "hosts").read_text(), self.local)
        self.assertEqual(stat.S_IMODE(os.stat(d / "config.d" / "hosts").st_mode), 0o600)
        self.assertEqual((d / "config").read_text(), "Include config.d/*\n")
        self.assertEqual(len(self.call_records("ssh")), 1)

    def test_second_copy_is_same(self):
        self.tn("ssh", "copy-hosts", "box")
        r = self.tn("ssh", "copy-hosts", "box", "--json")
        self.assertEqual(r.json[0]["state"], "same")

    def test_remote_config_is_kept_below_the_include(self):
        d = self.remote()
        d.mkdir(parents=True)
        (d / "config").write_text("Host gw\n  HostName 198.51.100.7\n")
        self.tn("ssh", "copy-hosts", "box")
        self.assertEqual((d / "config").read_text(),
                         "Include config.d/*\n\nHost gw\n  HostName 198.51.100.7\n")

    def test_a_different_remote_file_is_backed_up(self):
        d = self.remote() / "config.d"
        d.mkdir(parents=True)
        (d / "hosts").write_text("Host other\n")
        self.tn("ssh", "copy-hosts", "box")
        backups = [p for p in d.iterdir() if p.name.startswith("hosts.bak-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "Host other\n")

    def test_dry_run_only_checks(self):
        r = self.tn("-n", "ssh", "copy-hosts", "box", "--json")
        self.assertExit(r, 0)
        self.assertIn("would: run ssh", r.stderr)
        self.assertFalse((self.remote() / "config.d" / "hosts").exists())

    def test_nothing_to_copy(self):
        (self.home / ".ssh" / "config.d" / "hosts").unlink()
        r = self.tn("ssh", "copy-hosts", "box")
        self.assertExit(r, 1)
        self.assertIn("tn ssh host new", r.stderr)

    def test_several_hosts_and_unreachable(self):
        r = self.tn("ssh", "copy-hosts", "a", "down", "--json")
        self.assertExit(r, 1)
        self.assertEqual([x["state"] for x in r.json], ["copied", "failed"])


@unittest.skipIf(sys.platform == "win32", "the remote side is a POSIX sh script")
class CopyConfig(TnTestCase):
    CONFIG = "Include config.d/*\n\nHost gw\n  HostName 198.51.100.7\n  User alex\n"

    def setUp(self):
        super().setUp()
        self.fake("ssh", script=SSH_FAKE)
        d = self.home / ".ssh"
        (d / "config.d").mkdir(parents=True)
        (d / "config").write_text(self.CONFIG)
        (d / "config.d" / "hosts").write_text("Host web1\n  HostName 203.0.113.10\n")
        (d / "config.d" / "hosts.bak-20260101-000000").write_text("old\n")

    def remote(self, host="box"):
        return self.state_dir / ("remote-" + host) / ".ssh"

    def test_copies_config_and_config_d_in_one_connection(self):
        r = self.tn("ssh", "copy-config", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json, [{"host": "box", "state": "copied"}])
        d = self.remote()
        self.assertEqual((d / "config").read_text(), self.CONFIG)
        self.assertEqual((d / "config.d" / "hosts").read_text(),
                         "Host web1\n  HostName 203.0.113.10\n")
        self.assertFalse((d / "config.d" / "hosts.bak-20260101-000000").exists())
        self.assertEqual(stat.S_IMODE(os.stat(d / "config").st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["config", "config.d"])
        self.assertEqual(len(self.call_records("ssh")), 1)

    def test_second_copy_is_same(self):
        self.tn("ssh", "copy-config", "box")
        r = self.tn("ssh", "copy-config", "box", "--json")
        self.assertEqual(r.json[0]["state"], "same")

    def test_only_changed_files_are_replaced_and_backed_up(self):
        d = self.remote()
        (d / "config.d").mkdir(parents=True)
        (d / "config").write_text("Host theirs\n")
        (d / "config.d" / "hosts").write_text("Host web1\n  HostName 203.0.113.10\n")
        (d / "config.d" / "extra").write_text("Host kept\n")
        r = self.tn("ssh", "copy-config", "box")
        self.assertExit(r, 0)
        self.assertEqual((d / "config").read_text(), self.CONFIG)
        backups = [p.name for p in d.iterdir() if p.name.startswith("config.bak-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual((d / backups[0]).read_text(), "Host theirs\n")
        self.assertEqual([p.name for p in (d / "config.d").iterdir()
                          if ".bak-" in p.name], [])                # hosts was unchanged
        self.assertEqual((d / "config.d" / "extra").read_text(), "Host kept\n")
        self.assertIn("kept the old ~/.ssh/config as", r.stderr)

    def test_a_remote_symlinked_config_is_not_replaced(self):
        d = self.remote()
        d.mkdir(parents=True)
        (self.tmp / "theirs").write_text("Host theirs\n")
        (d / "config").symlink_to(self.tmp / "theirs")
        r = self.tn("ssh", "copy-config", "box")
        self.assertExit(r, 1)
        self.assertIn("symlink", r.stderr)
        self.assertEqual((self.tmp / "theirs").read_text(), "Host theirs\n")

    def test_file_without_final_newline_arrives_with_one(self):
        (self.home / ".ssh" / "config").write_text("Host gw")
        self.tn("ssh", "copy-config", "box")
        self.assertEqual((self.remote() / "config").read_text(), "Host gw\n")

    def test_warns_about_absolute_home_paths(self):
        (self.home / ".ssh" / "config").write_text(
            "Host gw\n  IdentityFile %s/.ssh/gw_key\n" % self.home)
        r = self.tn("ssh", "copy-config", "box")
        self.assertExit(r, 0)
        self.assertIn("write them as ~/...", r.stderr)

    def test_dry_run_only_checks(self):
        r = self.tn("-n", "ssh", "copy-config", "box", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json[0]["state"], "copied")
        self.assertIn("would: run ssh", r.stderr)
        self.assertFalse((self.remote() / "config").exists())

    def test_nothing_to_copy(self):
        import shutil
        shutil.rmtree(self.home / ".ssh")
        r = self.tn("ssh", "copy-config", "box")
        self.assertExit(r, 1)
        self.assertIn("no ~/.ssh/config to copy", r.stderr)

    def test_several_hosts_and_usage(self):
        r = self.tn("ssh", "copy-config", "a", "down", "--json")
        self.assertExit(r, 1)
        self.assertEqual([x["state"] for x in r.json], ["copied", "failed"])
        self.assertExit(self.tn("ssh", "copy-config"), 2)


# ssh -G prints settings from <state>/ssh-G.json ({host: {key: value}}); any other call runs
# the remote command as SSH_FAKE does, but with the fakes (ssh-keygen) first on its PATH.
SSH_G_FAKE = r"""
import json, os, subprocess, sys
if "-G" in argv:
    host = argv[-1]
    conf = {"hostname": host, "port": "22", "hashknownhosts": "no",
            "userknownhostsfile": os.environ["HOME"] + "/.ssh/known_hosts"}
    f = state_dir / "ssh-G.json"
    conf.update((json.loads(f.read_text()) if f.exists() else {}).get(host, {}))
    for k, v in conf.items():
        print(k, v)
    sys.exit(0)
i = argv.index("--")
host, words = argv[i + 1], argv[i + 2:]
if host == "down":
    sys.exit(255)
home = state_dir / ("remote-" + host)
home.mkdir(exist_ok=True)
path = os.path.dirname(sys.argv[0]) + ":/usr/bin:/bin"
r = subprocess.run(["/bin/sh", "-c", " ".join(words)], input=stdin, text=True,
                   capture_output=True, env={"HOME": str(home), "PATH": path})
sys.stdout.write(r.stdout); sys.stderr.write(r.stderr); sys.exit(r.returncode)
"""
# ssh-keygen -R NAME -f FILE (plain and |1| hashed entries) and -l -f - (a fake fingerprint).
KEYGEN_FAKE = r"""
import base64, hashlib, hmac, shutil, sys
if argv[0] == "-R":
    name, f = argv[1], argv[argv.index("-f") + 1]
    def match(field):
        if field.startswith("|1|"):
            _, _, salt, mac = field.split("|")
            return hmac.new(base64.b64decode(salt), name.encode(), hashlib.sha1).digest() \
                == base64.b64decode(mac)
        return name in field.split(",")
    try:
        lines = open(f).read().splitlines(True)
    except FileNotFoundError:
        sys.exit(0)
    keep = [ln for ln in lines if not (ln.split() and match(ln.split()[0]))]
    if keep != lines:
        shutil.copy(f, f + ".old")
        open(f, "w").write("".join(keep))
elif argv[:3] == ["-l", "-f", "-"]:
    for ln in stdin.splitlines():
        host, typ, key = ln.split()[:3]
        print("256 SHA256:%s %s (%s)" % (key[-8:], host, typ.upper()))
"""
NEW_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEW"
OLD_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLD"


@unittest.skipIf(sys.platform == "win32", "the remote side is a POSIX sh script")
class ChangeKey(TnTestCase):
    def setUp(self):
        super().setUp()
        self.fake("ssh", script=SSH_G_FAKE)
        self.fake("ssh-keygen", script=KEYGEN_FAKE)
        self.fake("ssh-keyscan", stdout="# 203.0.113.10:22 SSH-2.0-OpenSSH\n203.0.113.10 %s\n"
                  % NEW_KEY)
        (self.home / ".ssh").mkdir()
        self.kh = self.home / ".ssh" / "known_hosts"
        self.kh.write_text("web1 %s\n203.0.113.10 %s\nother %s\n" % (OLD_KEY, OLD_KEY, OLD_KEY))
        self.settings({"web1": {"hostname": "203.0.113.10"}})

    def settings(self, d):
        import json
        (self.state_dir / "ssh-G.json").write_text(json.dumps(d))

    def test_forgets_name_and_address_then_trusts_the_new_key(self):
        r = self.tn("ssh", "change-key", "web1", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertEqual(r.json["names"], ["web1", "203.0.113.10"])
        self.assertTrue(r.json["trusted"])
        self.assertEqual(r.json["fingerprints"], ["256 SHA256:EWNEWNEW 203.0.113.10 (SSH-ED25519)"])
        self.assertEqual(self.kh.read_text(),
                         "other %s\nweb1,203.0.113.10 %s\n" % (OLD_KEY, NEW_KEY))
        self.assertIn(["-T", "10", "-p", "22", "-t", "ed25519,ecdsa,rsa", "203.0.113.10"],
                      self.calls("ssh-keyscan"))

    def test_shows_the_fingerprint_and_how_to_check_it(self):
        r = self.tn("ssh", "change-key", "web1", "--yes")
        self.assertIn("new host key of web1: 256 SHA256:", r.stderr)
        self.assertIn("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub", r.stderr)

    def test_without_yes_it_forgets_but_does_not_trust(self):
        r = self.tn("ssh", "change-key", "web1", "--json")
        self.assertExit(r, 2)                   # confirm needs --yes without a TTY
        r = self.tn("ssh", "change-key", "web1", tty=True, stdin="n\n")
        self.assertExit(r, 0)
        self.assertIn("ssh will ask about the new key", r.stderr)
        self.assertEqual(self.kh.read_text(), "other %s\n" % OLD_KEY)

    def test_non_default_port_uses_brackets(self):
        self.settings({"web1": {"hostname": "203.0.113.10", "port": "2222"}})
        self.kh.write_text("[203.0.113.10]:2222 %s\n" % OLD_KEY)
        r = self.tn("ssh", "change-key", "web1", "--yes", "--json")
        self.assertEqual(r.json["names"], ["[web1]:2222", "[203.0.113.10]:2222"])
        self.assertEqual(self.kh.read_text(), "[web1]:2222,[203.0.113.10]:2222 %s\n" % NEW_KEY)

    def test_host_key_alias_wins(self):
        self.settings({"web1": {"hostname": "203.0.113.10", "hostkeyalias": "web1-key"}})
        r = self.tn("ssh", "change-key", "web1", "--yes", "--json")
        self.assertEqual(r.json["names"], ["web1-key"])

    def test_hashed_known_hosts_get_hashed_entries(self):
        self.settings({"web1": {"hostname": "203.0.113.10", "hashknownhosts": "yes"}})
        self.tn("ssh", "change-key", "web1", "--yes")
        new = [ln for ln in self.kh.read_text().splitlines() if NEW_KEY in ln]
        self.assertEqual(len(new), 2)
        self.assertTrue(all(ln.startswith("|1|") for ln in new))
        # and they are found again by name: a second run removes them
        self.tn("ssh", "change-key", "web1", "--forget-only")
        self.assertNotIn(NEW_KEY, self.kh.read_text())

    def test_forget_only_does_not_scan(self):
        r = self.tn("ssh", "change-key", "web1", "--forget-only", "--json")
        self.assertExit(r, 0)
        self.assertFalse(r.json["trusted"])
        self.assertEqual(self.calls("ssh-keyscan"), [])
        self.assertEqual(self.kh.read_text(), "other %s\n" % OLD_KEY)

    def test_on_other_machines(self):
        remote = self.state_dir / "remote-laptop" / ".ssh"
        remote.mkdir(parents=True)
        (remote / "known_hosts").write_text("web1 %s\nkeep %s\n" % (OLD_KEY, OLD_KEY))
        r = self.tn("ssh", "change-key", "web1", "--on", "laptop", "down", "--yes", "--json")
        self.assertExit(r, 1)
        self.assertEqual([(x["host"], x["state"]) for x in r.json["on"]],
                         [("laptop", "fixed"), ("down", "failed")])
        self.assertEqual((remote / "known_hosts").read_text(),
                         "keep %s\nweb1,203.0.113.10 %s\n" % (OLD_KEY, NEW_KEY))

    def test_unreachable_server_suggests_forget_only(self):
        self.fake("ssh-keyscan", stdout="")
        r = self.tn("ssh", "change-key", "web1", "--yes")
        self.assertExit(r, 1)
        self.assertIn("--forget-only", r.stderr)
        self.assertIn(OLD_KEY, self.kh.read_text())          # nothing removed

    def test_dry_run_changes_nothing(self):
        before = self.kh.read_text()
        r = self.tn("-n", "ssh", "change-key", "web1", "--on", "laptop", "--yes", "--json")
        self.assertExit(r, 0)
        self.assertIn("would: run", r.stderr)
        self.assertEqual(self.kh.read_text(), before)
        self.assertFalse((self.state_dir / "remote-laptop").exists())

    def test_usage_and_missing_tools(self):
        self.assertExit(self.tn("ssh", "change-key"), 2)
        self.assertExit(self.tn("ssh", "change-key", "web1", "--on", "-x"), 2)
        self.unfake("ssh-keygen")
        r = self.tn("ssh", "change-key", "web1")
        self.assertExit(r, 3)


if __name__ == "__main__":
    unittest.main()
