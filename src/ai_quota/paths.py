from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

APP = "ai-quota"
# The name before v0.6.1. Only used to move old data folders once (migrate_legacy).
LEGACY_APP = "ai-credits"
_XDG_DIRS = (("XDG_CONFIG_HOME", ".config"), ("XDG_CACHE_HOME", ".cache"), ("XDG_STATE_HOME", ".local/state"))


def _base(var: str, default: str) -> Path:
    # XDG spec: relative paths in these variables are invalid and must be ignored.
    value = os.environ.get(var)
    return Path(value) if value and os.path.isabs(value) else Path.home() / default


def _xdg(var: str, default: str) -> Path:
    return _base(var, default) / APP


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache")


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def legacy_bin() -> Path:
    """The CLI link of the pre-rename install; install.sh removes it."""
    return Path.home() / ".local/bin" / LEGACY_APP


def old_install_present() -> bool:
    """The pre-rename install is still there (its extension may still write the old folders).

    Follows the link: a dangling one (e.g. into a renamed checkout) runs nothing, so it doesn't count.
    """
    return os.path.exists(legacy_bin())


def legacy_pairs() -> list[tuple[Path, Path]]:
    """(old, new) for the config, cache and state folders."""
    return [(_base(var, default) / LEGACY_APP, _base(var, default) / APP) for var, default in _XDG_DIRS]


def _movable(old: Path) -> bool:
    """A real directory (not a symlink) owned by us, not writable by group or others."""
    try:
        st = os.lstat(old)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022


def _is_real_dir(p: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(p).st_mode)
    except OSError:
        return False


def _move_notified(old: Path, new: Path) -> None:
    """The new cache folder already exists (the new CLI ran before install.sh):
    move only the extension's notified.json, so alerts don't fire again.
    A regular file only (never a symlink), and never over an existing one."""
    src, dst = old / "notified.json", new / "notified.json"
    try:
        if not _is_real_dir(new) or os.path.lexists(dst) or not stat.S_ISREG(os.lstat(src).st_mode):
            return
        os.rename(src, dst)  # same filesystem; dst was checked absent just above
    except OSError:
        pass


def migrate_legacy() -> list[tuple[Path, Path]]:
    """Move the pre-rename data folders to the new name, once.

    Does nothing while the old install is still present (`old_install_present`):
    its extension could recreate the old folders and split the history.
    install.sh removes it first. Each old folder is renamed only when the new
    one does not exist (not even as a symlink) and the old one is a real
    directory owned by us. Never merges, never overwrites a non-empty folder
    (an empty one created between the check and the rename may be replaced),
    never follows symlinks; anything else is left for `doctor` to report.
    One exception: when the new cache folder already exists, the old one's
    notified.json moves into it if it has none (`_move_notified`).
    Returns the (old, new) pairs that were moved.
    """
    moved = []
    if old_install_present():
        return moved
    for old, new in legacy_pairs():
        if not _movable(old):
            continue
        if os.path.lexists(new):
            if new == cache_dir():
                _move_notified(old, new)
            continue
        try:
            os.rename(old, new)  # same parent folder, so same filesystem: atomic
        except OSError:
            continue
        moved.append((old, new))
    return moved


def legacy_leftovers() -> list[tuple[Path, Path]]:
    """(old, new) pairs whose old folder is still there after migrate_legacy."""
    return [(old, new) for old, new in legacy_pairs() if os.path.lexists(old)]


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
