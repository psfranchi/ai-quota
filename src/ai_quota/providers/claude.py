"""Claude (Anthropic) subscription usage via the Claude Code OAuth login."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import creds, http, paths
from ..model import ProviderResult, Window, iso, parse_iso, round_minute, utcnow

ID = "claude"
NAME = "Claude"
DEFAULT_CREDENTIALS = "~/.claude/.credentials.json"
# Where Claude Code keeps its login on macOS (used there when the file is missing).
KEYCHAIN_CREDENTIALS = "keychain:Claude Code-credentials"
KEYCHAIN_HINT = "Run `claude` once, then choose Allow when macOS asks for Keychain access."
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
USAGE_PAGE = "https://claude.ai/settings/usage"
FALLBACK_CLI_VERSION = "2.1.332"
LOGIN_HINT = "Run `claude` once to refresh the login, then refresh here."
SETUP_HINT = "run `claude` once to log in"

VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
SUFFIX_RE = re.compile(r"[a-z0-9_]{1,32}")
CURRENCY_RE = re.compile(r"[A-Z]{3}")

# Known windows. Anything else shaped like {"utilization", "resets_at"} whose
# key starts with "seven_day" is picked up automatically (e.g. per-model caps).
KNOWN_WINDOWS = {
    "five_hour": ("session", "5h", 5 * 3600),
    "seven_day": ("weekly", "7d", 7 * 86400),
    "seven_day_opus": ("weekly_opus", "Opus 7d", 7 * 86400),
    "seven_day_sonnet": ("weekly_sonnet", "Sonnet 7d", 7 * 86400),
}


def _cli_version() -> str:
    """The usage endpoint rate-limits unknown clients, so we identify as the
    locally installed Claude Code version (cached for a day)."""
    cache = paths.cache_dir() / "claude-cli-version"
    try:
        if time.time() - cache.stat().st_mtime < 86400:
            v = cache.read_text().strip()
            if VERSION_RE.fullmatch(v):
                return v
    except OSError:
        pass
    version = FALLBACK_CLI_VERSION
    # Only absolute PATH entries: a relative one ("." etc.) would run whatever
    # `claude` happens to sit in the current directory.
    safe_path = os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(d))
    exe = shutil.which("claude", path=safe_path) if safe_path else None
    if exe:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"\d+\.\d+\.\d+", out)
            if m:
                version = m.group(0)
        except (OSError, subprocess.SubprocessError):
            pass
    paths.write_private(cache, version)
    return version


def credentials_source(cfg: dict) -> str:
    """The configured credentials (a path or `keychain:<service>`). On macOS
    the default file is replaced by the Keychain item when the file is missing."""
    source = cfg.get("credentials", DEFAULT_CREDENTIALS)
    if (source == DEFAULT_CREDENTIALS and sys.platform == "darwin"
            and not Path(DEFAULT_CREDENTIALS).expanduser().exists()):
        return KEYCHAIN_CREDENTIALS
    return source


def _read_credentials(source: str) -> dict:
    service = creds.keychain_service(source)
    if service is not None:
        return creds.read_keychain(service)
    return creds.read_json_file(Path(source).expanduser())


def _plan(oauth: dict) -> str | None:
    sub = oauth.get("subscriptionType")
    tier = oauth.get("rateLimitTier")
    if not isinstance(sub, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,32}", sub):
        return None
    tier = tier if isinstance(tier, str) else ""
    m = re.search(r"(\d+x)$", tier)
    return f"{sub.capitalize()} {m.group(1)}" if m else sub.capitalize()


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _parse_windows(data: dict) -> list[Window]:
    windows: list[Window] = []
    for key, value in data.items():
        if not isinstance(value, dict) or "utilization" not in value:
            continue
        if key in KNOWN_WINDOWS:
            wid, label, secs = KNOWN_WINDOWS[key]
        elif isinstance(key, str) and key.startswith("seven_day_"):
            suffix = key[10:]
            if not SUFFIX_RE.fullmatch(suffix):
                continue
            wid, secs = f"weekly_{suffix}", 7 * 86400
            label = suffix.replace("_", " ").title() + " 7d"
        else:
            continue
        used = _num(value.get("utilization"))
        if used is None:
            continue
        reset = value.get("resets_at")
        windows.append(Window(
            id=wid, label=label,
            used_pct=used,
            resets_at=iso(round_minute(parse_iso(reset))) if isinstance(reset, str) else None,
            window_seconds=secs,
        ))
    order = {v[0]: i for i, v in enumerate(KNOWN_WINDOWS.values())}
    windows.sort(key=lambda w: order.get(w.id, 99))
    return windows


def _parse_extras(data: dict) -> dict:
    extras: dict = {}
    eu = data.get("extra_usage")
    if isinstance(eu, dict) and eu.get("is_enabled") is True:
        places = eu.get("decimal_places")
        if not (isinstance(places, int) and not isinstance(places, bool) and 0 <= places <= 6):
            places = 2
        scale = 10 ** places
        used = _num(eu.get("used_credits"))
        limit = _num(eu.get("monthly_limit"))
        currency = eu.get("currency")
        extras["extra_usage"] = {
            "used": (used or 0) / scale,
            "limit": limit / scale if limit is not None else None,
            "currency": currency if isinstance(currency, str) and CURRENCY_RE.fullmatch(currency) else "USD",
            "utilization": _num(eu.get("utilization")),
        }
    return extras


def parse(data: dict) -> tuple[list[Window], dict]:
    windows = _parse_windows(data)
    # A surprising extras shape must never cost us the windows.
    try:
        extras = _parse_extras(data)
    except Exception:
        extras = {}
    return windows, extras


def fetch(cfg: dict) -> ProviderResult:
    result = ProviderResult(id=ID, name=NAME, usage_url=USAGE_PAGE)
    source = credentials_source(cfg)
    try:
        oauth = _read_credentials(source).get("claudeAiOauth")
    except creds.CredentialMissing as e:
        result.status, result.error, result.hint, result.not_set_up = "error", str(e), SETUP_HINT, True
        return result
    except creds.CredentialError as e:
        result.status, result.error = "error", str(e)
        result.hint = KEYCHAIN_HINT if creds.keychain_service(source) is not None else "Log in with `claude`."
        return result
    if not isinstance(oauth, dict):
        oauth = {}
    result.plan = _plan(oauth)
    token = oauth.get("accessToken")
    if not token:
        result.status, result.error, result.hint = "error", "no OAuth token in credentials", "Log in with `claude`."
        return result
    if not creds.valid_token(token):
        result.status, result.error, result.hint = "error", "malformed token in credentials", "Log in with `claude`."
        return result
    expires_ms = oauth.get("expiresAt")
    if isinstance(expires_ms, (int, float)) and not isinstance(expires_ms, bool) and expires_ms / 1000 < time.time():
        result.status = "expired"
        result.error = "login token expired " + datetime.fromtimestamp(expires_ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        result.hint = LOGIN_HINT
        return result

    try:
        data = http.get_json(USAGE_URL, {
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": f"claude-cli/{_cli_version()} (external, cli)",
            "Accept": "application/json",
        })
    except http.HttpError as e:
        result.status, result.error = ("expired" if e.status == 401 else "error"), str(e)
        result.hint = LOGIN_HINT if e.status == 401 else ("Rate limited; will retry later." if e.status == 429 else None)
        return result

    result.windows, result.extras = parse(data)
    result.fetched_at = iso(utcnow())
    return result
