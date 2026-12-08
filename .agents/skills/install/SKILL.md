---
name: install
description: Install, reinstall or debug the ai-quota CLI and GNOME extension on this machine.
---

1. `python3 -m unittest discover -s tests` — must pass first.
2. `./install.sh` — pinned copy of committed HEAD in `~/.local/share/ai-quota/<rev>/`
   (refuses uncommitted `bin/`/`src/`/`extension/`/`macos/`; keeps current + 2 older copies), links
   `~/.local/bin/ai-quota` and the extension dir to it; pre-enables it.
   `./install.sh --dev` = live symlinks to the working tree (every edit runs immediately).
3. Wayland: GNOME only discovers new extensions at login → the user must log out/in once.
   Later `extension.js` changes also need a re-login (`prefs.js` changes don't: reopen the
   preferences window). Pinned: Python changes need commit +
   `./install.sh`; `--dev`: they apply immediately.
4. Verify: `gnome-extensions info ai-quota@psfranchi.github.io` (State: ACTIVE) and `ai-quota doctor`.
5. Debug: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-quota|JS ERROR'`.
6. macOS: `./install.sh` skips GNOME, links `~/.local/bin/ai-quota` and copies
   `macos/ai-quota.5m.sh` into SwiftBar's plugin folder (needs `brew install python`
   and `brew install --cask swiftbar`). Verify with `ai-quota doctor` and the menu bar.
7. Nested test shell (needs `sudo apt install mutter-dev-bin`):
   `dbus-run-session gnome-shell --devkit --wayland`.
