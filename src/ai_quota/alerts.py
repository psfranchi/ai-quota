"""Desktop alerts for platforms without the GNOME extension (macOS).

`check()` is a port of extension.js `_handleAlerts`: the same thresholds, pace
alert, use-it-or-lose-it reminder, "limit reset" note and weekly report, with
the same per-window-instance state keys and pruning. The state lives in
~/.cache/ai-quota/notified-cli.json (0600), separate from the extension's.

Delivery uses `/usr/bin/osascript` with an `on run argv` script: title and
body are passed as arguments and never become part of the AppleScript source.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import subprocess
import sys
import time

from . import paths
from .model import parse_iso
from .render import clean, countdown, js_round, last_report, local_time, no_reset_text

STATE_MAX_AGE_MS = 8 * 86400e3  # forget state of windows not seen for this long
OSASCRIPT = "/usr/bin/osascript"
# The first argument is a fixed word, so a title starting with "-" can never be
# read as an osascript option; the script uses items 2 and 3.
APPLESCRIPT = ("on run argv", "display notification (item 3 of argv) with title (item 2 of argv)", "end run")
MAX_TEXT = 240


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _list(v) -> list:
    return v if isinstance(v, list) else []


def _ms(iso_text) -> float:
    t = parse_iso(iso_text) if isinstance(iso_text, str) else None
    return t.timestamp() * 1000 if t else math.nan


def _windows(p: dict) -> list[dict]:
    return [w for w in _list(p.get("windows")) if isinstance(w, dict) and _num(w.get("used_pct"))]


def check(prev: dict | None, snap: dict, state: dict, now_ms: float, send=None) -> list[tuple[str, str]]:
    """Alerts (title, body) due for `snap`, given the previous snapshot.
    Updates `state` in place (same keys and pruning as the extension).

    `send(title, body) -> bool` delivers each alert as it is decided; one that
    returns False is not recorded as sent, so it is tried again next time.
    Without `send` every alert counts as sent."""
    s = _dict(snap.get("settings"))
    pcts = s.get("notify_pcts")
    thresholds = sorted(v for v in (pcts if isinstance(pcts, list) else [75, 90, 100]) if _num(v))
    crit = s.get("crit_pct") if _num(s.get("crit_pct")) else 90
    prev_win = {}
    for p in _list(_dict(prev).get("providers")):
        for w in _windows(_dict(p)):
            prev_win[f"{p.get('id')}:{w.get('id')}"] = w

    out: list[tuple[str, str]] = []

    def emit(title: str, body: str) -> bool:
        out.append((title, body))
        return True if send is None else bool(send(title, body))

    seen = set()
    for p in _list(snap.get("providers")):
        if not isinstance(p, dict) or p.get("not_set_up") is True:
            continue  # nothing to alert about for a provider that is not set up on this machine
        name = clean(p.get("name", ""))
        r = last_report(p, now_ms)
        if r:
            key = f"report:{r['id']}"
            seen.add(key)
            sent = True
            if s.get("weekly_report") is not False and not isinstance(state.get(key), dict):
                peak = r.get("peak_day")
                peak = f", busiest {clean(peak['day'])}" if isinstance(peak, dict) and isinstance(peak.get("day"), str) else ""
                vs = r.get("vs_prev")
                vs = f" ({'+' if vs >= 0 else ''}{js_round(vs)} vs the week before)" if _num(vs) else ""
                sent = emit(f"{name} last week: {js_round(r['final_pct'])}% used{peak}",
                            f"{'Hit the limit' if r.get('hit_limit') is True else 'Did not hit the limit'}{vs}. "
                            "Details: ai-quota report")
            # Recorded even when switched off, so enabling it later doesn't announce an old report.
            if sent:
                state[key] = {"seen": now_ms, "report": True}
        if p.get("stale"):
            continue
        for w in _windows(p):
            resets_at = w.get("resets_at") if isinstance(w.get("resets_at"), str) else None
            label = clean(w.get("label", ""))
            used = w["used_pct"]
            key = f"{p.get('id')}:{w.get('id')}:{resets_at}"
            seen.add(key)
            st = state.get(key) if isinstance(state.get(key), dict) else {"level": 0, "pace": False}
            if not _num(st.get("level")):
                st["level"] = 0
            st["resets_at"] = resets_at
            st["seen"] = now_ms
            crossed = max((t for t in thresholds if used >= t), default=0)
            pace = _dict(w.get("pace"))
            if crossed > st["level"]:
                no_reset = no_reset_text(w)
                if emit(f"{name} {label}: {js_round(used)}% used",
                        f"{no_reset.capitalize()}." if no_reset
                        else f"Resets {local_time(resets_at)} (in {countdown(resets_at)})."):
                    st["level"] = crossed
            elif s.get("pace_alerts") is not False and not st.get("pace") and pace.get("status") == "will_run_out":
                if emit(f"{name} {label}: on pace to run out",
                        f"At the current rate you hit 100% around {local_time(pace.get('eta_full'))}, "
                        f"before the reset at {local_time(resets_at)}."):
                    st["pace"] = True
            remind = w.get("remind")
            if (s.get("remind_unused") is not False and w.get("id") == "weekly" and not st.get("remind")
                    and isinstance(remind, dict) and _num(remind.get("unused_pct"))):
                if emit(f"{name} {label}: {js_round(remind['unused_pct'])}% unused, "
                        f"resets in {countdown(resets_at)} ({local_time(resets_at)})",
                        "Unused quota does not carry over to the next window."):
                    st["remind"] = True
            state[key] = st

            # A window that was critical just reset: good news worth telling.
            old = prev_win.get(f"{p.get('id')}:{w.get('id')}")
            if old and old.get("resets_at") != resets_at and old["used_pct"] >= crit and used < crit:
                emit(f"{name} {label} limit reset", f"Now at {js_round(used)}%.")

    # Forget a window instance only once it has really ended; a provider that
    # is temporarily missing keeps its state, so alerts don't repeat after an outage.
    for k, st in list(state.items()):
        last_seen = st.get("seen") if isinstance(st, dict) and _num(st.get("seen")) else 0
        if k.startswith("report:"):
            if k not in seen and now_ms - last_seen > STATE_MAX_AGE_MS:
                del state[k]
            continue
        if k in seen:
            continue
        legacy = ":".join(k.split(":")[2:])
        reset = _ms(st.get("resets_at") or legacy if isinstance(st, dict) else legacy)
        if not isinstance(st, dict) or reset < now_ms or (math.isnan(reset) and now_ms - last_seen > STATE_MAX_AGE_MS):
            del state[k]
    return out


def prev_windows(snap: dict) -> dict:
    """The part of a snapshot `check` needs next time as `prev` (no names or extras)."""
    return {"providers": [{"id": p.get("id"),
                           "windows": [{"id": w.get("id"), "resets_at": w.get("resets_at"),
                                        "used_pct": w["used_pct"]} for w in _windows(p)]}
                          for p in _list(snap.get("providers")) if isinstance(p, dict)]}


def _state_file():
    return paths.cache_dir() / "notified-cli.json"


def _load_state() -> tuple[dict, dict | None]:
    try:
        data = json.loads(_state_file().read_text())
    except (OSError, ValueError):
        return {}, None
    if not isinstance(data, dict):
        return {}, None
    notified = data.get("notified")
    prev = data.get("prev")
    return (notified if isinstance(notified, dict) else {}), (prev if isinstance(prev, dict) else None)


def deliver(title: str, body: str) -> bool:
    """Show one notification via osascript (macOS only). Text goes in as argv."""
    if sys.platform != "darwin":
        return False
    argv = [OSASCRIPT]
    for line in APPLESCRIPT:
        argv += ["-e", line]
    argv += ["ai-quota", clean(title)[:MAX_TEXT], clean(body)[:MAX_TEXT]]
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C"}, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def run(snap: dict) -> int:
    """Check `snap` against the saved state and deliver its alerts. Returns how
    many were sent. A concurrent run (e.g. SwiftBar and a terminal) skips."""
    paths.ensure_private_dir(paths.cache_dir())
    fd = os.open(paths.cache_dir() / "notify.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        state, prev = _load_state()
        sent = 0

        def send(title: str, body: str) -> bool:
            nonlocal sent
            ok = deliver(title, body)
            sent += ok
            return ok

        check(prev, snap, state, time.time() * 1000, send=send)
        paths.write_private(_state_file(), json.dumps({"notified": state, "prev": prev_windows(snap)}))
        return sent
    finally:
        os.close(fd)
