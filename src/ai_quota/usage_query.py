"""`ai-quota usage`: token use over a period, aggregated from usage_logs.scan().

Pure: no I/O. Input is a ScanResult (numbers, project basenames and model
families only); output rows hold the same, plus local dates / minutes. No
session or request ids and no paths: a session row is identified only by its
start minute, provider, family and project.

Day rows (by="day") are keyed (date, provider, family). Their "project" field
is the --project filter value, or None when the query covers all projects (the
rows are then not split by project).

Subagents: their tokens count in every total (and are shown apart as
subagent_tokens), but a subagent is never a session and never counts for the
first-message medians. Session rows (by="session") hold main-session tokens
only: a subagent's log can't be linked to its parent session reliably, so
session rows have no subagent_tokens.

A session belongs to the day (and is listed) when its first counted turn is
inside the queried period; tokens count on the day they were used. A resumed
session (a new log file that replays the earlier turns) is the same session:
its later turns add to the original session's row, and it is not a new session.
"""

from __future__ import annotations

from datetime import date, datetime, tzinfo
from statistics import median

from .usage_logs import _SAFE, _units

TOKEN_KEYS = ("input", "cache_write", "cache_read", "output")
MAX_PROJECT = 48


def valid_project(name) -> bool:
    """True for a name usage_logs._project() can produce (safe charset, <= 48 chars)."""
    return isinstance(name, str) and 0 < len(name) <= MAX_PROJECT and not _SAFE.search(name)


def _local(minute: int, tz: tzinfo | None) -> datetime:
    t = datetime.fromtimestamp(minute * 60, tz)
    return t if tz is not None else t.astimezone()


def _tokens(tok) -> dict:
    return {k: int(v) for k, v in zip(TOKEN_KEYS, tok)}


def _sum(a, b) -> tuple:
    return tuple(x + y for x, y in zip(a, b))


def _med(values) -> float | None:
    return round(float(median(values)), 1) if values else None


def _filtered(records, project, provider):
    return [r for r in records
            if (project is None or r.project == project) and (provider is None or r.provider == provider)]


def _day_rows(records, project, tz) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for r in records:
        key = (_local(r.ts_minute, tz).date().isoformat(), r.provider, r.family)
        g = groups.setdefault(key, {"tok": (0, 0, 0, 0), "main": 0, "sub": 0, "units": 0.0,
                                    "sessions": 0, "first_cw": [], "first_in": []})
        g["tok"] = _sum(g["tok"], r.tok)
        g["units"] += _units(r.provider, r.family, r.tok)
        if r.is_subagent:
            g["sub"] += sum(r.tok)
            continue
        g["main"] += sum(r.tok)
        if r.is_first:
            g["sessions"] += 1
            g["first_in"].append(r.tok[0])
            g["first_cw"].append(r.tok[1])
    rows = []
    for (day, provider, family), g in sorted(groups.items()):
        rows.append({
            "date": day, "provider": provider, "family": family, "project": project,
            "tokens": _tokens(g["tok"]),
            "units": round(g["units"], 1),
            "sessions": g["sessions"],
            "subagent_tokens": int(g["sub"]),
            "first_msg": {"median_cache_write": _med(g["first_cw"]), "median_input": _med(g["first_in"]),
                          "n": len(g["first_cw"])},
            "tokens_per_session": round(g["main"] / g["sessions"]) if g["sessions"] else None,
        })
    return rows


def _sid(r) -> int:
    return r.file_ix if r.session is None else r.session


def _session_rows(records, tz) -> list[dict]:
    firsts = {_sid(r): r for r in records if r.is_first and not r.is_subagent}
    totals: dict[int, float] = {}
    for r in records:
        if not r.is_subagent and _sid(r) in firsts:
            totals[_sid(r)] = totals.get(_sid(r), 0) + sum(r.tok)
    ordered = sorted(firsts.items(), key=lambda kv: (kv[1].ts_minute, kv[1].provider, kv[1].family,
                                                     kv[1].project, totals[kv[0]]))
    return [{
        "start": _local(f.ts_minute, tz).isoformat(timespec="minutes"),
        "provider": f.provider, "family": f.family, "project": f.project,
        "first": _tokens(f.tok),
        "total_tokens": int(totals[ix]),
    } for ix, f in ordered]


def aggregate(scan_result, by: str = "day", project: str | None = None, provider: str | None = None,
              tz: tzinfo | None = None) -> list[dict]:
    """Rows of the scan, per day (date, provider, family) or per main session.
    tz None = the local time zone."""
    if by not in ("day", "session"):
        raise ValueError(f"unknown grouping: {by!r}")
    records = _filtered(scan_result.records, project, provider)
    return _day_rows(records, project, tz) if by == "day" else _session_rows(records, tz)


def coverage(scan_result, since: date, until: date, providers) -> dict:
    """What the logs could answer for since..until (both inclusive local dates).
    truncated: a queried provider's oldest log is newer than `since`, so days
    before it show no usage because there are no logs, not because none was used."""
    oldest = {p: scan_result.oldest.get(p) for p in providers}
    truncated = any(d is not None and since.isoformat() < d for d in oldest.values())
    return {"since": since.isoformat(), "until": until.isoformat(), "oldest": oldest,
            "truncated": truncated, "partial": bool(scan_result.partial),
            "files_scanned": scan_result.files_scanned}
