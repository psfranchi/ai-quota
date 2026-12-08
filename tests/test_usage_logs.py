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

from ai_credits import config, core, paths, render, usage_logs  # noqa: E402
from ai_credits.model import ProviderResult, Window, iso  # noqa: E402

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

    def test_index_holds_no_text_ids_or_paths(self):
        self.place("claude_session.jsonl", self.claude / "-home-fake-alpha/sess-SECRET-1.jsonl")
        self.place("codex_session.jsonl", self.codex / "2030/01/01/rollout-SECRET.jsonl")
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
        self.assertEqual(text, "of logged use: a 60% · b 20% · c 10% · other 10%")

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
        self.assertIn("of logged use: alpha 62% · beta 38%", render.pretty(snap, color=False))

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


if __name__ == "__main__":
    unittest.main()
