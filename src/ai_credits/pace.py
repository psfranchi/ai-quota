"""Burn-rate analysis: will this window run out before it resets?"""

from __future__ import annotations

from datetime import datetime, timedelta

from .model import Window, iso, parse_iso

# Projected % at reset from which a window that won't run out is still "high".
DEFAULT_WARN_PCT = 85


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
    rate = max(avg_rate, recent_rate_per_hour or 0.0)
    out["ratio"] = round(used / elapsed_pct, 2) if elapsed_pct else None
    out["projected_pct"] = round(used + rate * remaining / 3600, 1)
    if rate > 0:
        hours_to_full = (100 - used) / rate
        if hours_to_full * 3600 < remaining:
            out["eta_full"] = iso(now + timedelta(hours=hours_to_full))
            out["status"] = "will_run_out"
        elif out["projected_pct"] >= warn_pct:
            out["status"] = "high"
    return out


def annotate(w: Window, now: datetime, recent_rate: float | None,
             warn_pct: float = DEFAULT_WARN_PCT) -> None:
    w.pace = analyze(w.used_pct, w.resets_at, w.window_seconds, now, recent_rate, warn_pct)
