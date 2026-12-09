# ai-quota

Your own Claude + Codex usage meter for the GNOME top bar, terminal, tmux, waybar and
the Claude Code statusline. It was inspired by wilfison/ai-usagebar and written from
scratch so you can audit every line that touches your credentials.

Repository: https://github.com/psfranchi/ai-quota

## Supported platforms
| platform | UI | checked by |
|---|---|---|
| GNOME Shell 45–51 | top-bar extension + preferences window | verified with `tests/compat/run.sh` before each release (headless shell per version, see below) |
| macOS (Python 3.11+) | SwiftBar menu bar plugin + notifications | **beta**: built and unit-tested (including a macOS CI job on `macos-14`), not yet verified on a real Mac |
| any Linux / macOS terminal | `status`, `line`, `waybar`, `statusline` | unit tests |

## Install
```sh
git clone https://github.com/psfranchi/ai-quota.git && cd ai-quota
./install.sh          # pinned copy of the committed HEAD, no sudo, no downloads
# Wayland: log out and back in once so GNOME loads the extension
ai-quota              # terminal view
ai-quota doctor       # shows exactly what is read, written and contacted
```

`./install.sh` copies the **committed** `bin/`, `src/`, `extension/` and `macos/` (via `git archive HEAD`)
to `~/.local/share/ai-quota/<rev>/` and links `~/.local/bin/ai-quota` and the GNOME
extension to that copy. Uncommitted edits are refused ("commit first"), so nothing in the
working tree runs with access to your credentials until you commit and reinstall.
`ai-quota doctor` prints the installed revision.

`./install.sh --dev` links the working tree directly instead (every edit is live; meant for
development only). `./uninstall.sh` removes the links, the installed copies and the
extension from GNOME's enabled list.

### macOS
**Beta:** built and unit-tested (including a macOS CI job), not yet verified on a real Mac.
```sh
brew install python                # ai-quota needs Python 3.11+ (macOS's own python3 is older)
brew install --cask swiftbar       # menu bar host; pick a plugin folder on first start
./install.sh                       # links ~/.local/bin/ai-quota, copies the SwiftBar plugin
ai-quota doctor
```
On macOS `./install.sh` skips every GNOME step and copies `macos/ai-quota.5m.sh` into SwiftBar's
plugin folder (refresh every 5 minutes). That plugin only runs `ai-quota swiftbar`, which prints
the menu (same rows as the GNOME menu; the title follows `[gnome] panel_style`) and sends due
alerts as macOS notifications (`ai-quota notify` does only the latter, e.g. from cron).
`./uninstall.sh` removes the plugin only if it is ours (a regular file with the ai-quota marker
line); `./install.sh` replaces an older version of ours but never a symlink or someone else's file,
and refuses a plugin folder that others can write to.

Notifications go through `/usr/bin/osascript`, so macOS lists them under **Script Editor**. On
macOS 14+ you may need to allow notifications for Script Editor in System Settings →
Notifications; until then they are not shown (and are retried on the next refresh).

**Claude login in the Keychain.** Claude Code on macOS keeps its login in the Keychain item
"Claude Code-credentials", not in `~/.claude/.credentials.json`. When that file is missing,
ai-quota reads the item with `/usr/bin/security find-generic-password -s "Claude Code-credentials" -w`
(or set `credentials = "keychain:<service>"` under `[claude]`). macOS then asks whether to allow
access: **Allow** asks again on every refresh; **Always Allow** stops the prompts but lets *any*
program running as you read that item via `security`, so decide with that in mind. A refresh
waits up to 60 s for your answer; if the very first prompt takes longer, that one refresh shows
an error and the next one asks again. The item's
content stays in memory only: never logged, cached, written or printed. Codex uses
`~/.codex/auth.json` on macOS as well (Codex's keyring storage mode is not supported yet).

## Upgrading
```sh
git pull && ./install.sh                 # new pinned copy; keeps the 2 previous ones
git checkout v0.1.0 && ./install.sh      # roll back to a tagged release
ai-quota --version                       # e.g. "ai-quota 0.3.0 (rev 1a2b3c4d5e6f)"
```
Wayland: log out and back in after an upgrade that changes the extension. See `CHANGELOG.md`.

**From ai-credits (0.6.0 and older).** The project was renamed to ai-quota in 0.6.1; there is no
`ai-credits` alias: update tmux, waybar, the Claude Code `statusLine` command and any script that
calls `ai-credits` to call `ai-quota`. Run `./install.sh`: it disables `ai-credits@local` in GNOME's
enabled extensions, removes the old `ai-credits` links (only those pointing into
`~/.local/share/ai-credits/` or their old path in this checkout), the old installed copies
(keeping `backup-*`) and, on macOS, the old `ai-credits.5m.sh` plugin if it is ours. If a working
`~/.local/bin/ai-credits` that isn't ours is left, it stops and prints the `rm` command to run;
then run `./install.sh` again. Once `~/.local/bin/ai-credits` is gone (or dangling), `ai-quota`
moves `~/.config/ai-credits`, `~/.cache/ai-credits` and `~/.local/state/ai-credits` to
`…/ai-quota` (one line per folder), but only when the new folder does not exist yet and the old
one is a real folder of yours (never a symlink, not writable by others); it never merges or
overwrites, and `ai-quota doctor` lists an old folder it left behind (an old state folder holds
`history.jsonl` / `reports.jsonl`: merge those by hand). Log out and back in once afterwards.

## Commands
| command | output |
|---|---|
| `ai-quota` / `status` | bars, reset countdowns, pace, 24h trend |
| `ai-quota json` | full snapshot (used by the extension) |
| `ai-quota line` | `Claude 2%/5% · Codex 4%/26%` for tmux/scripts |
| `ai-quota waybar` | waybar custom-module JSON |
| `ai-quota statusline` | Claude Code status line |
| `ai-quota history --hours 48` | trends from local history |
| `ai-quota breakdown [--window 5h\|week]` | estimated share of each window per project and model, plus the unlogged part |
| `ai-quota report [--provider claude\|codex] [--all]` | weekly report of the last ended weekly window |
| `ai-quota config get` / `config set SECTION.KEY VALUE` | read / change the settings the preferences window offers |
| `ai-quota swiftbar` | macOS SwiftBar plugin output (also sends due notifications) |
| `ai-quota notify` | send due usage alerts as macOS notifications (no-op elsewhere) |
| `ai-quota --force …` / `ai-quota json --force` | skip the 60 s cache |

Claude Code status line, in `~/.claude/settings.json`:
```json
"statusLine": {"type": "command", "command": "ai-quota statusline"}
```

## Security model
- **Read-only credentials.** It reads `~/.claude/.credentials.json` and `~/.codex/auth.json`
  read-only and never refreshes, rewrites or copies them. On macOS the Claude login may instead
  come from the Keychain, read only via `/usr/bin/security` (argv, no shell) and kept in memory. If a login expires, it says so; run
  `claude` or `codex` once and the official CLI refreshes the token itself.
- **Host allowlist.** It contacts only `api.anthropic.com` and `chatgpt.com`, over HTTPS with
  verified TLS. **Redirects are refused**, so a token can't be forwarded elsewhere.
- **Zero third-party dependencies.** Only the Python standard library and GNOME's own libraries.
- **The extension never sees a token.** The GNOME extension only runs `ai-quota json`; its
  preferences window only runs `ai-quota config get/set`. The macOS SwiftBar plugin only runs
  `ai-quota swiftbar`; its menu actions run only `ai-quota` itself or `/usr/bin/open` with a
  fixed URL or the config file, and all text in it is escaped so it can't add actions.
- **Private local files.** The cache and history (mode 600) hold only percentages, timestamps and
  plan names. No emails or account IDs.
- **Usage breakdown reads local session logs, read-only.** To show which project used a window,
  `ai-quota` reads the Claude Code (`~/.claude/projects`) and Codex (`~/.codex/sessions`) session
  logs, opened read-only and never following symlinks. Those logs contain your conversations;
  only the minute, the project folder *name* (basename of the working directory), the model
  family and token counts are kept, in `~/.cache/ai-quota/logindex.json` (mode 600). Never
  message text, full paths, session, request or account IDs. Codex logs also carry the quota
  meter (`rate_limits`); only its readings are kept (minute, window length, used %, reset time).
  Turn it off with `[breakdown] enabled = false` in the config; then the logs are never opened.
- **Weekly reports** (`~/.local/state/ai-quota/reports.jsonl`, mode 600, append-only, the last 12
  per provider) hold only percentages, timestamps, weekday names, model families and project
  folder names.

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
- **What's using my quota:** a collapsed "Usage breakdown" item per provider in the menu (a
  submenu in SwiftBar, an indented block in `ai-quota status`). Expanded, per window:
  ```
  7d — by project (this computer)
    ai_quota  62%
    notes     25%
    other     13%
  ~35% not from this computer (web, cloud or another machine)
  ~10% unknown (computer was off or not tracking)
  ```
  The project shares add up to 100%. `ai-quota breakdown` prints a fuller table. These are shares of the usage logged by
  Claude Code / Codex *on this machine*; claude.ai, the desktop apps and other machines aren't in
  those logs. An estimate: token counts weighted by model (Opus costs more than Haiku), not the
  provider's exact accounting.
- **Logged vs unlogged:** each rise of a window's % between two readings (local history, and for
  Codex the quota meter its logs record at each turn) falls in one of three buckets:
  - *logged*: Claude Code / Codex token activity on this machine between two readings at most
    30 min apart;
  - *unlogged*: no local activity between the readings (claude.ai, chatgpt.com, Codex cloud tasks,
    other machines);
  - *unattributed*: local activity, but the readings are further apart, so it can't tell which part
    was local (e.g. the machine was off or ai-quota wasn't running).

  From 5% of the window the breakdown says so: unlogged shows as "~35% not from this computer
  (web, cloud or another machine)", unattributed as "~10% unknown (computer was off or not
  tracking)". `ai-quota breakdown` adds "unlogged" and "unattributed" rows, and its per-project estimates
  share only the logged part. The more often ai-quota runs, the less is unattributed.
- **Weekly report:** when a weekly window resets, a notification ("Claude last week: 64% used,
  busiest Thu") and a "Last week 64% · busiest Thu" line in the menu. `ai-quota report` prints it:
  ```
  Claude weekly (Dec 1–8): 64% used (+12 vs prior week)
    busiest: Thu +22% · didn't hit the limit
    by project: ai_quota 70% · notes 20% · other 10% — ~8% not from this computer
  ```
  Built from local history, so the first one appears once history covers an ended weekly window
  with at least two readings. A missed reset is caught up at the next fetch (the latest ended week only).
  The menu shows it for 8 days after the week ended. `weekly_report = false` in `[general]` turns off the notification
  and the menu line; reports are still recorded.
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

Config: `~/.config/ai-quota/config.toml` (created by `install.sh`).

## Preferences
GNOME Extensions app → **AI Quota** → ⚙ opens a preferences window:
- **Panel:** top-bar style (`percent`: each provider's highest %; `bars`: tiny 5h and weekly bars;
  `compact`: only the worst %) and refresh interval.
- **Alerts:** warning / critical %, notification thresholds, pace alerts and the "Tight" %, the
  unused-quota reminder, the weekly report.
- **Data:** Claude, Codex and the usage breakdown on or off.

Changes apply within a few seconds. The window does not edit the file itself: it runs
`ai-quota config set SECTION.KEY VALUE`, which accepts only these settings, validates the value
and changes just that line of `config.toml` (your comments stay). The same works from a terminal:
```sh
ai-quota config get
ai-quota config set general.warn_pct 70
ai-quota config set gnome.panel_style bars
```
Credential and session-log paths are never editable from the UI; change them in `config.toml`.

## GNOME compatibility tests
`tests/compat/run.sh [45 46 …]` runs the extension in a headless GNOME Shell inside one Fedora
container per GNOME version (map in `tests/compat/versions.sh`), with a stub `ai-quota` that
prints fixture snapshots (no credentials, no network, your HOME is not mounted). It checks the
extension is ACTIVE over D-Bus, feeds every fixture (normal, warning/critical, stale, expired,
errors, coverage, last week, all three panel styles), opens the menu (via `Shell.Eval` where
unsafe mode exists, else refreshing through `config.toml`) and the preferences window, and fails
on any `JS ERROR`, `CRITICAL` or ai-quota log line, a non-empty indicator error or an empty
menu. Inside the container a second, unprivileged D-Bus daemon stands in for the system bus,
and a test-only helper extension (`tests/compat/unsafe-mode@compat`, never installed by
`install.sh`) turns on unsafe mode for `Shell.Eval`. Log lines caused by services a container
lacks (e.g. logind) are listed per version in `versions.sh` (never JS ERROR or ai-quota lines).
A shell without `Shell.Eval` gives PARTIAL, not PASS: the menu was never
opened; it fails the run unless `COMPAT_ALLOW_PARTIAL=1`. Needs `sudo apt install podman` once;
each version's image is about 1.2–1.4 GB (about 9 GB for 45–51). Logs land in `tests/compat/out/`. It is a release blocker: the
`shell-version` list in `metadata.json` must only name versions that PASS.

## License
MIT, see [LICENSE](LICENSE).
