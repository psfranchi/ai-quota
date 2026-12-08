"""Burn-rate analysis: will this window run out before it resets?"""

from __future__ import annotations

from datetime import datetime, timedelta

from .model import Window, iso, parse_iso

# Projected % at reset from which a window that won't run out is still "high".
DEFAULT_WARN_PCT = 85
# The recent (last ~hour) burn rate is projected this far ahead at most; the
# window average covers the rest. Equal to a session window, so 5h windows
# behave exactly as with a single rate.
RECENT_HORIZON_HOURS = 5


def analyze(used: float, resets_at: str | None, window_seconds: int | None,
            now: datetime, recent_rate_per_hour: float | None = None,
            warn_pct: float = DEFAULT_WARN_PCT) -> dict | None:
    reset = parse_iso(resets_at)
    if not reset or not window_seconds:
        return None
    remaining = max(0.0, (reset - now).total_seconds())
    elapsed = max(0.0, window_seconds - remaining)
    elapsed_pct = 100 * elapsed / window_seconds
    out = {
        "elapsed_pct": round(elapsed_pct, 1),
        "ratio": None,             # used% / elapsed%; >1 means burning faster than sustainable
        "projected_pct": None,     # expected % at reset if the pace holds
        "eta_full": None,          # when 100% would be reached (only if before reset)
        "recent_rate_per_hour": round(recent_rate_per_hour, 2) if recent_rate_per_hour is not None else None,
        "status": "ok",            # ok | high (projected >= warn_pct) | will_run_out | exhausted
    }
    if used >= 100:
        out["status"] = "exhausted"
        return out
    # Too early in the window for a meaningful average (a 1% blip minutes after
    # a reset extrapolates wildly). A fast early burn (>= 20%) still projects.
    if (elapsed < max(1800, 0.03 * window_seconds) and used < 20) or used <= 0 or elapsed <= 0:
        return out
    avg_rate = used / (elapsed / 3600)  # pct per hour
    # Prefer the recent rate when it is higher: it reflects the current session.
    # It only holds for a session-length horizon, though; beyond that the window
    # average applies (a short burst must not project across a whole week).
    rate = max(avg_rate, recent_rate_per_hour or 0.0)
    near_h = min(remaining, RECENT_HORIZON_HOURS * 3600) / 3600
    far_h = max(0.0, remaining / 3600 - near_h)
    out["ratio"] = round(used / elapsed_pct, 2) if elapsed_pct else None
    out["projected_pct"] = round(used + rate * near_h + avg_rate * far_h, 1)
    if rate > 0:
        need = 100 - used
        if need <= rate * near_h:
            hours_to_full = need / rate
        elif avg_rate > 0:
            hours_to_full = near_h + (need - rate * near_h) / avg_rate
        else:
            hours_to_full = float("inf")
        if hours_to_full * 3600 < remaining:
            out["eta_full"] = iso(now + timedelta(hours=hours_to_full))
            out["status"] = "will_run_out"
        elif out["projected_pct"] >= warn_pct:
            out["status"] = "high"
    return out


def unused_reminder(w: Window, now: datetime, hours: float, max_used: float) -> dict | None:
    """Use it or lose it: a provider's main weekly window (id "weekly", not the
    per-model or review ones, so one reminder per provider) resets within
    `hours` with at most `max_used` % used. Sets and returns w.remind."""
    w.remind = None
    reset = parse_iso(w.resets_at)
    if w.id != "weekly" or not reset or not w.window_seconds or w.window_seconds < 86400:
        return None
    left = (reset - now).total_seconds()
    if not 0 < left <= hours * 3600 or w.used_pct > max_used:
        return None
    w.remind = {"unused_pct": round(max(0.0, 100 - w.used_pct), 1), "hours_left": round(left / 3600, 1)}
    return w.remind


def annotate(w: Window, now: datetime, recent_rate: float | None,
             warn_pct: float = DEFAULT_WARN_PCT, remind: tuple[float, float] | None = None) -> None:
    """remind: (hours, max_used_pct) to check the use-it-or-lose-it reminder, or None."""
    w.pace = analyze(w.used_pct, w.resets_at, w.window_seconds, now, recent_rate, warn_pct)
    if remind:
        unused_reminder(w, now, *remind)
