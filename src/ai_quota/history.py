"""Local usage history (JSON lines). Contains only percentages and timestamps."""

from __future__ import annotations

import json
import math
import os
from datetime import timedelta

from . import paths
from .model import ProviderResult, iso, parse_iso, round_minute, utcnow

SPARK = "▁▂▃▄▅▆▇█"
# A first reading later than this after the window start does not show the
# whole window: same value as usage_logs.BRACKET_GAP_MINUTES (not imported,
# usage_logs imports this module).
LATE_FIRST_READING_MINUTES = 30


def _file():
    return paths.state_dir() / "history.jsonl"


def load() -> list[dict]:
    try:
        lines = _file().read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("u"), (int, float)):
            out.append(r)
    return out


def _row_time(line: str):
    try:
        r = json.loads(line)
        return parse_iso(r.get("t")) if isinstance(r, dict) else None
    except ValueError:
        return None


def _append(rows: list[dict]) -> None:
    paths.ensure_private_dir(_file().parent)
    fd = os.open(_file(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def record(results: list[ProviderResult], keep_days: int) -> list[dict]:
    """Append this fetch's percentages; prune rows older than keep_days only
    when the oldest row has actually expired (avoids rewriting every time)."""
    now = utcnow()
    cutoff = now - timedelta(days=keep_days)
    new = []
    for res in results:
        if res.status != "ok" or not res.fetched_at:
            continue
        for w in res.windows:
            new.append({"t": res.fetched_at, "p": res.id, "w": w.id, "u": w.used_pct, "r": w.resets_at})
    rows = load()
    first = _row_time(_first_line())
    if first is not None and first < cutoff:
        rows = [r for r in rows if (parse_iso(r.get("t")) or now) >= cutoff] + new
        paths.write_private(_file(), "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
    elif new:
        _append(new)
        rows += new
    return rows


def _first_line() -> str:
    try:
        with open(_file()) as f:
            return f.readline()
    except OSError:
        return ""


def series(rows: list[dict], provider: str, window: str, hours: float) -> list[tuple]:
    since = utcnow() - timedelta(hours=hours)
    pts = []
    for r in rows:
        if r.get("p") == provider and r.get("w") == window:
            t = parse_iso(r.get("t"))
            if t and t >= since:
                pts.append((t, float(r["u"]), r.get("r")))
    pts.sort(key=lambda p: p[0])
    return pts


def instance_points(rows: list[dict], provider: str, window: str, resets_at: str | None) -> list[tuple]:
    """(time, used %) readings of one window instance (same resets_at), oldest first."""
    pts = []
    for r in rows:
        if r.get("p") == provider and r.get("w") == window and _same_reset(r.get("r"), resets_at):
            t, u = parse_iso(r.get("t")), float(r["u"])
            if t and math.isfinite(u):
                pts.append((t, u))
    return sorted(pts, key=lambda p: p[0])


def _same_reset(a: str | None, b: str | None) -> bool:
    # Rows written before resets_at was rounded may carry second-level jitter.
    return iso(round_minute(parse_iso(a))) == iso(round_minute(parse_iso(b)))


def recent_rate(rows: list[dict], provider: str, window: str, resets_at: str | None, used: float) -> float | None:
    """Percent per hour over roughly the last hour, within the same window instance."""
    now = utcnow()
    pts = [p for p in series(rows, provider, window, 2) if _same_reset(p[2], resets_at)]
    old = [p for p in pts if now - p[0] >= timedelta(minutes=20)]
    if not old:
        return None
    target = now - timedelta(hours=1)
    t0, u0, _ = min(old, key=lambda p: abs((p[0] - target).total_seconds()))
    hours = (now - t0).total_seconds() / 3600
    return max(0.0, (used - u0) / hours) if hours > 0 else None


def trend_text(rows: list[dict], provider: str, window: str, resets_at: str | None,
               window_seconds: int | None = None, hours: float = 24) -> str | None:
    """Readable change over the last `hours`, within the current window instance:
    "+5% since reset", "+12% in 24h", "+3% since 14:05" or "no change".
    When this instance's first reading is well after its start (computer off,
    used elsewhere), "since HH:MM" of that reading, never "since reset"."""
    now = utcnow()
    since = now - timedelta(hours=hours)
    allpts = series(rows, provider, window, hours)
    pts = [p for p in allpts if _same_reset(p[2], resets_at)]
    if len(pts) < 2:
        return None
    delta = int(round(pts[-1][1] - pts[0][1]))
    change = "no change" if delta == 0 else f"{delta:+d}%"
    reset = parse_iso(resets_at)
    started_recently = bool(reset and window_seconds
                            and reset - timedelta(seconds=window_seconds) >= since)
    reset_seen = any(not _same_reset(p[2], resets_at) for p in allpts if p[0] < pts[0][0])
    first_at = pts[0][0].astimezone().strftime('%H:%M')
    if started_recently or reset_seen:
        start = reset - timedelta(seconds=window_seconds) if reset and window_seconds else None
        if start and pts[0][0] - start > timedelta(minutes=LATE_FIRST_READING_MINUTES):
            return f"{change} since {first_at}"
        return change if delta == 0 else f"{change} since reset"
    if now - pts[0][0] >= timedelta(hours=hours - 0.5):
        return change if delta == 0 else f"{change} in {hours:g}h"
    return change if delta == 0 else f"{change} since {first_at}"


def sparkline(rows: list[dict], provider: str, window: str, hours: float = 24, buckets: int = 24) -> str:
    buckets = max(1, int(buckets))
    if hours <= 0:
        return ""
    pts = series(rows, provider, window, hours)
    if len(pts) < 2:
        return ""
    start = utcnow() - timedelta(hours=hours)
    vals: list[float | None] = [None] * buckets
    for t, u, _ in pts:
        i = min(buckets - 1, int((t - start).total_seconds() / (hours * 3600) * buckets))
        vals[i] = u if vals[i] is None else max(vals[i], u)
    out, last = [], None
    for v in vals:
        if v is None:
            out.append(" " if last is None else SPARK[min(7, int(last / 100 * 7.999))])
        else:
            last = v
            out.append(SPARK[min(7, int(v / 100 * 7.999))])
    return "".join(out).rstrip()

