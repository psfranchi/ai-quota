import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402,F401  (no real Keychain / osascript / network in tests)

from ai_quota import config, core, creds, http, pace, render  # noqa: E402
from ai_quota.model import ProviderResult, Window, iso  # noqa: E402
from ai_quota.providers import claude, codex  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text())


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(base / "config"),
            "XDG_CACHE_HOME": str(base / "cache"),
            "XDG_STATE_HOME": str(base / "state"),
            # Default log paths (~/.claude/projects, ...) must never reach the real logs.
            "HOME": str(base / "home"),
        })
        self.env.start()
        self.base = base

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class ParseTests(unittest.TestCase):
    def test_claude(self):
        windows, extras = claude.parse(fixture("claude_usage.json"))
        self.assertEqual([w.id for w in windows], ["session", "weekly", "weekly_opus", "weekly_new_model"])
        self.assertEqual(windows[0].used_pct, 42.0)
        self.assertEqual(windows[0].window_seconds, 18000)
        self.assertEqual(windows[3].label, "New Model 7d")
        self.assertAlmostEqual(extras["extra_usage"]["used"], 12.34)
        self.assertAlmostEqual(extras["extra_usage"]["limit"], 50.0)

    def test_claude_plan(self):
        self.assertEqual(claude._plan({"subscriptionType": "max", "rateLimitTier": "default_claude_max_5x"}), "Max 5x")
        self.assertEqual(claude._plan({"subscriptionType": "pro"}), "Pro")

    def test_codex(self):
        windows, extras, plan = codex.parse(fixture("codex_usage.json"))
        self.assertEqual(plan, "Plus")
        self.assertEqual([(w.id, w.label, w.used_pct) for w in windows], [("session", "5h", 4.0), ("weekly", "wk", 26.0)])
        self.assertTrue(windows[0].resets_at.startswith("2030-01-01"))
        self.assertEqual(extras, {"reset_credits": 4})

    def test_codex_output_never_contains_email(self):
        res = ProviderResult(id="codex", name="Codex")
        res.windows, res.extras, res.plan = codex.parse(fixture("codex_usage.json"))
        self.assertNotIn("example.com", json.dumps(res.to_dict()))


class PaceTests(unittest.TestCase):
    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)

    def test_will_run_out(self):
        # 5h window, 2.5h elapsed, 80% used -> 32%/h -> 100% in ~37 min, reset in 2.5h
        reset = iso(self.now + timedelta(hours=2.5))
        p = pace.analyze(80, reset, 18000, self.now)
        self.assertEqual(p["status"], "will_run_out")
        self.assertIsNotNone(p["eta_full"])

    def test_ok(self):
        reset = iso(self.now + timedelta(hours=2.5))
        p = pace.analyze(20, reset, 18000, self.now)
        self.assertEqual(p["status"], "ok")
        self.assertAlmostEqual(p["projected_pct"], 40.0)

    def test_recent_rate_dominates(self):
        reset = iso(self.now + timedelta(hours=2.5))
        p = pace.analyze(20, reset, 18000, self.now, recent_rate_per_hour=40)
        self.assertEqual(p["status"], "will_run_out")

    def test_too_early(self):
        reset = iso(self.now + timedelta(hours=4, minutes=58))
        self.assertIsNone(pace.analyze(5, reset, 18000, self.now)["projected_pct"])

    def test_exhausted(self):
        self.assertEqual(pace.analyze(100, iso(self.now + timedelta(hours=1)), 18000, self.now)["status"], "exhausted")


class SecurityTests(unittest.TestCase):
    def test_allowlist(self):
        with self.assertRaises(http.HttpError):
            http.check_url("https://evil.example.com/x")
        with self.assertRaises(http.HttpError):
            http.check_url("http://api.anthropic.com/api/oauth/usage")
        http.check_url("https://api.anthropic.com/api/oauth/usage")

    def test_redirects_refused(self):
        handler = http._NoRedirect()
        req = mock.Mock(host="api.anthropic.com")
        with self.assertRaises(http.HttpError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://elsewhere.example/")

    def test_jwt_exp(self):
        import base64
        payload = base64.urlsafe_b64encode(b'{"exp": 1234}').decode().rstrip("=")
        self.assertEqual(creds.jwt_exp(f"x.{payload}.y"), 1234)
        self.assertIsNone(creds.jwt_exp("garbage"))

    def test_credentials_opened_read_only(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"claudeAiOauth": {"accessToken": "t", "expiresAt": 1}}, f)
        try:
            before = Path(f.name).read_bytes()
            res = claude.fetch({"credentials": f.name})  # expired -> no network
            self.assertEqual(res.status, "expired")
            self.assertEqual(Path(f.name).read_bytes(), before)
        finally:
            os.unlink(f.name)

    def test_symlinked_credentials_refused(self):
        with tempfile.TemporaryDirectory() as d:
            real = Path(d, "real.json")
            real.write_text("{}")
            link = Path(d, "link.json")
            link.symlink_to(real)
            with self.assertRaises(creds.CredentialError):
                creds.read_json_file(link)


class CollectTests(TempHome):
    def _fake(self, pid, pct, status="ok"):
        def fetch(_cfg):
            r = ProviderResult(id=pid, name=pid.title(), status=status)
            if status == "ok":
                r.windows = [Window(id="session", label="5h", used_pct=pct,
                                    resets_at=iso(datetime.now(timezone.utc) + timedelta(hours=2)),
                                    window_seconds=18000)]
                r.fetched_at = iso(datetime.now(timezone.utc))
            else:
                r.error = "network error"
            return r
        return mock.Mock(fetch=fetch, NAME=pid.title())

    def test_collect_cache_and_stale(self):
        cfg = config.load()
        with mock.patch.dict(core.PROVIDERS, {"claude": self._fake("claude", 50), "codex": self._fake("codex", 95)}, clear=True):
            snap = core.collect(cfg, force=True)
            self.assertEqual(snap["severity"], "critical")
            self.assertEqual(snap["worst_pct"], 95)
            self.assertTrue(core.collect(cfg)["from_cache"])
            cache = self.base / "cache" / "ai-quota" / "last.json"
            self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

        # Network goes down: keep last good data, flagged stale.
        with mock.patch.dict(core.PROVIDERS, {"claude": self._fake("claude", 0, "error"), "codex": self._fake("codex", 95)}, clear=True):
            snap = core.collect(cfg, force=True)
            cl = snap["providers"][0]
            self.assertTrue(cl["stale"])
            self.assertEqual(cl["windows"][0]["used_pct"], 50)

        for fmt in (render.pretty, render.line, render.waybar, render.statusline):
            self.assertTrue(fmt(snap))

    def test_provider_crash_isolated(self):
        boom = mock.Mock(NAME="Boom", fetch=mock.Mock(side_effect=RuntimeError("secret-token-xyz")))
        with mock.patch.dict(core.PROVIDERS, {"claude": boom}, clear=True):
            snap = core.collect(config.load(), force=True)
        self.assertEqual(snap["providers"][0]["status"], "error")
        self.assertNotIn("secret-token-xyz", json.dumps(snap))


def _win(label="7d", used=40.0, resets_at="+", top=None, coverage=None):
    if resets_at == "+":
        resets_at = iso(datetime.now(timezone.utc) + timedelta(days=2))
    return {"id": "weekly", "label": label, "used_pct": used, "resets_at": resets_at, "severity": "normal",
            "pace": None, "top": top, "coverage": coverage}


def _snap(*windows):
    return {"generated_at": iso(datetime.now(timezone.utc)), "severity": "normal", "worst_pct": 40.0,
            "settings": {"panel_style": "percent"},
            "providers": [{"id": "claude", "name": "Claude", "status": "ok", "stale": False, "severity": "normal",
                           "windows": list(windows), "extras": {}}]}


class BreakdownRenderTests(unittest.TestCase):
    TOP = [{"project": "alpha", "share_pct": 33.4}, {"project": "beta", "share_pct": 33.3},
           {"project": None, "share_pct": 33.3}]
    COV = {"logged_pct": 20.0, "unlogged_pct": 41.2, "unattributed_pct": 10.0}

    def test_round_shares_adds_up(self):
        self.assertEqual(render.round_shares([33.4, 33.3, 33.3]), [34, 33, 33])
        self.assertEqual(render.round_shares([62.5, 37.5]), [63, 37])  # tie: first wins
        self.assertEqual(render.round_shares([16.6, 16.6, 16.6, 16.6, 16.6, 17.0]), [17, 17, 17, 16, 16, 17])
        self.assertEqual(render.round_shares([]), [])
        self.assertEqual(render.project_shares(self.TOP), [("alpha", 34), ("beta", 33), ("other", 33)])

    def test_not_started_and_unknown_reset(self):
        fresh, unknown = _win("5h", used=0.0, resets_at=None), _win("7d", used=12.0, resets_at=None)
        self.assertEqual(render.no_reset_text(fresh), "not started")
        self.assertEqual(render.no_reset_text(unknown), "reset time unknown")
        self.assertIsNone(render.no_reset_text(_win()))
        snap = _snap(fresh, unknown)
        out = render.pretty(snap, color=False)
        self.assertIn("0.0%  not started", out)
        self.assertIn("12.0%  reset time unknown", out)
        self.assertNotIn("?", out)
        sb = render.swiftbar(snap, ["/usr/bin/python3", "/x/ai-quota"], "/x/config.toml")
        self.assertIn("  0%  not started", sb)
        self.assertIn(" 12%  reset time unknown", sb)
        self.assertNotIn("resets ?", sb)
        self.assertIn("5h 0% (not started), 7d 12% (reset time unknown)", render.summary(snap))
        self.assertIn("Claude 5h 0% 7d 12% not started", render.statusline(snap))
        self.assertIn("not started", json.loads(render.waybar(snap))["tooltip"])

    def test_status_breakdown_block(self):
        out = render.pretty(_snap(_win(top=self.TOP, coverage=self.COV)), color=False).splitlines()
        i = out.index("             by project (this computer):")
        self.assertEqual(out[i + 1:i + 6], [
            "               alpha   34%",
            "               beta    33%",
            "               other   33%",
            "             ~41% not from this computer (web, cloud or another machine)",
            "             ~10% can't split (no readings at the time; this computer or elsewhere)"])
        self.assertNotIn("of logged use", "\n".join(out))
        # Coverage only: its own heading.
        out = render.pretty(_snap(_win(coverage=self.COV)), color=False).splitlines()
        i = out.index("             usage source:")
        self.assertEqual(out[i + 1], "             ~41% not from this computer (web, cloud or another machine)")
        # Under SHOW_UNLOGGED_PCT: no coverage lines.
        small = {"logged_pct": 20.0, "unlogged_pct": 4.9, "unattributed_pct": 1.0}
        out = render.pretty(_snap(_win(top=self.TOP, coverage=small)), color=False)
        self.assertNotIn("not from this computer", out)
        self.assertNotIn("can't split", out)

    def test_swiftbar_breakdown_submenu(self):
        snap = _snap(_win("5h", coverage=self.COV), _win("7d", top=self.TOP), _win("opus", top=[]))
        lines = [ln.partition(" | ")[0] for ln in
                 render.swiftbar(snap, ["/usr/bin/python3", "/x/ai-quota"], "/x/config.toml").split("\n")]
        i = lines.index("Usage breakdown")
        self.assertEqual(lines[i + 1:i + 8], [
            "--5h — usage source",
            "--   ~41% not from this computer (web, cloud or another machine)",
            "--   ~10% can't split (no readings at the time; this computer or elsewhere)",
            "--7d — by project (this computer)",
            "--   alpha   34%",
            "--   beta    33%",
            "--   other   33%"])
        self.assertEqual(lines[i + 8], "---")
        # Nothing to show: no submenu.
        out = render.swiftbar(_snap(_win()), ["/usr/bin/python3", "/x/ai-quota"], "/x/config.toml")
        self.assertNotIn("Usage breakdown", out)
        self.assertFalse(render.has_breakdown(_win(coverage={"unlogged_pct": 2.0})))


if __name__ == "__main__":
    unittest.main()
