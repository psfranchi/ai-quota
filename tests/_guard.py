"""Imported by every test module (tests/test_release.py checks that): no unit
test may run the real /usr/bin/security (Keychain), /usr/bin/osascript or
/usr/bin/pbcopy, or open a network connection, unless it mocks that call
explicitly (mock.patch of subprocess.run / http._opener.open replaces the
guard for the duration of the patch)."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_credits import http as aic_http  # noqa: E402

FORBIDDEN = frozenset({"/usr/bin/security", "/usr/bin/osascript", "/usr/bin/pbcopy"})


class GuardError(AssertionError):
    """A test tried to reach the Keychain, the notification system, the clipboard or the network."""


def _first(args) -> str:
    if isinstance(args, (list, tuple)):
        return str(args[0]) if args else ""
    return str(args)


if not getattr(subprocess.run, "_aic_guard", False):
    _real_run = subprocess.run

    def _guarded_run(args, *a, **kw):
        if _first(args) in FORBIDDEN:
            raise GuardError(f"unit test ran the real {_first(args)}; mock subprocess.run")
        return _real_run(args, *a, **kw)

    _guarded_run._aic_guard = True
    subprocess.run = _guarded_run


def _no_network(*_a, **_kw):
    raise GuardError("unit test opened a network connection; mock http.get_json or http._opener.open")


aic_http._opener.open = _no_network
