"""When the keys the workflows live on expire (2026-12-22). A GitHub key made with a limited life
dies silently: the state repository can no longer be read or saved, and every run fails. GitHub
says when in an answer's header, Vercel in its token endpoint. Only days are returned."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

GITHUB = "https://api.github.com/rate_limit"
VERCEL = "https://api.vercel.com/v5/user/tokens/current"
HEADER = "github-authentication-token-expiration"
KEYS = {"STATE_REPO_TOKEN": GITHUB, "GH_DISPATCH_TOKEN": GITHUB, "VERCEL_TOKEN": VERCEL}


def _get(url: str, token: str) -> tuple[int, dict[str, str], Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "ta-screener"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, {k.lower(): v for k, v in answer.headers.items()}, json.loads(answer.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, {}, None


def days_left(env: dict[str, str], now: datetime | None = None,
              get: Callable[[str, str], tuple[int, dict[str, str], Any]] = _get) -> dict[str, int | str]:
    """{key's name: whole days left, "no end", "refused" or "unknown"} for the keys that are set."""
    now = now or datetime.now(timezone.utc)
    out: dict[str, int | str] = {}
    for name, url in KEYS.items():
        token = (env.get(name) or "").strip()
        if not token:
            continue
        try:
            status, headers, body = get(url, token)
        except (OSError, ValueError):
            out[name] = "unknown"
            continue
        if status in (401, 403):
            out[name] = "refused"
        elif url == GITHUB:
            text = headers.get(HEADER)
            out[name] = "no end" if not text else (_day(text) - now).days
        else:
            ends = ((body or {}).get("token") or {}).get("expiresAt")
            out[name] = "no end" if not ends else (datetime.fromtimestamp(ends / 1000, timezone.utc) - now).days
    return out


def _day(text: str) -> datetime:
    """GitHub writes "2026-12-31 10:00:00 UTC" or "... +0200"."""
    text = text.strip().replace(" UTC", " +0000")
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S %z")
