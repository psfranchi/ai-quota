#!/usr/bin/env bash
set -euo pipefail
UUID="ai-credits@local"
EXT_LINK="$HOME/.local/share/gnome-shell/extensions/$UUID"
gnome-extensions disable "$UUID" 2>/dev/null || true
rm -f "$HOME/.local/bin/ai-credits"
if [ -L "$EXT_LINK" ] || [ ! -e "$EXT_LINK" ]; then
  rm -f "$EXT_LINK"
else
  echo "WARNING: $EXT_LINK is a real directory, not our link; left in place." >&2
fi
rm -rf -- "${HOME:?}/.local/share/ai-credits"

if command -v gsettings >/dev/null; then
  python3 - "$UUID" <<'PY' || echo "WARNING: could not remove $UUID from enabled-extensions." >&2
import ast, subprocess, sys
uuid = sys.argv[1]
try:
    cur = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout.strip().removeprefix("@as ")
    lst = ast.literal_eval(cur) if cur else []
    if uuid in lst:
        lst.remove(uuid)
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", str(lst)], check=True)
except Exception:
    sys.exit(1)
PY
fi
echo "Removed CLI + extension links and installed copies. Data left in ~/.config, ~/.cache, ~/.local/state under ai-credits/ (delete manually if wanted)."
