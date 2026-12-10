"""Imported by every test module (tests/test_release.py checks that): no unit
test may run the real /usr/bin/security (Keychain), /usr/bin/osascript or
/usr/bin/pbcopy, or open a network connection, unless it mocks that call
explicitly (mock.patch of subprocess.run / http._opener.open replaces the
guard for the duration of the patch). paths.migrate_legacy only ever moves
folders under the temp dir: a test that calls cli.main without temp XDG dirs
must not rename the user's real ai-credits data. If the real home itself is
under the temp dir, no migration runs at all.

The guard is in-process only: it does not cover install.sh / uninstall.sh or
a CLI started as a subprocess; those tests must set a temp HOME and XDG dirs."""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_quota import http as aic_http, paths as aic_paths  # noqa: E402

REAL_HOME = Path.home().resolve()
TEMP = Path(tempfile.gettempdir()).resolve()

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


if not getattr(aic_paths.migrate_legacy, "_aic_guard", False):
    _real_migrate = aic_paths.migrate_legacy

    def _guarded_migrate():
        # Resolved at call time: a patched REAL_HOME may go through a symlink
        # (macOS /var -> /private/var) while TEMP is already resolved.
        if Path(REAL_HOME).resolve().is_relative_to(TEMP):
            return []  # refused: temp paths could be the real home
        for old, new in aic_paths.legacy_pairs():
            for p in (old, new):
                if not Path(p).resolve().is_relative_to(TEMP):
                    return []  # skipped: only temp folders may be moved
        return _real_migrate()

    _guarded_migrate._aic_guard = True
    aic_paths.migrate_legacy = _guarded_migrate
