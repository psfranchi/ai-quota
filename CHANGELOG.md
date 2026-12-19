# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.9.0] - 2026-12-19

### Added
- Local route in `ai-quota advise` (opt-in, off by default): `--task summarize|locate|other`
  (default `other`) and a new `[local]` config section (`enabled`, `provider = "ollama"`, `model`,
  `tasks`). When enabled and the task is listed, the JSON says `"route": "local"`; otherwise
  `route` equals `prefer`. The JSON stays `version: 1` with only additive keys (`task`, `route`,
  `local`); `prefer`, `switch` and the exit code are unchanged. The text output adds
  `; local: <model> for <task>`. Config only: Ollama is never contacted or probed by ai-quota.
  Invalid `[local]` values (a model name must start with a letter or digit), unknown keys and an
  empty `tasks` list disable the route with a warning; `advise` re-checks the provider and model
  name before putting them in its output.
- `quota-dispatch` skill: a local step for summarize / locate work (Ollama API or
  `codex exec --oss --local-provider ollama -s read-only`), with verification rules, a fallback
  to the normal route, and setup notes (a ≥32k `num_ctx` model variant, an explicit tag). Never
  for builds, edits, reviews, security work or verification.

## [0.8.0] - 2026-12-19

### Added
- `ai-quota usage [--project NAME] [--since D] [--until D] [--by day|session] [--provider …] [--json]`:
  raw token use (input, cache write, cache read, output) per day or per session over any period the
  local Claude Code / Codex logs still cover, read on demand (nothing stored). Subagent tokens
  count in the totals but never as sessions; a resumed session stays one session. `--json` is a
  versioned contract (`kind: ai-quota.usage`, `version: 1`) with `coverage` (`oldest`,
  `truncated`, `partial`) and join keys `project` + `date` / `start` for other tools.
  Messages (including "breakdown disabled", exit 1) go to stderr, so `--json` stdout is only JSON.
- `usage-impact` agent skill (installed next to `quota-dispatch`; `install.sh` / `uninstall.sh`
  now handle a list of skills): compares equal before/after periods around a date, led by the
  median first-message cache write per session, with sample sizes and no verdict under 10 sessions
  per side.
- Log parsing yields raw token counts per turn, including Codex `cache_write_input_tokens`; the
  breakdown's weighted units are unchanged.

### Fixed
- Breakdown: Claude log lines with neither a message id nor a request id are no longer merged
  into one turn (they were de-duplicated as if they were the same message).
- A huge or non-finite token count in a log (e.g. `1e999`, a 400-digit number) is ignored instead
  of crashing the parser or emptying the breakdown.

### Changed
- `install.sh` / `uninstall.sh` treat a skill as ours only when the `<!-- ai-quota-skill:` marker
  starts the line right after its frontmatter (a skill that merely quotes the marker is left alone).

## [0.7.3] - 2026-12-19

### Changed
- GNOME extension: a provider that is not set up on this machine (`not_set_up` in the snapshot) is
  left out of the top bar, notifications, "Copy summary" and "Open usage page", and the menu shows
  one dim "Claude: not set up on this machine (run `claude` once to log in)" line, as SwiftBar
  and the CLI have since 0.7.1 (no more `Claude ?`).

## [0.7.2] - 2026-12-19

### Changed
- CI: the macOS job (Python 3.11 only) runs only on manual dispatch ("Run workflow"); free macOS
  runners queued past the timeout and failed every push. Run it before a release.
- Breakdown: the part of a window that can't be split between this computer and elsewhere (a rise
  between two readings far apart) now reads `~10% can't split (no readings at the time; this
  computer or elsewhere)` (`can't split` short, `can't split (no readings at the time)` in
  `ai-quota breakdown`), instead of `unknown (computer was off or not tracking)`.

### Fixed
- `doctor`: a credentials path that is a dangling (or looping) symlink shows `[broken link]`
  instead of `[not set up]`, and a path that cannot be checked shows `[unreadable]`; decided from
  `lstat` only, the file is never opened. The Keychain denied error now reads "Keychain access
  denied" (a missing item has been "not set up" since 0.7.1).
- 24h trend: when the first reading of a window is more than 30 minutes after the window started
  (computer off, used elsewhere), it reads `+4% since 13:28` / `no change since 13:28` instead of
  `since reset` / `no change`.

## [0.7.1] - 2026-12-10

### Changed
- SwiftBar menu contrast: macOS draws menu lines without an action as disabled (grey), so every
  info line now carries an explicit `color=<light>,<dark>` pair: provider headers and
  `by project` headings `#1d1d1f,#f5f5f7`, secondary lines (pace, 24h, remind, breakdown rows,
  hints, extras, "Updated") `#48484a,#d1d1d6`. Window lines take their severity colour as a
  light/dark pair (normal green `#1f883d,#4ec267`, warning `#b25000,#ffb340`, critical
  `#d70015,#ff6961`); the title keeps colouring only warning / critical. Menu bars use `▁` for the
  empty part instead of the faint `░` (the terminal `status` view is unchanged). No ANSI in the
  SwiftBar output. A `color` parameter that is not `#rrggbb` or a `#light,#dark` pair is dropped.

### Fixed
- A provider with no login on this machine is "not set up" instead of an error: a missing
  credentials file, or a missing Keychain item (`security` exit 44: errSecItemNotFound -25300
  & 0xFF). The snapshot keeps `status: "error"` (schema unchanged; the GNOME extension shows it
  as before) and adds `"not_set_up": true` only for such a provider. The SwiftBar title,
  `line`, `statusline` and waybar text leave it out; the SwiftBar menu and `status` show one dim
  line ("Claude: not set up on this machine (run `claude` once to log in)"); `doctor` says
  `[not set up]`; no alerts; `advise` rates it `unknown` (never switched to); no last-known data
  is kept for it. Keychain **Deny**, a timeout or other `security` failures stay an error with
  the existing hint.

## [0.7.0] - 2026-12-10

### Added
- `ai-quota advise [--current claude|codex] [--json]`: which engine has room for delegated work.
  Per provider a verdict (`ok`, `low` from `crit_pct` or a pace that runs out before reset,
  `out` at 100%, `unknown` when not ok, stale or the snapshot is over 15 min old), the headroom
  and the binding window. With `--current` it stays on that engine unless it is `low`/`out` and
  the other one is `ok`; it never switches to or away from `unknown`. `--json` prints one compact
  line (no emails or ids). Only the main `session` / `weekly` windows count (not per-model or
  Codex `review_*` windows). Served from the cache only (no lock wait, no fetch, no network; `--force`
  is refused); a missing or stale cache starts a detached background refresh. A snapshot dated in
  the future is `unknown`. Exit 1 when no provider is usable or the best one is `out`.
- `quota-dispatch` agent skill, installed by `install.sh` for Claude Code
  (`~/.claude/skills/`) and Codex (`~/.agents/skills/`): before delegating, check
  `ai-quota advise`; when `switch` is true, read-only work (`codex exec -s read-only`, `claude -p`
  without a permission mode) goes to the other engine automatically, build/write work
  (`-s workspace-write`, `--permission-mode acceptEdits`) only after asking the user. Briefs go on
  stdin and tell the other engine not to read credential files. Delegated work leaves the calling
  engine's permission rules and hooks, and the brief plus what the other engine reads go to the
  other vendor (documented in the skill and README).
  Only a skill folder carrying the `ai-quota-skill` marker is replaced or removed.
- `ai-quota hook claude-pretool`: a Claude Code `PreToolUse` hook for the subagent tool that adds
  an `additionalContext` note when the other engine has more room. The note steers the next
  delegation only (the current call proceeds; read-only work may move, build work after asking).
  Cache only, never a permission decision, always exit 0 (also with `--force`). A missing or stale cache (older than `min_fetch_seconds`) starts a detached
  background `ai-quota json` (argv only, minimal env plus proxy / CA-bundle variables, never
  waited on), debounced by the fetch
  lock and a `refresh.spawned` stamp in the cache folder, so the next spawn sees fresh data.
- `./install.sh --claude-hook` (opt-in) / `ai-quota setup claude-hook --add|--remove`: adds or
  removes that hook entry in `~/.claude/settings.json` (other settings and the file mode kept,
  atomic write, one backup taken from the bytes read, invalid JSON, a symlink / non-regular file
  or a file changed meanwhile refused). `uninstall.sh` removes only ours, using a Python 3.11+
  found the same way as `install.sh`.

## [0.6.2] - 2026-12-09

### Changed
- GNOME popup: the "where did my usage come from" lines moved out of the window rows into a
  collapsed **Usage breakdown** item per provider (shown only when there is something in it).
  Expanded, it lists per window `7d — by project (this computer)`, one line per project with its
  share, then `~41% not from this computer (web, cloud or another machine)` and
  `~10% unknown (computer was off or not tracking)` (each from 5% of the window, as before).
  It stays open across refreshes and reopening the menu (kept in memory only).
- Plainer wording everywhere: "of logged use" became "by project", "unlogged" became
  "not from this computer" and "unattributed" became "unknown". `ai-quota status` shows an
  indented by-project block under each window; the SwiftBar menu gets a "Usage breakdown"
  submenu per provider; the one-line weekly report text uses the short form
  (`by project: alpha 75% · beta 25% — ~39% not from this computer`).
- Project shares are rounded so they add up to 100% (largest remainder), in the CLI and the
  extension.
- A window with no reset time says `not started` when nothing is used yet, or
  `reset time unknown` when it has usage, instead of `resets ? · in ?` (GNOME popup, copied
  summary, `status`, `statusline`, waybar tooltip, SwiftBar).
- SwiftBar escaping also neutralises a leading `-` after indentation.

## [0.6.1] - 2026-12-08

### Changed
- Renamed to **ai-quota** (it shows subscription limits, not paid credits). Entries below keep
  the old name `ai-credits` for the releases they describe.
  - Command `ai-quota` (`bin/ai-quota`), Python package `ai_quota`. There is no `ai-credits` alias.
  - GNOME extension UUID `ai-quota@psfranchi.github.io` (was `ai-credits@local`), name "AI Quota".
  - Data folders `~/.config/ai-quota`, `~/.cache/ai-quota`, `~/.local/state/ai-quota`; pinned
    copies in `~/.local/share/ai-quota/`.
  - SwiftBar plugin `macos/ai-quota.5m.sh` (marker `# ai-quota-swiftbar-plugin`).
  - The provider User-Agents (`claude-cli/…`, `codex-cli`) are unchanged.

### Added
- Data migrates automatically: once the old install is gone (no working `~/.local/bin/ai-credits`;
  a dangling link doesn't count), `ai-quota` renames each old `ai-credits` config / cache / state
  folder to the new name on its next run, but only when the new one does not exist yet and the
  old one is a real directory (not a symlink) owned by you and not writable by group or others.
  It never merges or overwrites a non-empty folder, and prints one line per moved folder on
  stderr. An old config / state folder left behind, or a still-present old install, is reported
  by `ai-quota doctor` as a failure; a left-over old cache folder is only a note.
  The extension's `notified.json` moves with the cache folder, so alerts don't fire again; if
  the new cache folder already exists (the new CLI ran before `install.sh`), only that file is
  moved into it, when it has none.
- `install.sh` removes the old install. It first checks that the new CLI starts (on failure
  nothing is touched), then drops `ai-credits@local` from `enabled-extensions`, links the new
  install, removes the `~/.local/bin/ai-credits` and `ai-credits@local` extension links (only
  when they point into `~/.local/share/ai-credits/` or to their old path in this checkout), and
  after `init-config` succeeded the old pinned copies (`backup-*` folders are kept) and on macOS
  the old SwiftBar plugin if it carries the old marker and the plugin folder is private. If a
  working `~/.local/bin/ai-credits` that isn't ours is left, it stops before `init-config` with
  the `rm` command to run, then re-run it. "Extension pre-enabled" is printed only when it
  changed `enabled-extensions`. `uninstall.sh` removes the same old-name leftovers by the same rules.
- The extension's `metadata.json` links the GitHub repository (`url`:
  https://github.com/psfranchi/ai-quota); the README install steps start with `git clone`.

## [0.6.0] - 2026-12-08

### Added
- GNOME Shell 45 and 46 support (`shell-version` 45–51, verified with `tests/compat` before
  release). The notification fallback uses the GNOME 45 `MessageTray` API there (positional
  `Source` / `Notification`, `showNotification`) and the property-object API on 46+, picked from
  `misc/config.js` `PACKAGE_VERSION`. Refresh and alert errors are now logged
  (`ai-credits: …`), and an alert error no longer hides fresh data.
- `tests/compat/`: a podman matrix (`run.sh [45 46 …]`) that runs the extension in a headless
  GNOME Shell per version (Fedora 39–44; map in `versions.sh`) against a stub `ai-credits` with
  fixture snapshots (no credentials, no network, HOME not mounted). It checks the extension is
  ACTIVE over D-Bus, refreshes every fixture, checks the indicator has no error and the menu has
  items (`Shell.Eval`; without unsafe mode the result is PARTIAL), opens the preferences window,
  and fails on `JS ERROR`, `CRITICAL` or ai-credits log lines. The container gets an
  unprivileged stand-in system bus and a test-only `unsafe-mode@compat` helper extension for
  `Shell.Eval`; known-unrelated lines from missing system services are listed per version in
  `versions.sh`. Run locally before a release (not in CI).
- macOS (**beta**: built and unit-tested (including a macOS CI job), not yet verified on a real Mac):
  - Claude credentials from the Keychain: `credentials = "keychain:<service>"` under `[claude]`,
    and the default on macOS when `~/.claude/.credentials.json` is missing
    ("Claude Code-credentials"). Read only via `/usr/bin/security find-generic-password -s <service> -w`
    (argv, no shell, 60 s timeout for the access prompt, minimal environment, service name
    `[A-Za-z0-9 ._-]`); the output stays in memory and errors never include it. The fetch
    deadline grows by that 60 s when the Keychain is used. `ai-credits doctor` explains the Allow /
    Always Allow prompt and never probes the Keychain itself.
  - `ai-credits swiftbar` and `macos/ai-credits.5m.sh`: a SwiftBar menu bar plugin with the
    GNOME menu's rows, the title following `[gnome] panel_style`, and Refresh / Copy summary /
    Open usage page / Open settings file actions (fixed argv only, argument characters from an
    allowlist; all text escaped so `|`, newlines, U+2028/2029 or leading dashes can't add actions
    or lines, and `:shortcodes:` stay literal). A failure still prints a minimal valid item.
  - `ai-credits notify` (and every `ai-credits swiftbar` run): the GNOME extension's alerts
    (thresholds, pace, unused reminder, limit reset, weekly report) as macOS notifications via
    `/usr/bin/osascript` with title and body passed as arguments; one that could not be
    delivered is retried next time. State in `~/.cache/ai-credits/notified-cli.json` (mode 600).
    A no-op with a message on other systems.
  - `install.sh` / `uninstall.sh` on macOS skip the GNOME steps and install / remove the SwiftBar
    plugin, recognised by a marker line (never a symlink or another file; refused in a plugin
    folder others can write to).
  - CI: a `macos-14` job (unit tests, compileall, shellcheck).
- `ai-credits doctor` hints that Codex may be using keyring storage when `~/.codex/auth.json` is missing.

### Changed
- `install.sh` / `uninstall.sh` no longer need GNU `find`, `date +%N`, `date -r` or
  `realpath -m`: pruning and path resolution moved into small embedded `python3` helpers (same
  behaviour; a fractional INSTALLED_AT now compares as a real fraction). Pinned copies include
  `macos/`.
- The launcher exits with a clear message on Python older than 3.11; `install.sh` checks for
  Python 3.11+ up front (on macOS it looks in the Homebrew / python.org locations first) and runs
  all embedded Python isolated (`python3 -I`).
- `render.clean()` also strips Unicode format characters (bidi overrides, zero-width) and the
  line / paragraph separators U+2028 / U+2029.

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
