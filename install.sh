#!/usr/bin/env bash
# Installs ai-quota for the current user only (no sudo, no network, no deps).
#
# Default (pinned): copies the committed HEAD revision of bin/, src/ and
# extension/ to ~/.local/share/ai-quota/<rev>/ and links to that copy, so
# later (e.g. agent) edits in this working tree never run until you install
# again. Requires those paths to be committed.
#   ~/.local/bin/ai-quota -> <copy>/bin/ai-quota
#   ~/.local/share/gnome-shell/extensions/ai-quota@psfranchi.github.io
#                         -> <copy>/extension/ai-quota@psfranchi.github.io
#
# The install under the name before v0.6.1 (ai-credits) is removed: its CLI
# and extension links (only links into ~/.local/share/ai-credits/ or to the
# old paths in this checkout, the same rules as uninstall.sh), its pinned
# copies (backup-* are kept), ai-credits@local in enabled-extensions and, on
# macOS, its SwiftBar plugin if it carries the old marker. Data folders are
# moved by the CLI itself, once the old CLI link is gone.
#
# Order, so a failure leaves the old copies in place: check the new CLI starts
# (nothing touched yet) -> drop ai-credits@local from enabled-extensions (stops
# the old extension writing the old folders) -> link the new install -> remove
# the old links (the CLI waits for that before it moves the data; an old CLI
# link that isn't ours stops the install here) -> init-config (moves the data,
# one line per folder) -> only then delete old copies.
#
# Old pinned copies are pruned: the current revision plus the 2 most recently
# installed others are kept (by INSTALLED_AT; folder mtime for copies made
# before v0.3). Only <12 hex> directories are removed; backup-* never are.
#
# --dev: link straight to this working tree instead (old behaviour). Any edit
# here then runs immediately with access to your credentials. Never prunes.
#
# macOS: the GNOME steps are skipped. Instead the SwiftBar plugin
# macos/ai-quota.5m.sh is copied into SwiftBar's plugin folder (if SwiftBar
# is set up). A file of that name is replaced only if it is ours (it carries
# the marker line below); a symlink or someone else's file is left alone.
#
# Agent skills (SKILLS below): each agent-skill/<name>/SKILL.md is copied to
# ~/.claude/skills/<name>/ (Claude Code) and ~/.agents/skills/<name>/
# (Codex user skills), on Linux and macOS, when ~/.claude resp. ~/.codex or
# ~/.agents exists. An existing SKILL.md there is
# replaced only if it carries the ai-quota-skill marker on the line right
# after its frontmatter (see skill_marked); a symlink or someone
# else's skill of that name is left alone with a warning.
#
# --claude-hook (opt-in): also add a PreToolUse entry (matcher Agent|Task,
# command ~/.local/bin/ai-quota hook claude-pretool) to ~/.claude/settings.json
# via `ai-quota setup claude-hook --add`. Without the flag settings.json is
# never touched. uninstall.sh removes only that entry.
#
# Portable: needs bash, git, tar, Python 3.11+ and POSIX tools only (no GNU
# find/date). Embedded Python runs isolated (-I: no cwd / user site imports).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
UUID="ai-quota@psfranchi.github.io"
EXT_DIR="$HOME/.local/share/gnome-shell/extensions"
BIN_DIR="$HOME/.local/bin"
SHARE="$HOME/.local/share/ai-quota"
PATHS=(bin src extension macos agent-skill)
KEEP_OTHER_COPIES=2
PLUGIN="ai-quota.5m.sh"
PLUGIN_MARKER="# ai-quota-swiftbar-plugin"
SKILLS=(quota-dispatch usage-impact)
SKILL_MARKER="<!-- ai-quota-skill:"
OLD_UUID="ai-credits@local"
OLD_SHARE="$HOME/.local/share/ai-credits"
OLD_PLUGIN="ai-credits.5m.sh"
OLD_PLUGIN_MARKER="# ai-credits-swiftbar-plugin"
# AI_QUOTA_OS overrides `uname -s` (used by the tests to exercise the macOS branch).
OS="${AI_QUOTA_OS:-$(uname -s)}"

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
CLAUDE_HOOK=0
for arg in "$@"; do
  case "$arg" in
    --dev) MODE=dev ;;
    --claude-hook) CLAUDE_HOOK=1 ;;
    -h|--help) echo "usage: $0 [--dev] [--claude-hook]"; exit 0 ;;
    *) echo "usage: $0 [--dev] [--claude-hook]" >&2; exit 2 ;;
  esac
done

if ! PY="$(find_python)"; then
  echo "ai-quota needs Python 3.11 or newer (macOS: brew install python, or python.org); nothing installed." >&2
  exit 1
fi

if [ "$MODE" = pinned ]; then
  if ! git -C "$ROOT" rev-parse --verify -q HEAD >/dev/null; then
    echo "No commit yet: commit first (or use --dev)." >&2
    exit 1
  fi
  if ! git -C "$ROOT" diff --quiet HEAD -- "${PATHS[@]}" \
     || [ -n "$(git -C "$ROOT" ls-files --others --exclude-standard -- "${PATHS[@]}")" ]; then
    echo "bin/, src/, extension/, macos/ or agent-skill/ has uncommitted or untracked changes: commit first (or use --dev)." >&2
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
    echo "WARNING: $dest exists and is not ours (no ai-quota marker); left in place." >&2
    return 0
  fi
  cp -- "$SRC/macos/$PLUGIN" "$dest"
  chmod 755 "$dest"
  echo "SwiftBar plugin installed: $dest"
}

# 0 if $1 is a real directory owned by us and not writable by others (group
# write is allowed: per-user groups make it common for ~/.claude, ~/.agents).
owned_dir() {
  "$PY" -I -c '
import os, stat, sys
st = os.lstat(sys.argv[1])
ok = stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o002
sys.exit(0 if ok else 1)
' "$1" 2>/dev/null
}

# True if $1 is a regular file (not a symlink) whose first line after its
# frontmatter (within its first 100 lines) starts with $SKILL_MARKER. A skill
# that merely quotes the marker somewhere else in its text is not ours.
skill_marked() {
  local line n=0 state=head
  { [ -f "$1" ] && [ ! -L "$1" ]; } || return 1
  while IFS= read -r line && [ "$n" -lt 100 ]; do
    n=$((n + 1))
    case "$state" in
      head) [ "$line" = "---" ] || return 1; state=front ;;
      front) [ "$line" = "---" ] && state=body ;;
      body) case "$line" in "$SKILL_MARKER"*) return 0 ;; *) return 1 ;; esac ;;
    esac
  done < "$1"
  return 1
}

# Copy the agent skill $1 into the skills folder $2 (created if missing) as
# $2/$1/SKILL.md, only when the agent's folder $3 exists (it's installed). Only a SKILL.md of ours (marker) is replaced; a symlink,
# a non-directory or a foreign skill of the same name is left alone.
install_skill() {
  local name="$1" parent="$2" dest="$2/$1" tmp
  if [ ! -d "$3" ]; then
    return 0
  fi
  mkdir -p -- "$parent"
  if ! owned_dir "$parent"; then
    echo "WARNING: $parent is not a directory owned by you, or others can write to it; skill not installed." >&2
    return 0
  fi
  if [ -L "$dest" ] || { [ -e "$dest" ] && [ ! -d "$dest" ]; }; then
    echo "WARNING: $dest is a symlink or not a directory; left in place, skill not installed." >&2
    return 0
  fi
  if [ -L "$dest/SKILL.md" ] || { [ -e "$dest/SKILL.md" ] && ! skill_marked "$dest/SKILL.md"; }; then
    echo "WARNING: $dest/SKILL.md exists and is not ours (no ai-quota marker); left in place." >&2
    return 0
  fi
  mkdir -p -- "$dest"
  tmp="$dest/.SKILL.md.ai-quota-tmp"
  rm -f -- "$tmp"
  cp -- "$SRC/agent-skill/$name/SKILL.md" "$tmp"
  chmod 644 "$tmp"
  mv -f -- "$tmp" "$dest/SKILL.md"
  echo "Agent skill installed: $dest/SKILL.md"
}

# Portable path helpers (no GNU realpath -m / readlink): `readlink` prints a
# link's target, `resolve` the absolute path with all links resolved (the
# path need not exist).
pathtool() {
  "$PY" -I -c '
import os, sys
print(os.readlink(sys.argv[2]) if sys.argv[1] == "readlink" else os.path.realpath(sys.argv[2]))
' "$1" "$2"
}

# Remove the links of the old (ai-credits) install, the same way uninstall.sh
# does: only links resolving into $OLD_SHARE or to exactly the old path in this
# checkout (--dev), never a target with ".." in it; a real file or a link
# elsewhere is left with a warning.
remove_old_links() {
  local old_share_real root_real link checkout target resolved
  old_share_real="$(pathtool resolve "$OLD_SHARE")"
  root_real="$(cd "$ROOT" && pwd -P)"
  set -- "$BIN_DIR/ai-credits" "$root_real/bin/ai-credits" \
         "$EXT_DIR/$OLD_UUID" "$root_real/extension/$OLD_UUID"
  while [ "$#" -ge 2 ]; do
    link="$1" checkout="$2"
    shift 2
    if [ -L "$link" ]; then
      target="$(pathtool readlink "$link")"
      resolved="$(pathtool resolve "$link")"
      case "/$target/" in
        */../*) resolved="" ;;
      esac
      if [ -n "$resolved" ] && { [ "$resolved" = "$checkout" ] || [ "${resolved#"$old_share_real"/}" != "$resolved" ]; }; then
        rm -f -- "$link"
        echo "Removed old link $link"
      else
        echo "WARNING: $link points to $target (not installed by us); left in place." >&2
      fi
    elif [ -e "$link" ]; then
      echo "WARNING: $link is not a symlink (not installed by us); left in place." >&2
    fi
  done
}

# Remove the old pinned copies (12 hex characters; never backup-*) and
# $OLD_SHARE if that leaves it empty. What is kept is mentioned once, on the
# run that removed copies.
remove_old_copies() {
  local d name left removed=0
  if [ -d "$OLD_SHARE" ] && [ ! -L "$OLD_SHARE" ]; then
    shopt -s nullglob dotglob
    for d in "$OLD_SHARE"/*; do
      name="${d##*/}"
      if [[ "$name" =~ ^[0-9a-f]{12}$ ]] && [ -d "$d" ] && [ ! -L "$d" ]; then
        rm -rf -- "${OLD_SHARE:?}/$name"
        echo "Removed old copy $OLD_SHARE/$name"
        removed=1
      fi
    done
    left=("$OLD_SHARE"/*)
    shopt -u nullglob dotglob
    if [ "${#left[@]}" -eq 0 ]; then
      rmdir -- "$OLD_SHARE"
    elif [ "$removed" = 1 ]; then
      echo "Kept $OLD_SHARE (backup-* or other files of yours)." >&2
    fi
  fi
}

# macOS: remove the old SwiftBar plugin, only a regular file with the old marker
# in a private plugin folder (an unsafe folder is reported by install_swiftbar_plugin).
remove_old_swiftbar_plugin() {
  local dir old
  dir="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
  if [ -z "$dir" ] || [ "${dir#/}" = "$dir" ] || ! private_dir "$dir"; then
    return 0
  fi
  old="$dir/$OLD_PLUGIN"
  if [ -L "$old" ]; then
    echo "WARNING: $old is a symlink (not installed by us); left in place." >&2
  elif [ -f "$old" ]; then
    if grep -qxF -- "$OLD_PLUGIN_MARKER" "$old"; then
      rm -f -- "$old"
      echo "Removed old SwiftBar plugin $old"
    else
      echo "WARNING: $old is not ours (no ai-credits marker); left in place." >&2
    fi
  fi
}

# GNOME: drop the old ai-credits@local from enabled-extensions and add $1 (if
# not empty). Prints "changed" when it wrote the setting. On any error nothing
# is written; returns 1 with a warning.
update_enabled_extensions() {
  "$PY" -I - "$1" "$OLD_UUID" <<'PY'
import ast, subprocess, sys
add, old = sys.argv[1], sys.argv[2]
try:
    cur = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout.strip().removeprefix("@as ")
    lst = ast.literal_eval(cur) if cur else []
    new = [u for u in lst if u != old]
    if add and add not in new:
        new.append(add)
    if new != lst:
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", str(new)], check=True)
        print("changed")
except Exception as e:
    print(f"WARNING: could not update enabled-extensions via gsettings ({type(e).__name__}).", file=sys.stderr)
    sys.exit(1)
PY
}

# The new CLI must start before anything (old install, gsettings, links) is touched.
if ! "$PY" -I "$SRC/bin/ai-quota" --version >/dev/null; then
  echo "The new ai-quota CLI did not start ($SRC/bin/ai-quota --version); nothing changed." >&2
  exit 1
fi
# Stop the old extension first: while enabled it keeps writing the old folders.
if [ "$OS" != Darwin ] && command -v gsettings >/dev/null; then
  update_enabled_extensions "" >/dev/null || true
fi
if [ "$OS" = Darwin ]; then
  mkdir -p -- "$BIN_DIR"
  link "$SRC/bin/ai-quota" "$BIN_DIR/ai-quota"
else
  mkdir -p -- "$BIN_DIR" "$EXT_DIR"
  link "$SRC/bin/ai-quota" "$BIN_DIR/ai-quota"
  link "$SRC/extension/$UUID" "$EXT_DIR/$UUID"
fi
remove_old_links
# An old CLI link that isn't ours (and runs something) keeps the data from moving:
# stop before init-config would write a default config next to the old one.
if [ -e "$BIN_DIR/ai-credits" ]; then
  echo "ERROR: $BIN_DIR/ai-credits is still there (not installed by us), so the old ai-credits data" >&2
  echo "       folders were not moved. Remove it:  rm '$BIN_DIR/ai-credits'" >&2
  echo "       then re-run ./install.sh." >&2
  exit 1
fi
"$PY" -I "$SRC/bin/ai-quota" init-config
remove_old_copies
if [ "$MODE" = pinned ]; then
  prune_old_copies
fi
for skill in "${SKILLS[@]}"; do
  install_skill "$skill" "$HOME/.claude/skills" "$HOME/.claude"
  # Codex reads user skills from ~/.agents/skills.
  if [ -d "$HOME/.codex" ]; then
    install_skill "$skill" "$HOME/.agents/skills" "$HOME"
  else
    install_skill "$skill" "$HOME/.agents/skills" "$HOME/.agents"
  fi
done
if [ "$CLAUDE_HOOK" = 1 ]; then
  "$PY" -I "$SRC/bin/ai-quota" setup claude-hook --add \
    || echo "WARNING: Claude Code hook not added (see above); the rest is installed." >&2
fi

if [ "$OS" = Darwin ]; then
  remove_old_swiftbar_plugin
  install_swiftbar_plugin
  echo "Installed. Try: ai-quota   |   ai-quota doctor"
  exit 0
fi

# Pre-enable the new extension via gsettings when the shell hasn't scanned it
# yet (Wayland needs a re-login), so it starts automatically next session.
ADD="$UUID"
if command -v gnome-extensions >/dev/null && gnome-extensions info "$UUID" >/dev/null 2>&1; then
  ADD=""
  if gnome-extensions enable "$UUID"; then
    echo "Extension enabled."
  else
    echo "WARNING: 'gnome-extensions enable $UUID' failed; enable it in the Extensions app." >&2
  fi
fi
if command -v gsettings >/dev/null; then
  if changed="$(update_enabled_extensions "$ADD")"; then
    if [ -n "$ADD" ] && [ "$changed" = changed ]; then
      echo "Extension pre-enabled. On Wayland, log out and back in to load it."
    fi
  elif [ -n "$ADD" ]; then
    echo "Enable it manually in the Extensions app after logging back in." >&2
  fi
fi
echo "Installed. Try: ai-quota   |   ai-quota doctor"
