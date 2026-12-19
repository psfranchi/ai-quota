from __future__ import annotations

import fcntl
import os
import re
import sys
import tomllib

from . import creds, paths

DEFAULT_TOML = """\
# ai-quota configuration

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
# Weekly report: a notification and a "last week" menu line when a weekly
# window resets. Reports are always recorded (see `ai-quota report`).
weekly_report = true

[claude]
enabled = true
# macOS: "keychain:Claude Code-credentials" reads the login from the Keychain
# (via /usr/bin/security). That is the default there when this file is missing.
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

[gnome]
# Top-bar style: "percent" (each provider's highest %), "bars" (tiny 5h and
# weekly bars per provider) or "compact" (only the single worst %).
panel_style = "percent"

[local]
# Route cheap read-only tasks (`ai-quota advise --task summarize|locate`) to a
# local model; see the quota-dispatch skill. Not probed: the caller checks the
# model answers and falls back to the normal route. Invalid values disable it.
enabled = false
provider = "ollama"   # the only value accepted for now
model = "qwen3.5-9b-32k:latest"
tasks = ["summarize", "locate"]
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


PANEL_STYLES = ("percent", "bars", "compact")
# [local]: the task kinds a local model may take, and how a model name may look.
LOCAL_PROVIDERS = ("ollama",)
LOCAL_TASKS = ("summarize", "locate")
LOCAL_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}")
LOCAL_KEYS = ("enabled", "provider", "model", "tasks")
MAX_NOTIFY_PCTS = 20

# The only settings `ai-quota config set` (and the GNOME preferences window)
# may change. Path settings (credentials, *_logs) stay hand-edit only.
EDITABLE = {
    "general": ("refresh_seconds", "warn_pct", "crit_pct", "notify_pcts", "pace_alerts", "pace_warn_pct",
                "remind_unused", "remind_hours", "remind_max_used_pct", "weekly_report"),
    "claude": ("enabled",),
    "codex": ("enabled",),
    "breakdown": ("enabled",),
    "gnome": ("panel_style",),
}


def _warn(msg: str) -> None:
    print(f"ai-quota: config: {msg}; using the default", file=sys.stderr)


def _valid(section: str, key: str, value):
    """Return the coerced value, or raise ValueError if it is unusable."""
    if section == "local" and key not in LOCAL_KEYS:
        # A typo (`modle`, `taks`) would otherwise leave a default the user did not choose.
        raise ValueError(f"[local] unknown key {key[:40]!r} (keys: {', '.join(LOCAL_KEYS)})")
    if key in INT_BOUNDS:
        lo, hi = INT_BOUNDS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"[{section}] {key} must be a number between {lo} and {hi}")
        return int(value)
    if key == "notify_pcts":
        if not isinstance(value, list) or len(value) > MAX_NOTIFY_PCTS or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 1000 for v in value):
            raise ValueError(f"[{section}] {key} must be a list of at most {MAX_NOTIFY_PCTS} numbers")
        return [float(v) if isinstance(v, float) else int(v) for v in value]
    if key in ("pace_alerts", "enabled", "remind_unused", "weekly_report"):
        if not isinstance(value, bool):
            raise ValueError(f"[{section}] {key} must be true or false")
        return value
    if key == "credentials":
        if not isinstance(value, str) or not value:
            raise ValueError(f"[{section}] {key} must be a path string")
        service = creds.keychain_service(value)
        if service is not None and (section != "claude" or not creds.valid_service(service)):
            raise ValueError(f"[{section}] {key}: keychain:<service> is only for [claude], with a service"
                             " name of letters, digits, spaces and ._-")
        return value
    if key == "panel_style":
        if value not in PANEL_STYLES:
            raise ValueError(f"[{section}] {key} must be one of: {', '.join(PANEL_STYLES)}")
        return value
    if key in ("claude_logs", "codex_logs"):
        if not isinstance(value, str) or not os.path.isabs(os.path.expanduser(value)):
            raise ValueError(f"[{section}] {key} must be an absolute path (~ allowed)")
        return value
    if section == "local":
        return _valid_local(key, value)
    return value


def _valid_local(key: str, value):
    if key == "provider" and value not in LOCAL_PROVIDERS:
        raise ValueError(f"[local] provider must be one of: {', '.join(LOCAL_PROVIDERS)}")
    if key == "model" and not (isinstance(value, str) and LOCAL_MODEL.fullmatch(value)):
        raise ValueError("[local] model must be 1-64 letters, digits or ._:/-, starting with a letter or digit")
    if key == "tasks":
        if not isinstance(value, list) or not all(isinstance(t, str) and t in LOCAL_TASKS for t in value):
            raise ValueError(f"[local] tasks must be a list of: {', '.join(LOCAL_TASKS)}")
        if not value:
            raise ValueError("[local] tasks must not be empty")
        return list(dict.fromkeys(value))
    return value


def load() -> dict:
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    p = path()
    if p.exists():
        with open(p, "rb") as f:
            user = tomllib.load(f)
        bad_local = False
        for section, values in user.items():
            if not isinstance(values, dict):
                continue
            dest = cfg.setdefault(section, {})
            for key, value in values.items():
                try:
                    dest[key] = _valid(section, key, value)
                except ValueError as e:
                    _warn(str(e))
                    bad_local = bad_local or section == "local"
        if bad_local and cfg["local"]["enabled"]:
            # A default model or task list the user did not choose must not go live.
            cfg["local"]["enabled"] = False
            print("ai-quota: config: [local] is disabled until its settings are fixed", file=sys.stderr)
    return cfg


def init() -> bool:
    """Write the default config if missing. Returns True if created."""
    p = path()
    if p.exists():
        return False
    paths.write_private(p, DEFAULT_TOML)
    return True


# ---------- `ai-quota config get / set` ----------

def _kind(key: str) -> dict:
    if key in INT_BOUNDS:
        lo, hi = INT_BOUNDS[key]
        return {"type": "int", "min": lo, "max": hi}
    if key == "notify_pcts":
        return {"type": "list", "min": 0, "max": 1000}
    if key == "panel_style":
        return {"type": "enum", "choices": list(PANEL_STYLES)}
    return {"type": "bool"}


def editable(cfg: dict) -> dict:
    """{"section.key": {"value": ..., "type": ..., bounds}} for the allowlisted keys only."""
    return {f"{section}.{key}": {"value": cfg[section][key], **_kind(key)}
            for section, keys in EDITABLE.items() for key in keys}


def _toml(value) -> str:
    """TOML text for a validated value. Only these types ever reach the file."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str) and value in PANEL_STYLES:
        return f'"{value}"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    raise ValueError("unsupported value")


def parse_value(name: str, raw: str) -> tuple[str, str, object]:
    """Validate `section.key` and a TOML scalar / list. Returns (section, key, value)."""
    section, _, key = name.partition(".")
    if key not in EDITABLE.get(section, ()):
        raise ValueError(f"{name} cannot be set here (allowed: "
                         + ", ".join(f"{s}.{k}" for s, ks in EDITABLE.items() for k in ks) + ")")
    if "\n" in raw or "\r" in raw:
        raise ValueError("the value must be on one line")
    try:
        value = tomllib.loads(f"v = {raw}")["v"]
    except tomllib.TOMLDecodeError:
        if key != "panel_style":
            raise ValueError(f"{name}: not a valid value: {raw!r}") from None
        value = raw  # allow a bare word: panel_style bars
    return section, key, _valid(section, key, value)


_SECTION = re.compile(r"^\s*\[\s*([A-Za-z0-9_-]+)\s*\]\s*(#.*)?$")
_ANY_TABLE = re.compile(r"^\s*\[")


def _split_comment(line: str) -> tuple[str, str]:
    """(code, comment) of one TOML line: the comment starts at the first "#"
    outside a basic ("...") or literal ('...') string."""
    quote, i = None, 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[:i], line[i:]
        i += 1
    return line, ""


def _edit(text: str, section: str, key: str, value, nl: str = "\n") -> str:
    """Replace `key = ...` inside [section] (or add it after the section's last
    key/value line), leaving every other line as is. `nl` is the file's line ending."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    new = f"{key} = {_toml(value)}"
    key_re = re.compile(rf"^(\s*){re.escape(key)}\s*=\s*(.*)$")
    cur, last = None, None  # current section; index of [section]'s header or last key/value line
    for i, line in enumerate(lines):
        code, _comment = _split_comment(line.rstrip("\r\n"))
        m = _SECTION.match(line.rstrip("\r\n"))
        if m:
            cur = m.group(1)
            if cur == section and last is None:
                last = i
        elif _ANY_TABLE.match(code):
            cur = None  # [[array]] or a dotted table header: not ours
        elif cur == section:
            km = key_re.match(code)
            if km:
                # A list value may span several lines: replace through its closing bracket.
                end, depth = i, km.group(2).count("[") - km.group(2).count("]")
                while depth > 0 and end + 1 < len(lines):
                    end += 1
                    body = _split_comment(lines[end].rstrip("\r\n"))[0]
                    depth += body.count("[") - body.count("]")
                body, comment = _split_comment(lines[end].rstrip("\r\n"))
                tail = body[len(body.rstrip()):] + comment if comment and end == i else ""
                lines[i:end + 1] = [f"{km.group(1)}{new}{tail}{nl}"]
                return "".join(lines)
            if code.strip():
                last = i
    if last is None:
        sep = nl if lines and lines[-1].strip() else ""
        return "".join(lines) + f"{sep}[{section}]{nl}{new}{nl}"
    lines.insert(last + 1, new + nl)
    return "".join(lines)


def set_value(name: str, raw: str) -> tuple[str, object]:
    """`ai-quota config set`: validate, edit config.toml in place (comments
    kept), check the result parses to exactly the intended change, then write
    it atomically (0600). Raises ValueError and writes nothing on any problem."""
    section, key, value = parse_value(name, raw)
    p = path()
    # Serialise writers (e.g. two quick changes in the preferences window).
    fd = os.open(paths.ensure_private_dir(p.parent) / ".config.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _set_locked(p, section, key, value, name)
    finally:
        os.close(fd)


def _set_locked(p, section: str, key: str, value, name: str) -> tuple[str, object]:
    if p.is_symlink():
        raise ValueError(f"{p} is a symlink; edit it by hand")
    if p.exists():
        with open(p, newline="") as f:  # keep \r\n line endings as they are
            text = f.read()
    else:
        text = DEFAULT_TOML
    nl = "\r\n" if "\r\n" in text else "\n"
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{p} is not valid TOML ({e}); fix it by hand first") from None
    after_text = _edit(text, section, key, value, nl)
    expected = {k: dict(v) if isinstance(v, dict) else v for k, v in before.items()}
    if not isinstance(expected.setdefault(section, {}), dict):
        raise ValueError(f"[{section}] is not a table in {p}; edit it by hand")
    expected[section][key] = value
    try:
        ok = tomllib.loads(after_text) == expected
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise ValueError(f"could not update {name} safely in {p}; edit it by hand")
    paths.write_private(p, after_text)
    return f"{section}.{key}", value
