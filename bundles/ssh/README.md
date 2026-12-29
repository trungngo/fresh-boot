# ssh

`dot apply ssh` installs the OpenSSH client (apt `openssh-client`; macOS ships it) and the
`tn ssh` plugin.

    tn ssh copy HOST [HOST...] [--force]

copies this machine's `~/.ssh/id_ed25519` and `~/.ssh/id_ed25519.pub` to each HOST (a
`~/.ssh/config` alias or `user@host`, anything `ssh` accepts), into the remote's `~/.ssh`.

## How it copies

1. Checks the local pair: an OpenSSH private key and one `ssh-ed25519` public key line.
2. One ssh connection asks the remote what it has. When it already has this key (same
   type and key; the comment does not count), nothing is written: `same`.
3. A second connection writes both files. The keys go over **ssh's stdin**, never in a command
   line (`ps` shows command lines), into 0600 temporary files renamed into place: `~/.ssh` 0700,
   `id_ed25519` 0600, `id_ed25519.pub` 0644.

A **different** key already on the remote is never replaced silently: exit 1, unless `--force`,
which asks first (`--yes` answers) and keeps the old files as `id_ed25519.bak-<stamp>` and
`id_ed25519.pub.bak-<stamp>`.

`--json` gives `[{"host", "state": "copied"|"same"|"failed", "backup", "error"?}]` and runs ssh
with `BatchMode=yes` (no password prompt: use key or agent auth). `--dry-run` runs only the
check. With several hosts, each is reported and the exit is 1 if any failed.

## Gotchas

- **Two connections per host**: with password authentication ssh asks twice.
- **The remote must be Unix** (Linux or macOS): the remote side is a POSIX `sh` script.
- **The key is not added to `authorized_keys`** anywhere: this copies your identity, it does not
  grant access. Logging in to the remote first is up to you (`ssh-copy-id` does that).
- **A copied key is a shared key.** The repository's default (`CLAUDE.md`, "Clean-machine
  assumptions") is a key per machine, registered with `gh ssh-key add` / `glab ssh-key add`:
  one lost machine is then one key to revoke. With a copied key, losing any machine means
  replacing the key everywhere it is registered. Protect it with a passphrase.
- Only `id_ed25519`: an RSA or ECDSA key is not copied.
