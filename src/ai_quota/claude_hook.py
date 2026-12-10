"""Claude Code integration: the PreToolUse hint and its entry in settings.json.

`pretool_output` turns an `advise` result into the hook's JSON: only an
`additionalContext` note, never a permission decision. `add` / `remove` edit
~/.claude/settings.json (opt-in, `install.sh --claude-hook`): our entry is
the one whose command is exactly `command_for(home)`; everything else in the
file is kept as it is. `maybe_refresh` starts a detached `ai-quota json` when
the cache the hook answered from is missing or stale, so the next spawn sees
fresh data; the hook itself never waits on it.
"""

from __future__ import annotations

import errno
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import paths
from .model import parse_iso, utcnow
from .render import clean

MATCHER = "Agent|Task"  # the subagent tool ("Task" in older Claude Code)
TIMEOUT_S = 10
MAX_CONTEXT = 400
BACKUP_PREFIX = ".ai-quota-backup-"


def pretool_output(adv: dict) -> dict | None:
    """The PreToolUse hook output when work should go to the other engine, else None."""
    prefer = adv.get("prefer")
    if adv.get("switch") is not True or not isinstance(prefer, str) or not prefer:
        return None
    prefer = clean(prefer)[:32]
    reason = clean(str(adv.get("reason") or ""))[:200]
    # PreToolUse context arrives after this Agent call is already committed, so
    # the note is about the NEXT delegation only. Read-only work may move on its
    # own; build/write work needs the user's OK (quota-dispatch skill). The
    # guidance comes first so the length cap only ever trims the reason.
    note = (f"ai-quota: {prefer} has more quota room. This call proceeds as is. For further read-only "
            f"delegated work (explore, review, research) prefer {prefer} per the quota-dispatch skill "
            f"and tell the user in one line; ask the user before sending build/write work to {prefer}. "
            f"Quota: {reason}.")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note[:MAX_CONTEXT]}}


REFRESH_STAMP = "refresh.spawned"  # mtime only: when the hook last started a refresh
REFRESH_DEBOUNCE_S = (5, 30)  # min_fetch_seconds clamped to this range
_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL",
             # so the refresh also works behind a proxy / with a custom CA bundle
             "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
             "SSL_CERT_FILE", "SSL_CERT_DIR")


def _launcher() -> Path:
    """bin/ai-quota of this copy (the checkout or the pinned ~/.local/share/ai-quota/<rev>/)."""
    return Path(__file__).resolve().parents[2] / "bin" / "ai-quota"


def _is_stale(snap: dict | None, min_fetch: float) -> bool:
    if not snap:
        return True
    gen = parse_iso(snap.get("generated_at")) if isinstance(snap.get("generated_at"), str) else None
    if gen is None:
        return True
    age = (utcnow() - gen).total_seconds()
    return not 0 <= age < min_fetch


def _fetch_running(cache: Path) -> bool:
    """A non-blocking probe of core.collect's fetch.lock, released at once."""
    import fcntl

    try:
        fd = os.open(cache / "fetch.lock", os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def _recently_spawned(stamp: Path, window: float) -> bool:
    try:
        st = os.lstat(stamp)
    except FileNotFoundError:
        return False
    return 0 <= time.time() - st.st_mtime < window


def _touch(stamp: Path) -> None:
    fd = os.open(stamp, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.utime(fd)
    finally:
        os.close(fd)


def maybe_refresh(snap: dict | None, cfg: dict) -> bool:
    """Start a detached `ai-quota json` (no --force) when the cache is missing or
    older than min_fetch_seconds. Debounced: not while a fetch holds the lock,
    nor within min_fetch_seconds (clamped to REFRESH_DEBOUNCE_S) of the last
    spawn. core.collect's lock still allows one network fetch at a time; this
    only avoids a burst of processes. Never waits. Returns True if started."""
    min_fetch = cfg["general"]["min_fetch_seconds"]
    if not _is_stale(snap, min_fetch):
        return False
    launcher = _launcher()
    if not launcher.is_file():
        return False
    cache = paths.ensure_private_dir(paths.cache_dir())
    stamp = cache / REFRESH_STAMP
    lo, hi = REFRESH_DEBOUNCE_S
    if _fetch_running(cache) or _recently_spawned(stamp, min(max(min_fetch, lo), hi)):
        return False
    _touch(stamp)
    env = {k: v for k, v in os.environ.items() if k in _ENV_KEEP or k.startswith("XDG_")}
    subprocess.Popen([sys.executable, "-I", str(launcher), "json"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                     start_new_session=True, env=env, cwd=str(Path.home()))
    return True


def settings_path(home: Path) -> Path:
    return home / ".claude" / "settings.json"


def command_for(home: Path) -> str:
    return f"{shlex.quote(str(home / '.local/bin/ai-quota'))} hook claude-pretool"


class SettingsError(Exception):
    """settings.json can't be edited safely; it was left unchanged."""


class _Original:
    """What we read from settings.json: the parsed object, its mode, the exact
    bytes (for the backup) and its identity (to detect a change before we
    replace it)."""

    def __init__(self, data: dict, st: os.stat_result, raw: bytes):
        self.data, self.raw = data, raw
        self.mode = stat.S_IMODE(st.st_mode)
        self.ident = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _read(path: Path) -> _Original | None:
    """The current settings, or None if the file does not exist. Opened once
    (no follow, non-blocking so a FIFO can't hang us) and checked on the open
    descriptor, so what we check is what we read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise SettingsError(f"{path} is not a regular file (symlink?); edit it by hand") from None
        raise
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise SettingsError(f"{path} is not a regular file (symlink?); edit it by hand")
        if st.st_uid != os.getuid():
            raise SettingsError(f"{path} is owned by another user")
        raw = f.read()
    try:
        text = raw.decode("utf-8")
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        raise SettingsError(f"{path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} is not a JSON object")
    return _Original(data, st, raw)


def _pre_tool_list(data: dict, path: Path, create: bool) -> list | None:
    hooks = data.get("hooks")
    if hooks is None:
        if not create:
            return None
        hooks = data["hooks"] = {}
    if not isinstance(hooks, dict):
        raise SettingsError(f'{path}: "hooks" is not an object')
    pre = hooks.get("PreToolUse")
    if pre is None:
        if not create:
            return None
        pre = hooks["PreToolUse"] = []
    if not isinstance(pre, list):
        raise SettingsError(f'{path}: "hooks.PreToolUse" is not a list')
    return pre


def _is_ours(hook, command: str) -> bool:
    return isinstance(hook, dict) and hook.get("command") == command


def _has(pre: list, command: str) -> bool:
    return any(isinstance(e, dict) and isinstance(e.get("hooks"), list)
               and any(_is_ours(h, command) for h in e["hooks"]) for e in pre)


def _backup_once(path: Path, raw: bytes) -> Path | None:
    """Save the original settings.json bytes (as read, never re-opened) next to
    it, the first time we change it."""
    if any(p.name.startswith(path.name + BACKUP_PREFIX) for p in path.parent.iterdir()):
        return None
    dest = path.with_name(f"{path.name}{BACKUP_PREFIX}{time.strftime('%Y%m%d%H%M%S')}")
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(raw)
    return dest


def _unchanged(path: Path, orig: _Original | None) -> bool:
    """settings.json is still the file we read (or still absent)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return orig is None
    return orig is not None and (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) == orig.ident


def _write(path: Path, data: dict, mode: int, orig: _Original | None) -> None:
    """Atomic replace, keeping the file's mode. Refused if settings.json changed
    since we read it (another editor, or a swap for a symlink)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), mode)
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        if not _unchanged(path, orig):
            raise SettingsError(f"{path} changed while we were editing it; try again")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add(home: Path) -> str:
    """Add our PreToolUse entry. Returns a one-line status; raises SettingsError."""
    path, command = settings_path(home), command_for(home)
    if not path.parent.is_dir() or path.parent.is_symlink():
        raise SettingsError(f"{path.parent} not found (is Claude Code installed?)")
    current = _read(path)
    data, mode = (current.data, current.mode) if current else ({}, 0o600)
    pre = _pre_tool_list(data, path, create=True)
    if _has(pre, command):
        return f"already present in {path}"
    pre.append({"matcher": MATCHER, "hooks": [{"type": "command", "command": command, "timeout": TIMEOUT_S}]})
    backup = _backup_once(path, current.raw) if current else None
    _write(path, data, mode, current)
    return f"added the ai-quota PreToolUse hook to {path}" + (f" (backup: {backup.name})" if backup else "")


def remove(home: Path) -> str:
    """Remove only our entry (exact command). Returns a one-line status; raises SettingsError."""
    path, command = settings_path(home), command_for(home)
    current = _read(path)
    if current is None:
        return f"no {path}; nothing to remove"
    data, mode = current.data, current.mode
    pre = _pre_tool_list(data, path, create=False)
    if pre is None or not _has(pre, command):
        return f"no ai-quota hook in {path}"
    kept = []
    for entry in pre:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list) and any(
                _is_ours(h, command) for h in entry["hooks"]):
            entry["hooks"] = [h for h in entry["hooks"] if not _is_ours(h, command)]
            if not entry["hooks"]:
                continue  # the entry held only our hook
        kept.append(entry)
    data["hooks"]["PreToolUse"] = kept
    if not kept:
        del data["hooks"]["PreToolUse"]
        if not data["hooks"]:
            del data["hooks"]
    backup = _backup_once(path, current.raw)
    _write(path, data, mode, current)
    return f"removed the ai-quota PreToolUse hook from {path}" + (f" (backup: {backup.name})" if backup else "")
