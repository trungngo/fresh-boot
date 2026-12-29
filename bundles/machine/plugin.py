"""tn plugin for the machine bundle: ``tn machine show`` and ``tn machine rename`` (docs/tn.md §7.9).

``rename`` changes the hostname of the machine it runs on, the way each platform expects:

* Linux: ``/etc/hosts`` first (its ``127.0.1.1`` line, the Debian/Ubuntu convention, else the old
  name where it appears), so sudo can still resolve the new name; then ``hostnamectl
  set-hostname`` (systemd) or ``/etc/hostname`` + ``hostname`` (no systemd); then, where
  cloud-init manages the machine, a drop-in with ``preserve_hostname: true`` so the next boot
  does not put the old name back.
* macOS: ``scutil --set`` for HostName, LocalHostName (the Bonjour ``.local`` name, first label)
  and ComputerName.

Everything that needs root goes through ``sudo`` (asked once by sudo itself).
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

from tn import Context, Fail, Plugin, UsageError, arg, capture, confirm, need, out, run
from tn import proc

plugin = Plugin("machine", help="this machine: show and rename its hostname")

# Module-level so the tests can point them at a temporary tree.
ROOT = Path("/")
IS_MAC = sys.platform == "darwin"

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_NAME_RE = re.compile(r"^%s(?:\.%s)*$" % (_LABEL, _LABEL))
CLOUD_DROPIN = "etc/cloud/cloud.cfg.d/99-tn-preserve-hostname.cfg"


def current_hostname() -> str:
    r = capture(["hostname"], timeout=10)
    return (r.stdout or "").strip()


def _scutil(key: str) -> str | None:
    r = capture(["scutil", "--get", key], timeout=10)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def new_hosts(text: str, old: str, new: str) -> str:
    """``/etc/hosts`` with ``new`` in place of ``old``: the ``127.0.1.1`` line becomes
    ``127.0.1.1 <new>`` (keeping a FQDN form when it had one), else ``old`` is replaced as a
    whole word on the loopback lines, else a ``127.0.1.1`` line is added after the first
    ``127.0.0.1`` line (or at the end)."""
    lines = text.splitlines()
    short_old, short_new = old.split(".")[0], new.split(".")[0]

    def swap(words):
        return [new if w == old else short_new if w == short_old else w for w in words]

    for i, line in enumerate(lines):
        words = line.split("#", 1)[0].split()
        if words and words[0] == "127.0.1.1":
            names = [n for n in swap(words[1:]) if n not in (new, short_new)]
            names = [new] + ([short_new] if short_new != new else []) + names
            lines[i] = "127.0.1.1\t" + " ".join(dict.fromkeys(names))
            return "\n".join(lines) + "\n"
    changed = False
    for i, line in enumerate(lines):
        body, hash_, comment = line.partition("#")
        words = body.split()
        if words and words[0] in ("127.0.0.1", "::1") and (old in words or short_old in words):
            lines[i] = words[0] + "\t" + " ".join(swap(words[1:])) + \
                ((" " + hash_ + comment) if hash_ else "")
            changed = True
    if not changed:
        entry = "127.0.1.1\t" + new + ((" " + short_new) if short_new != new else "")
        at = next((i + 1 for i, ln in enumerate(lines) if ln.split()[:1] == ["127.0.0.1"]),
                  len(lines))
        lines.insert(at, entry)
    return "\n".join(lines) + "\n"


def _sudo_write(path: Path, text: str, mode: str = "644") -> None:
    """Write a root-owned file through sudo: a temporary file beside it, then a rename."""
    tmp = str(path) + ".tn-new"
    script = "umask 022 && cat > %s && chmod %s %s && mv -f %s %s" % (
        shlex.quote(tmp), mode, shlex.quote(tmp), shlex.quote(tmp), shlex.quote(str(path)))
    run(["sudo", "sh", "-c", script], input=text)


def _cloud_init_managed() -> bool:
    return (ROOT / "etc/cloud/cloud.cfg").is_file()


def _systemd() -> bool:
    return (ROOT / "run/systemd/system").is_dir() and proc.which("hostnamectl") is not None


def _rename_linux(ctx: Context, old: str, new: str) -> list:
    done = []
    hosts = ROOT / "etc/hosts"
    text = hosts.read_text(encoding="utf-8") if hosts.is_file() else ""
    updated = new_hosts(text, old, new)
    if updated != text:
        _sudo_write(hosts, updated)
        done.append("/etc/hosts")
    if _systemd():
        run(["sudo", "hostnamectl", "set-hostname", new])
        done.append("hostnamectl set-hostname")
    else:
        _sudo_write(ROOT / "etc/hostname", new + "\n")
        run(["sudo", "hostname", new])
        done += ["/etc/hostname", "hostname"]
    if _cloud_init_managed():
        dropin = ROOT / CLOUD_DROPIN
        body = ("# Written by tn machine rename: keep the hostname set on this machine instead\n"
                "# of the one cloud-init takes from the provider's metadata at each boot.\n"
                "preserve_hostname: true\n")
        if not (dropin.is_file() and dropin.read_text(encoding="utf-8") == body):
            run(["sudo", "mkdir", "-p", str(dropin.parent)])
            _sudo_write(dropin, body)
            done.append("/" + CLOUD_DROPIN)
    return done


def _rename_mac(ctx: Context, new: str) -> list:
    short = new.split(".")[0]
    for key, value in (("HostName", new), ("LocalHostName", short), ("ComputerName", short)):
        run(["sudo", "scutil", "--set", key, value])
    return ["scutil HostName", "scutil LocalHostName", "scutil ComputerName"]


@plugin.command(help="the hostname (and on macOS its other names)")
def show(ctx: Context, args) -> int:
    obj = {"hostname": current_hostname(), "machine": ctx.machine}
    fields = [("hostname", "Hostname"), ("machine", "MY_MACHINE")]
    if IS_MAC:
        obj.update({"scutil_hostname": _scutil("HostName"),
                    "localhostname": _scutil("LocalHostName"),
                    "computername": _scutil("ComputerName")})
        fields += [("scutil_hostname", "HostName"), ("localhostname", "LocalHostName"),
                   ("computername", "ComputerName")]
    out.record(obj, fields)
    return 0


@plugin.command(help="rename this machine (its hostname), here, on this machine")
@arg("name", help="the new hostname (letters, digits, -; a FQDN like web1.example.com is fine)")
def rename(ctx: Context, args) -> int:
    new = args.name
    if not _NAME_RE.match(new) or len(new) > 253:
        raise UsageError("not a valid hostname: %r (letters, digits and -, up to 63 per label, "
                         "not starting or ending with -)" % new)
    need("sudo", fix="install sudo, or run as root with sudo available")
    old = current_hostname()
    if old == new:
        out.info("this machine is already named %s" % new)
        out.result({"old": old, "new": new, "changed": False, "steps": []})
        return 0
    if not confirm("rename this machine from %s to %s?" % (old or "?", new)):
        raise Fail("not renamed")
    steps = _rename_mac(ctx, new) if IS_MAC else _rename_linux(ctx, old, new)
    if not ctx.options.dry_run:
        out.info("renamed %s -> %s" % (old, new))
        out.hint("open a new shell to see it in the prompt")
        if proc.which("tailscale"):
            out.hint("Tailscale keeps its old machine name: tailscale set --hostname=%s"
                     % new.split(".")[0])
        if ctx.machine:
            out.hint("tn session names use MY_MACHINE (%s), not the hostname; change it with: "
                     "tn config set machine <name>" % ctx.machine)
    out.result({"old": old, "new": new, "changed": True, "steps": steps})
    return 0
