"""HTTP client with bounded retries and exponential backoff.

Retries: transport errors, 408, 429, 5xx. ``Retry-After`` is honoured when present.
Everything else fails fast with a typed error.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any

import httpx

from wholesaler.extract.errors import SourceRequestError, SourceSchemaError, SourceUnavailableError
from wholesaler.logging import get_logger

log = get_logger(__name__)

RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
USER_AGENT = "wholesaler-pipeline/0.2 (+https://github.com/carlmarco/wholesale)"


class HttpClient:
    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 30.0,
        max_attempts: int = 4,
        backoff_base_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout_s,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._sleep = sleep

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 60.0)
            except ValueError:
                pass
        # Full jitter: uniform(0, base * 2^(attempt-1)), capped at 30 s.
        return random.uniform(0, min(self._backoff_base_s * 2 ** (attempt - 1), 30.0))

    def get_json(self, source: str, url: str, params: dict[str, Any]) -> Any:
        last_error = "unknown"
        for attempt in range(1, self._max_attempts + 1):
            retry_after = None
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code < 400:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise SourceSchemaError(source, f"response is not JSON: {exc}") from exc
                if response.status_code not in RETRYABLE_STATUS:
                    raise SourceRequestError(
                        source, f"HTTP {response.status_code} for {response.request.url}"
                    )
                last_error = f"HTTP {response.status_code}"
                retry_after = response.headers.get("Retry-After")

            if attempt < self._max_attempts:
                delay = self._delay(attempt, retry_after)
                log.warning(
                    "http_retry",
                    source=source,
                    attempt=attempt,
                    error=last_error,
                    delay_s=round(delay, 2),
                )
                self._sleep(delay)

        raise SourceUnavailableError(
            source, f"giving up after {self._max_attempts} attempts: {last_error}"
        )
