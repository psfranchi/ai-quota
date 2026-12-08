# ai-credits

Your own Claude + Codex usage meter for the GNOME top bar, terminal, tmux, waybar and
the Claude Code statusline. It was inspired by wilfison/ai-usagebar and written from
scratch so you can audit every line that touches your credentials.

## Install
```sh
./install.sh          # pinned copy of the committed HEAD, no sudo, no downloads
# Wayland: log out and back in once so GNOME loads the extension
ai-credits            # terminal view
ai-credits doctor     # shows exactly what is read, written and contacted
```

`./install.sh` copies the **committed** `bin/`, `src/` and `extension/` (via `git archive HEAD`)
to `~/.local/share/ai-credits/<rev>/` and links `~/.local/bin/ai-credits` and the GNOME
extension to that copy. Uncommitted edits are refused ("commit first"), so nothing in the
working tree runs with access to your credentials until you commit and reinstall.
`ai-credits doctor` prints the installed revision.

`./install.sh --dev` links the working tree directly instead (every edit is live; meant for
development only). `./uninstall.sh` removes the links, the installed copies and the
extension from GNOME's enabled list.

## Upgrading
```sh
git pull && ./install.sh                 # new pinned copy; keeps the 2 previous ones
git checkout v0.1.0 && ./install.sh      # roll back to a tagged release
ai-credits --version                     # e.g. "ai-credits 0.3.0 (rev 1a2b3c4d5e6f)"
```
Wayland: log out and back in after an upgrade that changes the extension. See `CHANGELOG.md`.

## Commands
| command | output |
|---|---|
| `ai-credits` / `status` | bars, reset countdowns, pace, 24h trend |
| `ai-credits json` | full snapshot (used by the extension) |
| `ai-credits line` | `Claude 2%/5% · Codex 4%/26%` for tmux/scripts |
| `ai-credits waybar` | waybar custom-module JSON |
| `ai-credits statusline` | Claude Code status line |
| `ai-credits history --hours 48` | trends from local history |
| `ai-credits breakdown [--window 5h\|week]` | estimated share of each window per project and model |
| `ai-credits config get` / `config set SECTION.KEY VALUE` | read / change the settings the preferences window offers |
| `ai-credits --force …` / `ai-credits json --force` | skip the 60 s cache |

Claude Code status line, in `~/.claude/settings.json`:
```json
"statusLine": {"type": "command", "command": "ai-credits statusline"}
```

## Security model
- **Read-only credentials.** It reads `~/.claude/.credentials.json` and `~/.codex/auth.json`
  read-only and never refreshes, rewrites or copies them. If a login expires, it says so; run
  `claude` or `codex` once and the official CLI refreshes the token itself.
- **Host allowlist.** It contacts only `api.anthropic.com` and `chatgpt.com`, over HTTPS with
  verified TLS. **Redirects are refused**, so a token can't be forwarded elsewhere.
- **Zero third-party dependencies.** Only the Python standard library and GNOME's own libraries.
- **The extension never sees a token.** The GNOME extension only runs `ai-credits json`; its
  preferences window only runs `ai-credits config get/set`.
- **Private local files.** The cache and history (mode 600) hold only percentages, timestamps and
  plan names. No emails or account IDs.
- **Usage breakdown reads local session logs, read-only.** To show which project used a window,
  `ai-credits` reads the Claude Code (`~/.claude/projects`) and Codex (`~/.codex/sessions`) session
  logs, opened read-only and never following symlinks. Those logs contain your conversations;
  only the minute, the project folder *name* (basename of the working directory), the model
  family and token counts are kept, in `~/.cache/ai-credits/logindex.json` (mode 600). Never
  message text, full paths, session, request or account IDs. Turn it off with
  `[breakdown] enabled = false` in the config; then the logs are never opened.

## Terms note
There is no official usage API for subscription plans. To read your own usage this tool calls
the same undocumented endpoints the official CLIs use and identifies itself as them
(`claude-cli/<version>` and `codex-cli` user agents). Providers may change, rate-limit or object
to such use at any time; it is your account and your call.

## Features beyond the original
- **Pace prediction:** "on pace to run out at 15:20", based on the window average and
  your burn rate over the last hour. "Tight: ~92% by reset" warns earlier, from
  `pace_warn_pct` (default 85). No prediction in the first 30 min of a window (3% of it for
  weekly) unless you have already used 20% or more.
- **Notifications** when usage crosses 75/90/100% (configurable), when your pace predicts
  you'll run out, and when a critical window resets.
- **What's using my quota:** "of logged use: ai_credits 62% · notes 25% · other 13%" under each
  window, and `ai-credits breakdown` for a fuller table. These are shares of the usage logged by
  Claude Code / Codex *on this machine*; claude.ai, the desktop apps and other machines aren't in
  those logs. An estimate: token counts weighted by model (Opus costs more than Haiku), not the
  provider's exact accounting.
- **Use it or lose it:** a reminder when a weekly window resets within 12 h with at most 50%
  used ("Codex 7d: 70% unused, resets in 6h"). `remind_unused`, `remind_hours`,
  `remind_max_used_pct` in `[general]`.
- **24h trend** per window, from local history: "+5% since reset", "+12% in 24h",
  "+3% since 14:05" or "no change" (the terminal also shows a sparkline).
- **Offline resilience:** shows the last good data, marked stale, for up to 24 h.
- **Shared cache with a lock:** the extension, the statusline and the terminal never hammer the APIs.
- **One backend, many frontends:** GNOME, waybar, tmux and the Claude Code statusline.
- **`doctor` self-audit:** credential file permissions, which hosts are contacted, which logs are read,
  which files are written.
- **Copy summary** and **Open usage page** in the panel menu.

Config: `~/.config/ai-credits/config.toml` (created by `install.sh`).

## Preferences
GNOME Extensions app → **AI Credits** → ⚙ opens a preferences window:
- **Panel:** top-bar style (`percent`: each provider's highest %; `bars`: tiny 5h and weekly bars;
  `compact`: only the worst %) and refresh interval.
- **Alerts:** warning / critical %, notification thresholds, pace alerts and the "Tight" %, the
  unused-quota reminder.
- **Data:** Claude, Codex and the usage breakdown on or off.

Changes apply within a few seconds. The window does not edit the file itself: it runs
`ai-credits config set SECTION.KEY VALUE`, which accepts only these settings, validates the value
and changes just that line of `config.toml` (your comments stay). The same works from a terminal:
```sh
ai-credits config get
ai-credits config set general.warn_pct 70
ai-credits config set gnome.panel_style bars
```
Credential and session-log paths are never editable from the UI; change them in `config.toml`.

## License
MIT, see [LICENSE](LICENSE).
