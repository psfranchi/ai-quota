from __future__ import annotations

import os
import sys
import tomllib

from . import paths

DEFAULT_TOML = """\
# ai-credits configuration

[general]
# How often the GNOME extension polls (seconds).
refresh_seconds = 300
# Never hit the provider APIs more often than this, no matter who asks
# (extension, statusline, terminal). Cached data is served in between.
min_fetch_seconds = 60
# Colour thresholds (percent used).
warn_pct = 75
crit_pct = 90
# Desktop notifications fire when a window crosses these.
notify_pcts = [75, 90, 100]
# Warn when the current burn rate would exhaust a window before it resets.
pace_alerts = true
# Show "Tight" when a window is projected to reach this % by reset (1-100).
pace_warn_pct = 85
# Days of local usage history to keep (used for trends and burn rate).
history_days = 8
# Use it or lose it: remind when a weekly window resets within remind_hours
# (1-72) with at most remind_max_used_pct (0-100) used.
remind_unused = true
remind_hours = 12
remind_max_used_pct = 50

[claude]
enabled = true
credentials = "~/.claude/.credentials.json"

[codex]
enabled = true
credentials = "~/.codex/auth.json"

[breakdown]
# "What's using my quota": estimated per-project shares from the local Claude
# Code / Codex session logs (read-only). Only folder basenames, model families
# and token-derived units are kept, never message text. false = never read them.
enabled = true
claude_logs = "~/.claude/projects"
codex_logs = "~/.codex/sessions"
"""

DEFAULTS = tomllib.loads(DEFAULT_TOML)


def path():
    return paths.config_dir() / "config.toml"


# (min, max) bounds for integer settings.
INT_BOUNDS = {
    "refresh_seconds": (30, 86400),
    "min_fetch_seconds": (0, 86400),
    "warn_pct": (0, 1000),
    "crit_pct": (0, 1000),
    "history_days": (1, 366),
    "pace_warn_pct": (1, 100),
    "remind_hours": (1, 72),
    "remind_max_used_pct": (0, 100),
}


def _warn(msg: str) -> None:
    print(f"ai-credits: config: {msg}; using the default", file=sys.stderr)


def _valid(section: str, key: str, value):
    """Return the coerced value, or raise ValueError if it is unusable."""
    if key in INT_BOUNDS:
        lo, hi = INT_BOUNDS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"[{section}] {key} must be a number between {lo} and {hi}")
        return int(value)
    if key == "notify_pcts":
        if not isinstance(value, list) or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 1000 for v in value):
            raise ValueError(f"[{section}] {key} must be a list of numbers")
        return [float(v) if isinstance(v, float) else int(v) for v in value]
    if key in ("pace_alerts", "enabled", "remind_unused"):
        if not isinstance(value, bool):
            raise ValueError(f"[{section}] {key} must be true or false")
        return value
    if key == "credentials":
        if not isinstance(value, str) or not value:
            raise ValueError(f"[{section}] {key} must be a path string")
        return value
    if key in ("claude_logs", "codex_logs"):
        if not isinstance(value, str) or not os.path.isabs(os.path.expanduser(value)):
            raise ValueError(f"[{section}] {key} must be an absolute path (~ allowed)")
        return value
    return value


def load() -> dict:
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    p = path()
    if p.exists():
        with open(p, "rb") as f:
            user = tomllib.load(f)
        for section, values in user.items():
            if not isinstance(values, dict):
                continue
            dest = cfg.setdefault(section, {})
            for key, value in values.items():
                try:
                    dest[key] = _valid(section, key, value)
                except ValueError as e:
                    _warn(str(e))
    return cfg


def init() -> bool:
    """Write the default config if missing. Returns True if created."""
    p = path()
    if p.exists():
        return False
    paths.write_private(p, DEFAULT_TOML)
    return True
