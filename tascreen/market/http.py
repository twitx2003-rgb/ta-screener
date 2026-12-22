"""JSON over HTTP for the price sources: paced, one patient retry on a 429, typed errors.

Keys travel in headers only, so an address in an error or a log line never holds one.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..errors import ProviderError
from ..tv.data import RateLimited, ToolFailed

TIMEOUT_S = 30
TRIES = 3                       # a dropped connection or a 5xx
PAUSES_S = (2.0, 8.0)


def _open(url: str, headers: dict[str, str]) -> bytes:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
        return answer.read()


class Http:
    """`opener(url, headers) -> bytes` replaces the network in tests. `spacing_s`: the least
    time between two requests, over all threads."""

    def __init__(self, name: str, *, headers: dict[str, str] | None = None, spacing_s: float = 0.0,
                 opener: Callable[[str, dict[str, str]], bytes] = _open,
                 sleep: Callable[[float], None] = time.sleep):
        self.name = name
        self.headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0", **(headers or {})}
        self.spacing_s = spacing_s
        self.requests = 0
        self._opener, self._sleep = opener, sleep
        self._lock, self._next = threading.Lock(), 0.0

    def _pace(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.spacing_s
            self.requests += 1
        if wait:
            self._sleep(wait)

    def json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        where = f"{self.name} {urllib.parse.urlsplit(url).path}"
        for attempt in range(TRIES):
            self._pace()
            try:
                raw = self._opener(full, self.headers)
            except urllib.error.HTTPError as exc:
                detail = _detail(exc)
                if exc.code == 429:
                    error = RateLimited(f"{where}: 429 (too many requests)")
                    error.retry_after = _seconds(exc.headers.get("Retry-After") if exc.headers else None)
                    if attempt == TRIES - 1:
                        raise error from None
                    self._sleep(max(error.retry_after, 20.0))
                    continue
                if exc.code >= 500 and attempt < TRIES - 1:
                    self._sleep(PAUSES_S[attempt])
                    continue
                error = ToolFailed(f"{where}: HTTP {exc.code}: {detail}")
                error.status = exc.code
                raise error from None
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                if attempt < TRIES - 1:
                    self._sleep(PAUSES_S[attempt])
                    continue
                raise ProviderError(f"{where}: no connection ({type(exc).__name__})") from None
            try:
                return json.loads(raw)
            except ValueError:
                raise ProviderError(f"{where}: the answer is not JSON") from None
        raise AssertionError("unreachable")


def _detail(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read(300).decode("utf-8", "replace").strip()
    except (OSError, AttributeError):
        return ""


def _seconds(value: str | None) -> float:
    try:
        return max(0.0, float(value or 0))
    except ValueError:
        return 0.0
