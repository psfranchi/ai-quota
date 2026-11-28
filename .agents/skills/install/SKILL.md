---
name: install
description: Install, reinstall or debug the ai-credits CLI and GNOME extension on this machine.
---

1. `python3 -m unittest discover -s tests` — must pass first.
2. `./install.sh` — symlinks `~/.local/bin/ai-credits` and the extension dir; pre-enables it.
3. Wayland: GNOME only discovers new extensions at login → the user must log out/in once.
   Later edits to `extension.js` also need a re-login; Python edits apply immediately.
4. Verify: `gnome-extensions info ai-credits@local` (State: ACTIVE) and `ai-credits doctor`.
5. Debug: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-credits|JS ERROR'`.
6. Nested test shell (needs `sudo apt install mutter-dev-bin`):
   `dbus-run-session gnome-shell --devkit --wayland`.
