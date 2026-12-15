"""Read the Claude subscription usage the way Claude Code's `/usage` does.

The menu asks for one number: the highest percent across the session (5 h)
window and the all-models weekly window. Model-scoped weekly limits (e.g. a
Fable-only allowance) are left out, they do not stop a Sonnet session.

The access token in ``~/.claude/.credentials.json`` lives a few hours; on a
host where Claude has not run since then it is stale. It is refreshed here with
the same request Claude Code sends (endpoint and client id taken from its
2.1.316 binary) and written back in place, so Claude Code keeps working with
the rotated refresh token. The refresh runs under a lock on a sidecar file, the
file is read again right before the write, only the three token fields change,
and nothing is written when another process rotated the refresh token meanwhile.

Every failure (no credentials, offline, an API change) returns None: the caller
decides what an unknown usage means.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows: no lock, the re-read check still applies
    fcntl = None  # type: ignore[assignment]

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
_BETA = "oauth-2025-04-20"
_TIMEOUT = 8
# Refresh a little before the stored expiry, so the usage call cannot race it.
_EXPIRY_MARGIN_MS = 60_000
_COUNTED_KINDS = ("session", "weekly_all")


def _credentials_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return Path(base) / ".credentials.json"


def _post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.load(resp)


def _get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                               "anthropic-beta": _BETA})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.load(resp)


def _write_credentials(path: Path, data: dict) -> None:
    """Atomic replace: a mode-0600 temp file in the same directory, then os.replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".credentials.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            if hasattr(os, "fchmod"):        # not on Windows; mkstemp already makes it 0600
                os.fchmod(fh.fileno(), 0o600)
            json.dump(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _lock_path(path: Path) -> Path:
    # A sidecar, not the credentials file itself: os.replace swaps the inode, and a
    # lock on the old inode would not exclude the next process.
    return path.parent / ".credentials.json.study-lock"


@contextlib.contextmanager
def _locked(path: Path):
    """Exclusive lock for one refresh and write-back. It excludes other study
    launchers; Claude Code does not take it, which the re-read check covers."""
    if fcntl is None:  # pragma: no cover - Windows
        yield
        return
    fd = os.open(_lock_path(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                      # closing releases the lock


def _read_oauth(path: Path) -> "tuple[dict, dict] | None":
    try:
        data = json.loads(path.read_text())
        oauth = data["claudeAiOauth"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (data, oauth) if isinstance(data, dict) and isinstance(oauth, dict) else None


def _save_refreshed(path: Path, sent_refresh: str, fields: dict) -> "bool | None":
    """Write the new token fields into the file as it is now. False, and nothing
    written, when the file changed its refresh token since `sent_refresh` was read:
    then another process refreshed, and its token is the one to keep. None, and
    nothing written, when the file cannot be read: the new token is lost."""
    current = _read_oauth(path)
    if current is None:
        return None
    data, oauth = current
    if oauth.get("refreshToken") != sent_refresh:
        return False
    oauth.update(fields)
    _write_credentials(path, data)
    return True


def _writable(path: Path) -> bool:
    """True when a rotated credentials file could be replaced in place."""
    return os.access(path, os.W_OK) and os.access(path.parent, os.W_OK | os.X_OK)


def _valid(oauth: dict, now_ms: int) -> bool:
    return int(oauth.get("expiresAt") or 0) - _EXPIRY_MARGIN_MS > now_ms


def access_token(now_ms: "int | None" = None) -> "str | None":
    """A valid access token, refreshed and saved first when the stored one expired."""
    path = _credentials_path()
    current = _read_oauth(path)
    if current is None:
        return None
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if _valid(current[1], now_ms):
        return current[1].get("accessToken")
    if not current[1].get("refreshToken"):
        return None
    if not _writable(path):
        # The refresh rotates the token. Without a way to save the new one, the stored
        # one would go stale, so do not refresh: usage stays unknown.
        return None
    try:
        with _locked(path):
            return _refresh_locked(path, now_ms)
    except OSError:
        return None


def _refresh_locked(path: Path, now_ms: int) -> "str | None":
    current = _read_oauth(path)               # another launcher may have refreshed already
    if current is None:
        return None
    oauth = current[1]
    if _valid(oauth, now_ms):
        return oauth.get("accessToken")
    refresh = oauth.get("refreshToken")
    if not refresh:
        return None
    payload = {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": CLIENT_ID}
    if oauth.get("scopes"):
        payload["scope"] = " ".join(oauth["scopes"])
    try:
        fresh = _post_json(TOKEN_URL, payload)
    except (OSError, ValueError):
        return None
    token = fresh.get("access_token")
    if not token:
        return None
    fields = {"accessToken": token}
    if fresh.get("refresh_token"):
        fields["refreshToken"] = fresh["refresh_token"]
    if fresh.get("expires_in"):
        fields["expiresAt"] = now_ms + int(fresh["expires_in"]) * 1000
    try:
        saved = _save_refreshed(path, refresh, fields)
    except OSError as err:
        _warn_not_saved(path, str(err))
    else:
        if saved is None:
            _warn_not_saved(path, "the file cannot be read")
    return token


def _warn_not_saved(path: Path, why: str) -> None:
    print(f"warning: could not save the refreshed Claude login to {path} ({why}). "
          "The stored refresh token is probably out of date, so Claude Code may need "
          "a fresh login (`claude` then `/login`).", file=sys.stderr)


def peak_percent(usage: dict) -> "float | None":
    """Highest percent of the session and all-models weekly limits in a usage reply."""
    limits = usage.get("limits")
    if isinstance(limits, list):
        values = [float(lim["percent"]) for lim in limits
                  if isinstance(lim, dict) and lim.get("kind") in _COUNTED_KINDS
                  and lim.get("percent") is not None]
        if values:
            return max(values)
    values = [float(usage[key]["utilization"]) for key in ("five_hour", "seven_day")
              if isinstance(usage.get(key), dict) and usage[key].get("utilization") is not None]
    return max(values) if values else None


def weekly_percent(usage: dict) -> "float | None":
    """Percent of the all-models weekly limit in a usage reply."""
    for lim in usage.get("limits") or []:
        if isinstance(lim, dict) and lim.get("kind") == "weekly_all" and lim.get("percent") is not None:
            return float(lim["percent"])
    week = usage.get("seven_day")
    if isinstance(week, dict) and week.get("utilization") is not None:
        return float(week["utilization"])
    return None


def current_percent(read=peak_percent) -> "float | None":
    """The usage percent right now (`read` picks which), or None when it cannot be read."""
    token = access_token()
    if not token:
        return None
    try:
        return read(_get_json(USAGE_URL, token))
    except (OSError, ValueError):
        return None
