"""Read-only credential access.

This module never writes, refreshes or copies credential files. If a token is
expired we report it and tell the user to run the official CLI, which
refreshes its own login. That way a bug here can never corrupt or leak a
refresh token.

On macOS Claude Code keeps its login in the Keychain. That item is read only
through `/usr/bin/security find-generic-password -s <service> -w` (argv, no
shell); its output stays in memory and is never logged, cached or printed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
from pathlib import Path


class CredentialError(Exception):
    pass


class CredentialMissing(CredentialError):
    """No login on this machine at all (the credentials file or Keychain item
    does not exist): the provider is "not set up" rather than failing."""


def read_json_file(path: Path) -> dict:
    try:
        # O_NOFOLLOW protects against a symlink swapped in by another user;
        # O_NONBLOCK keeps a FIFO planted at this path from hanging the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise CredentialMissing(f"not logged in ({path} not found)") from None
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


KEYCHAIN_PREFIX = "keychain:"
SECURITY_BIN = "/usr/bin/security"
SERVICE_RE = re.compile(r"[A-Za-z0-9 ._-]{1,128}")
# Long enough for a person to answer the macOS "allow access" prompt. core
# extends its fetch deadline by this much when a provider reads the Keychain.
KEYCHAIN_TIMEOUT_SECONDS = 60
KEYCHAIN_DENIED = "Keychain access denied or item missing"
KEYCHAIN_NOT_FOUND = "Keychain item not found"
# `security` exits with the low byte of the OSStatus it got. Apple documents
# errSecItemNotFound = -25300 ("The item cannot be found.", Security framework
# SecBase.h); -25300 & 0xFF == 44, the exit status of `find-generic-password`
# for a missing item. A denied prompt is errSecAuthFailed (-25293 -> 51) or
# errSecUserCanceled (-128 -> 128): those stay KEYCHAIN_DENIED.
ERR_SEC_ITEM_NOT_FOUND = -25300
EXIT_ITEM_NOT_FOUND = ERR_SEC_ITEM_NOT_FOUND & 0xFF  # 44


def keychain_service(source) -> str | None:
    """The Keychain service name of a `keychain:<service>` credentials setting, else None."""
    if isinstance(source, str) and source.startswith(KEYCHAIN_PREFIX):
        return source[len(KEYCHAIN_PREFIX):]
    return None


def valid_service(service) -> bool:
    return isinstance(service, str) and SERVICE_RE.fullmatch(service) is not None


def read_keychain(service: str) -> dict:
    """Read a JSON credentials item from the macOS login Keychain, read-only.

    Errors are generic on purpose: stdout/stderr of `security` are never put
    in a message, since either could hold (part of) the secret. Only the exit
    status is looked at: CredentialMissing when the item does not exist."""
    if not valid_service(service):
        raise CredentialError("invalid Keychain service name")
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": os.path.expanduser("~")}
    try:
        proc = subprocess.run([SECURITY_BIN, "find-generic-password", "-s", service, "-w"],
                              stdin=subprocess.DEVNULL, capture_output=True, env=env,
                              timeout=KEYCHAIN_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise CredentialError("Keychain access timed out") from None
    except OSError:
        raise CredentialError(f"cannot run {SECURITY_BIN}") from None
    if proc.returncode == EXIT_ITEM_NOT_FOUND:
        raise CredentialMissing(KEYCHAIN_NOT_FOUND)
    if proc.returncode != 0:
        raise CredentialError(KEYCHAIN_DENIED)
    try:
        data = json.loads(proc.stdout[:1_000_000])
    except ValueError:
        raise CredentialError("Keychain item is not valid JSON") from None
    if not isinstance(data, dict):
        raise CredentialError("Keychain item has an unexpected shape")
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
