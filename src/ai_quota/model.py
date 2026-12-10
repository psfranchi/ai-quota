from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def parse_iso(s: str | None) -> datetime | None:
    if not s or not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def round_minute(dt: datetime | None) -> datetime | None:
    """Round to the nearest minute. Reset times jitter by (sub)seconds between
    fetches; rounding gives every window instance one stable identity."""
    if dt is None:
        return None
    return (dt + timedelta(seconds=30)).replace(second=0, microsecond=0)


@dataclass
class Window:
    id: str                    # stable key, e.g. "session", "weekly"
    label: str                 # short display label, e.g. "5h", "7d"
    used_pct: float
    resets_at: str | None = None
    window_seconds: int | None = None
    pace: dict | None = None   # filled in by pace.annotate()
    remind: dict | None = None  # use-it-or-lose-it, filled in by pace.annotate()


@dataclass
class ProviderResult:
    id: str
    name: str
    status: str = "ok"         # ok | expired | error | disabled
    plan: str | None = None
    error: str | None = None
    hint: str | None = None
    usage_url: str | None = None
    windows: list[Window] = field(default_factory=list)
    extras: dict = field(default_factory=dict)
    fetched_at: str | None = None
    # No login on this machine (credentials file / Keychain item missing). The
    # status stays "error", so older readers (the GNOME extension) show it as
    # before; the key is only in the snapshot when true.
    not_set_up: bool = False

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d["not_set_up"]:
            del d["not_set_up"]
        return d

    @property
    def max_pct(self) -> float | None:
        return max((w.used_pct for w in self.windows), default=None)
