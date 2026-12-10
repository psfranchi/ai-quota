"""One-time move of the pre-0.6.1 `ai-credits` data folders to `ai-quota`.
Temp HOME / XDG dirs only: the real ~/.config, ~/.cache and ~/.local/state are never touched."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import cli, paths  # noqa: E402


class MigrateLegacyTests(unittest.TestCase):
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
        for kind in ("config", "cache", "state"):
            (self.base / kind).mkdir()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def old(self, kind):
        return self.base / kind / "ai-credits"

    def new(self, kind):
        return self.base / kind / "ai-quota"

    def make_old(self, kind, name="data", text="old"):
        d = self.old(kind)
        d.mkdir(mode=0o700, exist_ok=True)
        (d / name).write_text(text)
        return d

    def test_pairs_follow_xdg_dirs(self):
        self.assertEqual(paths.legacy_pairs(), [(self.old(k), self.new(k)) for k in ("config", "cache", "state")])
        self.assertEqual(paths.config_dir(), self.new("config"))

    def test_moves_all_three(self):
        self.make_old("config", "config.toml", "[general]\n")
        self.make_old("cache", "notified.json", "{}")
        self.make_old("state", "history.jsonl", "{}\n")
        moved = paths.migrate_legacy()
        self.assertEqual(moved, paths.legacy_pairs())
        self.assertEqual((self.new("config") / "config.toml").read_text(), "[general]\n")
        self.assertEqual((self.new("cache") / "notified.json").read_text(), "{}")
        self.assertEqual((self.new("state") / "history.jsonl").read_text(), "{}\n")
        for kind in ("config", "cache", "state"):
            self.assertFalse(os.path.lexists(self.old(kind)))
        self.assertEqual(paths.legacy_leftovers(), [])

    def test_existing_new_dir_is_never_overwritten_or_merged(self):
        self.make_old("config", "config.toml", "old")
        self.new("config").mkdir()
        (self.new("config") / "config.toml").write_text("new")
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertEqual((self.new("config") / "config.toml").read_text(), "new")
        self.assertEqual((self.old("config") / "config.toml").read_text(), "old")
        self.assertEqual(sorted(p.name for p in self.new("config").iterdir()), ["config.toml"])
        self.assertEqual(paths.legacy_leftovers(), [(self.old("config"), self.new("config"))])

    def test_empty_new_dir_is_not_replaced(self):
        self.make_old("cache")
        self.new("cache").mkdir()
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertEqual(list(self.new("cache").iterdir()), [])
        self.assertTrue((self.old("cache") / "data").exists())

    def test_new_path_as_symlink_counts_as_existing(self):
        self.make_old("state")
        self.new("state").symlink_to(self.base / "nowhere")  # dangling
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertTrue(os.path.islink(self.new("state")))
        self.assertTrue(self.old("state").is_dir())

    def test_symlinked_old_dir_is_ignored(self):
        target = self.base / "elsewhere"
        target.mkdir()
        (target / "secret").write_text("x")
        self.old("cache").symlink_to(target)
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertFalse(os.path.lexists(self.new("cache")))
        self.assertTrue(os.path.islink(self.old("cache")))
        self.assertEqual((target / "secret").read_text(), "x")

    def test_old_regular_file_is_ignored(self):
        self.old("config").write_text("not a folder")
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertFalse(os.path.lexists(self.new("config")))

    def test_old_dir_of_another_user_is_ignored(self):
        self.make_old("config")
        with mock.patch.object(paths.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(paths.migrate_legacy(), [])
        self.assertFalse(os.path.lexists(self.new("config")))
        self.assertTrue(self.old("config").is_dir())

    def test_idempotent(self):
        self.make_old("config", "config.toml", "[general]\n")
        self.assertEqual(len(paths.migrate_legacy()), 1)
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertEqual((self.new("config") / "config.toml").read_text(), "[general]\n")

    def test_nothing_to_do(self):
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertEqual(paths.legacy_leftovers(), [])

    def test_rename_error_is_skipped(self):
        self.make_old("config")
        self.make_old("cache")
        real = os.rename
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) == 1:
                raise PermissionError("denied")
            return real(src, dst)

        with mock.patch.object(paths.os, "rename", side_effect=flaky):
            moved = paths.migrate_legacy()
        self.assertEqual(moved, [(self.old("cache"), self.new("cache"))])
        self.assertTrue(self.old("config").is_dir())

    def old_bin(self, live=True):
        target = self.base / "old-copy/bin/ai-credits"
        if live:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("#!/bin/sh\n")
        link = self.base / "home/.local/bin/ai-credits"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)  # not live: dangling, as after renaming the checkout
        return link

    def test_dangling_old_link_does_not_block(self):
        self.make_old("config", "config.toml", "[general]\n")
        self.old_bin(live=False)
        self.assertFalse(paths.old_install_present())
        self.assertEqual(paths.migrate_legacy(), [(self.old("config"), self.new("config"))])

    def test_old_dir_writable_by_others_is_ignored(self):
        for mode in (0o720, 0o702):
            with self.subTest(mode=oct(mode)):
                d = self.make_old("state")
                d.chmod(mode)
                self.assertEqual(paths.migrate_legacy(), [])
                self.assertFalse(os.path.lexists(self.new("state")))
                self.assertEqual(paths.legacy_leftovers(), [(self.old("state"), self.new("state"))])
        rc, out = self.run_cli("doctor")
        self.assertEqual(rc, 1)
        self.assertIn("writable by others", out)

    def test_notified_moves_into_existing_new_cache(self):
        self.make_old("cache", "notified.json", '{"old": 1}')
        (self.old("cache") / "logindex.json").write_text("{}")
        self.new("cache").mkdir()
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertEqual((self.new("cache") / "notified.json").read_text(), '{"old": 1}')
        self.assertFalse(os.path.lexists(self.old("cache") / "notified.json"))
        self.assertTrue((self.old("cache") / "logindex.json").exists())  # the rest stays, doctor notes it
        self.assertEqual(sorted(p.name for p in self.new("cache").iterdir()), ["notified.json"])

    def test_notified_never_overwrites_or_follows_symlinks(self):
        self.make_old("cache", "notified.json", "old")
        self.new("cache").mkdir()
        (self.new("cache") / "notified.json").write_text("new")
        paths.migrate_legacy()
        self.assertEqual((self.new("cache") / "notified.json").read_text(), "new")
        self.assertEqual((self.old("cache") / "notified.json").read_text(), "old")
        # A symlinked notified.json is left alone.
        (self.new("cache") / "notified.json").unlink()
        (self.old("cache") / "notified.json").unlink()
        (self.old("cache") / "notified.json").symlink_to(self.base / "elsewhere")
        paths.migrate_legacy()
        self.assertFalse(os.path.lexists(self.new("cache") / "notified.json"))
        self.assertTrue(os.path.islink(self.old("cache") / "notified.json"))

    def test_notified_only_for_the_cache_folder(self):
        self.make_old("state", "notified.json", "x")
        self.new("state").mkdir()
        paths.migrate_legacy()
        self.assertFalse(os.path.lexists(self.new("state") / "notified.json"))

    def test_notified_waits_for_old_install_and_a_movable_old_cache(self):
        self.make_old("cache", "notified.json", "x")
        self.new("cache").mkdir()
        link = self.old_bin()
        paths.migrate_legacy()
        self.assertFalse(os.path.lexists(self.new("cache") / "notified.json"))
        link.unlink()
        self.old("cache").chmod(0o722)
        paths.migrate_legacy()
        self.assertFalse(os.path.lexists(self.new("cache") / "notified.json"))

    def test_waits_while_old_install_is_present(self):
        self.make_old("config", "config.toml", "[general]\n")
        link = self.old_bin()
        self.assertTrue(paths.old_install_present())
        self.assertEqual(paths.migrate_legacy(), [])
        self.assertTrue(self.old("config").is_dir())
        self.assertFalse(os.path.lexists(self.new("config")))
        link.unlink()  # install.sh removed it
        self.assertEqual(paths.migrate_legacy(), [(self.old("config"), self.new("config"))])

    def run_cli(self, *argv, err=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err or io.StringIO()):
            rc = cli.main(list(argv))
        return rc, out.getvalue()

    def test_cli_reports_each_move_on_stderr(self):
        self.make_old("config", "config.toml", "[general]\n")
        self.make_old("state")
        err = io.StringIO()
        rc, out = self.run_cli("init-config", err=err)
        self.assertEqual(rc, 0)
        self.assertNotIn("moved", out)
        self.assertEqual(err.getvalue().splitlines(), [
            f"ai-quota: moved old data folder {self.old('config')} to {self.new('config')}",
            f"ai-quota: moved old data folder {self.old('state')} to {self.new('state')}"])

    def test_cli_migrates_before_anything_else(self):
        self.make_old("config", "config.toml", "[general]\nwarn_pct = 61\n")
        rc, out = self.run_cli("init-config")
        self.assertEqual(rc, 0)
        self.assertIn("already exists", out)  # the moved config, not a fresh default
        self.assertIn("warn_pct = 61", (self.new("config") / "config.toml").read_text())
        self.assertFalse(os.path.lexists(self.old("config")))

    def test_doctor_reports_leftover(self):
        self.make_old("state")
        self.new("state").mkdir()
        rc, out = self.run_cli("doctor")
        self.assertEqual(rc, 1)
        self.assertIn(f"old data folder {self.old('state')} was not moved", out)
        self.assertIn("it already exists", out)
        self.assertIn("history.jsonl / reports.jsonl live there and must be merged by hand", out)

    def test_doctor_old_install_present_is_a_failure(self):
        self.make_old("state")
        link = self.old_bin()
        rc, out = self.run_cli("doctor")
        self.assertEqual(rc, 1)
        self.assertIn(f"old install still present: remove {link} (rm {link})", out)
        self.assertIn("re-run ./install.sh", out)
        self.assertNotIn("old data folder", out)

    def test_doctor_cache_leftover_is_a_note(self):
        rc_clean, _ = self.run_cli("doctor")
        self.make_old("cache")
        self.new("cache").mkdir()
        rc, out = self.run_cli("doctor")
        self.assertEqual(rc, rc_clean)
        self.assertIn(f"note: old cache folder {self.old('cache')} is left over", out)
        self.assertNotIn("old data folder", out)

    def test_guard_only_moves_temp_folders(self):
        self.make_old("config")
        with mock.patch.object(_guard, "TEMP", Path("/nonexistent-ai-quota-temp")):
            self.assertEqual(paths.migrate_legacy(), [])
        with mock.patch.object(_guard, "REAL_HOME", self.base):  # a real home under the temp dir
            self.assertEqual(paths.migrate_legacy(), [])
        self.assertTrue(self.old("config").is_dir())
        self.assertEqual(len(paths.migrate_legacy()), 1)  # the guard itself lets temp folders move

    def test_guard_resolves_a_symlinked_real_home(self):
        # macOS: the temp dir is /var/folders/... but resolves to /private/var/...;
        # a real home given through the symlink must still count as under the temp dir.
        real = self.base / "real"
        (real / "config" / "ai-credits").mkdir(parents=True, mode=0o700)
        link = self.base / "link"
        link.symlink_to(real, target_is_directory=True)
        xdg = {f"XDG_{k.upper()}_HOME": str(real / k) for k in ("config", "cache", "state")}
        with mock.patch.dict(os.environ, xdg), \
                mock.patch.object(_guard, "TEMP", real.resolve()), \
                mock.patch.object(_guard, "REAL_HOME", link / "home"):
            self.assertEqual(paths.migrate_legacy(), [])
        self.assertTrue((real / "config" / "ai-credits").is_dir())

    def test_guard_never_migrates_under_the_real_home(self):
        # The test guard skips any migration that would touch the real home.
        fake = _guard.REAL_HOME / ".config"
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(fake)}), \
                mock.patch.object(os, "rename") as rename:
            self.assertEqual(paths.migrate_legacy(), [])
        rename.assert_not_called()


if __name__ == "__main__":
    unittest.main()
