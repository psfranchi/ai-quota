---
name: stack-commands
description: >-
  Canonical test, lint, run and install commands for ai-credits (Python stdlib CLI + GNOME Shell extension).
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
cp extension/ai-credits@local/extension.js /tmp/aic.mjs && node --check /tmp/aic.mjs
cp extension/ai-credits@local/prefs.js /tmp/aic-prefs.mjs && node --check /tmp/aic-prefs.mjs
shellcheck install.sh uninstall.sh
```

## Run

```bash
./bin/ai-credits --force        # live fetch, pretty output
./bin/ai-credits json           # snapshot the extension consumes
./bin/ai-credits doctor         # security self-check (hosts, credential perms, written files)
./bin/ai-credits config get     # settings the preferences window can change
```

## Build / install

```bash
./install.sh        # pinned copy of committed HEAD, linked from ~/.local/bin + GNOME extensions; Wayland: re-login to load
./install.sh --dev  # live symlinks to the working tree (every edit runs immediately)
./uninstall.sh
```

## Other

- Extension logs: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-credits|JS ERROR'`
- No migrations, no build step, no dependencies.
