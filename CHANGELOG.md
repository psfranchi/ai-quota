# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-11-28

### Added
- `ai-credits --version` prints the version plus the installed revision (`rev <12 hex>`) or `dev`.
- Early pace warning: a window projected to reach `pace_warn_pct` (default 85) by reset shows
  "Tight: ~N% by reset". New `[general] pace_warn_pct` config key (1-100).
- `install.sh` prunes old pinned copies, keeping the current revision plus the 2 most recent others.
  `backup-*` directories are never touched; `--dev` never prunes.
- Readable 24h trend per window (`trend_text` in the JSON snapshot, additive; schema stays 1):
  "+5% since reset", "+12% in 24h", "+3% since 14:05" or "no change", counted within the
  current window instance only. The GNOME menu shows it instead of the sparkline; `status`
  shows both.
- Sandboxed installer test, release consistency test, MIT `LICENSE`, GitHub Actions CI.

### Changed
- GNOME extension metadata: `version` 2, `version-name` "0.2.0"; removed the local `url`.
- Install docs describe the pinned copy of committed HEAD (`--dev` = live symlinks).

### Fixed
- The "high" pace status was unreachable (any ratio above 1.2 already projected past 100%).
- Calmer early-window prediction: no projection until max(30 min, 3% of the window) has
  elapsed, unless 20% or more is already used (a 1% blip right after a reset no longer
  shows "Pace OK — ~28% by reset").

## [0.1.0] - 2026-11-28

### Added
- Initial release: Claude and Codex 5h / weekly usage in the GNOME top bar, terminal, tmux,
  waybar and the Claude Code statusline. Stdlib-only CLI with host allowlist, read-only
  credential access, cache, offline fallback, history and burn-rate projection.
- `install.sh` installs a pinned copy of the committed HEAD; `--dev` links the working tree.
