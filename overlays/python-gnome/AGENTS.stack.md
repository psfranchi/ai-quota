# Stack brief (`python-gnome`)

## Identity

- Stack name: `python-gnome`
- Language / runtime: Python 3.11+ (stdlib only, `tomllib`), GJS ES modules for GNOME Shell 45–51; macOS via SwiftBar
- Framework: none. Python CLI plus a GNOME Shell extension (St / Clutter / PopupMenu)

## Layout

- CLI code: `src/ai_credits/` (providers in `src/ai_credits/providers/`), launcher `bin/ai-credits`
- Extension: `extension/ai-credits@local/` (`extension.js`, `prefs.js`, `stylesheet.css`, `metadata.json`)
- macOS: `macos/ai-credits.5m.sh` (SwiftBar plugin), `src/ai_credits/alerts.py` (osascript notifications)
- Tests: `tests/test_core.py`, fixtures in `tests/fixtures/` (fake data only); GNOME compat matrix in `tests/compat/` (podman, local only)
- Config: `~/.config/ai-credits/config.toml` (defaults in `src/ai_credits/config.py`). No `.env`.
- Credentials read (never by agents): `~/.claude/.credentials.json`, `~/.codex/auth.json`; macOS Keychain item `Claude Code-credentials`

## Canonical commands

Prefer the `stack-commands` skill. Summary:

| Action | Command |
|--------|---------|
| Test | `python3 -m unittest discover -s tests -v` |
| Lint / syntax | `python3 -m compileall -q src tests && node --check <.mjs copies of extension.js and prefs.js> && shellcheck install.sh uninstall.sh` |
| Run | `./bin/ai-credits [status\|json\|line\|waybar\|statusline\|doctor\|history\|breakdown\|config] [--force]` |
| Build / install | `./install.sh` (pinned copy of committed HEAD; `--dev` = live symlinks; Wayland needs a re-login for extension changes) |

## Conventions

- Preferred: one module per provider with a pure `parse()` plus `fetch(cfg) -> ProviderResult`. Every parse change gets a fixture and a test.
- Banned: third-party packages (pip/npm); network or credential access in `extension.js` or `prefs.js` (prefs only runs `ai-credits config get/set`); writing or refreshing token files; new hosts without an `http.ALLOWED_HOSTS` entry.
- Testing: unit tests must not hit the network or a real Keychain (mock `subprocess.run`). Mock providers and use temp XDG dirs (see `CollectTests`). The extension can't be unit-tested; verify via `tests/compat/run.sh` and `journalctl` after re-login.
- Security rules in `CLAUDE.md` are non-negotiable; the `security` agent checks them.

## Wire-up

1. Root `AGENTS.md` Stack section points here
2. `skills/stack-commands/` copied to `.agents/skills/stack-commands/`
3. `python3 scripts/agentic_sync.py` renders the rest
