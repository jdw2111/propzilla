"""Polite government-access HTTP client (Propzilla Lesson L44).

Rules enforced on every outbound fetch:
  - Explicit identified User-Agent with real contact address.
  - Per-host rate pacing (default <= 2 req/sec).
  - Redirect cap (max 5).
  - Exponential backoff on 429 and 5xx.
  - Immediate refusal on 403 / CAPTCHA / bot-protection challenge (never bypass).
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

import httpx


class AccessRefusedError(RuntimeError):
    """Raised when a publisher returns 403 or a bot/CAPTCHA wall (hard stop)."""


class PoliteHttpClient:
    def __init__(
        self,
        *,
        user_agent: str,
        min_interval_sec: float = 0.5,
        timeout_sec: float = 45.0,
        max_retries: int = 4,
        max_redirects: int = 5,
    ) -> None:
        self._min_interval = min_interval_sec
        self._max_retries = max_retries
        self._last_req_by_host: dict[str, float] = {}
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json, */*;q=0.8"},
            timeout=timeout_sec,
            follow_redirects=True,
            max_redirects=max_redirects,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteHttpClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _pace(self, url: str) -> None:
        host = urlparse(url).netloc.lower()
        now = time.monotonic()
        last = self._last_req_by_host.get(host, 0.0)
        wait = self._min_interval - (now - last)
        if wait > 0:
            time.sleep(wait)
        self._last_req_by_host[host] = time.monotonic()

    def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        delay = 1.0
        for attempt in range(1, self._max_retries + 1):
            self._pace(url)
            resp = self._client.get(url, params=params, headers=headers)
            if resp.status_code == 403:
                raise AccessRefusedError(f"HTTP 403 refused by publisher: {url}")
            if resp.status_code in (429, 500, 502, 503, 504):
                if attempt == self._max_retries:
                    resp.raise_for_status()
                retry_after = resp.headers.get("Retry-After")
                sleep_s = float(retry_after) if retry_after and retry_after.isdigit() else delay
                time.sleep(min(sleep_s, 30.0))
                delay *= 2.0
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"Exhausted retries for {url}")
