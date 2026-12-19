"""Usage breakdown from local session logs. Fake fixtures only; a temp HOME
and temp XDG dirs, so the real ~/.claude / ~/.codex logs are never read."""

import json
import os
import shutil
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

from ai_quota import config, core, paths, render, usage_logs  # noqa: E402
from ai_quota.model import ProviderResult, Window, iso  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2030, 1, 1, 13, 0, tzinfo=timezone.utc)
SECRETS = ("SECRET", "msg_", "req_", "/home/fake", "sess-", "acct-", "agent-")


class LogsHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "HOME": str(self.base / "home"),
        })
        self.env.start()
        self.claude = self.base / "claude"
        self.codex = self.base / "codex"
        self.bcfg = {"enabled": True, "claude_logs": str(self.claude), "codex_logs": str(self.codex)}

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def place(self, fixture, dest, when=NOW):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(FIX / fixture, dest)
        os.utime(dest, (when.timestamp(), when.timestamp()))
        return dest

    def update(self, **kw):
        return usage_logs.update(self.bcfg, now=NOW, **kw)

    def events(self, index, src):
        return sorted((e for entry in index[src].values() for e in entry["events"]), key=lambda e: e[0])


class ParseTests(LogsHome):
    def test_claude_dedup_and_subagents(self):
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/s1.jsonl")
        self.place("claude_subagent.jsonl", self.claude / "-home-fake-alpha/s1/subagents/a1.jsonl")
        idx = self.update()
        self.assertEqual(len(idx["claude"]), 2)
        ev = [(e[1], e[2], e[3]) for e in self.events(idx, "claude")]
        # msg A twice (streaming) counts once, at the larger usage:
        # (100 + 0.1 x 1000 + 5 x 20) x opus 5 = 1500. Synthetic zero row skipped.
        self.assertEqual(ev, [("alpha", "opus", 1500.0), ("alpha", "haiku", 100.0), ("beta", "sonnet", 900.0)])

    def test_claude_lines_without_ids_are_not_merged(self):
        # Neither message.id nor requestId: no dedup key, so neither streaming
        # dedup nor the cross-file merge collapses unrelated turns.
        line = ('{"type":"assistant","timestamp":"2030-01-01T10:0%d:00.000Z","cwd":"/x/alpha","message":'
                '{"model":"claude-opus-9","usage":{"input_tokens":10,"output_tokens":%d}}}\n')
        for name, text in (("a", line % (0, 1) + line % (1, 2)), ("b", line % (2, 3))):
            dest = self.claude / f"p/{name}.jsonl"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            os.utime(dest, (NOW.timestamp(), NOW.timestamp()))
        idx = self.update()
        self.assertEqual([(e[3], e[4]) for e in self.events(idx, "claude")],
                         [(75.0, ""), (100.0, ""), (125.0, "")])
        bd = usage_logs.breakdown(idx, "claude", NOW - timedelta(hours=5), NOW)
        self.assertEqual(bd, [{"project": "alpha", "family": "opus", "share_pct": 100.0, "est_pct": None}])
        self.assertEqual(len(usage_logs.load_index()["claude"]), 2)   # "" keys survive a save / load

    def test_corrupt_counts_ignored_in_the_index(self):
        big = "9" * 400
        claude = (FIX / "claude_session.jsonl").read_text().replace('"output_tokens":20}', '"output_tokens":1e999}') \
            .replace('"input_tokens":200,', f'"input_tokens":{big},')
        codex = (FIX / "codex_session.jsonl").read_text().replace('"total_tokens":1650', '"total_tokens":1e999') \
            .replace('"output_tokens":150,', f'"output_tokens":{big},')
        for dest, text in ((self.claude / "p/s.jsonl", claude), (self.codex / "2030/01/01/r.jsonl", codex)):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            os.utime(dest, (NOW.timestamp(), NOW.timestamp()))
        idx = self.update()
        # Claude msg A: (100 + 0.1 x 1000 + 5 x 10) x 5; msg B is all zeros. Codex: first turn only.
        self.assertEqual([e[3] for e in self.events(idx, "claude")], [1250.0])
        self.assertEqual([e[3] for e in self.events(idx, "codex")], [1040.0])
        self.assertTrue(usage_logs.breakdown(idx, "codex", NOW - timedelta(hours=5), NOW))

    def test_num_rejects_non_counts(self):
        for v in (True, "5", None, [], float("inf"), float("nan"), -1, 0, 10 ** 400, 1e15):
            self.assertEqual(usage_logs._num({"k": v}, "k"), 0.0, v)
        self.assertEqual(usage_logs._num({"k": 12}, "k"), 12.0)
        self.assertEqual(usage_logs._num({"k": 1e15 - 1}, "k"), 1e15 - 1)

    def test_codex_counts_total_increases(self):
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout.jsonl")
        ev = [(e[1], e[2], e[3]) for e in self.events(self.update(), "codex")]
        # (1000-400) + 0.1 x 400 + 4 x 100 = 1040; repeat counts nothing; then +520.
        self.assertEqual(ev, [("gamma", "gpt-9-codex", 1040.0), ("gamma", "gpt-9-codex", 520.0)])

    def test_codex_resumed_file_counts_only_its_own_turns(self):
        # A resumed rollout starting with the earlier session's running total
        # (50 000) counts only the first turn's last_token_usage, then increases.
        self.place("codex_resumed.jsonl", self.codex / "2030/01/01/rollout-resumed.jsonl")
        ev = [(e[1], e[3]) for e in self.events(self.update(), "codex")]
        self.assertEqual(ev, [("delta", 1000.0), ("delta", 500.0)])

    def test_codex_fork_copy_counted_once(self):
        # A fork / resume copies the earlier file's token_count events verbatim,
        # then works on (here in another folder): only the new event counts extra.
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout-a.jsonl")
        fork = self.codex / "2030/01/01/rollout-b.jsonl"
        fork.write_text((FIX / "codex_session.jsonl").read_text()
                        + '{"timestamp":"2030-01-01T12:15:00.000Z","type":"turn_context","payload":'
                          '{"cwd":"/home/fake/projects/zeta","model":"gpt-9-codex"}}\n'
                          '{"timestamp":"2030-01-01T12:20:00.000Z","type":"event_msg","payload":{"type":"token_count",'
                          '"info":{"total_token_usage":{"input_tokens":2150,"cached_input_tokens":600,'
                          '"output_tokens":150,"total_tokens":2300},"last_token_usage":{"input_tokens":650,'
                          '"total_tokens":650}}}}\n')
        os.utime(fork, (NOW.timestamp(), NOW.timestamp()))
        idx = self.update()
        self.assertTrue(all(e[4] for entry in idx["codex"].values() for e in entry["events"]))
        rows = usage_logs.breakdown(idx, "codex", NOW - timedelta(hours=5), NOW)
        # gamma 1040 + 520 once (not twice), zeta +650: 1560 / 2210 and 650 / 2210.
        self.assertEqual([(r["project"], r["share_pct"]) for r in rows], [("gamma", 70.6), ("zeta", 29.4)])

    def test_codex_first_event_without_last_usage_counts_total(self):
        # Fallback for logs without last_token_usage: baseline 0, the total counts.
        log = self.codex / "2030/01/01/rollout-old.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text('{"timestamp":"2030-01-01T12:00:00.000Z","type":"turn_context","payload":'
                       '{"cwd":"/home/fake/projects/eps","model":"gpt-9-codex"}}\n'
                       '{"timestamp":"2030-01-01T12:01:00.000Z","type":"event_msg","payload":{"type":"token_count",'
                       '"info":{"total_token_usage":{"input_tokens":1000,"cached_input_tokens":400,'
                       '"output_tokens":100,"total_tokens":1100}}}}\n')
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        ev = [(e[1], e[3]) for e in self.events(self.update(), "codex")]
        self.assertEqual(ev, [("eps", 1040.0)])

    def test_codex_meter_readings_numbers_only(self):
        self.place("codex_meter.jsonl", self.codex / "2030/01/01/rollout-m.jsonl")
        entry = next(iter(self.update()["codex"].values()))
        t = int(datetime(2030, 1, 1, 12, 1, tzinfo=timezone.utc).timestamp() // 60)
        # The repeated reading (12:01:01) is kept once; the malformed weekly one is skipped.
        self.assertEqual(entry["meter"], [[t, "rl", 300, 10.0, 1893506400], [t, "rl", 10080, 30.0, 1893888000],
                                          [t + 29, "rl", 300, 14.5, 1893506400]])
        for m in entry["meter"]:
            self.assertTrue(all(isinstance(v, (int, float)) for i, v in enumerate(m) if i != 1))
        # Readings survive a reload and are validated like events.
        self.assertEqual(next(iter(usage_logs.load_index()["codex"].values()))["meter"], entry["meter"])

    def test_damaged_meter_entry_dropped(self):
        paths.ensure_private_dir(paths.cache_dir())
        good = {"inode": 1, "size": 0, "offset": 0, "state": {}, "events": [], "meter": [[1, "rl", 300, 5.0, 9]]}
        bad = [{**good, "meter": [[1, "x", 300, 5.0, 9]]}, {**good, "meter": [[1, "rl", 300, "5", 9]]},
               {**good, "meter": [[1, "rl", 300, True, 9]]}, {**good, "meter": {}}]
        (paths.cache_dir() / "logindex.json").write_text(json.dumps(
            {"version": usage_logs.INDEX_VERSION, "codex": {"good": good, **{f"b{i}": b for i, b in enumerate(bad)}}}))
        self.assertEqual(list(usage_logs.load_index()["codex"]), ["good"])

    def test_index_holds_no_text_ids_or_paths(self):
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/sess-SECRET-1.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout-SECRET.jsonl")
        self.place("codex_meter.jsonl", self.codex / "2030/01/01/rollout-SECRET-m.jsonl")
        self.update()
        f = paths.cache_dir() / "logindex.json"
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        text = f.read_text()
        for s in SECRETS + (str(self.base),):
            self.assertNotIn(s, text)

    def test_partial_line_then_append(self):
        lines = (FIX / "claude_session.jsonl").read_bytes().splitlines(keepends=True)
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(lines[1] + lines[3][:40])
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        idx = self.update()
        entry = next(iter(idx["claude"].values()))
        self.assertEqual(entry["offset"], len(lines[1]))
        self.assertEqual(len(entry["events"]), 1)
        with open(log, "ab") as f:
            f.write(lines[3][40:] + lines[2])  # rest of B, then a duplicate of A
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        ev = [(e[1], e[3]) for e in self.events(self.update(), "claude")]
        self.assertEqual(ev, [("alpha", 1500.0), ("beta", 900.0)])

    def test_replaced_or_truncated_file_is_reparsed(self):
        log = self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        self.assertEqual(len(self.events(self.update(), "claude")), 2)
        # Truncated (smaller): parse again from the start.
        log.write_bytes((FIX / "claude_subagent.jsonl").read_bytes())
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        self.assertEqual([e[2] for e in self.events(self.update(), "claude")], ["haiku"])
        # Replaced (new inode, larger): parse again from the start.
        new = log.with_name("new.tmp")
        shutil.copy(FIX / "claude_session.jsonl", new)
        os.replace(new, log)
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        self.assertEqual(len(self.events(self.update(), "claude")), 2)

    def test_recreated_file_same_inode_is_reparsed(self):
        log = self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        self.assertEqual(len(self.events(self.update(), "claude")), 2)
        ino = log.stat().st_ino
        # Rewritten in place (same path and inode, larger): not an append.
        log.write_bytes((FIX / "claude_subagent.jsonl").read_bytes() + (FIX / "claude_session.jsonl").read_bytes())
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        self.assertEqual(log.stat().st_ino, ino)
        self.assertEqual(sorted(e[2] for e in self.events(self.update(), "claude")), ["haiku", "opus", "sonnet"])

    def test_index_entry_without_head_trusted_once(self):
        # Entries written by v0.3 have no "head": kept as is, then given one.
        self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        first = self.events(self.update(), "claude")
        f = paths.cache_dir() / "logindex.json"
        data = json.loads(f.read_text())
        for entry in data["claude"].values():
            del entry["head"]
        f.write_text(json.dumps(data))
        self.assertEqual(self.events(self.update(), "claude"), first)
        self.assertTrue(all("head" in e for e in json.loads(f.read_text())["claude"].values()))

    def test_symlink_and_old_files_skipped(self):
        real = self.place("claude_session.jsonl", self.base / "elsewhere/s.jsonl")
        (self.claude / "p").mkdir(parents=True)
        (self.claude / "p/link.jsonl").symlink_to(real)
        self.place("claude_subagent.jsonl", self.claude / "p/old.jsonl", when=NOW - timedelta(days=9))
        self.assertEqual(self.update()["claude"], {})

    def test_deleted_files_dropped_and_old_events_pruned(self):
        log = self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        self.assertEqual(len(self.update()["claude"]), 1)
        later = NOW + timedelta(days=8, minutes=1)
        os.utime(log, (later.timestamp(), later.timestamp()))
        self.assertEqual(self.events(usage_logs.update(self.bcfg, now=later), "claude"), [])
        log.unlink()
        self.assertEqual(self.update()["claude"], {})

    def test_budget_exhausted_keeps_previous(self):
        self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        self.assertEqual(self.update(budget=0)["claude"], {})
        first = self.update()
        self.place("claude_subagent.jsonl", self.claude / "p/t.jsonl")
        self.assertEqual(self.update(budget=0)["claude"], first["claude"])

    def test_corrupt_index_starts_over(self):
        paths.ensure_private_dir(paths.cache_dir())
        (paths.cache_dir() / "logindex.json").write_text(json.dumps({"version": usage_logs.INDEX_VERSION, "claude": {"x": {"events": [1]}}}))
        self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        self.assertEqual(len(self.events(self.update(), "claude")), 2)


    def test_resumed_session_counted_once(self):
        # --continue / --resume / fork replays earlier turns into a new session file.
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        self.place("claude_session.jsonl", self.claude / "p/s2.jsonl")
        rows = usage_logs.breakdown(self.update(), "claude", NOW - timedelta(hours=5), NOW)
        self.assertEqual([(r["project"], r["share_pct"]) for r in rows], [("alpha", 62.5), ("beta", 37.5)])

    def test_email_shaped_folder_has_no_at_sign(self):
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text((FIX / "claude_subagent.jsonl").read_text().replace(
            "/home/fake/projects/alpha", "/home/fake/a.b@example.com"))
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        rows = usage_logs.breakdown(self.update(), "claude", NOW - timedelta(hours=5), NOW)
        self.assertEqual(rows[0]["project"], "a.bexample.com")
        self.assertNotIn("@", (paths.cache_dir() / "logindex.json").read_text())

    def test_partial_progress_with_tiny_budget(self):
        lines = (FIX / "claude_session.jsonl").read_bytes().splitlines(keepends=True)
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"".join(lines) * 3 + (FIX / "claude_subagent.jsonl").read_bytes())
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        ticks = iter(range(10**6))
        offsets = []
        # A fake clock that advances one tick per call; every line checks it.
        with mock.patch.object(usage_logs, "CHECK_EVERY", 1), \
                mock.patch.object(usage_logs.time, "monotonic", side_effect=lambda: next(ticks)):
            for _ in range(40):
                idx = self.update(budget=4)
                offsets.append(next(iter(idx["claude"].values()))["offset"] if idx["claude"] else 0)
                if offsets[-1] == log.stat().st_size:
                    break
        self.assertTrue(0 < offsets[0] < log.stat().st_size, offsets)
        self.assertEqual(offsets[-1], log.stat().st_size)
        self.assertEqual(sorted(offsets), offsets)
        ev = sorted((e[1], e[2], e[3]) for e in self.events(idx, "claude"))
        self.assertEqual(ev, [("alpha", "haiku", 100.0), ("alpha", "opus", 1500.0), ("beta", "sonnet", 900.0)])

    def test_oversized_line_is_skipped(self):
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b'{"junk":"' + b"x" * 3000 + b'"}\n' + (FIX / "claude_subagent.jsonl").read_bytes())
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        with mock.patch.object(usage_logs, "READ_CAP", 1024):
            for _ in range(10):
                idx = self.update()
                if next(iter(idx["claude"].values()))["offset"] == log.stat().st_size:
                    break
        self.assertEqual([e[2] for e in self.events(idx, "claude")], ["haiku"])

    def test_deadline_after_full_cap_read_loses_nothing(self):
        # The deadline passes right after a full READ_CAP read of valid lines:
        # nothing may be skipped; the next runs pick the lines up.
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes((FIX / "claude_session.jsonl").read_bytes() + (FIX / "claude_subagent.jsonl").read_bytes())
        os.utime(log, (NOW.timestamp(), NOW.timestamp()))
        real = usage_logs._read_file
        calls = {"n": 0}

        class ExpiresAfterRead:
            """Reading may proceed (now <= deadline), parsing is already late (now > deadline)."""
            def __ge__(self, _now):
                return True

            def __lt__(self, _now):
                return True

        def read(path, old, parse, deadline):
            calls["n"] += 1
            return real(path, old, parse, deadline if calls["n"] > 1 else ExpiresAfterRead())
        with mock.patch.object(usage_logs, "READ_CAP", 600), mock.patch.object(usage_logs, "_read_file", read):
            first = self.update()
            self.assertEqual(next(iter(first["claude"].values()))["offset"], 0)
            self.assertNotIn("skip", next(iter(first["claude"].values()))["state"])
            for _ in range(20):
                idx = self.update()
                if next(iter(idx["claude"].values()))["offset"] == log.stat().st_size:
                    break
        ev = sorted((e[1], e[2], e[3]) for e in self.events(idx, "claude"))
        self.assertEqual(ev, [("alpha", "haiku", 100.0), ("alpha", "opus", 1500.0), ("beta", "sonnet", 900.0)])

    def test_walk_stops_at_budget(self):
        self.place("claude_session.jsonl", self.claude / "p/s.jsonl")
        with mock.patch.object(usage_logs.os, "lstat", wraps=os.lstat) as lstat:
            self.update(budget=0)
        self.assertEqual([c for c in lstat.call_args_list if str(c.args[0]).endswith(".jsonl")], [])

    def test_damaged_index_entries_dropped(self):
        paths.ensure_private_dir(paths.cache_dir())
        good = {"inode": 1, "size": 0, "offset": 0, "state": {}, "events": [[1, "a", "opus", 1.0, ""]]}
        bad = [{**good, "offset": "0"}, {**good, "state": None}, {**good, "events": [["1", "a", "opus", 1, ""]]},
               {**good, "events": [[1, None, "opus", 1, ""]]}, {**good, "size": True}]
        (paths.cache_dir() / "logindex.json").write_text(json.dumps(
            {"version": usage_logs.INDEX_VERSION, "claude": {"good": good, **{f"b{i}": b for i, b in enumerate(bad)}}}))
        self.assertEqual(list(usage_logs.load_index()["claude"]), ["good"])

    def test_deeply_nested_line_ignored(self):
        entry = {"events": [], "state": {}, "_seen": {}}
        usage_logs._claude_line(b'{"usage":' + b"[" * 100000 + b"]" * 100000 + b"}", entry)
        usage_logs._codex_line(b'{"token_count":' + b"[" * 100000 + b"]" * 100000 + b"}", entry)
        self.assertEqual(entry["events"], [])


class BreakdownTests(unittest.TestCase):
    def index(self, *events):
        return {"claude": {"f": {"events": [list(e) + [""] for e in events]}}}

    def test_window_filter_and_top3_plus_other(self):
        t0 = int(NOW.timestamp() // 60)
        idx = self.index((t0 - 400, "old", "opus", 9999),  # before the window
                         (t0 - 10, "a", "opus", 500), (t0 - 9, "a", "sonnet", 100),
                         (t0 - 8, "b", "sonnet", 200), (t0 - 7, "c", "haiku", 100),
                         (t0 - 6, "d", "opus", 60), (t0 - 5, "e", "opus", 40),
                         (t0 + 1, "future", "opus", 9999))  # at/after the reset
        rows = usage_logs.breakdown(idx, "claude", NOW - timedelta(hours=5), NOW, used_pct=50)
        self.assertEqual([(r["project"], r["family"], r["share_pct"], r["est_pct"]) for r in rows],
                         [("a", "opus", 60.0, 30.0), ("b", "sonnet", 20.0, 10.0),
                          ("c", "haiku", 10.0, 5.0), (None, None, 10.0, 5.0)])
        self.assertAlmostEqual(sum(r["share_pct"] for r in rows), 100.0)
        self.assertEqual(usage_logs.breakdown(idx, "codex", NOW - timedelta(hours=5), NOW), [])
        text = render.top_text(rows)
        self.assertEqual(text, "by project: a 60% · b 20% · c 10% · other 10%")

    def test_family_filter(self):
        t0 = int(NOW.timestamp() // 60)
        idx = self.index((t0 - 3, "a", "opus", 100), (t0 - 2, "b", "sonnet", 300))
        rows = usage_logs.breakdown(idx, "claude", NOW - timedelta(hours=5), NOW, family="opus")
        self.assertEqual([(r["project"], r["share_pct"]) for r in rows], [("a", 100.0)])

    def test_which_windows_get_a_breakdown(self):
        self.assertEqual(core.breakdown_family("claude", "session"), (True, None))
        self.assertEqual(core.breakdown_family("codex", "weekly"), (True, None))
        self.assertEqual(core.breakdown_family("claude", "weekly_opus"), (True, "opus"))
        self.assertEqual(core.breakdown_family("claude", "weekly_sonnet"), (True, "sonnet"))
        self.assertEqual(core.breakdown_family("codex", "review_weekly"), (False, None))
        self.assertEqual(core.breakdown_family("claude", "weekly_design"), (False, None))

    def test_families(self):
        self.assertEqual(usage_logs.claude_family("claude-opus-4-1"), "opus")
        self.assertEqual(usage_logs.claude_family(None), "other")
        self.assertEqual(usage_logs.codex_family("GPT-5\x1b-codex/"), "gpt-5-codex")


def cov(logged, unlogged, unattributed=0.0):
    return {"logged_pct": logged, "unlogged_pct": unlogged, "unattributed_pct": unattributed,
            "approx": unattributed > 0}


class CoverageTests(unittest.TestCase):
    def test_three_buckets(self):
        # 0 -> 10 at 10 (activity at 5, gap 10): logged; 10 -> 30 (no activity): unlogged;
        # 30 -> 40 (activity at 70, gap 50 > 30): unattributed.
        out = usage_logs.coverage([(10, 10.0), (20, 30.0), (80, 40.0)], [5, 70], 40.0, start_min=0)
        self.assertEqual(out, cov(10.0, 20.0, 10.0))

    def test_long_gap_ending_at_one_local_turn_is_unattributed(self):
        # The reviewer's sim1: cloud use takes the window to 40% over days, then
        # one local turn: not "40% logged".
        start = 0
        turn = 5 * 1440
        out = usage_logs.coverage([(turn, 40.0), (turn + 55, 40.0), (turn + 90, 41.0)], [turn], 41.0,
                                  start_min=start)
        self.assertEqual(out, cov(0.0, 1.0, 40.0))
        self.assertTrue(out["approx"])

    def test_close_meter_readings_in_a_session_are_logged(self):
        # Readings 5 min apart with local token activity between them.
        out = usage_logs.coverage([(0, 10.0), (5, 12.0), (10, 15.0)], [3, 4, 9], 15.0, start_min=0)
        self.assertEqual(out, cov(5.0, 10.0))

    def test_rise_after_last_point_and_sum(self):
        # After the last reading: unattributed with activity after it, else unlogged.
        self.assertEqual(usage_logs.coverage([(10, 10.0)], [12], 16.0, start_min=0), cov(0.0, 10.0, 6.0))
        self.assertEqual(usage_logs.coverage([(10, 10.0)], [], 16.0, start_min=0), cov(0.0, 16.0))
        # A dip (jitter) is not counted twice; the three parts sum to the used %.
        out = usage_logs.coverage([(10, 10.0), (11, 9.0), (12, 12.0)], [12], 12.0, start_min=0)
        self.assertEqual(out, cov(2.0, 10.0))
        for pts, local, used in (([(10, 3.33), (20, 6.67), (90, 10.01)], [15, 50], 10.0),
                                 ([(5, 1.0), (7, 2.0)], [6], 33.3)):
            out = usage_logs.coverage(pts, local, used, start_min=0)
            self.assertAlmostEqual(out["logged_pct"] + out["unlogged_pct"] + out["unattributed_pct"], used, places=6)
        self.assertIsNone(usage_logs.coverage([], [], None))
        self.assertEqual(usage_logs.coverage([], [], 0.0, start_min=0), cov(0.0, 0.0))

    def test_same_minute_points_merged(self):
        out = usage_logs.coverage([(10, 5.0), (10, 8.0), (12, 9.0)], [11], 9.0, start_min=8)
        self.assertEqual(out, cov(1.0, 8.0))

    def window(self, rows, index, resets_at, used, wid="session", family=None, secs=18000, pid="codex"):
        return usage_logs.window_coverage(rows, index, pid, wid, iso(resets_at), secs, used, family=family)

    def test_window_coverage_history_meter_and_other_instances(self):
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        reset = now + timedelta(hours=2)          # window: now - 3h .. now + 2h
        other = now - timedelta(hours=3, minutes=10)  # the previous instance
        m = int(now.timestamp() // 60)

        def row(mins_ago, u, r=reset):
            return {"t": iso(now - timedelta(minutes=mins_ago)), "p": "codex", "w": "session", "u": u, "r": iso(r)}
        rows = [row(200, 90.0, other), row(120, 10.0), row(60, 30.0), row(0, 35.0)]
        events = [[m - 150, "a", "gpt", 1.0, ""], [m - 10, "a", "gpt", 1.0, ""]]
        index = {"codex": {"f": {"events": events, "meter": []}}}
        # 0 -> 10 (activity, gap 60): unattributed; 10 -> 30: unlogged; 30 -> 35 (activity, gap 60): unattributed.
        self.assertEqual(self.window(rows, index, reset, 35.0), cov(0.0, 20.0, 15.0))
        # Meter readings of this instance bracket the local turn closely; readings of
        # another instance or window length are ignored. A reading is not activity itself.
        epoch = int(reset.timestamp())
        index["codex"]["f"]["meter"] = [[m - 12, "rl", 300, 31.0, epoch], [m - 8, "rl", 300, 34.0, epoch],
                                        [m - 80, "rl", 300, 99.0, epoch - 18000],
                                        [m - 70, "rl", 10080, 99.0, epoch], [m - 50, "rl", 300, 30.0, epoch]]
        # ... 30 -> 31 at -12 (no activity in (-50, -12]): unlogged; 31 -> 34 (activity at -10, gap 4): logged.
        self.assertEqual(self.window(rows, index, reset, 35.0), cov(3.0, 22.0, 10.0))

    def test_meter_only_event_is_not_activity(self):
        # A token_count with info null only carries the meter: no local activity.
        log_dir = Path(tempfile.mkdtemp())
        try:
            log = log_dir / "r.jsonl"
            log.write_text('{"timestamp":"2030-01-01T12:00:00.000Z","type":"event_msg","payload":{"type":'
                           '"token_count","info":null,"rate_limits":{"primary":{"used_percent":40.0,'
                           '"window_minutes":300,"resets_at":1893506400}}}}\n')
            entry = usage_logs._read_file(str(log), None, usage_logs._codex_line, time.monotonic() + 5)
        finally:
            shutil.rmtree(log_dir)
        self.assertEqual(entry["events"], [])
        reset = datetime.fromtimestamp(1893506400, timezone.utc)
        out = self.window([], {"codex": {"f": entry}}, reset, 40.0)
        self.assertEqual(out, cov(0.0, 40.0))

    def test_family_window(self):
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        reset = now + timedelta(days=2)
        m = int(now.timestamp() // 60)
        rows = [{"t": iso(now - timedelta(minutes=k)), "p": "claude", "w": "weekly_opus", "u": u, "r": iso(reset)}
                for k, u in ((40, 5.0), (20, 8.0), (0, 12.0))]
        # Sonnet activity doesn't count for the Opus window.
        index = {"claude": {"f": {"events": [[m - 30, "a", "sonnet", 1.0, ""], [m - 5, "a", "opus", 1.0, ""]]}}}
        out = self.window(rows, index, reset, 12.0, wid="weekly_opus", family="opus", secs=7 * 86400, pid="claude")
        self.assertEqual(out, cov(4.0, 8.0))

    def test_huge_reset_epoch_rejected(self):
        entry = {"meter": [], "events": [], "state": {}}
        usage_logs._meter({"primary": {"used_percent": 5.0, "window_minutes": 300, "resets_at": 2 ** 40},
                           "secondary": {"used_percent": 5.0, "window_minutes": 10 ** 6, "resets_at": 1893506400}},
                          1, entry)
        usage_logs._meter({"primary": {"used_percent": float("nan"), "window_minutes": 300,
                                       "resets_at": 1893506400}}, 1, entry)
        self.assertEqual(entry["meter"], [])
        self.assertFalse(usage_logs._valid_entry({"inode": 1, "size": 0, "offset": 0, "state": {}, "events": [],
                                                  "meter": [[1, "rl", 300, 5.0, 2 ** 40]]}))
        self.assertEqual(usage_logs.coverage([(1, 5.0)], [], 5.0, start_min=0), cov(0.0, 5.0))

    def test_meter_stored_only_on_change(self):
        entry = {"meter": [], "events": [], "state": {}}
        rl = lambda u: {"primary": {"used_percent": u, "window_minutes": 300, "resets_at": 1893506400}}  # noqa: E731
        for t, u in ((0, 5.0), (1, 5.0), (2, 5.0), (3, 6.0), (4, 6.0), (3 + usage_logs.METER_KEEP_MINUTES, 6.0)):
            usage_logs._meter(rl(u), t, entry)
        self.assertEqual([(m[0], m[3]) for m in entry["meter"]],
                         [(0, 5.0), (3, 6.0), (3 + usage_logs.METER_KEEP_MINUTES, 6.0)])

    def test_render_unlogged_text(self):
        top = [{"project": "a", "share_pct": 100.0}]
        self.assertEqual(render.top_text(top, cov(60.0, 35.0)), "by project: a 100% — ~35% not from this computer")
        self.assertEqual(render.top_text(top, cov(60.0, 4.9)), "by project: a 100%")
        self.assertEqual(render.top_text(None, cov(0.0, 40.0, 10.0)),
                         "~40% not from this computer · ~10% can't split")
        self.assertEqual(render.coverage_lines(cov(0.0, 40.0, 10.0)),
                         ["~40% not from this computer (web, cloud or another machine)",
                          "~10% can't split (no readings at the time; this computer or elsewhere)"])
        self.assertEqual(render.top_text(None, None), "")


class CollectBreakdownTests(LogsHome):
    def provider(self):
        def fetch(_cfg):
            r = ProviderResult(id="claude", name="Claude", fetched_at=iso(datetime.now(timezone.utc)))
            r.windows = [Window(id="weekly", label="7d", used_pct=40.0, window_seconds=7 * 86400,
                                resets_at=iso(datetime.now(timezone.utc) + timedelta(days=1)))]
            return r
        return mock.Mock(fetch=fetch, NAME="Claude")

    def write_config(self, enabled):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text(f'[breakdown]\nenabled = {"true" if enabled else "false"}\n'
                                 f'claude_logs = "{self.claude}"\ncodex_logs = "{self.codex}"\n')

    def run_collect(self, alpha_cwd="/home/fake/projects/alpha"):
        now = datetime.now(timezone.utc)
        log = self.claude / "p/s.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        text = (FIX / "claude_session.jsonl").read_text().replace("2030-01-01T", now.strftime("%Y-%m-%dT"))
        text = text.replace("/home/fake/projects/alpha", alpha_cwd)
        log.write_text(text.replace("T10:", "T00:").replace("T11:", "T00:"))
        with mock.patch.dict(core.PROVIDERS, {"claude": self.provider()}, clear=True):
            return core.collect(config.load(), force=True)

    def test_collect_attaches_top(self):
        self.write_config(True)
        snap = self.run_collect()
        self.assertEqual(snap["version"], core.SCHEMA_VERSION)
        top = snap["providers"][0]["windows"][0]["top"]
        self.assertEqual([(t["project"], t["share_pct"]) for t in top], [("alpha", 62.5), ("beta", 37.5)])
        # The only reading (40%) comes hours after the local activity: unattributed.
        self.assertEqual(snap["providers"][0]["windows"][0]["coverage"], cov(0.0, 0.0, 40.0))
        # Estimates share only the logged part (none here).
        self.assertEqual([t["est_pct"] for t in top], [0.0, 0.0])
        # 62.5 / 37.5 rounded so they add up to 100 (largest remainder, first on a tie).
        out = render.pretty(snap, color=False)
        self.assertIn("by project (this computer):\n               alpha   63%\n               beta    37%", out)

    def test_per_model_and_review_windows(self):
        self.write_config(True)
        week = iso(datetime.now(timezone.utc) + timedelta(days=1))

        def fetch(_cfg):
            r = ProviderResult(id="claude", name="Claude", fetched_at=iso(datetime.now(timezone.utc)))
            r.windows = [Window(id=wid, label=wid, used_pct=40.0, window_seconds=7 * 86400, resets_at=week)
                         for wid in ("weekly", "weekly_opus", "weekly_haiku", "review_weekly")]
            return r
        self.provider = lambda: mock.Mock(fetch=fetch, NAME="Claude")
        ws = {w["id"]: w for w in self.run_collect()["providers"][0]["windows"]}
        self.assertEqual(len(ws["weekly"]["top"]), 2)
        self.assertEqual([(t["project"], t["family"]) for t in ws["weekly_opus"]["top"]], [("alpha", "opus")])
        self.assertNotIn("top", ws["weekly_haiku"])  # no haiku usage in the window
        self.assertNotIn("top", ws["review_weekly"])

    def test_email_folder_not_in_snapshot(self):
        self.write_config(True)
        snap = self.run_collect(alpha_cwd="/home/fake/me@example.com")
        self.assertEqual(snap["providers"][0]["windows"][0]["top"][0]["project"], "meexample.com")
        self.assertNotIn("@", json.dumps(snap))

    def test_index_update_runs_alongside_fetch(self):
        self.write_config(True)

        def slow_update(*_a, **_k):
            time.sleep(0.4)
            return {"claude": {}, "codex": {}}

        def slow_fetch(cfg):
            time.sleep(0.4)
            return fetch(cfg)
        fetch = self.provider().fetch
        self.provider = lambda: mock.Mock(fetch=slow_fetch, NAME="Claude")
        with mock.patch.object(usage_logs, "update", side_effect=slow_update):
            t = time.monotonic()
            self.run_collect()
            self.assertLess(time.monotonic() - t, 0.75)
        # An update that outlives the fetch deadline is abandoned, not awaited.
        with mock.patch.object(usage_logs, "update", side_effect=slow_update), \
                mock.patch.object(core, "FETCH_DEADLINE_SECONDS", 0.05):
            self.provider = lambda: mock.Mock(fetch=fetch, NAME="Claude")
            t = time.monotonic()
            snap = self.run_collect()
            self.assertLess(time.monotonic() - t, 0.35)
        self.assertNotIn("top", snap["providers"][0]["windows"][0])

    def test_disabled_reads_nothing(self):
        self.write_config(False)
        with mock.patch.object(usage_logs, "update") as update:
            snap = self.run_collect()
        update.assert_not_called()
        self.assertNotIn("top", snap["providers"][0]["windows"][0])

    def test_broken_logs_never_break_collect(self):
        self.write_config(True)
        with mock.patch.object(usage_logs, "update", side_effect=RuntimeError("boom")):
            snap = self.run_collect()
        self.assertEqual(snap["providers"][0]["status"], "ok")
        self.assertNotIn("top", snap["providers"][0]["windows"][0])


def _minute(h, m):
    return int(datetime(2030, 1, 1, h, m, tzinfo=timezone.utc).timestamp() // 60)


class ScanTests(LogsHome):
    """scan(): raw token records over a period, read on demand."""
    SINCE, UNTIL = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc), NOW

    def scan(self, since=None, until=None, **kw):
        return usage_logs.scan(self.bcfg, since or self.SINCE, until or self.UNTIL, **kw)

    def rows(self, res):
        return sorted((r.ts_minute, r.provider, r.project, r.family, r.tok, r.is_subagent, r.is_first)
                      for r in res.records)

    def test_claude_raw_tokens_subagent_and_first(self):
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/s1.jsonl")
        self.place("claude_subagent.jsonl", self.claude / "-home-fake-alpha/s1/subagents/a1.jsonl")
        res = self.scan(providers=("claude",))
        self.assertEqual(self.rows(res), [
            # msg A streamed twice: once, at the larger usage. Synthetic zero row skipped.
            (_minute(10, 0), "claude", "alpha", "opus", (100.0, 0.0, 1000.0, 20.0), False, True),
            (_minute(10, 10), "claude", "alpha", "haiku", (50.0, 0.0, 0.0, 10.0), True, False),
            (_minute(11, 30), "claude", "beta", "sonnet", (200.0, 0.0, 0.0, 20.0), False, False),
        ])
        self.assertEqual((res.files_scanned, res.partial), (2, False))
        self.assertEqual(len({r.file_ix for r in res.records}), 2)

    def test_claude_sidechain_lines_are_subagent_and_never_first(self):
        # isSidechain alone (no subagents/ folder) marks a line as subagent work;
        # cache_creation_input_tokens counts, the cache_creation sub-dict is ignored.
        self.place("claude_sidechain.jsonl", self.claude / "-home-fake-alpha/s2.jsonl")
        self.assertEqual(self.rows(self.scan(providers=("claude",))), [
            (_minute(10, 20), "claude", "alpha", "sonnet", (30.0, 2000.0, 500.0, 40.0), True, False),
            (_minute(10, 25), "claude", "alpha", "sonnet", (10.0, 0.0, 2500.0, 20.0), True, False),
        ])

    def test_codex_raw_tokens_and_first(self):
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout.jsonl")
        self.assertEqual(self.rows(self.scan(providers=("codex",))), [
            # (uncached input, cache write, cached input, output); the repeated event counts nothing.
            (_minute(12, 1), "codex", "gamma", "gpt-9-codex", (600.0, 0.0, 400.0, 100.0), False, True),
            (_minute(12, 10), "codex", "gamma", "gpt-9-codex", (300.0, 0.0, 200.0, 50.0), False, False),
        ])

    def test_codex_subagent_and_cache_write(self):
        # The first session_meta has source {"subagent": ...}; the parent's
        # copied session_meta after it does not make it a main session.
        self.place("codex_subagent.jsonl", self.codex / "2030/01/01/rollout-sub.jsonl")
        self.assertEqual(self.rows(self.scan(providers=("codex",))), [
            # Starts from the parent's running total: only last_token_usage counts
            # (cache write 1500 - (1500 - 1000) = 1000). Cached and cache-written
            # tokens are part of input_tokens: uncached = 2000 - 500 - 1000.
            (_minute(12, 31), "codex", "gamma", "gpt-9-codex", (500.0, 1000.0, 500.0, 100.0), True, False),
            (_minute(12, 35), "codex", "gamma", "gpt-9-codex", (0.0, 200.0, 800.0, 60.0), True, False),
        ])

    def test_codex_tokens_sum_to_total_tokens(self):
        # sum(tok) is each turn's total_tokens delta (last_token_usage.total_tokens
        # here): cache writes are not counted twice.
        self.place("codex_subagent.jsonl", self.codex / "2030/01/01/rollout-sub.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout.jsonl")
        got = sorted((r.ts_minute, sum(r.tok)) for r in self.scan(providers=("codex",)).records)
        self.assertEqual(got, [(_minute(12, 1), 1100.0), (_minute(12, 10), 550.0),
                               (_minute(12, 31), 2100.0), (_minute(12, 35), 1060.0)])

    def test_units_match_the_index(self):
        # The index (breakdown) and scan() share one parser: same turns, same units.
        for fx in ("claude_session", "claude_subagent", "claude_sidechain"):
            self.place(f"{fx}.jsonl", self.claude / f"-home-fake-alpha/{fx}.jsonl")
        for fx in ("codex_session", "codex_subagent", "codex_resumed", "codex_meter"):
            self.place(f"{fx}.jsonl", self.codex / f"2030/01/01/{fx}.jsonl")
        idx = self.update()
        res = self.scan()
        for src in ("claude", "codex"):
            want = sorted((e[0], e[1], e[2], e[3]) for e in self.events(idx, src))
            got = sorted((r.ts_minute, r.project, r.family, usage_logs._units(src, r.family, r.tok))
                         for r in res.records if r.provider == src)
            self.assertEqual(got, want)
        # Codex index state keeps its format (no cache-write total, no subagent flag).
        for entry in idx["codex"].values():
            self.assertLessEqual(set(entry["state"]), {"project", "family", "tot"})
            self.assertEqual(len(entry["state"]["tot"]), 4)

    def test_dedup_across_files_keeps_largest(self):
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout-a.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout-b.jsonl")
        res = self.scan(providers=("codex",))
        self.assertEqual(len(res.records), 2)
        self.assertEqual(sum(r.is_first for r in res.records), 1)
        # Claude: a larger usage for the same message in another file wins.
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        bigger = (FIX / "claude_session.jsonl").read_text().replace('"output_tokens":20}', '"output_tokens":99}')
        (self.claude / "p/s2.jsonl").write_text(bigger)
        os.utime(self.claude / "p/s2.jsonl", (NOW.timestamp(), NOW.timestamp()))
        recs = self.scan(providers=("claude",)).records
        self.assertEqual(sorted(r.tok[3] for r in recs), [99.0, 99.0])

    def test_time_range(self):
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        res = self.scan(since=datetime(2030, 1, 1, 10, 0, tzinfo=timezone.utc),
                        until=datetime(2030, 1, 1, 11, 30, tzinfo=timezone.utc), providers=("claude",))
        self.assertEqual([(r.ts_minute, r.is_first) for r in res.records], [(_minute(10, 0), True)])
        # is_first belongs to the session's real first turn, even outside the range.
        res = self.scan(since=datetime(2030, 1, 1, 11, 0, tzinfo=timezone.utc), providers=("claude",))
        self.assertEqual([(r.ts_minute, r.is_first) for r in res.records], [(_minute(11, 30), False)])

    def test_old_files_skipped_but_set_oldest(self):
        self.place("claude_session.jsonl", self.claude / "p/new.jsonl")
        self.place("claude_session.jsonl", self.claude / "p/old.jsonl", when=NOW - timedelta(days=40))
        res = self.scan(providers=("claude",))
        self.assertEqual(res.files_scanned, 1)
        self.assertEqual(res.oldest, {"claude": (NOW - timedelta(days=40)).astimezone().date().isoformat()})
        self.assertEqual(self.scan(providers=("codex",)).oldest, {"codex": None})

    def test_symlink_skipped(self):
        real = self.place("claude_session.jsonl", self.base / "elsewhere/s.jsonl")
        (self.claude / "p").mkdir(parents=True)
        (self.claude / "p/link.jsonl").symlink_to(real)
        res = self.scan(providers=("claude",))
        self.assertEqual((res.records, res.files_scanned), ([], 0))

    def test_file_over_cap_is_partial(self):
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        cap = len((FIX / "claude_session.jsonl").read_bytes().split(b"\n", 2)[0]) + 700
        with mock.patch.object(usage_logs, "SCAN_CAP", cap):
            res = self.scan(providers=("claude",))
        self.assertTrue(res.partial)
        self.assertLess(len(res.records), 2)

    def test_overlong_line_skipped(self):
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        lines = (FIX / "claude_session.jsonl").read_bytes().split(b"\n")
        limit = len(lines[2]) - 1   # only msg A's second (larger, output 20) copy is longer
        self.assertEqual(sum(len(ln) > limit for ln in lines), 1)
        with mock.patch.object(usage_logs, "MAX_LINE", limit):
            res = self.scan(providers=("claude",))
        self.assertEqual(sorted((r.ts_minute, r.tok[3]) for r in res.records),
                         [(_minute(10, 0), 10.0), (_minute(11, 30), 20.0)])
        self.assertFalse(res.partial)

    def test_deadline_is_partial(self):
        self.place("claude_session.jsonl", self.claude / "p/s1.jsonl")
        res = self.scan(deadline=time.monotonic() - 1)
        self.assertTrue(res.partial)
        self.assertEqual(res.records, [])

    def test_no_text_ids_or_paths(self):
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/s1.jsonl")
        self.place("claude_subagent.jsonl", self.claude / "-home-fake-alpha/s1/subagents/agent-a1.jsonl")
        self.place("claude_sidechain.jsonl", self.claude / "-home-fake-alpha/s2.jsonl")
        self.place("codex_subagent.jsonl", self.codex / "2030/01/01/rollout-sess-SECRET.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout.jsonl")
        res = self.scan()
        self.assertEqual(len(res.records), 9)
        dump = repr(res)
        for s in SECRETS + (str(self.base), "rollout", "subagents", "-home-"):
            self.assertNotIn(s, dump)
        for r in res.records:
            self.assertIsInstance(r.file_ix, int)
            self.assertTrue(all(isinstance(v, float) for v in r.tok))


if __name__ == "__main__":
    unittest.main()
