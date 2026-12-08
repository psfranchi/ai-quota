#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
ROOT_REAL="$(cd "$ROOT" && pwd -P)"
UUID="ai-credits@local"
EXT_LINK="$HOME/.local/share/gnome-shell/extensions/$UUID"
BIN_LINK="$HOME/.local/bin/ai-credits"
SHARE="$HOME/.local/share/ai-credits"
PLUGIN="ai-credits.5m.sh"
PLUGIN_MARKER="# ai-credits-swiftbar-plugin"
# AI_CREDITS_OS overrides `uname -s` (used by the tests to exercise the macOS branch).
OS="${AI_CREDITS_OS:-$(uname -s)}"

# Portable path helpers (no GNU realpath -m / readlink): `readlink` prints a
# link's target, `resolve` the absolute path with all links resolved (the
# path need not exist).
pathtool() {
  python3 -I -c '
import os, sys
print(os.readlink(sys.argv[2]) if sys.argv[1] == "readlink" else os.path.realpath(sys.argv[2]))
' "$1" "$2"
}

if [ "$OS" != Darwin ]; then
  gnome-extensions disable "$UUID" 2>/dev/null || true
fi
# Only remove our links: ones resolving into a pinned copy ($SHARE) or into this
# checkout (--dev). A real file, a link to somewhere else or a target with ".."
# in it is not ours.
SHARE_REAL="$(pathtool resolve "$SHARE")"
for link in "$BIN_LINK" "$EXT_LINK"; do
  if [ -L "$link" ]; then
    target="$(pathtool readlink "$link")"
    resolved="$(pathtool resolve "$link")"
    case "/$target/" in
      */../*) resolved="" ;;
    esac
    case "$resolved" in
      "$SHARE_REAL"/*|"$ROOT_REAL"/*) rm -f -- "$link" ;;
      *) echo "WARNING: $link points to $target (not installed by us); left in place." >&2 ;;
    esac
  elif [ -e "$link" ]; then
    echo "WARNING: $link is not a symlink (not installed by us); left in place." >&2
  fi
done

# Remove the pinned copies (directories named exactly 12 hex characters) but
# never the backup-* folders install.sh made of your own files.
if [ -d "$SHARE" ] && [ ! -L "$SHARE" ]; then
  shopt -s nullglob dotglob
  for d in "$SHARE"/*; do
    name="${d##*/}"
    if [[ "$name" =~ ^[0-9a-f]{12}$ ]] && [ -d "$d" ] && [ ! -L "$d" ]; then
      rm -rf -- "${SHARE:?}/$name"
    fi
  done
  left=("$SHARE"/*)
  shopt -u nullglob dotglob
  if [ "${#left[@]}" -eq 0 ]; then
    rmdir -- "$SHARE"
  else
    echo "Kept $SHARE: it still holds files that are not installed copies (e.g. backup-* of your own files):" >&2
    for d in "${left[@]}"; do echo "  ${d##*/}" >&2; done
  fi
fi

# macOS: remove the SwiftBar plugin, but only if it is ours: a regular file
# (not a symlink) carrying the ai-credits marker line, any version.
if [ "$OS" = Darwin ]; then
  dir="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
  if [ -n "$dir" ] && [ -L "$dir/$PLUGIN" ]; then
    echo "WARNING: $dir/$PLUGIN is a symlink (not installed by us); left in place." >&2
  elif [ -n "$dir" ] && [ -f "$dir/$PLUGIN" ]; then
    if grep -qxF -- "$PLUGIN_MARKER" "$dir/$PLUGIN"; then
      rm -f -- "$dir/$PLUGIN"
      echo "Removed SwiftBar plugin $dir/$PLUGIN"
    else
      echo "WARNING: $dir/$PLUGIN is not ours (no ai-credits marker); left in place." >&2
    fi
  fi
fi

if [ "$OS" != Darwin ] && command -v gsettings >/dev/null; then
  python3 -I - "$UUID" <<'PY' || echo "WARNING: could not remove $UUID from enabled-extensions." >&2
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
