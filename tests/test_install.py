"""install.sh in a sandbox: temp HOME, temp git repo, and a PATH without
gsettings / gnome-extensions, so the real desktop and ~/.local are never touched.
The PATH holds only POSIX tools (no find, realpath, readlink, sort...), which
shows the scripts also run with macOS's BSD userland."""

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
UUID = "ai-credits@local"
# Everything install.sh (and the launcher it runs) needs, and nothing more.
TOOLS = ("bash", "env", "git", "python3", "tar", "mkdir", "rm", "ln", "mv", "date",
         "basename", "dirname", "rmdir", "uname", "grep", "cp", "chmod")
MARKER = "# ai-credits-swiftbar-plugin"
PLUGIN = "ai-credits.5m.sh"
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
            "AI_CREDITS_OS": "Linux",
        }
        self.repo = base / "repo"
        self.repo.mkdir()
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        for d in ("bin", "src", "extension", "macos"):
            shutil.copytree(ROOT / d, self.repo / d, ignore=ignore, symlinks=True)
        for f in ("install.sh", "uninstall.sh", ".gitignore"):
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

        # A real (non-link) ai-credits binary is left alone; no gsettings on PATH, so no call.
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
        # A link to somewhere else (e.g. another tool's ai-credits) is kept.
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
        self.bin_link.symlink_to(self.share / rev / ".." / rev / "bin/ai-credits")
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


    # ---------- macOS branch (AI_CREDITS_OS=Darwin; `defaults` is a stand-in) ----------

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
        self.env["AI_CREDITS_OS"] = "Darwin"
        plugin = self.fake_swiftbar()
        log = self.fake_gsettings("@as []")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        rev = self.rev()[:12]
        self.assertEqual(self.bin_link.resolve(), (self.share / rev / "bin/ai-credits").resolve())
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
        self.env["AI_CREDITS_OS"] = "Darwin"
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
        self.env["AI_CREDITS_OS"] = "Darwin"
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
        self.env["AI_CREDITS_OS"] = "Darwin"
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
        self.env["AI_CREDITS_OS"] = "Darwin"
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("brew install --cask swiftbar", r.stderr)
        self.assertTrue(self.bin_link.exists())
        self.assertEqual(self.uninstall().returncode, 0)


if __name__ == "__main__":
    unittest.main()
