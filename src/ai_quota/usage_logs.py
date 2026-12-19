"""Local "what used my quota" breakdown from the Claude Code / Codex session logs.

No network, no credentials. The logs also hold message text and account ids;
this module keeps only, per turn: the minute, basename(cwd), the model family
and an estimated cost unit. The incremental index never holds full paths,
session / request / account ids or message text (files are keyed by a
truncated hash of their path, Claude rows de-duplicated by a truncated hash).
Codex logs also carry the quota meter itself (rate_limits): those readings are
kept as numbers only (minute, window length, used %, reset epoch).

Units are an estimate of how subscription quota is charged, so the output is a
*share*, never an exact percentage.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import time
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from . import history, paths
from .model import parse_iso

INDEX_VERSION = 3  # 2: Codex events carry a dedup key; 3: Codex meter readings. Older: re-parsed
WINDOW_DAYS = 7          # skip files not modified within the longest window
KEEP_DAYS = 8            # prune events older than this
PARSE_BUDGET_SECONDS = 5.0
READ_CAP = 32 * 1024 * 1024   # per file per run; the rest is read next time
HEAD_BYTES = 4096              # hashed to detect a file recreated at the same path
CHECK_EVERY = 500             # lines between deadline checks
SCAN_CAP = 64 * 1024 * 1024   # scan(): per file; a larger file is read up to this and marked partial
MAX_LINE = 4 * 1024 * 1024    # scan(): a longer line is skipped unparsed (no usage line is near this)
MAX_TOKENS = 1e15             # a token count at or above this is treated as corrupt (0)
SCAN_BUDGET_SECONDS = 30.0
SOURCES = ("claude", "codex")
DEFAULT_LOGS = {"claude": "~/.claude/projects", "codex": "~/.codex/sessions"}

# Claude: input + 1.25 x cache write + 0.1 x cache read + 5 x output, times a model factor.
CLAUDE_FACTOR = {"opus": 5, "sonnet": 3, "haiku": 1, "other": 3}
_SAFE = re.compile(r"[^A-Za-z0-9._ +-]")  # no "@": a folder may be named after an email


def _index_file() -> Path:
    return paths.cache_dir() / "logindex.json"


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _head(fd: int, size: int) -> str:
    """Truncated hash of a file's first min(HEAD_BYTES, size) bytes: tells a
    file recreated at the same path (and inode) from the one indexed."""
    return hashlib.sha256(os.pread(fd, min(HEAD_BYTES, size), 0)).hexdigest()[:16]


def _project(cwd) -> str:
    if not isinstance(cwd, str) or not cwd:
        return "?"
    name = os.path.basename(cwd.rstrip("/")) or "/"
    return _SAFE.sub("", name)[:48] or "?"


def claude_family(model) -> str:
    m = model.lower() if isinstance(model, str) else ""
    for fam in ("opus", "sonnet", "haiku"):
        if fam in m:
            return fam
    return "other"


def codex_family(model) -> str:
    """The model name itself (e.g. "gpt-5-codex"), restricted to a safe charset."""
    if not isinstance(model, str):
        return "other"
    return re.sub(r"[^a-z0-9.-]", "", model.lower())[:32] or "other"


def _num(d: dict, key: str) -> float:
    """A token count as a float; 0.0 for anything else (bool, non-number, a
    huge int float() can't hold, inf / nan, <= 0 or >= MAX_TOKENS)."""
    v = d.get(key)
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return 0.0
    try:
        f = float(v)
    except OverflowError:
        return 0.0
    return f if math.isfinite(f) and 0 < f < MAX_TOKENS else 0.0


def _minute(ts) -> int | None:
    t = parse_iso(ts)
    return int(t.timestamp() // 60) if t else None


MAX_WINDOW_MINUTES = 20160   # two weeks
MAX_EPOCH = 2 ** 33
METER_KEEP_MINUTES = 10      # an unchanged reading is stored again after this long


def _valid_meter(mins, used, reset) -> bool:
    return (_int(mins) and 0 < mins <= MAX_WINDOW_MINUTES and _int(reset) and 0 < reset < MAX_EPOCH
            and isinstance(used, (int, float)) and not isinstance(used, bool) and math.isfinite(used)
            and 0 <= used <= 1000)


def _meter(rate_limits, t: int, entry: dict) -> None:
    """Codex rate_limits readings: [minute, "rl", window minutes, used %, reset epoch].
    Numbers only. Stored when the used % or the reset changed since the file's
    last reading of that window, or METER_KEEP_MINUTES after it (so a rise
    stays bracketed by close readings without storing every turn)."""
    if not isinstance(rate_limits, dict):
        return
    for key in ("primary", "secondary"):
        w = rate_limits.get(key)
        if not isinstance(w, dict):
            continue
        mins, used, reset = w.get("window_minutes"), w.get("used_percent"), w.get("resets_at")
        if not _valid_meter(mins, used, reset):
            continue
        m = [t, "rl", mins, round(float(used), 1), reset]
        last = next((x for x in reversed(entry["meter"]) if x[2] == mins), None)
        if last is None or last[3] != m[3] or last[4] != reset or t - last[0] >= METER_KEEP_MINUTES:
            entry["meter"].append(m)


# ---------- per-line parsers (pure) ----------
#
# Each parser extracts raw token counts first, tok = (input, cache_write,
# cache_read, output), then weights them into units. The index (update /
# breakdown) stores units; scan() hands out the raw counts.

def _units_claude(tok: tuple, fam: str) -> float:
    """input + 1.25 x cache write + 0.1 x cache read + 5 x output, times a model factor."""
    inp, cache_write, cache_read, out = tok
    return round((inp + 1.25 * cache_write + 0.1 * cache_read + 5 * out) * CLAUDE_FACTOR[fam], 1)


def _units_codex(tok: tuple) -> float:
    """Non-cached input (cache writes included, at full weight) + 0.1 x cached
    input + 4 x output."""
    uncached, cache_write, cached, out = tok
    return round(uncached + cache_write + 0.1 * cached + 4 * out, 1)


def _claude_parse(raw: bytes):
    """One Claude log line -> (minute, project, family, tok, dedup key, sidechain), or None."""
    if b'"usage"' not in raw:
        return None
    try:
        r = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(r, dict) or r.get("type") != "assistant":
        return None
    msg = r.get("message")
    usage = msg.get("usage") if isinstance(msg, dict) else None
    t = _minute(r.get("timestamp"))
    if not isinstance(usage, dict) or t is None:
        return None
    tok = (_num(usage, "input_tokens"), _num(usage, "cache_creation_input_tokens"),
           _num(usage, "cache_read_input_tokens"), _num(usage, "output_tokens"))
    # Streaming writes the same message several times: only a truncated hash
    # of the ids is kept, to count it once (largest usage seen). A line with
    # neither id gets no key ("") and is never merged with another line.
    mid, rid = msg.get("id"), r.get("requestId")
    key = "" if mid is None and rid is None else _short_hash(f"{mid}\x00{rid}")
    return t, _project(r.get("cwd")), claude_family(msg.get("model")), tok, key, r.get("isSidechain") is True


def _claude_line(raw: bytes, entry: dict) -> None:
    rec = _claude_parse(raw)
    if rec is None:
        return
    t, proj, fam, tok, key, _side = rec
    units = _units_claude(tok, fam)
    if units <= 0:
        return
    seen = entry["_seen"]  # hash -> event index, rebuilt per read by _read_file
    if key and key in seen:
        ev = entry["events"][seen[key]]
        ev[3] = max(ev[3], units)
        return
    if key:
        seen[key] = len(entry["events"])
    entry["events"].append([t, proj, fam, units, key])


def _codex_parse(raw: bytes, st: dict, scratch: dict, meter_entry: dict | None = None):
    """One Codex log line -> (minute, project, family, tok, dedup key), or None.
    st is the file's persisted parser state (index format: project, family,
    4-item running total). scratch is per-read and never persisted: it holds
    the cache-write running total and, for scan(), whether the file's first
    session_meta marks a subagent / forked rollout. meter_entry, when given,
    receives the rate_limits readings (index only)."""
    if b'"token_count"' not in raw and b'"turn_context"' not in raw and b'"session_meta"' not in raw:
        return None
    try:
        r = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(r, dict) or not isinstance(r.get("payload"), dict):
        return None
    p = r["payload"]
    kind = r.get("type")
    if kind in ("session_meta", "turn_context"):
        if isinstance(p.get("cwd"), str):
            st["project"] = _project(p["cwd"])
        if kind == "turn_context" and isinstance(p.get("model"), str):
            st["family"] = codex_family(p["model"])
        if kind == "session_meta" and "subagent" not in scratch:
            # Later session_meta lines are the parent's, copied into a fork.
            src = p.get("source")
            scratch["subagent"] = isinstance(src, dict) and "subagent" in src
        return None
    if kind != "event_msg" or p.get("type") != "token_count":
        return None
    t = _minute(r.get("timestamp"))
    if t is not None and meter_entry is not None:
        _meter(p.get("rate_limits"), t, meter_entry)
    info = p.get("info")
    tot = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(tot, dict) or t is None:
        return None
    cur = [_num(tot, "input_tokens"), _num(tot, "cached_input_tokens"),
           _num(tot, "output_tokens"), _num(tot, "total_tokens")]
    cur_cw = _num(tot, "cache_write_input_tokens")
    last = info.get("last_token_usage")
    last = last if isinstance(last, dict) else {}
    prev = st.get("tot")
    if not (isinstance(prev, list) and len(prev) == 4 and all(isinstance(v, (int, float)) for v in prev)):
        # First event of this file: a resumed / forked rollout may start with
        # the earlier session's running total, so count only this turn's
        # last_token_usage and baseline at the rest.
        prev = [max(0.0, c - _num(last, k)) for c, k in
                zip(cur, ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens"))]
        if not last:
            prev = [0.0, 0.0, 0.0, 0.0]
    prev_cw = scratch.get("cw")
    if not isinstance(prev_cw, float):  # same baseline rule as the others
        prev_cw = max(0.0, cur_cw - _num(last, "cache_write_input_tokens")) if last else 0.0
    st["tot"] = cur
    scratch["cw"] = cur_cw
    # Count only increases of the running total, so a repeated event is never
    # counted twice. A drop means the counter restarted: re-baseline.
    if cur[3] <= prev[3]:
        return None
    d_in, d_cached, d_out = (max(0.0, c - q) for c, q in zip(cur[:3], prev[:3]))
    d_cached = min(d_cached, d_in)
    # Codex input_tokens include the cached and the cache-written tokens:
    # split them out so sum(tok) == input + output (the total_tokens delta).
    d_cw = min(max(0.0, cur_cw - prev_cw), d_in - d_cached)
    tok = (d_in - d_cached - d_cw, d_cw, d_cached, d_out)
    # A fork / resume may copy earlier token_count events verbatim into a
    # new file: key the event by its timestamp and running total so it is
    # counted once across files (like Claude rows).
    key = _short_hash(f"{r.get('timestamp')}\x00{cur}")
    return t, st.get("project", "?"), st.get("family", "other"), tok, key


def _codex_line(raw: bytes, entry: dict) -> None:
    # The index keeps no cache-write total (format unchanged; units ignore it),
    # so each line gets a throwaway scratch.
    rec = _codex_parse(raw, entry["state"], {}, entry)
    if rec is None:
        return
    t, proj, fam, tok, key = rec
    units = _units_codex(tok)
    if units > 0:
        entry["events"].append([t, proj, fam, units, key])


PARSERS = {"claude": _claude_line, "codex": _codex_line}


# ---------- incremental file reading ----------

def _new_entry(ino: int) -> dict:
    return {"inode": ino, "size": 0, "offset": 0, "events": [], "meter": [], "state": {}}


def _read_file(path: str, old: dict | None, parse, deadline: float) -> dict | None:
    """Parse new complete lines of one log, up to READ_CAP bytes per run.
    Returns the updated entry (possibly partial: the offset only advances past
    lines actually parsed), or None to keep the old one (unreadable, symlink,
    not a regular file)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        same = bool(old) and old.get("inode") == st.st_ino and old["offset"] <= st.st_size \
            and old["size"] <= st.st_size
        # Entries from v0.3 have no "head": trusted once, then they get one.
        if same and "head" in old:
            same = old["head"] == _head(fd, old["size"])
        if same:
            if old["offset"] == st.st_size and "head" in old:
                return old
            entry = {**old, "events": [list(e) for e in old["events"]],
                     "meter": [list(m) for m in old.get("meter", [])], "state": dict(old["state"])}
        else:  # new, replaced (inode), truncated (size) or recreated (head): parse from the start
            entry = _new_entry(st.st_ino)
        os.lseek(fd, entry["offset"], os.SEEK_SET)
        buf = bytearray()
        while len(buf) < READ_CAP and time.monotonic() <= deadline:
            chunk = os.read(fd, min(1 << 20, READ_CAP - len(buf)))
            if not chunk:
                break
            buf += chunk
        entry["head"] = _head(fd, st.st_size)
    except OSError:
        return None
    finally:
        os.close(fd)
    entry["size"] = st.st_size
    pos = 0
    if entry["state"].get("skip"):
        # Still inside a line longer than READ_CAP: drop it up to its newline.
        nl = buf.find(b"\n")
        if nl < 0:
            entry["offset"] += len(buf)
            return entry
        pos = nl + 1
        entry["state"].pop("skip")
    entry["_seen"] = {e[4]: i for i, e in enumerate(entry["events"]) if e[4]}
    n = 0
    while (nl := buf.find(b"\n", pos)) >= 0:
        if n % CHECK_EVERY == 0 and time.monotonic() > deadline:
            break  # partial progress: resume from this line next run
        n += 1
        if nl > pos:
            parse(bytes(buf[pos:nl]), entry)
        pos = nl + 1
    del entry["_seen"]
    if pos == 0 and len(buf) >= READ_CAP and buf.find(b"\n") < 0:
        # A single line longer than the cap: skip it rather than stall on it forever.
        entry["state"]["skip"] = True
        pos = len(buf)
    entry["offset"] += pos
    return entry


def _log_files(root: Path, cutoff: float, deadline: float):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if time.monotonic() > deadline:
                return
            if not name.endswith(".jsonl"):
                continue
            p = os.path.join(dirpath, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mtime >= cutoff:
                yield p


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _valid_entry(v) -> bool:
    """A damaged index entry is dropped (and its file re-parsed), never trusted."""
    return (isinstance(v, dict) and all(_int(v.get(k)) for k in ("inode", "size", "offset"))
            and isinstance(v.get("state"), dict) and isinstance(v.get("events"), list)
            and isinstance(v.get("head", ""), str)
            and all(isinstance(e, list) and len(e) == 5 and _int(e[0]) and isinstance(e[1], str)
                    and isinstance(e[2], str) and isinstance(e[3], (int, float)) and isinstance(e[4], str)
                    for e in v["events"])
            and isinstance(v.get("meter", []), list)
            and all(isinstance(m, list) and len(m) == 5 and _int(m[0]) and m[1] == "rl"
                    and _valid_meter(m[2], m[3], m[4]) for m in v.get("meter", [])))


def index_age() -> float | None:
    """Seconds since the index was last saved, or None if there is none."""
    try:
        return time.time() - _index_file().stat().st_mtime
    except OSError:
        return None


def load_index() -> dict:
    try:
        data = json.loads(_index_file().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
        return {}
    out = {}
    for src in SOURCES:
        files = data.get(src)
        if isinstance(files, dict):
            out[src] = {k: v for k, v in files.items() if _valid_entry(v)}
    return out


def update(bcfg: dict, now: datetime | None = None, budget: float = PARSE_BUDGET_SECONDS) -> dict:
    """Bring the index up to date with the logs and save it. Returns
    {source: {file_key: entry}}, plus "partial": True when the budget ran out.
    The budget covers the whole scan: files not reached in time keep their
    previous entry and are picked up next run."""
    now_ts = (now.timestamp() if now else time.time())
    deadline = time.monotonic() + budget
    cutoff_file = now_ts - WINDOW_DAYS * 86400
    cutoff_min = int(now_ts // 60) - KEEP_DAYS * 1440
    old = load_index()
    new = {}
    partial = False
    for src in SOURCES:
        root = Path(bcfg.get(f"{src}_logs") or DEFAULT_LOGS[src]).expanduser()
        prev, cur = old.get(src, {}), {}
        if root.is_dir():
            for p in _log_files(root, cutoff_file, deadline):
                key = _short_hash(p)
                cur[key] = _read_file(p, prev.get(key), PARSERS[src], deadline) or prev.get(key)
        if time.monotonic() > deadline:  # scan cut short: keep what we didn't reach
            partial = True
            for key, entry in prev.items():
                cur.setdefault(key, entry)
        new[src] = {k: v for k, v in cur.items() if v}
        for entry in new[src].values():
            entry["events"] = [e for e in entry["events"] if e[0] >= cutoff_min]
            entry["meter"] = [m for m in entry.get("meter", []) if m[0] >= cutoff_min]
    paths.write_private(_index_file(), json.dumps({"version": INDEX_VERSION, **new}, separators=(",", ":")))
    if partial:
        new["partial"] = True  # in memory only: e.g. a weekly report waits for a complete index
    return new


# ---------- on-demand scan (raw tokens over a period; nothing persisted) ----------

class Record(NamedTuple):
    """One counted turn. Numbers, a project basename and a model family only:
    file_ix numbers the files of one scan() call (never a path or an id)."""
    ts_minute: int
    provider: str
    project: str
    family: str
    tok: tuple          # (input, cache_write, cache_read, output)
    file_ix: int
    is_subagent: bool
    is_first: bool      # the first counted turn of a main (non-subagent) session
    session: int | None = None  # per-scan session number (a file_ix); None = the record's own file


class ScanResult(NamedTuple):
    records: list
    files_scanned: int
    partial: bool       # budget ran out or a file was larger than SCAN_CAP
    # provider -> local date (YYYY-MM-DD) of its oldest log's mtime, or None.
    # An mtime is the file's last write, not its first data, so the logs may
    # start earlier than this: "truncated" then errs on the safe side.
    oldest: dict


def _units(provider: str, family: str, tok: tuple) -> float:
    return _units_claude(tok, family) if provider == "claude" else _units_codex(tok)


def _read_whole(path: str, deadline: float):
    """(bytearray up to SCAN_CAP, truncated) of a regular file opened without
    following a symlink, or None if it can't be read. The buffer is returned
    as is (no bytes() copy)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        buf = bytearray()
        while len(buf) < SCAN_CAP:
            if time.monotonic() > deadline:
                return buf, True
            chunk = os.read(fd, min(1 << 20, SCAN_CAP - len(buf)))
            if not chunk:
                break
            buf += chunk
        return buf, len(buf) >= SCAN_CAP and st.st_size > SCAN_CAP
    except OSError:
        return None
    finally:
        os.close(fd)


def _scan_file(buf: bytearray, provider: str, deadline: float):
    """(rows, subagent file?, cut short?) of one log's complete lines; rows are
    (minute, project, family, tok, key, sidechain line?) with units > 0. A
    line longer than MAX_LINE is skipped without parsing."""
    rows, st, scratch = [], {}, {}
    pos, n = 0, 0
    while (nl := buf.find(b"\n", pos)) >= 0:
        if n % CHECK_EVERY == 0 and time.monotonic() > deadline:
            return rows, scratch.get("subagent", False), True
        n += 1
        line = buf[pos:nl]
        pos = nl + 1
        if len(line) > MAX_LINE:
            continue
        if provider == "claude":
            rec = _claude_parse(line)
        else:
            rec = _codex_parse(line, st, scratch)
            rec = rec and (*rec, False)
        if rec and _units(provider, rec[2], rec[3]) > 0:
            rows.append(rec)
    return rows, scratch.get("subagent", False), False


def scan(bcfg: dict, since: datetime, until: datetime, deadline: float | None = None,
         providers=SOURCES) -> ScanResult:
    """Raw token records with since <= time < until, read from the logs now
    (one pass per file, no index, nothing written). Files last modified before
    `since` are skipped. A message logged more than once (Claude streaming,
    Codex fork / resume copies) is counted once, at its largest usage; main
    files that share such a message are one session (see _sessions)."""
    deadline = time.monotonic() + SCAN_BUDGET_SECONDS if deadline is None else deadline
    lo, hi = int(since.timestamp() // 60), int(until.timestamp() // 60)
    records: list[Record] = []
    files, partial, oldest = 0, False, {}
    parent: dict[int, int] = {}   # file_ix -> an earlier main file of the same session
    for provider in providers:
        root = Path(bcfg.get(f"{provider}_logs") or DEFAULT_LOGS[provider]).expanduser()
        oldest[provider] = None
        if not root.is_dir():
            continue
        best: dict[str, int] = {}   # dedup key -> index in records (in memory only)
        min_mtime = None
        for path in _log_files(root, 0, deadline):
            try:
                mtime = os.lstat(path).st_mtime
            except OSError:
                continue
            min_mtime = mtime if min_mtime is None else min(min_mtime, mtime)
            if mtime < since.timestamp():
                continue
            got = _read_whole(path, deadline)
            if got is None:
                continue
            buf, cut = got
            rows, sub_meta, cut2 = _scan_file(buf, provider, deadline)
            partial = partial or cut or cut2
            ix = files
            files += 1
            file_sub = sub_meta or (provider == "claude"
                                    and "subagents" in Path(os.path.relpath(path, root)).parts)
            first_done = file_sub
            for t, proj, fam, tok, key, side in rows:
                is_sub = file_sub or side
                is_first = not first_done and not is_sub
                first_done = first_done or is_first
                rec = Record(t, provider, proj, fam, tok, ix, is_sub, is_first)
                if not key:   # no ids: never merged, never links two files
                    records.append(rec)
                    continue
                if key not in best:
                    best[key] = len(records)
                    records.append(rec)
                    continue
                old = records[best[key]]
                if not old.is_subagent and not is_sub and old.file_ix != ix:
                    _link(parent, old.file_ix, ix)
                if old.is_subagent and not is_sub:
                    old = old._replace(ts_minute=t, project=proj, family=fam, file_ix=ix,
                                       is_subagent=False, is_first=is_first)
                if _units(provider, fam, tok) > _units(provider, old.family, old.tok):
                    old = old._replace(tok=tok)
                records[best[key]] = old
        if time.monotonic() > deadline:
            partial = True
        if min_mtime is not None:
            oldest[provider] = datetime.fromtimestamp(min_mtime).date().isoformat()
    records = _sessions(records, parent)
    return ScanResult([r for r in records if lo <= r.ts_minute < hi], files, partial, oldest)


def _root(parent: dict, ix: int) -> int:
    while parent.get(ix, ix) != ix:
        ix = parent[ix]
    return ix


def _link(parent: dict, a: int, b: int) -> None:
    """Join the sessions of main files a and b (the earlier-read file is the root)."""
    ra, rb = _root(parent, a), _root(parent, b)
    if ra != rb:
        parent[max(ra, rb)] = min(ra, rb)


def _sessions(records: list, parent: dict) -> list:
    """Number each record's session. A resumed session's new file replays the
    earlier turns (same dedup keys) and then goes on: main files that share a
    turn are one session (chains A -> B -> C too). Only the session's earliest
    first turn stays is_first, so a resume is never a new session."""
    out, first_of = [], {}
    for r in records:
        r = r._replace(session=_root(parent, r.file_ix))
        out.append(r)
        if r.is_first and not r.is_subagent:
            f = first_of.get(r.session)
            if f is None or r.ts_minute < out[f].ts_minute:
                first_of[r.session] = len(out) - 1
    keep = set(first_of.values())
    return [r._replace(is_first=False) if r.is_first and i not in keep else r for i, r in enumerate(out)]


# ---------- aggregation ----------

def breakdown(index: dict, provider: str, window_start: datetime, window_end: datetime,
              used_pct: float | None = None, top: int = 3, family: str | None = None) -> list[dict]:
    """Top `top` projects by estimated share in [start, end), plus "other"
    (project None). est_pct = share x the window's used %. `family` limits it
    to one model family (for per-model windows such as Claude "Opus 7d")."""
    lo, hi = int(window_start.timestamp() // 60), int(window_end.timestamp() // 60)
    # A resumed / forked session replays earlier turns into a new file: count
    # each keyed event (Claude message id hash; Codex timestamp + running total)
    # once across all files, at its largest usage.
    unique: dict[str, list] = {}
    plain = []
    for entry in index.get(provider, {}).values():
        for e in entry["events"]:
            if lo <= e[0] < hi and (family is None or e[2] == family):
                if not e[4]:
                    plain.append(e)
                elif e[4] not in unique or e[3] > unique[e[4]][3]:
                    unique[e[4]] = e
    by_proj: dict[str, dict[str, float]] = {}
    for _t, proj, fam, units, _k in plain + list(unique.values()):
        fams = by_proj.setdefault(proj, {})
        fams[fam] = fams.get(fam, 0.0) + units
    total = sum(sum(f.values()) for f in by_proj.values())
    if total <= 0:
        return []
    ranked = sorted(by_proj.items(), key=lambda kv: sum(kv[1].values()), reverse=True)

    def row(proj, units, family):
        share = 100 * units / total
        est = round(share * used_pct / 100, 1) if isinstance(used_pct, (int, float)) else None
        return {"project": proj, "family": family, "share_pct": round(share, 1), "est_pct": est}

    out = [row(p, sum(f.values()), max(f, key=f.get)) for p, f in ranked[:top]]
    rest = sum(sum(f.values()) for _p, f in ranked[top:])
    if rest > 0:
        out.append(row(None, rest, None))
    return out


def window_bounds(resets_at: str | None, window_seconds: int | None):
    reset = parse_iso(resets_at)
    if not reset or not window_seconds:
        return None
    return reset - timedelta(seconds=window_seconds), reset


# ---------- logged vs unlogged coverage ----------

METER_RESET_TOLERANCE = 90  # seconds between a meter's reset epoch and the window's resets_at
BRACKET_GAP_MINUTES = 30    # a rise this close to local activity is credited to it


def coverage(points: list[tuple[int, float]], local_minutes, used_now: float | None,
             start_min: int | None = None) -> dict | None:
    """Split a window's used % by where each rise happened. points: (minute,
    used %) readings of one window instance (history rows, Codex meter
    readings); local_minutes: minutes of local token activity (not meter
    readings). For each rise between consecutive readings t_i < t_j (the first
    from 0 at the window start, start_min):
      - no local activity in (t_i, t_j]: unlogged (web, cloud, other machines);
      - activity and t_j - t_i <= BRACKET_GAP_MINUTES: logged;
      - activity but a longer gap: unattributed (can't tell which part was local).
    A rise past the last reading up to used_now is unlogged without activity
    after it, else unattributed. logged and unattributed are scaled to used_now;
    unlogged is the rest, so the three sum to used_now."""
    merged: dict[int, float] = {}
    for t, u in points:
        merged[t] = max(u, merged.get(t, u))
    pts = sorted(merged.items())
    if not pts and used_now is None:
        return None
    local = sorted(set(local_minutes))

    def active(lo, hi) -> bool:  # any local activity in (lo, hi]
        i = bisect_right(local, lo)
        return i < len(local) and local[i] <= hi

    prev_t = start_min if start_min is not None else (pts[0][0] if pts else 0)
    prev_u = 0.0
    parts = {"logged": 0.0, "unlogged": 0.0, "unattributed": 0.0}
    for t, u in pts:
        rise = u - prev_u
        if rise > 0:
            if not active(prev_t, t):
                parts["unlogged"] += rise
            elif t - prev_t <= BRACKET_GAP_MINUTES:
                parts["logged"] += rise
            else:
                parts["unattributed"] += rise
        prev_t, prev_u = t, max(prev_u, u)
    if isinstance(used_now, (int, float)) and used_now > prev_u:
        after = bisect_right(local, prev_t) < len(local)
        parts["unattributed" if after else "unlogged"] += used_now - prev_u
    target = used_now if isinstance(used_now, (int, float)) and math.isfinite(used_now) else prev_u
    total = sum(parts.values())
    scale = target / total if total > 0 else 0.0
    logged = max(0.0, round(parts["logged"] * scale, 1))
    unattributed = max(0.0, round(parts["unattributed"] * scale, 1))
    unlogged = max(0.0, round(target - logged - unattributed, 1))
    return {"logged_pct": logged, "unlogged_pct": unlogged, "unattributed_pct": unattributed,
            "approx": unattributed > 0}


def meter_points(index: dict, provider: str, resets_at: str | None, window_seconds: int | None,
                 lo: int, hi: int) -> list[tuple[int, float]]:
    """(minute, used %) Codex meter readings of the window instance ending at resets_at."""
    reset = parse_iso(resets_at)
    if not reset or not window_seconds:
        return []
    out = []
    for entry in index.get(provider, {}).values():
        for m in entry.get("meter", []):
            if (m[2] * 60 == window_seconds and abs(m[4] - reset.timestamp()) <= METER_RESET_TOLERANCE
                    and lo <= m[0] <= hi):
                out.append((m[0], float(m[3])))
    return out


def window_coverage(rows: list[dict], index: dict, provider: str, window_id: str, resets_at: str | None,
                    window_seconds: int | None, used_now: float | None, family: str | None = None) -> dict | None:
    """coverage() for one window instance, from history rows, (Codex, whole
    window only) meter readings and the local token events in the index."""
    bounds = window_bounds(resets_at, window_seconds)
    if not bounds:
        return None
    start, end = bounds
    lo, hi = int(start.timestamp() // 60), int(end.timestamp() // 60)
    pts = [(int(t.timestamp() // 60), u) for t, u in history.instance_points(rows, provider, window_id, resets_at)
           if lo <= int(t.timestamp() // 60) <= hi]
    meter = meter_points(index, provider, resets_at, window_seconds, lo, hi) if family is None else []
    local = [e[0] for entry in index.get(provider, {}).values() for e in entry["events"]
             if lo <= e[0] < hi and (family is None or e[2] == family)]
    return coverage(pts + meter, local, used_now, start_min=lo)
