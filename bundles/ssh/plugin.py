"""tn plugin for the ssh bundle: ``tn ssh copy`` (docs/tn.md §7.8).

Copies this machine's ``~/.ssh/id_ed25519`` and ``id_ed25519.pub`` to other machines over ssh.
The private key travels on ssh's stdin, never in an argv (``ps`` shows argvs), and lands through
a 0600 temporary file renamed into place. A different key already on the remote is never
overwritten without ``--force``, which keeps a ``.bak-<stamp>`` copy of it first.

The remote must be Unix (Linux or macOS): the remote side is a POSIX ``sh`` script.
"""

from __future__ import annotations

import shlex
import time
from pathlib import Path

from tn import Context, Fail, Plugin, UsageError, arg, capture, clock, confirm, need, out, run

plugin = Plugin("ssh", help="ssh keys: copy this machine's ed25519 key to others")

KEY = "id_ed25519"
END = "-----END OPENSSH PRIVATE KEY-----"

# Prints "priv" or "none" (is a private key there), then the remote public key if any.
PROBE = ('if [ -e "$HOME/.ssh/%s" ]; then echo priv; else echo none; fi; '
         'cat "$HOME/.ssh/%s.pub" 2>/dev/null; true' % (KEY, KEY))


def _copy_script(force: bool, stamp: str) -> str:
    """The remote side of a copy: stdin is the private key, then the public key line. awk
    splits them at the private key's END line; umask 077 makes both temp files 0600."""
    k, p = KEY + ".tn-new", KEY + ".pub.tn-new"
    lines = [
        "set -e",
        "umask 077",
        'mkdir -p "$HOME/.ssh"',
        'chmod 700 "$HOME/.ssh"',
        'cd "$HOME/.ssh"',
        "trap 'rm -f %s %s' EXIT" % (k, p),
    ]
    if force:
        lines.append('for f in %s %s.pub; do if [ -e "$f" ]; then cp -p "$f" "$f.bak-%s"; fi; done'
                     % (KEY, KEY, stamp))
    else:
        # The probe said there was none; refuse if one appeared since.
        lines.append('if [ -e %s ]; then echo "%s appeared on the remote; not replaced" >&2; '
                     "exit 9; fi" % (KEY, KEY))
    lines += [
        "awk -v k=%s -v p=%s 'f { print > p; next } { print > k } /^%s$/ { f = 1 }'"
        % (k, p, END),
        "[ -s %s ] && [ -s %s ]" % (k, p),
        "chmod 600 %s" % k,
        "chmod 644 %s" % p,
        "mv -f %s %s" % (k, KEY),
        "mv -f %s %s.pub" % (p, KEY),
    ]
    return "\n".join(lines)


def _key_id(pub: str) -> tuple:
    """``(type, base64)`` of a public key line: the comment does not make a different key."""
    return tuple(pub.split()[:2])


def _local_keys() -> tuple[str, str]:
    d = Path.home() / ".ssh"
    priv, pub = d / KEY, d / (KEY + ".pub")
    hint = "create one with: ssh-keygen -t ed25519"
    for f in (priv, pub):
        if not f.is_file():
            raise Fail("no %s on this machine" % ("~/.ssh/" + f.name), hint=hint)
    text = priv.read_text(encoding="utf-8")
    if text.rstrip().splitlines()[-1:] != [END]:
        raise Fail("~/.ssh/%s is not an OpenSSH private key" % KEY, hint=hint)
    line = pub.read_text(encoding="utf-8").strip()
    if not line.startswith("ssh-ed25519 ") or "\n" in line:
        raise Fail("~/.ssh/%s.pub is not one ssh-ed25519 public key line" % KEY, hint=hint)
    return text.rstrip("\n") + "\n", line + "\n"


def _ssh(ctx: Context, host: str, script: str) -> list:
    opts = ["-o", "ConnectTimeout=20"]
    if ctx.options.json:
        opts += ["-o", "BatchMode=yes"]       # --json never prompts (a password included)
    # ssh joins the words after the host into one remote command line, so the script is quoted
    # once more for the remote shell.
    return ["ssh", *opts, "--", host, "sh", "-c", shlex.quote(script)]


def _copy_one(ctx: Context, host: str, priv: str, pub: str, force: bool) -> dict:
    row = {"host": host, "state": None, "backup": None}
    probe = capture(_ssh(ctx, host, PROBE), timeout=60)
    if probe.returncode != 0:
        raise Fail("cannot reach %s over ssh (exit %d)%s" % (
            host, probe.returncode,
            ": " + probe.stderr.strip().splitlines()[-1] if probe.stderr.strip() else ""))
    lines = probe.stdout.splitlines()
    has_priv = bool(lines) and lines[0].strip() == "priv"
    remote_pub = next((ln for ln in lines[1:] if ln.strip()), "")
    same_pub = bool(remote_pub) and _key_id(remote_pub) == _key_id(pub)
    if has_priv and same_pub:
        out.info("%s: already has this key" % host)
        row["state"] = "same"
        return row
    occupied = has_priv or (bool(remote_pub) and not same_pub)
    stamp = ""
    if occupied:
        if not force:
            raise Fail("%s already has a different ~/.ssh/%s" % (host, KEY),
                       hint="replace it (a .bak copy is kept): tn ssh copy %s --force" % host)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock.now()))
        if not confirm("replace the different key on %s? (kept as ~/.ssh/%s.bak-%s)"
                       % (host, KEY, stamp)):
            raise Fail("%s: not replaced" % host)
        row["backup"] = "~/.ssh/%s.bak-%s" % (KEY, stamp)
    code = run(_ssh(ctx, host, _copy_script(occupied, stamp)), input=priv + pub, check=False,
               quiet=True)
    if code != 0:
        raise Fail("copying the key to %s failed (ssh exit %d)" % (host, code))
    if not ctx.options.dry_run:
        out.info("%s: copied ~/.ssh/%s and %s.pub" % (host, KEY, KEY))
    row["state"] = "copied"
    return row


@plugin.command(help="copy ~/.ssh/id_ed25519 and its .pub to other machines over ssh")
@arg("hosts", nargs="+", metavar="HOST", help="ssh destination: a ~/.ssh/config alias or user@host")
@arg("--force", action="store_true",
     help="replace a different key on the remote (confirms; keeps a .bak copy)")
def copy(ctx: Context, args) -> int:
    for h in args.hosts:
        if not h or h.startswith("-"):
            raise UsageError("not an ssh destination: %r" % h)
    need("ssh", fix="dot apply ssh")
    priv, pub = _local_keys()
    rows, failed = [], 0
    for h in dict.fromkeys(args.hosts):
        try:
            rows.append(_copy_one(ctx, h, priv, pub, args.force))
        except Fail as e:
            if len(args.hosts) == 1:
                raise
            failed += 1
            out.error("tn: %s" % e)
            rows.append({"host": h, "state": "failed", "backup": None, "error": str(e)})
    out.result(rows)
    return 1 if failed else 0
