"""alerts.py: the macOS port of extension.js _handleAlerts (parity table),
state pruning, and osascript delivery (argv only, never a real notification)."""

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import alerts, paths  # noqa: E402
from ai_quota.model import iso, utcnow  # noqa: E402

NOW_MS = time.time() * 1000
RESET = iso(utcnow() + timedelta(hours=2))
WEEK_RESET = iso(utcnow() + timedelta(hours=8))


def w(**kw):
    d = {"id": "session", "label": "5h", "used_pct": 10.0, "resets_at": RESET, "pace": None, "remind": None}
    d.update(kw)
    return d


def p(*windows, **kw):
    d = {"id": "claude", "name": "Claude", "status": "ok", "stale": False, "windows": list(windows)}
    d.update(kw)
    return d


def snap(*providers, **settings):
    s = {"notify_pcts": [75, 90, 100], "crit_pct": 90, "pace_alerts": True, "remind_unused": True,
         "weekly_report": True}
    s.update(settings)
    return {"providers": list(providers), "settings": s}


def report(**kw):
    r = {"id": "claude:weekly:x", "final_pct": 64.0, "end": iso(utcnow() - timedelta(days=1)),
         "peak_day": {"day": "Thu", "rise": 20.0}, "hit_limit": False, "vs_prev": 8.0}
    r.update(kw)
    return r


def titles(alist):
    return [t for t, _ in alist]


class ParityTests(unittest.TestCase):
    """One row per rule of extension.js _handleAlerts."""

    def test_table(self):
        will = {"status": "will_run_out", "eta_full": iso(utcnow() + timedelta(minutes=30))}
        remind = {"unused_pct": 70.0, "hours_left": 8.0}
        rows = [
            # (name, prev, snapshot, expected titles)
            ("below every threshold", None, snap(p(w(used_pct=50))), []),
            ("crosses 75", None, snap(p(w(used_pct=80))), ["Claude 5h: 80% used"]),
            ("crosses 90 and 75 at once: one alert", None, snap(p(w(used_pct=95))), ["Claude 5h: 95% used"]),
            ("pace warning below thresholds", None, snap(p(w(used_pct=40, pace=will))),
             ["Claude 5h: on pace to run out"]),
            ("pace alerts off", None, snap(p(w(used_pct=40, pace=will)), pace_alerts=False), []),
            ("threshold wins over pace", None, snap(p(w(used_pct=80, pace=will))), ["Claude 5h: 80% used"]),
            ("unused reminder, weekly only", None,
             snap(p(w(id="weekly", label="7d", resets_at=WEEK_RESET, used_pct=30, remind=remind))),
             ["Claude 7d: 70% unused, resets in "]),
            ("reminder off", None,
             snap(p(w(id="weekly", label="7d", used_pct=30, remind=remind)), remind_unused=False), []),
            ("reminder ignored on the 5h window", None, snap(p(w(used_pct=30, remind=remind))), []),
            ("critical window reset",
             snap(p(w(used_pct=95, resets_at=iso(utcnow() - timedelta(minutes=1))))),
             snap(p(w(used_pct=3))), ["Claude 5h limit reset"]),
            ("reset of a non-critical window is quiet",
             snap(p(w(used_pct=50, resets_at=iso(utcnow() - timedelta(minutes=1))))),
             snap(p(w(used_pct=3))), []),
            ("stale provider: no window alerts", None, snap(p(w(used_pct=99), stale=True)), []),
            ("weekly report", None, snap(p(last_report=report())),
             ["Claude last week: 64% used, busiest Thu"]),
            ("weekly report off", None, snap(p(last_report=report()), weekly_report=False), []),
            ("old report is not last week", None,
             snap(p(last_report=report(end=iso(utcnow() - timedelta(days=9))))), []),
            ("custom thresholds", None, snap(p(w(used_pct=55)), notify_pcts=[50]), ["Claude 5h: 55% used"]),
        ]
        # Expected titles are prefixes (countdowns tick).
        for name, prev, s, expected in rows:
            with self.subTest(name):
                got = titles(alerts.check(prev, s, {}, NOW_MS))
                self.assertEqual(len(got), len(expected), got)
                for title, want in zip(got, expected):
                    self.assertTrue(title.startswith(want), (title, want))

    def test_each_alert_fires_once(self):
        state = {}
        will = {"status": "will_run_out", "eta_full": iso(utcnow() + timedelta(minutes=30))}
        s = snap(p(w(used_pct=80), w(id="weekly", label="7d", used_pct=20, pace=will,
                                     remind={"unused_pct": 80.0}), last_report=report()))
        first = alerts.check(None, s, state, NOW_MS)
        self.assertEqual(len(first), 4)  # 5h threshold, weekly pace, weekly reminder, report
        self.assertEqual(alerts.check(s, s, state, NOW_MS + 1000), [])
        s["providers"][0]["windows"][0]["used_pct"] = 92
        self.assertEqual(titles(alerts.check(s, s, state, NOW_MS + 2000)), ["Claude 5h: 92% used"])

    def test_report_recorded_while_switched_off(self):
        state = {}
        alerts.check(None, snap(p(last_report=report()), weekly_report=False), state, NOW_MS)
        self.assertIn("report:claude:weekly:x", state)
        self.assertEqual(alerts.check(None, snap(p(last_report=report())), state, NOW_MS), [])

    def test_threshold_body_without_reset_time(self):
        out = alerts.check(None, snap(p(w(used_pct=80, resets_at=None))), {}, NOW_MS)
        self.assertEqual(out, [("Claude 5h: 80% used", "Reset time unknown.")])
        out = alerts.check(None, snap(p(w(used_pct=80))), {}, NOW_MS)
        self.assertTrue(out[0][1].startswith("Resets "))
        self.assertNotIn("?", out[0][1])

    def test_round_half_up_like_math_round(self):
        self.assertEqual(titles(alerts.check(None, snap(p(w(used_pct=82.5))), {}, NOW_MS)), ["Claude 5h: 83% used"])

    def test_failed_delivery_is_retried(self):
        state = {}
        s = snap(p(w(used_pct=80), last_report=report()))
        alerts.check(None, s, state, NOW_MS, send=lambda t, b: False)
        self.assertEqual(len(titles(alerts.check(None, s, state, NOW_MS, send=lambda t, b: True))), 2)
        self.assertEqual(alerts.check(None, s, state, NOW_MS, send=lambda t, b: True), [])

    def test_text_is_cleaned(self):
        out = alerts.check(None, snap(p(w(used_pct=80, label="5h\x1b[2J"), name="Cl\naude\x07")), {}, NOW_MS)
        self.assertEqual(titles(out), ["Claude 5h[2J: 80% used"])


class PruneTests(unittest.TestCase):
    def test_pruning(self):
        past = iso(utcnow() - timedelta(hours=1))
        future = iso(utcnow() + timedelta(hours=5))
        old = NOW_MS - 9 * 86400e3
        state = {
            f"claude:session:{past}": {"level": 75, "resets_at": past, "seen": NOW_MS},       # ended
            f"codex:session:{future}": {"level": 75, "resets_at": future, "seen": NOW_MS},    # provider away
            "claude:weekly:None": {"level": 0, "resets_at": None, "seen": old},              # no reset, old
            "claude:weekly:junk": "not a dict",                                               # legacy junk
            "report:old": {"seen": old, "report": True},
            "report:recent": {"seen": NOW_MS, "report": True},
        }
        alerts.check(None, snap(p(w(used_pct=10))), state, NOW_MS)
        self.assertEqual(sorted(state), sorted([f"codex:session:{future}", "report:recent",
                                                f"claude:session:{RESET}"]))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(base / "cache"), "HOME": str(base / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_run_saves_private_state_and_dedups(self):
        s = snap(p(w(used_pct=80)))
        with mock.patch.object(alerts, "deliver", return_value=True) as d:
            self.assertEqual(alerts.run(s), 1)
            self.assertEqual(alerts.run(s), 0)
        d.assert_called_once()
        f = paths.cache_dir() / "notified-cli.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        data = json.loads(f.read_text())
        self.assertEqual(set(data), {"notified", "prev"})
        self.assertNotIn("Claude", json.dumps(data["prev"]))  # ids and numbers only

    def test_corrupt_state_file_is_ignored(self):
        paths.ensure_private_dir(paths.cache_dir())
        f = paths.cache_dir() / "notified-cli.json"
        for text in ("not json{", "[1, 2]", '{"notified": [], "prev": "x"}', ""):
            f.write_text(text)
            with mock.patch.object(alerts, "deliver", return_value=True) as d:
                self.assertEqual(alerts.run(snap(p(w(used_pct=80)))), 1, text)
            d.assert_called_once()
            self.assertEqual(set(json.loads(f.read_text())), {"notified", "prev"})

    def test_skips_while_another_run_holds_the_lock(self):
        import fcntl
        paths.ensure_private_dir(paths.cache_dir())
        fd = os.open(paths.cache_dir() / "notify.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with mock.patch.object(alerts, "deliver", return_value=True) as d:
                self.assertEqual(alerts.run(snap(p(w(used_pct=80)))), 0)
            d.assert_not_called()
        finally:
            os.close(fd)
        self.assertFalse((paths.cache_dir() / "notified-cli.json").exists())

    def test_failed_delivery_not_recorded(self):
        s = snap(p(w(used_pct=80)))
        with mock.patch.object(alerts, "deliver", return_value=False):
            self.assertEqual(alerts.run(s), 0)
        with mock.patch.object(alerts, "deliver", return_value=True) as d:
            self.assertEqual(alerts.run(s), 1)
        d.assert_called_once()

    def test_reset_alert_uses_saved_previous_snapshot(self):
        before = snap(p(w(used_pct=95, resets_at=iso(utcnow() - timedelta(minutes=1)))))
        with mock.patch.object(alerts, "deliver", return_value=True) as d:
            alerts.run(before)
            d.reset_mock()
            alerts.run(snap(p(w(used_pct=2))))
        self.assertEqual([c.args[0] for c in d.call_args_list], ["Claude 5h limit reset"])


class DeliverTests(unittest.TestCase):
    def test_osascript_argv_only(self):
        title = 'x" & (do shell script "touch /tmp/pwned") & "'
        body = "-e\nend run"
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(alerts.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(alerts.deliver(title, body))
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "/usr/bin/osascript")
        script = [argv[i + 1] for i, a in enumerate(argv[:-3]) if a == "-e"]
        self.assertEqual(tuple(script), alerts.APPLESCRIPT)
        self.assertEqual(argv[-3:], ["ai-quota", title, "-eend run"])
        self.assertFalse(any("touch" in line for line in script))
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_not_on_linux(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(alerts.subprocess, "run") as run:
            self.assertFalse(alerts.deliver("t", "b"))
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
