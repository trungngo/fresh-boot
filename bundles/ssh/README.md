# ssh

`dot apply ssh` installs the OpenSSH client (apt `openssh-client`; macOS ships it) and the
`tn ssh` plugin:

| command | what it does | like |
|---|---|---|
| `tn ssh host new NAME ADDRESS [-u USER] [-p PORT] [-i KEY]` | **names a server**: `ssh NAME` then reaches ADDRESS (an IP or hostname) | a `Host` block in `~/.ssh/config` |
| `tn ssh host ls`, `tn ssh host rm NAME` | lists / forgets those names | |
| `tn ssh copy-hosts HOST...` | **copies your server names** to other machines, so `ssh web1` works there too | |
| `tn ssh copy-config HOST...` | **copies your whole ssh config** (`~/.ssh/config` and `~/.ssh/config.d/`) to other machines | |
| `tn ssh change-key SERVER [--on HOST...]` | SERVER's **host key changed** (reinstall, rebuilt VM, reused IP): forgets the old key here (and on `--on` machines), shows the new fingerprint, trusts it after you confirm | `ssh-keygen -R` + `ssh-keyscan` |
| `tn ssh copy-id HOST... [-i KEY]` | **authorizes** your public key on each HOST: appends it to the remote `~/.ssh/authorized_keys`, so you can log in there with your key | `ssh-copy-id` |
| `tn ssh copy-key HOST... [--force]` | **copies your key pair** (`~/.ssh/id_ed25519` and `.pub`) into each HOST's `~/.ssh`, so that machine *is* you (to GitHub, GitLab, other hosts) | `scp` of your keys, done safely |

Usually `copy-id` first (so you can log in without a password), then `copy-key` if that machine
should use the same identity. HOST is anything `ssh` accepts: a `~/.ssh/config` alias or
`user@host`.

## Server names: `tn ssh host` and `tn ssh copy-hosts`

    tn ssh host new web1 203.0.113.10 -u deploy      # then: ssh web1, tn ssh copy-id web1
    tn ssh host new db 2001:db8::5 -p 2222 -i ~/.ssh/db_key
    tn ssh copy-hosts laptop server2                 # the same names on those machines

The names live in **`~/.ssh/config.d/hosts`** (0600), a file tn owns and rewrites; `~/.ssh/config`
gets one line at its top, `Include config.d/*`, and is otherwise never touched. Options you add
by hand to a block in the hosts file (`ForwardAgent yes`) survive `host new --force`.

`copy-hosts` sends that file in one connection; on the remote it is written 0600, an older,
different copy is kept as `hosts.bak-<stamp>`, and the same Include line is put at the top of its
`~/.ssh/config`. The file is meant to be **the same everywhere**: add names on one machine and copy
them out (a name added on the remote alone is replaced, though kept in the `.bak`). Running it
again with nothing new changes nothing.

`copy-config` copies **everything**: `~/.ssh/config` and every file in `~/.ssh/config.d/`
(`hosts` included), in one connection. Only files that differ are replaced, each kept first as
`<name>.bak-<stamp>`; remote files you do not have are left alone. Use it when the other machine
should have exactly your ssh setup; `copy-hosts` when it keeps its own `~/.ssh/config` and only
needs your server names. Keys named by `IdentityFile` are not copied (`copy-key` copies
`id_ed25519`), and a path written as `/Users/alex/...` will not exist on a Linux machine: tn warns,
write it as `~/...`.

Server addresses are personal data: they live only in that file, never in this repository.

## `tn ssh change-key`: "REMOTE HOST IDENTIFICATION HAS CHANGED"

When a server is reinstalled or rebuilt (or its IP now belongs to another machine) it shows ssh
a new host key, and every machine that saved the old one refuses to connect:

    tn ssh change-key web1                      # fix it here
    tn ssh change-key web1 --on laptop server2  # and on the machines that also ssh to web1

It removes every saved entry for the server, under its name, its address and `[host]:port`
(hashed entries too: `ssh-keygen -R` finds them, and keeps `known_hosts.old`). Then it reads the
new key with `ssh-keyscan`, prints its fingerprint and asks before trusting it. `--on` machines
get the same cleanup and the key you approved. `--forget-only` skips the new key: ssh then asks
about it on the next connect.

**Check the fingerprint** before saying yes, on the server itself (its console, or a provider's
web console): `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. This warning is also what a
man-in-the-middle looks like; a key you did not expect to change is a reason to stop.

## `tn ssh copy-id`

1. The key is `-i KEY` (a `.pub`, or a private key with its `.pub` beside it), else the first
   of `~/.ssh/id_ed25519.pub`, `id_ecdsa.pub`, `id_rsa.pub`.
2. **One** ssh connection, so a password is asked once: the key line goes over stdin, `~/.ssh`
   is created 0700, and the line is appended to `authorized_keys` (0600) unless the same key is
   already there (options before it and the comment do not count): `same`, nothing written.

No `ssh-copy-id` needed, and running it twice changes nothing.

## `tn ssh copy-key`

1. Checks the local pair: an OpenSSH private key and one `ssh-ed25519` public key line.
2. One ssh connection asks the remote what it has. When it already has this key (same type and
   key; the comment does not count), nothing is written: `same`.
3. A second connection writes both files. The keys go over **ssh's stdin**, never in a command
   line (`ps` shows command lines), into 0600 temporary files renamed into place: `~/.ssh` 0700,
   `id_ed25519` 0600, `id_ed25519.pub` 0644.

A **different** key already on the remote is never replaced silently: exit 1, unless `--force`,
which asks first (`--yes` answers) and keeps the old files as `id_ed25519.bak-<stamp>` and
`id_ed25519.pub.bak-<stamp>`.

## Both

`--json` gives one row per host (`copy-id`: `{"host", "key", "state": "added"|"same"|"failed"}`;
`copy-key`: `{"host", "state": "copied"|"same"|"failed", "backup"}`, plus `"error"` on a failed
row) and runs ssh with `BatchMode=yes`: no password prompt, so it needs key or agent auth
(`copy-id` to a password-only host is a job for the terminal). `--dry-run` only looks. With
several hosts each is reported, and the exit is 1 if any failed.

## Gotchas

- **The remote must be Unix** (Linux or macOS): the remote side is a POSIX `sh` script.
- **A symlinked `~/.ssh/config`** (a dotfiles checkout) is never written, locally or remotely:
  tn says which line to add (`Include config.d/*`, at the top: below a `Host` block it would
  apply only to that host).
- **`copy-key` makes two connections per host**: with password authentication ssh asks twice.
  Run `copy-id` first and it asks none.
- **`copy-key` does not authorize anything** and `copy-id` copies no private key: they are
  separate on purpose.
- **A copied key is a shared key.** The repository's default (`CLAUDE.md`, "Clean-machine
  assumptions") is a key per machine, registered with `gh ssh-key add` / `glab ssh-key add`:
  one lost machine is then one key to revoke. With a copied key, losing any machine means
  replacing the key everywhere it is registered. Protect it with a passphrase.
- `copy-key` copies only `id_ed25519`: an RSA or ECDSA key pair is not copied.
