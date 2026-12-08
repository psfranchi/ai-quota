"""`ai-credits config get / set` (used by the GNOME preferences window).
Temp XDG dirs only: the real ~/.config/ai-credits/config.toml is never touched."""

import contextlib
import io
import json
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_credits import cli, config, paths  # noqa: E402

USER_TOML = """\
# my settings
[general]
warn_pct = 60  # yellow early
notify_pcts = [
  50,
  90,
]
# keep this comment

[claude]
enabled = true
credentials = "~/.claude/.credentials.json"
"""


class ConfigCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(base / "config"),
            "XDG_CACHE_HOME": str(base / "cache"),
            "XDG_STATE_HOME": str(base / "state"),
            "HOME": str(base / "home"),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write(self, text):
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_text(text)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def get(self):
        rc, out, _ = self.run_cli("config", "get", "--json")
        self.assertEqual(rc, 0)
        return json.loads(out)["settings"]

    def test_get_lists_only_allowlisted_keys(self):
        s = self.get()
        self.assertEqual(set(s), {f"{sec}.{k}" for sec, keys in config.EDITABLE.items() for k in keys})
        self.assertNotIn("claude.credentials", s)
        self.assertNotIn("breakdown.claude_logs", s)
        self.assertEqual(s["general.warn_pct"], {"value": 75, "type": "int", "min": 0, "max": 1000})
        self.assertEqual(s["gnome.panel_style"]["choices"], ["percent", "bars", "compact"])
        self.assertEqual(s["general.notify_pcts"]["type"], "list")
        self.assertEqual(s["claude.enabled"], {"value": True, "type": "bool"})
        self.assertEqual(s["general.weekly_report"], {"value": True, "type": "bool"})

    def test_set_weekly_report(self):
        self.write(USER_TOML)
        rc, out, _ = self.run_cli("config", "set", "general.weekly_report", "false")
        self.assertEqual((rc, out.strip()), (0, "general.weekly_report = false"))
        self.assertIs(config.load()["general"]["weekly_report"], False)
        self.assertIn("# keep this comment", config.path().read_text())
        rc, _, err = self.run_cli("config", "set", "general.weekly_report", "1")
        self.assertEqual(rc, 2)
        self.assertIn("true or false", err)

    def test_set_round_trip_keeps_comments(self):
        self.write(USER_TOML)
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(self.run_cli("config", "set", "general.notify_pcts", "[75, 100]")[0], 0)
        self.assertEqual(self.run_cli("config", "set", "claude.enabled", "false")[0], 0)
        text = config.path().read_text()
        self.assertEqual(text, USER_TOML.replace("warn_pct = 60", "warn_pct = 70")
                         .replace("notify_pcts = [\n  50,\n  90,\n]", "notify_pcts = [75, 100]")
                         .replace("enabled = true", "enabled = false"))
        s = self.get()
        self.assertEqual(s["general.warn_pct"]["value"], 70)
        self.assertEqual(s["general.notify_pcts"]["value"], [75, 100])
        self.assertIs(s["claude.enabled"]["value"], False)

    def test_missing_key_and_section_appended(self):
        self.write(USER_TOML)
        self.assertEqual(self.run_cli("config", "set", "general.remind_hours", "6")[0], 0)
        self.assertEqual(self.run_cli("config", "set", "gnome.panel_style", '"bars"')[0], 0)
        self.assertEqual(self.run_cli("config", "set", "codex.enabled", "false")[0], 0)
        text = config.path().read_text()
        # Added after [general]'s last key/value line, before its trailing comment and blank line.
        self.assertIn("]\nremind_hours = 6\n# keep this comment\n\n[claude]", text)
        self.assertTrue(text.endswith('\n[gnome]\npanel_style = "bars"\n\n[codex]\nenabled = false\n'))
        data = tomllib.loads(text)
        self.assertEqual(data["gnome"], {"panel_style": "bars"})
        self.assertEqual(data["general"]["warn_pct"], 60)

    def test_missing_file_starts_from_defaults(self):
        self.assertEqual(self.run_cli("config", "set", "gnome.panel_style", "compact")[0], 0)
        text = config.path().read_text()
        self.assertEqual(text, config.DEFAULT_TOML.replace('panel_style = "percent"', 'panel_style = "compact"'))

    def test_refused_keys_and_values_leave_file_untouched(self):
        self.write(USER_TOML)
        before = config.path().read_bytes()
        bad = [
            ("claude.credentials", '"/tmp/x"'),
            ("breakdown.claude_logs", '"/tmp"'),
            ("codex.credentials", '"/tmp/x"'),
            ("general.history_days", "3"),       # real key, but not UI-editable
            ("claude.warn_pct", "70"),           # key from another section
            ("gnome.enabled", "true"),
            ("warn_pct", "70"),
            ("general.warn_pct", "5000"),
            ("general.warn_pct", "true"),
            ("general.warn_pct", "abc"),
            ("general.warn_pct", "nan"),
            ("general.warn_pct", "70\n[claude]\ncredentials = \"/tmp/x\""),
            ("general.notify_pcts", "[0, 50]"),
            ("general.notify_pcts", '["a"]'),
            ("general.notify_pcts", "[" + ", ".join(str(n) for n in range(1, 22)) + "]"),  # > 20 entries
            ("claude.enabled", "1"),
            ("gnome.panel_style", '"huge"'),
            ("gnome.panel_style", "bars # x"),
        ]
        for name, value in bad:
            rc, out, err = self.run_cli("config", "set", name, value)
            self.assertEqual(rc, 2, (name, value))
            self.assertEqual(out, "")
            self.assertTrue(err.startswith("ai-credits: config set:"), err)
        self.assertEqual(config.path().read_bytes(), before)

    def test_unparsable_or_symlinked_config_refused(self):
        self.write("this is = = not toml\n")
        rc, _, err = self.run_cli("config", "set", "general.warn_pct", "70")
        self.assertEqual(rc, 2)
        self.assertIn("not valid TOML", err)
        self.assertEqual(config.path().read_text(), "this is = = not toml\n")
        real = Path(self.tmp.name) / "dotfiles.toml"
        real.write_text(USER_TOML)
        config.path().unlink()
        config.path().symlink_to(real)
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 2)
        self.assertEqual(real.read_text(), USER_TOML)

    def test_edit_that_would_change_more_is_refused(self):
        # A quoted key isn't matched by the line edit; the re-parse check catches
        # the resulting duplicate instead of writing a broken file.
        self.write('[general]\n"warn_pct" = 60\n')
        rc, _, err = self.run_cli("config", "set", "general.warn_pct", "70")
        self.assertEqual(rc, 2)
        self.assertIn("edit it by hand", err)
        self.assertEqual(config.path().read_text(), '[general]\n"warn_pct" = 60\n')

    def test_written_file_is_private(self):
        self.write(USER_TOML)
        os.chmod(config.path(), 0o644)
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(config.path().stat().st_mode & 0o777, 0o600)

    def test_panel_style_enum(self):
        self.assertEqual(config._valid("gnome", "panel_style", "bars"), "bars")
        with self.assertRaises(ValueError):
            config._valid("gnome", "panel_style", "big")
        self.write('[gnome]\npanel_style = "big"\n')
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(config.load()["gnome"]["panel_style"], "percent")
        self.assertIn("panel_style", err.getvalue())

    def test_crlf_file_keeps_line_endings(self):
        crlf = USER_TOML.replace("\n", "\r\n").encode()
        paths.ensure_private_dir(paths.config_dir())
        config.path().write_bytes(crlf)
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(config.path().read_bytes(),
                         crlf.replace(b"warn_pct = 60  # yellow early\r\n", b"warn_pct = 70  # yellow early\r\n"))
        self.assertEqual(self.run_cli("config", "set", "general.remind_hours", "6")[0], 0)
        self.assertNotIn(b"\n", config.path().read_bytes().replace(b"\r\n", b""))
        self.assertIn(b"]\r\nremind_hours = 6\r\n# keep this comment\r\n", config.path().read_bytes())

    def test_append_goes_after_last_key_not_trailing_comments(self):
        self.write("[general]\ncrit_pct = 95\n\n# codex section\n[codex]\nenabled = true\n")
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(config.path().read_text(),
                         "[general]\ncrit_pct = 95\nwarn_pct = 70\n\n# codex section\n[codex]\nenabled = true\n")
        # A section without keys: right after its header.
        self.write("[general]\n# nothing yet\n\n[codex]\n")
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(config.path().read_text(), "[general]\nwarn_pct = 70\n# nothing yet\n\n[codex]\n")

    def test_comment_scan_respects_strings_and_apostrophes(self):
        self.write("[general]\nwarn_pct = 60  # it's mine\n[gnome]\npanel_style = \"bars\"  # \"#\" isn't one\n")
        self.assertEqual(self.run_cli("config", "set", "general.warn_pct", "70")[0], 0)
        self.assertEqual(self.run_cli("config", "set", "gnome.panel_style", "compact")[0], 0)
        self.assertEqual(config.path().read_text(), "[general]\nwarn_pct = 70  # it's mine\n"
                                                     "[gnome]\npanel_style = \"compact\"  # \"#\" isn't one\n")
        self.assertEqual(config._split_comment('a = "x # y" # z'), ('a = "x # y" ', "# z"))
        self.assertEqual(config._split_comment("a = 'x # y'"), ("a = 'x # y'", ""))
        self.assertEqual(config._split_comment('a = "q\\" # y" # z'), ('a = "q\\" # y" ', "# z"))

    def test_notify_pcts_capped(self):
        self.assertEqual(len(config._valid("general", "notify_pcts", list(range(1, 21)))), 20)
        with self.assertRaises(ValueError):
            config._valid("general", "notify_pcts", list(range(1, 22)))

    def test_plain_get(self):
        rc, out, _ = self.run_cli("config", "get")
        self.assertEqual(rc, 0)
        self.assertIn('gnome.panel_style = "percent"', out)
        self.assertNotIn("credentials", out)


if __name__ == "__main__":
    unittest.main()
