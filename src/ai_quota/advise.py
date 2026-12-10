"""`ai-quota advise`: which engine has room for delegated work.

Pure functions over a snapshot (core.collect output); no I/O. The output
holds only provider ids, verdicts, percentages, window ids, reset times and
pace statuses: no emails, account ids or tokens.
"""

from __future__ import annotations

from datetime import datetime

from .model import parse_iso, utcnow
from .render import clean, local_time

VERSION = 1
MAX_AGE_S = 15 * 60  # an older snapshot is not trusted for routing
# Best first. A higher rank is a better place to send work.
RANK = {"ok": 3, "low": 2, "out": 1, "unknown": 0}
# Only the main windows rate an engine (as in core.breakdown_family): per-model
# (Claude weekly_opus / weekly_sonnet) and Codex review_* windows limit only
# part of the work, so they never drive the verdict, the headroom or the limit.
MAIN_WINDOWS = ("session", "weekly")


def snapshot_age(snap: dict, now: datetime) -> int | None:
    gen = parse_iso(snap.get("generated_at"))
    return None if gen is None else int((now - gen).total_seconds())


def _window_verdict(w: dict, crit_pct: float) -> str:
    used = w["used_pct"]
    status = (w.get("pace") or {}).get("status") if isinstance(w.get("pace"), dict) else None
    if used >= 100 or status == "exhausted":
        return "out"
    if used >= crit_pct or status == "will_run_out":
        return "low"
    return "ok"


def _unknown() -> dict:
    return {"verdict": "unknown", "headroom_pct": None, "limit": None, "resets_at": None, "pace": None}


def _provider_verdict(p: dict, crit_pct: float) -> dict:
    if p.get("status") != "ok" or p.get("stale"):
        return _unknown()
    windows = [w for w in p.get("windows") or [] if isinstance(w, dict) and w.get("id") in MAIN_WINDOWS
               and isinstance(w.get("used_pct"), (int, float)) and not isinstance(w.get("used_pct"), bool)]
    if not windows:
        return _unknown()
    # The binding window: the worst verdict, then the most used.
    rated = [(_window_verdict(w, crit_pct), w) for w in windows]
    verdict, limit = min(rated, key=lambda vw: (RANK[vw[0]], -vw[1]["used_pct"]))
    pace = limit.get("pace") if isinstance(limit.get("pace"), dict) else {}
    resets = limit.get("resets_at")
    status = pace.get("status")
    return {
        "verdict": verdict,
        "headroom_pct": max(0, round(100 - max(w["used_pct"] for w in windows))),
        "limit": clean(limit.get("id", ""))[:32] or None,
        "resets_at": resets if parse_iso(resets) else None,
        "pace": clean(status)[:16] if isinstance(status, str) else None,
        "_used": limit["used_pct"],
    }


def verdicts(snap: dict, cfg: dict, now: datetime | None = None) -> dict[str, dict]:
    """Per provider id: verdict (ok | low | out | unknown), headroom_pct, limit,
    resets_at, pace. Everything is unknown when the snapshot is over 15 min old
    or dated in the future (a clock we can't trust)."""
    now = now or utcnow()
    age = snapshot_age(snap, now)
    fresh = age is not None and 0 <= age <= MAX_AGE_S
    crit = cfg["general"]["crit_pct"]
    out = {}
    for p in snap.get("providers") or []:
        if isinstance(p, dict) and isinstance(p.get("id"), str):
            out[clean(p["id"])[:32]] = _provider_verdict(p, crit) if fresh else _unknown()
    return out


def choose(provs: dict[str, dict], current: str | None) -> tuple[str | None, bool]:
    """(prefer, switch). Stay on `current` unless it is low/out and another
    provider is ok; never switch to or away from unknown. Without `current`,
    the best verdict, then the most headroom. None when nothing is usable
    (every provider unknown, or the best one is out)."""
    usable = {pid: v for pid, v in provs.items() if v["verdict"] != "unknown"}
    if not usable:
        return None, False
    if current is None:
        best = max(usable, key=lambda pid: (RANK[usable[pid]["verdict"]], usable[pid]["headroom_pct"]))
        return (None, False) if usable[best]["verdict"] == "out" else (best, False)
    mine = provs.get(current, _unknown())["verdict"]
    if mine in ("low", "out"):
        others = [pid for pid, v in usable.items() if pid != current and v["verdict"] == "ok"]
        if others:
            return max(others, key=lambda pid: usable[pid]["headroom_pct"]), True
    return current, False


def _part(pid: str, v: dict) -> str:
    if v["verdict"] == "unknown":
        return f"{pid} unknown"
    used = f"{v['_used']:.0f}%"
    if v["verdict"] == "ok":
        return f"{pid} {used}"
    resets = f" (resets {local_time(v['resets_at'])})" if v["resets_at"] else ""
    return f"{pid} {v['limit'] or '?'} {used} {v['verdict']}{resets}"


def advise(snap: dict, cfg: dict, current: str | None = None, now: datetime | None = None) -> dict:
    """The `advise --json` object (version 1)."""
    now = now or utcnow()
    provs = verdicts(snap, cfg, now)
    prefer, switch = choose(provs, current)
    reason = ", ".join(_part(pid, v) for pid, v in provs.items()) or "no providers"
    age = snapshot_age(snap, now)
    gen = snap.get("generated_at")
    return {
        "version": VERSION,
        "generated_at": gen if parse_iso(gen) else None,
        "age_s": age,
        "providers": {pid: {k: x for k, x in v.items() if not k.startswith("_")} for pid, v in provs.items()},
        "current": current,
        "prefer": prefer,
        "switch": switch,
        "reason": reason,
    }
