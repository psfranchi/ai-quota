#!/bin/sh
# ai-quota-swiftbar-plugin
# <xbar.title>AI Quota</xbar.title>
# <xbar.desc>Claude / Codex plan usage. Runs only the local ai-quota CLI.</xbar.desc>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideDisappearPlugin>true</swiftbar.hideDisappearPlugin>
#
# SwiftBar plugin for ai-quota (refreshes every 5 minutes, from the file name).
# Installed by ./install.sh; the marker line above tells install/uninstall the
# file is ours (keep it exactly). It never reads credentials or talks to the network
# itself: it only runs ~/.local/bin/ai-quota, which prints the menu.
#
# SwiftBar's PATH may not include Homebrew, and macOS's own /usr/bin/python3
# is too old (ai-quota needs 3.11+), so pick a suitable python3 here.
CLI="$HOME/.local/bin/ai-quota"
for py in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
          /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3; do
  if command -v "$py" >/dev/null 2>&1 \
     && "$py" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    exec "$py" -I "$CLI" swiftbar
  fi
done
echo "AI ⚠"
echo "---"
echo "ai-quota needs Python 3.11+ (brew install python)"
