"""Output formats: pretty terminal, one-line, waybar, Claude Code statusline."""

from __future__ import annotations

import html
import json
import math
import os
import re
import sys
import unicodedata

from .model import parse_iso, utcnow

SHOW_UNLOGGED_PCT = 5  # the UI mentions unlogged / unattributed use from this % of the window

COLORS = {"normal": "32", "warning": "33", "critical": "31", "unknown": "90"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Also dropped: format characters (bidi overrides, zero-width...) and the
# Unicode line / paragraph separators U+2028 / U+2029, which some consumers
# (SwiftBar, notifications) treat as line breaks.
_STRIP_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
REPORT_MAX_AGE_S = 8 * 86400  # a report of a week that ended longer ago is not "last week"


def clean(value) -> str:
    """Backstop against terminal escape / text injection: strip control,
    format and line/paragraph-separator characters from any text that came
    from an API or a cache file."""
    text = _CONTROL.sub("", str(value))
    if text.isascii():
        return text
    return "".join(ch for ch in text if unicodedata.category(ch) not in _STRIP_CATEGORIES)


def js_round(x: float) -> int:
    """Round half up, like JavaScript's Math.round (Python's round() is half-even)."""
    return math.floor(x + 0.5)


def last_report(p: dict, now_ms: float) -> dict | None:
    """The provider's newest weekly report if well-formed and recent (extension.js lastReport)."""
    r = p.get("last_report")
    if not isinstance(r, dict) or not isinstance(r.get("id"), str):
        return None
    pct = r.get("final_pct")
    if not isinstance(pct, (int, float)) or isinstance(pct, bool) or not math.isfinite(pct):
        return None
    end = parse_iso(r.get("end")) if isinstance(r.get("end"), str) else None
    if end is None or now_ms - end.timestamp() * 1000 > REPORT_MAX_AGE_S * 1000:
        return None
    return r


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


def no_reset_text(w: dict) -> str | None:
    """'not started' for a window with no reset time and no usage yet, 'reset
    time unknown' if it has usage; None when the reset time is known."""
    if parse_iso(w.get("resets_at")):
        return None
    used = w.get("used_pct")
    return "reset time unknown" if isinstance(used, (int, float)) and used > 0 else "not started"


def round_shares(values: list[float]) -> list[int]:
    """Largest-remainder rounding: whole numbers that add up to the rounded
    total (100 for shares of 100), so '62% + 38%' never shows as 101%."""
    floors = [math.floor(v) for v in values]
    left = js_round(sum(values)) - sum(floors)
    order = sorted(range(len(values)), key=lambda i: floors[i] - values[i])  # largest remainder first, stable
    for i in order[:max(0, left)]:
        floors[i] += 1
    return floors


def project_shares(top) -> list[tuple[str, int | None]]:
    """[(project, whole %)] of the usage logged on this computer; the shares
    add up to 100. The rest of the top-3 rows is 'other'."""
    rows = [t for t in top or [] if isinstance(t, dict)]
    names = [clean(t["project"]) if t.get("project") is not None else "other" for t in rows]
    pcts = [t.get("share_pct") for t in rows]
    ok = [i for i, v in enumerate(pcts) if isinstance(v, (int, float)) and not isinstance(v, bool)
          and math.isfinite(v)]
    rounded = dict(zip(ok, round_shares([pcts[i] for i in ok])))
    return [(name, rounded.get(i)) for i, name in enumerate(names)]


def coverage_lines(coverage, short: bool = False) -> list[str]:
    """The part of the window not in this computer's logs, each from
    SHOW_UNLOGGED_PCT %: '~41% not from this computer (web, cloud or another
    machine)', "~10% can't split (no readings at the time; this computer or
    elsewhere)". `short` drops the explanations."""
    out = []
    u, x = _pct(coverage, "unlogged_pct"), _pct(coverage, "unattributed_pct")
    if u is not None and u >= SHOW_UNLOGGED_PCT:
        out.append(f"~{js_round(u)}% not from this computer" + ("" if short else " (web, cloud or another machine)"))
    if x is not None and x >= SHOW_UNLOGGED_PCT:
        out.append(f"~{js_round(x)}% can't split"
                   + ("" if short else " (no readings at the time; this computer or elsewhere)"))
    return out


def has_breakdown(w: dict) -> bool:
    return bool(project_shares(w.get("top")) or coverage_lines(w.get("coverage")))


def breakdown_heading(w: dict) -> str:
    """'7d — by project (this computer)', or '7d — usage source' if the window
    has only coverage lines."""
    label = clean(w.get("label", ""))
    return f"{label} — {'by project (this computer)' if project_shares(w.get('top')) else 'usage source'}"


def _share_rows(shares: list[tuple[str, int | None]]) -> list[str]:
    """'alpha  62%' lines, names padded to one column."""
    width = max((len(n) for n, _ in shares), default=0)
    return [f"{n:<{width}}  {p:3d}%" if p is not None else n for n, p in shares]


def top_text(top, coverage=None) -> str:
    """One line: 'by project: ai_quota 62% · notes 25% · other 13% — ~35% not
    from this computer · ~10% unknown' (shares of the usage logged on this
    computer, then the short coverage wording)."""
    parts = [f"{n} {p}%" if p is not None else n for n, p in project_shares(top)]
    logged = "by project: " + " · ".join(parts) if parts else ""
    return " — ".join(x for x in (logged, " · ".join(coverage_lines(coverage, short=True))) if x)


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


def not_set_up(p: dict) -> bool:
    """No login for this provider on this machine (credentials file or
    Keychain item missing): shown as "not set up", never as a failure."""
    return p.get("not_set_up") is True


def setup_text(p: dict) -> str:
    """'not set up on this machine (run `claude` once to log in)'."""
    hint = clean(p.get("hint") or "")
    return "not set up on this machine" + (f" ({hint})" if hint else "")


def shown_providers(snap: dict) -> list[dict]:
    """Providers for the compact title / line / statusline: a provider that is
    not set up on this machine is left out (the menu / status view says so)."""
    return [p for p in snap["providers"] if not not_set_up(p)]


def pretty(snap: dict, color: bool | None = None) -> str:
    col = use_color() if color is None else color
    lines = []
    for p in snap["providers"]:
        name = clean(p["name"]) + (f" · {clean(p['plan'])}" if p.get("plan") else "")
        head = _c(name, p["severity"], col)
        if p.get("stale"):
            head += _c(f"  ({_status_note(p)}, showing last data)", "unknown", col)
        lines.append(head)
        if not_set_up(p):
            lines.extend([f"  {_c(setup_text(p), 'unknown', col)}", ""])
            continue
        if p["status"] != "ok":
            lines.append(f"  {_c(p['status'].upper(), 'critical', col)}: {clean(p.get('error'))}")
            if p.get("hint"):
                lines.append(f"  → {clean(p['hint'])}")
        for w in p["windows"]:
            pct = f"{w['used_pct']:5.1f}%"
            reset = no_reset_text(w) or f"resets {local_time(w['resets_at'])} (in {countdown(w['resets_at'])})"
            lines.append(f"  {clean(w['label']):<10} {_c(bar(w['used_pct']), w.get('severity', 'unknown'), col)} {pct}  {reset}")
            trend = "  ".join(clean(x) for x in (w.get("trend_text"), w.get("trend")) if x)
            remind = "" if p.get("stale") else remind_text(w.get("remind"))
            extra = "  ".join(x for x in (pace_text(w.get("pace")), remind,
                                          trend and f"24h {trend}") if x)
            if extra:
                lines.append(f"  {'':<10} {extra}")
            shares = project_shares(w.get("top"))
            if shares:
                lines.append(f"  {'':<10} by project (this computer):")
                lines.extend(f"  {'':<10}   {row}" for row in _share_rows(shares))
            elif coverage_lines(w.get("coverage")):
                lines.append(f"  {'':<10} usage source:")
            lines.extend(f"  {'':<10} {text}" for text in coverage_lines(w.get("coverage")))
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
        lines.extend(["No providers enabled (see ai-quota init-config).", ""])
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
    return " · ".join(_short(p) for p in shown_providers(snap)) or "AI –"


def advise_text(adv: dict) -> str:
    """One line for `ai-quota advise`, e.g. `prefer codex: claude session 92% low (resets 14:30), codex 46%`,
    plus `; local: <model> for <task>` when the task goes to the local model."""
    reason = clean(adv.get("reason") or "")
    prefer = adv.get("prefer")
    local = ""
    if adv.get("route") == "local":
        local = f"; local: {clean((adv.get('local') or {}).get('model') or '?')} for {clean(adv.get('task') or '?')}"
    if prefer is None:
        return f"no usable quota data: {reason}{local}"
    return f"{'switch to' if adv.get('switch') else 'prefer'} {clean(prefer)}: {reason}{local}"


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
    for p in shown_providers(snap):
        name = clean(p["name"])
        if p["status"] != "ok" and not p.get("stale"):
            out.append(_c(f"{name} {'login?' if p['status'] == 'expired' else '?'}", "unknown", True))
            continue
        ws = [f"{clean(w['label'])} {w['used_pct']:.0f}%" for w in p["windows"][:2]]
        first = p["windows"][0] if p["windows"] else None
        reset = (no_reset_text(first) or f"↻{countdown(first['resets_at'])}") if first else ""
        txt = f"{name} {' '.join(ws)}" + (f" {reset}" if reset else "")
        if p["status"] == "expired":
            txt += " login?"
        out.append(_c(txt, p["severity"], True))
    return " │ ".join(out) or _c("AI –", "unknown", True)


# ---------- macOS: SwiftBar menu bar plugin ----------

SPARK = "▁▂▃▄▅▆▇█"
# SwiftBar `color=<light>,<dark>` pairs. macOS draws menu items without an
# action as disabled (grey), so every info line gets an explicit colour.
SB_MAIN = "#1d1d1f,#f5f5f7"    # provider headers, window lines
SB_SUB = "#48484a,#d1d1d6"     # pace, 24h, remind, breakdown, "Updated"
SWIFTBAR_COLORS = {"normal": "#1f883d,#4ec267", "warning": "#b25000,#ffb340", "critical": "#d70015,#ff6961"}
TITLE_SEVERITIES = ("warning", "critical")  # the menu-bar text is coloured only for these
_SB_COLOR = re.compile(r"#[0-9A-Fa-f]{6}(,#[0-9A-Fa-f]{6})?")
# The empty part of a SwiftBar bar: `░` is too faint in the menu.
SB_BAR_EMPTY = "▁"
# Usage pages and their menu labels are fixed per provider id (like the GNOME
# extension); URLs and names from the snapshot are never used for them.
USAGE_PAGES = {
    "claude": ("Claude", "https://claude.ai/settings/usage"),
    "codex": ("Codex", "https://chatgpt.com/codex/settings/usage"),
}
_LEADING_DASHES = re.compile(r"^(\s*)(-+)")
# Characters a fixed action argument (path, URL, option) may contain; anything
# else and the action is left out rather than escaped.
_SB_VALUE = re.compile(r"[A-Za-z0-9/._+@%,:~ -]+")


def _sb(text) -> str:
    """Untrusted text for one SwiftBar line: no control characters (so no
    newline can start a new line), no "|" (which starts the `| param=` part)
    and no leading "-", even after indentation (which would make it a
    separator or submenu line)."""
    s = clean(text).replace("|", "│")
    return _LEADING_DASHES.sub(lambda m: m.group(1) + "‐" * len(m.group(2)), s)


def _sb_value(v: str) -> str | None:
    """A fixed parameter value (a path or URL we chose), quoted if it holds a
    space. None if it has any character outside the allowlist, in which case
    the action is left out."""
    if not isinstance(v, str) or not _SB_VALUE.fullmatch(v):
        return None
    return f'"{v}"' if " " in v else v


def _sb_line(text, depth: int = 0, **params) -> str:
    """One SwiftBar line: `--`*depth for submenus, the escaped text, then our
    own params. `:name:` emoji / SF Symbol shortcodes in the text stay literal.
    A `color` must be `#rrggbb` or a `#light,#dark` pair, else it is left out."""
    params = {**params, "emojize": False, "symbolize": False}
    parts = []
    for k, v in params.items():
        if v is None or (k == "color" and not (isinstance(v, str) and _SB_COLOR.fullmatch(v))):
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        parts.append(f"{k}={v}")
    return "--" * depth + _sb(text) + (" | " + " ".join(parts) if parts else "")


def _sb_action(argv: list[str]) -> dict | None:
    """SwiftBar params running a fixed argv (never a shell, never user text)."""
    vals = [_sb_value(a) for a in argv]
    if any(v is None for v in vals):
        return None
    params = {"bash": vals[0], "terminal": False}
    params.update({f"param{i}": v for i, v in enumerate(vals[1:], start=1)})
    return params


def sb_bar(pct: float, width: int = 12) -> str:
    """bar() with a more visible empty part, for the SwiftBar menu only."""
    return bar(pct, width).replace("░", SB_BAR_EMPTY)


def _usable(p: dict) -> bool:
    return p.get("status") == "ok" or bool(p.get("stale"))


def _warn_of(p: dict) -> bool:
    return any((w.get("pace") or {}).get("status") in ("will_run_out", "exhausted") for w in p["windows"])


def _spark(pct) -> str:
    if not isinstance(pct, (int, float)):
        return "·"
    return SPARK[max(0, min(len(SPARK) - 1, int(pct / 100 * len(SPARK))))]


def swiftbar_title(snap: dict) -> str:
    """Menu-bar text, following gnome.panel_style like the GNOME top bar."""
    style = (snap.get("settings") or {}).get("panel_style")
    provs = shown_providers(snap)
    if style == "compact":
        warn = any(_usable(p) and _warn_of(p) for p in provs)
        unknown = " ?" if any(not _usable(p) for p in provs) else ""
        login = " login?" if any(p.get("status") == "expired" for p in provs) else ""
        worst = snap.get("worst_pct")
        if not isinstance(worst, (int, float)):
            return f"AI ?{login}"
        return f"AI {js_round(worst)}%{'⚠' if warn else ''}{unknown}{login}"
    parts = []
    for p in provs:
        name = clean(p["name"])
        if not _usable(p):
            parts.append(f"{name} ?")
        elif style == "bars":
            pcts = {w.get("id"): w.get("used_pct") for w in p["windows"]}
            if "session" in pcts or "weekly" in pcts:
                parts.append(f"{name[:2]} {_spark(pcts.get('session'))}{_spark(pcts.get('weekly'))}")
        else:
            top = max((w["used_pct"] for w in p["windows"]), default=0)
            login = " login?" if p.get("status") == "expired" else ""
            parts.append(f"{name} {js_round(max(0, top))}%{'⚠' if _warn_of(p) else ''}{login}")
    return " · ".join(parts) or "AI –"


def summary(snap: dict) -> str:
    """The "Copy summary" text (same as the GNOME menu's)."""
    lines = []
    now_ms = utcnow().timestamp() * 1000
    for p in shown_providers(snap):
        report = last_report(p, now_ms) if (snap.get("settings") or {}).get("weekly_report") is not False else None
        ws = ", ".join(f"{clean(w['label'])} {js_round(w['used_pct'])}%"
                       f" ({no_reset_text(w) or 'resets ' + local_time(w.get('resets_at'))})"
                       for w in p["windows"])
        last = f"; last week {js_round(report['final_pct'])}%" if report else ""
        lines.append(f"{clean(p['name'])}: {ws}{last}")
    return "\n".join(lines)


def swiftbar_failed(reason: str) -> str:
    """A minimal valid plugin output for when the real one can't be built."""
    return "\n".join([_sb_line("AI ⚠"), "---", _sb_line(f"ai-quota: {reason}", color=SB_MAIN),
                      _sb_line("Run `ai-quota doctor` in a terminal", color=SB_SUB)])


def _sb_breakdown(p: dict, mono: dict) -> list[str]:
    """The provider's 'Usage breakdown' submenu (nothing if no window has one):
    per window a heading, the project shares, then the coverage lines."""
    out = []
    for w in p["windows"]:
        if not has_breakdown(w):
            continue
        out.append(_sb_line(breakdown_heading(w), depth=1, color=SB_MAIN))
        out.extend(_sb_line(f"   {row}", depth=1, color=SB_SUB, **mono)
                   for row in _share_rows(project_shares(w.get("top"))))
        out.extend(_sb_line(f"   {text}", depth=1, size=12, color=SB_SUB) for text in coverage_lines(w.get("coverage")))
    return [_sb_line("Usage breakdown", size=12, color=SB_SUB)] + out if out else []


def swiftbar(snap: dict, cli_argv: list[str], config_file: str) -> str:
    """SwiftBar plugin output: the title line, then the dropdown menu.
    `cli_argv` runs this CLI (interpreter + launcher); actions only ever run
    it, or /usr/bin/open with a fixed URL or the config file."""
    sev = snap.get("severity")
    title_color = SWIFTBAR_COLORS[sev] if sev in TITLE_SEVERITIES else None
    out = [_sb_line(swiftbar_title(snap), color=title_color), "---"]
    mono = {"font": "Menlo", "size": 12}
    sub = {"size": 12, "color": SB_SUB}
    now_ms = utcnow().timestamp() * 1000
    for p in snap["providers"]:
        if not_set_up(p):
            out.extend([_sb_line(f"{clean(p['name'])}: {setup_text(p)}", **sub), "---"])
            continue
        head = clean(p["name"]) + (f" · {clean(p['plan'])}" if p.get("plan") else "")
        psev = p.get("severity")
        out.append(_sb_line(head, color=SWIFTBAR_COLORS[psev] if psev in TITLE_SEVERITIES else SB_MAIN))
        if p.get("stale"):
            out.append(_sb_line(f"({'login expired' if p.get('status') == 'expired' else 'offline'} — last known)",
                                **sub))
        if p.get("status") != "ok":
            out.append(_sb_line(p.get("error") or p.get("status"), color=SWIFTBAR_COLORS["critical"]))
            if p.get("hint"):
                out.append(_sb_line(p["hint"], **sub))
        for w in p["windows"]:
            pct = w["used_pct"]
            reset = no_reset_text(w) or f"resets {local_time(w.get('resets_at'))} · in {countdown(w.get('resets_at'))}"
            # The whole line takes the severity colour (green when normal): a
            # menu line has one colour, and ANSI colours can't follow light / dark.
            out.append(_sb_line(f"{clean(w['label']):<8} {sb_bar(pct, 12)} {js_round(pct):3d}%  {reset}",
                                color=SWIFTBAR_COLORS.get(w.get("severity"), SB_MAIN), **mono))
            extra = [pace_text(w.get("pace"))]
            if not p.get("stale"):
                extra.append(remind_text(w.get("remind")))
            if w.get("trend_text"):
                extra.append(f"24h {w['trend_text']}")
            for text in (x for x in extra if x):
                out.append(_sb_line(f"   {text}", **sub))
        out.extend(_sb_breakdown(p, mono))
        report = last_report(p, now_ms) if (snap.get("settings") or {}).get("weekly_report") is not False else None
        if report:
            peak = report.get("peak_day")
            busiest = f" · busiest {clean(peak['day'])}" if isinstance(peak, dict) and isinstance(peak.get("day"), str) else ""
            out.append(_sb_line(f"Last week {js_round(report['final_pct'])}%{busiest}", **sub))
        ex = p.get("extras") or {}
        if "extra_usage" in ex:
            e = ex["extra_usage"]
            lim = f" / {e['limit']:.2f}" if e.get("limit") is not None else ""
            out.append(_sb_line(f"Extra usage: {e['used']:.2f}{lim} {clean(e['currency'])}", **sub))
        if "credits" in ex:
            c = ex["credits"]
            out.append(_sb_line(f"Credits: {'unlimited' if c['unlimited'] else clean(c['balance'])}", **sub))
        if ex.get("reset_credits"):
            out.append(_sb_line(f"Rate-limit reset credits: {clean(ex['reset_credits'])}", **sub))
        out.append("---")
    if not snap["providers"]:
        out.extend([_sb_line("No providers enabled (see ai-quota init-config).", color=SB_MAIN), "---"])
    gen = parse_iso(snap.get("generated_at"))
    if gen:
        age = max(0, round((utcnow() - gen).total_seconds() / 60))
        out.append(_sb_line(f"Updated {f'{age} min ago' if age else 'just now'}", **sub))
    actions = [
        ("Refresh now", cli_argv + ["--force", "json"], {"refresh": True}),
        ("Copy summary", cli_argv + ["swiftbar", "--copy"], {}),
    ]
    for text, argv, extra in actions:
        params = _sb_action(argv)
        if params:
            out.append(_sb_line(text, **params, **extra))
    pages = [USAGE_PAGES[p["id"]] for p in snap["providers"] if p.get("id") in USAGE_PAGES and not not_set_up(p)]
    if pages:
        out.append(_sb_line("Open usage page"))
        for label, url in pages:
            params = _sb_action(["/usr/bin/open", url])
            if params:
                out.append(_sb_line(label, depth=1, **params))
    params = _sb_action(["/usr/bin/open", "-t", config_file])
    if params:
        out.append(_sb_line("Open settings file", **params))
    return "\n".join(out)
