#!/usr/bin/env python3
"""Wait for the user on the Tutor Board: `python3 board_wait.py "<wait URL>"`.

The opencode and agy sessions run this in place of the curl loop from the board's
wait_url, as a background shell. Their permission rules let exactly this command run
without a prompt (session_policy.py), so the URL must point at the board's own wait
endpoint: https, the board's host, path /b/<id>/wait, a `t` handle. Anything else
ends with exit 2 before a request is made.

It prints the server's closing `data: {...}` line. A timed-out wait carries `renew`, the
next wait URL, and the helper waits again; a wake, or a closing line without `renew`,
ends it, so the session's harness reports the end. Exit 0 then, 1 on a network or
server error.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_policy  # noqa: E402

PATH = re.compile(r"/b/[A-Za-z0-9_-]{1,64}/wait")
# The proxy variables read here. opencode_shell_guard.sh freezes exactly these in an opencode
# session. Python's own lookup takes any letter case (`Https_Proxy`), which no list of
# frozen names covers, so a session could otherwise send this request to a host it names.
PROXY_NAMES = ("https_proxy", "HTTPS_PROXY")   # urllib's order; it never used all_proxy for https
READ_TIMEOUT_S = 120     # the server sends a keepalive every 20 s


def check_url(url: str) -> str:
    """The URL itself when it is the board's wait endpoint; raises ValueError otherwise."""
    board = urllib.parse.urlsplit(session_policy.board_mcp_url())
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or u.netloc != board.netloc or u.username or u.password:
        raise ValueError("not the board's address")
    if not PATH.fullmatch(u.path) or u.fragment:
        raise ValueError("not a wait URL of the board")
    query = urllib.parse.parse_qs(u.query, keep_blank_values=True)
    if set(query) - {"t", "timeout_s", "tab", "kinds"} or not query.get("t", [""])[0]:
        raise ValueError("unexpected query")
    return url


def proxies() -> dict:
    """The proxy for the wait request, from PROXY_NAMES only."""
    for name in PROXY_NAMES:
        if os.environ.get(name):
            return {"https": os.environ[name]}
    return {}


def wait_once(url: str) -> dict:
    """One wait: the payload of the first `data:` line."""
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies()))
    with opener.open(req, timeout=READ_TIMEOUT_S) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                print(line, flush=True)
                return json.loads(line[5:].strip())
    raise ConnectionError("the wait ended without a data line")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print('usage: python3 board_wait.py "<wait URL>"', file=sys.stderr)
        return 2
    url = argv[1]
    while True:
        try:
            check_url(url)
        except ValueError as exc:
            print(f"board_wait: {exc}", file=sys.stderr)
            return 2
        try:
            payload = wait_once(url)
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException) as exc:
            print(f"board_wait: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        if not isinstance(payload, dict):
            return 0
        renew = payload.get("renew")
        if payload.get("woken") or not isinstance(renew, str):
            return 0
        url = renew


if __name__ == "__main__":
    sys.exit(main(sys.argv))
