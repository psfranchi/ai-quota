# shellcheck shell=bash
# The one place that maps a GNOME Shell major version to the Fedora release
# that ships it (sourced by run.sh). Add a line when a new release appears.
#
#   GNOME  Fedora
COMPAT_MAP="
45 39
46 40
47 41
48 42
49 43
50 44
51 45
"
# Versions tested when run.sh gets no arguments (every listed shell-version).
# shellcheck disable=SC2034  # used by run.sh
COMPAT_DEFAULT="45 46 47 48 49 50 51"

# fedora_for <gnome major>: print the Fedora release, or fail if unknown.
fedora_for() {
  local gnome fedora
  while read -r gnome fedora; do
    if [ -n "$gnome" ] && [ "$gnome" = "$1" ]; then
      echo "$fedora"
      return 0
    fi
  done <<< "$COMPAT_MAP"
  return 1
}

# Known-unrelated log lines per GNOME version (extended regex), caused by the
# system services a container lacks (logind, accountsservice, upower, ...).
# check.sh drops matching lines, but never a line containing "JS ERROR" or
# "ai-quota": those always count. Keep each entry specific.
compat_ignore_for() {
  local common='Could not get a proxy for user [0-9]+: .*org\.freedesktop\.login1'
  case "$1" in
    # evolution-calendar-factory (evolution-data-server) noise on Fedora 41,
    # not ours.
    47) echo "$common|e-data-server-CRITICAL" ;;
    *) echo "$common" ;;
  esac
}
