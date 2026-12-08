#!/usr/bin/env bash
# GNOME Shell compatibility matrix for the extension (run locally before a
# release; not in CI). One Fedora container per GNOME version, a headless
# shell, a stub ai-quota that prints fixture snapshots.
#
#   tests/compat/run.sh            # the default versions (versions.sh)
#   tests/compat/run.sh 45 50 51   # chosen versions
#
# Needs podman (sudo apt install podman); each version's image is ~1.2-1.4 GB
# (~9 GB for 45-51; `podman image rm` them when done). Containers get no
# network and see only the extension folder and tests/compat/, read-only:
# never your HOME, credentials or real config.
# Logs: tests/compat/out/gnome<N>.log. Env passed to check.sh: COMPAT_IGNORE,
# COMPAT_SKIP_PREFS (see check.sh).
#
# Results: PASS, FAIL, or PARTIAL (no Shell.Eval in that shell, so the menu was
# never opened). PARTIAL makes the exit code non-zero unless COMPAT_ALLOW_PARTIAL=1.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
# shellcheck source=tests/compat/versions.sh
. "$HERE/versions.sh"

if ! command -v podman >/dev/null 2>&1; then
  echo "run.sh: podman not found. Install it first (Debian/Ubuntu: sudo apt install podman)." >&2
  exit 2
fi

read -r -a VERSIONS <<< "${*:-$COMPAT_DEFAULT}"
OUT="$HERE/out"
mkdir -p -- "$OUT"
METADATA="$ROOT/extension/ai-quota@psfranchi.github.io/metadata.json"
declare -a ROWS=()
failed=0

for v in "${VERSIONS[@]}"; do
  log="$OUT/gnome$v.log"
  if ! fedora="$(fedora_for "$v")"; then
    ROWS+=("$v|-|FAIL|unknown GNOME version (add it to versions.sh)")
    failed=1
    continue
  fi
  image="localhost/ai-quota-compat:gnome$v"
  echo "== GNOME $v (Fedora $fedora): building $image" >&2
  if ! podman build -q --build-arg "FEDORA=$fedora" -t "$image" -f "$HERE/Containerfile" "$HERE" > "$log" 2>&1; then
    ROWS+=("$v|$fedora|FAIL|image build failed (see $log)")
    failed=1
    continue
  fi
  echo "== GNOME $v: running checks" >&2
  rc=0
  podman run --rm --network=none --security-opt label=disable \
    -e "COMPAT_IGNORE=${COMPAT_IGNORE:-}" -e "COMPAT_SKIP_PREFS=${COMPAT_SKIP_PREFS:-}" \
    -v "$ROOT/extension/ai-quota@psfranchi.github.io:/src/extension:ro" \
    -v "$HERE:/src/compat:ro" \
    "$image" /src/compat/check.sh "$v" >> "$log" 2>&1 || rc=$?
  case "$rc" in
    0) result=PASS ;;
    3) result=PARTIAL
       [ "${COMPAT_ALLOW_PARTIAL:-}" = 1 ] || failed=1 ;;
    *) result=FAIL; failed=1 ;;
  esac
  listed="listed"
  grep -q "\"$v\"" "$METADATA" || listed="NOT in metadata.json shell-version"
  ROWS+=("$v|$fedora|$result|$listed; log $log")
done

printf '\n%-6s %-7s %-8s %s\n' GNOME Fedora Result Notes
for row in "${ROWS[@]}"; do
  IFS='|' read -r v fedora result note <<< "$row"
  printf '%-6s %-7s %-8s %s\n' "$v" "$fedora" "$result" "$note"
done
exit "$failed"
