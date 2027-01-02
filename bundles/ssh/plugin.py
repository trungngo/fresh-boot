"""tn plugin for the ssh bundle (docs/tn.md §7.8): ``tn ssh copy-id``, ``copy-key``, ``host
new|ls|rm``, ``copy-hosts``, ``copy-config`` and ``change-key``.

``host`` names servers (``web1`` -> 203.0.113.10) in a file tn owns, ``~/.ssh/config.d/hosts``,
included from ``~/.ssh/config`` by one ``Include config.d/*`` line; ``copy-hosts`` copies that
file to other machines. A hand-written ``~/.ssh/config`` is never rewritten, only given the
Include line (and not at all when it is a symlink).

``copy-id`` authorizes this machine's public key on other machines (ssh-copy-id: appends it to
the remote ``~/.ssh/authorized_keys``). ``copy-key`` copies this machine's key pair,
``~/.ssh/id_ed25519`` and ``id_ed25519.pub``, to other machines.
The private key travels on ssh's stdin, never in an argv (``ps`` shows argvs), and lands through
a 0600 temporary file renamed into place. A different key already on the remote is never
overwritten without ``--force``, which keeps a ``.bak-<stamp>`` copy of it first.

The remote must be Unix (Linux or macOS): the remote side is a POSIX ``sh`` script.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import shlex
import time
from pathlib import Path

from tn import (Context, Fail, Plugin, UsageError, arg, capture, clock, confirm, fs, need, out,
                run)
from tn.output import home_short

plugin = Plugin("ssh", help="ssh keys: authorize your key on other machines, or copy it there")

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
                       hint="replace it (a .bak copy is kept): tn ssh copy-key %s --force" % host)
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


def _check_hosts(hosts: list) -> None:
    for h in hosts:
        if not h or h.startswith("-"):
            raise UsageError("not an ssh destination: %r" % h)


def _each(hosts: list, one, failed_row: dict) -> int:
    """``one(host) -> row`` for each host. One host: its Fail propagates. Several: a failure
    becomes its row (``failed_row`` + error) and the exit is 1."""
    rows, failed = [], 0
    for h in dict.fromkeys(hosts):
        try:
            rows.append(one(h))
        except Fail as e:
            if len(hosts) == 1:
                raise
            failed += 1
            out.error("tn: %s" % e)
            rows.append({"host": h, **failed_row, "error": str(e)})
    out.result(rows)
    return 1 if failed else 0


HOSTS_HELP = "ssh destination: a ~/.ssh/config alias or user@host"


@plugin.command(name="copy-key",
                help="copy your key pair (~/.ssh/id_ed25519 and .pub) to other machines")
@arg("hosts", nargs="+", metavar="HOST", complete="ssh-host", help=HOSTS_HELP)
@arg("--force", action="store_true",
     help="replace a different key on the remote (confirms; keeps a .bak copy)")
def copy_key(ctx: Context, args) -> int:
    _check_hosts(args.hosts)
    need("ssh", fix="dot apply ssh")
    priv, pub = _local_keys()
    return _each(args.hosts, lambda h: _copy_one(ctx, h, priv, pub, args.force),
                 {"state": "failed", "backup": None})


# == copy-id ================================================================================

PRESENT = 10        # the remote script's exit when the key is already authorized

# stdin: one public key line. Finds it by type and key (options before them and the comment do
# not count), else appends it on a line of its own. Exits PRESENT when it was there; with
# CHECK=1 only looks (``--dry-run``).
_AUTH = r"""set -e
set -f
umask 077
read -r line
set -- $line
t=$1 k=$2
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh" 2>/dev/null || true
f="$HOME/.ssh/authorized_keys"
if [ -f "$f" ] && awk -v t="$t" -v k="$k" '{ for (i = 1; i < NF; i++) if ($i == t && $(i+1) == k) found = 1 } END { exit !found }' "$f"; then
  exit %d
fi
[ "$CHECK" = 1 ] && exit 0
if [ -s "$f" ] && [ -n "$(tail -c 1 "$f")" ]; then echo >> "$f"; fi
printf '%%s
' "$line" >> "$f"
chmod 600 "$f"
""" % PRESENT

_PUB_RE = re.compile(r"^(ssh-[a-z0-9-]+|ecdsa-sha2-[a-z0-9-]+|sk-[a-z0-9@.-]+) [A-Za-z0-9+/=]+( .*)?$")


def _public_key(given: str | None) -> tuple[str, str]:
    """``(shown path, key line)``: ``-i`` (a .pub, or a private key with a .pub beside it),
    else the first of id_ed25519.pub, id_ecdsa.pub, id_rsa.pub in ~/.ssh."""
    if given:
        p = Path(os.path.expanduser(given))
        if p.suffix != ".pub" and Path(str(p) + ".pub").is_file():
            p = Path(str(p) + ".pub")
        cands = [p]
    else:
        d = Path.home() / ".ssh"
        cands = [d / n for n in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub")]
    for p in cands:
        if p.is_file():
            line = p.read_text(encoding="utf-8").strip()
            if "\n" in line or not _PUB_RE.match(line):
                raise Fail("%s is not one ssh public key line" % home_short(p))
            return home_short(p), line
    if given:
        raise Fail("no such public key: %s" % given)
    raise Fail("no public key in ~/.ssh (id_ed25519.pub, id_ecdsa.pub, id_rsa.pub)",
               hint="create one with: ssh-keygen -t ed25519")


def _auth_one(ctx: Context, host: str, shown: str, line: str) -> dict:
    row = {"host": host, "key": shown, "state": None}
    if ctx.options.dry_run:
        r = capture(_ssh(ctx, host, "CHECK=1; " + _AUTH), input=line + "\n", timeout=60)
        if r.returncode == PRESENT:
            row["state"] = "same"
            return row
        if r.returncode != 0:
            raise Fail("cannot reach %s over ssh (exit %d)" % (host, r.returncode))
    code = run(_ssh(ctx, host, _AUTH), input=line + "\n", check=False, quiet=True)
    if code == PRESENT:
        out.info("%s: %s is already authorized" % (host, shown))
        row["state"] = "same"
    elif code != 0:
        raise Fail("authorizing %s on %s failed (ssh exit %d)" % (shown, host, code))
    else:
        if not ctx.options.dry_run:
            out.info("%s: authorized %s (try: ssh %s)" % (host, shown, host))
        row["state"] = "added"
    return row


@plugin.command(name="copy-id",
                help="authorize your public key on other machines (append to authorized_keys)")
@arg("hosts", nargs="+", metavar="HOST", complete="ssh-host", help=HOSTS_HELP)
@arg("-i", dest="identity", metavar="KEY", complete="file",
     help="the public key (or its private key) to authorize (default: ~/.ssh/id_ed25519.pub)")
def copy_id(ctx: Context, args) -> int:
    _check_hosts(args.hosts)
    need("ssh", fix="dot apply ssh")
    shown, line = _public_key(args.identity)
    return _each(args.hosts, lambda h: _auth_one(ctx, h, shown, line),
                 {"key": shown, "state": "failed"})


# == host: names for servers ================================================================

HEADER = ("# Managed by `tn ssh host new|rm`; copied to other machines by `tn ssh copy-hosts`.\n"
          "# ~/.ssh/config includes it with: Include config.d/*\n")
INCLUDE = "Include config.d/*"
_INCLUDE_RE = re.compile(r"(?im)^[ \t]*Include[ \t]+\S*config\.d/")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ADDR_RE = re.compile(r"^[A-Za-z0-9.:%\[\]-]+$")
_USER_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]*$")
# Options tn writes, in this order; anything else in a block is kept as written.
_KEYS = (("address", "HostName"), ("user", "User"), ("port", "Port"), ("identity", "IdentityFile"))


def hosts_file() -> Path:
    return Path.home() / ".ssh" / "config.d" / "hosts"


def read_hosts() -> list:
    """The entries of ~/.ssh/config.d/hosts: ``{name, address, user, port, identity, extra}``."""
    try:
        text = hosts_file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    rows, cur = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word, _, value = line.partition(" ")
        value = value.strip()
        if word.lower() == "host":
            cur = {"name": value, "address": None, "user": None, "port": None,
                   "identity": None, "extra": []}
            rows.append(cur)
            continue
        if cur is None:
            continue
        for key, opt in _KEYS:
            if word.lower() == opt.lower():
                cur[key] = int(value) if key == "port" and value.isdigit() else value
                break
        else:
            cur["extra"].append(line)
    return rows


def _render(rows: list) -> str:
    blocks = []
    for r in rows:
        lines = ["Host %s" % r["name"]]
        lines += ["  %s %s" % (opt, r[key]) for key, opt in _KEYS if r.get(key) is not None]
        lines += ["  " + e for e in r.get("extra") or []]
        blocks.append("\n".join(lines))
    return HEADER + "".join("\n" + b + "\n" for b in blocks)


def _public(r: dict) -> dict:
    return {k: r.get(k) for k in ("name", "address", "user", "port", "identity")}


def ensure_include(ctx: Context) -> bool:
    """Put ``Include config.d/*`` at the top of ~/.ssh/config (Host blocks above it would scope
    it). True when it is there now. A symlinked config (a dotfiles checkout) is left alone."""
    cfg = Path.home() / ".ssh" / "config"
    text = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    if _INCLUDE_RE.search(text):
        return True
    if cfg.is_symlink():
        out.warn("~/.ssh/config is a link: add this line at its top yourself: %s" % INCLUDE)
        return False
    fs.mkdir(cfg.parent, mode=0o700)
    fs.write_text(cfg, INCLUDE + "\n" + ("\n" + text if text else ""),
                  mode=None if cfg.exists() else 0o600)
    if not ctx.options.dry_run:
        out.info("added '%s' to the top of ~/.ssh/config" % INCLUDE)
    return True


def _check(regex, value, what: str):
    if value is not None and not regex.match(str(value)):
        raise UsageError("not a valid %s: %r" % (what, value))


@plugin.command(name="host new",
                help="name a server: NAME -> ADDRESS (an IP or hostname) in ~/.ssh/config.d/hosts")
@arg("name", help="the name to ssh to (letters, digits, . _ -)")
@arg("address", help="IP address or hostname")
@arg("-u", "--user", metavar="USER", help="login user")
@arg("-p", "--port", type=int, metavar="PORT", help="ssh port (default 22)")
@arg("-i", dest="identity", metavar="KEY", complete="file", help="IdentityFile (a private key)")
@arg("--force", action="store_true", help="replace an existing entry of that name")
def host_new(ctx: Context, args) -> int:
    _check(_NAME_RE, args.name, "host name")
    _check(_ADDR_RE, args.address, "address")
    _check(_USER_RE, args.user, "user name")
    if args.port is not None and not 0 < args.port < 65536:
        raise UsageError("not a valid port: %d" % args.port)
    if args.identity is not None and (not args.identity.strip() or any(c.isspace() for c in args.identity)):
        raise UsageError("an identity file path cannot contain spaces: %r" % args.identity)
    new = {"name": args.name, "address": args.address, "user": args.user, "port": args.port,
           "identity": args.identity, "extra": []}
    rows = read_hosts()
    old = next((r for r in rows if r["name"] == args.name), None)
    state = "added"
    if old is not None:
        if _public(old) == _public(new):
            state = "same"
        elif not args.force:
            raise Fail("%s is already %s" % (args.name, _describe(old)),
                       hint="replace it: tn ssh host new %s %s --force" % (args.name, args.address))
        else:
            state = "updated"
            new["extra"] = old["extra"]
            rows[rows.index(old)] = new
    else:
        rows.append(new)
    if state != "same":
        fs.mkdir(hosts_file().parent, mode=0o700)
        fs.write_text(hosts_file(), _render(rows), mode=0o600)
    included = ensure_include(ctx)
    if not ctx.options.dry_run:
        out.info("%s: %s %s (try: ssh %s)" % (args.name, state, _describe(new), args.name))
    out.result({**_public(new), "state": state, "file": "~/.ssh/config.d/hosts",
                "included": included})
    return 0


def _describe(r: dict) -> str:
    who = ("%s@" % r["user"]) if r.get("user") else ""
    port = (":%s" % r["port"]) if r.get("port") else ""
    return "-> %s%s%s" % (who, r.get("address") or "?", port)


@plugin.command(name="host ls", help="the servers named in ~/.ssh/config.d/hosts")
def host_ls(ctx: Context, args) -> int:
    out.records([_public(r) for r in read_hosts()],
                [("name", "NAME"), ("address", "ADDRESS"), ("user", "USER"), ("port", "PORT"),
                 ("identity", "IDENTITY")],
                empty="No hosts named yet. Add one: tn ssh host new <name> <ip-or-hostname>")
    return 0


@plugin.command(name="host rm", help="forget a server name (asks first)")
@arg("name", complete="ssh-host", help="the name to remove")
def host_rm(ctx: Context, args) -> int:
    rows = read_hosts()
    old = next((r for r in rows if r["name"] == args.name), None)
    if old is None:
        raise UsageError("no host named %r in ~/.ssh/config.d/hosts" % args.name,
                         choices=[r["name"] for r in rows])
    if not confirm("remove %s %s?" % (args.name, _describe(old))):
        raise Fail("not removed")
    rows.remove(old)
    fs.write_text(hosts_file(), _render(rows), mode=0o600)
    if not ctx.options.dry_run:
        out.info("removed %s" % args.name)
    out.result({**_public(old), "removed": True})
    return 0


# == copy-hosts =============================================================================

# stdin: the hosts file. Exits PRESENT when the remote already has it and the Include line;
# with CHECK=1 only looks. A different remote file is kept as hosts.bak-STAMP. Exit 11: the
# file was written but the remote ~/.ssh/config is a symlink, so the Include line was not added.
_HOSTS_SCRIPT = r"""set -e
umask 077
mkdir -p "$HOME/.ssh/config.d"
chmod 700 "$HOME/.ssh" "$HOME/.ssh/config.d" 2>/dev/null || true
cd "$HOME/.ssh"
trap 'rm -f config.d/hosts.tn-new config.tn-new' EXIT
cat > config.d/hosts.tn-new
same=0
if [ -f config.d/hosts ] && cmp -s config.d/hosts.tn-new config.d/hosts; then same=1; fi
inc=0
if [ -f config ] && grep -Eiq '^[[:space:]]*Include[[:space:]]+[^[:space:]]*config\.d/' config; then inc=1; fi
if [ "$same" = 1 ] && [ "$inc" = 1 ]; then exit %(present)d; fi
[ "$CHECK" = 1 ] && exit 0
if [ "$same" = 0 ]; then
  if [ -f config.d/hosts ]; then cp -p config.d/hosts config.d/hosts.bak-%(stamp)s; fi
  chmod 600 config.d/hosts.tn-new
  mv -f config.d/hosts.tn-new config.d/hosts
fi
if [ "$inc" = 0 ]; then
  if [ -L config ]; then exit 11; fi
  { echo '%(include)s'; if [ -s config ]; then echo; cat config; fi; } > config.tn-new
  chmod 600 config.tn-new
  mv -f config.tn-new config
fi
"""


def _hosts_one(ctx: Context, host: str, text: str, stamp: str) -> dict:
    row = {"host": host, "state": None}
    script = _HOSTS_SCRIPT % {"present": PRESENT, "stamp": stamp, "include": INCLUDE}
    if ctx.options.dry_run:
        r = capture(_ssh(ctx, host, "CHECK=1; " + script), input=text, timeout=60)
        if r.returncode == PRESENT:
            row["state"] = "same"
            return row
        if r.returncode != 0:
            raise Fail("cannot reach %s over ssh (exit %d)" % (host, r.returncode))
    code = run(_ssh(ctx, host, script), input=text, check=False, quiet=True)
    if code == PRESENT:
        out.info("%s: already has these hosts" % host)
        row["state"] = "same"
        return row
    if code == 11:
        raise Fail("%s: hosts copied, but its ~/.ssh/config is a link: add '%s' at its top"
                   % (host, INCLUDE))
    if code != 0:
        raise Fail("copying the hosts to %s failed (ssh exit %d)" % (host, code))
    if not ctx.options.dry_run:
        out.info("%s: copied ~/.ssh/config.d/hosts" % host)
    row["state"] = "copied"
    return row


@plugin.command(name="copy-hosts",
                help="copy your server names (~/.ssh/config.d/hosts) to other machines")
@arg("hosts", nargs="+", metavar="HOST", complete="ssh-host", help=HOSTS_HELP)
def copy_hosts(ctx: Context, args) -> int:
    _check_hosts(args.hosts)
    need("ssh", fix="dot apply ssh")
    if not read_hosts():
        raise Fail("no hosts named yet in ~/.ssh/config.d/hosts",
                   hint="add one: tn ssh host new <name> <ip-or-hostname>")
    text = hosts_file().read_text(encoding="utf-8")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock.now()))
    return _each(args.hosts, lambda h: _hosts_one(ctx, h, text, stamp), {"state": "failed"})


# == copy-config ============================================================================

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def config_files() -> list:
    """``(name, text)`` of ~/.ssh/config and every plain file in ~/.ssh/config.d (``.bak-``
    copies and hidden files left out), names relative to ~/.ssh."""
    d = Path.home() / ".ssh"
    found = []
    if (d / "config").is_file():
        found.append(("config", (d / "config").read_text(encoding="utf-8")))
    sub = d / "config.d"
    if sub.is_dir():
        for p in sorted(sub.iterdir()):
            if p.is_file() and _SAFE_NAME.match(p.name) and ".bak-" not in p.name:
                found.append(("config.d/" + p.name, p.read_text(encoding="utf-8")))
    return found


def _config_script(names: list, boundary: str, stamp: str) -> str:
    """stdin: each file after a ``<boundary> <name>`` line. Unpacked into a temp directory,
    compared with what is there, and only the changed files moved in (the old ones kept as
    ``<name>.bak-<stamp>``). Exits PRESENT when nothing differs; 11 when the remote
    ~/.ssh/config is a symlink (nothing written)."""
    q = " ".join(shlex.quote(n) for n in names)
    return r"""set -e
umask 077
mkdir -p "$HOME/.ssh/config.d"
chmod 700 "$HOME/.ssh" "$HOME/.ssh/config.d" 2>/dev/null || true
cd "$HOME/.ssh"
n=.tn-config-new
rm -rf "$n"
mkdir -p "$n/config.d"
trap 'rm -rf "$n"' EXIT
awk -v b=%(b)s -v d="$n" 'index($0, b " ") == 1 { f = d "/" substr($0, length(b) + 2); printf "" > f; next } f != "" { print > f }'
changed=
for f in %(names)s; do
  if ! cmp -s "$n/$f" "$f" 2>/dev/null; then changed="$changed $f"; fi
done
[ -z "$changed" ] && exit %(present)d
[ "$CHECK" = 1 ] && exit 0
case " $changed " in *" config "*) if [ -L config ]; then exit 11; fi ;; esac
for f in $changed; do
  if [ -f "$f" ]; then cp -p "$f" "$f.bak-%(stamp)s"; echo "kept the old ~/.ssh/$f as $f.bak-%(stamp)s" >&2; fi
  chmod 600 "$n/$f"
  mv -f "$n/$f" "$f"
done
""" % {"b": boundary, "names": q, "present": PRESENT, "stamp": stamp}


def _config_one(ctx: Context, host: str, payload: str, script: str) -> dict:
    row = {"host": host, "state": None}
    if ctx.options.dry_run:
        r = capture(_ssh(ctx, host, "CHECK=1; " + script), input=payload, timeout=60)
        if r.returncode == PRESENT:
            row["state"] = "same"
            return row
        if r.returncode != 0:
            raise Fail("cannot reach %s over ssh (exit %d)" % (host, r.returncode))
    code = run(_ssh(ctx, host, script), input=payload, check=False, quiet=True)
    if code == PRESENT:
        out.info("%s: already has this ssh config" % host)
        row["state"] = "same"
        return row
    if code == 11:
        raise Fail("%s: its ~/.ssh/config is a symlink; not replaced" % host)
    if code != 0:
        raise Fail("copying the ssh config to %s failed (ssh exit %d)" % (host, code))
    if not ctx.options.dry_run:
        out.info("%s: copied the ssh config" % host)
    row["state"] = "copied"
    return row


@plugin.command(name="copy-config",
                help="copy your ssh config (~/.ssh/config and config.d/) to other machines")
@arg("hosts", nargs="+", metavar="HOST", complete="ssh-host", help=HOSTS_HELP)
def copy_config(ctx: Context, args) -> int:
    _check_hosts(args.hosts)
    need("ssh", fix="dot apply ssh")
    files = config_files()
    if not files:
        raise Fail("no ~/.ssh/config to copy",
                   hint="name a server first: tn ssh host new <name> <ip-or-hostname>")
    home = str(Path.home()).rstrip("/") + "/"
    for name, text in files:
        if home in text:
            out.warn("~/.ssh/%s names paths under %s, which may not exist on the other machine; "
                     "write them as ~/..." % (name, home.rstrip("/")))
    boundary = "--tn-file-%s--" % secrets.token_hex(8)
    payload = "".join("%s %s\n%s" % (boundary, n, t if t.endswith("\n") or not t else t + "\n")
                      for n, t in files)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock.now()))
    script = _config_script([n for n, _ in files], boundary, stamp)
    return _each(args.hosts, lambda h: _config_one(ctx, h, payload, script), {"state": "failed"})


# == change-key: a server's host key changed ===============================================


def ssh_settings(server: str) -> dict:
    """``ssh -G SERVER``: the settings ssh would use (config applied), keys lowercased."""
    r = capture(["ssh", "-G", "--", server], timeout=20)
    if r.returncode != 0:
        raise Fail("ssh cannot resolve %s: %s" % (server, (r.stderr or "").strip()
                                                    or "ssh -G exited %d" % r.returncode))
    conf = {}
    for line in r.stdout.splitlines():
        key, _, value = line.partition(" ")
        conf.setdefault(key.lower(), value.strip())
    return conf


def known_names(server: str, conf: dict) -> list:
    """The names a known_hosts entry for SERVER is stored under: its HostKeyAlias when set,
    else the name typed and the address it resolves to, as ``[name]:port`` off port 22."""
    port = conf.get("port") or "22"
    alias = conf.get("hostkeyalias")
    typed = server.rsplit("@", 1)[-1]
    raw = [alias] if alias and alias != "none" else [typed, conf.get("hostname") or typed]
    fmt = (lambda n: n) if port == "22" else (lambda n: "[%s]:%s" % (n, port))
    return list(dict.fromkeys(fmt(n) for n in raw if n))


def _hashed(name: str) -> str:
    salt = secrets.token_bytes(20)
    mac = hmac.new(salt, name.encode(), hashlib.sha1).digest()
    return "|1|%s|%s" % (base64.b64encode(salt).decode(), base64.b64encode(mac).decode())


def _known_file(conf: dict) -> Path:
    first = (conf.get("userknownhostsfile") or "~/.ssh/known_hosts").split()[0]
    return Path(os.path.expanduser(first))


# stdin: the new known_hosts lines (empty: only forget). Removes every entry for the names (hashed ones included:
# ssh-keygen -R finds those), then appends the lines. Exit 3: no ssh-keygen there.
_FORGET = r"""set -e
umask 077
command -v ssh-keygen >/dev/null 2>&1 || exit 3
mkdir -p "$HOME/.ssh"
f="$HOME/.ssh/known_hosts"
touch "$f"
for n in %(names)s; do ssh-keygen -R "$n" -f "$f" </dev/null >/dev/null 2>&1 || true; done
cat >> "$f"
chmod 600 "$f"
"""


@plugin.command(name="change-key",
                help="a server's host key changed: forget the old one here (and --on others), "
                     "trust the new one")
@arg("server", complete="ssh-host", help="the server whose host key changed (name or address)")
@arg("--on", nargs="+", default=[], metavar="HOST", complete="ssh-host",
     help="also fix the known_hosts of these machines (over ssh)")
@arg("--forget-only", action="store_true",
     help="only remove the old entries; ssh asks about the new key on the next connect")
def change_key(ctx: Context, args) -> int:
    _check_hosts([args.server] + args.on)
    need("ssh", fix="dot apply ssh")
    keygen = need("ssh-keygen", fix="dot apply ssh")
    conf = ssh_settings(args.server)
    names = known_names(args.server, conf)
    host, port = conf.get("hostname") or args.server, conf.get("port") or "22"
    result = {"server": args.server, "names": names, "fingerprints": [], "trusted": False,
              "on": []}

    lines = ""
    if not args.forget_only:
        need("ssh-keyscan", fix="dot apply ssh")
        scan = capture(["ssh-keyscan", "-T", "10", "-p", port, "-t", "ed25519,ecdsa,rsa", host],
                       timeout=60)
        keys = [ln.split(None, 1)[1] for ln in scan.stdout.splitlines()
                if ln.strip() and not ln.startswith("#") and len(ln.split()) >= 3]
        if not keys:
            raise Fail("could not read the host key of %s (port %s)%s" % (
                host, port, ": " + scan.stderr.strip().splitlines()[-1] if scan.stderr.strip()
                else ""), hint="only forget the old one: tn ssh change-key %s --forget-only"
                % args.server)
        fp = capture([keygen, "-l", "-f", "-"], input="".join("%s %s\n" % (host, k) for k in keys))
        result["fingerprints"] = [ln.strip() for ln in fp.stdout.splitlines() if ln.strip()]
        for f in result["fingerprints"]:
            out.info("new host key of %s: %s" % (args.server, f))
        out.info("check it on the server (its console, not over this connection): "
                 "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub")
        lines = "".join("%s %s\n" % (",".join(names), k) for k in keys)

    # This machine.
    kh = _known_file(conf)
    for n in names:
        run([keygen, "-R", n, "-f", str(kh)], check=False, quiet=True)
    if not ctx.options.dry_run:
        out.info("forgot the old key of %s in %s" % (", ".join(names), home_short(kh)))
    if lines and confirm("trust the new key for %s?" % args.server):
        if conf.get("hashknownhosts") == "yes":
            local = "".join("%s %s\n" % (_hashed(n), k) for n in names for k in
                            (ln.split(None, 1)[1].rstrip("\n") for ln in lines.splitlines()))
        else:
            local = lines
        fs.append_text(kh, local)
        result["trusted"] = True
        if not ctx.options.dry_run:
            out.info("trusted the new key: ssh %s" % args.server)
    elif lines:
        lines = ""                  # declined: the other machines only forget, too
        out.info("not trusted: ssh will ask about the new key on the next connect")

    # Other machines.
    script = _FORGET % {"names": " ".join(shlex.quote(n) for n in names)}
    failed = 0
    for h in dict.fromkeys(args.on):
        code = run(_ssh(ctx, h, script), input=lines, check=False, quiet=True)
        if code == 0:
            if not ctx.options.dry_run:
                out.info("%s: fixed its known_hosts for %s" % (h, args.server))
            result["on"].append({"host": h, "state": "fixed"})
        else:
            failed += 1
            why = "no ssh-keygen there" if code == 3 else "ssh exit %d" % code
            out.error("tn: %s: could not fix its known_hosts (%s)" % (h, why))
            result["on"].append({"host": h, "state": "failed", "error": why})
    out.result(result)
    return 1 if failed else 0


@plugin.completer("ssh-host")
def _c_host(ctx, prefix):
    names = {r["name"] for r in read_hosts()}
    try:
        for line in (Path.home() / ".ssh" / "config").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) > 1 and parts[0].lower() == "host":
                names.update(n for n in parts[1:] if not any(c in n for c in "*?!"))
    except OSError:
        pass
    return sorted(n for n in names if n.startswith(prefix))
