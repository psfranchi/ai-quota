"""Fetch all providers, apply caching, history and pace analysis."""

from __future__ import annotations

import fcntl
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import fields
from datetime import timedelta

from . import creds, history, pace, paths, report, usage_logs
from .model import ProviderResult, Window, iso, parse_iso, utcnow
from .providers import PROVIDERS

SCHEMA_VERSION = 1
STALE_KEEP = timedelta(hours=24)
LOCK_WAIT_SECONDS = 30      # how long to wait for another process's fetch
FETCH_DEADLINE_SECONDS = 40  # overall budget for all providers (per-request timeout is 15 s)
# The GNOME extension kills the CLI after 45 s, so FETCH_DEADLINE_SECONDS stays
# below that. The Keychain (macOS only, where SwiftBar runs the CLI without
# that limit) adds time for a person to answer the access prompt.


def _cache_file():
    return paths.cache_dir() / "last.json"


def _load_cache() -> dict | None:
    """The last snapshot, or None if missing, from another schema or malformed."""
    try:
        data = json.loads(_cache_file().read_text())
        if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
            return None
        provs = data.get("providers")
        if not isinstance(provs, list) or not all(isinstance(p, dict) and isinstance(p.get("id"), str) for p in provs):
            return None
        if not isinstance(data.get("generated_at"), str):
            return None
        return data
    except Exception:
        return None


def _from_dict(d: dict) -> ProviderResult:
    wf = {f.name for f in fields(Window)}
    pf = {f.name for f in fields(ProviderResult)}
    p = {k: v for k, v in d.items() if k in pf}
    p["windows"] = [Window(**{k: v for k, v in w.items() if k in wf}) for w in d.get("windows", [])]
    return ProviderResult(**p)


def severity(pct: float | None, cfg: dict) -> str:
    if pct is None:
        return "unknown"
    g = cfg["general"]
    if pct >= g["crit_pct"]:
        return "critical"
    if pct >= g["warn_pct"]:
        return "warning"
    return "normal"


def _fetch_one(pid: str, cfg: dict) -> ProviderResult:
    mod = PROVIDERS[pid]
    try:
        return mod.fetch(cfg.get(pid, {}))
    except Exception as e:  # a provider bug must never take down the others
        return ProviderResult(id=pid, name=mod.NAME, status="error", error=f"internal error: {type(e).__name__}")


def fetch_deadline(enabled: list[str], cfg: dict) -> int:
    """Seconds all providers get together: FETCH_DEADLINE_SECONDS, plus the
    Keychain prompt time when an enabled provider reads the macOS Keychain."""
    for pid in enabled:
        source_of = getattr(PROVIDERS[pid], "credentials_source", None)
        if callable(source_of) and creds.keychain_service(source_of(cfg.get(pid, {}))) is not None:
            return FETCH_DEADLINE_SECONDS + creds.KEYCHAIN_TIMEOUT_SECONDS
    return FETCH_DEADLINE_SECONDS


def _fetch_all(enabled: list[str], cfg: dict) -> list[ProviderResult]:
    """Fetch providers in parallel under one overall deadline. A provider that
    is still running when the deadline passes is reported as timed out (its
    thread may linger until its own request timeout; fine for a CLI)."""
    ex = ThreadPoolExecutor(max_workers=len(enabled) or 1)
    budget = fetch_deadline(enabled, cfg)
    try:
        futures = {pid: ex.submit(_fetch_one, pid, cfg) for pid in enabled}
        deadline = time.monotonic() + budget
        results = []
        for pid, fut in futures.items():
            try:
                results.append(fut.result(timeout=max(0.0, deadline - time.monotonic())))
            except FutureTimeout:
                results.append(ProviderResult(id=pid, name=PROVIDERS[pid].NAME, status="error",
                                              error=f"timed out after {budget} s"))
        return results
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _restore_stale(res: ProviderResult, prev: dict | None, now) -> ProviderResult | None:
    """Last good data for a provider whose fetch failed or whose login expired
    (not for one that is not set up: there is no login on this machine any more)."""
    if res.status not in ("error", "expired") or res.not_set_up or not prev or not prev.get("windows"):
        return None
    if prev.get("status") != "ok" and not prev.get("stale"):
        return None
    fetched = parse_iso(prev.get("fetched_at"))
    if not fetched or now - fetched >= STALE_KEEP:
        return None
    try:
        old = _from_dict(prev)
    except (TypeError, ValueError, AttributeError):
        return None
    old.error = res.error
    if res.status == "expired":
        old.status, old.hint = "expired", res.hint
    else:
        old.status, old.hint = "ok", None
    return old


def _unavailable(enabled: list[str], cfg: dict, now, error: str) -> dict:
    out = [dict(ProviderResult(id=pid, name=PROVIDERS[pid].NAME, status="error", error=error).to_dict(),
                stale=False, severity="unknown") for pid in enabled]
    return _snapshot(out, cfg, now)


def _settings(cfg: dict) -> dict:
    return {**{k: cfg["general"][k] for k in
               ("refresh_seconds", "warn_pct", "crit_pct", "notify_pcts", "pace_alerts", "remind_unused",
                "weekly_report")},
            "panel_style": cfg.get("gnome", {}).get("panel_style", "percent")}


def _finite(v):
    """Non-finite numbers (NaN, Infinity) become None, so the snapshot is
    always strict JSON (the extension's JSON.parse rejects NaN)."""
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_finite(x) for x in v]
    return v


def dumps(snap: dict, **kw) -> str:
    return json.dumps(_finite(snap), allow_nan=False, **kw)


def _from_cache(cached: dict, cfg: dict) -> dict:
    """A cached snapshot served without fetching, with the settings and the
    severities (warn_pct / crit_pct) of the current config, so a config change
    shows without a network fetch."""
    cached = _finite(cached)
    cached["from_cache"] = True
    cached["settings"] = _settings(cfg)
    for p in cached["providers"]:
        ws = [w for w in p.get("windows") or [] if isinstance(w, dict) and isinstance(w.get("used_pct"), (int, float))]
        for w in ws:
            w["severity"] = severity(w["used_pct"], cfg)
        if p.get("status") == "ok" or p.get("stale"):
            p["severity"] = severity(max((w["used_pct"] for w in ws), default=None), cfg)
    worst = cached.get("worst_pct")
    cached["severity"] = severity(worst if isinstance(worst, (int, float)) else None, cfg)
    return cached


def _snapshot(out: list[dict], cfg: dict, now) -> dict:
    # Only providers we actually have numbers for count towards the worst value;
    # an errored provider must not read as "0% used, all fine".
    usable = [w["used_pct"] for p in out if (p["status"] == "ok" or p.get("stale")) for w in p["windows"]]
    worst = max(usable) if usable else None
    return {
        "version": SCHEMA_VERSION,
        "generated_at": iso(now),
        "from_cache": False,
        "providers": out,
        "worst_pct": worst,
        "severity": severity(worst, cfg),
        "settings": _settings(cfg),
    }


def _usage_index(cfg: dict) -> dict | None:
    """Update the local log index for the breakdown; None if disabled or broken."""
    bcfg = cfg.get("breakdown", {})
    if not bcfg.get("enabled", True):
        return None
    try:
        return usage_logs.update(bcfg)
    except Exception:  # the breakdown is a nice-to-have; never break the fetch
        return None


def _await_index(fut, started: float) -> dict | None:
    """The index update ran alongside the API calls; never wait past the fetch deadline."""
    try:
        return fut.result(timeout=max(0.0, FETCH_DEADLINE_SECONDS - (time.monotonic() - started)))
    except FutureTimeout:
        return None


def breakdown_family(pid: str, wid: str) -> tuple[bool, str | None]:
    """Which usage a window's breakdown covers: (applies, model family or None
    for all). The main windows get all usage; Claude per-model windows
    ("weekly_opus") only that family; others (e.g. Codex review_*) none."""
    if wid in ("session", "weekly"):
        return True, None
    fam = wid.removeprefix("weekly_")
    if pid == "claude" and wid.startswith("weekly_") and fam in usage_logs.CLAUDE_FACTOR and fam != "other":
        return True, fam
    return False, None


def logged_used(used_pct: float, coverage) -> float:
    """The part of a window's used % that the per-project estimates share:
    the logged part when a coverage split is known, else all of it."""
    logged = coverage.get("logged_pct") if isinstance(coverage, dict) else None
    ok = isinstance(logged, (int, float)) and not isinstance(logged, bool) and math.isfinite(logged)
    return min(used_pct, max(0.0, logged)) if ok else used_pct


def _window_top(index: dict | None, pid: str, w: Window, coverage: dict | None = None) -> list[dict] | None:
    applies, family = breakdown_family(pid, w.id)
    if index is None or pid not in usage_logs.SOURCES or not applies:
        return None
    try:
        bounds = usage_logs.window_bounds(w.resets_at, w.window_seconds)
        return usage_logs.breakdown(index, pid, *bounds, used_pct=logged_used(w.used_pct, coverage),
                                    family=family) if bounds else None
    except Exception:
        return None


def _window_coverage(index: dict | None, rows: list[dict], pid: str, w: Window) -> dict | None:
    """Logged vs unlogged share of a window (only where a breakdown applies)."""
    applies, family = breakdown_family(pid, w.id)
    if index is None or pid not in usage_logs.SOURCES or not applies:
        return None
    try:
        return usage_logs.window_coverage(rows, index, pid, w.id, w.resets_at, w.window_seconds, w.used_pct,
                                          family=family)
    except Exception:
        return None


def _reports(results: list[ProviderResult], rows: list[dict], index: dict | None, now) -> dict[str, dict]:
    """Build any missing weekly report (a weekly window reset, or a backfill)
    and return the newest report per provider. Never fails the fetch. An
    unreadable or oversized reports file is never appended to; a partial index
    (parse budget ran out) postpones building to the next fetch."""
    try:
        reports = report.read()
    except Exception:
        reports = None
    if reports is None:
        return {}
    for res in results:
        weekly = next((w for w in res.windows if w.id == report.WINDOW_ID), None)
        if res.status != "ok" or weekly is None or (index or {}).get("partial"):
            continue
        try:
            reports = report.update(rows, index, res.id, weekly.window_seconds, reports, now=now)
        except Exception:  # a report is a nice-to-have: skip it
            continue
    return {pid: r for pid in {res.id for res in results} if (r := report.latest(reports, pid))}


def cached_snapshot(cfg: dict) -> dict | None:
    """The last snapshot as `collect` would serve it from the cache, or None.
    No lock, no fetch, no network: for callers that must never wait (hooks)."""
    cached = _load_cache()
    return _from_cache(cached, cfg) if cached else None


def _acquire(fd: int, wait: bool) -> bool:
    """flock with a deadline. Returns False if the lock could not be taken."""
    deadline = time.monotonic() + (LOCK_WAIT_SECONDS if wait else 0)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)


def collect(cfg: dict, force: bool = False) -> dict:
    enabled = [pid for pid in PROVIDERS if cfg.get(pid, {}).get("enabled", True)]
    paths.ensure_private_dir(paths.cache_dir())
    lock_path = paths.cache_dir() / "fetch.lock"
    # Serialise fetches so the extension, statusline and terminal don't all hit
    # the APIs at once; latecomers get the fresh cache.
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if not _acquire(fd, wait=False):
            cached = _load_cache()
            if not force and cached and [p["id"] for p in cached["providers"]] == enabled:
                return _from_cache(cached, cfg)
            if not _acquire(fd, wait=True):
                cached = _load_cache()
                if cached:
                    return _from_cache(cached, cfg)
                return _unavailable(enabled, cfg, utcnow(), "another ai-quota fetch is still running")
        return _collect_locked(cfg, force, enabled)
    finally:
        os.close(fd)  # also releases the flock


def _collect_locked(cfg: dict, force: bool, enabled: list[str]) -> dict:
    now = utcnow()
    cached = _load_cache()
    age = None
    if cached:
        gen = parse_iso(cached["generated_at"])
        age = (now - gen).total_seconds() if gen else None
    cached_ids = [p["id"] for p in (cached or {}).get("providers", [])]
    if (not force and age is not None and 0 <= age < cfg["general"]["min_fetch_seconds"]
            and cached_ids == enabled):
        return _from_cache(cached, cfg)

    started = time.monotonic()
    idx_pool = ThreadPoolExecutor(max_workers=1)
    try:
        # The log index updates in parallel with the API calls, so its time
        # never adds to the fetch deadline.
        idx_future = idx_pool.submit(_usage_index, cfg)
        results = _fetch_all(enabled, cfg)
        index = _await_index(idx_future, started)
    finally:
        idx_pool.shutdown(wait=False)
    g = cfg["general"]
    rows = history.record(results, g["history_days"])
    remind = (g["remind_hours"], g["remind_max_used_pct"]) if g["remind_unused"] else None

    # Offline resilience: keep showing recent good data if a fetch fails or the
    # login expired (the expired note is kept so the login prompt still shows).
    prev = {p["id"]: p for p in (cached or {}).get("providers", [])}
    last_reports = _reports(results, rows, index, now)
    out = []
    for res in results:
        old = _restore_stale(res, prev.get(res.id), now)
        stale = old is not None
        if stale:
            res = old
        for w in res.windows:
            reset = parse_iso(w.resets_at)
            if stale:
                # No "% unused" reminder from out-of-date numbers.
                w.remind = None
            if stale and reset and reset <= now:
                # This window has reset since we last saw it: the old number is
                # meaningless now, so don't keep the bar red.
                w.used_pct, w.pace = 0.0, None
                continue
            rate = history.recent_rate(rows, res.id, w.id, w.resets_at, w.used_pct)
            pace.annotate(w, now, rate, g["pace_warn_pct"], remind=None if stale else remind)
        d = res.to_dict()
        d["stale"] = stale
        d["severity"] = severity(res.max_pct, cfg) if (res.status == "ok" or stale) else "unknown"
        for w, wd in zip(res.windows, d["windows"]):
            wd["severity"] = severity(w.used_pct, cfg)
            wd["trend"] = history.sparkline(rows, res.id, w.id)
            wd["trend_text"] = history.trend_text(rows, res.id, w.id, w.resets_at, w.window_seconds)
            reset = parse_iso(w.resets_at)
            current = (res.status == "ok" or stale) and not (stale and reset and reset <= now)
            cov = _window_coverage(index, rows, res.id, w) if current else None
            if cov:
                wd["coverage"] = cov
            top = _window_top(index, res.id, w, cov) if current else None
            if top:
                wd["top"] = top
        if res.id in last_reports:
            d["last_report"] = last_reports[res.id]
        out.append(d)

    snapshot = _finite(_snapshot(out, cfg, now))
    paths.write_private(_cache_file(), dumps(snapshot))
    return snapshot
