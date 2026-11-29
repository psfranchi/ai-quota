"""install.sh in a sandbox: temp HOME, temp git repo, and a PATH without
gsettings / gnome-extensions, so the real desktop and ~/.local are never touched."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UUID = "ai-credits@local"
# Everything install.sh (and the launcher it runs) needs, and nothing more.
TOOLS = ("bash", "env", "git", "python3", "tar", "mkdir", "rm", "ln", "mv", "date",
         "basename", "dirname", "find", "sort", "tail", "cut")
MISSING = [t for t in TOOLS if shutil.which(t) is None]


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
        for absent in ("gsettings", "gnome-extensions"):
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
        }
        self.repo = base / "repo"
        self.repo.mkdir()
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for d in ("bin", "src", "extension"):
            shutil.copytree(ROOT / d, self.repo / d, ignore=ignore, symlinks=True)
        for f in ("install.sh", ".gitignore"):
            shutil.copy2(ROOT / f, self.repo / f)
        self.git("init", "-q")
        self.commit("v1")
        self.share = self.home / ".local/share/ai-credits"
        self.bin_link = self.home / ".local/bin/ai-credits"
        self.ext_link = self.home / ".local/share/gnome-shell/extensions" / UUID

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
        self.assertEqual(self.bin_link.resolve(), (copy / "bin/ai-credits").resolve())
        self.assertEqual(self.ext_link.resolve(), (copy / "extension" / UUID).resolve())
        self.assertTrue((self.home / ".config/ai-credits/config.toml").exists())

    def test_dirty_tree_refused(self):
        (self.repo / "src/ai_credits/__init__.py").write_text('__version__ = "9"\n')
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
        for keep in ("backup-ai-credits-20260101000000", "notes", "zzzzzzzzzzzz", "abc"):
            self.fake_copy(keep, 100)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        cur = self.rev()[:12]
        self.assertEqual(self.copies(), sorted([cur, "aaaaaaaaaaa1", "aaaaaaaaaaa2",
                                                "backup-ai-credits-20260101000000", "notes",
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
        self.assertEqual(self.bin_link.resolve(), (self.share / revs[-1] / "bin/ai-credits").resolve())

    def test_dev_links_working_tree_without_pruning(self):
        for age, name in enumerate(["bbbbbbbbbbb1", "bbbbbbbbbbb2", "bbbbbbbbbbb3", "bbbbbbbbbbb4"], 1):
            self.fake_copy(name, age)
        before = self.copies()
        r = self.install("--dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.bin_link.resolve(), (self.repo / "bin/ai-credits").resolve())
        self.assertEqual(self.ext_link.resolve(), (self.repo / "extension" / UUID).resolve())
        self.assertEqual(self.copies(), before)


if __name__ == "__main__":
    unittest.main()
