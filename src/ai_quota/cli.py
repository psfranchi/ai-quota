from __future__ import annotations

import argparse
import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__, advise, alerts, claude_hook, config, core, creds, history, http, paths, render, report, usage_logs, usage_query
from .model import iso, utcnow
from .providers import PROVIDERS


PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # checkout or pinned copy
INSTALL_BASE = Path.home() / ".local/share/ai-quota"
PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")
CA_VARS = ("SSL_CERT_FILE", "SSL_CERT_DIR")
PBCOPY = "/usr/bin/pbcopy"
KEYCHAIN_NOTE = (
    "macOS asks before ai-quota reads this Keychain item. \"Allow\" asks again on every refresh;"
    " \"Always Allow\" lets any program running as you read the item via /usr/bin/security.")


def installed_revision() -> str:
    """The git revision install.sh wrote next to this copy, if any."""
    try:
        rev = (PACKAGE_ROOT / "REVISION").read_text().strip()
    except OSError:
        return "dev (working tree)"
    return render.clean(rev)[:40] or "unknown"


def version_string() -> str:
    """`ai-quota X.Y.Z (rev <12 hex>)` for a pinned copy, `(dev)` otherwise."""
    rev = installed_revision()
    tag = "dev" if rev.startswith("dev") else f"rev {rev[:12]}"
    return f"ai-quota {__version__} ({tag})"


def install_mode() -> str:
    link = Path.home() / ".local/bin/ai-quota"
    if not link.exists():
        return "not installed (~/.local/bin/ai-quota missing)"
    target = link.resolve()
    if target.is_relative_to(INSTALL_BASE.resolve()):
        return f"pinned copy ({target.parents[1]})"
    return f"dev: symlink to working tree ({target.parents[1]})"


def proxy_warnings() -> list[str]:
    """Active proxy / CA overrides, with any user:password stripped."""
    out = []
    for var in PROXY_VARS:
        value = os.environ.get(var)
        if value:
            parts = urllib.parse.urlsplit(value if "://" in value else f"//{value}")
            host = parts.hostname or "?"
            try:
                port = f":{parts.port}" if parts.port else ""
            except ValueError:
                port = ""
            out.append(f"{var} is set: traffic goes through proxy {render.clean(host)}{port}")
    for var in CA_VARS:
        if os.environ.get(var):
            out.append(f"{var} is set: TLS trusts a custom CA bundle")
    return out


def _credentials_file_state(p: Path) -> str:
    """Doctor state of a credentials file from lstat only (never opened or read).

    A dangling or looping symlink is "broken link", not "not set up": something
    is there, it just does not resolve."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return "not set up"
    except OSError:
        return "unreadable"
    if stat.S_ISLNK(st.st_mode):
        try:
            os.stat(p)
        except FileNotFoundError:
            return "broken link"
        except OSError as e:
            return "broken link" if e.errno == errno.ELOOP else "unreadable"
    return "found"


def cmd_doctor(cfg: dict) -> int:
    """Show exactly what this tool reads, writes and contacts."""
    print(f"ai-quota {__version__}")
    print(f"Revision: {installed_revision()}")
    print(f"Install mode: {install_mode()}\n")
    print("Network: only these hosts are contacted (directly, or through your configured proxy;"
          " https, no redirects):")
    for h in sorted(http.ALLOWED_HOSTS):
        print(f"  - {h}")
    for warning in proxy_warnings():
        print(f"      ⚠ {warning}")
    print("\nCredentials (opened read-only, never modified, never copied):")
    ok = True
    for pid, mod in PROVIDERS.items():
        pc = cfg.get(pid, {})
        source = mod.credentials_source(pc) if hasattr(mod, "credentials_source") else \
            pc.get("credentials", mod.DEFAULT_CREDENTIALS)
        service = creds.keychain_service(source)
        if service is not None:
            # Not probed here: even a lookup could show the Keychain prompt.
            state = "disabled" if not pc.get("enabled", True) else "read on refresh"
            print(f"  - {mod.NAME:<7} macOS Keychain item \"{render.clean(service)}\""
                  f" (via /usr/bin/security; output kept in memory only)  [{state}]")
            print(f"      {KEYCHAIN_NOTE}")
            continue
        p = Path(source).expanduser()
        state = "disabled" if not pc.get("enabled", True) else _credentials_file_state(p)
        print(f"  - {mod.NAME:<7} {p}  [{state}]")
        if state == "not set up" and getattr(mod, "SETUP_HINT", None):
            print(f"      not logged in on this machine: {mod.SETUP_HINT}")
        if pid == "codex" and state == "not set up":
            print("      Codex may be set to keep its login in the system keyring"
                  " (cli_auth_credentials_store); that is not supported yet.")
        if state == "unreadable":
            ok = False
            continue  # permission_problems would hit the same lstat error
        for prob in creds.permission_problems(p):
            ok = False
            print(f"      ⚠ {prob}")
    bcfg = cfg.get("breakdown", {})
    print("\nLocal session logs for the usage breakdown (read-only; message text is never stored):")
    for src in usage_logs.SOURCES:
        p = Path(bcfg.get(f"{src}_logs") or usage_logs.DEFAULT_LOGS[src]).expanduser()
        state = "disabled" if not bcfg.get("enabled", True) else ("found" if p.is_dir() else "missing")
        print(f"  - {PROVIDERS[src].NAME if src in PROVIDERS else src:<7} {p}  [{state}]")
    print("  `ai-quota usage` reads the same logs on demand; nothing is stored.")
    print("\nFiles written (mode 600, dirs 700; no tokens: percentages, timestamps, plan names and,"
          " for the breakdown, project folder names, model families and token-derived units):")
    print(f"  - config   {config.path()}")
    print(f"  - cache    {paths.cache_dir()}")
    print(f"  - logindex {paths.cache_dir() / 'logindex.json'}")
    print(f"  - history  {paths.state_dir() / 'history.jsonl'}")
    print(f"  - reports  {paths.state_dir() / 'reports.jsonl'}")
    for d in (paths.cache_dir(), paths.state_dir()):
        if d.exists() and (d.stat().st_mode & 0o077):
            ok = False
            print(f"      ⚠ {d} is accessible by others")
    if paths.old_install_present():
        ok = False
        print(f"      ⚠ old install still present: remove {paths.legacy_bin()} (rm {paths.legacy_bin()})"
              " and re-run ./install.sh; the old ai-credits data folders move once it is gone")
    else:
        for legacy, new in paths.legacy_leftovers():
            if new == paths.cache_dir() and os.path.lexists(new):
                print(f"      note: old cache folder {legacy} is left over; safe to delete")
                continue
            ok = False
            why = ("it already exists" if os.path.lexists(new)
                   else "not a directory of yours, a symlink, or writable by others")
            how = ("history.jsonl / reports.jsonl live there and must be merged by hand"
                   if new == paths.state_dir() else "merge or delete it by hand")
            print(f"      ⚠ old data folder {legacy} was not moved to {new} ({why}); {how}")
    if sys.platform == "darwin":
        print("\nMenu bar: SwiftBar plugin ai-quota.5m.sh (installed by ./install.sh when SwiftBar is set up)")
        print("Notifications: /usr/bin/osascript, sent by `ai-quota swiftbar` / `ai-quota notify`")
    else:
        ext = Path.home() / ".local/share/gnome-shell/extensions/ai-quota@psfranchi.github.io"
        print(f"\nGNOME extension: {'installed' if ext.exists() else 'not installed'} ({ext})")
    print(f"CLI on PATH: {shutil.which('ai-quota') or 'no'}")
    print("\n" + ("All checks passed." if ok else "Some checks need attention."))
    return 0 if ok else 1


def cmd_history(args) -> int:
    rows = history.load()
    for pid in PROVIDERS:
        wids = sorted({r["w"] for r in rows if r.get("p") == pid})
        for wid in wids:
            pts = history.series(rows, pid, wid, args.hours)
            if not pts:
                continue
            spark = history.sparkline(rows, pid, wid, args.hours, buckets=max(1, min(60, int(args.hours))))
            print(f"{pid:<7} {wid:<14} now {pts[-1][1]:5.1f}%  peak {max(p[1] for p in pts):5.1f}%  {spark}")
    return 0


def _window_matches(w: dict, which: str | None) -> bool:
    secs = w.get("window_seconds") or 0
    if which == "5h":
        return 0 < secs < 86400
    if which == "week":
        return secs >= 86400
    return True


def cmd_breakdown(cfg: dict, args) -> int:
    """Estimated per-project share of each window, from the local session logs."""
    if not cfg.get("breakdown", {}).get("enabled", True):
        print("The usage breakdown is disabled ([breakdown] enabled = false).")
        return 0
    # core.collect updates the log index under its fetch lock; force a fetch
    # only when the index is older than the fetch interval.
    age = usage_logs.index_age()
    stale_index = age is None or not 0 <= age < cfg["general"]["min_fetch_seconds"]
    snap = core.collect(cfg, force=args.force or stale_index)
    if usage_logs.index_age() is None:  # e.g. an unwritable cache dir; never a traceback
        print("cannot read the session logs", file=sys.stderr)
        return 1
    index = usage_logs.load_index()
    now = utcnow()
    shown = False
    for p in snap["providers"]:
        if p["id"] not in usage_logs.SOURCES or not (p["status"] == "ok" or p.get("stale")):
            continue
        for w in p["windows"]:
            bounds = usage_logs.window_bounds(w.get("resets_at"), w.get("window_seconds"))
            applies, family = core.breakdown_family(p["id"], w.get("id", ""))
            if not bounds or not applies or not _window_matches(w, args.window):
                continue
            if p.get("stale") and bounds[1] <= now:  # reset since the last good data
                continue
            shown = True
            cov = w.get("coverage") if isinstance(w.get("coverage"), dict) else None
            # With a coverage split, the estimates share only the logged part of the window.
            rows = usage_logs.breakdown(index, p["id"], *bounds, used_pct=core.logged_used(w["used_pct"], cov),
                                        top=10, family=family)
            print(f"{render.clean(p['name'])} {render.clean(w['label'])}: {w['used_pct']:.0f}% used"
                  f" since {render.local_time(iso(bounds[0]), with_day=True)}")
            if not rows:
                print("  no local usage logged in this window")
            else:
                print(f"  {'project':<28} {'model':<14} {'share':>6} {'est. %':>7}")
                for r in rows:
                    name = render.clean(r["project"]) if r["project"] is not None else "(other)"
                    est = f"~{r['est_pct']:.0f}%" if r["est_pct"] is not None else "?"
                    print(f"  {name[:28]:<28} {render.clean(r['family'] or '')[:14]:<14}"
                          f" {r['share_pct']:5.0f}% {est:>7}")
            for key, label, always in (("unlogged_pct", "not from this computer (web, cloud or another machine)", True),
                                       ("unattributed_pct", "can't split (no readings at the time)", False)):
                v = render._pct(cov, key)
                if v is not None and (always or v > 0):
                    print(f"  {label:<54} {'~' + format(v, '.0f') + '%':>7}")
            print()
    if not shown:
        print("No window data to break down (see `ai-quota status`).")
        return 1
    print("Shares are estimates from local Claude Code / Codex session logs (token counts weighted by"
          " model), not exact quota accounting.")
    print("Estimates from this machine's Claude Code / Codex logs only; web, desktop and other machines"
          " aren't included.")
    return 0


def _compact(n) -> str:
    """1234 -> 1.2k, 2500000 -> 2.5M (text output only)."""
    if n is None:
        return "-"
    for div, suffix in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(n) >= div:
            return f"{n / div:.1f}{suffix}"
    return f"{n:.0f}"


def _usage_text(rows: list[dict], by: str, cov: dict, project: str | None) -> None:
    head = f"Token use {cov['since']} .. {cov['until']}" + (f", project {render.clean(project)}" if project else "")
    print(head + (" (per session)" if by == "session" else ""))
    if not rows:
        print("  no logged usage in this period")
    elif by == "day":
        print(f"  {'date':<10} {'provider':<7} {'model':<14} {'sess':>4} {'input':>7} {'c.write':>7}"
              f" {'c.read':>7} {'output':>7} {'subagt':>7} {'units':>7} {'1st c.w':>7} {'tok/ses':>7}")
        for r in rows:
            t = r["tokens"]
            print(f"  {r['date']:<10} {r['provider']:<7} {render.clean(r['family'])[:14]:<14} {r['sessions']:>4}"
                  f" {_compact(t['input']):>7} {_compact(t['cache_write']):>7} {_compact(t['cache_read']):>7}"
                  f" {_compact(t['output']):>7} {_compact(r['subagent_tokens']):>7} {_compact(r['units']):>7}"
                  f" {_compact(r['first_msg']['median_cache_write']):>7} {_compact(r['tokens_per_session']):>7}")
    else:
        print(f"  {'start':<16} {'provider':<7} {'model':<14} {'project':<24} {'1st in':>7} {'1st c.w':>7}"
              f" {'total':>7}")
        for r in rows:
            print(f"  {r['start'][:16].replace('T', ' '):<16} {r['provider']:<7} {render.clean(r['family'])[:14]:<14}"
                  f" {render.clean(r['project'])[:24]:<24} {_compact(r['first']['input']):>7}"
                  f" {_compact(r['first']['cache_write']):>7} {_compact(r['total_tokens']):>7}")
    oldest = ", ".join(f"{p} {d or 'none'}" for p, d in cov["oldest"].items())
    print(f"Coverage: {cov['files_scanned']} log files; oldest log: {oldest}.")
    if cov["truncated"]:
        print(f"TRUNCATED: logs start after {cov['since']}; days before the oldest log show no usage"
              " because there are no logs, not because nothing was used.")
    if cov["partial"]:
        print("PARTIAL: the scan stopped early (time budget or a very large file); totals are too low.")
    print("Token counts from this computer's Claude Code / Codex logs only; subagent tokens are in the totals,"
          " never in sessions or first-message medians.")


def cmd_usage(cfg: dict, args) -> int:
    """Token use per day or per session over a period, read from the local session logs now."""
    bcfg = cfg.get("breakdown", {})
    if not bcfg.get("enabled", True):
        print("The usage breakdown is disabled ([breakdown] enabled = false).", file=sys.stderr)
        return 1
    today = date.today()
    until = args.until or today
    since = args.since or until - timedelta(days=6)   # 7 days, both included
    if since > until:
        print("ai-quota usage: --since must not be after --until (default: today)", file=sys.stderr)
        return 2
    providers = (args.provider,) if args.provider else usage_logs.SOURCES
    start = datetime.combine(since, datetime.min.time()).astimezone()
    end = datetime.combine(until + timedelta(days=1), datetime.min.time()).astimezone()
    res = usage_logs.scan(bcfg, start, end, providers=providers)
    rows = usage_query.aggregate(res, by=args.by, project=args.project, provider=args.provider)
    cov = usage_query.coverage(res, since, until, providers)
    no_logs = all(d is None for d in cov["oldest"].values())
    if args.json:
        print(json.dumps({
            "kind": "ai-quota.usage", "version": 1, "generated_at": iso(utcnow()),
            "tz": datetime.now().astimezone().isoformat()[-6:],   # offset when generated
            "query": {"since": since.isoformat(), "until": until.isoformat(), "by": args.by,
                      "project": args.project, "provider": args.provider},
            "coverage": cov, "rows": rows}, separators=(",", ":")))
    elif no_logs:
        print("No Claude Code / Codex session logs found (see `ai-quota doctor`).", file=sys.stderr)
    else:
        _usage_text(rows, args.by, cov, args.project)
    return 1 if no_logs else 0


def cmd_report(cfg: dict, args) -> int:
    """The latest weekly report per provider (all stored ones with --all)."""
    snap = core.collect(cfg, force=args.force)  # builds any missing report
    names = {p["id"]: p["name"] for p in snap["providers"]}
    reports = report.load()
    shown = False
    for pid, mod in PROVIDERS.items():
        if args.provider and pid != args.provider:
            continue
        mine = sorted((r for r in reports if r["provider"] == pid), key=lambda r: r["end"], reverse=True)
        for r in mine if args.all else mine[:1]:
            print(render.report_text(r, names.get(pid, mod.NAME)) + "\n")
            shown = True
    if not shown:
        print("No weekly report yet: one is written when a weekly window resets"
              " (it needs local history of that window).")
        return 1
    print("Shares from this computer vs. not from this computer are estimates from local session logs and usage history.")
    return 0


def cmd_config(args) -> int:
    """`config get [--json]` / `config set SECTION.KEY VALUE` for the allowlisted settings."""
    if args.action == "set":
        try:
            name, value = config.set_value(args.name, args.value)
        except (ValueError, OSError) as e:
            print(f"ai-quota: config set: {e}", file=sys.stderr)
            return 2
        print(f"{name} = {config._toml(value)}")
        return 0
    try:
        settings = config.editable(config.load())
    except Exception as e:
        print(f"config error in {config.path()}: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"settings": settings}, indent=1))
    else:
        for name, s in settings.items():
            print(f"{name} = {config._toml(s['value'])}")
    return 0


def cmd_advise(cfg: dict, args) -> int:
    """Which engine to send delegated work to. Cache only: no lock wait, no fetch,
    no network, so it answers at once (callers time out after a few seconds,
    and a sandboxed caller may have no network). A snapshot over 15 min old
    rates every engine unknown. When the cache is missing or stale it starts
    a detached background refresh (claude_hook.maybe_refresh) for next time."""
    snap = core.cached_snapshot(cfg)
    adv = advise.advise(snap or {}, cfg, current=args.current, task=args.task)
    print(core.dumps(adv, separators=(",", ":")) if args.json else render.advise_text(adv))
    sys.stdout.flush()
    try:
        claude_hook.maybe_refresh(snap, cfg)  # after the output; never waited on
    except Exception:  # noqa: BLE001 - e.g. a read-only sandbox: the answer stands
        pass
    return 0 if adv["prefer"] is not None else 1


HOOK_STDIN_LIMIT = 1 << 20  # Claude Code's hook JSON; read (bounded) and ignored
HOOK_ALARM_S = 5  # cache only, so this is a backstop


def cmd_hook(argv: list[str]) -> int:
    """`ai-quota hook claude-pretool`: a hint for Claude Code before it spawns a
    subagent. Prints an additionalContext note only when work should go to the
    other engine; otherwise nothing. Reads the cache only (no fetch; at most a
    non-blocking probe of the fetch lock, released at once), never makes a
    permission decision and always exits 0 (exit 2 would block
    the tool call). When the cache is missing or stale it starts a detached
    background refresh (claude_hook.maybe_refresh) for the next spawn."""
    import signal

    def _timeout(*_):
        raise TimeoutError

    try:
        if hasattr(signal, "SIGALRM"):
            signal.signal(signal.SIGALRM, _timeout)
            signal.alarm(HOOK_ALARM_S)
        if argv != ["claude-pretool"]:
            print("usage: ai-quota hook claude-pretool", file=sys.stderr)
            return 0
        if sys.stdin is not None and not sys.stdin.isatty():
            sys.stdin.buffer.read(HOOK_STDIN_LIMIT)
        cfg = config.load()
        snap = core.cached_snapshot(cfg)
        out = claude_hook.pretool_output(advise.advise(snap, cfg, current="claude")) if snap else None
        if out:
            print(json.dumps(out, separators=(",", ":")))
            sys.stdout.flush()
        claude_hook.maybe_refresh(snap, cfg)  # after the output: a detached fetch, never waited on
    except BaseException:  # noqa: BLE001 - a hint must never fail or block the tool call
        pass
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)
    return 0


def cmd_setup(args) -> int:
    """`ai-quota setup claude-hook --add|--remove` (used by install.sh / uninstall.sh)."""
    try:
        msg = (claude_hook.add if args.add else claude_hook.remove)(Path.home())
    except (claude_hook.SettingsError, OSError) as e:
        print(f"ai-quota: {e}; settings.json left unchanged", file=sys.stderr)
        return 1
    print(msg)
    return 0


def _send_alerts(snap: dict) -> int:
    """Run the alert check (macOS only; GNOME has the extension). Never fails the caller."""
    try:
        return alerts.run(snap)
    except Exception as e:
        print(f"ai-quota: notify failed ({type(e).__name__})", file=sys.stderr)
        return 0


def cmd_notify(cfg: dict, args) -> int:
    if sys.platform != "darwin":
        print("ai-quota notify: macOS only (on GNOME the extension sends notifications); nothing sent.")
        return 0
    sent = _send_alerts(core.collect(cfg, force=args.force))
    print(f"{sent} notification{'' if sent == 1 else 's'} sent")
    return 0


def cmd_swiftbar(cfg: dict, args) -> int:
    if args.copy:
        return _copy_summary(core.collect(cfg, force=args.force))
    # A menu bar item must always render: any failure becomes a minimal valid item.
    try:
        snap = core.collect(cfg, force=args.force)
        out = render.swiftbar(snap, [sys.executable, "-I", str(Path.home() / ".local/bin/ai-quota")],
                              str(config.path()))
    except Exception as e:
        print(render.swiftbar_failed(f"failed ({type(e).__name__})"))
        return 0
    print(out)
    if sys.platform == "darwin":
        _send_alerts(snap)
    return 0


def _copy_summary(snap: dict) -> int:
    """`swiftbar --copy`: the summary to the macOS clipboard (printed elsewhere)."""
    text = render.summary(snap)
    if sys.platform != "darwin":
        print(text)
        return 0
    try:
        subprocess.run([PBCOPY], input=text.encode(), env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        print("ai-quota: could not copy the summary", file=sys.stderr)
        return 1
    return 0


def _positive_hours(v: str) -> float:
    try:
        h = float(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {v!r}") from None
    if not h > 0 or h > 24 * 366:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return h


def _iso_date(v: str) -> date:
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError
        return date.fromisoformat(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {v!r}") from None


def _project_name(v: str) -> str:
    if not usage_query.valid_project(v):
        raise argparse.ArgumentTypeError("a project folder name (letters, digits, '._ +-', up to 48 characters)")
    return v


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    argv = sys.argv[1:] if argv is None else argv
    # Before anything that could fail, print or move folders. --force means
    # nothing to the hook (cache only) and is dropped wherever it is.
    lead = next((i for i, a in enumerate(argv) if a not in ("-f", "--force")), len(argv))
    if argv[lead:lead + 1] == ["hook"]:
        return cmd_hook([a for a in argv[lead + 1:] if a not in ("-f", "--force")])
    # One-time move of the pre-0.6.1 ai-credits data folders. Reported on stderr so
    # json / waybar / statusline output stays clean.
    for old, new in paths.migrate_legacy():
        print(f"ai-quota: moved old data folder {old} to {new}", file=sys.stderr)
    # --force is accepted before or after the subcommand. The subcommand copy
    # uses SUPPRESS so it doesn't overwrite a value given before it.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-f", "--force", action="store_true", default=argparse.SUPPRESS,
                        help="bypass the cache and fetch now")
    ap = argparse.ArgumentParser(prog="ai-quota", description="Show Claude / Codex plan usage.")
    ap.add_argument("--version", action="version", version=version_string())
    ap.add_argument("-f", "--force", action="store_true", help="bypass the cache and fetch now")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", parents=[common], help="pretty terminal view (default)")
    sub.add_parser("json", parents=[common], help="full JSON snapshot (used by the GNOME extension)")
    sub.add_parser("line", parents=[common], help="one line, for tmux / scripts")
    sub.add_parser("waybar", parents=[common], help="waybar custom-module JSON")
    sub.add_parser("statusline", parents=[common], help="Claude Code statusLine output")
    adv = sub.add_parser("advise", help="which engine has room for delegated work (cached data only)")
    adv.add_argument("--current", choices=tuple(PROVIDERS), help="the engine asking; stay on it unless it is low")
    adv.add_argument("--json", action="store_true", help="one compact JSON line")
    adv.add_argument("--task", choices=advise.TASKS, default="other",
                     help="what the work is; summarize / locate may go to the [local] model (default: other)")
    hk = sub.add_parser("hook", help="Claude Code hook: hint before a subagent spawn (always exits 0)")
    hk.add_argument("name", choices=("claude-pretool",))
    st = sub.add_parser("setup", help="add/remove the opt-in Claude Code hook in ~/.claude/settings.json")
    st.add_argument("target", choices=("claude-hook",))
    stg = st.add_mutually_exclusive_group(required=True)
    stg.add_argument("--add", action="store_true", help="add the PreToolUse entry (idempotent)")
    stg.add_argument("--remove", action="store_true", help="remove only our entry")
    sw = sub.add_parser("swiftbar", parents=[common], help="macOS SwiftBar plugin output (also sends alerts)")
    sw.add_argument("--copy", action="store_true", help="copy the usage summary to the clipboard")
    sub.add_parser("notify", parents=[common], help="send due usage alerts as macOS notifications")
    sub.add_parser("doctor", help="security & setup self-check")
    h = sub.add_parser("history", help="usage trends from local history")
    h.add_argument("--hours", type=_positive_hours, default=24)
    b = sub.add_parser("breakdown", parents=[common], help="estimated per-project share of each window")
    b.add_argument("--window", choices=("5h", "week"), help="only this window")
    r = sub.add_parser("report", parents=[common], help="weekly report of the last ended weekly window")
    r.add_argument("--provider", choices=tuple(PROVIDERS), help="only this provider")
    r.add_argument("--all", action="store_true", help="every stored report, newest first")
    u = sub.add_parser("usage", help="token use per day or per session over a period (local logs, read now)",
                       description="Token use from this computer's Claude Code / Codex session logs, read now;"
                       " nothing is stored. Subagent tokens count in the totals but are never sessions."
                       " Session rows hold main-session tokens only (a subagent can't be linked to its session).")
    u.add_argument("--project", type=_project_name, help="only this project folder name (basename)")
    u.add_argument("--since", type=_iso_date, help="first day, YYYY-MM-DD (default: 6 days before --until, so 7 days)")
    u.add_argument("--until", type=_iso_date, help="last day, YYYY-MM-DD, included (default: today)")
    u.add_argument("--by", choices=("day", "session"), default="day", help="one row per day (default) or session")
    u.add_argument("--provider", choices=usage_logs.SOURCES, help="only this provider")
    u.add_argument("--json", action="store_true", help="one compact JSON line (stable keys, version 1)")
    sub.add_parser("init-config", help=f"write default config to {config.path()}")
    c = sub.add_parser("config", help="get or set the settings the preferences window can change")
    csub = c.add_subparsers(dest="action", required=True)
    cg = csub.add_parser("get", help="print the editable settings")
    cg.add_argument("--json", action="store_true", help="as JSON, with bounds (used by the preferences window)")
    cs = csub.add_parser("set", help="change one setting in config.toml (comments are kept)")
    cs.add_argument("name", metavar="SECTION.KEY")
    cs.add_argument("value", metavar="VALUE", help='a TOML value, e.g. 70, true, [75, 90, 100], "bars"')
    args = ap.parse_args(argv)
    if args.cmd == "advise" and args.force:
        ap.error("advise reads cached data only; --force is not supported")

    if args.cmd == "init-config":
        print(("created " if config.init() else "already exists: ") + str(config.path()))
        return 0
    if args.cmd == "config":
        return cmd_config(args)
    if args.cmd == "setup":
        return cmd_setup(args)
    try:
        cfg = config.load()
    except Exception as e:
        print(f"config error in {config.path()}: {e}", file=sys.stderr)
        if args.cmd == "swiftbar" and not args.copy:
            print(render.swiftbar_failed("config error in config.toml"))
            return 0
        return 2
    if args.cmd == "doctor":
        return cmd_doctor(cfg)
    if args.cmd == "history":
        return cmd_history(args)
    if args.cmd == "breakdown":
        return cmd_breakdown(cfg, args)
    if args.cmd == "report":
        return cmd_report(cfg, args)
    if args.cmd == "usage":
        return cmd_usage(cfg, args)
    if args.cmd == "swiftbar":
        return cmd_swiftbar(cfg, args)
    if args.cmd == "notify":
        return cmd_notify(cfg, args)
    if args.cmd == "advise":
        return cmd_advise(cfg, args)
    if args.cmd == "statusline" and not sys.stdin.isatty():
        sys.stdin.read()  # Claude Code pipes session JSON; we don't need it

    snap = core.collect(cfg, force=args.force)
    fmt = args.cmd or "status"
    if fmt == "json":
        print(core.dumps(snap, indent=1))
    elif fmt == "line":
        print(render.line(snap))
    elif fmt == "waybar":
        print(render.waybar(snap))
    elif fmt == "statusline":
        print(render.statusline(snap))
    else:
        print(render.pretty(snap))
    # Bars (waybar, statusline) must always render, so they exit 0. The
    # scriptable formats signal "no usable data" with exit 1.
    if fmt in ("waybar", "statusline"):
        return 0
    usable = any(p["status"] == "ok" or p.get("stale") for p in snap["providers"])
    return 0 if usable else 1
