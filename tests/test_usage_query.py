"""`ai-quota usage`: aggregation (usage_query) and the CLI. Fake fixtures only;
a temp HOME and temp XDG dirs, so the real ~/.claude / ~/.codex logs are never read."""

import contextlib
import io
import json
import os
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import cli, config, paths, usage_logs, usage_query  # noqa: E402
from ai_quota.usage_logs import Record, ScanResult  # noqa: E402

from test_usage_logs import FIX, NOW, SECRETS, LogsHome, _minute  # noqa: E402

UTC = timezone.utc
DAY_KEYS = {"date", "provider", "family", "project", "tokens", "units", "sessions", "subagent_tokens",
            "first_msg", "tokens_per_session"}
SESSION_KEYS = {"start", "provider", "family", "project", "first", "total_tokens"}
TOKEN_KEYS = {"input", "cache_write", "cache_read", "output"}


def tok(i=0, cw=0, cr=0, o=0):
    return (float(i), float(cw), float(cr), float(o))


class FixtureScan(LogsHome):
    """Main + subagent logs of both providers, all on 2030-01-01 (UTC)."""

    def setUp(self):
        super().setUp()
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/s1.jsonl")
        self.place("claude_subagent.jsonl", self.claude / "-home-fake-alpha/s1/subagents/agent-a1.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout.jsonl")
        self.place("codex_subagent.jsonl", self.codex / "2030/01/01/rollout-sub.jsonl")

    def result(self):
        return usage_logs.scan(self.bcfg, datetime(2030, 1, 1, tzinfo=UTC), datetime(2030, 1, 2, tzinfo=UTC))

    def rows(self, **kw):
        return usage_query.aggregate(self.result(), tz=UTC, **kw)


class DayTests(FixtureScan):
    def test_day_rows_sums_sessions_and_subagents(self):
        rows = {(r["provider"], r["family"]): r for r in self.rows()}
        self.assertEqual(set(rows), {("claude", "haiku"), ("claude", "opus"), ("claude", "sonnet"),
                                     ("codex", "gpt-9-codex")})
        for r in rows.values():
            self.assertEqual(set(r), DAY_KEYS)
            self.assertEqual((r["date"], r["project"]), ("2030-01-01", None))
        opus = rows[("claude", "opus")]
        self.assertEqual(opus["tokens"], {"input": 100, "cache_write": 0, "cache_read": 1000, "output": 20})
        self.assertEqual(opus["units"], 1500.0)
        self.assertEqual((opus["sessions"], opus["subagent_tokens"], opus["tokens_per_session"]), (1, 0, 1120))
        self.assertEqual(opus["first_msg"], {"median_cache_write": 0.0, "median_input": 100.0, "n": 1})
        # The subagent's haiku turn counts in the totals, but is no session.
        haiku = rows[("claude", "haiku")]
        self.assertEqual((haiku["sessions"], haiku["subagent_tokens"], haiku["tokens_per_session"]), (0, 60, None))
        self.assertEqual(haiku["first_msg"], {"median_cache_write": None, "median_input": None, "n": 0})
        codex = rows[("codex", "gpt-9-codex")]
        self.assertEqual(codex["tokens"], {"input": 1400, "cache_write": 1200, "cache_read": 1900, "output": 310})
        self.assertEqual(codex["units"], 1040 + 520 + 1950 + 520)
        # Subagent tokens (2100 + 1060: each turn's total_tokens) are in the totals, not in tokens
        # per session (main 1100 + 550).
        self.assertEqual((codex["sessions"], codex["subagent_tokens"], codex["tokens_per_session"]),
                         (1, 3160, 1650))
        self.assertEqual(codex["first_msg"]["n"], 1)

    def test_rows_ordered_by_date_provider_family(self):
        keys = [(r["date"], r["provider"], r["family"]) for r in self.rows()]
        self.assertEqual(keys, sorted(keys))

    def test_filters(self):
        rows = self.rows(project="alpha")
        self.assertEqual({(r["family"], r["project"]) for r in rows}, {("opus", "alpha"), ("haiku", "alpha")})
        self.assertEqual({r["provider"] for r in self.rows(provider="codex")}, {"codex"})
        self.assertEqual(self.rows(project="nope"), [])

    def test_medians_and_day_boundary(self):
        d1 = _minute(10, 0)
        recs = [Record(d1, "claude", "p", "opus", tok(i=10, cw=100), 0, False, True),
                Record(d1 + 1, "claude", "p", "opus", tok(i=30, cw=300), 1, False, True),
                Record(d1 + 2, "claude", "p", "opus", tok(i=1000, cw=5000), 2, False, True),
                Record(d1 + 3, "claude", "p", "opus", tok(i=7, cw=7), 3, False, True),
                Record(d1 + 4, "claude", "p", "opus", tok(i=9999, cw=9999), 4, True, False),
                Record(d1 + 24 * 60, "claude", "p", "opus", tok(i=1), 0, False, False)]
        rows = usage_query.aggregate(ScanResult(recs, 5, False, {}), tz=UTC)
        self.assertEqual([r["date"] for r in rows], ["2030-01-01", "2030-01-02"])
        self.assertEqual(rows[0]["first_msg"], {"median_cache_write": 200.0, "median_input": 20.0, "n": 4})
        self.assertEqual((rows[1]["sessions"], rows[1]["tokens"]["input"]), (0, 1))
        with self.assertRaises(ValueError):
            usage_query.aggregate(ScanResult(recs, 5, False, {}), by="week")


class SessionTests(FixtureScan):
    def test_session_rows(self):
        rows = self.rows(by="session")
        self.assertEqual([set(r) for r in rows], [SESSION_KEYS, SESSION_KEYS])
        self.assertEqual([(r["start"], r["provider"], r["family"], r["project"], r["total_tokens"]) for r in rows], [
            ("2030-01-01T10:00+00:00", "claude", "opus", "alpha", 1120 + 220),
            ("2030-01-01T12:01+00:00", "codex", "gpt-9-codex", "gamma", 1650),
        ])
        self.assertEqual(rows[0]["first"], {"input": 100, "cache_write": 0, "cache_read": 1000, "output": 20})
        self.assertEqual(set(rows[1]["first"]), TOKEN_KEYS)

    def test_session_project_filter_drops_other_project_turns(self):
        rows = self.rows(by="session", project="alpha")
        self.assertEqual([(r["project"], r["total_tokens"]) for r in rows], [("alpha", 1120)])

    def test_session_started_before_period_not_listed(self):
        recs = [Record(_minute(10, 0), "codex", "p", "m", tok(i=5), 0, False, False)]
        self.assertEqual(usage_query.aggregate(ScanResult(recs, 1, False, {}), by="session", tz=UTC), [])


class ResumedSessionTests(LogsHome):
    """A resumed Claude session writes a new file that replays the earlier turns
    (same message ids) and then goes on: one session, never a new one."""
    ORIG = 1120 + 220                        # msg A (alpha, opus) + msg B (beta, sonnet)
    NEW = (50 + 400 + 2000 + 30) + (10 + 3000 + 15)   # msg C + msg D, only in the resumed file

    def setUp(self):
        super().setUp()
        self.dir = self.claude / "-home-fake-alpha"
        self.place("claude_session.jsonl", self.dir / "s1.jsonl")
        self.place("claude_resumed.jsonl", self.dir / "s2.jsonl")

    def result(self, order=None):
        walk = usage_logs._log_files
        if order is not None:   # os.walk order is not fixed: try both
            def walk(root, cutoff, deadline):
                return [str(self.dir / n) for n in order]
        with mock.patch.object(usage_logs, "_log_files", walk):
            return usage_logs.scan(self.bcfg, datetime(2030, 1, 1, tzinfo=UTC), datetime(2030, 1, 2, tzinfo=UTC),
                                   providers=("claude",))

    def test_one_session_with_the_resumed_turns(self):
        for order in (["s1.jsonl", "s2.jsonl"], ["s2.jsonl", "s1.jsonl"]):
            with self.subTest(order=order):
                res = self.result(order)
                rows = usage_query.aggregate(res, by="session", tz=UTC)
                self.assertEqual([(r["start"], r["family"], r["total_tokens"]) for r in rows],
                                 [("2030-01-01T10:00+00:00", "opus", self.ORIG + self.NEW)])
                self.assertEqual(rows[0]["first"], {"input": 100, "cache_write": 0, "cache_read": 1000, "output": 20})
                self.assertEqual(len({r.session for r in res.records}), 1)

    def test_day_rows_count_one_session_and_unchanged_medians(self):
        for order in (["s1.jsonl", "s2.jsonl"], ["s2.jsonl", "s1.jsonl"]):
            with self.subTest(order=order):
                rows = {r["family"]: r for r in usage_query.aggregate(self.result(order), tz=UTC)}
                opus = rows["opus"]
                self.assertEqual(sum(r["sessions"] for r in rows.values()), 1)
                self.assertEqual(opus["first_msg"], {"median_cache_write": 0.0, "median_input": 100.0, "n": 1})
                # Every turn once: the replayed A and B are not counted twice.
                self.assertEqual(sum(sum(r["tokens"].values()) for r in rows.values()), self.ORIG + self.NEW)
                self.assertEqual(opus["tokens_per_session"], 1120 + self.NEW)

    def test_chain_of_resumes(self):
        # s3 resumes s2 (replays A..D) and adds msg E: still one session.
        more = (FIX / "claude_resumed.jsonl").read_text() + (FIX / "claude_resumed.jsonl").read_text().splitlines()[-1] \
            .replace("msg_SECRET_D", "msg_SECRET_E").replace("12:40:00", "12:50:00") + "\n"
        (self.dir / "s3.jsonl").write_text(more)
        os.utime(self.dir / "s3.jsonl", (NOW.timestamp(), NOW.timestamp()))
        for order in (["s1.jsonl", "s2.jsonl", "s3.jsonl"], ["s3.jsonl", "s1.jsonl", "s2.jsonl"],
                      ["s2.jsonl", "s3.jsonl", "s1.jsonl"]):
            with self.subTest(order=order):
                rows = usage_query.aggregate(self.result(order), by="session", tz=UTC)
                self.assertEqual([(r["start"], r["total_tokens"]) for r in rows],
                                 [("2030-01-01T10:00+00:00", self.ORIG + self.NEW + 3025)])

    def test_copy_is_one_session_and_sidechain_file_is_none(self):
        (self.dir / "s2.jsonl").unlink()
        self.place("claude_sidechain.jsonl", self.dir / "s4.jsonl")
        self.place("claude_session.jsonl", self.claude / "-home-fake-other/s5.jsonl")   # an exact copy
        res = usage_logs.scan(self.bcfg, datetime(2030, 1, 1, tzinfo=UTC), datetime(2030, 1, 2, tzinfo=UTC),
                              providers=("claude",))
        # The copy shares every turn with s1, so it is the same session (counted once);
        # the sidechain-only file has no main turns and is no session.
        self.assertEqual(len(usage_query.aggregate(res, by="session", tz=UTC)), 1)
        self.assertEqual(repr(res).count("SECRET"), 0)



def _claude_idless(ts: str, out: int) -> str:
    """An assistant line with neither message.id nor requestId."""
    return json.dumps({"type": "assistant", "timestamp": ts, "cwd": "/home/fake/projects/alpha",
                       "message": {"model": "claude-opus-9", "role": "assistant",
                                   "usage": {"input_tokens": 10, "cache_creation_input_tokens": 0,
                                             "cache_read_input_tokens": 0, "output_tokens": out}}}) + "\n"


class OrderedScan(LogsHome):
    """scan() with a fixed file read order (os.walk order is not fixed)."""
    PROVIDER = "codex"

    def write(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))

    def result(self, order, since=datetime(2030, 1, 1, tzinfo=UTC)):
        def walk(root, cutoff, deadline):
            return [str(self.dir / n) for n in order]
        with mock.patch.object(usage_logs, "_log_files", walk):
            return usage_logs.scan(self.bcfg, since, datetime(2030, 1, 2, tzinfo=UTC), providers=(self.PROVIDER,))


class CodexResumeTests(OrderedScan):
    """A resumed / forked Codex rollout copies the earlier token_count events
    (same timestamp and running total) into a new file and goes on."""
    NEW_TURN = ('{"timestamp":"2030-01-01T12:20:00.000Z","type":"event_msg","payload":{"type":"token_count",'
                '"info":{"total_token_usage":{"input_tokens":1800,"cached_input_tokens":700,"output_tokens":200,'
                '"total_tokens":2000},"last_token_usage":{"input_tokens":300,"cached_input_tokens":100,'
                '"output_tokens":50,"total_tokens":350}},"rate_limits":{}}}\n')

    def setUp(self):
        super().setUp()
        self.dir = self.codex / "2030/01/01"
        self.place("codex_session.jsonl", self.dir / "a.jsonl")
        main = (FIX / "codex_session.jsonl").read_text().splitlines(keepends=True)
        self.copied = [ln for ln in main if '"token_count"' in ln and '"info":null' not in ln]
        resumed = main[0].replace("sess-SECRET-2", "sess-SECRET-4") + main[1] + "".join(self.copied) + self.NEW_TURN
        self.write("b.jsonl", resumed)

    def test_two_main_files_one_session_both_orders(self):
        for order in (["a.jsonl", "b.jsonl"], ["b.jsonl", "a.jsonl"]):
            with self.subTest(order=order):
                res = self.result(order)
                rows = usage_query.aggregate(res, by="session", tz=UTC)
                self.assertEqual([(r["start"], r["total_tokens"]) for r in rows],
                                 [("2030-01-01T12:01+00:00", 1100 + 550 + 350)])
                self.assertEqual(rows[0]["first"], {"input": 600, "cache_write": 0, "cache_read": 400,
                                                    "output": 100})
                self.assertEqual(len({r.session for r in res.records}), 1)
                day = usage_query.aggregate(res, tz=UTC)
                self.assertEqual([(d["sessions"], d["tokens_per_session"]) for d in day], [(1, 2000)])

    def test_subagent_file_read_before_its_parent(self):
        # A subagent rollout that replays the parent's turns: the replayed turns
        # are the parent's (main, first turn), only the subagent's own turn is subagent work.
        sub_meta = (FIX / "codex_subagent.jsonl").read_text().splitlines(keepends=True)[0]
        own = self.NEW_TURN.replace("12:20:00", "12:40:00")
        self.write("sub.jsonl", sub_meta + (FIX / "codex_session.jsonl").read_text().splitlines(keepends=True)[1]
                   + "".join(self.copied) + own)
        for order in (["sub.jsonl", "a.jsonl"], ["a.jsonl", "sub.jsonl"]):
            with self.subTest(order=order):
                res = self.result(order)
                self.assertEqual(sorted((r.ts_minute, r.is_subagent, r.is_first) for r in res.records),
                                 [(_minute(12, 1), False, True), (_minute(12, 10), False, False),
                                  (_minute(12, 40), True, False)])
                rows = usage_query.aggregate(res, tz=UTC)
                self.assertEqual([(r["sessions"], r["subagent_tokens"], r["tokens_per_session"],
                                   r["first_msg"]["median_input"]) for r in rows], [(1, 350, 1650, 600.0)])


class ClaudeEdgeTests(OrderedScan):
    PROVIDER = "claude"

    def setUp(self):
        super().setUp()
        self.dir = self.claude / "-home-fake-alpha"

    def test_session_started_before_since_in_older_file(self):
        # s1 (the session's first turns) was last written before --since and is
        # not read; the resumed s2 is newer. Its replayed turns are before
        # --since: the new turns count, but no session starts in the period.
        self.place("claude_session.jsonl", self.dir / "s1.jsonl", when=datetime(2030, 1, 1, 11, 45, tzinfo=UTC))
        self.place("claude_resumed.jsonl", self.dir / "s2.jsonl")
        since = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
        for order in (["s1.jsonl", "s2.jsonl"], ["s2.jsonl", "s1.jsonl"], ["s2.jsonl"]):
            with self.subTest(order=order):
                res = self.result(order, since=since)
                self.assertEqual(usage_query.aggregate(res, by="session", tz=UTC), [])
                rows = usage_query.aggregate(res, tz=UTC)
                self.assertEqual(sum(r["sessions"] for r in rows), 0)
                self.assertEqual(sum(sum(r["tokens"].values()) for r in rows), ResumedSessionTests.NEW)

    def test_lines_without_ids_never_merge(self):
        # No message.id and no requestId: each line is its own turn, and two
        # files are never one session because of them.
        self.write("x.jsonl", _claude_idless("2030-01-01T10:00:00.000Z", 5) + _claude_idless("2030-01-01T10:05:00.000Z", 7))
        self.write("y.jsonl", _claude_idless("2030-01-01T11:00:00.000Z", 9))
        for order in (["x.jsonl", "y.jsonl"], ["y.jsonl", "x.jsonl"]):
            with self.subTest(order=order):
                res = self.result(order)
                self.assertEqual(sorted(r.tok[3] for r in res.records), [5.0, 7.0, 9.0])
                self.assertEqual(len({r.session for r in res.records}), 2)
                self.assertEqual(len(usage_query.aggregate(res, by="session", tz=UTC)), 2)


class CorruptCountTests(OrderedScan):
    """Huge or non-finite token counts are ignored (0), never a crash."""

    def test_huge_and_infinite_counts(self):
        self.dir = self.base
        big = "9" * 400
        # msg A's larger copy and msg B get output 1e999; msg B's input a 400-digit int.
        self.write("claude/p/s.jsonl", (FIX / "claude_session.jsonl").read_text()
                   .replace('"output_tokens":20}', '"output_tokens":1e999}')
                   .replace('"input_tokens":200,', f'"input_tokens":{big},'))
        # The second turn's running total is inf, its output a 400-digit int.
        self.write("codex/2030/01/01/r.jsonl", (FIX / "codex_session.jsonl").read_text()
                   .replace('"total_tokens":1650', '"total_tokens":1e999')
                   .replace('"output_tokens":150,', f'"output_tokens":{big},'))
        want = {"claude": [(100.0, 0.0, 1000.0, 10.0)],   # msg B is all zeros: no turn
                "codex": [(600.0, 0.0, 400.0, 100.0)]}     # total 0 = no increase: nothing counted
        for provider, path in (("claude", "claude/p/s.jsonl"), ("codex", "codex/2030/01/01/r.jsonl")):
            with self.subTest(provider=provider):
                self.PROVIDER = provider
                res = self.result([path])
                self.assertEqual(sorted(r.tok for r in res.records), want[provider])
                for by in ("day", "session"):
                    self.assertTrue(usage_query.aggregate(res, by=by, tz=UTC))   # no OverflowError


class CoverageTests(unittest.TestCase):
    def test_truncated_and_partial(self):
        res = ScanResult([], 3, True, {"claude": "2030-01-01", "codex": None})
        cov = usage_query.coverage(res, date(2029, 12, 31), date(2030, 1, 5), ("claude", "codex"))
        self.assertEqual(cov, {"since": "2029-12-31", "until": "2030-01-05",
                               "oldest": {"claude": "2030-01-01", "codex": None},
                               "truncated": True, "partial": True, "files_scanned": 3})
        cov = usage_query.coverage(res._replace(partial=False), date(2030, 1, 1), date(2030, 1, 5), ("claude",))
        self.assertEqual((cov["truncated"], cov["partial"], cov["oldest"]), (False, False, {"claude": "2030-01-01"}))

    def test_valid_project(self):
        for cwd in ("/home/x/projects/ai-quota", "/a/My Proj+1", "/a/b.c_d"):
            self.assertTrue(usage_query.valid_project(usage_logs._project(cwd)))
        for bad in ("", "a/b", "../x", "x" * 49, "a@b", "?", "a\nb", None):
            self.assertFalse(usage_query.valid_project(bad))


class CliTests(FixtureScan):
    RANGE = ("--since", "2029-12-31", "--until", "2030-01-02")  # covers 2030-01-01 in any time zone

    def setUp(self):
        super().setUp()
        self.configure()

    def configure(self, enabled=True):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text(f'[breakdown]\nenabled = {str(enabled).lower()}\n'
                                 f'claude_logs = "{self.claude}"\ncodex_logs = "{self.codex}"\n')

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_json_contract(self):
        rc, out, _ = self.run_cli("usage", *self.RANGE, "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("\n"), 1)
        d = json.loads(out)
        self.assertEqual(set(d), {"kind", "version", "generated_at", "tz", "query", "coverage", "rows"})
        self.assertEqual((d["kind"], d["version"]), ("ai-quota.usage", 1))
        self.assertEqual(d["query"], {"since": "2029-12-31", "until": "2030-01-02", "by": "day",
                                      "project": None, "provider": None})
        self.assertEqual(set(d["coverage"]), {"since", "until", "oldest", "truncated", "partial", "files_scanned"})
        self.assertEqual(set(d["coverage"]["oldest"]), {"claude", "codex"})
        self.assertTrue(d["coverage"]["truncated"])  # the logs start after 2029-12-31
        self.assertEqual(d["coverage"]["files_scanned"], 4)
        self.assertTrue(d["rows"])
        for r in d["rows"]:
            self.assertEqual(set(r), DAY_KEYS)
            self.assertEqual(set(r["tokens"]), TOKEN_KEYS)
            self.assertEqual(set(r["first_msg"]), {"median_cache_write", "median_input", "n"})
        rc, out, _ = self.run_cli("usage", *self.RANGE, "--json", "--by", "session", "--provider", "claude",
                                  "--project", "alpha")
        d = json.loads(out)
        self.assertEqual((d["query"]["by"], d["query"]["provider"], d["query"]["project"]),
                         ("session", "claude", "alpha"))
        self.assertEqual(set(d["coverage"]["oldest"]), {"claude"})
        self.assertEqual([set(r) for r in d["rows"]], [SESSION_KEYS])

    def test_text_output(self):
        rc, out, _ = self.run_cli("usage", *self.RANGE)
        self.assertEqual(rc, 0)
        self.assertIn("gpt-9-codex", out)
        self.assertIn("Coverage: 4 log files", out)
        self.assertIn("TRUNCATED", out)
        rc, out, _ = self.run_cli("usage", *self.RANGE, "--by", "session")
        self.assertEqual(rc, 0)
        self.assertIn("alpha", out)

    def test_no_text_ids_or_paths_in_output(self):
        for extra in ((), ("--by", "session"), ("--json",), ("--json", "--by", "session")):
            _, out, err = self.run_cli("usage", *self.RANGE, *extra)
            for s in SECRETS + (str(self.base), "rollout", "subagents", "-home-"):
                self.assertNotIn(s, out + err)

    def test_disabled_gate(self):
        self.configure(enabled=False)
        rc, out, err = self.run_cli("usage", "--json")
        self.assertEqual((rc, out), (1, ""))   # stdout stays JSON-only (here: empty)
        self.assertEqual(err.strip(), "The usage breakdown is disabled ([breakdown] enabled = false).")

    def test_no_logs_exit_1(self):
        self.bcfg = None
        config.path().write_text(f'[breakdown]\nclaude_logs = "{self.base}/none1"\ncodex_logs = "{self.base}/none2"\n')
        rc, out, err = self.run_cli("usage")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("No Claude Code / Codex session logs found", err)
        rc, out, _ = self.run_cli("usage", "--json")
        self.assertEqual((rc, json.loads(out)["rows"]), (1, []))

    def test_bad_args_exit_2(self):
        for argv in (("--project", "a/b"), ("--project", "../x"), ("--project", "x" * 49),
                     ("--since", "2030-13-01"), ("--since", "20300101"), ("--until", "yesterday"), ("--by", "week"),
                     ("--provider", "gemini"), ("--force",),
                     ("--since", "2030-01-02", "--until", "2030-01-01")):
            rc, out, _ = self.run_cli("usage", *argv)
            self.assertEqual(rc, 2, argv)
            self.assertEqual(out, "")

    def test_default_period_is_seven_days(self):
        rc, out, _ = self.run_cli("usage", "--until", "2030-01-07", "--json")
        self.assertEqual(rc, 0)
        q = json.loads(out)["query"]
        self.assertEqual((q["since"], q["until"]), ("2030-01-01", "2030-01-07"))

    def test_one_day_period(self):
        rc, out, _ = self.run_cli("usage", "--since", "2030-01-01", "--until", "2030-01-01", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["coverage"]["since"], "2030-01-01")


if __name__ == "__main__":
    unittest.main()
