#!/usr/bin/env bash
# Installs ai-credits for the current user only (no sudo, no network, no deps).
#
# Default (pinned): copies the committed HEAD revision of bin/, src/ and
# extension/ to ~/.local/share/ai-credits/<rev>/ and links to that copy, so
# later (e.g. agent) edits in this working tree never run until you install
# again. Requires those paths to be committed.
#   ~/.local/bin/ai-credits                                -> <copy>/bin/ai-credits
#   ~/.local/share/gnome-shell/extensions/ai-credits@local -> <copy>/extension/ai-credits@local
#
# Old pinned copies are pruned: the current revision plus the 2 most recently
# installed others are kept (by INSTALLED_AT; folder mtime for copies made
# before v0.3). Only <12 hex> directories are removed; backup-* never are.
#
# --dev: link straight to this working tree instead (old behaviour). Any edit
# here then runs immediately with access to your credentials. Never prunes.
#
# macOS: the GNOME steps are skipped. Instead the SwiftBar plugin
# macos/ai-credits.5m.sh is copied into SwiftBar's plugin folder (if SwiftBar
# is set up). A file of that name is replaced only if it is ours (it carries
# the marker line below); a symlink or someone else's file is left alone.
#
# Portable: needs bash, git, tar, Python 3.11+ and POSIX tools only (no GNU
# find/date). Embedded Python runs isolated (-I: no cwd / user site imports).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
UUID="ai-credits@local"
EXT_DIR="$HOME/.local/share/gnome-shell/extensions"
BIN_DIR="$HOME/.local/bin"
SHARE="$HOME/.local/share/ai-credits"
PATHS=(bin src extension macos)
KEEP_OTHER_COPIES=2
PLUGIN="ai-credits.5m.sh"
PLUGIN_MARKER="# ai-credits-swiftbar-plugin"
# AI_CREDITS_OS overrides `uname -s` (used by the tests to exercise the macOS branch).
OS="${AI_CREDITS_OS:-$(uname -s)}"

# A Python 3.11+ (tomllib). On macOS /usr/bin/python3 is older, so look where
# Homebrew and python.org put theirs first (same order as the SwiftBar plugin).
find_python() {
  local candidates=(python3) py
  if [ "$OS" = Darwin ]; then
    candidates=(/opt/homebrew/bin/python3 /usr/local/bin/python3
                /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3)
  fi
  for py in "${candidates[@]}"; do
    if command -v "$py" >/dev/null 2>&1 \
       && "$py" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      command -v "$py"
      return 0
    fi
  done
  return 1
}

MODE=pinned
case "${1:-}" in
  "") ;;
  --dev) MODE=dev ;;
  -h|--help) echo "usage: $0 [--dev]"; exit 0 ;;
  *) echo "usage: $0 [--dev]" >&2; exit 2 ;;
esac

if ! PY="$(find_python)"; then
  echo "ai-credits needs Python 3.11 or newer (macOS: brew install python, or python.org); nothing installed." >&2
  exit 1
fi

if [ "$MODE" = pinned ]; then
  if ! git -C "$ROOT" rev-parse --verify -q HEAD >/dev/null; then
    echo "No commit yet: commit first (or use --dev)." >&2
    exit 1
  fi
  if ! git -C "$ROOT" diff --quiet HEAD -- "${PATHS[@]}" \
     || [ -n "$(git -C "$ROOT" ls-files --others --exclude-standard -- "${PATHS[@]}")" ]; then
    echo "bin/, src/, extension/ or macos/ has uncommitted or untracked changes: commit first (or use --dev)." >&2
    exit 1
  fi
  REV="$(git -C "$ROOT" rev-parse --short=12 HEAD)"
  SRC="${SHARE:?}/$REV"
  rm -rf -- "$SRC"
  mkdir -p -- "$SRC"
  git -C "$ROOT" archive HEAD "${PATHS[@]}" | tar -x -C "$SRC"
  git -C "$ROOT" rev-parse HEAD > "$SRC/REVISION"
  "$PY" -I -c 'import time; ns = time.time_ns(); print(f"{ns // 10**9}.{ns % 10**9:09d}")' > "$SRC/INSTALLED_AT"
  echo "Installing pinned copy of revision $REV to $SRC"
else
  SRC="$ROOT"
  echo "WARNING: --dev links the working tree $ROOT directly; any edit there runs" >&2
  echo "         immediately (with access to your credentials). Use plain ./install.sh for a pinned copy." >&2
fi

# Replace $2 with a symlink to $1. A real file/directory already there (e.g. a
# manual copy) is moved aside into $SHARE rather than deleted.
link() {
  local target="$1" path="$2"
  if [ -e "$path" ] && [ ! -L "$path" ]; then
    local backup
    backup="$SHARE/backup-$(basename "$path")-$(date +%Y%m%d%H%M%S)"
    mkdir -p -- "$SHARE"
    echo "WARNING: $path is not a symlink; moving it to $backup" >&2
    mv -- "$path" "$backup"
  fi
  ln -sfn -- "$target" "$path"
}

# Remove pinned copies other than $REV, keeping the KEEP_OTHER_COPIES most
# recently installed (by INSTALLED_AT; the folder mtime for copies made before
# v0.3). Only real directories named exactly 12 hex characters are candidates.
prune_old_copies() {
  local name
  "$PY" -I - "$SHARE" "$REV" "$KEEP_OTHER_COPIES" <<'PY' | while IFS= read -r name; do
import os, re, stat, sys
share, rev, keep = sys.argv[1], sys.argv[2], int(sys.argv[3])
def installed_at(path):
    try:
        with open(os.path.join(path, "INSTALLED_AT")) as f:
            m = re.fullmatch(r"([0-9]+)(?:\.([0-9]+))?", f.read().strip())
    except OSError:
        m = None
    if m:
        return int(m.group(1)), int((m.group(2) or "0")[:9].ljust(9, "0"))
    ns = os.lstat(path).st_mtime_ns
    return ns // 10**9, ns % 10**9
copies = []
for name in os.listdir(share):
    path = os.path.join(share, name)
    if re.fullmatch(r"[0-9a-f]{12}", name) and name != rev and stat.S_ISDIR(os.lstat(path).st_mode):
        copies.append((installed_at(path), name))
copies.sort(reverse=True)
for _, name in copies[keep:]:
    print(name)
PY
    rm -rf -- "${SHARE:?}/$name"
    echo "Removed old copy $SHARE/$name"
  done
}

# 0 if $1 is a real directory owned by us and not writable by group/others
# (otherwise anyone who can write there could swap the plugin SwiftBar runs).
private_dir() {
  "$PY" -I -c '
import os, stat, sys
st = os.lstat(sys.argv[1])
ok = stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022
sys.exit(0 if ok else 1)
' "$1" 2>/dev/null
}

# macOS: copy the SwiftBar plugin into SwiftBar's plugin folder.
install_swiftbar_plugin() {
  local dir dest
  dir="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
  if [ -z "$dir" ] || [ "${dir#/}" = "$dir" ] || [ ! -d "$dir" ]; then
    echo "SwiftBar not set up: install it (brew install --cask swiftbar), choose a plugin folder," >&2
    echo "then run ./install.sh again to add the menu bar item." >&2
    return 0
  fi
  if ! private_dir "$dir"; then
    echo "WARNING: SwiftBar plugin folder $dir is not a directory owned by you, or others can write to it;" >&2
    echo "         plugin not installed." >&2
    return 0
  fi
  dest="$dir/$PLUGIN"
  if [ -L "$dest" ]; then
    echo "WARNING: $dest is a symlink; left in place, plugin not installed." >&2
    return 0
  fi
  if [ -e "$dest" ] && ! { [ -f "$dest" ] && grep -qxF -- "$PLUGIN_MARKER" "$dest"; }; then
    echo "WARNING: $dest exists and is not ours (no ai-credits marker); left in place." >&2
    return 0
  fi
  cp -- "$SRC/macos/$PLUGIN" "$dest"
  chmod 755 "$dest"
  echo "SwiftBar plugin installed: $dest"
}

if [ "$OS" = Darwin ]; then
  mkdir -p -- "$BIN_DIR"
  link "$SRC/bin/ai-credits" "$BIN_DIR/ai-credits"
else
  mkdir -p -- "$BIN_DIR" "$EXT_DIR"
  link "$SRC/bin/ai-credits" "$BIN_DIR/ai-credits"
  link "$SRC/extension/$UUID" "$EXT_DIR/$UUID"
fi
if [ "$MODE" = pinned ]; then
  prune_old_copies
fi
"$PY" -I "$SRC/bin/ai-credits" init-config

if [ "$OS" = Darwin ]; then
  install_swiftbar_plugin
  echo "Installed. Try: ai-credits   |   ai-credits doctor"
  exit 0
fi

if command -v gnome-extensions >/dev/null && gnome-extensions info "$UUID" >/dev/null 2>&1; then
  if gnome-extensions enable "$UUID"; then
    echo "Extension enabled."
  else
    echo "WARNING: 'gnome-extensions enable $UUID' failed; enable it in the Extensions app." >&2
  fi
elif command -v gsettings >/dev/null; then
  # Shell hasn't scanned the new extension yet (Wayland needs a re-login):
  # pre-enable it so it starts automatically next session.
  if "$PY" -I - "$UUID" <<'PY'
import ast, subprocess, sys
uuid = sys.argv[1]
try:
    cur = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout.strip().removeprefix("@as ")
    lst = ast.literal_eval(cur) if cur else []
    if uuid not in lst:
        lst.append(uuid)
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", str(lst)], check=True)
except Exception as e:
    print(f"WARNING: could not pre-enable the extension via gsettings ({type(e).__name__}).", file=sys.stderr)
    sys.exit(1)
PY
  then
    echo "Extension pre-enabled. On Wayland, log out and back in to load it."
  else
    echo "Enable it manually in the Extensions app after logging back in." >&2
  fi
fi
echo "Installed. Try: ai-credits   |   ai-credits doctor"
