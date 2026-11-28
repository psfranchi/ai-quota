"""Read-only credential access.

This module never writes, refreshes or copies credential files. If a token is
expired we report it and tell the user to run the official CLI, which
refreshes its own login. That way a bug here can never corrupt or leak a
refresh token.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
from pathlib import Path


class CredentialError(Exception):
    pass


def read_json_file(path: Path) -> dict:
    try:
        # O_NOFOLLOW protects against a symlink swapped in by another user;
        # O_NONBLOCK keeps a FIFO planted at this path from hanging the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise CredentialError(f"not logged in ({path} not found)") from None
    except OSError as e:
        raise CredentialError(f"cannot open {path}: {e.strerror}") from None
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        raise CredentialError(f"{path} is not a regular file")
    with os.fdopen(fd, "rb") as f:
        raw = f.read(1_000_000)
    try:
        data = json.loads(raw)
    except ValueError:
        raise CredentialError(f"{path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise CredentialError(f"{path} has an unexpected shape")
    return data


TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]+")


def valid_token(value) -> bool:
    """True if value looks like a bearer token / account id that is safe to put
    in an HTTP header (no whitespace, CR/LF or other control characters)."""
    return isinstance(value, str) and TOKEN_RE.fullmatch(value) is not None


def permission_problems(path: Path) -> list[str]:
    """Return human-readable warnings about unsafe file permissions."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return []
    problems = []
    if stat.S_ISLNK(st.st_mode):
        problems.append("is a symlink")
    if st.st_uid != os.getuid():
        problems.append("is owned by another user")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        problems.append(f"is accessible by group/others (mode {stat.S_IMODE(st.st_mode):o}; run chmod 600)")
    return problems


def jwt_exp(token: str) -> int | None:
    """Return the `exp` claim of a JWT without verifying it (expiry hint only)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return int(exp) if exp is not None else None
    except (IndexError, ValueError, TypeError):
        return None
