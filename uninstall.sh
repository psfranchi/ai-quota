#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
ROOT_REAL="$(cd "$ROOT" && pwd -P)"
UUID="ai-credits@local"
EXT_LINK="$HOME/.local/share/gnome-shell/extensions/$UUID"
BIN_LINK="$HOME/.local/bin/ai-credits"
SHARE="$HOME/.local/share/ai-credits"
gnome-extensions disable "$UUID" 2>/dev/null || true
# Only remove our links: ones resolving into a pinned copy ($SHARE) or into this
# checkout (--dev). A real file, a link to somewhere else or a target with ".."
# in it is not ours.
SHARE_REAL="$(realpath -m -- "$SHARE")"
for link in "$BIN_LINK" "$EXT_LINK"; do
  if [ -L "$link" ]; then
    target="$(readlink -- "$link")"
    resolved="$(realpath -m -- "$link")"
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
