# ghostty

The [Ghostty](https://ghostty.org) terminal. Desktop only (`role: desktop`), Linux and macOS.

## Installs

- macOS: the `ghostty` cask (dot adds `--adopt`).
- Ubuntu: the PPA of [mkasberg/ghostty-ubuntu](https://github.com/mkasberg/ghostty-ubuntu)
  (`package_repo`, key fingerprint pinned), the install method that project recommends. It keeps
  serving Ubuntu versions its latest release no longer builds for: 24.04 stays at Ghostty 1.3.1.
  `dot apply --upgrade` upgrades it. Ubuntu 22.04 is not served, so the step fails there.
- Debian: the same project's latest release `.deb` (`github_release: { package: ghostty }`),
  installed through apt so its dependencies are resolved. `--upgrade` is not needed for it: every
  apply compares with the latest release.

## Files

| destination | how | source |
|---|---|---|
| `~/.config/ghostty/config` | link | `config` |

Ghostty reads `~/.config/ghostty/config` on macOS too.

## Gotchas carried over

- **Debian asset names carry the codename**: `ghostty_<version>_<arch>_<codename>.deb`, with
  `<arch>` as dpkg spells it (`amd64`, `arm64`). A release the project does not build for fails
  the step (nothing falls back to another release's build); check the releases page.
- **Version spelling (Debian).** The file name spells the Debian revision `1.3.1-0.ppa2`, dpkg
  records `1.3.1-0~ppa2` and the tag is `1.3.1-0-ppa2`. dot considers the package current from its
  own record of what it installed, so a Ghostty installed by hand is reinstalled once, then
  recorded.
- **Resize amounts are pixels, not cells.** `resize_split:left,100` is about 10 columns at
  `font-size = 17`; vertical uses 200 for about 10 rows. Kitty and tmux count cells, so the
  numbers are deliberately different. Both are guesses at "about 10 columns"; adjust to taste.
- **Keys are shared** with tmux, vim/IdeaVim, VS Code and Zed (`ctrl+space` chord prefix,
  standing in for vim's `<Space>` leader, which cannot lead in a terminal). See
  [docs/keymap.md](../../docs/keymap.md).
