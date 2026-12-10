"""OpenAI Codex (ChatGPT plan) usage via the Codex CLI login."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import creds, http
from ..model import ProviderResult, Window, iso, round_minute, utcnow

ID = "codex"
NAME = "Codex"
DEFAULT_CREDENTIALS = "~/.codex/auth.json"
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
USAGE_PAGE = "https://chatgpt.com/codex/settings/usage"
LOGIN_HINT = "Run `codex` once to refresh the login, then refresh here."
SETUP_HINT = "run `codex login` once to log in"
PLAN_RE = re.compile(r"[A-Za-z0-9 _-]{1,32}")


def _label(seconds: int | None) -> str:
    if not seconds:
        return "?"
    if seconds % 604800 == 0:
        return "wk" if seconds == 604800 else f"{seconds // 604800}wk"
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    return f"{round(seconds / 3600)}h"


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _window(w, review: bool = False) -> Window | None:
    if not isinstance(w, dict):
        return None
    used = _num(w.get("used_percent"))
    if used is None:
        return None
    secs = w.get("limit_window_seconds")
    secs = int(secs) if _num(secs) is not None and secs > 0 else None
    reset = _num(w.get("reset_at"))
    # Identify windows by their length, not by their position in the
    # response: a plan whose only limit is weekly may send it as "primary".
    base = "session" if secs is not None and secs <= 86400 else "weekly"
    try:
        resets_at = iso(round_minute(datetime.fromtimestamp(reset, timezone.utc))) if reset is not None else None
    except (OverflowError, OSError, ValueError):
        resets_at = None
    return Window(
        id=("review_" if review else "") + base,
        label=(("Review " if review else "") + _label(secs)).strip(),
        used_pct=used,
        resets_at=resets_at,
        window_seconds=secs,
    )


def _parse_windows(data: dict) -> list[Window]:
    windows: list[Window] = []
    seen: set[str] = set()
    for section, review in (("rate_limit", False), ("code_review_rate_limit", True)):
        rl = data.get(section)
        if not isinstance(rl, dict):
            continue
        for key in ("primary_window", "secondary_window"):
            w = _window(rl.get(key), review)
            if w and w.id not in seen:
                seen.add(w.id)
                windows.append(w)
    return windows


def _parse_extras(data: dict) -> dict:
    extras: dict = {}
    credits = data.get("credits")
    if isinstance(credits, dict) and (credits.get("has_credits") is True or credits.get("unlimited") is True):
        bal = credits.get("balance")
        if isinstance(bal, str):
            try:
                float(bal)
            except ValueError:
                bal = None
        elif _num(bal) is None:
            bal = None
        extras["credits"] = {"balance": bal, "unlimited": credits.get("unlimited") is True}
    rrc = data.get("rate_limit_reset_credits")
    resets = rrc.get("available_count") if isinstance(rrc, dict) else None
    if isinstance(resets, int) and not isinstance(resets, bool) and resets > 0:
        extras["reset_credits"] = resets
    rl = data.get("rate_limit")
    if isinstance(rl, dict) and rl.get("limit_reached") is True:
        extras["limit_reached"] = True
    return extras


def parse(data: dict) -> tuple[list[Window], dict, str | None]:
    windows = _parse_windows(data)
    # A surprising extras shape must never cost us the windows.
    try:
        extras = _parse_extras(data)
    except Exception:
        extras = {}
    plan = data.get("plan_type")
    plan = plan.capitalize() if isinstance(plan, str) and PLAN_RE.fullmatch(plan) else None
    return windows, extras, plan


def fetch(cfg: dict) -> ProviderResult:
    result = ProviderResult(id=ID, name=NAME, usage_url=USAGE_PAGE)
    path = Path(cfg.get("credentials", DEFAULT_CREDENTIALS)).expanduser()
    try:
        auth = creds.read_json_file(path)
    except creds.CredentialMissing as e:
        result.status, result.error, result.hint, result.not_set_up = "error", str(e), SETUP_HINT, True
        return result
    except creds.CredentialError as e:
        result.status, result.error, result.hint = "error", str(e), "Log in with `codex login`."
        return result
    tokens = auth.get("tokens")
    if not isinstance(tokens, dict):
        tokens = {}
    token = tokens.get("access_token")
    if not token:
        result.status, result.error = "error", "no ChatGPT login in auth.json (API-key mode has no plan limits)"
        result.hint = "Log in with `codex login` using your ChatGPT account."
        return result
    account = tokens.get("account_id")
    if not creds.valid_token(token) or (account and not creds.valid_token(account)):
        result.status, result.error, result.hint = "error", "malformed token in credentials", "Log in with `codex login`."
        return result
    exp = creds.jwt_exp(token)
    if exp is not None and exp < time.time():
        result.status, result.error, result.hint = "expired", "login token expired", LOGIN_HINT
        return result

    headers = {"Authorization": f"Bearer {token}", "User-Agent": "codex-cli", "Accept": "application/json"}
    if account:
        headers["ChatGPT-Account-Id"] = account
    try:
        data = http.get_json(USAGE_URL, headers)
    except http.HttpError as e:
        result.status, result.error = ("expired" if e.status == 401 else "error"), str(e)
        result.hint = LOGIN_HINT if e.status == 401 else ("Rate limited; will retry later." if e.status == 429 else None)
        return result

    result.windows, result.extras, result.plan = parse(data)
    result.fetched_at = iso(utcnow())
    return result
