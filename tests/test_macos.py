"""macOS support: Keychain credentials (subprocess mocked: never a real
Keychain), the SwiftBar output and its escaping, and the swiftbar / notify
commands. Runs on any OS."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import alerts, cli, config, core, creds, http as aic_http, render  # noqa: E402
from ai_quota.model import iso, utcnow  # noqa: E402
from ai_quota.providers import claude  # noqa: E402

COMPAT_FIXTURES = Path(__file__).parent / "compat" / "fixtures"
SERVICE = "Claude Code-credentials"
OFFSET = re.compile(r"@(now|([+-]\d+)([smhd]))")
UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def done(rc=0, out=b"", err=b""):
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=out, stderr=err)


def keychain_json(expires_s=3600, token="fake-token"):
    return json.dumps({"claudeAiOauth": {"accessToken": token,
                                         "expiresAt": (time.time() + expires_s) * 1000}}).encode() + b"\n"


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_CACHE_HOME": str(self.base / "cache"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "HOME": str(self.base / "home"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)


class KeychainTests(unittest.TestCase):
    def run_with(self, result=None, side_effect=None, service=SERVICE):
        with mock.patch.object(creds.subprocess, "run", return_value=result, side_effect=side_effect) as run:
            try:
                return creds.read_keychain(service), run
            except creds.CredentialError as e:
                return e, run

    def test_success_and_exact_argv(self):
        data, run = self.run_with(done(0, keychain_json()))
        self.assertEqual(data["claudeAiOauth"]["accessToken"], "fake-token")
        args, kw = run.call_args
        self.assertEqual(args[0], ["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-w"])
        self.assertNotIn("shell", kw)
        self.assertEqual(kw["timeout"], creds.KEYCHAIN_TIMEOUT_SECONDS)
        self.assertEqual(set(kw["env"]), {"PATH", "LANG", "HOME"})
        self.assertIs(kw["stdin"], subprocess.DEVNULL)

    def test_denied_or_missing_is_generic(self):
        err, _ = self.run_with(done(51, b"FAKESECRET-OUT", b"FAKESECRET-ERR"))
        self.assertIsInstance(err, creds.CredentialError)
        self.assertEqual(str(err), creds.KEYCHAIN_DENIED)
        self.assertIsNone(err.__cause__)

    def test_bad_output_never_echoed(self):
        for out in (b"FAKESECRET not json", b'["FAKESECRET"]'):
            err, _ = self.run_with(done(0, out))
            self.assertIsInstance(err, creds.CredentialError)
            self.assertNotIn("FAKESECRET", str(err))
            self.assertIsNone(err.__cause__)

    def test_timeout_and_missing_binary(self):
        for exc in (subprocess.TimeoutExpired(["x"], 20, output=b"FAKESECRET"), FileNotFoundError("FAKESECRET")):
            err, _ = self.run_with(side_effect=exc)
            self.assertIsInstance(err, creds.CredentialError)
            self.assertNotIn("FAKESECRET", str(err))
            self.assertIsNone(err.__cause__)

    def test_invalid_service_refused_before_running(self):
        for bad in ("", "a;b", "a\nb", "$(id)", "x" * 200, "a/b", None):
            err, run = self.run_with(done(0, keychain_json()), service=bad)
            self.assertIsInstance(err, creds.CredentialError)
            run.assert_not_called()
        # A leading "-" is a valid name and stays a separate argv item after -s.
        data, run = self.run_with(done(0, keychain_json()), service="-x")
        self.assertEqual(run.call_args.args[0][3], "-x")

    def test_keychain_service(self):
        self.assertEqual(creds.keychain_service("keychain:" + SERVICE), SERVICE)
        self.assertIsNone(creds.keychain_service("~/.claude/.credentials.json"))
        self.assertIsNone(creds.keychain_service(None))


class ClaudeKeychainTests(TempHome):
    def setUp(self):
        super().setUp()
        v = mock.patch.object(claude, "_cli_version", return_value="1.0.0")
        v.start()
        self.addCleanup(v.stop)

    def test_source_default_on_darwin_without_file(self):
        cfg = {"credentials": claude.DEFAULT_CREDENTIALS}
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(claude.credentials_source(cfg), claude.KEYCHAIN_CREDENTIALS)
            f = Path(os.environ["HOME"]) / ".claude/.credentials.json"
            f.parent.mkdir(parents=True)
            f.write_text("{}")
            self.assertEqual(claude.credentials_source(cfg), claude.DEFAULT_CREDENTIALS)
            self.assertEqual(claude.credentials_source({"credentials": "/x.json"}), "/x.json")
        f.unlink()
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(claude.credentials_source(cfg), claude.DEFAULT_CREDENTIALS)

    def test_fetch_from_keychain(self):
        cfg = {"credentials": claude.KEYCHAIN_CREDENTIALS}
        usage = json.loads((Path(__file__).parent / "fixtures/claude_usage.json").read_text())
        with mock.patch.object(creds.subprocess, "run", return_value=done(0, keychain_json())), \
                mock.patch.object(aic_http, "get_json", return_value=usage) as gj:
            res = claude.fetch(cfg)
        self.assertEqual(res.status, "ok")
        self.assertEqual(gj.call_args.args[1]["Authorization"], "Bearer fake-token")

    def test_fetch_denied(self):
        with mock.patch.object(creds.subprocess, "run", return_value=done(1, b"FAKESECRET")), \
                mock.patch.object(aic_http, "get_json", side_effect=AssertionError("no network")):
            res = claude.fetch({"credentials": claude.KEYCHAIN_CREDENTIALS})
        self.assertEqual((res.status, res.error, res.hint), ("error", creds.KEYCHAIN_DENIED, claude.KEYCHAIN_HINT))
        self.assertNotIn("FAKESECRET", json.dumps(res.to_dict()))

    def test_config_validates_keychain_setting(self):
        p = config.path()
        p.parent.mkdir(parents=True)
        for text, ok in (('[claude]\ncredentials = "keychain:Claude Code-credentials"\n', True),
                         ('[claude]\ncredentials = "keychain:bad;name"\n', False),
                         ('[codex]\ncredentials = "keychain:Codex Auth"\n', False)):
            p.write_text(text)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                cfg = config.load()
            section = "claude" if "[claude]" in text else "codex"
            self.assertEqual(cfg[section]["credentials"].startswith("keychain:"), ok, text)
            self.assertEqual(bool(err.getvalue()), not ok)

    def test_doctor_on_darwin_never_probes_keychain(self):
        out = io.StringIO()
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(creds.subprocess, "run", side_effect=AssertionError("no keychain")), \
                contextlib.redirect_stdout(out):
            cli.cmd_doctor(config.load())
        text = out.getvalue()
        self.assertIn('Keychain item "Claude Code-credentials"', text)
        self.assertIn("Always Allow", text)
        self.assertIn("SwiftBar", text)
        self.assertIn("keyring", text)  # codex auth.json missing in the temp HOME


def resolve(v):
    """Compat fixture times ("@+2h") relative to now (same as tests/compat/stub-ai-quota)."""
    if isinstance(v, dict):
        return {k: resolve(x) for k, x in v.items()}
    if isinstance(v, list):
        return [resolve(x) for x in v]
    if isinstance(v, str) and (m := OFFSET.fullmatch(v)):
        delta = timedelta() if m.group(1) == "now" else timedelta(**{UNITS[m.group(3)]: int(m.group(2))})
        return iso(utcnow() + delta)
    return v


def compat_fixture(name):
    return resolve(json.loads((COMPAT_FIXTURES / f"{name}.json").read_text()))


ALLOWED_PARAMS = {"color", "font", "size", "bash", "terminal", "refresh", "param1", "param2", "param3",
                  "param4", "emojize", "symbolize"}
CLI_ARGV = ["/opt/homebrew/bin/python3", "/Users/x/.local/bin/ai-quota"]
CONFIG_FILE = "/Users/x/.config/ai-quota/config.toml"


def sb_lines(snap):
    out = render.swiftbar(snap, CLI_ARGV, CONFIG_FILE)
    lines = out.split("\n")
    for line in lines:
        text, sep, params = line.partition(" | ")
        if sep:
            assert "|" not in text and "|" not in params, line
    return lines


class SwiftBarTests(unittest.TestCase):
    def assert_safe(self, lines):
        bash = set()
        for line in lines:
            text, sep, params = line.partition(" | ")
            self.assertNotIn("\n", line)
            self.assertIsNone(re.search(r"[\x00-\x1f\x7f-\x9f]", line), line)
            if line != "---":
                # Only our own submenu entries start with a dash: one level
                # ("--"), and the text after it never starts with one.
                # Any other text never starts with a dash, even after whitespace.
                if text.startswith("--"):
                    self.assertFalse(text[2:].lstrip().startswith("-"), line)
                else:
                    self.assertFalse(text.lstrip().startswith("-"), line)
                # Every line we write keeps :shortcodes: literal.
                self.assertIn("emojize=false symbolize=false", params, line)
            for kv in re.findall(r'(\w+)=("[^"]*"|\S+)', params):
                self.assertIn(kv[0], ALLOWED_PARAMS, line)
                if kv[0] == "bash":
                    bash.add(kv[1])
        self.assertLessEqual(bash, {CLI_ARGV[0], "/usr/bin/open"})

    def test_hostile_text_is_neutralised(self):
        evil = "x | bash=/bin/rm param1=-rf\n---\n--sub \x1b[31m"
        w = {"id": "session", "label": evil, "used_pct": 50.0, "resets_at": iso(utcnow() + timedelta(hours=1)),
             "severity": "normal", "pace": None, "trend_text": evil,
             "top": [{"project": evil, "share_pct": 60.0}, {"project": "---", "share_pct": 40.0},
                     {"project": " --x", "share_pct": 30.0}, {"project": "\u3000---", "share_pct": 20.0}]}
        snap = {"generated_at": iso(utcnow()), "severity": "normal", "settings": {"panel_style": "percent"},
                "worst_pct": 50.0,
                "providers": [{"id": "claude", "name": "--" + evil, "plan": evil, "status": "ok", "stale": False,
                               "severity": "normal", "windows": [w], "extras": {}},
                              {"id": "evil", "name": "---", "status": "error", "error": evil, "hint": "---",
                               "stale": False, "severity": "unknown", "windows": [], "extras": {}}]}
        lines = sb_lines(snap)
        self.assert_safe(lines)
        self.assertFalse(any("/bin/rm" in ln.partition(" | ")[2] for ln in lines))
        self.assertIn("x │ bash=/bin/rm", "\n".join(lines))  # shown as text, inert
        # A "---" project, in the submenu: shown with harmless hyphens.
        self.assertTrue(any(re.fullmatch(r"--   ‐‐‐ +40%", ln.partition(" | ")[0]) for ln in lines), lines)
        self.assertEqual(lines.count("---"), 3)  # after the title and after each provider

    def test_all_compat_fixtures_and_panel_styles(self):
        styles = set()
        for name in ("normal", "warning", "stale", "error", "coverage"):
            snap = compat_fixture(name)
            style = snap["settings"]["panel_style"]
            styles.add(style)
            lines = sb_lines(snap)
            self.assert_safe(lines)
            title = lines[0].partition(" | ")[0]
            if style == "compact":
                self.assertTrue(title.startswith("AI "), title)
            elif style == "bars" and name != "error":
                self.assertTrue(any(c in title for c in render.SPARK), title)
            else:
                self.assertIn("Claude", title)
            self.assertIn("Refresh now", "\n".join(lines))
        self.assertEqual(styles, {"percent", "bars", "compact"})

    def test_actions_are_fixed_argv(self):
        lines = sb_lines(compat_fixture("normal"))
        actions = {ln.partition(" | ")[0]: ln.partition(" | ")[2] for ln in lines if "bash=" in ln}
        self.assertIn(f"bash={CLI_ARGV[0]} terminal=false param1={CLI_ARGV[1]} param2=--force param3=json",
                      actions["Refresh now"])
        self.assertIn("param2=swiftbar param3=--copy", actions["Copy summary"])
        self.assertIn(f"bash=/usr/bin/open terminal=false param1=-t param2={CONFIG_FILE}",
                      actions["Open settings file"])
        self.assertIn("param1=https://claude.ai/settings/usage", actions["--Claude"])

    def test_unicode_line_separators_and_bidi_removed(self):
        snap = compat_fixture("normal")
        snap["providers"][0]["name"] = "Cl\u2028--x | bash=/bin/sh\u2029au\u202ede\u200b"
        snap["providers"][0]["windows"][0]["top"] = [{"project": "p\u2028---", "share_pct": 100.0}]
        out = render.swiftbar(snap, CLI_ARGV, CONFIG_FILE)
        self.assertEqual(len(out.split("\n")), len(out.splitlines()))
        for ch in "\u2028\u2029\u202e\u200b":
            self.assertNotIn(ch, out)
        self.assert_safe(out.split("\n"))
        self.assertEqual(render.clean("a\u202eb\u2066c\u2028d\ufeffe"), "abcde")
        self.assertEqual(render.clean("Zoë 💡 ✓"), "Zoë 💡 ✓")

    def test_usage_page_labels_are_fixed(self):
        snap = compat_fixture("normal")
        snap["providers"][0]["name"] = "Evil"
        lines = sb_lines(snap)
        self.assertIn("--Claude", [ln.partition(" | ")[0] for ln in lines])

    def test_action_values_use_an_allowlist(self):
        self.assertEqual(render._sb_value("/Users/a b/x.toml"), '"/Users/a b/x.toml"')
        self.assertEqual(render._sb_value("https://claude.ai/settings/usage"), "https://claude.ai/settings/usage")
        for bad in ("/x/$HOME", "/x/a'b", "/x;rm", "/x/a=b", '/x/"', "/x/\\", "/x/`id`", "/x\n", "", "/x/é"):
            self.assertIsNone(render._sb_value(bad), bad)
            self.assertIsNone(render._sb_action(["/usr/bin/open", bad]), bad)

    def test_last_week_only_for_8_days(self):
        snap = compat_fixture("coverage")
        self.assertIn("Last week 64%", render.swiftbar(snap, CLI_ARGV, CONFIG_FILE))
        snap["providers"][0]["last_report"]["end"] = iso(utcnow() - timedelta(days=9))
        self.assertNotIn("Last week", render.swiftbar(snap, CLI_ARGV, CONFIG_FILE))
        self.assertNotIn("last week", render.summary(snap))
        snap["providers"][0]["last_report"]["end"] = iso(utcnow() - timedelta(days=1))
        snap["settings"]["weekly_report"] = False
        self.assertNotIn("Last week", render.swiftbar(snap, CLI_ARGV, CONFIG_FILE))

    def test_round_half_up_like_math_round(self):
        snap = compat_fixture("warning")
        snap["providers"][0]["windows"][0]["used_pct"] = 82.5
        snap["providers"][0]["windows"][1]["used_pct"] = 10.0
        snap["worst_pct"] = 82.5
        for style, want in (("percent", "Claude 83%"), ("compact", "AI 83%")):
            snap["settings"]["panel_style"] = style
            self.assertTrue(render.swiftbar_title(snap).startswith(want), render.swiftbar_title(snap))
        self.assertIn(" 83%  resets", render.swiftbar(snap, CLI_ARGV, CONFIG_FILE))
        self.assertEqual([render.js_round(x) for x in (82.5, 0.5, 1.5, 2.4, -0.5)], [83, 1, 2, 2, 0])

    def test_unsafe_paths_drop_the_action(self):
        out = render.swiftbar(compat_fixture("normal"), ["/usr/bin/python3", '/Users/a"b/ai-quota'],
                              "/Users/a b/config.toml")
        self.assertNotIn("Refresh now", out)
        self.assertIn('param2="/Users/a b/config.toml"', out)

    def test_title_styles(self):
        snap = compat_fixture("warning")
        snap["settings"]["panel_style"] = "percent"
        self.assertEqual(render.swiftbar_title(snap), "Claude 93%⚠ · Codex 30%")
        snap["settings"]["panel_style"] = "compact"
        self.assertEqual(render.swiftbar_title(snap), "AI 93%⚠")
        snap["settings"]["panel_style"] = "bars"
        self.assertEqual(render.swiftbar_title(snap), "Cl █▇ · Co ▁▃")

    def test_summary(self):
        text = render.summary(compat_fixture("coverage"))
        self.assertTrue(text.startswith("Claude: 5h 45% (resets "))
        self.assertIn("; last week 64%", text)


class CommandTests(TempHome):
    def run_cli(self, argv, platform):
        out = io.StringIO()
        snap = compat_fixture("normal")
        with mock.patch.object(sys, "platform", platform), \
                mock.patch.object(cli.core, "collect", return_value=snap), \
                mock.patch.object(alerts, "run", return_value=0) as run_alerts, \
                mock.patch.object(cli.subprocess, "run") as sub, \
                contextlib.redirect_stdout(out):
            rc = cli.main(argv)
        return rc, out.getvalue(), run_alerts, sub

    def test_swiftbar_linux_has_no_alerts(self):
        rc, out, run_alerts, sub = self.run_cli(["swiftbar"], "linux")
        self.assertEqual(rc, 0)
        self.assertIn("Refresh now", out)
        run_alerts.assert_not_called()
        sub.assert_not_called()

    def test_swiftbar_darwin_sends_alerts(self):
        rc, _, run_alerts, _ = self.run_cli(["swiftbar"], "darwin")
        self.assertEqual(rc, 0)
        run_alerts.assert_called_once()

    def test_notify(self):
        rc, out, run_alerts, sub = self.run_cli(["notify"], "linux")
        self.assertEqual(rc, 0)
        self.assertIn("macOS only", out)
        run_alerts.assert_not_called()
        sub.assert_not_called()
        rc, out, run_alerts, _ = self.run_cli(["notify"], "darwin")
        self.assertEqual(rc, 0)
        run_alerts.assert_called_once()

    def test_copy(self):
        rc, out, _, sub = self.run_cli(["swiftbar", "--copy"], "linux")
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("Claude: "))
        sub.assert_not_called()
        rc, out, _, sub = self.run_cli(["swiftbar", "--copy"], "darwin")
        self.assertEqual(sub.call_count, 1)
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(sub.call_args.args[0], ["/usr/bin/pbcopy"])
        self.assertTrue(sub.call_args.kwargs["input"].startswith(b"Claude: "))


    def test_swiftbar_failure_still_renders(self):
        out = io.StringIO()
        with mock.patch.object(cli.core, "collect", side_effect=RuntimeError("FAKESECRET detail")), \
                contextlib.redirect_stdout(out):
            rc = cli.main(["swiftbar"])
        self.assertEqual(rc, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0].partition(" | ")[0], "AI ⚠")
        self.assertEqual(lines[1], "---")
        self.assertIn("RuntimeError", out.getvalue())
        self.assertNotIn("FAKESECRET", out.getvalue())

    def test_swiftbar_config_error_still_renders(self):
        p = config.path()
        p.parent.mkdir(parents=True)
        p.write_text("[general\nbroken")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = cli.main(["swiftbar"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.getvalue().startswith("AI ⚠"))
        self.assertIn("config error", out.getvalue())


class DeadlineTests(TempHome):
    def test_keychain_extends_the_fetch_deadline(self):
        cfg = config.load()
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(core.fetch_deadline(["claude", "codex"], cfg), core.FETCH_DEADLINE_SECONDS)
        cfg["claude"]["credentials"] = claude.KEYCHAIN_CREDENTIALS
        self.assertEqual(core.fetch_deadline(["claude", "codex"], cfg),
                         core.FETCH_DEADLINE_SECONDS + creds.KEYCHAIN_TIMEOUT_SECONDS)
        self.assertEqual(core.fetch_deadline(["codex"], cfg), core.FETCH_DEADLINE_SECONDS)
        self.assertGreaterEqual(creds.KEYCHAIN_TIMEOUT_SECONDS, 60)
        # The default credentials file is missing in this temp HOME: on macOS that means the Keychain.
        cfg["claude"]["credentials"] = claude.DEFAULT_CREDENTIALS
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertGreater(core.fetch_deadline(["claude"], cfg), core.FETCH_DEADLINE_SECONDS)

    def test_gnome_extension_budget_unchanged(self):
        # The extension kills the CLI after 45 s; without the Keychain the CLI must finish first.
        js = (Path(__file__).resolve().parents[1] / "extension/ai-quota@psfranchi.github.io/extension.js").read_text()
        kill = int(re.search(r"CLI_TIMEOUT_SECONDS = (\d+)", js).group(1))
        self.assertLess(core.FETCH_DEADLINE_SECONDS, kill)


class CompatFixtureShapeTests(TempHome):
    """The compat fixtures must keep the shape core.collect really produces."""

    def real_snapshot(self):
        def fake(pid):
            def fetch(_cfg):
                from ai_quota.model import ProviderResult, Window
                r = ProviderResult(id=pid, name=pid.title(), fetched_at=iso(utcnow()))
                r.windows = [Window(id="session", label="5h", used_pct=10.0,
                                    resets_at=iso(utcnow() + timedelta(hours=2)), window_seconds=18000)]
                return r
            return mock.Mock(fetch=fetch, NAME=pid.title())
        with mock.patch.dict(core.PROVIDERS, {"claude": fake("claude"), "codex": fake("codex")}, clear=True):
            return core.collect(config.load(), force=True)

    def test_same_keys(self):
        real = self.real_snapshot()
        # Keys present only when there is data for them.
        optional_prov, optional_win = {"last_report"}, {"coverage", "top"}
        prov_keys = set(real["providers"][0]) - optional_prov
        win_keys = set(real["providers"][0]["windows"][0]) - optional_win
        for f in sorted(COMPAT_FIXTURES.glob("*.json")):
            with self.subTest(f.name):
                snap = compat_fixture(f.stem)
                self.assertEqual(set(snap), set(real))
                self.assertEqual(set(snap["settings"]), set(real["settings"]))
                self.assertEqual(snap["version"], core.SCHEMA_VERSION)
                for p in snap["providers"]:
                    self.assertLessEqual(prov_keys, set(p))
                    self.assertLessEqual(set(p) - prov_keys, optional_prov)
                    for w in p["windows"]:
                        self.assertLessEqual(win_keys, set(w))
                        self.assertLessEqual(set(w) - win_keys, optional_win)


if __name__ == "__main__":
    unittest.main()
