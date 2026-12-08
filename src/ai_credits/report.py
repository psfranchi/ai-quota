"""Weekly report: a summary of a provider's main weekly window once it has reset.

Built from the local history (percentages, timestamps), the Codex meter
readings and the session-log index. reports.jsonl (append-only, 0600) holds
only percentages, timestamps, weekday names, model families and sanitised
project basenames, never text, ids or paths.
"""

from __future__ import annotations

import json
import math
import os
import stat
from datetime import datetime, timedelta

from . import history, pace, paths, usage_logs
from .model import iso, parse_iso, round_minute, utcnow
from .providers import PROVIDERS

WINDOW_ID = "weekly"
KEEP_PER_PROVIDER = 12
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# A rise counts towards a weekday only if the reading before it is this close
# (otherwise it may have happened on an earlier day).
DAY_RISE_MAX_GAP = timedelta(hours=6)
# vs_prev compares with the previous report only if it ended this close to this window's start.
PREV_MAX_GAP = timedelta(hours=2)
MAX_FILE_BYTES = 1024 * 1024  # larger (or unreadable): never appended to
MAX_ROW_BYTES = 8 * 1024
MAX_TOP = 3


def _file():
    return paths.state_dir() / "reports.jsonl"


def report_id(pid: str, resets_at: str | None) -> str | None:
    """(provider, ended resets_at rounded to the minute): one report per window instance."""
    end = round_minute(parse_iso(resets_at))
    return f"{pid}:{iso(end)}" if end else None


# ---------- validation (each row rebuilt from an allowlist) ----------

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _clean_top(top) -> list | None:
    if top is None:
        return None
    if not isinstance(top, list) or len(top) > MAX_TOP:
        raise ValueError
    out = []
    for t in top:
        proj, fam, share = t.get("project"), t.get("family"), t.get("share_pct")
        if proj is not None and not (isinstance(proj, str) and len(proj) <= 48
                                     and usage_logs._SAFE.sub("", proj) == proj):
            raise ValueError
        if fam is not None and not (isinstance(fam, str) and len(fam) <= 16):
            raise ValueError
        if not _num(share):
            raise ValueError
        out.append({"project": proj, "family": fam, "share_pct": share})
    return out


def _clean_coverage(c) -> dict | None:
    if c is None:
        return None
    x = c.get("unattributed_pct", 0.0)  # absent in rows from the first 0.5.0 build
    if not (_num(c.get("logged_pct")) and _num(c.get("unlogged_pct")) and _num(x)
            and isinstance(c.get("approx"), bool)):
        raise ValueError
    return {"logged_pct": c["logged_pct"], "unlogged_pct": c["unlogged_pct"], "unattributed_pct": x,
            "approx": c["approx"]}


def _clean(r) -> dict | None:
    """A copy of a stored row with known keys and types only, or None if damaged."""
    try:
        pid, end = r["provider"], r["end"]
        if pid not in PROVIDERS or r["id"] != report_id(pid, end):
            return None
        if not all(isinstance(r[k], str) and parse_iso(r[k]) for k in ("start", "end", "created_at")):
            return None
        if not (_num(r["final_pct"]) and isinstance(r["hit_limit"], bool) and isinstance(r["pace_warned"], bool)):
            return None
        for k in ("days_to_limit", "vs_prev"):
            if r.get(k) is not None and not _num(r[k]):
                return None
        peak = r.get("peak_day")
        if peak is not None:
            if not (peak.get("day") in WEEKDAYS and _num(peak.get("rise"))):
                return None
            peak = {"day": peak["day"], "rise": peak["rise"]}
        return {"id": r["id"], "provider": pid, "start": r["start"], "end": end, "created_at": r["created_at"],
                "final_pct": r["final_pct"], "peak_day": peak, "hit_limit": r["hit_limit"],
                "days_to_limit": r.get("days_to_limit"), "pace_warned": r["pace_warned"],
                "top": _clean_top(r.get("top")), "coverage": _clean_coverage(r.get("coverage")),
                "vs_prev": r.get("vs_prev")}
    except (KeyError, TypeError, AttributeError, ValueError):
        return None


# ---------- storage ----------

def read() -> list[dict] | None:
    """All valid reports, oldest first (a repeated id keeps its last copy).
    [] if there is no file; None if it is unreadable, not a regular file
    (symlink) or over MAX_FILE_BYTES: then nothing is appended to it."""
    try:
        fd = os.open(_file(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
            return None
        data = os.read(fd, MAX_FILE_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        return None
    out: dict[str, dict] = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        if len(line) > MAX_ROW_BYTES:
            continue
        try:
            r = _clean(json.loads(line))
        except (ValueError, RecursionError):
            continue
        if r:
            out.pop(r["id"], None)
            out[r["id"]] = r
    return list(out.values())


def load() -> list[dict]:
    """Like read(), but [] when the file can't be used."""
    return read() or []


def _line(r: dict) -> str:
    return json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n"


def _append(r: dict) -> None:
    paths.ensure_private_dir(_file().parent)
    fd = os.open(_file(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(_line(r))


def record(r: dict, existing: list[dict]) -> list[dict]:
    """Append a report; rewrite the file (atomic, 0600) when a provider has
    more than KEEP_PER_PROVIDER reports. Returns the reports now stored."""
    rows = [x for x in existing if x["id"] != r["id"]] + [r]
    mine = [x for x in rows if x["provider"] == r["provider"]]
    if len(mine) > KEEP_PER_PROVIDER:
        drop = {x["id"] for x in sorted(mine, key=lambda x: x["end"])[:-KEEP_PER_PROVIDER]}
        rows = [x for x in rows if x["id"] not in drop]
        paths.write_private(_file(), "".join(_line(x) for x in rows))
    else:
        _append(r)
    return rows


def latest(reports: list[dict], pid: str) -> dict | None:
    mine = [r for r in reports if r["provider"] == pid]
    return max(mine, key=lambda r: r["end"]) if mine else None


# ---------- building ----------

def _points(rows: list[dict], index: dict, pid: str, resets_at: str, start: datetime,
            end: datetime) -> list[tuple[datetime, float]]:
    lo, hi = int(start.timestamp() // 60), int(end.timestamp() // 60)
    pts = [(t, u) for t, u in history.instance_points(rows, pid, WINDOW_ID, resets_at) if start <= t <= end]
    for m, u in usage_logs.meter_points(index, pid, resets_at, int((end - start).total_seconds()), lo, hi):
        pts.append((datetime.fromtimestamp(m * 60, start.tzinfo), u))
    return sorted(pts, key=lambda p: p[0])


def build(rows: list[dict], index: dict | None, pid: str, ended_resets_at: str, window_seconds: int,
          prev: dict | None = None, now: datetime | None = None) -> dict | None:
    """The report for the window instance that ended at ended_resets_at, or
    None if fewer than 2 readings of it are known or all of them are 0 (e.g. a
    reset time that slid between fetches). index None (breakdown off, or not
    ready in time): no top projects and no coverage."""
    now = now or utcnow()
    end = round_minute(parse_iso(ended_resets_at))
    if not end or not window_seconds or end > now:
        return None
    start = end - timedelta(seconds=window_seconds)
    pts = _points(rows, index or {}, pid, ended_resets_at, start, end)
    if len(pts) < 2 or not any(u > 0 for _t, u in pts):
        return None
    final = pts[-1][1]
    # Biggest rise per local weekday: a rise counts on the day it was seen,
    # if the reading before it (or the window start) is close enough.
    rises: dict[str, float] = {}
    prev_t, prev_u = start, 0.0
    for t, u in pts:
        if u > prev_u and t - prev_t <= DAY_RISE_MAX_GAP:
            day = WEEKDAYS[t.astimezone().weekday()]
            rises[day] = rises.get(day, 0.0) + u - prev_u
        prev_t, prev_u = t, max(prev_u, u)
    peak = max(rises.items(), key=lambda kv: kv[1]) if rises else None
    hit = next((t for t, u in pts if u >= 100), None)
    # No pace history is kept: would the window-average pace have warned at any reading?
    warned = hit is not None or any(
        (pace.analyze(u, iso(end), window_seconds, t) or {}).get("status") == "will_run_out" for t, u in pts)
    if index is None:
        top, cov = None, None
    else:
        top = [{"project": t["project"], "family": t["family"], "share_pct": t["share_pct"]}
               for t in usage_logs.breakdown(index, pid, start, end, used_pct=final, top=MAX_TOP)]
        cov = usage_logs.window_coverage(rows, index, pid, WINDOW_ID, iso(end), window_seconds, final)
    prev_end = parse_iso(prev.get("end")) if isinstance(prev, dict) else None
    prev_final = prev.get("final_pct") if prev_end and abs(prev_end - start) <= PREV_MAX_GAP else None
    return {
        "id": report_id(pid, ended_resets_at),
        "provider": pid,
        "start": iso(start),
        "end": iso(end),
        "created_at": iso(now),
        "final_pct": round(final, 1),
        "peak_day": {"day": peak[0], "rise": round(peak[1], 1)} if peak else None,
        "hit_limit": hit is not None,
        "days_to_limit": round((hit - start).total_seconds() / 86400, 1) if hit else None,
        "pace_warned": warned,
        "top": top,
        "coverage": cov,
        "vs_prev": round(final - prev_final, 1) if _num(prev_final) else None,
    }


def ended_instances(rows: list[dict], pid: str, now: datetime) -> list[str]:
    """resets_at of the weekly window instances in history that have ended, newest first."""
    seen = {}
    for r in rows:
        if r.get("p") == pid and r.get("w") == WINDOW_ID:
            end = round_minute(parse_iso(r.get("r")))
            if end and end <= now:
                seen[end] = iso(end)
    return [seen[k] for k in sorted(seen, reverse=True)]


def update(rows: list[dict], index: dict | None, pid: str, window_seconds: int | None,
           reports: list[dict], now: datetime | None = None) -> list[dict]:
    """Build the report of the newest ended weekly instance in history that
    has enough readings, unless it is stored already (on reset, and as a
    backfill). Idempotent. Returns the reports now stored."""
    now = now or utcnow()
    if not window_seconds:
        return reports
    stored = {r["id"] for r in reports}
    for ended in ended_instances(rows, pid, now):
        if report_id(pid, ended) in stored:
            return reports
        prev = latest([r for r in reports if r["end"] < ended], pid)
        r = build(rows, index, pid, ended, window_seconds, prev=prev, now=now)
        if r:
            return record(r, reports)
    return reports
