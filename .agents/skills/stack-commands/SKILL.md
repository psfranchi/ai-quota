---
name: stack-commands
description: >-
  Canonical test, lint, run and install commands for ai-quota (Python stdlib CLI + GNOME Shell extension).
  Use when running checks, verifying work, or when unsure which script to invoke.
---

# Stack commands (`python-gnome`)

Run from the project root.

## Test

```bash
python3 -m unittest discover -s tests -v
```

## Lint / syntax

```bash
python3 -m compileall -q src tests
cp extension/ai-quota@psfranchi.github.io/extension.js /tmp/aic.mjs && node --check /tmp/aic.mjs
cp extension/ai-quota@psfranchi.github.io/prefs.js /tmp/aic-prefs.mjs && node --check /tmp/aic-prefs.mjs
shellcheck install.sh uninstall.sh macos/ai-quota.5m.sh tests/compat/*.sh
```

## GNOME compatibility matrix (local, before a release)

```bash
tests/compat/run.sh             # GNOME 45-51, one podman container each (needs: sudo apt install podman)
tests/compat/run.sh 45 51       # chosen versions; map in tests/compat/versions.sh
```

## Run

```bash
./bin/ai-quota --force        # live fetch, pretty output
./bin/ai-quota json           # snapshot the extension consumes
./bin/ai-quota doctor         # security self-check (hosts, credential perms, written files)
./bin/ai-quota config get     # settings the preferences window can change
./bin/ai-quota swiftbar       # macOS SwiftBar plugin output (alerts only sent on macOS)
./bin/ai-quota notify         # macOS notifications (no-op elsewhere)
```

## Build / install

```bash
./install.sh        # pinned copy of committed HEAD, linked from ~/.local/bin + GNOME extensions; Wayland: re-login to load
./install.sh --dev  # live symlinks to the working tree (every edit runs immediately)
./uninstall.sh
# macOS: same scripts; GNOME steps skipped, SwiftBar plugin installed/removed instead
```

## Other

- Extension logs: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-quota|JS ERROR'`
- No migrations, no build step, no dependencies.
