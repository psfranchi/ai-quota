from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

APP = "ai-credits"


def _xdg(var: str, default: str) -> Path:
    # XDG spec: relative paths in these variables are invalid and must be ignored.
    value = os.environ.get(var)
    base = Path(value) if value and os.path.isabs(value) else Path.home() / default
    return base / APP


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache")


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def ensure_private_dir(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise OSError(f"refusing to use {d}: not a real directory (symlink?)")
    if st.st_uid != os.getuid():
        raise OSError(f"refusing to use {d}: owned by another user")
    os.chmod(d, 0o700)
    return d


def write_private(path: Path, text: str) -> None:
    """Atomically write a file readable only by the current user."""
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
