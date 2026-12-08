"""Weekly report (report.py) and its wiring into collect, the snapshot and the
CLI. Temp HOME / XDG dirs and fake data only; no network."""

import contextlib
import io
import json
import os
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

from ai_credits import cli, config, core, paths, render, report  # noqa: E402
from ai_credits.model import ProviderResult, Window, iso, utcnow  # noqa: E402

WEEK = 7 * 86400
# Thursday 2030-01-03 12:00 UTC: the ended instance runs Thu 2029-12-27 12:00 -> Thu 2030-01-03 12:00.
END = datetime(2030, 1, 3, 12, 0, tzinfo=timezone.utc)
START = END - timedelta(seconds=WEEK)
NOW = END + timedelta(hours=1)
MON = START + timedelta(days=4)  # Mon 2029-12-31 12:00 UTC


def hrow(t, u, r=END, pid="claude", wid="weekly"):
    return {"t": iso(t), "p": pid, "w": wid, "u": u, "r": iso(r)}


def strict_json(text):
    def bad(c):
        raise ValueError(c)
    return json.loads(text, parse_constant=bad)


class ReportHome(unittest.TestCase):
    TZ = "UTC"  # weekday names are local

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "HOME": str(self.base / "home"),
            "TZ": self.TZ,
        })
        self.env.start()
        time.tzset()

    def tearDown(self):
        self.env.stop()
        time.tzset()
        self.tmp.cleanup()

    def rows(self):
        """The previous instance (ended at START, 80%), then this one:
        Fri 10, Sat 15 (long gaps: no weekday), Mon +30 in close readings,
        Wed +19 -> 64% at the end."""
        return [hrow(START - timedelta(days=2), 50.0, r=START), hrow(START - timedelta(hours=5), 80.0, r=START),
                hrow(START + timedelta(days=1), 10.0), hrow(START + timedelta(days=1, hours=3), 10.0),
                hrow(START + timedelta(days=2), 15.0),
                hrow(MON - timedelta(hours=2), 15.0), hrow(MON - timedelta(minutes=10), 15.0),
                hrow(MON + timedelta(minutes=10), 40.0), hrow(MON + timedelta(hours=1), 45.0),
                hrow(START + timedelta(days=6, hours=-2), 45.0), hrow(START + timedelta(days=6), 64.0)]

    def index(self):
        m = int(MON.timestamp() // 60)
        return {"claude": {"f": {"events": [[m, "alpha", "opus", 300.0, ""], [m, "beta", "sonnet", 100.0, ""],
                                            [m - 20000, "old", "opus", 999.0, ""]], "meter": []}}}

    def write_reports(self, text):
        f = paths.state_dir() / "reports.jsonl"
        paths.ensure_private_dir(f.parent)
        f.write_text(text)
        return f


class BuildTests(ReportHome):
    def test_build_contents(self):
        r = report.build(self.rows(), self.index(), "claude", iso(END), WEEK, now=NOW)
        self.assertEqual(r["id"], f"claude:{iso(END)}")
        self.assertEqual((r["start"], r["end"]), (iso(START), iso(END)))
        self.assertEqual(r["final_pct"], 64.0)
        self.assertEqual(r["peak_day"], {"day": "Mon", "rise": 30.0})
        self.assertFalse(r["hit_limit"])
        self.assertIsNone(r["days_to_limit"])
        self.assertIsNone(r["vs_prev"])
        self.assertEqual([(t["project"], t["share_pct"]) for t in r["top"]], [("alpha", 75.0), ("beta", 25.0)])
        # Only the rise across the local turn (readings 20 min apart) is logged.
        self.assertEqual(r["coverage"], {"logged_pct": 25.0, "unlogged_pct": 39.0, "unattributed_pct": 0.0,
                                         "approx": False})
        self.assertEqual(report._clean(r), r)

    def test_long_gap_rise_gets_no_weekday(self):
        # The reviewer's sim2: Fri 10% then Wed 64%, nothing between: Wed did not use 54%.
        rows = [hrow(START + timedelta(days=1), 10.0), hrow(START + timedelta(days=6), 64.0)]
        r = report.build(rows, {}, "claude", iso(END), WEEK, now=NOW)
        self.assertIsNone(r["peak_day"])
        self.assertEqual(render.report_text(r, "Claude").splitlines()[1], "  didn't hit the limit")
        rows = [hrow(START + timedelta(hours=2), 33.0), hrow(START + timedelta(hours=3), 33.0)]
        self.assertEqual(report.build(rows, {}, "claude", iso(END), WEEK, now=NOW)["peak_day"],
                         {"day": "Thu", "rise": 33.0})

    def test_hit_limit_and_vs_prev(self):
        rows = self.rows() + [hrow(START + timedelta(days=6, hours=12), 100.0)]
        r = report.build(rows, {}, "claude", iso(END), WEEK, prev={"final_pct": 70.0, "end": iso(START)}, now=NOW)
        self.assertTrue(r["hit_limit"])
        self.assertTrue(r["pace_warned"])
        self.assertEqual(r["days_to_limit"], 6.5)
        self.assertEqual(r["vs_prev"], 30.0)
        self.assertEqual(r["top"], [])
        self.assertIn("hit the limit after 6.5 days", render.report_text(r, "Claude"))
        # A previous report that didn't end at this window's start is no "prior week".
        far = {"final_pct": 70.0, "end": iso(START - timedelta(days=1))}
        self.assertIsNone(report.build(rows, {}, "claude", iso(END), WEEK, prev=far, now=NOW)["vs_prev"])

    def test_pace_warned_text(self):
        # 60% one day in would run out at the window-average pace, but stayed at 60.
        rows = [hrow(START + timedelta(days=1), 60.0), hrow(START + timedelta(days=6), 60.0)]
        r = report.build(rows, {}, "claude", iso(END), WEEK, now=NOW)
        self.assertTrue(r["pace_warned"])
        self.assertIn("didn't hit the limit (the pace warned it might)", render.report_text(r, "Claude"))

    def test_without_index_no_top_or_coverage(self):
        r = report.build(self.rows(), None, "claude", iso(END), WEEK, now=NOW)
        self.assertIsNone(r["top"])
        self.assertIsNone(r["coverage"])
        self.assertEqual(report._clean(r), r)
        self.assertEqual(len(render.report_text(r, "Claude").splitlines()), 2)

    def test_too_few_or_zero_readings(self):
        self.assertIsNone(report.build([], {}, "claude", iso(END), WEEK, now=NOW))
        one = [hrow(START + timedelta(days=4), 33.0)]
        self.assertIsNone(report.build(one, {}, "claude", iso(END), WEEK, now=NOW))
        zeros = [hrow(START + timedelta(days=d), 0.0) for d in (1, 2, 3)]
        self.assertIsNone(report.build(zeros, {}, "claude", iso(END), WEEK, now=NOW))
        self.assertIsNone(report.build(self.rows(), {}, "claude", iso(END), WEEK, now=END - timedelta(hours=1)))

    def test_text(self):
        prev = {"final_pct": 52.0, "end": iso(START)}
        r = report.build(self.rows(), self.index(), "claude", iso(END), WEEK, prev=prev, now=NOW)
        self.assertEqual(render.report_text(r, "Claude"), "\n".join([
            "Claude weekly (Dec 27–Jan 3): 64% used (+12 vs prior week)",
            "  busiest: Mon +30% · didn't hit the limit",
            "  of logged use: alpha 75% · beta 25% — unlogged ~39% (web/cloud/other machine)"]))


class LocalWeekdayTests(ReportHome):
    TZ = "America/Sao_Paulo"  # UTC-3

    def test_weekday_is_local(self):
        # Mon 2029-12-31 01:00 UTC is Sun 22:00 in Sao Paulo.
        t = datetime(2029, 12, 31, 1, 0, tzinfo=timezone.utc)
        rows = [hrow(t - timedelta(hours=1), 5.0), hrow(t, 25.0)]
        r = report.build(rows, {}, "claude", iso(END), WEEK, now=NOW)
        self.assertEqual(r["peak_day"], {"day": "Sun", "rise": 20.0})


class StorageTests(ReportHome):
    def test_update_is_idempotent_and_private(self):
        stored = report.update(self.rows(), self.index(), "claude", WEEK, report.load(), now=NOW)
        self.assertEqual(len(stored), 1)
        again = report.update(self.rows(), self.index(), "claude", WEEK, report.load(), now=NOW)
        self.assertEqual(again, report.load())
        f = paths.state_dir() / "reports.jsonl"
        self.assertEqual(len(f.read_text().splitlines()), 1)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        text = f.read_text()
        self.assertNotIn("/home/", text)
        self.assertNotIn("@", text)

    def test_backfills_latest_ended_instance_with_vs_prev(self):
        first = report.update(self.rows(), {}, "claude", WEEK, [], now=START + timedelta(hours=1))
        self.assertEqual([(r["end"], r["final_pct"]) for r in first], [(iso(START), 80.0)])
        both = report.update(self.rows(), {}, "claude", WEEK, report.load(), now=NOW)
        self.assertEqual([r["end"] for r in both], [iso(START), iso(END)])
        self.assertEqual(both[-1]["vs_prev"], -16.0)
        # No ended instance in history: nothing is written.
        self.assertEqual(report.update([hrow(NOW, 5.0, r=NOW + timedelta(days=3))], {}, "codex", WEEK, both,
                                       now=NOW), both)

    def test_sliding_reset_instance_skipped(self):
        # A reset time that slid by an hour leaves a 1-reading "instance" ending
        # after the real one: it is skipped and the real one reported.
        slid = END + timedelta(minutes=30)
        rows = self.rows()[2:] + [hrow(END - timedelta(minutes=10), 64.0, r=slid)]
        stored = report.update(rows, {}, "claude", WEEK, [], now=NOW)
        self.assertEqual([r["end"] for r in stored], [iso(END)])

    def test_pruned_to_12_per_provider(self):
        base = report.build(self.rows(), {}, "claude", iso(END), WEEK, now=NOW)
        reports = []
        for i in range(14):
            for pid in ("claude", "codex"):
                end = iso(END + timedelta(days=7 * i))
                reports = report.record({**base, "id": report.report_id(pid, end), "provider": pid, "end": end},
                                        reports)
        loaded = report.load()
        self.assertEqual(loaded, reports)
        for pid in ("claude", "codex"):
            mine = [r for r in loaded if r["provider"] == pid]
            self.assertEqual(len(mine), 12)
            self.assertEqual(mine[0]["end"], iso(END + timedelta(days=14)))
        self.assertEqual((paths.state_dir() / "reports.jsonl").stat().st_mode & 0o777, 0o600)

    def test_damaged_rows_skipped(self):
        good = report.build(self.rows(), self.index(), "claude", iso(END), WEEK, now=NOW)
        bad = [{**good, "id": 5}, {**good, "final_pct": "64"}, {**good, "end": "soon"},
               {**good, "peak_day": {"day": "Someday", "rise": 1}}, {**good, "top": [{"project": 3}]},
               {**good, "coverage": {"logged_pct": 1}}, {**good, "hit_limit": None}, [1, 2],
               {**good, "provider": "gemini", "id": f"gemini:{good['end']}"},
               {**good, "id": f"claude:{iso(START)}"},
               {**good, "top": good["top"] * 2},
               {**good, "top": [{"project": "a/b", "family": "opus", "share_pct": 1.0}]},
               {**good, "top": [{"project": "a", "family": "x" * 17, "share_pct": 1.0}]}]
        lines = [json.dumps(b) for b in bad]
        lines += [json.dumps(good).replace('"final_pct": 64.0', '"final_pct": NaN'),
                  json.dumps(good).replace('"vs_prev": null', '"vs_prev": Infinity'),
                  "not json", "[" * 100000, json.dumps({**good, "pad": "x" * 9000})]
        self.write_reports("\n".join(lines) + "\n" + json.dumps(good) + "\n")
        self.assertEqual(report.load(), [good])

    def test_extra_keys_never_reach_the_snapshot(self):
        good = report.build(self.rows(), self.index(), "claude", iso(END), WEEK, now=NOW)
        sneaky = {**good, "email": "me@example.com", "peak_day": {**good["peak_day"], "note": "x"},
                  "top": [{**good["top"][0], "path": "/home/me"}],
                  "coverage": {**good["coverage"], "account": "acct"}}
        self.write_reports(json.dumps(sneaky) + "\n")
        text = json.dumps(report.load())
        for s in ("email", "@", "note", "/home/", "account"):
            self.assertNotIn(s, text)
        self.assertEqual(report.load()[0]["final_pct"], 64.0)

    def test_old_row_without_unattributed_still_loads(self):
        good = report.build(self.rows(), self.index(), "claude", iso(END), WEEK, now=NOW)
        old = {**good, "coverage": {"logged_pct": 1.0, "unlogged_pct": 63.0, "approx": True}}
        self.write_reports(json.dumps(old) + "\n")
        self.assertEqual(report.load()[0]["coverage"]["unattributed_pct"], 0.0)

    def test_symlink_oversized_or_undecodable_file(self):
        f = paths.state_dir() / "reports.jsonl"
        paths.ensure_private_dir(f.parent)
        target = self.base / "elsewhere.jsonl"
        target.write_text("")
        f.symlink_to(target)
        self.assertIsNone(report.read())
        self.assertEqual(report.load(), [])
        # core never appends through it.
        self.assertEqual(core._reports([self.result()], self.rows(), {}, NOW), {})
        self.assertEqual(target.read_text(), "")
        f.unlink()
        f.write_bytes(b"x" * (report.MAX_FILE_BYTES + 1))
        self.assertIsNone(report.read())
        self.assertEqual(core._reports([self.result()], self.rows(), {}, NOW), {})
        self.assertEqual(f.stat().st_size, report.MAX_FILE_BYTES + 1)
        good = report.build(self.rows(), {}, "claude", iso(END), WEEK, now=NOW)
        f.write_bytes(b"\xff\xfe garbage\n" + json.dumps(good).encode() + b"\n")
        self.assertEqual(report.read(), [good])

    def result(self, windows=("weekly",)):
        r = ProviderResult(id="claude", name="Claude")
        r.windows = [Window(id=w, label=w, used_pct=1.0, resets_at=iso(END + timedelta(seconds=WEEK)),
                            window_seconds=WEEK if w == "weekly" else 18000) for w in windows]
        return r

    def test_core_reports_skips_provider_without_weekly_or_partial_index(self):
        self.assertEqual(core._reports([self.result(("session",))], self.rows(), {}, NOW), {})
        self.assertEqual(core._reports([self.result()], self.rows(), {"partial": True}, NOW), {})
        self.assertEqual(report.load(), [])
        # Index missing (breakdown off or not ready): built, without top / coverage.
        last = core._reports([self.result()], self.rows(), None, NOW)["claude"]
        self.assertEqual((last["end"], last["top"], last["coverage"]), (iso(END), None, None))


class CollectReportTests(ReportHome):
    def setUp(self):
        super().setUp()
        now = utcnow()
        self.ended = (now - timedelta(hours=1)).replace(second=0, microsecond=0)
        self.current = self.ended + timedelta(seconds=WEEK)
        # Last week's readings, as history recorded them before the reset.
        paths.ensure_private_dir(paths.state_dir())
        (paths.state_dir() / "history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
            hrow(self.ended - timedelta(days=3), 20.0, r=self.ended),
            hrow(self.ended - timedelta(hours=2), 55.0, r=self.ended)]))

    def providers(self, extras=None):
        def fetch(_cfg):
            r = ProviderResult(id="claude", name="Claude", fetched_at=iso(utcnow()), extras=extras or {})
            r.windows = [Window(id="weekly", label="7d", used_pct=3.0, resets_at=iso(self.current),
                                window_seconds=WEEK)]
            return r
        return mock.patch.dict(core.PROVIDERS, {"claude": mock.Mock(fetch=fetch, NAME="Claude")}, clear=True)

    def collect(self, extras=None):
        with self.providers(extras):
            return core.collect(config.load(), force=True)

    def test_reset_writes_one_report_into_snapshot(self):
        snap = self.collect()
        self.assertEqual(snap["version"], core.SCHEMA_VERSION)
        last = snap["providers"][0]["last_report"]
        self.assertEqual((last["id"], last["final_pct"]), (f"claude:{iso(self.ended)}", 55.0))
        self.assertIs(snap["settings"]["weekly_report"], True)
        self.collect()
        self.assertEqual(len(report.load()), 1)

    def test_report_error_never_breaks_collect(self):
        with mock.patch.object(report, "build", side_effect=RuntimeError("boom")):
            snap = self.collect()
        self.assertEqual(snap["providers"][0]["status"], "ok")
        self.assertNotIn("last_report", snap["providers"][0])

    def test_non_finite_numbers_never_reach_the_snapshot(self):
        snap = self.collect(extras={"credits": {"balance": float("nan"), "unlimited": False},
                                    "x": [float("inf")]})
        text = (paths.cache_dir() / "last.json").read_text()
        self.assertIsNone(strict_json(text)["providers"][0]["extras"]["credits"]["balance"])
        self.assertIsNone(snap["providers"][0]["extras"]["x"][0])
        strict_json(core.dumps(snap))
        # A cache file holding NaN (written by hand) is served as strict JSON too.
        (paths.cache_dir() / "last.json").write_text(text.replace('"balance": null', '"balance": NaN'))
        out = io.StringIO()
        # Mocked providers: the real ones would read credentials (on macOS the Keychain).
        with self.providers(), contextlib.redirect_stdout(out):
            cli.main(["json"])
        strict_json(out.getvalue())


class ReportCliTests(ReportHome):
    def run_cli(self, argv):
        snap = {"providers": [{"id": "claude", "name": "Claude"}, {"id": "codex", "name": "Codex"}]}
        out = io.StringIO()
        with mock.patch.object(cli.core, "collect", return_value=snap) as col, contextlib.redirect_stdout(out):
            rc = cli.main(argv)
        return rc, col, out.getvalue()

    def test_report_command(self):
        rc, col, out = self.run_cli(["report"])
        self.assertEqual(rc, 1)
        self.assertIn("No weekly report yet", out)
        report.update(self.rows(), {}, "claude", WEEK, [], now=START + timedelta(hours=1))
        report.update(self.rows(), {}, "claude", WEEK, report.load(), now=NOW)
        rc, col, out = self.run_cli(["report", "--force"])
        self.assertEqual(rc, 0)
        self.assertTrue(col.call_args.kwargs["force"])
        self.assertIn("Claude weekly (Dec 27–Jan 3): 64% used (-16 vs prior week)", out)
        self.assertEqual(out.count("Claude weekly"), 1)
        self.assertEqual(self.run_cli(["report", "--all"])[2].count("Claude weekly"), 2)
        self.assertEqual(self.run_cli(["report", "--provider", "codex"])[0], 1)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["report", "--provider", "gemini"])

    def test_report_command_survives_a_broken_file(self):
        f = self.write_reports("")
        f.unlink()
        f.symlink_to("/nonexistent/x")
        rc, _, out = self.run_cli(["report"])
        self.assertEqual(rc, 1)
        self.assertIn("No weekly report yet", out)


if __name__ == "__main__":
    unittest.main()
