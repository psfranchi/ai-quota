# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.5.0] - 2026-12-08

### Added
- Weekly report: when a provider's weekly window resets, `ai-credits` writes a report of the window
  that ended (final %, busiest local weekday, whether it hit the limit or the pace warned, top 3
  logged projects, logged vs unlogged share, change vs the previous week) to
  `~/.local/state/ai-credits/reports.jsonl` (append-only, mode 600, last 12 per provider). One per
  (provider, reset time). When a reset was missed, the next fetch builds the report of the latest
  ended week that history holds at least two readings of (older weeks are not filled in).
  - `ai-credits report [--provider claude|codex] [--all]` prints it.
  - The snapshot gains an additive `last_report` per provider (schema stays 1).
  - The GNOME extension sends one notification per report and shows "Last week 64% · busiest Thu"
    in the menu (and in Copy summary) for 8 days after the week ended. `[general] weekly_report`
    (also in the preferences window and `config set`) set to false turns both off; reports are
    still recorded.
- Logged vs unlogged coverage: each window gets an additive `coverage`
  (`logged_pct`, `unlogged_pct`, `unattributed_pct`, `approx`; the three sum to the used %). A rise
  of the window's % between two readings is logged when this machine's Claude Code / Codex logs
  show token activity between readings at most 30 min apart, unlogged when they show none (web,
  cloud tasks, other machines), and unattributed when there was activity but the readings are
  further apart. `approx` is true when anything is unattributed. From 5% of the window the
  breakdown line adds "— unlogged ~35% (web/cloud/other machine) · unattributed ~10% (machine was
  off or not tracking)"; `ai-credits breakdown` adds rows for both, and the per-project estimates
  (CLI and snapshot) share only the logged part.
- Codex: the quota meter readings in the session logs (`rate_limits` used % and reset time) are
  kept in the log index, numbers only (stored when the % changes, or every 10 min), as extra
  readings for the Codex coverage. A reading alone is not local activity.
  The log index format is now 3, so it is rebuilt once after upgrading.
- `ai-credits doctor` lists `reports.jsonl` under the files written.

### Changed
- GNOME extension metadata: `version` 5, `version-name` "0.5.0".
- The JSON snapshot (cache file and `ai-credits json`) is always strict JSON: a non-finite number
  (NaN, Infinity) becomes `null`, so it can never break the extension's parser.

## [0.4.0] - 2026-12-08

### Added
- Preferences window in GNOME's Extensions app (AI Credits → ⚙, new `prefs.js`): panel style,
  refresh interval, alert thresholds, pace and unused-quota reminders, and which providers and
  the breakdown are enabled. It only runs the local CLI; it never reads credentials, never
  touches the network and never writes `config.toml` itself.
- `ai-credits config get [--json]` / `ai-credits config set SECTION.KEY VALUE` for an allowlist of
  UI-editable settings. `set` validates the value, edits just that line of `config.toml` (comments,
  CRLF line endings and everything else kept; a new key goes after the section's last setting),
  checks the result parses to exactly that change and writes it atomically (mode 600). Credential and session-log paths can't be set this way.
- `[gnome] panel_style`: `percent` (default), `bars` (tiny 5h and weekly bars per provider) or
  `compact` (only the worst %). Additive `settings.panel_style` in the snapshot; schema stays 1.
- The extension watches `config.toml` (change events only) and refreshes within seconds of an edit.
  Without a new fetch: a cached snapshot is served with the current settings and severities.

### Changed
- Breakdown wording: "of logged use: ai_credits 62% · notes 25% · other 13%" (shares of the usage
  logged on this machine) instead of "mostly … ~38%", which credited the whole window to local logs.
  `ai-credits breakdown` adds a note that web, desktop and other machines aren't included.
- `ai-credits breakdown` no longer updates the log index itself (outside the fetch lock); the
  regular fetch does, forced when the index is older than `min_fetch_seconds`. Offline windows that
  have reset since are skipped.
- `notify_pcts` takes at most 20 thresholds. "Refresh now" forces a fetch at most once a minute.
- GNOME extension metadata: `version` 4, `version-name` "0.4.0".

### Fixed
- Codex: a resumed or forked session file that starts with the earlier session's running total no
  longer counts that whole session again; its first event counts only that turn. Events copied
  verbatim from an earlier file are counted once across files (keyed by timestamp and running
  total). The log index format is now 2, so it is rebuilt once after upgrading.
- A session log recreated at the same path (and inode) is re-parsed from the start (the index now
  keeps a short hash of each file's first 4 KiB).
- No "% unused" reminder from out-of-date (offline) data.
- `uninstall.sh` removes `~/.local/bin/ai-credits` and the extension link only when they point into
  an installed copy or this checkout; a link to anything else is left in place with a warning.

## [0.3.0] - 2026-11-29

### Added
- "What's using my quota": an estimated per-project breakdown of each window from the local
  Claude Code / Codex session logs (read-only, no network). The terminal and the GNOME menu show
  "mostly ai_credits ~38% · notes ~12% · other ~4%" under each window; new `ai-credits breakdown
  [--window 5h|week]` prints a fuller table. Only the minute, project folder basename, model family
  and token-derived units are kept, in `~/.cache/ai-credits/logindex.json` (incremental, mode 600).
  New `[breakdown]` config section (`enabled`, `claude_logs`, `codex_logs`). Additive `top` key per
  window in the JSON snapshot; schema stays 1.
- Use-it-or-lose-it reminder: a notification (once per window) and a status note when a weekly
  window resets within `remind_hours` (default 12) with at most `remind_max_used_pct` (default 50)
  used. New `[general]` keys `remind_unused`, `remind_hours`, `remind_max_used_pct`; additive
  `remind` key per window and `settings.remind_unused` in the snapshot.
- `doctor` lists the session log directories read and the log index written.

### Changed
- `install.sh` writes `INSTALLED_AT` into each pinned copy and prunes by it (folder mtime for
  older copies), so reinstalling an older revision counts as the newest.
- GNOME extension metadata: `version` 3, `version-name` "0.3.0".

### Fixed
- Pace: a short burst no longer triggers a false "Tight" on weekly windows. The recent burn rate
  is projected over the next 5 h at most; the window average covers the rest of the window.
- `uninstall.sh` deleted the whole `~/.local/share/ai-credits`, including the `backup-*` folders
  `install.sh` made of your own files. It now removes only the pinned copies and says where the
  backups are; `~/.local/bin/ai-credits` is removed only if it is a symlink.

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
