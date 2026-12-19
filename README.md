# ai-quota

A small, self-owned meter for your Claude and Codex subscription usage (the 5-hour and weekly
windows), shown in the GNOME top bar, the macOS menu bar (SwiftBar), the terminal, tmux, waybar
and the Claude Code status line. It exists as an auditable replacement for third-party usage
widgets: inspired by wilfison/ai-usagebar but written from scratch, with no dependencies beyond
the Python standard library and GNOME's own libraries, so you can read every line that touches
your credentials.

## Features
- **Usage at a glance:** bars, reset countdowns and a 24h trend per window ("+5% since reset",
  "+12% in 24h", "+3% since 14:05" or "no change"; the terminal also shows a sparkline).
- **Pace prediction:** "on pace to run out at 15:20", from the window average and your burn rate
  over the last hour. "Tight: ~92% by reset" warns earlier, from `pace_warn_pct` (default 85).
  No prediction in the first 30 min of a window (3% of it for weekly) unless you have already used
  20% or more.
- **Notifications** when usage crosses 75/90/100% (configurable), when your pace predicts you'll
  run out, and when a critical window resets.
- **What's using my quota:** a collapsed "Usage breakdown" item per provider in the menu (a
  submenu in SwiftBar, an indented block in `ai-quota status`). Expanded, per window:
  ```
  7d — by project (this computer)
    ai_quota  62%
    notes     25%
    other     13%
  ~35% not from this computer (web, cloud or another machine)
  ~10% can't split (no readings at the time; this computer or elsewhere)
  ```
  The project shares add up to 100%; `ai-quota breakdown` prints a fuller table. They are shares
  of the usage logged by Claude Code / Codex *on this machine* (claude.ai, the desktop apps and
  other machines aren't in those logs), estimated from token counts weighted by model (Opus costs
  more than Haiku), not the provider's exact accounting.
- **Logged vs unlogged:** each rise of a window's % between two readings (local history, and for
  Codex the quota meter its logs record at each turn) falls in one of three buckets:
  - *logged*: Claude Code / Codex token activity on this machine between two readings at most
    30 min apart;
  - *unlogged*: no local activity between the readings (claude.ai, chatgpt.com, Codex cloud tasks,
    other machines);
  - *unattributed*: local activity, but the readings are further apart, so it can't tell which
    part was local (e.g. the machine was off or ai-quota wasn't running).

  From 5% of the window the breakdown shows unlogged as "~35% not from this computer" and
  unattributed as "~10% unknown". `ai-quota breakdown` adds "unlogged" and "unattributed" rows,
  and its per-project estimates share only the logged part. The more often ai-quota runs, the
  less is unattributed.
- **Weekly report:** when a weekly window resets, a notification ("Claude last week: 64% used,
  busiest Thu") and a "Last week 64% · busiest Thu" line in the menu. `ai-quota report` prints it:
  ```
  Claude weekly (Dec 1–8): 64% used (+12 vs prior week)
    busiest: Thu +22% · didn't hit the limit
    by project: ai_quota 70% · notes 20% · other 10% — ~8% not from this computer
  ```
  Built from local history, so the first one appears once history covers an ended weekly window
  with at least two readings. A missed reset is caught up at the next fetch (the latest ended
  week only). The menu shows it for 8 days after the week ended.
- **Use it or lose it:** a reminder when a weekly window resets within 12 h with at most 50% used
  ("Codex 7d: 70% unused, resets in 6h").
- **Agent routing:** `ai-quota advise` tells an agent orchestrator which engine has room for
  delegated work (see [Agent routing](#agent-routing)).
- **Offline resilience:** shows the last good data, marked stale, for up to 24 h.
- **Shared cache with a lock:** the extension, the status line and the terminal never hammer the
  APIs.
- **`doctor` self-audit:** credential file permissions, which hosts are contacted, which logs are
  read, which files are written, and the installed revision.
- **Copy summary** and **Open usage page** in the panel menu.

## Requirements
| platform | UI | status |
|---|---|---|
| Linux, GNOME Shell 45–51 | top-bar extension + preferences window | verified with `tests/compat/run.sh` before each release (see [Development](#development)) |
| macOS + [SwiftBar](https://github.com/swiftbar/SwiftBar), Python 3.11+ (Homebrew) | menu bar plugin + notifications | **beta**: built and unit-tested (including a manually run macOS CI job on `macos-latest`), verified on macOS with SwiftBar |
| any Linux / macOS terminal | `status`, `line`, `waybar`, `statusline` | unit tests |

All platforms need Python 3.11+, `git`, and Claude Code and/or Codex installed and logged in
(ai-quota reads their existing login; it never logs in itself).

## Install
```sh
git clone https://github.com/psfranchi/ai-quota.git && cd ai-quota
./install.sh          # pinned copy of the committed HEAD, no sudo, no downloads
# Wayland: log out and back in once so GNOME loads the extension
ai-quota              # terminal view
ai-quota doctor       # shows exactly what is read, written and contacted
```

`./install.sh` copies the **committed** `bin/`, `src/`, `extension/`, `macos/` and `agent-skill/`
(via `git archive HEAD`) to `~/.local/share/ai-quota/<rev>/` and links `~/.local/bin/ai-quota` and
the GNOME extension to that copy. Uncommitted edits are refused ("commit first"), so nothing in
the working tree runs with access to your credentials until you commit and reinstall. It also
creates `~/.config/ai-quota/config.toml` and installs the `quota-dispatch` and `usage-impact`
agent skills (see [Agent routing](#agent-routing) and [Usage over time](#usage-over-time)).

Options:
- `--claude-hook` also adds the opt-in Claude Code hook (see [below](#claude-code-hook-opt-in)).
  A plain `./install.sh` never touches `~/.claude/settings.json`.
- `--dev` links the working tree directly instead of a pinned copy, so every edit is live. Meant
  for development only.

### macOS (beta)
```sh
brew install python                # ai-quota needs Python 3.11+ (macOS's own python3 is older)
brew install --cask swiftbar       # menu bar host; pick a plugin folder on first start
./install.sh                       # links ~/.local/bin/ai-quota, copies the SwiftBar plugin
ai-quota doctor
```
On macOS `./install.sh` skips every GNOME step and copies `macos/ai-quota.5m.sh` into SwiftBar's
plugin folder (refresh every 5 minutes). That plugin only runs `ai-quota swiftbar`, which prints
the menu (same rows as the GNOME menu; the title follows `[gnome] panel_style`) and sends due
alerts as macOS notifications. `./install.sh` replaces an older version of its own plugin but
never a symlink or someone else's file, and refuses a plugin folder that others can write to.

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
an error and the next one asks again. Codex uses `~/.codex/auth.json` on macOS as well (Codex's
keyring storage mode is not supported yet).

**A tool that isn't installed.** When a provider has no login on this machine (no credentials
file, or no Keychain item: `security` exit 44), it is "not set up" rather than an error: the
menu bar / `line` / `statusline` / waybar text leave it out, the menu and `ai-quota status` show
one dim "not set up on this machine" line, `advise` treats it as unknown and no alerts fire for
it. Choosing **Deny** at the Keychain prompt still shows as an error. The GNOME extension shows
it as before (`Claude ?`).

### Upgrading
```sh
git pull && ./install.sh                 # new pinned copy; keeps the 2 previous ones
git checkout v0.1.0 && ./install.sh      # roll back to a tagged release
ai-quota --version                       # e.g. "ai-quota 0.3.0 (rev 1a2b3c4d5e6f)"
```
Wayland: log out and back in after an upgrade that changes the extension. See
[CHANGELOG.md](CHANGELOG.md).

## Usage
| command | output |
|---|---|
| `ai-quota` / `ai-quota status` | bars, reset countdowns, pace, 24h trend |
| `ai-quota json` | full snapshot (used by the extension) |
| `ai-quota line` | `Claude 2%/5% · Codex 4%/26%` for tmux / scripts |
| `ai-quota waybar` | waybar custom-module JSON |
| `ai-quota statusline` | Claude Code status line |
| `ai-quota history --hours 48` | trends from local history |
| `ai-quota breakdown [--window 5h\|week]` | estimated share of each window per project and model, plus the unlogged part |
| `ai-quota usage [--project NAME] [--since D] [--until D] [--by day\|session] [--json]` | token use per day or per session over a period, from local logs ([below](#usage-over-time)) |
| `ai-quota report [--provider claude\|codex] [--all]` | weekly report of the last ended weekly window |
| `ai-quota advise [--current claude\|codex] [--json]` | which engine has room for delegated work (cache only) |
| `ai-quota setup claude-hook --add\|--remove` | add / remove the opt-in Claude Code hook |
| `ai-quota config get` / `config set SECTION.KEY VALUE` | read / change the settings the preferences window offers |
| `ai-quota doctor` | security and setup self-check |
| `ai-quota swiftbar` | macOS SwiftBar plugin output (also sends due notifications) |
| `ai-quota notify` | send due usage alerts as macOS notifications, e.g. from cron (no-op elsewhere) |
| `ai-quota --force …` | skip the cache (`min_fetch_seconds`, default 60 s) and fetch now |

Claude Code status line, in `~/.claude/settings.json`:
```json
"statusLine": {"type": "command", "command": "ai-quota statusline"}
```

## Usage over time
`ai-quota usage` answers "did this change make agent work cheaper?": raw token counts per day (or
per session) over any period the local session logs still cover.

```sh
ai-quota usage --project ai-quota --since 2026-12-01 --until 2026-12-07
ai-quota usage --project ai-quota --by session --json
```

- `--since` / `--until` are local dates (`YYYY-MM-DD`), **both included**. `--until` defaults to
  today, `--since` to 6 days before `--until` (7 days in all).
- `--project NAME` keeps one project folder (its basename, as in `breakdown`); `--provider
  claude|codex` keeps one provider; `--by day` (default) or `--by session`.
- Per day (and provider and model family): tokens (`input`, `cache_write`, `cache_read`,
  `output`), weighted `units` (the `breakdown` scale), `sessions` started that day, `subagent_tokens`,
  the median first-message `cache_write` / `input` (`first_msg`) and `tokens_per_session`.
  Per session: its start minute, the first message's tokens and the session's total.
- **Subagents** count in the totals but are never sessions and never in the first-message medians.
  A **resumed** session (a new log file that replays the earlier turns) is the same session: its
  later turns add to the original session, which keeps its start.
- The logs are read now, read-only; nothing is cached or stored, and there is no `--force`. It
  follows `[breakdown] enabled` (exit 1 when off or when there are no logs; exit 2 on bad arguments).

**JSON contract** (`--json`, one line; keys are stable, a breaking change bumps `version`):
```json
{"kind":"ai-quota.usage","version":1,"generated_at":"…","tz":"-03:00",
 "query":{"since":"2026-12-01","until":"2026-12-07","by":"day","project":"ai-quota","provider":null},
 "coverage":{"since":"2026-12-01","until":"2026-12-07","oldest":{"claude":"2026-11-27","codex":"2026-10-15"},
             "truncated":false,"partial":false,"files_scanned":42},
 "rows":[{"date":"2026-12-01","provider":"claude","family":"opus","project":"ai-quota",
          "tokens":{"input":0,"cache_write":0,"cache_read":0,"output":0},"units":0.0,"sessions":0,
          "subagent_tokens":0,"first_msg":{"median_cache_write":null,"median_input":null,"n":0},
          "tokens_per_session":null}]}
```
Session rows (`--by session`) are `{"start","provider","family","project","first":{…tokens},"total_tokens"}`.
`tz` is the local UTC offset when the output was generated; each `start` carries its own offset
(they differ across a daylight-saving change). Codex `input` is the uncached part (the log's input
minus cached and cache-written tokens), so the four token counts add up to Codex's `total_tokens`.
Other tools can join on `project` (folder basename) and `date` (local `YYYY-MM-DD`) or a session's
`start` (local ISO minute); ai-quota depends on none of them.

**Coverage.** `coverage.oldest` is the date of each provider's oldest log on this computer (its
last-modified date, so the logs may start earlier; `truncated` errs on the safe side).
`truncated: true` means the period starts before that, so the early days show no usage because
there are no logs, not because nothing was used. `partial: true` means the scan stopped early (its
time budget, or a log over 64 MiB), so totals are too low. Claude Code deletes old session logs
after `cleanupPeriodDays` (about 30 days by default); how long Codex keeps `~/.codex/sessions`
is up to Codex, so check `coverage.oldest`. Numbers are estimates from **this computer's** logs
only (no other machines, no web or mobile use).

**Privacy.** Like the breakdown, it keeps only project folder basenames, model families, token
counts, dates and minutes: never message text, session / request / account IDs or full paths, and
nothing is written to disk.

### The `usage-impact` skill
`./install.sh` also installs a `usage-impact` skill (same folders and rules as `quota-dispatch`
below). Ask your agent, e.g. *"Did the agentic_base upgrade on 2026-12-10 reduce usage in
my-app?"*: it checks coverage, picks the largest equal before/after span (at most 14 days, ending
yesterday at the latest), runs `ai-quota usage --json` for both, and compares the median first-message
`cache_write` per session (Claude; `input` for Codex), sessions per day, tokens per session (noisy)
and the model mix. It shows the session count of each side and gives no verdict with fewer than
10 sessions on either side (it says how many more days are needed instead).

## Agent routing
### `ai-quota advise`
For agent orchestrators that can hand work to Claude or Codex. Each provider gets a verdict:
`ok`, `low` (a window at or above `crit_pct`, or on pace to run out before it resets), `out`
(a window at 100%) or `unknown` (an error, offline data, or a snapshot over 15 minutes old or
dated in the future). Only the main `session` and `weekly` windows count; per-model
(`weekly_opus`, `weekly_sonnet`) and Codex `review_*` windows don't decide the verdict, headroom
or binding window.

`--current claude` stays on Claude unless it is `low`/`out` and Codex is `ok`; it never switches
to or away from `unknown`. The plain output is one sentence, e.g.
`switch to codex: claude session 92% low (resets 14:30), codex 46%`. `--json` prints one line:
```json
{"version":1,"generated_at":"…","age_s":42,"providers":{"claude":{"verdict":"low","headroom_pct":8,"limit":"session","resets_at":"…","pace":"will_run_out"},"codex":{"verdict":"ok","headroom_pct":54,"limit":"weekly","resets_at":"…","pace":"ok"}},"current":"claude","prefer":"codex","switch":true,"reason":"…"}
```
It only reads the cache: no lock wait, no fetch, no network, so it answers at once (also inside a
sandbox), and `--force` is refused. When the cache is missing or older than `min_fetch_seconds`
it starts a detached background refresh (the same one as the hook below) for the next call.
Exit 1 when no provider is usable or the best one is `out` (`prefer` is `null`).

**Local route (opt-in).** `--task summarize|locate|other` (default `other`) says what the
delegated work is. With `[local] enabled = true` in `config.toml`, a task listed in
`[local] tasks` gets `"route": "local"`, meaning a local model (Ollama, `[local] model`) may take
it; otherwise `route` equals `prefer`. The JSON stays `version: 1` and only gains `task`, `route`
and `local` (`{"enabled": false}`, or `enabled`, `provider`, `model` and `tasks`); `prefer`,
`switch` and the exit code never depend on it, so `route` can be `"local"` even when the exit
code is 1 (no usable provider, `prefer` is `null`). The plain output adds
`; local: <model> for <task>`. ai-quota does not contact or probe Ollama: the caller checks that
the model answers and falls back to `prefer` if it doesn't. Local models are only fit for
summarizing text, logs or JSON and for locating code (verify every hit before acting), never for
builds, edits, reviews, security work or verification. Invalid `[local]` values, unknown keys and
an empty `tasks` list disable it (with a warning on stderr).

If you use [agentic_base](https://github.com/psfranchi/agentic_base), you can set it as the
dispatch advisor in `.agents/config.json`:
`{"dispatch": {"advisor": ["ai-quota", "advise", "--json"]}}`. Use the bare command name (looked
up on `PATH`), not an absolute path: that file is committed, so nothing machine-specific should go
in it. Any other orchestrator can call `ai-quota advise --json` the same way.

### The `quota-dispatch` skill
`./install.sh` installs a `quota-dispatch` skill for Claude Code
(`~/.claude/skills/quota-dispatch/`, if `~/.claude` exists) and Codex
(`~/.agents/skills/quota-dispatch/`, if `~/.codex` or `~/.agents` exists). Before delegating
work the agent runs `ai-quota advise --json --current <itself>`; when `switch` is true:
- **read-only work** (explore, review, research) goes to the other engine automatically
  (`codex exec -s read-only` from Claude, `claude -p` with no permission mode from Codex,
  `herdr agent start --kind …` inside herdr) and the agent says so in one line;
- **build / write work** (`codex exec -s workspace-write`, `claude -p --permission-mode acceptEdits`)
  moves only after the agent asks you and you say yes.

With the local route on, it also passes `--task summarize` / `--task locate` for that kind of
read-only work and, when `route` is `"local"`, sends it to the local model (the Ollama API on
localhost to summarize; `codex exec --oss --local-provider ollama -m <model> -s read-only -` to
locate), treats the answer as unverified, and falls back to the normal route if the call fails.

The brief goes on stdin (never as an argument) and carries a standing "do not read credential
files" line. Only delegated work moves; the agent never switches its own engine. Without
`ai-quota`, on an error or with `switch` false it delegates as usual. A skill folder of the same
name that isn't ours (no `ai-quota-skill` marker on the line after its frontmatter) or is a symlink is left alone; `uninstall.sh`
removes only ours.

> **What delegation means.** Delegated work leaves the calling engine's permission rules and
> hooks: only the other engine's sandbox (`codex exec -s …`) or permission mode (`claude -p`)
> limits it. The brief, and whatever the other engine reads while working (files, command output),
> goes to the other vendor (OpenAI for Codex, Anthropic for Claude). From Codex, `claude -p` needs
> network and writes outside the workspace, so Codex's default sandbox blocks it unless you approve
> the escalation. To keep any engine away from your logins, add Claude Code deny rules such as
> `"permissions": {"deny": ["Read(~/.claude/.credentials.json)", "Read(~/.codex/auth.json)"]}`
> to `~/.claude/settings.json`.

### Claude Code hook (opt-in)
`./install.sh --claude-hook` (or `ai-quota setup claude-hook --add`) adds a `PreToolUse` entry for
the subagent tool (matcher `Agent|Task`) to `~/.claude/settings.json` that runs
`~/.local/bin/ai-quota hook claude-pretool`. When the other engine has more room it adds a note to
Claude's context (`additionalContext`); otherwise it prints nothing. The note arrives after that
spawn is already decided, so it only steers the next one: the current call proceeds as is, further
read-only work may go to the other engine, build work only after asking you.

The hook never allows, denies or asks, reads only the cache (no fetch; at most a non-blocking
probe of the fetch lock) and always exits 0. When the cache is missing or older than
`min_fetch_seconds` it starts a detached `ai-quota json` in the background (at most one per
`min_fetch_seconds`, between 5 and 30 s, none while a fetch is running) so the next spawn sees
fresh data; it never waits for it.

Editing `settings.json` keeps every other setting and the file mode, writes atomically, keeps one
backup (`settings.json.ai-quota-backup-<time>`) the first time, and refuses a file that is not a
JSON object, is a symlink or other non-regular file, or changed between reading and writing. Ours
is only the entry whose command is exactly `<$HOME>/.local/bin/ai-quota hook claude-pretool` (your
home folder spelled as `$HOME` spells it); an entry written another way (e.g. another path to the
same file) is not recognised, so `--add` may add a second one and `--remove` leaves it in place.
`ai-quota setup claude-hook --remove` and `uninstall.sh` remove only that entry.

## Security and privacy model
- **Read-only credentials.** It reads `~/.claude/.credentials.json` and `~/.codex/auth.json`
  read-only and never refreshes, rewrites or copies them. On macOS the Claude login may instead
  come from the Keychain, read only via `/usr/bin/security` (argv, no shell) and kept in memory
  only: never logged, cached, written or printed. If a login expires, it says so; run `claude` or
  `codex` once and the official CLI refreshes the token itself.
- **Host allowlist.** It contacts only `api.anthropic.com` and `chatgpt.com`, over HTTPS with
  verified TLS. **Redirects are refused**, so a token can't be forwarded elsewhere.
- **Zero third-party dependencies.** Only the Python standard library and GNOME's own libraries.
- **The UI never sees a token.** The GNOME extension only runs `ai-quota json`; its preferences
  window only runs `ai-quota config get/set`. The SwiftBar plugin only runs `ai-quota swiftbar`;
  its menu actions run only `ai-quota` itself or `/usr/bin/open` with a fixed URL or the config
  file, and all text in it is escaped so it can't add actions.
- **Private local files.** The cache and history (mode 600) hold only percentages, timestamps,
  plan names and extra-usage spend / credit amounts. No emails, account IDs or tokens.
- **Usage breakdown reads local session logs, read-only.** To show which project used a window,
  ai-quota reads the Claude Code (`~/.claude/projects`) and Codex (`~/.codex/sessions`) session
  logs, opened read-only and never following symlinks. Those logs contain your conversations;
  only the minute, the project folder *name* (basename of the working directory), the model
  family and token counts are kept, in `~/.cache/ai-quota/logindex.json` (mode 600). Never
  message text, full paths, session, request or account IDs. Codex logs also carry the quota
  meter (`rate_limits`); only its readings are kept (minute, window length, used %, reset time).
  Turn it off with `[breakdown] enabled = false`; then the logs are never opened.
- **Weekly reports** (`~/.local/state/ai-quota/reports.jsonl`, mode 600, append-only, the last 12
  per provider) hold only percentages, timestamps, weekday names, model families and project
  folder names.
- **Pinned install.** A normal install runs a copy of a commit, not the working tree (see
  [Install](#install)).

**Terms note.** There is no official usage API for subscription plans. To read your own usage
this tool calls the same undocumented endpoints the official CLIs use and identifies itself as
them (`claude-cli/<version>` and `codex-cli` user agents). Providers may change, rate-limit or
object to such use at any time; it is your account and your call.

## Configuration
Settings live in `~/.config/ai-quota/config.toml` (created by `install.sh`; `ai-quota init-config`
writes the defaults). Main keys and their defaults:

| key | default | meaning |
|---|---|---|
| `general.refresh_seconds` | `300` | how often the GNOME extension polls |
| `general.min_fetch_seconds` | `60` | never call the provider APIs more often than this |
| `general.warn_pct` / `crit_pct` | `75` / `90` | colour thresholds |
| `general.notify_pcts` | `[75, 90, 100]` | notification thresholds |
| `general.pace_alerts` / `pace_warn_pct` | `true` / `85` | pace notifications and the "Tight" % |
| `general.history_days` | `8` | days of local history to keep |
| `general.remind_unused` / `remind_hours` / `remind_max_used_pct` | `true` / `12` / `50` | use-it-or-lose-it reminder |
| `general.weekly_report` | `true` | weekly report notification and menu line (reports are always recorded) |
| `claude.enabled` / `codex.enabled` | `true` | providers on or off |
| `claude.credentials` / `codex.credentials` | `~/.claude/.credentials.json` / `~/.codex/auth.json` | login files (`keychain:<service>` for Claude on macOS) |
| `breakdown.enabled` | `true` | read local session logs for the usage breakdown |
| `gnome.panel_style` | `percent` | `percent` (each provider's highest %), `bars` (tiny 5h and weekly bars) or `compact` (only the worst %) |
| `local.enabled` / `provider` / `model` / `tasks` | `false` / `ollama` / `qwen3.5-9b-32k:latest` / `["summarize", "locate"]` | `advise --task` local route (see [Agent routing](#agent-routing)); hand-edit only |

**Preferences window.** GNOME Extensions app → **AI Quota** → ⚙ offers the panel style and
refresh interval, the alert settings (thresholds, pace alerts, the unused-quota reminder, the
weekly report) and Claude, Codex and the usage breakdown on or off. Changes apply within a few
seconds. The window does not edit the file itself: it runs `ai-quota config set SECTION.KEY VALUE`,
which accepts only these settings, validates the value and changes just that line of
`config.toml` (your comments stay). The same works from a terminal:
```sh
ai-quota config get
ai-quota config set general.warn_pct 70
ai-quota config set gnome.panel_style bars
```
Credential and session-log paths are never editable from the UI; change them in `config.toml`.

## Uninstall
```sh
./uninstall.sh
```
Removes the `~/.local/bin/ai-quota` link, the installed copies, the extension (and its entry in
GNOME's enabled list), the `quota-dispatch` and `usage-impact` skill folders that are ours, the Claude Code hook entry
if you added it, and on macOS the SwiftBar plugin if it is ours (a regular file with the ai-quota
marker line).

## Renamed from ai-credits
The project was called ai-credits up to 0.6.0. There is no `ai-credits` alias: update tmux,
waybar, the Claude Code `statusLine` command and any script that calls `ai-credits`. Running
`./install.sh` cleans up the old install (the `ai-credits@local` extension, links, copies and, on
macOS, the old plugin, only where they are ours; if a working `~/.local/bin/ai-credits` that isn't
ours is left, it stops and prints the `rm` command to run). On the next run, `ai-quota` moves
`~/.config/ai-credits`, `~/.cache/ai-credits` and `~/.local/state/ai-credits` to `…/ai-quota`,
only when the new folder does not exist yet and the old one is a real folder of yours; it never
merges or overwrites, and `ai-quota doctor` lists an old folder it left behind. Log out and back
in once afterwards. Details in [CHANGELOG.md](CHANGELOG.md) (0.6.1).

## Development
- Tests: `python3 -m unittest discover -s tests -v` (no network, no real credentials).
- Run from the checkout without installing: `./bin/ai-quota`, or `./install.sh --dev`.
- GNOME compatibility: `tests/compat/run.sh [45 46 …]` runs the extension in a headless GNOME
  Shell inside one Fedora container per version (map in `tests/compat/versions.sh`), with a stub
  `ai-quota` that prints fixture snapshots (no credentials, no network, your HOME is not mounted).
  It checks the extension is active, feeds every fixture, opens the menu and the preferences
  window, and fails on any `JS ERROR`, `CRITICAL` or ai-quota log line. A shell without
  `Shell.Eval` gives PARTIAL, not PASS, and fails the run unless `COMPAT_ALLOW_PARTIAL=1`. Needs
  `podman`; each image is about 1.2–1.4 GB (about 9 GB for 45–51). Logs land in
  `tests/compat/out/`. It is a release blocker: `shell-version` in `metadata.json` names only
  versions that PASS.

## License
MIT, see [LICENSE](LICENSE).
