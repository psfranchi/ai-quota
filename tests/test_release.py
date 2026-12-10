"""Release consistency: one version source, matching metadata and changelog."""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from unittest import mock  # noqa: E402

from ai_quota import __version__, cli  # noqa: E402

METADATA = ROOT / "extension/ai-quota@psfranchi.github.io/metadata.json"
# First released "## [x]" heading; a Keep-a-Changelog "## [Unreleased]" section may sit above it.
CHANGELOG_RELEASE_RE = re.compile(r"^## \[(?!Unreleased\])([^\]]+)\]", re.MULTILINE)


def top_release(text):
    m = CHANGELOG_RELEASE_RE.search(text)
    return m.group(1) if m else None


class ReleaseTests(unittest.TestCase):
    def test_metadata_version_name(self):
        self.assertEqual(json.loads(METADATA.read_text())["version-name"], __version__)

    def test_changelog_top_entry(self):
        self.assertEqual(top_release((ROOT / "CHANGELOG.md").read_text()), __version__)

    def test_changelog_skips_unreleased_section(self):
        text = f"# Changelog\n\n## [Unreleased]\n\n- wip\n\n## [{__version__}] - 2026-01-01\n\n## [0.0.1]\n"
        self.assertEqual(top_release(text), __version__)
        self.assertIsNone(top_release("## [Unreleased]\n"))

    def test_metadata_has_no_local_paths(self):
        text = METADATA.read_text()
        self.assertNotIn("file://", text)
        self.assertNotIn("/home/", text)

    def test_every_test_module_installs_the_guard(self):
        for f in sorted((ROOT / "tests").glob("test_*.py")):
            self.assertIn("import _guard", f.read_text(), f.name)

    def test_guard_blocks_keychain_osascript_and_network(self):
        from ai_quota import alerts, creds, http as aic_http
        with self.assertRaises(_guard.GuardError):
            creds.read_keychain("Claude Code-credentials")
        with mock.patch.object(sys, "platform", "darwin"), self.assertRaises(_guard.GuardError):
            alerts.deliver("t", "b")
        with self.assertRaises(_guard.GuardError):
            aic_http._opener.open("https://api.anthropic.com/")
        # An explicit mock still works, and the guard is back afterwards.
        with mock.patch.object(creds.subprocess, "run", return_value=mock.Mock(returncode=1)):
            with self.assertRaises(creds.CredentialError):
                creds.read_keychain("Claude Code-credentials")
        with self.assertRaises(_guard.GuardError):
            creds.read_keychain("Claude Code-credentials")

    def test_shell_versions_are_in_the_compat_matrix(self):
        # Every listed GNOME version must be one tests/compat/run.sh can test.
        text = (ROOT / "tests/compat/versions.sh").read_text()
        block = re.search(r'COMPAT_MAP="(.*?)"', text, re.DOTALL).group(1)
        mapped = {line.split()[0] for line in block.strip().splitlines()}
        default = set(re.search(r'COMPAT_DEFAULT="([^"]*)"', text).group(1).split())
        listed = set(json.loads(METADATA.read_text())["shell-version"])
        self.assertLessEqual(listed, mapped)
        self.assertLessEqual(listed, default)

    def test_version_string(self):
        with mock.patch.object(cli, "installed_revision", return_value="0123456789abcdef0123"):
            self.assertEqual(cli.version_string(), f"ai-quota {__version__} (rev 0123456789ab)")
        with mock.patch.object(cli, "installed_revision", return_value="dev (working tree)"):
            self.assertEqual(cli.version_string(), f"ai-quota {__version__} (dev)")


if __name__ == "__main__":
    unittest.main()
