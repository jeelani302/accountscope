"""DuckDuckGo search — no API key, which is why it was chosen, and rate limited,
which is why every call is retried with backoff and cached by the layer above.
"""

from __future__ import annotations

import asyncio
import random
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


class DuckDuckGoSearchProvider(SearchProvider):
    name = "duckduckgo"

    def __init__(self, timeout_seconds: float = 20.0, region: str = "wt-wt") -> None:
        self.timeout_seconds = timeout_seconds
        self.region = region

    def _search_sync(self, query: str, max_results: int) -> list[dict[str, Any]]:
        return DDGS(timeout=int(self.timeout_seconds)).text(
            query, region=self.region, max_results=max_results
        )

    async def search(self, query: str, max_results: int) -> list[SearchHit]:
        """Run the blocking client in a worker thread, retrying rate limits."""
        last_error: Exception | None = None

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                raw = await anyio.to_thread.run_sync(self._search_sync, query, max_results)
            except (RatelimitException, TimeoutException) as exc:
                last_error = exc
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
            else:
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

        logger.error("search_failed", extra={"query": query, "error": str(last_error)})
        raise SearchUnavailableError(f"DuckDuckGo search failed for {query!r}: {last_error}")

    async def health(self) -> tuple[bool, str]:
        try:
            hits = await self.search("ecommerce logistics", max_results=1)
        except SearchUnavailableError as exc:
            return False, str(exc)
        return bool(hits), "reachable" if hits else "reachable but returned no results"
