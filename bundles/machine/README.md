# machine

`dot apply machine` installs the `tn machine` plugin (nothing else):

    tn machine show              # Hostname, MY_MACHINE (macOS: HostName, LocalHostName, ComputerName)
    tn machine rename web1       # rename THIS machine: run it on the machine itself

On a server, ssh in and run it there (`ssh web1`, then `tn machine rename web1`). It asks first
(`--yes` answers), and sudo asks for your password once.

## What `rename` changes

**Linux**, in this order:

1. `/etc/hosts`: the `127.0.1.1` line (the Debian/Ubuntu convention) becomes `127.0.1.1 <new>`;
   without one, the old name is replaced where it appears on a loopback line, else a
   `127.0.1.1` line is added. This comes first so `sudo` can still resolve the machine's name
   (otherwise every sudo prints "unable to resolve host").
2. The hostname: `hostnamectl set-hostname` with systemd; without it (containers, WSL without
   systemd), `/etc/hostname` and `hostname <new>`.
3. **cloud-init**: on a cloud VM (`/etc/cloud/cloud.cfg` exists) cloud-init sets the hostname
   from the provider's metadata at every boot, so a rename would be undone by the next reboot.
   tn writes `/etc/cloud/cloud.cfg.d/99-tn-preserve-hostname.cfg` with `preserve_hostname: true`.

**macOS**: `scutil --set` for `HostName` (the full name), `LocalHostName` (the Bonjour
`<name>.local`, first label) and `ComputerName` (what Finder and AirDrop show).

Root-owned files are written through sudo into a temporary file beside them, then renamed.
`--dry-run` prints every command and changes nothing. `--json`:
`{"old", "new", "changed", "steps": [...]}`. The same name again changes nothing.

## Gotchas

- **Names**: letters, digits and `-`, up to 63 per label, not starting or ending with `-`. A
  FQDN (`web1.example.com`) is accepted; macOS's LocalHostName and ComputerName take its first
  label.
- **Your prompt** shows the old name until you open a new shell.
- **Tailscale keeps its old machine name**: `tailscale set --hostname=<new>` (tn prints it when
  tailscale is installed).
- **`MY_MACHINE` is not the hostname**: it is the short name tn uses in Claude/Codex session
  names (`#U1-00`), kept in `~/.config/dot/local.env`. Rename it separately if it should
  change: `tn config set machine <name>`.
- **Other machines' names for it** (`~/.ssh/config.d/hosts`, `/etc/hosts` elsewhere, DNS) are not
  touched: `tn ssh host new <name> <ip> --force` then `tn ssh copy-hosts ...` updates the ssh side.
