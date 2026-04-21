from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

from pm_path_arb.temperature.history.utils.cache import FileCache


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff_seconds: float = 1.0


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    min_interval_seconds: float = 0.5


class ResilientHttpClient:
    def __init__(
        self,
        *,
        namespace: str,
        cache: FileCache | None = None,
        http_client: httpx.Client | None = None,
        retry_policy: RetryPolicy | None = None,
        rate_limit_policy: RateLimitPolicy | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._namespace = namespace
        self._cache = cache
        self._client = http_client or httpx.Client(
            timeout=30.0,
            headers=headers or {"User-Agent": "pm-path-arb-history/1.0"},
        )
        self._retry_policy = retry_policy or RetryPolicy()
        self._rate_limit_policy = rate_limit_policy or RateLimitPolicy()
        self._last_request_at = 0.0

    @staticmethod
    def _cache_key(url: str, params: dict[str, Any] | None) -> str:
        rendered = json.dumps(params or {}, ensure_ascii=True, sort_keys=True, default=str)
        return f"{url}?{rendered}"

    def get_text(self, url: str, *, params: dict[str, Any] | None = None) -> str:
        cache_key = self._cache_key(url, params)
        if self._cache is not None:
            cached = self._cache.load_text(self._namespace, cache_key)
            if cached is not None:
                return cached

        last_error: Exception | None = None
        for attempt in range(1, self._retry_policy.max_attempts + 1):
            self._throttle()
            try:
                response = self._client.get(url, params=params)
                response.raise_for_status()
                text = response.text
                if self._cache is not None:
                    self._cache.store_text(self._namespace, cache_key, text)
                return text
            except Exception as exc:  # pragma: no cover - exercised via provider tests
                last_error = exc
                if attempt >= self._retry_policy.max_attempts:
                    break
                time.sleep(self._retry_policy.backoff_seconds * attempt)
        raise RuntimeError(f"request failed for {url}") from last_error

    def get_json(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        cache_key = self._cache_key(url, params)
        if self._cache is not None:
            cached = self._cache.load_json(self._namespace, cache_key)
            if cached is not None:
                return cached
        payload = json.loads(self.get_text(url, params=params))
        if self._cache is not None:
            self._cache.store_json(self._namespace, cache_key, payload)
        return payload

    def _throttle(self) -> None:
        now = time.monotonic()
        wait_seconds = self._rate_limit_policy.min_interval_seconds - (now - self._last_request_at)
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        self._last_request_at = time.monotonic()
