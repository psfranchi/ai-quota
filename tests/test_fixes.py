"""Regression tests for the review findings (stale data, locking, parsing
robustness, sanitising, CLI, config). No network: providers and HTTP are mocked."""

import base64
import contextlib
import fcntl
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import advise, claude_hook, cli, config, core, creds, history, http as aic_http, pace, paths, render  # noqa: E402
from ai_quota.model import ProviderResult, Window, iso, round_minute, utcnow  # noqa: E402
from ai_quota.providers import claude, codex  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text())


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_STATE_HOME": str(self.base / "state"),
            # Default log paths (~/.claude/projects, ...) must never reach the real logs.
            "HOME": str(self.base / "home"),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


def fake_provider(pid, pct=10.0, status="ok", resets_in=timedelta(hours=2), sleep=0.0, error="network error",
                  hint=None):
    def fetch(_cfg):
        if sleep:
            time.sleep(sleep)
        r = ProviderResult(id=pid, name=pid.title(), status=status)
        if status == "ok":
            r.windows = [Window(id="session", label="5h", used_pct=pct,
                                resets_at=iso(utcnow() + resets_in), window_seconds=18000)]
            r.fetched_at = iso(utcnow())
        else:
            r.error, r.hint = error, hint
        return r
    return mock.Mock(fetch=fetch, NAME=pid.title())


def write_cache(providers, generated=None, version=None):
    d = paths.ensure_private_dir(paths.cache_dir())
    snap = {
        "version": core.SCHEMA_VERSION if version is None else version,
        "generated_at": iso(generated or utcnow() - timedelta(hours=1)),
        "from_cache": False,
        "providers": providers,
        "worst_pct": 0,
        "severity": "normal",
        "settings": {},
    }
    (d / "last.json").write_text(json.dumps(snap))


def prev_provider(pid, pct, resets_at, fetched_at):
    return {
        "id": pid, "name": pid.title(), "status": "ok", "plan": None, "error": None, "hint": None,
        "usage_url": None, "extras": {}, "fetched_at": iso(fetched_at), "stale": False, "severity": "normal",
        "windows": [{"id": "session", "label": "5h", "used_pct": pct, "resets_at": iso(resets_at),
                     "window_seconds": 18000, "pace": None, "severity": "normal", "trend": ""}],
    }


class StaleTests(TempHome):
    def collect_with(self, providers, **kw):
        with mock.patch.dict(core.PROVIDERS, providers, clear=True):
            return core.collect(config.load(), **kw)

    def test_window_past_reset_not_shown_with_old_pct(self):
        now = utcnow()
        write_cache([prev_provider("claude", 95, now - timedelta(minutes=10), now - timedelta(hours=1))])
        snap = self.collect_with({"claude": fake_provider("claude", status="error")}, force=True)
        p = snap["providers"][0]
        self.assertTrue(p["stale"])
        self.assertEqual(p["windows"][0]["used_pct"], 0)
        self.assertIsNone(p["windows"][0]["pace"])
        self.assertEqual(snap["severity"], "normal")

    def test_stale_window_has_no_unused_reminder(self):
        now = utcnow()
        prev = prev_provider("codex", 30, now + timedelta(hours=6), now - timedelta(hours=1))
        prev["windows"][0].update(id="weekly", label="7d", window_seconds=7 * 86400,
                                  remind={"unused_pct": 70.0, "hours_left": 7.0})
        write_cache([prev])
        snap = self.collect_with({"codex": fake_provider("codex", status="error")}, force=True)
        p = snap["providers"][0]
        self.assertTrue(p["stale"])
        self.assertIsNone(p["windows"][0]["remind"])
        self.assertNotIn("unused", render.pretty(snap, color=False))
        # Even a cached stale snapshot that still holds a reminder doesn't show it.
        p["windows"][0]["remind"] = {"unused_pct": 70.0, "hours_left": 7.0}
        self.assertNotIn("unused", render.pretty(snap, color=False))

    def test_stale_older_than_keep_dropped(self):
        now = utcnow()
        old = now - core.STALE_KEEP - timedelta(hours=1)
        write_cache([prev_provider("claude", 50, now + timedelta(hours=2), old)])
        snap = self.collect_with({"claude": fake_provider("claude", status="error")}, force=True)
        p = snap["providers"][0]
        self.assertFalse(p["stale"])
        self.assertEqual(p["windows"], [])
        self.assertEqual(snap["severity"], "unknown")

    def test_expired_keeps_last_data(self):
        now = utcnow()
        write_cache([prev_provider("claude", 50, now + timedelta(hours=2), now - timedelta(hours=1))])
        snap = self.collect_with({"claude": fake_provider("claude", status="expired", error="login token expired",
                                                          hint="Run `claude`")}, force=True)
        p = snap["providers"][0]
        self.assertTrue(p["stale"])
        self.assertEqual(p["status"], "expired")
        self.assertEqual(p["hint"], "Run `claude`")
        self.assertEqual(p["windows"][0]["used_pct"], 50)
        self.assertEqual(snap["worst_pct"], 50)
        self.assertIn("login expired", render.pretty(snap, color=False))
        self.assertIn("login?", render.line(snap))
        self.assertIn("login?", render.statusline(snap))

    def test_all_error_unknown(self):
        snap = self.collect_with({"claude": fake_provider("claude", status="error"),
                                  "codex": fake_provider("codex", status="error")}, force=True)
        self.assertEqual(snap["severity"], "unknown")
        self.assertIsNone(snap["worst_pct"])
        out = json.loads(render.waybar(snap))
        self.assertEqual((out["percentage"], out["class"]), (0, "unknown"))

    def test_all_disabled(self):
        config.init()
        p = config.path()
        p.write_text(p.read_text().replace("enabled = true", "enabled = false"))
        with mock.patch.dict(core.PROVIDERS, {"claude": fake_provider("claude"), "codex": fake_provider("codex")},
                             clear=True):
            snap = core.collect(config.load(), force=True)
        self.assertEqual(snap["providers"], [])
        self.assertEqual(render.line(snap), "AI –")
        self.assertTrue(render.statusline(snap))
        self.assertTrue(render.pretty(snap, color=False))
        self.assertTrue(render.waybar(snap))


class CacheAndLockTests(TempHome):
    def test_cached_snapshot_uses_current_settings(self):
        # A config change (e.g. from the preferences window) shows from the cache,
        # without a provider fetch inside min_fetch_seconds.
        calls = []

        def fetch(cfg):
            calls.append(1)
            return fake_provider("claude", pct=60.0).fetch(cfg)
        prov_mock = mock.Mock(fetch=fetch, NAME="Claude")
        with mock.patch.dict(core.PROVIDERS, {"claude": prov_mock}, clear=True):
            first = core.collect(config.load(), force=True)
            self.assertEqual(first["severity"], "normal")
            config.set_value("general.warn_pct", "50")
            config.set_value("gnome.panel_style", "bars")
            snap = core.collect(config.load())
        self.assertEqual(len(calls), 1)
        self.assertTrue(snap["from_cache"])
        self.assertEqual(snap["settings"]["warn_pct"], 50)
        self.assertEqual(snap["settings"]["panel_style"], "bars")
        self.assertEqual(snap["severity"], "warning")
        self.assertEqual(snap["providers"][0]["severity"], "warning")
        self.assertEqual(snap["providers"][0]["windows"][0]["severity"], "warning")

    def test_enabled_change_bypasses_cache(self):
        provs = {"claude": fake_provider("claude"), "codex": fake_provider("codex")}
        with mock.patch.dict(core.PROVIDERS, provs, clear=True):
            cfg = config.load()
            core.collect(cfg, force=True)
            self.assertTrue(core.collect(cfg)["from_cache"])
            cfg["codex"]["enabled"] = False
            snap = core.collect(cfg)
        self.assertFalse(snap["from_cache"])
        self.assertEqual([p["id"] for p in snap["providers"]], ["claude"])

    def test_bad_caches_ignored(self):
        d = paths.ensure_private_dir(paths.cache_dir())
        for raw in ("[1, 2]", "null", '{"version": 1}', '{"version": 1, "generated_at": "x", "providers": [1]}',
                    "not json"):
            (d / "last.json").write_text(raw)
            self.assertIsNone(core._load_cache(), raw)
        write_cache([], version=core.SCHEMA_VERSION + 99)
        self.assertIsNone(core._load_cache())
        write_cache([])
        self.assertIsNotNone(core._load_cache())

    def _hold_lock(self):
        d = paths.ensure_private_dir(paths.cache_dir())
        fd = os.open(d / "fetch.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)

    def test_lock_busy_serves_cache(self):
        write_cache([prev_provider("claude", 33, utcnow() + timedelta(hours=1), utcnow())])
        self._hold_lock()
        boom = mock.Mock(NAME="Claude", fetch=mock.Mock(side_effect=AssertionError("must not fetch")))
        with mock.patch.dict(core.PROVIDERS, {"claude": boom}, clear=True):
            snap = core.collect(config.load())
        self.assertTrue(snap["from_cache"])
        self.assertEqual(snap["providers"][0]["windows"][0]["used_pct"], 33)

    def test_lock_busy_no_cache_times_out(self):
        self._hold_lock()
        with mock.patch.object(core, "LOCK_WAIT_SECONDS", 0.3), \
                mock.patch.dict(core.PROVIDERS, {"claude": fake_provider("claude")}, clear=True):
            snap = core.collect(config.load())
        self.assertEqual(snap["providers"][0]["status"], "error")
        self.assertIn("still running", snap["providers"][0]["error"])

    def test_lock_file_private(self):
        with mock.patch.dict(core.PROVIDERS, {"claude": fake_provider("claude")}, clear=True):
            core.collect(config.load(), force=True)
        self.assertEqual((paths.cache_dir() / "fetch.lock").stat().st_mode & 0o777, 0o600)

    def test_fetch_deadline(self):
        with mock.patch.object(core, "FETCH_DEADLINE_SECONDS", 0.2), \
                mock.patch.dict(core.PROVIDERS, {"claude": fake_provider("claude", sleep=1.0),
                                                 "codex": fake_provider("codex", 20)}, clear=True):
            t0 = time.monotonic()
            snap = core.collect(config.load(), force=True)
            self.assertLess(time.monotonic() - t0, 0.9)
        cl, cx = snap["providers"]
        self.assertEqual(cl["status"], "error")
        self.assertIn("timed out", cl["error"])
        self.assertEqual(cx["status"], "ok")


class HistoryTests(TempHome):
    R = "2030-01-01T05:00:00+00:00"

    def rows(self, *pts, reset=R):
        now = utcnow()
        return [{"t": iso(now - timedelta(minutes=m)), "p": "claude", "w": "session", "u": u, "r": reset}
                for m, u in pts]

    def test_recent_rate_picks_point_near_one_hour(self):
        rows = self.rows((70, 10), (40, 20), (5, 30))
        rate = history.recent_rate(rows, "claude", "session", self.R, 40)
        self.assertAlmostEqual(rate, 30 / (70 / 60), delta=0.2)

    def test_recent_rate_ignores_other_resets_but_tolerates_jitter(self):
        rows = self.rows((60, 10), reset="2030-01-01T09:00:00+00:00")
        self.assertIsNone(history.recent_rate(rows, "claude", "session", self.R, 40))
        rows = self.rows((60, 10), reset="2030-01-01T05:00:20+00:00")
        self.assertIsNotNone(history.recent_rate(rows, "claude", "session", self.R, 40))

    def test_recent_rate_none_without_old_points(self):
        rows = self.rows((5, 10), (10, 12))
        self.assertIsNone(history.recent_rate(rows, "claude", "session", self.R, 40))

    def test_recent_rate_clamps_negative(self):
        rows = self.rows((60, 50))
        self.assertEqual(history.recent_rate(rows, "claude", "session", self.R, 10), 0.0)

    def _result(self, pct):
        r = ProviderResult(id="claude", name="Claude", fetched_at=iso(utcnow()))
        r.windows = [Window(id="session", label="5h", used_pct=pct, resets_at=self.R)]
        return r

    def test_record_appends_and_prunes(self):
        f = paths.state_dir() / "history.jsonl"
        history.record([self._result(1)], 8)
        history.record([self._result(2)], 8)
        self.assertEqual(len(f.read_text().splitlines()), 2)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        old = {"t": iso(utcnow() - timedelta(days=10)), "p": "claude", "w": "session", "u": 5, "r": None}
        f.write_text(json.dumps(old) + "\n" + f.read_text())
        rows = history.record([self._result(3)], 8)
        self.assertEqual([r["u"] for r in rows], [1, 2, 3])
        self.assertEqual(len(f.read_text().splitlines()), 3)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)

    def test_sparkline(self):
        rows = self.rows((20 * 60, 50), (2 * 60, 100))
        s = history.sparkline(rows, "claude", "session", 24, 24)
        lo = history.SPARK[int(50 / 100 * 7.999)]
        self.assertTrue(s.startswith(" "))  # nothing before the first point
        self.assertIn(lo * 5, s)  # gap carried forward
        self.assertTrue(s.endswith(history.SPARK[7]))
        self.assertIsInstance(history.sparkline(rows, "claude", "session", 24, 0), str)
        rows = self.rows((20, 10), (5, 20))
        self.assertEqual(len(history.sparkline(rows, "claude", "session", 0.5, 1)), 1)
        self.assertEqual(history.sparkline(rows, "claude", "session", 0, 5), "")

    # trend_text: same window instance only, within the last 24h.
    def test_trend_since_reset_uses_new_instance_only(self):
        rows = self.rows((10 * 60, 80), (6 * 60, 95), reset="2030-01-01T00:00:00+00:00")
        rows += self.rows((4 * 60, 2), (60, 7))
        self.assertEqual(history.trend_text(rows, "claude", "session", self.R), "+5% since reset")

    def test_trend_since_reset_when_instance_started_within_24h(self):
        rows = self.rows((3 * 60, 1), (10, 13))
        reset = iso(utcnow() + timedelta(hours=2))
        rows = [dict(r, r=reset) for r in rows]
        self.assertEqual(history.trend_text(rows, "claude", "session", reset, 18000), "+12% since reset")

    def test_trend_since_first_reading_when_it_is_long_after_reset(self):
        # Computer off: the window started 4h ago, the first reading here is 3h later.
        rows = self.rows((60, 10), (5, 14))
        reset = iso(round_minute(utcnow() + timedelta(hours=1)))
        rows = [dict(r, r=reset) for r in rows]
        first = history.series(rows, "claude", "session", 24)[0][0].astimezone().strftime('%H:%M')
        self.assertEqual(history.trend_text(rows, "claude", "session", reset, 18000), f"+4% since {first}")
        flat = [dict(r, r=reset) for r in self.rows((60, 10), (5, 10))]
        self.assertEqual(history.trend_text(flat, "claude", "session", reset, 18000), f"no change since {first}")
        # Same with a reset seen in the history (previous instance read here earlier).
        seen = self.rows((6 * 60, 80), reset="2030-01-01T00:00:00+00:00") + rows
        self.assertEqual(history.trend_text(seen, "claude", "session", reset, 18000), f"+4% since {first}")

    def test_trend_since_reset_when_first_reading_near_reset(self):
        reset = iso(round_minute(utcnow() + timedelta(hours=3)))  # started 2h ago
        rows = [dict(r, r=reset) for r in self.rows((100, 1), (5, 6))]  # first 20 min after start
        self.assertEqual(history.trend_text(rows, "claude", "session", reset, 18000), "+5% since reset")
        flat = [dict(r, r=reset) for r in self.rows((100, 1), (5, 1))]
        self.assertEqual(history.trend_text(flat, "claude", "session", reset, 18000), "no change")

    def test_trend_in_24h_with_full_history(self):
        reset = iso(round_minute(utcnow() + timedelta(days=3)))  # weekly instance began 4 days ago
        rows = self.rows((int(23.75 * 60), 10), (12 * 60, 15), (5, 22), reset=reset)
        self.assertEqual(history.trend_text(rows, "claude", "session", reset, 7 * 86400), "+12% in 24h")

    def test_trend_since_clock_with_short_history(self):
        rows = self.rows((5 * 60, 10), (5, 13))
        first = history.series(rows, "claude", "session", 24)[0][0]
        want = f"+3% since {first.astimezone().strftime('%H:%M')}"
        self.assertEqual(history.trend_text(rows, "claude", "session", self.R), want)

    def test_trend_no_change_and_too_few_points(self):
        self.assertEqual(history.trend_text(self.rows((120, 4), (5, 4.2)), "claude", "session", self.R),
                         "no change")
        self.assertIsNone(history.trend_text(self.rows((5, 4)), "claude", "session", self.R))
        self.assertIsNone(history.trend_text([], "claude", "session", self.R))
        old = self.rows((30 * 60, 1), (25 * 60, 9))  # older than 24h
        self.assertIsNone(history.trend_text(old, "claude", "session", self.R))

    def test_trend_matches_unrounded_old_resets(self):
        rows = self.rows((3 * 60, 10), reset="2030-01-01T05:00:20.512+00:00") + self.rows((5, 16))
        self.assertEqual(history.trend_text(rows, "claude", "session", self.R)[:3], "+6%")
        self.assertNotIn("reset", history.trend_text(rows, "claude", "session", self.R))


class TrendSnapshotTests(TempHome):
    def test_collect_adds_trend_text(self):
        # Fixed (no minute-boundary flake); the window started ~10 min ago, so "since reset".
        reset = iso(round_minute(utcnow() + timedelta(hours=4, minutes=50)))

        def provider(pct):
            def fetch(_cfg):
                r = ProviderResult(id="claude", name="Claude", fetched_at=iso(utcnow()))
                r.windows = [Window(id="session", label="5h", used_pct=pct, resets_at=reset, window_seconds=18000)]
                return r
            return mock.Mock(fetch=fetch, NAME="Claude")

        for pct in (10, 14):
            with mock.patch.dict(core.PROVIDERS, {"claude": provider(pct)}, clear=True):
                snap = core.collect(config.load(), force=True)
        w = snap["providers"][0]["windows"][0]
        self.assertIn("trend", w)
        self.assertEqual(snap["version"], core.SCHEMA_VERSION)
        self.assertEqual(w["trend_text"], "+4% since reset")
        self.assertIn("24h +4% since reset", render.pretty(snap, color=False))


class PaceEdgeTests(unittest.TestCase):
    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)

    def at(self, **delta):
        return iso(self.now + timedelta(**delta))

    def test_reset_in_past(self):
        p = pace.analyze(50, self.at(minutes=-5), 18000, self.now)
        self.assertEqual(p["elapsed_pct"], 100.0)
        self.assertEqual(p["status"], "ok")

    def test_reset_beyond_window(self):
        p = pace.analyze(50, self.at(hours=10), 18000, self.now)
        self.assertEqual(p["elapsed_pct"], 0.0)
        self.assertIsNone(p["projected_pct"])

    def test_no_window_seconds(self):
        self.assertIsNone(pace.analyze(50, self.at(hours=1), None, self.now))
        self.assertIsNone(pace.analyze(50, None, 18000, self.now))

    def test_over_100_and_zero(self):
        self.assertEqual(pace.analyze(130, self.at(hours=1), 18000, self.now)["status"], "exhausted")
        p = pace.analyze(0, self.at(hours=1), 18000, self.now)
        self.assertEqual(p["status"], "ok")
        self.assertIsNone(p["projected_pct"])

    # 5h window, 3h elapsed: projected = used * 5 / 3 when the average rate wins.
    def test_tight_projection_is_high(self):
        p = pace.analyze(54, self.at(hours=2), 18000, self.now)
        self.assertAlmostEqual(p["projected_pct"], 90.0)
        self.assertEqual(p["status"], "high")
        self.assertIsNone(p["eta_full"])
        self.assertEqual(render.pace_text(p), "Tight: ~90% by reset")

    def test_low_projection_is_ok(self):
        p = pace.analyze(30, self.at(hours=2), 18000, self.now)
        self.assertAlmostEqual(p["projected_pct"], 50.0)
        self.assertEqual(p["status"], "ok")

    def test_over_limit_projection_runs_out(self):
        p = pace.analyze(72, self.at(hours=2), 18000, self.now)
        self.assertAlmostEqual(p["projected_pct"], 120.0)
        self.assertEqual(p["status"], "will_run_out")
        self.assertIsNotNone(p["eta_full"])

    # Early-window gate: no projection before max(30 min, 3% of window) unless used >= 20%.
    def test_early_low_usage_has_no_projection(self):
        p = pace.analyze(1, self.at(hours=4, minutes=49), 18000, self.now)  # 11 min in
        self.assertEqual(p["status"], "ok")
        self.assertIsNone(p["projected_pct"])
        self.assertFalse(render.pace_text(p))

    def test_early_fast_burn_still_runs_out(self):
        p = pace.analyze(40, self.at(hours=4, minutes=40), 18000, self.now)  # 20 min in
        self.assertEqual(p["status"], "will_run_out")
        self.assertIsNotNone(p["eta_full"])

    def test_projection_after_gate(self):
        p = pace.analyze(5, self.at(hours=4, minutes=15), 18000, self.now)  # 45 min in
        self.assertAlmostEqual(p["projected_pct"], 33.3, places=1)
        self.assertEqual(p["status"], "ok")

    def test_weekly_gate_is_three_percent(self):
        week = 7 * 86400
        self.assertIsNone(pace.analyze(5, self.at(seconds=week - 4 * 3600), week, self.now)["projected_pct"])
        self.assertIsNotNone(pace.analyze(5, self.at(seconds=week - 6 * 3600), week, self.now)["projected_pct"])

    def test_weekly_short_burst_is_not_tight(self):
        week = 7 * 86400
        remaining = 0.23 * week  # 77% elapsed, ~38.6 h left
        p = pace.analyze(7, self.at(seconds=remaining), week, self.now, recent_rate_per_hour=2.3)
        self.assertEqual(p["status"], "ok")
        self.assertLess(p["projected_pct"], 30)  # 7 + 2.3 x 5 h + average x the rest
        self.assertIsNone(p["eta_full"])

    def test_weekly_high_average_still_warns(self):
        week = 7 * 86400
        remaining = 0.23 * week
        self.assertEqual(pace.analyze(70, self.at(seconds=remaining), week, self.now)["status"], "high")
        p = pace.analyze(80, self.at(seconds=remaining), week, self.now)
        self.assertEqual(p["status"], "will_run_out")
        # A sustained hot session reaches 100% inside the recent horizon.
        p = pace.analyze(60, self.at(seconds=remaining), week, self.now, recent_rate_per_hour=10)
        self.assertEqual(p["status"], "will_run_out")
        self.assertEqual(p["eta_full"], iso(self.now + timedelta(hours=4)))

    def test_5h_window_uses_recent_rate_throughout(self):
        p = pace.analyze(30, self.at(hours=2), 18000, self.now, recent_rate_per_hour=20)
        self.assertAlmostEqual(p["projected_pct"], 70.0)

    def test_custom_warn_pct(self):
        self.assertEqual(pace.analyze(54, self.at(hours=2), 18000, self.now, warn_pct=95)["status"], "ok")
        self.assertEqual(pace.analyze(30, self.at(hours=2), 18000, self.now, warn_pct=50)["status"], "high")


class UnusedReminderTests(unittest.TestCase):
    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    week = 7 * 86400

    def win(self, used, hours_left, seconds=week):
        return Window(id="weekly", label="7d", used_pct=used, window_seconds=seconds,
                      resets_at=iso(self.now + timedelta(hours=hours_left)))

    def test_fires_for_weekly_window_near_reset(self):
        w = self.win(30, 6)
        self.assertEqual(pace.unused_reminder(w, self.now, 12, 50), {"unused_pct": 70.0, "hours_left": 6.0})
        self.assertEqual(w.remind["unused_pct"], 70.0)
        self.assertEqual(render.remind_text(w.remind), "70% unused, resets in 6h")

    def test_not_for_5h_heavy_use_or_far_reset(self):
        for w in (self.win(30, 3, seconds=18000), self.win(60, 6), self.win(30, 20), self.win(30, -1)):
            self.assertIsNone(pace.unused_reminder(w, self.now, 12, 50))
            self.assertIsNone(w.remind)

    def test_only_the_main_weekly_window(self):
        for wid in ("weekly_opus", "weekly_sonnet", "review_weekly"):
            w = self.win(30, 6)
            w.id = wid
            self.assertIsNone(pace.unused_reminder(w, self.now, 12, 50), wid)

    def test_annotate_only_when_enabled(self):
        w = self.win(30, 6)
        pace.annotate(w, self.now, None)
        self.assertIsNone(w.remind)
        pace.annotate(w, self.now, None, remind=(12, 50))
        self.assertIsNotNone(w.remind)


class PaceConfigTests(TempHome):
    def test_pace_warn_pct_from_config(self):
        self.assertEqual(config.load()["general"]["pace_warn_pct"], 85)
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("[general]\npace_warn_pct = 95\n")
        self.assertEqual(config.load()["general"]["pace_warn_pct"], 95)
        config.path().write_text("[general]\npace_warn_pct = 150\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(config.load()["general"]["pace_warn_pct"], 85)

    def test_collect_uses_configured_warn_pct(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("[general]\npace_warn_pct = 95\n")
        cfg = config.load()
        with mock.patch.object(core.pace, "annotate") as annotate, \
                mock.patch.dict(core.PROVIDERS, {"claude": fake_provider("claude")}, clear=True):
            core.collect(cfg, force=True)
        self.assertTrue(annotate.called)
        self.assertEqual(annotate.call_args.args[3], 95)


class ClaudeParseTests(unittest.TestCase):
    def test_bad_fields(self):
        data = {
            "five_hour": {"utilization": None, "resets_at": "2030-01-01T05:00:00Z"},
            "seven_day": {"utilization": "lots", "resets_at": "2030-01-01T05:00:00Z"},
            "seven_day_opus": {"utilization": 5, "resets_at": 12345},
            "seven_day_WEIRD!": {"utilization": 5},
            "seven_day_new_thing": {"utilization": 7, "resets_at": "2030-01-05T10:00:30.734512+00:00"},
            "extra_usage": "nope",
        }
        windows, extras = claude.parse(data)
        self.assertEqual([w.id for w in windows], ["weekly_opus", "weekly_new_thing"])
        self.assertIsNone(windows[0].resets_at)
        self.assertEqual(windows[1].label, "New Thing 7d")
        self.assertEqual(windows[1].resets_at, "2030-01-05T10:01:00+00:00")
        self.assertEqual(extras, {})

    def test_reset_jitter_rounds_to_same_minute(self):
        a = claude.parse({"five_hour": {"utilization": 1, "resets_at": "2030-01-01T04:59:59.9+00:00"}})[0][0]
        b = claude.parse({"five_hour": {"utilization": 1, "resets_at": "2030-01-01T05:00:00.2+00:00"}})[0][0]
        self.assertEqual(a.resets_at, b.resets_at)

    def test_extra_usage_edges(self):
        eu = {"is_enabled": True, "decimal_places": 0, "used_credits": 12, "monthly_limit": None,
              "currency": "\x1b[31mEVIL", "utilization": "x"}
        e = claude.parse({"extra_usage": eu})[1]["extra_usage"]
        self.assertEqual(e["used"], 12)
        self.assertIsNone(e["limit"])
        self.assertEqual(e["currency"], "USD")
        self.assertIsNone(e["utilization"])
        eu.update(decimal_places=99, currency="EUR")
        e = claude.parse({"extra_usage": eu})[1]["extra_usage"]
        self.assertAlmostEqual(e["used"], 0.12)
        self.assertEqual(e["currency"], "EUR")

    def test_extras_failure_keeps_windows(self):
        with mock.patch.object(claude, "_parse_extras", side_effect=TypeError):
            windows, extras = claude.parse(fixture("claude_usage.json"))
        self.assertEqual(len(windows), 4)
        self.assertEqual(extras, {})

    def test_plan_bad_types(self):
        self.assertIsNone(claude._plan({"subscriptionType": 5}))
        self.assertEqual(claude._plan({"subscriptionType": "max", "rateLimitTier": 7}), "Max")


class CodexParseTests(unittest.TestCase):
    def test_rate_limit_null_and_missing_reset(self):
        self.assertEqual(codex.parse({"rate_limit": None})[0], [])
        w = codex.parse({"rate_limit": {"primary_window": {"used_percent": 3, "limit_window_seconds": 18000}}})[0]
        self.assertEqual((w[0].id, w[0].resets_at), ("session", None))

    def test_weekly_primary_id_by_length(self):
        data = {"rate_limit": {"primary_window": {"used_percent": 9, "limit_window_seconds": 604800,
                                                  "reset_at": 1893456000}}}
        w = codex.parse(data)[0]
        self.assertEqual((w[0].id, w[0].label), ("weekly", "wk"))

    def test_review_windows(self):
        data = {"code_review_rate_limit": {
            "primary_window": {"used_percent": 1, "limit_window_seconds": 18000, "reset_at": 1893456000},
            "secondary_window": {"used_percent": 2, "limit_window_seconds": 604800, "reset_at": 1893800000}}}
        w = codex.parse(data)[0]
        self.assertEqual([(x.id, x.label) for x in w],
                         [("review_session", "Review 5h"), ("review_weekly", "Review wk")])

    def test_label(self):
        self.assertEqual(codex._label(18000), "5h")
        self.assertEqual(codex._label(86400), "1d")
        self.assertEqual(codex._label(2 * 604800), "2wk")
        self.assertEqual(codex._label(None), "?")

    def test_bad_values(self):
        data = fixture("codex_usage.json")
        data["plan_type"] = "plus\x1b[2J"
        data["rate_limit"]["secondary_window"]["used_percent"] = "26"
        data["credits"] = {"has_credits": True, "balance": "\x1b]evil"}
        data["rate_limit_reset_credits"] = {"available_count": "4"}
        windows, extras, plan = codex.parse(data)
        self.assertIsNone(plan)
        self.assertEqual([w.id for w in windows], ["session"])
        self.assertEqual(extras, {"credits": {"balance": None, "unlimited": False}})

    def test_extras_failure_keeps_windows(self):
        with mock.patch.object(codex, "_parse_extras", side_effect=TypeError):
            windows, extras, _ = codex.parse(fixture("codex_usage.json"))
        self.assertEqual(len(windows), 2)
        self.assertEqual(extras, {})


def _jwt(exp):
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"hdr.{payload}.sig"


class ProviderFetchTests(TempHome):
    def setUp(self):
        super().setUp()
        v = mock.patch.object(claude, "_cli_version", return_value="1.0.0")
        v.start()
        self.addCleanup(v.stop)

    def cred(self, data):
        p = self.base / f"cred{len(list(self.base.glob('cred*')))}.json"
        p.write_text(json.dumps(data))
        return {"credentials": str(p)}

    def claude_cfg(self, token="fake-token", expires=None):
        return self.cred({"claudeAiOauth": {"accessToken": token,
                                            "expiresAt": expires or (time.time() + 3600) * 1000}})

    def codex_cfg(self, token=None, account="acct-1"):
        return self.cred({"tokens": {"access_token": token or _jwt(int(time.time()) + 3600), "account_id": account}})

    def test_claude_expired_no_network(self):
        with mock.patch.object(aic_http, "get_json", side_effect=AssertionError("no network")):
            res = claude.fetch(self.claude_cfg(expires=1000))
        self.assertEqual(res.status, "expired")

    def test_codex_jwt_expired_no_network(self):
        with mock.patch.object(aic_http, "get_json", side_effect=AssertionError("no network")):
            res = codex.fetch(self.codex_cfg(token=_jwt(1000)))
        self.assertEqual(res.status, "expired")

    def test_http_status_mapping(self):
        for mod, cfg in ((claude, self.claude_cfg()), (codex, self.codex_cfg())):
            with mock.patch.object(aic_http, "get_json", side_effect=aic_http.HttpError("HTTP 401 from x", 401)):
                res = mod.fetch(cfg)
            self.assertEqual((res.status, res.hint), ("expired", mod.LOGIN_HINT))
            with mock.patch.object(aic_http, "get_json", side_effect=aic_http.HttpError("HTTP 429 from x", 429)):
                res = mod.fetch(cfg)
            self.assertEqual(res.status, "error")
            self.assertIn("Rate limited", res.hint)

    def test_ok_paths(self):
        with mock.patch.object(aic_http, "get_json", return_value=fixture("claude_usage.json")):
            self.assertEqual(claude.fetch(self.claude_cfg()).status, "ok")
        with mock.patch.object(aic_http, "get_json", return_value=fixture("codex_usage.json")) as gj:
            self.assertEqual(codex.fetch(self.codex_cfg()).status, "ok")
        self.assertEqual(gj.call_args[0][1]["ChatGPT-Account-Id"], "acct-1")

    def test_malformed_token_rejected_never_echoed(self):
        bad = "FAKEVALUE\nInjected: header"
        cases = ((claude, self.claude_cfg(token=bad)), (codex, self.codex_cfg(token=bad)),
                 (codex, self.codex_cfg(account=bad)))
        for mod, cfg in cases:
            with mock.patch.object(aic_http, "get_json", side_effect=AssertionError("no network")):
                res = mod.fetch(cfg)
            self.assertEqual((res.status, res.error), ("error", "malformed token in credentials"))
            self.assertNotIn("FAKEVALUE", json.dumps(res.to_dict()))

    def test_wrong_typed_credentials(self):
        self.assertEqual(claude.fetch(self.cred({"claudeAiOauth": "x"})).status, "error")
        self.assertEqual(codex.fetch(self.cred({"tokens": ["x"]})).status, "error")


class HttpTests(unittest.TestCase):
    URL = "https://api.anthropic.com/api/oauth/usage"

    def _check(self, **opener_kw):
        with mock.patch.object(aic_http._opener, "open", **opener_kw):
            with self.assertRaises(aic_http.HttpError) as cm:
                aic_http.get_json(self.URL, {"Authorization": "Bearer FAKEVALUE"})
        self.assertNotIn("FAKEVALUE", str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)
        return cm.exception

    def test_value_error_on_open(self):
        e = self._check(side_effect=ValueError("Invalid header value b'Bearer FAKEVALUE\\n'"))
        self.assertEqual(str(e), "request to api.anthropic.com failed")

    def test_http_exception_on_open(self):
        self._check(side_effect=http.client.RemoteDisconnected("FAKEVALUE"))

    def test_errors_on_read(self):
        for exc in (http.client.IncompleteRead(b"FAKEVALUE"), ConnectionResetError("FAKEVALUE")):
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.side_effect = exc
            self._check(return_value=resp)


class CredsAndPathsTests(TempHome):
    def test_fifo_rejected(self):
        fifo = self.base / "creds.json"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(creds.CredentialError):
            creds.read_json_file(fifo)

    def test_directory_rejected(self):
        with self.assertRaises(creds.CredentialError):
            creds.read_json_file(self.base)

    def test_relative_xdg_ignored(self):
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative/cache"}):
            self.assertEqual(paths.cache_dir(), Path.home() / ".cache" / "ai-quota")

    def test_symlinked_dir_refused(self):
        real = self.base / "real"
        real.mkdir()
        link = self.base / "link"
        link.symlink_to(real)
        with self.assertRaises(OSError):
            paths.ensure_private_dir(link)

    def test_valid_token(self):
        self.assertTrue(creds.valid_token("abc.DEF-123_~+/="))
        for bad in ("a b", "a\nb", "", None, 5, "a\x00"):
            self.assertFalse(creds.valid_token(bad))


def snap_of(*providers, **kw):
    s = {"version": 1, "generated_at": iso(utcnow()), "from_cache": False, "providers": list(providers),
         "worst_pct": 0, "severity": "normal", "settings": {}}
    s.update(kw)
    return s


def prov(**kw):
    p = {"id": "claude", "name": "Claude", "status": "ok", "plan": None, "error": None, "hint": None,
         "windows": [], "extras": {}, "stale": False, "severity": "normal"}
    p.update(kw)
    return p


def win(**kw):
    w = {"id": "session", "label": "5h", "used_pct": 40.0, "resets_at": iso(utcnow() + timedelta(hours=1)),
         "window_seconds": 18000, "pace": None, "severity": "normal", "trend": ""}
    w.update(kw)
    return w


class RenderTests(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(render.clean("a\x1b[31mb\x9bc\x07d\n"), "a[31mbcd")

    def test_waybar_escapes(self):
        out = json.loads(render.waybar(snap_of(prov(name="<b>&", windows=[win()]))))
        self.assertIn("&lt;b&gt;&amp;", out["text"])
        self.assertNotIn("<b>", out["tooltip"])

    def test_pretty_plain_keeps_no_color(self):
        s = snap_of(prov(windows=[win()]))
        with mock.patch.dict(os.environ, {"NO_COLOR": "mine"}):
            render.pretty_plain(s)
            self.assertEqual(os.environ["NO_COLOR"], "mine")
        with mock.patch.dict(os.environ):
            os.environ.pop("NO_COLOR", None)
            render.pretty_plain(s)
            self.assertNotIn("NO_COLOR", os.environ)
        self.assertNotIn("\x1b", render.pretty_plain(s))
        self.assertIn("\x1b", render.pretty(s, color=True))

    def test_stale_header_not_nested(self):
        head = render.pretty(snap_of(prov(stale=True, windows=[win()])), color=True).splitlines()[0]
        # Two separate coloured spans, the first closed before the stale note opens.
        self.assertEqual(head.count("\x1b[0m"), 2)
        self.assertLess(head.index("\x1b[0m"), head.index("offline"))

    def test_errored_stale_and_extras(self):
        s = snap_of(
            prov(status="error", error="boom \x1b[2J", hint="try again", severity="unknown"),
            prov(id="codex", name="Codex", stale=True, error="net", windows=[win()],
                 extras={"extra_usage": {"used": 1.0, "limit": None, "currency": "USD", "utilization": None},
                         "credits": {"balance": "5", "unlimited": False}, "reset_credits": 2}),
        )
        for fmt in (render.pretty, render.line, render.statusline, render.waybar):
            self.assertTrue(fmt(s))
        out = render.pretty(s, color=False)
        self.assertNotIn("\x1b", out)
        self.assertIn("extra usage: 1.00 USD", out)
        self.assertIn("Claude err", render.line(s))


class CliTests(TempHome):
    def run_cli(self, argv, snap=None):
        snap = snap or snap_of(prov(windows=[win()]))
        out = io.StringIO()
        with mock.patch.object(cli.core, "collect", return_value=snap) as col, contextlib.redirect_stdout(out):
            rc = cli.main(argv)
        return rc, col, out.getvalue()

    def test_force_both_positions(self):
        for argv, force in ((["json", "--force"], True), (["--force", "json"], True), (["json"], False),
                            (["-f", "line"], True), (["line", "-f"], True), ([], False)):
            rc, col, _ = self.run_cli(argv)
            self.assertEqual(rc, 0)
            self.assertEqual(col.call_args.kwargs["force"], force, argv)

    def test_history_hours(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["history", "--hours", "0.5"]), 0)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["history", "--hours", "0"])
        self.assertEqual(cm.exception.code, 2)

    def test_config_error_exit_2(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("this is = = not toml")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["json"]), 2)

    def test_exit_1_when_nothing_ok(self):
        bad = snap_of(prov(status="error", error="x"), severity="unknown", worst_pct=None)
        rc, _, out = self.run_cli(["json"], bad)
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["providers"][0]["status"], "error")
        self.assertEqual(self.run_cli(["line"], bad)[0], 1)
        self.assertEqual(self.run_cli(["waybar"], bad)[0], 0)
        with mock.patch.object(sys, "stdin", io.StringIO("{}")):
            self.assertEqual(self.run_cli(["statusline"], bad)[0], 0)
        stale = snap_of(prov(status="ok", stale=True, error="x", windows=[win()]))
        self.assertEqual(self.run_cli(["json"], stale)[0], 0)

    def test_doctor_reports_revision_and_proxy(self):
        out = io.StringIO()
        proxy = "http://someuser:" + "hunter2@proxy.example:3128"
        env = {"HTTPS_PROXY": proxy, "SSL_CERT_FILE": "/tmp/ca.pem"}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            cli.cmd_doctor(config.load())
        text = out.getvalue()
        self.assertIn("Revision: dev (working tree)", text)
        self.assertIn("Install mode:", text)
        self.assertIn("proxy.example:3128", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("someuser", text)
        self.assertIn("SSL_CERT_FILE", text)
        self.assertIn("Local session logs", text)
        self.assertIn("logindex.json", text)
        self.assertIn("reports.jsonl", text)

    def run_breakdown(self, argv, snap, index, age=5.0):
        out = io.StringIO()
        with mock.patch.object(cli.core, "collect", return_value=snap) as col, \
                mock.patch.object(cli.usage_logs, "update") as update, \
                mock.patch.object(cli.usage_logs, "load_index", return_value=index), \
                mock.patch.object(cli.usage_logs, "index_age", return_value=age), contextlib.redirect_stdout(out):
            rc = cli.main(argv)
        update.assert_not_called()  # only core.collect updates the index (under its lock)
        return rc, col, out.getvalue()

    def test_breakdown_command(self):
        reset = iso(utcnow() + timedelta(hours=2))
        snap = snap_of(prov(windows=[{**win(), "used_pct": 50.0, "resets_at": reset, "window_seconds": 18000}]))
        t = int(utcnow().timestamp() // 60) - 5
        index = {"claude": {"k": {"events": [[t, "alpha", "opus", 300.0, ""], [t, "beta", "sonnet", 100.0, ""]]}}}
        rc, col, out = self.run_breakdown(["breakdown", "--window", "5h"], snap, index)
        self.assertEqual(rc, 0)
        self.assertFalse(col.call_args.kwargs["force"])
        self.assertRegex(out, r"alpha\s+opus\s+75%\s+~38%")
        self.assertIn("estimates", out)
        self.assertIn("this machine's Claude Code / Codex logs only", out)
        self.assertEqual(self.run_breakdown(["breakdown", "--window", "week"], snap, index)[0], 1)
        # An index older than min_fetch_seconds forces the fetch that updates it
        # (a missing one too: test_breakdown_without_index_after_fetch).
        self.assertTrue(self.run_breakdown(["breakdown"], snap, index, age=3600.0)[1].call_args.kwargs["force"])
        # An index that exists but has no events: "no local usage", never a traceback.
        rc, _, out = self.run_breakdown(["breakdown"], snap, {})
        self.assertEqual(rc, 0)
        self.assertIn("no local usage logged", out)

    def test_breakdown_unlogged_row(self):
        reset = iso(utcnow() + timedelta(hours=2))
        w = {**win(), "used_pct": 50.0, "resets_at": reset, "window_seconds": 18000,
             "coverage": {"logged_pct": 15.0, "unlogged_pct": 35.0, "approx": True}}
        t = int(utcnow().timestamp() // 60) - 5
        index = {"claude": {"k": {"events": [[t, "alpha", "opus", 300.0, ""], [t, "beta", "sonnet", 100.0, ""]]}}}
        rc, _, out = self.run_breakdown(["breakdown"], snap_of(prov(windows=[w])), index)
        self.assertEqual(rc, 0)
        # The estimates share the logged 15%; the unlogged 35% gets its own row.
        self.assertRegex(out, r"alpha\s+opus\s+75%\s+~11%")
        self.assertRegex(out, r"not from this computer \(web, cloud or another machine\)\s+~35%")
        self.assertNotIn("unlogged", out)
        # No local usage at all: the unlogged row still shows.
        rc, _, out = self.run_breakdown(["breakdown"], snap_of(prov(windows=[w])), {})
        self.assertIn("no local usage logged in this window", out)
        self.assertIn("~35%", out)

    def test_breakdown_without_index_after_fetch(self):
        # Still no index after the forced fetch (e.g. an unwritable cache dir).
        snap = snap_of(prov(windows=[win()]))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, col, _ = self.run_breakdown(["breakdown"], snap, {}, age=None)
        self.assertEqual(rc, 1)
        self.assertTrue(col.call_args.kwargs["force"])
        self.assertIn("cannot read the session logs", err.getvalue())

    def test_breakdown_skips_stale_window_past_reset(self):
        past = iso(utcnow() - timedelta(minutes=5))
        snap = snap_of(prov(stale=True, error="net", windows=[{**win(), "resets_at": past}]))
        rc, _, out = self.run_breakdown(["breakdown"], snap, {})
        self.assertEqual(rc, 1)
        self.assertIn("No window data", out)


# 0.8.0 keys, then the additive local-route keys (still version 1).
ADVISE_KEYS_V080 = {"version", "generated_at", "age_s", "providers", "current", "prefer", "switch", "reason"}
ADVISE_KEYS = ADVISE_KEYS_V080 | {"task", "route", "local"}
LOCAL_ON = {"enabled": True, "provider": "ollama", "model": "qwen3.5-9b-32k:latest", "tasks": ["summarize", "locate"]}
ADVISE_PROVIDER_KEYS = {"verdict", "headroom_pct", "limit", "resets_at", "pace"}


def cx(**kw):
    return prov(id="codex", name="Codex", **kw)


class AdviseTests(unittest.TestCase):
    cfg = {"general": {"crit_pct": 90}}

    def verdict(self, p, **snap_kw):
        return advise.verdicts(snap_of(p, **snap_kw), self.cfg)[p["id"]]

    def test_verdict_branches(self):
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=40.0)]))["verdict"], "ok")
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=90.0)]))["verdict"], "low")
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=50.0, pace={"status": "will_run_out"})]))["verdict"],
                         "low")
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=100.0)]))["verdict"], "out")
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=99.0, pace={"status": "exhausted"})]))["verdict"],
                         "out")
        # "high" pace alone is not low.
        self.assertEqual(self.verdict(prov(windows=[win(used_pct=50.0, pace={"status": "high"})]))["verdict"], "ok")
        for p in (prov(status="error", error="x"), prov(status="expired"), prov(stale=True, windows=[win()]),
                  prov(windows=[]), prov(windows=[win(used_pct="x")])):
            self.assertEqual(self.verdict(p), {"verdict": "unknown", "headroom_pct": None, "limit": None,
                                               "resets_at": None, "pace": None}, p)

    def test_crit_pct_from_config(self):
        v = advise.verdicts(snap_of(prov(windows=[win(used_pct=60.0)])), {"general": {"crit_pct": 50}})
        self.assertEqual(v["claude"]["verdict"], "low")

    def test_headroom_and_binding_window(self):
        v = self.verdict(prov(windows=[win(id="session", used_pct=70.0),
                                       win(id="weekly", used_pct=60.0, pace={"status": "will_run_out"})]))
        self.assertEqual((v["verdict"], v["limit"], v["pace"], v["headroom_pct"]), ("low", "weekly", "will_run_out", 30))
        v = self.verdict(prov(windows=[win(id="session", used_pct=20.0), win(id="weekly", used_pct=46.4)]))
        self.assertEqual((v["verdict"], v["limit"], v["headroom_pct"]), ("ok", "weekly", 54))

    def test_old_or_undated_snapshot_unknown(self):
        p = prov(windows=[win()])
        old = iso(utcnow() - timedelta(minutes=16))
        self.assertEqual(self.verdict(p, generated_at=old)["verdict"], "unknown")
        self.assertEqual(self.verdict(p, generated_at=iso(utcnow() - timedelta(minutes=14)))["verdict"], "ok")
        self.assertEqual(self.verdict(p, generated_at="garbage")["verdict"], "unknown")
        adv = advise.advise(snap_of(p, cx(windows=[win()]), generated_at=old), self.cfg, "claude")
        self.assertIsNone(adv["prefer"])
        self.assertGreaterEqual(adv["age_s"], 16 * 60)

    def choose(self, claude_p, codex_p, current):
        adv = advise.advise(snap_of(claude_p, codex_p), self.cfg, current)
        return adv["prefer"], adv["switch"]

    def test_switch_rules(self):
        ok, low, out = (prov(windows=[win(used_pct=p)]) for p in (40.0, 92.0, 100.0))
        c_ok, c_low, c_unknown = cx(windows=[win(used_pct=46.0)]), cx(windows=[win(used_pct=95.0)]), cx(status="error")
        self.assertEqual(self.choose(low, c_ok, "claude"), ("codex", True))
        self.assertEqual(self.choose(out, c_ok, "claude"), ("codex", True))
        self.assertEqual(self.choose(low, c_low, "claude"), ("claude", False))
        self.assertEqual(self.choose(low, c_unknown, "claude"), ("claude", False))
        self.assertEqual(self.choose(ok, c_ok, "claude"), ("claude", False))
        # An unknown current engine is never switched away from.
        self.assertEqual(self.choose(prov(status="error"), c_ok, "claude"), ("claude", False))
        self.assertEqual(self.choose(ok, c_low, "codex"), ("claude", True))

    def test_no_current_best_verdict_then_headroom(self):
        self.assertEqual(self.choose(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=80.0)]), None),
                         ("codex", False))
        self.assertEqual(self.choose(prov(windows=[win(used_pct=10.0)]), cx(windows=[win(used_pct=80.0)]), None),
                         ("claude", False))
        self.assertEqual(self.choose(prov(status="error"), cx(windows=[win(used_pct=95.0)]), None), ("codex", False))
        self.assertEqual(self.choose(prov(status="error"), cx(status="error"), None), (None, False))

    def test_only_main_windows_rate_an_engine(self):
        """Per-model (weekly_opus / weekly_sonnet) and Codex review_* windows never decide the
        verdict, headroom or binding window."""
        v = self.verdict(prov(windows=[win(id="session", used_pct=40.0), win(id="weekly", used_pct=30.0),
                                       win(id="weekly_opus", used_pct=100.0),
                                       win(id="weekly_sonnet", used_pct=95.0, pace={"status": "exhausted"})]))
        self.assertEqual((v["verdict"], v["limit"], v["headroom_pct"]), ("ok", "session", 60))
        v = self.verdict(cx(windows=[win(id="session", used_pct=20.0), win(id="weekly", used_pct=50.0),
                                     win(id="review_session", used_pct=100.0),
                                     win(id="review_weekly", used_pct=99.0, pace={"status": "will_run_out"})]))
        self.assertEqual((v["verdict"], v["limit"], v["headroom_pct"]), ("ok", "weekly", 50))
        # Only side windows: nothing to rate.
        self.assertEqual(self.verdict(prov(windows=[win(id="weekly_opus", used_pct=10.0)]))["verdict"], "unknown")
        # A high side window never makes Claude switch away.
        adv = advise.advise(snap_of(prov(windows=[win(used_pct=10.0), win(id="weekly_opus", used_pct=100.0)]),
                                    cx(windows=[win(used_pct=5.0)])), self.cfg, "claude")
        self.assertEqual((adv["prefer"], adv["switch"]), ("claude", False))

    def test_no_current_and_best_out_prefers_none(self):
        self.assertEqual(self.choose(prov(windows=[win(used_pct=100.0)]), cx(windows=[win(used_pct=100.0)]), None),
                         (None, False))
        self.assertEqual(self.choose(prov(windows=[win(used_pct=100.0)]), cx(status="error"), None), (None, False))
        self.assertEqual(self.choose(prov(windows=[win(used_pct=100.0)]), cx(windows=[win(used_pct=95.0)]), None),
                         ("codex", False))

    def test_future_snapshot_is_unknown_and_stale(self):
        future = iso(utcnow() + timedelta(minutes=5))
        p = prov(windows=[win()])
        self.assertEqual(self.verdict(p, generated_at=future)["verdict"], "unknown")
        adv = advise.advise(snap_of(p, cx(windows=[win()]), generated_at=future), self.cfg, "claude")
        self.assertIsNone(adv["prefer"])
        self.assertLess(adv["age_s"], 0)
        # The hook's refresh check agrees: a future snapshot is stale.
        self.assertTrue(claude_hook._is_stale({"generated_at": future}, 60))
        self.assertFalse(claude_hook._is_stale({"generated_at": iso(utcnow())}, 60))

    def test_json_keys_and_no_identity(self):
        p = prov(plan="max", windows=[win(used_pct=92.0)], extras={"email": "me@example.com", "account_id": "acc_1"})
        adv = advise.advise(snap_of(p, cx(windows=[win()])), self.cfg, "claude")
        self.assertEqual(set(adv), ADVISE_KEYS)
        for v in adv["providers"].values():
            self.assertEqual(set(v), ADVISE_PROVIDER_KEYS)
        text = json.dumps(adv)
        for leak in ("example.com", "acc_1", "max"):
            self.assertNotIn(leak, text)

    def test_text_cleaned(self):
        p = prov(id="cla\x1b[2Jude", windows=[win(used_pct=92.0)])
        adv = advise.advise(snap_of(p, cx(windows=[win(used_pct=46.0)])), self.cfg, None)
        line = render.advise_text(adv)
        self.assertNotIn("\x1b", line)
        self.assertRegex(line, r"^prefer codex: cla\[2Jude session 92% low \(resets \d\d:\d\d\), codex 46%$")
        none = advise.advise(snap_of(prov(status="error")), self.cfg, None)
        self.assertEqual(render.advise_text(none), "no usable quota data: claude unknown")

    def test_local_route_matrix(self):
        snap = snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)]))
        for enabled in (False, True):
            cfg = {**self.cfg, "local": {**LOCAL_ON, "enabled": enabled}}
            for task in advise.TASKS:
                adv = advise.advise(snap, cfg, "claude", task=task)
                local = enabled and task != "other"
                self.assertEqual(adv["task"], task)
                self.assertEqual(adv["route"], "local" if local else "codex", (enabled, task))
                self.assertEqual((adv["prefer"], adv["switch"]), ("codex", True), (enabled, task))
                self.assertEqual(adv["local"], LOCAL_ON if enabled else {"enabled": False})
        # Only the listed tasks go local.
        cfg = {**self.cfg, "local": {**LOCAL_ON, "tasks": ["summarize"]}}
        self.assertEqual(advise.advise(snap, cfg, "claude", task="locate")["route"], "codex")
        self.assertEqual(advise.advise(snap, cfg, "claude", task="summarize")["route"], "local")
        # An unknown task is "other"; no usable engine still routes a local task locally.
        self.assertEqual(advise.advise(snap, cfg, "claude", task="build")["task"], "other")
        none = advise.advise(snap_of(prov(status="error")), cfg, None, task="summarize")
        self.assertEqual((none["prefer"], none["route"]), (None, "local"))

    def test_local_route_keeps_old_keys_and_values(self):
        snap = snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)]))
        old = advise.advise(snap, self.cfg, "claude")
        new = advise.advise(snap, {**self.cfg, "local": LOCAL_ON}, "claude", task="locate")
        self.assertEqual(set(old), ADVISE_KEYS)
        self.assertEqual((old["task"], old["route"], old["local"]), ("other", "codex", {"enabled": False}))
        self.assertEqual({k: old[k] for k in ADVISE_KEYS_V080 - {"age_s"}},
                         {k: new[k] for k in ADVISE_KEYS_V080 - {"age_s"}})

    def test_local_settings_checked_again(self):
        # A cfg dict built directly (not via config.load) is re-checked: unknown tasks are dropped,
        # and a bad model, provider or empty task list disables the route.
        cfg = {**self.cfg, "local": {**LOCAL_ON, "tasks": ["locate", "rm -rf"]}}
        local = advise.advise(snap_of(prov(windows=[win()])), cfg, None, task="locate")["local"]
        self.assertEqual(local["tasks"], ["locate"])
        for bad in ({**LOCAL_ON, "enabled": "yes"}, {**LOCAL_ON, "model": 5}, {**LOCAL_ON, "tasks": "locate"}, "x",
                    {**LOCAL_ON, "model": "m\x1b[2J"}, {**LOCAL_ON, "model": "m" * 65}, {**LOCAL_ON, "model": "-c"},
                    {**LOCAL_ON, "model": "--full-auto"}, {**LOCAL_ON, "model": ""}, {**LOCAL_ON, "provider": "openai"},
                    {**LOCAL_ON, "provider": None}, {**LOCAL_ON, "tasks": []}, {**LOCAL_ON, "tasks": ["rm -rf"]}):
            adv = advise.advise(snap_of(prov(windows=[win()])), {**self.cfg, "local": bad}, None, task="locate")
            self.assertEqual((adv["local"], adv["route"]), ({"enabled": False}, "claude"), bad)

    def test_local_text(self):
        snap = snap_of(prov(windows=[win(used_pct=10.0)]), cx(windows=[win(used_pct=46.0)]))
        cfg = {**self.cfg, "local": LOCAL_ON}
        self.assertEqual(render.advise_text(advise.advise(snap, cfg, "claude", task="summarize")),
                         "prefer claude: claude 10%, codex 46%; local: qwen3.5-9b-32k:latest for summarize")
        self.assertEqual(render.advise_text(advise.advise(snap, cfg, "claude")), "prefer claude: claude 10%, codex 46%")
        none = advise.advise(snap_of(prov(status="error")), cfg, None, task="locate")
        self.assertEqual(render.advise_text(none),
                         "no usable quota data: claude unknown; local: qwen3.5-9b-32k:latest for locate")


class AdviseCliTests(TempHome):
    """`ai-quota advise` is cache only: never a lock wait or a fetch; a stale cache only
    starts the detached background refresh."""
    run_cli = CliTests.run_cli

    def write_snap(self, snap):
        d = paths.ensure_private_dir(paths.cache_dir())
        (d / "last.json").write_text(json.dumps(snap))

    def run_advise(self, argv):
        out = io.StringIO()
        with mock.patch.object(cli.core, "collect") as col, mock.patch.object(cli.core, "_collect_locked") as locked, \
                mock.patch.object(cli.core, "_fetch_all") as fetch_all, \
                mock.patch.object(claude_hook.subprocess, "Popen") as self.popen, contextlib.redirect_stdout(out):
            rc = cli.main(argv)
        for m in (col, locked, fetch_all):
            m.assert_not_called()
        return rc, out.getvalue()

    def test_advise_json_and_exit_codes(self):
        self.write_snap(snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)])))
        rc, out = self.run_advise(["advise", "--json", "--current", "claude"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(out.strip().splitlines()), 1)
        adv = json.loads(out)
        self.assertEqual(set(adv), ADVISE_KEYS)
        self.assertEqual((adv["prefer"], adv["switch"], adv["current"]), ("codex", True, "claude"))
        self.popen.assert_not_called()  # fresh cache: no refresh
        rc, out = self.run_advise(["advise"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("prefer codex: "))
        self.write_snap(snap_of(prov(status="error"), cx(stale=True, windows=[win()])))
        rc, out = self.run_advise(["advise", "--json"])
        self.assertEqual(rc, 1)
        self.assertIsNone(json.loads(out)["prefer"])

    def test_advise_task_flag(self):
        self.write_snap(snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)])))
        rc, out = self.run_advise(["advise", "--json", "--current", "claude", "--task", "locate"])
        adv = json.loads(out)
        self.assertEqual((rc, adv["task"], adv["route"], adv["local"]), (0, "locate", "codex", {"enabled": False}))
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text('[local]\nenabled = true\n')
        rc, out = self.run_advise(["advise", "--json", "--current", "claude", "--task", "summarize"])
        adv = json.loads(out)
        self.assertEqual((rc, adv["route"], adv["prefer"], adv["switch"]), (0, "local", "codex", True))
        self.assertEqual(adv["local"]["model"], "qwen3.5-9b-32k:latest")
        rc, out = self.run_advise(["advise", "--json", "--current", "claude"])
        self.assertEqual((json.loads(out)["task"], json.loads(out)["route"]), ("other", "codex"))
        rc, out = self.run_advise(["advise", "--task", "locate"])
        self.assertTrue(out.rstrip().endswith("; local: qwen3.5-9b-32k:latest for locate"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["advise", "--task", "build"])
        self.assertEqual(cm.exception.code, 2)

    def test_stale_cache_never_fetches_and_starts_refresh(self):
        self.write_snap(snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)]),
                                generated_at=iso(utcnow() - timedelta(minutes=5))))  # > min_fetch_seconds 60
        rc, out = self.run_advise(["advise", "--json", "--current", "claude"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["prefer"], "codex")  # still answered from the cache (< 15 min)
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.args[0][-1], "json")

    def test_missing_cache_answers_unknown_and_starts_refresh(self):
        rc, out = self.run_advise(["advise", "--json", "--current", "claude"])
        self.assertEqual(rc, 1)
        self.assertEqual((json.loads(out)["prefer"], json.loads(out)["switch"]), (None, False))
        self.popen.assert_called_once()

    def test_refresh_failure_keeps_the_answer(self):
        self.write_snap(snap_of(prov(windows=[win(used_pct=92.0)]), cx(windows=[win(used_pct=46.0)]),
                                generated_at=iso(utcnow() - timedelta(minutes=5))))
        out = io.StringIO()
        with mock.patch.object(cli.claude_hook, "maybe_refresh", side_effect=PermissionError("sandbox")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["advise", "--json", "--current", "claude"]), 0)
        self.assertEqual(json.loads(out.getvalue())["prefer"], "codex")

    def test_advise_rejects_force(self):
        for argv in (["advise", "--force"], ["--force", "advise"], ["-f", "advise", "--json"],
                     ["advise", "--current", "gemini"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                self.run_cli(argv)
            self.assertEqual(cm.exception.code, 2, argv)


class AdviseContractTests(TempHome):
    """The real `ai-quota advise --json` (a subprocess of bin/ai-quota) against a copy of the
    rules agentic_base's advisor validates it with. A fresh cache and a long
    min_fetch_seconds mean no background refresh (and so no network) is started."""

    LAUNCHER = Path(__file__).resolve().parents[1] / "bin" / "ai-quota"

    @staticmethod
    def validate(stdout: str, rc: int, current: str) -> dict:
        """Copy of the consumer's checks: exit 0, the last stdout line is the JSON object,
        prefer in {claude, codex, null}, switch a bool, reason a str, and switch=true
        implies prefer is set and differs from current."""
        assert rc == 0, rc
        lines = stdout.strip().splitlines()
        assert lines, "no output"
        adv = json.loads(lines[-1])
        assert isinstance(adv, dict)
        assert adv.get("prefer") in ("claude", "codex", None), adv.get("prefer")
        assert isinstance(adv.get("switch"), bool)
        assert isinstance(adv.get("reason"), str)
        if adv["switch"]:
            assert adv["prefer"] is not None and adv["prefer"] != current
        return adv

    def run_real(self, snap, current):
        d = paths.ensure_private_dir(paths.cache_dir())
        (d / "last.json").write_text(json.dumps(snap))
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("[general]\nmin_fetch_seconds = 86400\n")
        env = {k: os.environ[k] for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "HOME")}
        env["PATH"] = os.environ.get("PATH", "")
        r = subprocess.run([sys.executable, "-I", str(self.LAUNCHER), "advise", "--json", "--current", current],
                           capture_output=True, text=True, env=env, timeout=20)
        self.assertFalse((d / claude_hook.REFRESH_STAMP).exists())  # no refresh was started
        return r

    def test_switch_and_stay_pass_the_consumer_rules(self):
        r = self.run_real(snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=30.0)])), "claude")
        adv = self.validate(r.stdout, r.returncode, "claude")
        self.assertEqual((adv["prefer"], adv["switch"]), ("codex", True))
        r = self.run_real(snap_of(prov(windows=[win(used_pct=10.0)]), cx(windows=[win(used_pct=30.0)])), "claude")
        adv = self.validate(r.stdout, r.returncode, "claude")
        self.assertEqual((adv["prefer"], adv["switch"]), ("claude", False))
        r = self.run_real(snap_of(prov(windows=[win(used_pct=10.0)]), cx(windows=[win(used_pct=97.0)])), "codex")
        self.assertEqual(self.validate(r.stdout, r.returncode, "codex")["prefer"], "claude")


class ClaudePreToolHookTests(TempHome):
    """`ai-quota hook claude-pretool`: cache only, a note only on switch, always exit 0."""

    def write_snap(self, snap):
        d = paths.ensure_private_dir(paths.cache_dir())
        (d / "last.json").write_text(json.dumps(snap))

    def run_hook(self, stdin=b'{"tool_name":"Agent","tool_input":{"prompt":"x"}}', argv=("hook", "claude-pretool"),
                 popen_error=None):
        out, err = io.StringIO(), io.StringIO()
        fake_in = io.TextIOWrapper(io.BytesIO(stdin))
        # Popen is always mocked: a real background refresh would fetch from the network.
        with mock.patch.object(sys, "stdin", fake_in), mock.patch.object(cli.core, "collect") as col, \
                mock.patch.object(claude_hook.subprocess, "Popen", side_effect=popen_error) as self.popen, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        col.assert_not_called()  # never a lock or a fetch in the hook process
        return rc, out.getvalue()

    def test_switch_prints_additional_context_only(self):
        self.write_snap(snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=40.0)])))
        rc, out = self.run_hook()
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(set(data), {"hookSpecificOutput"})
        hso = data["hookSpecificOutput"]
        self.assertEqual(set(hso), {"hookEventName", "additionalContext"})
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertIn("codex", hso["additionalContext"])
        self.assertIn("claude session 95%", hso["additionalContext"])
        self.assertNotIn("permissionDecision", out)

    def test_no_switch_is_silent(self):
        for snap in (snap_of(prov(windows=[win(used_pct=40.0)]), cx(windows=[win(used_pct=95.0)])),
                     snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=95.0)])),
                     snap_of(prov(windows=[win(used_pct=95.0)]), cx(status="error", error="x")),
                     # older than 15 min: unknown, no switch
                     snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=5.0)]),
                             generated_at=iso(utcnow() - timedelta(hours=1)))):
            self.write_snap(snap)
            self.assertEqual(self.run_hook(), (0, ""))

    def test_errors_are_silent_exit_0(self):
        self.assertEqual(self.run_hook(), (0, ""))  # no cache
        d = paths.ensure_private_dir(paths.cache_dir())
        (d / "last.json").write_text("not json")
        self.assertEqual(self.run_hook(), (0, ""))
        self.write_snap(snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=40.0)])))
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("this is = = not toml")
        self.assertEqual(self.run_hook(), (0, ""))
        config.path().unlink()
        with mock.patch.object(cli.advise, "advise", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_hook(), (0, ""))
        self.assertEqual(self.run_hook(argv=("hook", "other")), (0, ""))
        self.assertEqual(self.run_hook(argv=("hook",)), (0, ""))
        self.assertEqual(self.run_hook(stdin=b"\xff" * (3 << 20)), self.run_hook())  # big / binary stdin

    SWITCH = staticmethod(lambda **kw: snap_of(prov(windows=[win(used_pct=95.0)]), cx(windows=[win(used_pct=40.0)]),
                                               **kw))

    def test_stale_cache_starts_one_detached_refresh(self):
        self.write_snap(self.SWITCH(generated_at=iso(utcnow() - timedelta(minutes=5))))  # > min_fetch_seconds 60
        rc, out = self.run_hook()
        self.assertEqual(rc, 0)
        self.assertIn("additionalContext", out)  # still answered from the cache
        self.popen.assert_called_once()
        args, kw = self.popen.call_args
        self.assertEqual(args[0], [sys.executable, "-I", str(claude_hook._launcher()), "json"])
        self.assertTrue(claude_hook._launcher().is_file())
        self.assertEqual(kw["stdin"], claude_hook.subprocess.DEVNULL)
        self.assertEqual(kw["stdout"], claude_hook.subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], claude_hook.subprocess.DEVNULL)
        self.assertTrue(kw["start_new_session"])
        self.assertTrue(kw["close_fds"])
        self.assertNotIn("shell", kw)
        self.assertEqual(kw["cwd"], str(self.base / "home"))
        self.assertTrue(set(kw["env"]) <= set(claude_hook._ENV_KEEP) | {k for k in kw["env"] if k.startswith("XDG_")})
        self.assertEqual(kw["env"]["XDG_CACHE_HOME"], str(self.base / "cache"))
        stamp = paths.cache_dir() / claude_hook.REFRESH_STAMP
        self.assertEqual(stamp.stat().st_mode & 0o777, 0o600)
        self.assertEqual(stamp.stat().st_size, 0)
        # A burst of spawns right after: debounced by the stamp.
        self.run_hook()
        self.popen.assert_not_called()

    def test_refresh_env_keeps_proxy_and_ca_vars_only(self):
        extra = {"HTTPS_PROXY": "http://proxy:3128", "https_proxy": "http://p:1", "HTTP_PROXY": "http://proxy:3128",
                 "http_proxy": "http://p:2", "NO_PROXY": "localhost", "no_proxy": "127.0.0.1",
                 "SSL_CERT_FILE": "/etc/ca.pem", "SSL_CERT_DIR": "/etc/certs", "AWS_SECRET_ACCESS_KEY": "nope",
                 "ANTHROPIC_API_KEY": "nope", "PYTHONPATH": "/evil"}
        with mock.patch.dict(os.environ, extra):
            self.run_hook()
        env = self.popen.call_args.kwargs["env"]
        for k, v in extra.items():
            if v == "nope" or k == "PYTHONPATH":
                self.assertNotIn(k, env)
            else:
                self.assertEqual(env[k], v, k)

    def test_force_before_or_after_hook_is_the_same_hook(self):
        self.write_snap(self.SWITCH())
        plain = self.run_hook()
        self.assertIn("additionalContext", plain[1])
        for argv in (("--force", "hook", "claude-pretool"), ("-f", "hook", "claude-pretool"),
                     ("hook", "claude-pretool", "--force")):
            self.assertEqual(self.run_hook(argv=argv), plain, argv)
        self.assertEqual(self.run_hook(argv=("--force", "hook", "other")), (0, ""))

    def test_note_is_for_the_next_delegation_and_asks_before_build(self):
        adv = {"switch": True, "prefer": "codex", "reason": "claude session 95% low, codex 40%"}
        note = claude_hook.pretool_output(adv)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("without asking", note)
        self.assertIn("This call proceeds as is", note)
        self.assertIn("read-only", note)
        self.assertIn("ask the user before sending build/write work to codex", note)
        self.assertNotIn("workspace-write", note)
        self.assertIn("claude session 95% low", note)
        # A long reason is cut, the guidance never is.
        long = claude_hook.pretool_output({**adv, "reason": "x" * 1000})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("ask the user before sending build/write work", long)

    def test_missing_cache_starts_refresh(self):
        self.assertEqual(self.run_hook(), (0, ""))
        self.popen.assert_called_once()

    def test_fresh_cache_does_not_refresh(self):
        self.write_snap(self.SWITCH())
        rc, out = self.run_hook()
        self.assertIn("additionalContext", out)
        self.popen.assert_not_called()

    def test_running_fetch_does_not_refresh(self):
        self.write_snap(self.SWITCH(generated_at=iso(utcnow() - timedelta(minutes=5))))
        d = paths.ensure_private_dir(paths.cache_dir())
        fd = os.open(d / "fetch.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_hook()
            self.popen.assert_not_called()
        finally:
            os.close(fd)
        self.run_hook()  # lock released: the probe never kept it
        self.popen.assert_called_once()

    def test_recent_stamp_debounces_and_old_one_does_not(self):
        self.write_snap(self.SWITCH(generated_at=iso(utcnow() - timedelta(minutes=5))))
        stamp = paths.ensure_private_dir(paths.cache_dir()) / claude_hook.REFRESH_STAMP
        stamp.touch(mode=0o600)
        self.run_hook()
        self.popen.assert_not_called()
        old = time.time() - 120
        os.utime(stamp, (old, old))
        self.run_hook()
        self.popen.assert_called_once()

    def test_min_fetch_zero_is_always_stale_but_debounced(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("[general]\nmin_fetch_seconds = 0\n")
        self.write_snap(self.SWITCH())
        self.run_hook()
        self.popen.assert_called_once()
        self.run_hook()
        self.popen.assert_not_called()

    def test_popen_failure_is_silent(self):
        self.write_snap(self.SWITCH(generated_at=iso(utcnow() - timedelta(minutes=5))))
        rc, out = self.run_hook(popen_error=OSError("no exec"))
        self.assertEqual(rc, 0)
        self.assertIn("additionalContext", out)

    def test_bad_config_does_not_refresh(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text("this is = = not toml")
        self.assertEqual(self.run_hook(), (0, ""))
        self.popen.assert_not_called()

    def test_output_has_no_permission_decision(self):
        adv = {"switch": True, "prefer": "codex\x1b[2J", "reason": "claude session 99% low\n" + "x" * 1000}
        out = claude_hook.pretool_output(adv)
        self.assertEqual(set(out["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        note = out["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(note), claude_hook.MAX_CONTEXT)
        self.assertNotIn("\x1b", note)
        self.assertNotIn("\n", note)
        for adv in ({"switch": False, "prefer": "codex"}, {"switch": True, "prefer": None}, {}, {"switch": "yes"}):
            self.assertIsNone(claude_hook.pretool_output(adv))


class ClaudeSettingsTests(TempHome):
    """`ai-quota setup claude-hook --add|--remove` edits ~/.claude/settings.json safely."""

    def setUp(self):
        super().setUp()
        self.home = self.base / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.path = self.home / ".claude/settings.json"
        self.cmd = claude_hook.command_for(self.home)

    def setup_cli(self, flag):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["setup", "claude-hook", flag])
        return rc, out.getvalue() + err.getvalue()

    def backups(self):
        return sorted(p.name for p in self.path.parent.iterdir() if ".ai-quota-backup-" in p.name)

    def ours(self, data):
        return [h for e in data.get("hooks", {}).get("PreToolUse", []) for h in e["hooks"]
                if h.get("command") == self.cmd]

    def test_add_remove_idempotent_and_preserving(self):
        original = {"model": "opus", "permissions": {"allow": ["Bash(ls)"]},
                    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}],
                              "Stop": [{"hooks": [{"type": "command", "command": "y"}]}]}}
        self.path.write_text(json.dumps(original))
        self.path.chmod(0o640)
        self.assertEqual(self.setup_cli("--add")[0], 0)
        self.assertEqual(self.setup_cli("--add")[0], 0)
        data = json.loads(self.path.read_text())
        self.assertEqual(len(self.ours(data)), 1)
        entry = data["hooks"]["PreToolUse"][-1]
        self.assertEqual(entry["matcher"], "Agent|Task")
        self.assertEqual(entry["hooks"], [{"type": "command", "command": self.cmd, "timeout": 10}])
        self.assertTrue(self.cmd.endswith("/.local/bin/ai-quota hook claude-pretool"))
        self.assertEqual({k: data[k] for k in ("model", "permissions")},
                         {k: original[k] for k in ("model", "permissions")})
        self.assertEqual(data["hooks"]["Stop"], original["hooks"]["Stop"])
        self.assertEqual(data["hooks"]["PreToolUse"][0], original["hooks"]["PreToolUse"][0])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads((self.path.parent / backups[0]).read_text()), original)
        self.assertEqual(self.setup_cli("--remove")[0], 0)
        self.assertEqual(self.setup_cli("--remove")[0], 0)
        self.assertEqual(json.loads(self.path.read_text()), original)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.backups(), backups)  # the backup is made once
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), sorted(["settings.json", *backups]))

    def test_remove_keeps_other_hooks_in_a_shared_entry_and_cleans_empty(self):
        self.path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Agent|Task", "hooks": [
            {"type": "command", "command": self.cmd}, {"type": "command", "command": "mine"}]}]}}))
        self.assertEqual(self.setup_cli("--remove")[0], 0)
        self.assertEqual(json.loads(self.path.read_text())["hooks"]["PreToolUse"][0]["hooks"],
                         [{"type": "command", "command": "mine"}])
        self.path.write_text(json.dumps({"a": 1}))
        self.assertEqual(self.setup_cli("--add")[0], 0)
        self.assertEqual(self.setup_cli("--remove")[0], 0)
        self.assertEqual(json.loads(self.path.read_text()), {"a": 1})

    def test_missing_file_created_private(self):
        self.assertEqual(self.setup_cli("--remove")[0], 0)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.setup_cli("--add")[0], 0)
        self.assertEqual(len(self.ours(json.loads(self.path.read_text()))), 1)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.backups(), [])

    def test_refuses_invalid_or_unsafe(self):
        for text in ("{not json", "[1, 2]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}', '"x"'):
            self.path.write_text(text)
            for flag in ("--add", "--remove"):
                rc, msg = self.setup_cli(flag)
                if flag == "--remove" and text == '{"hooks": []}':
                    self.assertEqual(rc, 1, (text, flag))
                self.assertEqual(self.path.read_text(), text, (text, flag))
            self.assertEqual(self.setup_cli("--add")[0], 1, text)
            self.assertIn("left unchanged", self.setup_cli("--add")[1])
        self.assertEqual(self.backups(), [])
        self.path.unlink()
        real = self.base / "dotfiles-settings.json"
        real.write_text("{}")
        self.path.symlink_to(real)
        self.assertEqual(self.setup_cli("--add")[0], 1)
        self.assertEqual(real.read_text(), "{}")
        self.assertTrue(self.path.is_symlink())
        self.path.unlink()
        (self.home / ".claude").rmdir()
        rc, msg = self.setup_cli("--add")
        self.assertEqual(rc, 1)
        self.assertIn("is Claude Code installed", msg)

    def test_fifo_refused_without_blocking(self):
        os.mkfifo(self.path)
        for flag in ("--add", "--remove"):
            rc, msg = self.setup_cli(flag)
            self.assertEqual(rc, 1, flag)
            self.assertIn("not a regular file", msg)
        self.assertEqual(self.backups(), [])

    def test_changed_between_read_and_write_is_refused(self):
        self.path.write_text('{"model": "opus"}')
        real_mkstemp = claude_hook.tempfile.mkstemp

        def racing_mkstemp(*a, **kw):
            # Another editor replaces settings.json while we prepare ours.
            other = self.path.with_name("other.json")
            other.write_text('{"model": "sonnet"}')
            os.replace(other, self.path)
            return real_mkstemp(*a, **kw)

        with mock.patch.object(claude_hook.tempfile, "mkstemp", side_effect=racing_mkstemp):
            rc, msg = self.setup_cli("--add")
        self.assertEqual(rc, 1)
        self.assertIn("changed while we were editing", msg)
        self.assertEqual(json.loads(self.path.read_text()), {"model": "sonnet"})  # theirs kept
        self.assertFalse([p for p in self.path.parent.iterdir() if p.name.startswith(".settings.json.")])
        # The backup holds the bytes we read, not the file as it is now.
        self.assertEqual([(self.path.parent / b).read_text() for b in self.backups()], ['{"model": "opus"}'])

    def test_created_meanwhile_is_refused(self):
        real_mkstemp = claude_hook.tempfile.mkstemp

        def racing_mkstemp(*a, **kw):
            self.path.write_text('{"x": 1}')
            return real_mkstemp(*a, **kw)

        with mock.patch.object(claude_hook.tempfile, "mkstemp", side_effect=racing_mkstemp):
            self.assertEqual(self.setup_cli("--add")[0], 1)
        self.assertEqual(json.loads(self.path.read_text()), {"x": 1})

    def test_backup_comes_from_the_bytes_read(self):
        self.path.write_bytes(b'{"a": 1}')
        with mock.patch("builtins.open", side_effect=AssertionError("settings.json re-opened")):
            self.assertEqual(self.setup_cli("--add")[0], 0)
        self.assertEqual([(self.path.parent / b).read_bytes() for b in self.backups()], [b'{"a": 1}'])

    def test_add_and_remove_flags_required(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.main(["setup", "claude-hook"])
        self.assertEqual(cm.exception.code, 2)


class ConfigTests(TempHome):
    def test_bad_types_fall_back(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text(
            '[general]\nrefresh_seconds = "abc"\nnotify_pcts = "x"\npace_alerts = "yes"\nwarn_pct = 50\n'
            'history_days = -3\nmin_fetch_seconds = 30.0\n'
            '[claude]\ncredentials = 5\nenabled = 1\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cfg = config.load()
        g, d = cfg["general"], config.DEFAULTS["general"]
        for key in ("refresh_seconds", "notify_pcts", "pace_alerts", "history_days"):
            self.assertEqual(g[key], d[key], key)
        self.assertEqual(g["warn_pct"], 50)
        self.assertEqual(g["min_fetch_seconds"], 30)
        self.assertEqual(cfg["claude"]["credentials"], config.DEFAULTS["claude"]["credentials"])
        self.assertIs(cfg["claude"]["enabled"], True)
        self.assertIn("refresh_seconds", err.getvalue())


class NewConfigTests(TempHome):
    def test_defaults(self):
        cfg = config.load()
        self.assertIs(cfg["general"]["remind_unused"], True)
        self.assertEqual(cfg["general"]["remind_hours"], 12)
        self.assertEqual(cfg["general"]["remind_max_used_pct"], 50)
        self.assertEqual(cfg["breakdown"], {"enabled": True, "claude_logs": "~/.claude/projects",
                                            "codex_logs": "~/.codex/sessions"})

    def test_bad_values_fall_back(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text('[general]\nremind_hours = 100\nremind_max_used_pct = -1\nremind_unused = 1\n'
                                 '[breakdown]\nclaude_logs = "relative/dir"\ncodex_logs = 3\nenabled = "no"\n')
        with contextlib.redirect_stderr(io.StringIO()):
            cfg = config.load()
        self.assertEqual({k: cfg["general"][k] for k in ("remind_hours", "remind_max_used_pct", "remind_unused")},
                         {"remind_hours": 12, "remind_max_used_pct": 50, "remind_unused": True})
        self.assertEqual(cfg["breakdown"], config.DEFAULTS["breakdown"])

    def test_local_defaults_off_and_not_editable(self):
        cfg = config.load()
        self.assertEqual(cfg["local"], {"enabled": False, "provider": "ollama", "model": "qwen3.5-9b-32k:latest",
                                        "tasks": ["summarize", "locate"]})
        self.assertNotIn("local", config.EDITABLE)
        with self.assertRaises(ValueError):
            config.parse_value("local.enabled", "true")

    def test_local_valid_values(self):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text('[local]\nenabled = true\nmodel = "llama3.1:8b"\ntasks = ["locate", "locate"]\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cfg = config.load()
        self.assertEqual(cfg["local"], {"enabled": True, "provider": "ollama", "model": "llama3.1:8b",
                                        "tasks": ["locate"]})
        self.assertEqual(err.getvalue(), "")

    def test_local_bad_values_disable_it(self):
        paths.ensure_private_dir(paths.config_dir())
        for bad in ('provider = "openai"', 'model = "x y"', 'model = "a\\nb"', f'model = "{"m" * 65}"', "model = 3",
                    'model = "-c"', 'model = "--full-auto"', 'model = ".hidden"', 'model = ""',
                    'tasks = ["summarize", "review"]', 'tasks = "locate"', "tasks = [1]", "tasks = []",
                    'taks = ["locate"]', 'modle = "llama3.1:8b"', 'credentials = "/tmp/x"'):
            config.path().write_text(f"[local]\nenabled = true\n{bad}\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                cfg = config.load()
            self.assertIs(cfg["local"]["enabled"], False, bad)
            self.assertIn("[local]", err.getvalue(), bad)
            self.assertIn("disabled", err.getvalue(), bad)
        config.path().write_text('[local]\nenabled = "yes"\n')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIs(config.load()["local"]["enabled"], False)

    def test_local_unknown_key_and_empty_tasks_warn_when_off(self):
        # With enabled = false they still warn (and are not stored), but there is nothing to disable.
        paths.ensure_private_dir(paths.config_dir())
        for bad, msg in (('modle = "llama3.1:8b"', "unknown key 'modle'"), ("tasks = []", "must not be empty")):
            config.path().write_text(f"[local]\n{bad}\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                cfg = config.load()
            self.assertIn(msg, err.getvalue(), bad)
            self.assertNotIn("modle", cfg["local"])
            self.assertEqual(cfg["local"]["tasks"], ["summarize", "locate"])
            self.assertIs(cfg["local"]["enabled"], False)

    def test_remind_in_snapshot(self):
        reset = iso(utcnow() + timedelta(hours=6))

        def fetch(_cfg):
            r = ProviderResult(id="codex", name="Codex", fetched_at=iso(utcnow()))
            r.windows = [Window(id="weekly", label="7d", used_pct=30, resets_at=reset, window_seconds=7 * 86400)]
            return r
        with mock.patch.dict(core.PROVIDERS, {"codex": mock.Mock(fetch=fetch, NAME="Codex")}, clear=True):
            snap = core.collect(config.load(), force=True)
        self.assertIs(snap["settings"]["remind_unused"], True)
        self.assertEqual(snap["settings"]["panel_style"], "percent")
        self.assertEqual(snap["providers"][0]["windows"][0]["remind"]["unused_pct"], 70.0)
        self.assertIn("70% unused, resets in", render.pretty(snap, color=False))


class ModelTests(unittest.TestCase):
    def test_round_minute(self):
        t = datetime(2030, 1, 1, 4, 59, 31, 5, tzinfo=timezone.utc)
        self.assertEqual(round_minute(t), datetime(2030, 1, 1, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(round_minute(t.replace(second=29)), datetime(2030, 1, 1, 4, 59, tzinfo=timezone.utc))
        self.assertIsNone(round_minute(None))


if __name__ == "__main__":
    unittest.main()
