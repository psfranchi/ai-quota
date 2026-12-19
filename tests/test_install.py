"""install.sh in a sandbox: temp HOME, temp git repo, and a PATH without
gsettings / gnome-extensions, so the real desktop and ~/.local are never touched.
The PATH holds only POSIX tools (no find, realpath, readlink, sort...), which
shows the scripts also run with macOS's BSD userland."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

ROOT = Path(__file__).resolve().parents[1]
UUID = "ai-quota@psfranchi.github.io"
OLD_UUID = "ai-credits@local"  # the name before v0.6.1; install.sh cleans it up
# Everything install.sh (and the launcher it runs) needs, and nothing more.
TOOLS = ("bash", "env", "git", "python3", "tar", "mkdir", "rm", "ln", "mv", "date",
         "basename", "dirname", "rmdir", "uname", "grep", "cp", "chmod")
MARKER = "# ai-quota-swiftbar-plugin"
PLUGIN = "ai-quota.5m.sh"
OLD_MARKER = "# ai-credits-swiftbar-plugin"
OLD_PLUGIN = "ai-credits.5m.sh"
MISSING = [t for t in TOOLS if shutil.which(t) is None]


def _decimal_comma_locale():
    try:
        out = subprocess.run(["locale", "-a"], capture_output=True, text=True, timeout=10).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    for name in ("de_DE.utf8", "en_DK.utf8", "pt_BR.utf8", "da_DK.utf8", "fr_FR.utf8"):
        if name in out:
            return name
    return None


DECIMAL_COMMA = _decimal_comma_locale()


@unittest.skipIf(MISSING, f"missing tools: {MISSING}")
class InstallSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.shims = base / "shims"
        self.shims.mkdir()
        for tool in TOOLS:
            (self.shims / tool).symlink_to(shutil.which(tool))
        for absent in ("gsettings", "gnome-extensions", "find", "realpath", "readlink", "defaults"):
            self.assertIsNone(shutil.which(absent, path=str(self.shims)))
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.shims),
            "LANG": "C",
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            # The Linux branch, also on a macOS runner (the Darwin tests set it explicitly).
            "AI_QUOTA_OS": "Linux",
        }
        self.repo = base / "repo"
        self.repo.mkdir()
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for d in ("bin", "src", "extension", "macos", "agent-skill"):
            shutil.copytree(ROOT / d, self.repo / d, ignore=ignore, symlinks=True)
        for f in ("install.sh", "uninstall.sh", ".gitignore"):
            shutil.copy2(ROOT / f, self.repo / f)
        self.git("init", "-q")
        self.commit("v1")
        self.share = self.home / ".local/share/ai-quota"
        self.bin_link = self.home / ".local/bin/ai-quota"
        self.ext_link = self.home / ".local/share/gnome-shell/extensions" / UUID
        self.old_share = self.home / ".local/share/ai-credits"
        self.old_bin_link = self.home / ".local/bin/ai-credits"
        self.old_ext_link = self.home / ".local/share/gnome-shell/extensions" / OLD_UUID

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
             "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)

    def rev(self):
        return self.git("rev-parse", "HEAD")

    def install(self, *args):
        self.assertTrue(self.env["HOME"].startswith(self.tmp.name))
        return subprocess.run(["bash", str(self.repo / "install.sh"), *args], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, timeout=60)

    def uninstall(self):
        self.assertTrue(self.env["HOME"].startswith(self.tmp.name))
        return subprocess.run(["bash", str(self.repo / "uninstall.sh")], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, timeout=60)

    def fake_gsettings(self, enabled):
        """A gsettings stand-in that logs its calls; never the real desktop."""
        log = Path(self.tmp.name) / "gsettings.log"
        shim = self.shims / "gsettings"
        shim.write_text(f"#!{shutil.which('bash')}\n"
                        f"echo \"$*\" >> '{log}'\n"
                        f"[ \"$1\" = get ] && echo \"{enabled}\"\n"
                        "exit 0\n")
        shim.chmod(0o755)
        return log

    def copies(self):
        return sorted(p.name for p in self.share.iterdir()) if self.share.exists() else []

    def fake_copy(self, name, age_hours):
        d = self.share / name
        d.mkdir(parents=True)
        t = d.stat().st_mtime - age_hours * 3600
        os.utime(d, (t, t))

    def test_pinned_install(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        rev = self.rev()
        copy = self.share / rev[:12]
        self.assertEqual((copy / "REVISION").read_text().strip(), rev)
        self.assertEqual(self.bin_link.resolve(), (copy / "bin/ai-quota").resolve())
        self.assertEqual(self.ext_link.resolve(), (copy / "extension" / UUID).resolve())
        self.assertTrue((self.home / ".config/ai-quota/config.toml").exists())

    def test_dirty_tree_refused(self):
        (self.repo / "src/ai_quota/__init__.py").write_text('__version__ = "9"\n')
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("commit first", r.stderr)
        self.git("checkout", "--", "src")
        (self.repo / "src/untracked.py").write_text("")
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("commit first", r.stderr)
        self.assertFalse(self.bin_link.exists())

    def test_prune_keeps_current_plus_two(self):
        olds = ["aaaaaaaaaaa1", "aaaaaaaaaaa2", "aaaaaaaaaaa3", "aaaaaaaaaaa4"]
        for age, name in enumerate(olds, start=1):
            self.fake_copy(name, age)
        for keep in ("backup-ai-quota-20260101000000", "notes", "zzzzzzzzzzzz", "abc"):
            self.fake_copy(keep, 100)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        cur = self.rev()[:12]
        self.assertEqual(self.copies(), sorted([cur, "aaaaaaaaaaa1", "aaaaaaaaaaa2",
                                                "backup-ai-quota-20260101000000", "notes",
                                                "zzzzzzzzzzzz", "abc"]))
        self.assertIn("Removed old copy", r.stdout)
        self.assertNotIn("backup-", r.stdout)

    def test_prune_across_real_revisions(self):
        revs = []
        for i in range(5):
            if i:
                (self.repo / "src/marker.txt").write_text(str(i))
                self.commit(f"v{i + 1}")
            r = self.install()
            self.assertEqual(r.returncode, 0, r.stderr)
            revs.append(self.rev()[:12])
            os.utime(self.share / revs[-1], (1_000_000 + i, 1_000_000 + i))
        self.assertEqual(self.copies(), sorted(revs[-3:]))
        self.assertEqual(self.bin_link.resolve(), (self.share / revs[-1] / "bin/ai-quota").resolve())

    def test_dev_links_working_tree_without_pruning(self):
        for age, name in enumerate(["bbbbbbbbbbb1", "bbbbbbbbbbb2", "bbbbbbbbbbb3", "bbbbbbbbbbb4"], 1):
            self.fake_copy(name, age)
        before = self.copies()
        r = self.install("--dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.bin_link.resolve(), (self.repo / "bin/ai-quota").resolve())
        self.assertEqual(self.ext_link.resolve(), (self.repo / "extension" / UUID).resolve())
        self.assertEqual(self.copies(), before)

    def test_prune_order_follows_installed_at(self):
        revs = []
        for i in range(3):
            if i:
                (self.repo / "src/marker.txt").write_text(str(i))
                self.commit(f"v{i + 1}")
            r = self.install()
            self.assertEqual(r.returncode, 0, r.stderr)
            revs.append(self.rev())
        # Reinstalling the oldest revision makes it the most recently installed,
        # even though its folder mtime is made the oldest of all.
        self.git("checkout", "-q", revs[0])
        self.assertEqual(self.install().returncode, 0)
        for n, rev in enumerate(revs):
            t = 1_000_000 + (0 if n == 0 else 10 * n)
            os.utime(self.share / rev[:12], (t, t))
        self.assertTrue((self.share / revs[0][:12] / "INSTALLED_AT").exists())
        self.git("checkout", "-q", "-")
        (self.repo / "src/marker.txt").write_text("4")
        self.commit("v4")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        # By mtime revs[1] would survive; by INSTALLED_AT the reinstalled revs[0] does.
        self.assertEqual(self.copies(), sorted([self.rev()[:12], revs[0][:12], revs[2][:12]]))

    @unittest.skipUnless(DECIMAL_COMMA, "no decimal-comma locale installed")
    def test_prune_is_locale_independent(self):
        # Two pre-v0.3 copies (mtime only, a fractional %T@ would sort wrongly
        # under a decimal-comma locale) and two newer copies with INSTALLED_AT.
        self.fake_copy("aaaaaaaaaaa1", 48)
        self.fake_copy("aaaaaaaaaaa2", 47)
        for name, ts in (("bbbbbbbbbbb1", "%d.000000001"), ("bbbbbbbbbbb2", "%d.5")):
            self.fake_copy(name, 1)
            (self.share / name / "INSTALLED_AT").write_text((ts % (time.time() - 60)) + "\n")
        self.env["LC_ALL"] = DECIMAL_COMMA
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.copies(), sorted([self.rev()[:12], "bbbbbbbbbbb1", "bbbbbbbbbbb2"]))

    def test_uninstall_keeps_backups_and_real_files(self):
        self.bin_link.parent.mkdir(parents=True)
        self.bin_link.write_text("my own script\n")  # a real file: moved to backup-* by install
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        backups = [n for n in self.copies() if n.startswith("backup-")]
        self.assertEqual(len(backups), 1)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.bin_link))
        self.assertFalse(os.path.lexists(self.ext_link))
        self.assertEqual(self.copies(), backups)
        self.assertIn("backup-", r.stderr)
        self.assertEqual((self.share / backups[0]).read_text(), "my own script\n")

        # A real (non-link) ai-quota binary is left alone; no gsettings on PATH, so no call.
        self.bin_link.write_text("not ours\n")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.bin_link.read_text(), "not ours\n")
        self.assertIn("not a symlink", r.stderr)

    def test_uninstall_removes_only_links_to_us(self):
        # Pinned links (into $SHARE) and --dev links (into this checkout) are ours.
        for args in ((), ("--dev",)):
            r = self.install(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = self.uninstall()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.lexists(self.bin_link), args)
            self.assertFalse(os.path.lexists(self.ext_link), args)
        # A link to somewhere else (e.g. another tool's ai-quota) is kept.
        other = Path(self.tmp.name) / "other-tool"
        other.write_text("#!/bin/sh\n")
        self.bin_link.symlink_to(other)
        self.ext_link.parent.mkdir(parents=True, exist_ok=True)
        self.ext_link.symlink_to(Path(self.tmp.name))
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.readlink(self.bin_link), str(other))
        self.assertEqual(os.readlink(self.ext_link), self.tmp.name)
        self.assertIn("not installed by us", r.stderr)

    def test_uninstall_keeps_dotdot_link(self):
        # A target with ".." in it is never trusted, even if it lands in our copy.
        self.assertEqual(self.install().returncode, 0)
        rev = self.rev()[:12]
        self.bin_link.unlink()
        self.bin_link.symlink_to(self.share / rev / ".." / rev / "bin/ai-quota")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.lexists(self.bin_link))
        self.assertFalse(os.path.lexists(self.ext_link))
        self.assertIn("not installed by us", r.stderr)

    def test_uninstall_dev_via_symlinked_checkout(self):
        # --dev installed from a symlinked path to the checkout is still ours.
        alias = Path(self.tmp.name) / "alias"
        alias.symlink_to(self.repo)
        r = subprocess.run(["bash", str(alias / "install.sh"), "--dev"], cwd=alias, env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.bin_link))
        self.assertFalse(os.path.lexists(self.ext_link))

    def test_uninstall_removes_empty_share_and_enabled_extension(self):
        self.assertEqual(self.install().returncode, 0)
        log = self.fake_gsettings(f"['other@x', '{UUID}']")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.share.exists())
        calls = log.read_text().splitlines()
        self.assertEqual(calls, ["get org.gnome.shell enabled-extensions",
                                 "set org.gnome.shell enabled-extensions ['other@x']"])


    # ---------- the old (pre-0.6.1) ai-credits install ----------

    def fake_old_install(self, rev="0123456789ab"):
        """An ai-credits v0.6.0 pinned install: a copy, a backup and both links into it."""
        copy = self.old_share / rev
        (copy / "bin").mkdir(parents=True)
        (copy / "bin/ai-credits").write_text("#!/bin/sh\n")
        (copy / "extension" / OLD_UUID).mkdir(parents=True)
        (self.old_share / "backup-ai-credits-20260101000000").write_text("my own script\n")
        self.old_bin_link.parent.mkdir(parents=True, exist_ok=True)
        self.old_ext_link.parent.mkdir(parents=True, exist_ok=True)
        self.old_bin_link.symlink_to(copy / "bin/ai-credits")
        self.old_ext_link.symlink_to(copy / "extension" / OLD_UUID)
        return copy

    def test_install_removes_old_pinned_install(self):
        old_copy = self.fake_old_install()
        log = self.fake_gsettings(f"['other@x', '{OLD_UUID}']")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.old_bin_link))
        self.assertFalse(os.path.lexists(self.old_ext_link))
        self.assertFalse(old_copy.exists())
        # backup-* is kept, so is the folder holding it.
        self.assertEqual(sorted(p.name for p in self.old_share.iterdir()), ["backup-ai-credits-20260101000000"])
        self.assertIn("Kept", r.stderr)
        self.assertTrue(self.bin_link.exists())
        self.assertTrue(self.ext_link.exists())
        # The old extension is dropped first, the new one added at the end.
        self.assertEqual(log.read_text().splitlines(),
                         ["get org.gnome.shell enabled-extensions",
                          "set org.gnome.shell enabled-extensions ['other@x']",
                          "get org.gnome.shell enabled-extensions",
                          f"set org.gnome.shell enabled-extensions ['other@x', '{UUID}']"])
        # The kept backup is mentioned once, not on every install.
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Kept", r.stderr)

    def test_install_disables_old_extension_before_migrating(self):
        self.fake_old_install()
        old_cfg = self.home / ".config/ai-credits"
        old_cfg.mkdir(parents=True, mode=0o700)
        (old_cfg / "config.toml").write_text("[general]\nwarn_pct = 61\n")
        new_cfg = self.home / ".config/ai-quota"
        log = Path(self.tmp.name) / "gsettings.log"
        shim = self.shims / "gsettings"
        # Logs whether the data had moved yet when gsettings ran.
        shim.write_text(f"#!{shutil.which('bash')}\n"
                        f"if [ -e '{new_cfg}' ]; then s=after; else s=before; fi\n"
                        f"echo \"$s $*\" >> '{log}'\n"
                        f"[ \"$1\" = get ] && echo \"['{OLD_UUID}']\"\n"
                        "exit 0\n")
        shim.chmod(0o755)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = log.read_text().splitlines()
        self.assertEqual(calls[:2], ["before get org.gnome.shell enabled-extensions",
                                     "before set org.gnome.shell enabled-extensions []"])
        self.assertIn("warn_pct = 61", (new_cfg / "config.toml").read_text())
        self.assertFalse(os.path.lexists(old_cfg))
        self.assertIn(f"moved old data folder {old_cfg} to {new_cfg}", r.stderr)
        self.assertNotIn("moved old data folder", r.stdout)

    def test_failed_init_config_keeps_old_copies(self):
        old_copy = self.fake_old_install()
        (self.home / ".config").mkdir()
        (self.home / ".config/ai-quota").write_text("not a folder")  # init-config fails on this
        r = self.install()
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(old_copy.is_dir())  # deleted only after the new CLI succeeded
        self.assertTrue(self.bin_link.exists())
        self.assertFalse(os.path.lexists(self.old_bin_link))  # removed before the migration
        (self.home / ".config/ai-quota").unlink()
        r = self.install()  # a re-run finishes the job
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old_copy.exists())

    def test_known_extension_is_enabled_not_pre_enabled(self):
        # gnome-extensions already knows the new UUID: ADD="" (no gsettings write).
        log = self.fake_gsettings("['other@x']")
        ext_log = Path(self.tmp.name) / "gnome-extensions.log"
        shim = self.shims / "gnome-extensions"
        shim.write_text(f"#!{shutil.which('bash')}\necho \"$*\" >> '{ext_log}'\nexit 0\n")
        shim.chmod(0o755)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ext_log.read_text().splitlines(), [f"info {UUID}", f"enable {UUID}"])
        self.assertIn("Extension enabled.", r.stdout)
        self.assertNotIn("pre-enabled", r.stdout)
        self.assertFalse([c for c in log.read_text().splitlines() if c.startswith("set")])

    def test_install_removes_old_dev_links_and_empty_share(self):
        # --dev links into this checkout (now dangling: the old names were renamed).
        self.old_bin_link.parent.mkdir(parents=True)
        self.old_ext_link.parent.mkdir(parents=True)
        self.old_bin_link.symlink_to(self.repo / "bin/ai-credits")
        self.old_ext_link.symlink_to(self.repo / "extension" / OLD_UUID)
        (self.old_share / "aaaaaaaaaaa1").mkdir(parents=True)
        log = self.fake_gsettings(f"@as ['{OLD_UUID}', '{UUID}']")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.old_bin_link))
        self.assertFalse(os.path.lexists(self.old_ext_link))
        self.assertFalse(os.path.lexists(self.old_share))
        self.assertEqual(log.read_text().splitlines()[-1],
                         f"set org.gnome.shell enabled-extensions ['{UUID}']")

    def test_install_keeps_foreign_old_links_and_real_files(self):
        other = Path(self.tmp.name) / "other-tool"
        other.write_text("#!/bin/sh\n")
        self.old_bin_link.parent.mkdir(parents=True)
        self.old_bin_link.symlink_to(other)  # another tool's ai-credits: not ours
        self.old_ext_link.parent.mkdir(parents=True)
        self.old_ext_link.mkdir()  # a real folder, e.g. a manual copy
        (self.old_ext_link / "metadata.json").write_text("{}")
        old_cfg = self.home / ".config/ai-credits"
        old_cfg.mkdir(parents=True, mode=0o700)
        (old_cfg / "config.toml").write_text("[general]\nwarn_pct = 61\n")
        r = self.install()
        # The live foreign link keeps the data from moving: stop before init-config.
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(f"rm '{self.old_bin_link}'", r.stderr)
        self.assertIn("re-run ./install.sh", r.stderr)
        self.assertEqual((old_cfg / "config.toml").read_text(), "[general]\nwarn_pct = 61\n")
        self.assertFalse(os.path.lexists(self.home / ".config/ai-quota"))
        self.assertEqual(os.readlink(self.old_bin_link), str(other))
        self.assertEqual((self.old_ext_link / "metadata.json").read_text(), "{}")
        self.assertIn("not installed by us", r.stderr)
        self.assertIn("not a symlink", r.stderr)
        self.assertEqual(other.read_text(), "#!/bin/sh\n")

    def test_old_links_into_checkout_only_at_the_exact_old_path(self):
        self.old_bin_link.parent.mkdir(parents=True)
        self.old_ext_link.parent.mkdir(parents=True)
        self.old_bin_link.symlink_to(self.repo / "install.sh")  # in the checkout, but not bin/ai-credits
        self.old_ext_link.symlink_to(self.repo / "extension" / UUID)
        for run, rc in ((self.install, 1), (self.uninstall, 0)):  # install stops on the live old CLI link
            r = run()
            self.assertEqual(r.returncode, rc, r.stderr)
            self.assertTrue(os.path.islink(self.old_bin_link))
            self.assertTrue(os.path.islink(self.old_ext_link))
            self.assertIn("not installed by us", r.stderr)

    def test_install_keeps_old_dotdot_link_and_symlinked_share(self):
        copy = self.fake_old_install()
        self.old_bin_link.unlink()
        self.old_bin_link.symlink_to(copy / ".." / copy.name / "bin/ai-credits")
        r = self.install()
        self.assertEqual(r.returncode, 1, r.stderr)  # stops: the live old CLI link isn't ours
        self.assertTrue(os.path.lexists(self.old_bin_link))
        self.assertFalse(os.path.lexists(self.old_ext_link))
        self.assertIn("not installed by us", r.stderr)
        self.assertTrue(copy.is_dir())  # old copies are deleted only after init-config
        self.old_bin_link.unlink()  # the user removes it, as the error says
        # A symlinked old share folder is never emptied.
        elsewhere = Path(self.tmp.name) / "elsewhere"
        (elsewhere / "bbbbbbbbbbb1").mkdir(parents=True)
        shutil.rmtree(self.old_share)
        self.old_share.symlink_to(elsewhere)
        self.assertEqual(self.install().returncode, 0)
        self.assertTrue((elsewhere / "bbbbbbbbbbb1").is_dir())

    def test_dangling_old_dev_link_does_not_block_migration(self):
        # The old checkout was renamed: its --dev link dangles and isn't at this checkout's path.
        self.old_bin_link.parent.mkdir(parents=True)
        self.old_bin_link.symlink_to(Path(self.tmp.name) / "ai-credits-checkout/bin/ai-credits")
        old_cfg = self.home / ".config/ai-credits"
        old_cfg.mkdir(parents=True, mode=0o700)
        (old_cfg / "config.toml").write_text("[general]\nwarn_pct = 61\n")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already exists", r.stdout)  # init-config found the moved config, wrote no default
        self.assertIn("warn_pct = 61", (self.home / ".config/ai-quota/config.toml").read_text())
        self.assertFalse(os.path.lexists(old_cfg))
        self.assertTrue(os.path.islink(self.old_bin_link))  # not ours: left, with a warning
        self.assertIn("not installed by us", r.stderr)

    def test_failed_smoke_check_touches_nothing(self):
        old_copy = self.fake_old_install()
        log = self.fake_gsettings(f"['{OLD_UUID}']")
        (self.repo / "src/ai_quota/__init__.py").write_text("raise SystemExit(3)\n")
        self.commit("broken")
        r = self.install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("did not start", r.stderr)
        self.assertFalse(log.exists())  # gsettings never ran
        self.assertFalse(os.path.lexists(self.bin_link))
        self.assertFalse(os.path.lexists(self.ext_link))
        self.assertTrue(os.path.islink(self.old_bin_link))
        self.assertTrue(os.path.islink(self.old_ext_link))
        self.assertTrue(old_copy.is_dir())

    def test_pre_enabled_message_only_when_gsettings_changed(self):
        self.fake_gsettings("['other@x']")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Extension pre-enabled", r.stdout)
        (Path(self.tmp.name) / "gsettings.log").unlink()
        log = self.fake_gsettings(f"['other@x', '{UUID}']")  # already enabled
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("pre-enabled", r.stdout)
        self.assertFalse([c for c in log.read_text().splitlines() if c.startswith("set")])

    def test_install_migrates_old_data(self):
        old_cfg = self.home / ".config/ai-credits"
        old_cfg.mkdir(parents=True, mode=0o700)
        (old_cfg / "config.toml").write_text("[general]\nwarn_pct = 61\n")
        old_state = self.home / ".local/state/ai-credits"
        old_state.mkdir(parents=True, mode=0o700)
        (old_state / "history.jsonl").write_text("{}\n")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already exists", r.stdout)  # init-config found the moved config
        self.assertIn("warn_pct = 61", (self.home / ".config/ai-quota/config.toml").read_text())
        self.assertEqual((self.home / ".local/state/ai-quota/history.jsonl").read_text(), "{}\n")
        self.assertFalse(os.path.lexists(old_cfg))
        self.assertFalse(os.path.lexists(old_state))

    def test_uninstall_removes_old_leftovers(self):
        old_copy = self.fake_old_install()
        other = Path(self.tmp.name) / "other-ext"
        other.mkdir()
        self.old_ext_link.unlink()
        self.old_ext_link.symlink_to(other)  # foreign: kept
        log = self.fake_gsettings(f"['{OLD_UUID}', 'other@x']")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.lexists(self.old_bin_link))
        self.assertEqual(os.readlink(self.old_ext_link), str(other))
        self.assertFalse(old_copy.exists())
        self.assertEqual(sorted(p.name for p in self.old_share.iterdir()), ["backup-ai-credits-20260101000000"])
        self.assertIn("not installed by us", r.stderr)
        self.assertEqual(log.read_text().splitlines()[-1], "set org.gnome.shell enabled-extensions ['other@x']")


    # ---------- macOS branch (AI_QUOTA_OS=Darwin; `defaults` is a stand-in) ----------

    def fake_swiftbar(self):
        plugins = Path(self.tmp.name) / "swiftbar-plugins"
        plugins.mkdir()
        plugins.chmod(0o700)  # install.sh refuses a group/world-writable plugin folder
        shim = self.shims / "defaults"
        shim.write_text(f"#!{shutil.which('bash')}\n"
                        "[ \"$*\" = 'read com.ameba.SwiftBar PluginDirectory' ] || exit 1\n"
                        f"echo '{plugins}'\n")
        shim.chmod(0o755)
        return plugins / PLUGIN

    def test_darwin_installs_plugin_and_skips_gnome(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        log = self.fake_gsettings("@as []")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        rev = self.rev()[:12]
        self.assertEqual(self.bin_link.resolve(), (self.share / rev / "bin/ai-quota").resolve())
        self.assertFalse(os.path.lexists(self.ext_link))
        self.assertEqual(plugin.read_bytes(), (ROOT / "macos" / PLUGIN).read_bytes())
        self.assertTrue(os.access(plugin, os.X_OK))
        self.assertFalse(log.exists())  # no GNOME step ran
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(plugin.exists())
        self.assertFalse(os.path.lexists(self.bin_link))
        self.assertFalse(log.exists())

    def test_darwin_upgrades_older_plugin_of_ours(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        plugin.write_text(f"#!/bin/sh\n{MARKER}\nexec old-version\n")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(plugin.read_bytes(), (ROOT / "macos" / PLUGIN).read_bytes())
        # Uninstall removes any version of ours, not only a byte-identical one.
        plugin.write_text(f"#!/bin/sh\n{MARKER}\nexec older-still\n")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(plugin.exists())

    def test_darwin_refuses_symlinked_plugin_and_unsafe_folder(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        target = Path(self.tmp.name) / "elsewhere.sh"
        target.write_text(f"#!/bin/sh\n{MARKER}\n")
        plugin.symlink_to(target)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is a symlink", r.stderr)
        self.assertEqual(target.read_text(), f"#!/bin/sh\n{MARKER}\n")
        r = self.uninstall()
        self.assertTrue(os.path.islink(plugin))
        self.assertIn("symlink", r.stderr)
        plugin.unlink()
        plugin.parent.chmod(0o777)
        try:
            r = self.install()
        finally:
            plugin.parent.chmod(0o700)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("others can write", r.stderr)
        self.assertFalse(plugin.exists())

    def test_darwin_removes_old_plugin_only_if_ours(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        old = plugin.parent / OLD_PLUGIN
        old.write_text(f"#!/bin/sh\n{OLD_MARKER}\n")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        self.assertTrue(plugin.exists())
        old.write_text("#!/bin/sh\necho mine\n")  # someone else's file of that name
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(old.read_text(), "#!/bin/sh\necho mine\n")
        self.assertIn("not ours", r.stderr)
        old.unlink()
        target = Path(self.tmp.name) / "old-elsewhere.sh"
        target.write_text(f"#!/bin/sh\n{OLD_MARKER}\n")
        old.symlink_to(target)  # a symlink is never ours, even with the marker
        r = self.install()
        self.assertTrue(os.path.islink(old))
        self.assertIn("is a symlink", r.stderr)
        # uninstall: the old plugin of ours goes too, by the same rules.
        old.unlink()
        old.write_text(f"#!/bin/sh\n{OLD_MARKER}\n")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        self.assertFalse(plugin.exists())

    def test_darwin_unsafe_folder_keeps_old_plugin(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        old = plugin.parent / OLD_PLUGIN
        old.write_text(f"#!/bin/sh\n{OLD_MARKER}\n")
        plugin.write_text(f"#!/bin/sh\n{MARKER}\n")
        plugin.parent.chmod(0o777)
        try:
            r = self.install()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(old.exists())
            r = self.uninstall()
        finally:
            plugin.parent.chmod(0o700)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("others can write", r.stderr)
        self.assertTrue(old.exists())
        self.assertTrue(plugin.exists())

    def test_old_python_refused_up_front(self):
        old = self.shims / "python3"
        old.unlink()
        old.write_text(f"#!{shutil.which('bash')}\nexit 1\n")  # "version check failed"
        old.chmod(0o755)
        r = self.install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("Python 3.11", r.stderr)
        self.assertFalse(self.share.exists())
        self.assertFalse(os.path.lexists(self.bin_link))

    def test_embedded_python_is_isolated(self):
        # A module planted in the working directory must never be imported.
        marker = Path(self.tmp.name) / "planted-ran"
        (self.repo / "re.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
        self.fake_copy("aaaaaaaaaaa1", 1)  # so the prune helper (imports re) has work
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertFalse(marker.exists())
        for script in ("install.sh", "uninstall.sh"):
            for line in (ROOT / script).read_text().splitlines():
                if re.search(r'(python3|"\$PY") +-', line) and "command -v" not in line:
                    self.assertIn(" -I ", line + " ", f"{script}: {line.strip()}")

    def test_darwin_leaves_foreign_plugin(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        plugin.write_text("#!/bin/sh\necho mine\n")
        r = self.install("--dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not ours", r.stderr)
        self.assertEqual(plugin.read_text(), "#!/bin/sh\necho mine\n")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(plugin.read_text(), "#!/bin/sh\necho mine\n")
        self.assertIn("left in place", r.stderr)

    def test_darwin_without_swiftbar(self):
        self.env["AI_QUOTA_OS"] = "Darwin"
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("brew install --cask swiftbar", r.stderr)
        self.assertTrue(self.bin_link.exists())
        self.assertEqual(self.uninstall().returncode, 0)

    # ---------- agent skill + opt-in Claude Code hook ----------

    SKILLS = ("quota-dispatch", "usage-impact")

    def skill_dirs(self, name="quota-dispatch"):
        return self.home / f".claude/skills/{name}", self.home / f".agents/skills/{name}"

    def test_every_skill_has_the_marker_line(self):
        # The marker sits right after the frontmatter: install/uninstall find our copies by it.
        self.assertEqual(sorted(p.name for p in (ROOT / "agent-skill").iterdir()), sorted(self.SKILLS))
        for name in self.SKILLS:
            lines = (ROOT / f"agent-skill/{name}/SKILL.md").read_text().splitlines()
            end = lines.index("---", 1)
            self.assertEqual(lines[1], f"name: {name}")
            self.assertTrue(lines[end + 1].startswith("<!-- ai-quota-skill: "), name)

    def test_skill_installed_for_present_agents_and_removed(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        claude_skill, codex_skill = self.skill_dirs()
        self.assertFalse(claude_skill.parent.exists())  # no ~/.claude: no Claude Code, nothing created
        self.assertFalse(codex_skill.parent.exists())
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in self.SKILLS:
            src = (ROOT / f"agent-skill/{name}/SKILL.md").read_bytes()
            for d in self.skill_dirs(name):
                self.assertEqual((d / "SKILL.md").read_bytes(), src)
                self.assertEqual(sorted(p.name for p in d.iterdir()), ["SKILL.md"])
        for name in self.SKILLS:
            claude_skill = self.skill_dirs(name)[0]
            (claude_skill / "SKILL.md").write_text(f"---\nname: {name}\n---\n<!-- ai-quota-skill: old -->\n")
        r = self.install()  # an older copy of ours is replaced
        for name in self.SKILLS:
            src = (ROOT / f"agent-skill/{name}/SKILL.md").read_bytes()
            self.assertEqual((self.skill_dirs(name)[0] / "SKILL.md").read_bytes(), src)
        self.assertFalse((self.home / ".claude/settings.json").exists())  # default never touches it
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in self.SKILLS:
            for d in self.skill_dirs(name):
                self.assertFalse(d.exists())
                self.assertTrue(d.parent.exists())

    def test_foreign_or_symlinked_skill_left_alone(self):
        claude_skill, codex_skill = self.skill_dirs()
        claude_skill.mkdir(parents=True)
        (claude_skill / "SKILL.md").write_text("---\nname: quota-dispatch\n---\nsomeone else's\n")
        target = Path(self.tmp.name) / "elsewhere"
        target.mkdir()
        codex_skill.parent.mkdir(parents=True)
        codex_skill.symlink_to(target)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not ours", r.stderr)
        self.assertIn("is a symlink", r.stderr)
        self.assertIn("someone else's", (claude_skill / "SKILL.md").read_text())
        self.assertEqual(list(target.iterdir()), [])
        # The other skill is installed / removed as usual next to them.
        other_claude, other_codex = self.skill_dirs("usage-impact")
        self.assertTrue((other_claude / "SKILL.md").is_file())
        self.assertTrue((other_codex / "SKILL.md").is_file())
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("someone else's", (claude_skill / "SKILL.md").read_text())
        self.assertTrue(codex_skill.is_symlink())
        self.assertFalse(other_claude.exists())
        self.assertFalse(other_codex.exists())

    def test_skill_quoting_the_marker_is_not_ours(self):
        # Ours = the marker starts the first line after the frontmatter; a user
        # skill that mentions it elsewhere (or has it before any frontmatter) is not.
        (self.home / ".claude").mkdir()
        foreign = {
            "quota-dispatch": "---\nname: quota-dispatch\n---\n# mine\nNote: <!-- ai-quota-skill: x -->\n",
            "usage-impact": "<!-- ai-quota-skill: x -->\n---\nname: usage-impact\n---\nmine\n",
        }
        for name, text in foreign.items():
            d = self.skill_dirs(name)[0]
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(text)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("not ours"), 2)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        for name, text in foreign.items():
            self.assertEqual((self.skill_dirs(name)[0] / "SKILL.md").read_text(), text)

    def test_claude_hook_opt_in_and_uninstall_removes_only_ours(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text('{"model": "x", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}')
        r = self.install("--dev", "--claude-hook")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(settings.read_text())
        cmd = f"{self.home}/.local/bin/ai-quota hook claude-pretool"
        self.assertEqual(data["hooks"]["PreToolUse"][1]["hooks"][0]["command"], cmd)
        self.assertEqual(data["model"], "x")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(settings.read_text()),
                         {"model": "x", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}})
        settings.write_text("{broken")
        r = self.install("--claude-hook")
        self.assertEqual(r.returncode, 0, r.stderr)  # the rest still installs
        self.assertIn("not valid JSON", r.stderr)
        self.assertEqual(settings.read_text(), "{broken")
        self.assertEqual(self.install("--bogus").returncode, 2)

    def test_skill_dir_with_other_files_reports_kept_not_removed(self):
        claude_skill, _ = self.skill_dirs()
        (self.home / ".claude").mkdir()
        self.assertEqual(self.install().returncode, 0)
        (claude_skill / "notes.txt").write_text("mine")
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((claude_skill / "SKILL.md").exists())
        self.assertEqual((claude_skill / "notes.txt").read_text(), "mine")
        self.assertNotIn(f"Removed agent skill {claude_skill}", r.stdout)
        self.assertIn(f"kept {claude_skill}", r.stderr)

    def test_uninstall_hook_needs_python_311_not_bare_python3(self):
        """A python3 older than 3.11 first on PATH (macOS /usr/bin/python3) is never used
        to run `ai-quota setup`: uninstall warns instead of failing inside it."""
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text("{}")
        self.assertEqual(self.install("--dev", "--claude-hook").returncode, 0)
        hooked = settings.read_text()
        real = shutil.which("python3")
        log = Path(self.tmp.name) / "py.log"
        shim = self.shims / "python3"
        shim.unlink()
        # Says it is 3.9 to the version probe and fails like 3.9 would on bin/ai-quota (tomllib);
        # the path helpers (plain stdlib) still work through the real interpreter.
        shim.write_text(f"#!{shutil.which('bash')}\n"
                        f"echo \"$*\" >> '{log}'\n"
                        "case \"$*\" in *version_info*|*bin/ai-quota\\ setup*) exit 1 ;; esac\n"
                        f"exec '{real}' \"$@\"\n")
        shim.chmod(0o755)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no Python 3.11+ found", r.stderr)
        self.assertEqual(settings.read_text(), hooked)  # left for the user, with a clear warning
        self.assertIn("version_info", log.read_text())
        self.assertNotIn("bin/ai-quota setup", log.read_text())


if __name__ == "__main__":
    unittest.main()
