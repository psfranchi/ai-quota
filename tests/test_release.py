"""Release consistency: one version source, matching metadata and changelog."""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from unittest import mock  # noqa: E402

from ai_credits import __version__, cli  # noqa: E402

METADATA = ROOT / "extension/ai-credits@local/metadata.json"


class ReleaseTests(unittest.TestCase):
    def test_metadata_version_name(self):
        self.assertEqual(json.loads(METADATA.read_text())["version-name"], __version__)

    def test_changelog_top_entry(self):
        m = re.search(r"^## \[([^\]]+)\]", (ROOT / "CHANGELOG.md").read_text(), re.MULTILINE)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), __version__)

    def test_metadata_has_no_local_paths(self):
        text = METADATA.read_text()
        self.assertNotIn("file://", text)
        self.assertNotIn("/home/", text)

    def test_version_string(self):
        with mock.patch.object(cli, "installed_revision", return_value="0123456789abcdef0123"):
            self.assertEqual(cli.version_string(), f"ai-credits {__version__} (rev 0123456789ab)")
        with mock.patch.object(cli, "installed_revision", return_value="dev (working tree)"):
            self.assertEqual(cli.version_string(), f"ai-credits {__version__} (dev)")


if __name__ == "__main__":
    unittest.main()
