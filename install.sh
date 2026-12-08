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
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
UUID="ai-credits@local"
EXT_DIR="$HOME/.local/share/gnome-shell/extensions"
BIN_DIR="$HOME/.local/bin"
SHARE="$HOME/.local/share/ai-credits"
PATHS=(bin src extension)
KEEP_OTHER_COPIES=2

MODE=pinned
case "${1:-}" in
  "") ;;
  --dev) MODE=dev ;;
  -h|--help) echo "usage: $0 [--dev]"; exit 0 ;;
  *) echo "usage: $0 [--dev]" >&2; exit 2 ;;
esac

if [ "$MODE" = pinned ]; then
  if ! git -C "$ROOT" rev-parse --verify -q HEAD >/dev/null; then
    echo "No commit yet: commit first (or use --dev)." >&2
    exit 1
  fi
  if ! git -C "$ROOT" diff --quiet HEAD -- "${PATHS[@]}" \
     || [ -n "$(git -C "$ROOT" ls-files --others --exclude-standard -- "${PATHS[@]}")" ]; then
    echo "bin/, src/ or extension/ has uncommitted or untracked changes: commit first (or use --dev)." >&2
    exit 1
  fi
  REV="$(git -C "$ROOT" rev-parse --short=12 HEAD)"
  SRC="${SHARE:?}/$REV"
  rm -rf -- "$SRC"
  mkdir -p -- "$SRC"
  git -C "$ROOT" archive HEAD "${PATHS[@]}" | tar -x -C "$SRC"
  git -C "$ROOT" rev-parse HEAD > "$SRC/REVISION"
  date +%s.%N > "$SRC/INSTALLED_AT"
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

# When a pinned copy was installed, as "<seconds> <nanoseconds>" (integers, so
# the sort below is locale independent): its INSTALLED_AT, else (copies made
# before v0.3) the directory mtime.
installed_at() {
  local t=""
  { read -r t < "$1/INSTALLED_AT"; } 2>/dev/null || true
  if [[ "$t" =~ ^([0-9]+)(\.([0-9]+))?$ ]]; then
    echo "${BASH_REMATCH[1]} ${BASH_REMATCH[3]:-0}"
  else
    echo "$(date -r "$1" +%s) 0"
  fi
}

# Remove pinned copies other than $REV, keeping the KEEP_OTHER_COPIES most
# recently installed. Only directories named exactly 12 hex characters are candidates.
prune_old_copies() {
  local old name
  old="$(find "$SHARE" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
           -regex '.*/[0-9a-f]{12}' ! -name "$REV" -printf '%f\n' \
         | while read -r name; do echo "$(installed_at "$SHARE/$name") $name"; done \
         | LC_ALL=C sort -k1,1nr -k2,2nr | tail -n +$((KEEP_OTHER_COPIES + 1)) | cut -d' ' -f3)"
  for name in $old; do
    rm -rf -- "${SHARE:?}/$name"
    echo "Removed old copy $SHARE/$name"
  done
}

mkdir -p -- "$BIN_DIR" "$EXT_DIR"
link "$SRC/bin/ai-credits" "$BIN_DIR/ai-credits"
link "$SRC/extension/$UUID" "$EXT_DIR/$UUID"
if [ "$MODE" = pinned ]; then
  prune_old_copies
fi
"$SRC/bin/ai-credits" init-config

if command -v gnome-extensions >/dev/null && gnome-extensions info "$UUID" >/dev/null 2>&1; then
  if gnome-extensions enable "$UUID"; then
    echo "Extension enabled."
  else
    echo "WARNING: 'gnome-extensions enable $UUID' failed; enable it in the Extensions app." >&2
  fi
elif command -v gsettings >/dev/null; then
  # Shell hasn't scanned the new extension yet (Wayland needs a re-login):
  # pre-enable it so it starts automatically next session.
  if python3 - "$UUID" <<'PY'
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
