"""DuckDuckGo search — no API key, which is why it was chosen, and rate limited,
which is why every call is retried with backoff and cached by the layer above.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

import anyio
from ddgs import DDGS
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

from accountscope.errors import SearchUnavailableError
from accountscope.logging import get_logger
from accountscope.models.source import SearchHit
from accountscope.providers.search.base import SearchProvider

logger = get_logger(__name__)

_MAX_ATTEMPTS = 3
_BASE_BACKOFF_SECONDS = 1.5
# How long a health result is reused, so the status strip cannot hammer the API.
_HEALTH_CACHE_SECONDS = 60.0
# After a rate limit, report it from memory instead of probing again.
_RATE_LIMIT_COOLDOWN_SECONDS = 120.0


class DuckDuckGoSearchProvider(SearchProvider):
    name = "duckduckgo"

    def __init__(self, timeout_seconds: float = 20.0, region: str = "wt-wt") -> None:
        self.timeout_seconds = timeout_seconds
        self.region = region
        self._health_result: tuple[bool, str] | None = None
        self._health_expires_at = 0.0
        self._rate_limited_until = 0.0

    def _search_sync(self, query: str, max_results: int) -> list[dict[str, Any]]:
        return DDGS(timeout=int(self.timeout_seconds)).text(
            query, region=self.region, max_results=max_results
        )

    async def _attempt(self, query: str, max_results: int) -> list[SearchHit]:
        """One search, no retries. Raises the underlying ddgs exception."""
        raw = await anyio.to_thread.run_sync(self._search_sync, query, max_results)
        return [
            SearchHit(
                title=str(item.get("title", "")).strip(),
                url=str(item.get("href", "")).strip(),
                snippet=str(item.get("body", "")).strip(),
                query=query,
            )
            for item in raw
            if item.get("href")
        ]

    async def search(self, query: str, max_results: int) -> list[SearchHit]:
        """Run the blocking client in a worker thread, retrying rate limits."""
        last_error: Exception | None = None

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return await self._attempt(query, max_results)
            except (RatelimitException, TimeoutException) as exc:
                last_error = exc
                self._rate_limited_until = time.monotonic() + _RATE_LIMIT_COOLDOWN_SECONDS
                if attempt < _MAX_ATTEMPTS:
                    # Jitter matters: identical backoff across parallel queries
                    # would just reproduce the burst that triggered the limit.
                    delay = _BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                    delay += random.uniform(0, 0.5)
                    logger.warning(
                        "search_retry",
                        extra={"query": query, "attempt": attempt, "delay_seconds": delay},
                    )
                    await asyncio.sleep(delay)
                    continue
            except DDGSException as exc:
                last_error = exc
                break

        logger.error("search_failed", extra={"query": query, "error": str(last_error)})
        raise SearchUnavailableError(f"DuckDuckGo search failed for {query!r}: {last_error}")

    async def health(self) -> tuple[bool, str]:
        """Report reachability without making the problem worse.

        The dashboard renders its status strip on every page load. Issuing a
        real search each time would spend the rate limit that research needs —
        the status check would cause the outage it then reports. So the result
        is cached briefly, a rate limit is remembered without re-probing, and
        the probe itself does not retry (the sidebar must stay responsive).
        """
        now = time.monotonic()

        if self._health_result is not None and now < self._health_expires_at:
            return self._health_result

        if now < self._rate_limited_until:
            remaining = int(self._rate_limited_until - now)
            return self._remember(
                False,
                f"Rate limited by DuckDuckGo. Searches back off automatically; "
                f"retry in about {remaining}s.",
            )

        try:
            hits = await self._attempt("ecommerce logistics", 1)
        except (RatelimitException, TimeoutException):
            self._rate_limited_until = now + _RATE_LIMIT_COOLDOWN_SECONDS
            return self._remember(
                False, "Rate limited by DuckDuckGo. Wait a minute and try again."
            )
        except DDGSException as exc:
            return self._remember(False, f"Search unavailable: {exc}"[:200])

        return self._remember(
            bool(hits), "reachable" if hits else "reachable but returned no results"
        )

    def invalidate_health(self) -> None:
        """Force the next health() call to actually hit the network."""
        self._health_result = None
        self._health_expires_at = 0.0
        self._rate_limited_until = 0.0

    def _remember(self, healthy: bool, detail: str) -> tuple[bool, str]:
        self._health_result = (healthy, detail)
        self._health_expires_at = time.monotonic() + _HEALTH_CACHE_SECONDS
        return self._health_result
