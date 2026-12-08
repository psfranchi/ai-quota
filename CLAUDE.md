@AGENTS.md
@overlays/python-gnome/AGENTS.stack.md

# ai-credits

Shows Claude / Codex subscription usage (5h + weekly windows) in the GNOME top
bar, terminal, tmux, waybar and the Claude Code statusline. Written as a
self-owned, auditable replacement for third-party usage widgets.

## Architecture
- `src/ai_credits/` — Python **stdlib only** CLI. The only code that touches credentials.
  - `http.py` — host allowlist, https-only, redirects refused, TLS verified.
  - `creds.py` — read-only credential access (`O_NOFOLLOW`), never writes/refreshes tokens.
  - `providers/<name>.py` — one module per provider: `ID`, `NAME`, `DEFAULT_CREDENTIALS`, `parse()`, `fetch(cfg) -> ProviderResult`.
  - `core.py` — parallel fetch, file lock, cache (`min_fetch_seconds`), offline/stale fallback, history, pace.
  - `pace.py` — burn-rate projection (will a window run out before reset?).
  - `history.py` — JSONL history of percentages only; sparklines + recent rate.
  - `usage_logs.py` — local "what used my quota" breakdown from Claude Code / Codex session logs (read-only, no network),
    plus the logged vs unlogged coverage estimate (history + Codex `rate_limits` meter readings).
  - `report.py` — weekly report when a weekly window resets (`reports.jsonl`, append-only, 12 per provider); `last_report` in the snapshot.
  - `render.py` — `status` / `line` / `waybar` / `statusline` formats.
- `extension/ai-credits@local/` — GNOME Shell 47–50 ESM extension. Runs `ai-credits json`, renders it, sends notifications. **Must never read credentials or do network I/O.**
  - `prefs.js` — preferences window (Adw/Gtk4). Only runs `ai-credits config get --json` / `config set` (argv, no shell); the CLI owns validation and writes `config.toml`. **Also must never read credentials or do network I/O.**
- `bin/ai-credits` — launcher that runs from this checkout (no pip install).

## Commands
- Tests: `python3 -m unittest discover -s tests -v`
- Run: `./bin/ai-credits [status|json|line|waybar|statusline|doctor|history|breakdown|report|config] [--force]`
- JS syntax check: `cp extension/ai-credits@local/extension.js /tmp/x.mjs && node --check /tmp/x.mjs` (same for `prefs.js`)
- Install for user: `./install.sh` (pinned copy of committed HEAD; `--dev` symlinks the working tree; Wayland needs re-login to load the extension)
- Extension logs: `journalctl --user -b -o cat /usr/bin/gnome-shell | grep -iE 'ai-credits|JS ERROR'`

## Security rules (non-negotiable)
1. No third-party dependencies (Python or JS). Stdlib / GNOME libs only.
2. Never write, refresh, copy, log or print tokens. Credential files are opened read-only.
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
- Skills: `.claude/skills/add-provider` (new vendor), `.claude/skills/install` (install/debug).
