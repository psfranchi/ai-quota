@AGENTS.md
@overlays/python-gnome/AGENTS.stack.md

# ai-quota

Shows Claude / Codex subscription usage (5h + weekly windows) in the GNOME top
bar (45–51), the macOS menu bar (SwiftBar), terminal, tmux, waybar and the Claude Code statusline. Written as a
self-owned, auditable replacement for third-party usage widgets.

## Architecture
- `src/ai_quota/` — Python **stdlib only** CLI. The only code that touches credentials.
  - `http.py` — host allowlist, https-only, redirects refused, TLS verified.
  - `creds.py` — read-only credential access (`O_NOFOLLOW`), never writes/refreshes tokens. macOS Keychain via `/usr/bin/security` only (`keychain:<service>`).
  - `providers/<name>.py` — one module per provider: `ID`, `NAME`, `DEFAULT_CREDENTIALS`, `parse()`, `fetch(cfg) -> ProviderResult`.
  - `core.py` — parallel fetch, file lock, cache (`min_fetch_seconds`), offline/stale fallback, history, pace.
  - `pace.py` — burn-rate projection (will a window run out before reset?).
  - `history.py` — JSONL history of percentages only; sparklines + recent rate.
  - `usage_logs.py` — local "what used my quota" breakdown from Claude Code / Codex session logs (read-only, no network),
    plus the logged vs unlogged coverage estimate (history + Codex `rate_limits` meter readings).
  - `usage_query.py` — `ai-quota usage`: pure per-day / per-session token aggregation of `usage_logs.scan()` (read on demand, nothing stored) + coverage; versioned JSON contract.
  - `report.py` — weekly report when a weekly window resets (`reports.jsonl`, append-only, 12 per provider); `last_report` in the snapshot.
  - `render.py` — `status` / `line` / `waybar` / `statusline` / `swiftbar` formats (SwiftBar text escaped via `_sb`).
  - `advise.py` — `ai-quota advise`: pure verdicts (ok/low/out/unknown) and the engine to send delegated work to (cache only), plus the opt-in `[local]` route for summarize / locate.
  - `claude_hook.py` — `hook claude-pretool` output (`additionalContext` only, never a permission decision) and the
    opt-in `~/.claude/settings.json` entry edit (`setup claude-hook --add|--remove`, our entry = exact command).
  - `alerts.py` — port of the extension's `_handleAlerts` for macOS; delivers via `/usr/bin/osascript` argv.
- `extension/ai-quota@psfranchi.github.io/` — GNOME Shell 45–51 ESM extension. Runs `ai-quota json`, renders it, sends notifications. **Must never read credentials or do network I/O.**
  - `prefs.js` — preferences window (Adw/Gtk4). Only runs `ai-quota config get --json` / `config set` (argv, no shell); the CLI owns validation and writes `config.toml`. **Also must never read credentials or do network I/O.**
- `macos/ai-quota.5m.sh` — SwiftBar plugin; only runs `~/.local/bin/ai-quota swiftbar`. **No network or credentials.** Keep its `# ai-quota-swiftbar-plugin` marker line (install/uninstall identify it by that).
- `agent-skill/<name>/SKILL.md` — user-level agent skills `quota-dispatch` (route delegated work by quota) and
  `usage-impact` (before/after usage comparison via `ai-quota usage --json`), copied by `install.sh` (`SKILLS=(…)`
  in `install.sh` / `uninstall.sh`) to `~/.claude/skills/` and `~/.agents/skills/`. Keep each one's
  `<!-- ai-quota-skill:` marker line (install/uninstall identify them by that).
- `bin/ai-quota` — launcher that runs from this checkout (no pip install).
- `tests/compat/` — podman GNOME 45–51 matrix (`run.sh`, `Containerfile`, `check.sh`, stub CLI + fixtures; version map in `versions.sh`). Local only, not CI.

## Commands
- Tests: `python3 -m unittest discover -s tests -v`
- Run: `./bin/ai-quota [status|json|line|waybar|statusline|doctor|history|breakdown|report|config] [--force]`; `./bin/ai-quota advise [--current claude|codex] [--task summarize|locate|other] [--json]` (cache only, no `--force`; `--task` + `[local]` config = opt-in local route)
- Usage over time: `./bin/ai-quota usage [--project NAME] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--by day|session] [--provider claude|codex] [--json]` (local logs read now, no `--force`)
- JS syntax check: `cp extension/ai-quota@psfranchi.github.io/extension.js /tmp/x.mjs && node --check /tmp/x.mjs` (same for `prefs.js`)
- Install for user: `./install.sh` (pinned copy of committed HEAD; `--dev` symlinks the working tree; Wayland needs re-login to load the extension; macOS: skips GNOME, installs the SwiftBar plugin)
- Extension logs: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-quota|JS ERROR'`

## Security rules (non-negotiable)
1. No third-party dependencies (Python or JS). Stdlib / GNOME libs only.
2. Never write, refresh, copy, log or print tokens. Credential files are opened read-only.
   Keychain read via `/usr/bin/security` only (argv, no shell, timeout, minimal env); its output is never stored, logged or put in an error.
3. New network hosts must be added to `http.ALLOWED_HOSTS` explicitly, with a comment, and must be the provider's own API.
4. Error strings must not include headers or response bodies that might echo tokens.
5. Cache/history store only percentages, timestamps, plan names and spend/credit amounts — no emails/account ids/tokens.
   The usage breakdown (`usage_logs.py`, reads local session logs read-only) may also store project folder
   *basenames*, model families and token-derived units — never full paths, message text, session/request ids or account ids.
6. Agents working in this repo must NOT read `~/.claude/.credentials.json` or `~/.codex/auth.json`.
   Use fixtures in `tests/fixtures/`; to inspect live API shapes, print key names/types only.

## Conventions
- Every provider change needs a fixture + parse test in `tests/test_core.py`.
- Keep the JSON snapshot backwards-compatible (bump `core.SCHEMA_VERSION` if not); the extension depends on it.
- Renamed from `ai-credits` in 0.6.1. The old name stays only in historical CHANGELOG entries, the one-time
  data-folder move (`paths.migrate_legacy`, called first in `cli.main`), the old-install cleanup in
  `install.sh` / `uninstall.sh`, and their tests.
- Skills: `.claude/skills/add-provider` (new vendor), `.claude/skills/install` (install/debug).
