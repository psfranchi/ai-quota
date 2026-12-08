"""Output formats: pretty terminal, one-line, waybar, Claude Code statusline."""

from __future__ import annotations

import html
import json
import os
import re
import sys

from .model import parse_iso, utcnow

SHOW_UNLOGGED_PCT = 5  # the UI mentions unlogged / unattributed use from this % of the window

COLORS = {"normal": "32", "warning": "33", "critical": "31", "unknown": "90"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean(value) -> str:
    """Backstop against terminal escape injection: strip C0/C1 control
    characters from any text that came from an API or a cache file."""
    return _CONTROL.sub("", str(value))


def _c(text: str, sev: str, enable: bool) -> str:
    return f"\033[{COLORS.get(sev, '0')}m{text}\033[0m" if enable else text


def use_color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def countdown(resets_at: str | None) -> str:
    t = parse_iso(resets_at)
    if not t:
        return "?"
    s = int((t - utcnow()).total_seconds())
    if s <= 0:
        return "now"
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"


def local_time(ts: str | None, with_day: bool = False) -> str:
    t = parse_iso(ts)
    if not t:
        return "?"
    lt = t.astimezone()
    return lt.strftime("%a %H:%M" if with_day or (t - utcnow()).total_seconds() > 86400 else "%H:%M")


def bar(pct: float, width: int = 20) -> str:
    filled = max(0, min(width, round(pct / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def pace_text(p: dict | None) -> str:
    if not p:
        return ""
    st = p["status"]
    if st == "exhausted":
        return "limit reached"
    if st == "will_run_out":
        return f"⚠ on pace to run out at {local_time(p['eta_full'])}"
    if st == "high":
        return f"Tight: ~{p['projected_pct']:.0f}% by reset"
    if p.get("projected_pct") is not None:
        return f"pace ok (→{p['projected_pct']:.0f}% at reset)"
    return ""


def remind_text(r: dict | None) -> str:
    if not isinstance(r, dict):
        return ""
    unused, hours = r.get("unused_pct"), r.get("hours_left")
    if not isinstance(unused, (int, float)) or not isinstance(hours, (int, float)):
        return ""
    left = f"{hours:.0f}h" if hours >= 1 else "<1h"
    return f"{unused:.0f}% unused, resets in {left}"


def _pct(coverage, key) -> float | None:
    v = coverage.get(key) if isinstance(coverage, dict) else None
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def unlogged_text(coverage) -> str:
    """'unlogged ~35% (web/cloud/other machine) · unattributed ~10% (machine was
    off or not tracking)', each part from SHOW_UNLOGGED_PCT % of the window."""
    parts = []
    u, x = _pct(coverage, "unlogged_pct"), _pct(coverage, "unattributed_pct")
    if u is not None and u >= SHOW_UNLOGGED_PCT:
        parts.append(f"unlogged ~{u:.0f}% (web/cloud/other machine)")
    if x is not None and x >= SHOW_UNLOGGED_PCT:
        parts.append(f"unattributed ~{x:.0f}% (machine was off or not tracking)")
    return " · ".join(parts)


def top_text(top, coverage=None) -> str:
    """'of logged use: ai_credits 62% · notes 25% · other 13%': shares of the usage
    logged on this machine (web, desktop and other machines aren't in the logs),
    then ' — unlogged ~35% (web/cloud/other machine)' when that part is large."""
    parts = []
    for t in top or []:
        name = clean(t["project"]) if t.get("project") is not None else "other"
        pct = t.get("share_pct")
        parts.append(f"{name} {pct:.0f}%" if isinstance(pct, (int, float)) else name)
    logged = "of logged use: " + " · ".join(parts) if parts else ""
    return " — ".join(x for x in (logged, unlogged_text(coverage)) if x)


def _date_range(start, end) -> str:
    """'Dec 1–8' (local dates; the end is the reset moment)."""
    a, b = start.astimezone(), end.astimezone()
    tail = f"{b.day}" if (a.year, a.month) == (b.year, b.month) else f"{b.strftime('%b')} {b.day}"
    return f"{a.strftime('%b')} {a.day}–{tail}"


def report_text(r: dict, name: str) -> str:
    """A weekly report (report.build) as three short lines."""
    start, end = parse_iso(r.get("start")), parse_iso(r.get("end"))
    when = f" ({_date_range(start, end)})" if start and end else ""
    vs = r.get("vs_prev")
    vs = f" ({vs:+.0f} vs prior week)" if isinstance(vs, (int, float)) else ""
    lines = [f"{clean(name)} weekly{when}: {r['final_pct']:.0f}% used{vs}"]
    peak = r.get("peak_day")
    busy = f"busiest: {clean(peak['day'])} +{peak['rise']:.0f}%" if isinstance(peak, dict) else ""
    days = r.get("days_to_limit")
    if r.get("hit_limit"):
        limit = f"hit the limit after {days:.1f} days" if isinstance(days, (int, float)) else "hit the limit"
    elif r.get("pace_warned"):
        limit = "didn't hit the limit (the pace warned it might)"
    else:
        limit = "didn't hit the limit"
    lines.append("  " + " · ".join(x for x in (busy, limit) if x))
    top = top_text(r.get("top"), r.get("coverage"))
    if top:
        lines.append(f"  {top}")
    return "\n".join(lines)


def _status_note(p: dict) -> str:
    return "login expired" if p.get("status") == "expired" else "offline"


def pretty(snap: dict, color: bool | None = None) -> str:
    col = use_color() if color is None else color
    lines = []
    for p in snap["providers"]:
        name = clean(p["name"]) + (f" · {clean(p['plan'])}" if p.get("plan") else "")
        head = _c(name, p["severity"], col)
        if p.get("stale"):
            head += _c(f"  ({_status_note(p)}, showing last data)", "unknown", col)
        lines.append(head)
        if p["status"] != "ok":
            lines.append(f"  {_c(p['status'].upper(), 'critical', col)}: {clean(p.get('error'))}")
            if p.get("hint"):
                lines.append(f"  → {clean(p['hint'])}")
        for w in p["windows"]:
            pct = f"{w['used_pct']:5.1f}%"
            reset = f"resets {local_time(w['resets_at'])} (in {countdown(w['resets_at'])})"
            lines.append(f"  {clean(w['label']):<10} {_c(bar(w['used_pct']), w.get('severity', 'unknown'), col)} {pct}  {reset}")
            trend = "  ".join(clean(x) for x in (w.get("trend_text"), w.get("trend")) if x)
            remind = "" if p.get("stale") else remind_text(w.get("remind"))
            extra = "  ".join(x for x in (pace_text(w.get("pace")), remind,
                                          trend and f"24h {trend}") if x)
            if extra:
                lines.append(f"  {'':<10} {extra}")
            top = top_text(w.get("top"), w.get("coverage"))
            if top:
                lines.append(f"  {'':<10} {top}")
        ex = p.get("extras") or {}
        if "extra_usage" in ex:
            e = ex["extra_usage"]
            lim = f" / {e['limit']:.2f}" if e.get("limit") is not None else ""
            lines.append(f"  extra usage: {e['used']:.2f}{lim} {clean(e['currency'])}")
        if "credits" in ex:
            c = ex["credits"]
            lines.append(f"  credits: {'unlimited' if c['unlimited'] else clean(c['balance'])}")
        if ex.get("reset_credits"):
            lines.append(f"  rate-limit reset credits available: {clean(ex['reset_credits'])}")
        lines.append("")
    if not snap["providers"]:
        lines.extend(["No providers enabled (see ai-credits init-config).", ""])
    gen = parse_iso(snap.get("generated_at"))
    if gen:
        age = int((utcnow() - gen).total_seconds())
        lines.append(_c(f"updated {age}s ago" + (" (cached)" if snap.get("from_cache") else ""), "unknown", col))
    return "\n".join(lines)


def _short(p: dict) -> str:
    name = clean(p["name"])
    if p["status"] != "ok" and not p.get("stale"):
        return f"{name} {'login?' if p['status'] == 'expired' else 'err'}"
    parts = "/".join(f"{w['used_pct']:.0f}%" for w in p["windows"][:2])
    warn = any((w.get("pace") or {}).get("status") in ("will_run_out", "exhausted") for w in p["windows"])
    note = " login?" if p["status"] == "expired" else ""
    return f"{name} {parts}{' ⚠' if warn else ''}{note}"


def line(snap: dict) -> str:
    return " · ".join(_short(p) for p in snap["providers"]) or "AI –"


def waybar(snap: dict) -> str:
    worst = snap.get("worst_pct")
    return json.dumps({
        "text": html.escape(line(snap)),
        "tooltip": html.escape(pretty_plain(snap)),
        "class": snap["severity"],
        "percentage": round(worst) if isinstance(worst, (int, float)) else 0,
    })


def pretty_plain(snap: dict) -> str:
    return pretty(snap, color=False)


def statusline(snap: dict) -> str:
    """Compact line for Claude Code's statusLine, with ANSI colours."""
    out = []
    for p in snap["providers"]:
        name = clean(p["name"])
        if p["status"] != "ok" and not p.get("stale"):
            out.append(_c(f"{name} {'login?' if p['status'] == 'expired' else '?'}", "unknown", True))
            continue
        ws = [f"{clean(w['label'])} {w['used_pct']:.0f}%" for w in p["windows"][:2]]
        s = p["windows"][0]["resets_at"] if p["windows"] else None
        txt = f"{name} {' '.join(ws)}" + (f" ↻{countdown(s)}" if s else "")
        if p["status"] == "expired":
            txt += " login?"
        out.append(_c(txt, p["severity"], True))
    return " │ ".join(out) or _c("AI –", "unknown", True)
