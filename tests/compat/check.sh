#!/usr/bin/env bash
# Runs INSIDE the compat container (started by run.sh). Usage: check.sh <gnome major>
#
# Starts a headless GNOME Shell with the extension pre-enabled and a stub
# `ai-quota` (fixtures only: no credentials, no network). The container has
# no system bus, so an unprivileged second dbus-daemon stands in for it; and
# the test-only extension unsafe-mode@compat turns on unsafe mode (there is no
# --unsafe-mode flag) so Shell.Eval works. Then:
#   1. checks the extension state over D-Bus (GetExtensionInfo; falls back to
#      `gnome-extensions info`): it must be ACTIVE/ENABLED with no error;
#   2. feeds every fixture, refreshing through Shell.Eval when unsafe mode is
#      available (and opening the menu), else by touching config.toml, which
#      the extension watches;
#   3. opens the preferences window and checks it asked the stub for settings;
#   4. fails on any JS ERROR, *-CRITICAL or ai-quota line in the logs (the
#      extension logs caught refresh / alert errors as "ai-quota: ...").
# Exit: 0 PASS, 1 FAIL, 3 PARTIAL (no Shell.Eval, so the menu was never opened).
# COMPAT_IGNORE (extended regex) drops more known-unrelated log lines, on top
# of the per-version defaults in versions.sh (never JS ERROR / ai-quota lines);
# COMPAT_SKIP_PREFS=1 skips step 3.
set -uo pipefail

GNOME="${1:?usage: check.sh <gnome major>}"
UUID="ai-quota@psfranchi.github.io"
HELPER="unsafe-mode@compat"   # test-only extension: turns on unsafe mode for Shell.Eval
COMPAT=/src/compat
EXT_SRC=/src/extension
FIXTURES="normal warning stale error coverage notsetup"

export HOME=/home/tester
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share"
export GSETTINGS_BACKEND=keyfile   # gsettings and the shell share one settings file; no dconf needed
export AIC_FIXTURES="$COMPAT/fixtures"
export NO_AT_BRIDGE=1 XDG_CURRENT_DESKTOP=GNOME LANG=C.UTF-8
STUB_DIR="$XDG_CACHE_HOME/ai-quota-stub"
CONFIG="$XDG_CONFIG_HOME/ai-quota/config.toml"
SHELL_LOG="$HOME/shell.log"
SESSION_LOG="$HOME/session.log"
REPORT="$HOME/report.txt"

say() { echo "$*" >> "$REPORT"; }
fail() { say "FAIL: $*"; }

gdbus_shell() {
  gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell "$@" 2>/dev/null
}

eval_js() {
  gdbus_shell --method org.gnome.Shell.Eval "$1"
}

# Eval that must succeed: prints the JSON result (e.g. '"text"', '7'); a
# reply that isn't "(true, ...)" is recorded as a FAIL and prints nothing.
eval_ok() {
  local out
  out="$(eval_js "$1")"
  case "$out" in
    "(true, "*) out="${out#"(true, '"}"; echo "${out%"')"}" ;;
    *) fail "Shell.Eval failed: $2 (reply: ${out:-none})" ;;
  esac
}

# Prints "<state number> <error text>" ("" state if unknown).
ext_state() {
  local out state error info
  out="$(gdbus_shell --method org.gnome.Shell.Extensions.GetExtensionInfo "$UUID")" || out=""
  state="$(sed -n "s/.*'state': <\([0-9.]*\)>.*/\1/p" <<< "$out")"
  error="$(sed -n "s/.*'error': <'\([^']*\)'>.*/\1/p" <<< "$out")"
  if [ -z "$state" ]; then
    info="$(gnome-extensions info "$UUID" 2>/dev/null || true)"
    case "$(sed -n 's/^[[:space:]]*State:[[:space:]]*//p' <<< "$info")" in
      ENABLED|ACTIVE) state=1 ;;
      "") state="" ;;
      *) state=3 ;;
    esac
  fi
  echo "${state%%.*} $error"
}

# With the coverage fixture and the menu open: one collapsed "Usage breakdown"
# (Claude only); once expanded it stays open across a refresh (the menu is
# rebuilt) and across closing and reopening the menu. Also checks the Codex
# window with no reset time and no usage says "not started".
check_breakdown() {
  local bd="$ind.menu._getMenuItems().filter(i => i.label?.text === 'Usage breakdown')"
  local n state found
  n="$(eval_ok "$bd.length" "breakdown items")"
  [ "$n" = 1 ] || { fail "fixture coverage: expected 1 'Usage breakdown' item, got ${n:-unknown}"; return; }
  state="$(eval_ok "String(${bd}[0].menu.isOpen)" "breakdown state")"
  [ "$state" = '"false"' ] || fail "fixture coverage: breakdown not collapsed at first ($state)"
  eval_ok "${bd}[0].setSubmenuShown(true); 'ok'" "breakdown expand" > /dev/null
  sleep 1
  eval_ok "$ind.refresh(false); 'ok'" "refresh (breakdown)" > /dev/null
  sleep 3
  state="$(eval_ok "String(${bd}[0]?.menu.isOpen)" "breakdown state after refresh")"
  [ "$state" = '"true"' ] || fail "fixture coverage: breakdown did not stay open across a refresh ($state)"
  eval_ok "$ind.menu.close(false); 'ok'" "menu close (breakdown)" > /dev/null
  sleep 1
  eval_ok "$ind.menu.open(false); 'ok'" "menu reopen (breakdown)" > /dev/null
  sleep 1
  state="$(eval_ok "String(${bd}[0]?.menu.isOpen)" "breakdown state after reopen")"
  [ "$state" = '"true"' ] || fail "fixture coverage: breakdown did not stay open after reopening the menu ($state)"
  found="$(eval_ok "String((function f(a) { return a.get_children().some(c => c.text === 'not started' || f(c)); })($ind.menu.box))" "not started")"
  [ "$found" = '"true"' ] || fail "fixture coverage: no 'not started' label ($found)"
  say "fixture coverage: breakdown kept open across refresh and reopen; 'not started' shown"
}

# With the notsetup fixture (Claude has no login here) and the menu open: the
# top bar shows only Codex, and the menu has one "Claude: not set up on this
# machine (...)" line instead of the Claude windows / error.
check_not_set_up() {
  local label="$1" found
  [ "$label" = '"Codex 12%"' ] || fail "fixture notsetup: expected label \"Codex 12%\", got ${label:-unknown}"
  found="$(eval_ok "String((function f(a) { return a.get_children().some(c => (typeof c.text === 'string' && c.text.startsWith('Claude: not set up on this machine (')) || f(c)); })($ind.menu.box))" "not set up line")"
  [ "$found" = '"true"' ] || fail "fixture notsetup: no 'Claude: not set up on this machine' line ($found)"
  say "fixture notsetup: Claude left out of the top bar; menu says not set up"
}

in_session() {
  : > "$REPORT"
  gsettings set org.gnome.shell enabled-extensions "['$UUID', '$HELPER']"
  gsettings set org.gnome.shell disable-user-extensions false
  # Test the code on every version, whatever metadata.json lists (run.sh reports that separately).
  gsettings set org.gnome.shell disable-extension-version-validation true
  # With no input source set, the shell asks localed (system bus) for the
  # defaults; GNOME 45's gnome-desktop crashes when localed is missing.
  gsettings set org.gnome.desktop.input-sources sources "[('xkb', 'us')]"

  local help args=()
  help="$(gnome-shell --help-all 2>&1 || true)"
  # --no-x11: no Xwayland (it needs a writable /tmp/.X11-unix and isn't under test).
  for opt in --wayland --headless --no-x11 --unsafe-mode; do
    if grep -q -- "$opt\b" <<< "$help"; then args+=("$opt"); fi
  done
  if grep -q -- "--virtual-monitor" <<< "$help"; then args+=(--virtual-monitor 1280x800); fi
  say "gnome-shell $(gnome-shell --version 2>/dev/null | sed 's/[^0-9.]//g') args: ${args[*]}"

  gnome-shell "${args[@]}" > "$SHELL_LOG" 2>&1 &
  local shell_pid=$! up=""
  for _ in $(seq 60); do
    kill -0 "$shell_pid" 2>/dev/null || break
    if gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
         --method org.freedesktop.DBus.NameHasOwner org.gnome.Shell 2>/dev/null | grep -q true; then
      up=1; break
    fi
    sleep 1
  done
  if [ -z "$up" ]; then
    fail "gnome-shell did not start"
    kill "$shell_pid" 2>/dev/null
    return
  fi

  local state="" err=""
  for _ in $(seq 30); do
    read -r state err <<< "$(ext_state)"
    [ "$state" = 1 ] && break
    sleep 1
  done
  if [ "$state" = 1 ] && [ -z "$err" ]; then
    say "extension: active"
  else
    fail "extension state=${state:-unknown} error=${err:-none}"
  fi

  local unsafe=""
  for _ in $(seq 10); do
    if eval_js 'true' | grep -q '^(true'; then unsafe=1; break; fi
    sleep 1
  done
  if [ -n "$unsafe" ]; then
    say "Shell.Eval: available"
  else
    # Not a PASS: without Eval the menu is never opened and the indicator never inspected.
    say "PARTIAL: Shell.Eval unavailable (unsafe mode not enabled by $HELPER); refreshed via config.toml, menu not opened"
  fi
  local ind="Main.panel.statusArea['$UUID']"
  local calls fx label items error bars
  for fx in $FIXTURES; do
    echo "$fx" > "$STUB_DIR/fixture"
    calls="$(wc -l < "$STUB_DIR/calls.log" 2>/dev/null || echo 0)"
    if [ -n "$unsafe" ]; then
      eval_ok "$ind.refresh(false); 'ok'" "refresh ($fx)" > /dev/null
      sleep 3
    else
      echo "# $fx" >> "$CONFIG"   # the extension re-runs the CLI on config changes
      sleep 5
    fi
    if [ "$(wc -l < "$STUB_DIR/calls.log" 2>/dev/null || echo 0)" -le "$calls" ]; then
      fail "fixture $fx: the extension did not run the CLI"
      continue
    fi
    if [ -n "$unsafe" ]; then
      label="$(eval_ok "$ind._label.text" "label ($fx)")"
      # The indicator's own error (CLI output rejected, a render/alert exception...).
      error="$(eval_ok "String($ind._error ?? '')" "error ($fx)")"
      [ "$error" = '""' ] || fail "fixture $fx: indicator error ${error:-unknown}"
      eval_ok "$ind.menu.open(false); 'ok'" "menu open ($fx)" > /dev/null
      sleep 1
      items="$(eval_ok "$ind.menu._getMenuItems().length" "menu items ($fx)")"
      case "$items" in
        ''|*[!0-9]*|0) fail "fixture $fx: menu has no items (${items:-unknown})" ;;
      esac
      [ "$fx" = coverage ] && check_breakdown
      [ "$fx" = notsetup ] && check_not_set_up "$label"
      eval_ok "$ind.menu.close(false); 'ok'" "menu close ($fx)" > /dev/null
      # An empty label is only fine when the "bars" style drew its mini bars.
      bars="$(eval_ok "$ind._bars.visible ? $ind._bars.get_n_children() : 0" "bars ($fx)")"
      if [ "$label" = '""' ] && [ "${bars:-0}" = 0 ]; then
        fail "fixture $fx: the panel shows neither text nor bars"
      fi
      say "fixture $fx: label $label, bars ${bars:-?}, menu items $items"
    else
      say "fixture $fx: refreshed (menu not opened without Shell.Eval)"
    fi
  done

  if [ "${COMPAT_SKIP_PREFS:-}" = 1 ]; then
    say "prefs: skipped (COMPAT_SKIP_PREFS=1)"
  else
    # The prefs window is a D-Bus activated GTK app: point it at the headless display.
    local display="" sock
    for sock in "$XDG_RUNTIME_DIR"/wayland-[0-9]*; do
      case "$sock" in *.lock) continue ;; esac
      [ -S "$sock" ] && display="${sock##*/}" && break
    done
    gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
      --method org.freedesktop.DBus.UpdateActivationEnvironment \
      "{'WAYLAND_DISPLAY': '${display:-wayland-0}', 'GDK_BACKEND': 'wayland'}" > /dev/null 2>&1
    gnome-extensions prefs "$UUID" > /dev/null 2>&1 || fail "gnome-extensions prefs failed"
    sleep 10
    if grep -q '^config get --json' "$STUB_DIR/calls.log" 2>/dev/null; then
      say "prefs: opened and loaded settings"
    else
      fail "prefs: the window did not load settings (no 'config get --json' call)"
    fi
  fi

  read -r state err <<< "$(ext_state)"
  if [ "$state" != 1 ] || [ -n "$err" ]; then
    fail "extension not active at the end (state=${state:-unknown} error=${err:-none})"
  fi
  kill "$shell_pid" 2>/dev/null
  wait "$shell_pid" 2>/dev/null
}

if [ "${1:-}" = --in-session ]; then
  GNOME="$2"
  in_session
  exit 0
fi

# ---------- outside the D-Bus session: set up, run, then judge the logs ----------
XDG_RUNTIME_DIR="$(mktemp -d)"
chmod 700 "$XDG_RUNTIME_DIR"
export XDG_RUNTIME_DIR
# No system bus in the container, but the shell connects to it at startup (and
# dies without one). An unprivileged second bus daemon stands in: calls to
# logind, accounts, upower... then fail with "not provided by any service".
SYSTEM_BUS_PID="$(dbus-daemon --session --fork --print-pid=1 \
  --address="unix:path=$XDG_RUNTIME_DIR/system_bus_socket")"
export DBUS_SYSTEM_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/system_bus_socket"
trap 'kill "$SYSTEM_BUS_PID" 2>/dev/null' EXIT
mkdir -p "$XDG_DATA_HOME/gnome-shell/extensions/$UUID" "$HOME/.local/bin" "$(dirname "$CONFIG")" "$STUB_DIR"
cp -R "$EXT_SRC/." "$XDG_DATA_HOME/gnome-shell/extensions/$UUID/"
cp -R "$COMPAT/$HELPER" "$XDG_DATA_HOME/gnome-shell/extensions/"
cp "$COMPAT/stub-ai-quota" "$HOME/.local/bin/ai-quota"
chmod 755 "$HOME/.local/bin/ai-quota"
: > "$CONFIG"
: > "$STUB_DIR/calls.log"

dbus-run-session -- "$0" --in-session "$GNOME" > "$SESSION_LOG" 2>&1

echo "== GNOME $GNOME"
cat "$REPORT" 2>/dev/null || echo "FAIL: no report (the session did not run)"
# Our own lines: "ai-quota: ..." warnings, or an error naming the extension
# (D-Bus activation notices that merely mention the uuid are not errors).
PATTERN='JS ERROR|-CRITICAL|ai-quota: |ai-quota@psfranchi\.github\.io.*([Ee]rror|[Ee]xception|[Ff]ail)'
PROTECTED='JS ERROR|ai-quota'
# shellcheck source=tests/compat/versions.sh
. "$COMPAT/versions.sh"
IGNORE="$(compat_ignore_for "$GNOME")${COMPAT_IGNORE:+|$COMPAT_IGNORE}"
all="$(cat "$SHELL_LOG" "$SESSION_LOG" 2>/dev/null | grep -E "$PATTERN" || true)"
hits="$(grep -E "$PROTECTED" <<< "$all" || true)"
others="$(grep -Ev "$PROTECTED" <<< "$all" || true)"
if [ -n "$IGNORE" ] && [ -n "$others" ]; then
  ignored="$(grep -Ec "$IGNORE" <<< "$others" || true)"
  others="$(grep -Ev "$IGNORE" <<< "$others" || true)"
  [ "${ignored:-0}" -gt 0 ] && echo "note: $ignored known-unrelated log line(s) ignored (versions.sh compat_ignore_for)"
fi
hits="$(printf '%s\n%s\n' "$hits" "$others" | sed '/^$/d')"
if [ -n "$hits" ]; then
  echo "FAIL: log lines matching /$PATTERN/:"
  head -n 40 <<< "$hits" | sed 's/^/  /'
fi
echo "-- shell log tail"
tail -n 30 "$SHELL_LOG" 2>/dev/null | sed 's/^/  /'

if [ -z "$hits" ] && [ -s "$REPORT" ] && ! grep -q '^FAIL' "$REPORT"; then
  if grep -q '^PARTIAL' "$REPORT"; then
    echo "RESULT: PARTIAL"
    exit 3
  fi
  echo "RESULT: PASS"
  exit 0
fi
echo "RESULT: FAIL"
exit 1
