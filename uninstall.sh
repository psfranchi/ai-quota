#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
ROOT_REAL="$(cd "$ROOT" && pwd -P)"
UUID="ai-quota@psfranchi.github.io"
EXT_LINK="$HOME/.local/share/gnome-shell/extensions/$UUID"
BIN_LINK="$HOME/.local/bin/ai-quota"
SHARE="$HOME/.local/share/ai-quota"
PLUGIN="ai-quota.5m.sh"
PLUGIN_MARKER="# ai-quota-swiftbar-plugin"
# Leftovers of the same install under the name before v0.6.1 (ai-credits) are
# removed by the same rules.
SKILLS=(quota-dispatch usage-impact)
SKILL_MARKER="<!-- ai-quota-skill:"
OLD_UUID="ai-credits@local"
OLD_EXT_LINK="$HOME/.local/share/gnome-shell/extensions/$OLD_UUID"
OLD_BIN_LINK="$HOME/.local/bin/ai-credits"
OLD_SHARE="$HOME/.local/share/ai-credits"
OLD_PLUGIN="ai-credits.5m.sh"
OLD_PLUGIN_MARKER="# ai-credits-swiftbar-plugin"
# AI_QUOTA_OS overrides `uname -s` (used by the tests to exercise the macOS branch).
OS="${AI_QUOTA_OS:-$(uname -s)}"

# A Python 3.11+ (tomllib) for `ai-quota setup`; same search as install.sh. On
# macOS /usr/bin/python3 is older, so look where Homebrew and python.org put
# theirs first.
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

# Portable path helpers (no GNU realpath -m / readlink): `readlink` prints a
# link's target, `resolve` the absolute path with all links resolved (the
# path need not exist).
pathtool() {
  python3 -I -c '
import os, sys
print(os.readlink(sys.argv[2]) if sys.argv[1] == "readlink" else os.path.realpath(sys.argv[2]))
' "$1" "$2"
}

# Only remove our links: ones resolving into the pinned copies folder ($1) or,
# for --dev, to exactly the matching path in this checkout. Pairs follow:
# LINK CHECKOUT_PATH. A real file, a link to somewhere else or a target with
# ".." in it is not ours.
remove_links() {
  local share_real link checkout target resolved
  share_real="$(pathtool resolve "$1")"
  shift
  while [ "$#" -ge 2 ]; do
    link="$1" checkout="$2"
    shift 2
    if [ -L "$link" ]; then
      target="$(pathtool readlink "$link")"
      resolved="$(pathtool resolve "$link")"
      case "/$target/" in
        */../*) resolved="" ;;
      esac
      if [ -n "$resolved" ] && { [ "$resolved" = "$checkout" ] || [ "${resolved#"$share_real"/}" != "$resolved" ]; }; then
        rm -f -- "$link"
      else
        echo "WARNING: $link points to $target (not installed by us); left in place." >&2
      fi
    elif [ -e "$link" ]; then
      echo "WARNING: $link is not a symlink (not installed by us); left in place." >&2
    fi
  done
}

# Remove the pinned copies in $1 (directories named exactly 12 hex characters)
# but never the backup-* folders install.sh made of your own files.
remove_copies() {
  local share="$1" d name left
  if [ -d "$share" ] && [ ! -L "$share" ]; then
    shopt -s nullglob dotglob
    for d in "$share"/*; do
      name="${d##*/}"
      if [[ "$name" =~ ^[0-9a-f]{12}$ ]] && [ -d "$d" ] && [ ! -L "$d" ]; then
        rm -rf -- "${share:?}/$name"
      fi
    done
    left=("$share"/*)
    shopt -u nullglob dotglob
    if [ "${#left[@]}" -eq 0 ]; then
      rmdir -- "$share"
    else
      echo "Kept $share: it still holds files that are not installed copies (e.g. backup-* of your own files):" >&2
      for d in "${left[@]}"; do echo "  ${d##*/}" >&2; done
    fi
  fi
}

# 0 if $1 is a real directory owned by us and not writable by group/others
# (same check as install.sh; otherwise someone else controls what is in it).
private_dir() {
  python3 -I -c '
import os, stat, sys
st = os.lstat(sys.argv[1])
ok = stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022
sys.exit(0 if ok else 1)
' "$1" 2>/dev/null
}

# macOS: remove the SwiftBar plugin $2 from folder $1, but only if it is ours:
# a regular file (not a symlink) carrying the marker line $3, any version.
remove_plugin() {
  local dir="$1" plugin="$2" marker="$3"
  if [ -L "$dir/$plugin" ]; then
    echo "WARNING: $dir/$plugin is a symlink (not installed by us); left in place." >&2
  elif [ -f "$dir/$plugin" ]; then
    if grep -qxF -- "$marker" "$dir/$plugin"; then
      rm -f -- "$dir/$plugin"
      echo "Removed SwiftBar plugin $dir/$plugin"
    else
      echo "WARNING: $dir/$plugin is not ours (no ${marker#\# } marker); left in place." >&2
    fi
  fi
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

# Remove the agent skill $1 from the skills folder $2 ($2/$1), only if its
# SKILL.md is ours (a regular file with the marker, in a real directory).
# Other files in it are kept.
remove_skill() {
  local dest="$2/$1"
  if [ -L "$dest" ]; then
    echo "WARNING: $dest is a symlink (not installed by us); left in place." >&2
  elif [ -d "$dest" ]; then
    if skill_marked "$dest/SKILL.md"; then
      rm -f -- "$dest/SKILL.md"
      if rmdir -- "$dest" 2>/dev/null; then
        echo "Removed agent skill $dest"
      else
        echo "Removed $dest/SKILL.md; kept $dest: it holds other files." >&2
      fi
    elif [ -e "$dest/SKILL.md" ]; then
      echo "WARNING: $dest/SKILL.md is not ours (no ai-quota marker); left in place." >&2
    fi
  fi
}

# The opt-in Claude Code hook (install.sh --claude-hook): only our exact entry
# goes; the rest of settings.json is kept. A file we can't parse is left alone.
if [ -e "$HOME/.claude/settings.json" ] || [ -L "$HOME/.claude/settings.json" ]; then
  if ! PY="$(find_python)"; then
    echo "WARNING: no Python 3.11+ found, so ~/.claude/settings.json was not checked for the ai-quota hook;" >&2
    echo "         remove any PreToolUse entry running '.local/bin/ai-quota hook claude-pretool' by hand." >&2
  else
    "$PY" -I "$ROOT/bin/ai-quota" setup claude-hook --remove \
      || echo "WARNING: could not check ~/.claude/settings.json for the ai-quota hook (see above)." >&2
  fi
fi
for skill in "${SKILLS[@]}"; do
  remove_skill "$skill" "$HOME/.claude/skills"
  remove_skill "$skill" "$HOME/.agents/skills"
done

if [ "$OS" != Darwin ]; then
  gnome-extensions disable "$UUID" 2>/dev/null || true
  gnome-extensions disable "$OLD_UUID" 2>/dev/null || true
fi
remove_links "$SHARE" "$BIN_LINK" "$ROOT_REAL/bin/ai-quota" "$EXT_LINK" "$ROOT_REAL/extension/$UUID"
remove_links "$OLD_SHARE" "$OLD_BIN_LINK" "$ROOT_REAL/bin/ai-credits" \
             "$OLD_EXT_LINK" "$ROOT_REAL/extension/$OLD_UUID"
remove_copies "$SHARE"
remove_copies "$OLD_SHARE"

if [ "$OS" = Darwin ]; then
  dir="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
  if [ -n "$dir" ] && [ "${dir#/}" = "$dir" ]; then
    echo "WARNING: SwiftBar plugin folder $dir is not an absolute path; plugins left in place." >&2
  elif [ -n "$dir" ] && ! private_dir "$dir"; then
    echo "WARNING: SwiftBar plugin folder $dir is not a directory owned by you, or others can write to it;" >&2
    echo "         plugins left in place." >&2
  elif [ -n "$dir" ]; then
    remove_plugin "$dir" "$PLUGIN" "$PLUGIN_MARKER"
    remove_plugin "$dir" "$OLD_PLUGIN" "$OLD_PLUGIN_MARKER"
  fi
fi

if [ "$OS" != Darwin ] && command -v gsettings >/dev/null; then
  python3 -I - "$UUID" "$OLD_UUID" <<'PY' || echo "WARNING: could not remove $UUID from enabled-extensions." >&2
import ast, subprocess, sys
uuids = sys.argv[1:]
try:
    cur = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout.strip().removeprefix("@as ")
    lst = ast.literal_eval(cur) if cur else []
    new = [u for u in lst if u not in uuids]
    if new != lst:
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", str(new)], check=True)
except Exception:
    sys.exit(1)
PY
fi
echo "Removed CLI + extension links, installed copies, the agent skills and the opt-in Claude Code hook. Data left in ~/.config, ~/.cache, ~/.local/state under ai-quota/ (delete manually if wanted)."
