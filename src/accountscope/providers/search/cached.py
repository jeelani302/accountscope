"""A caching decorator around any search provider.

Two reasons this exists rather than living inside the DuckDuckGo client:
retrying a failed research run should not re-issue identical queries, and a
live demo should not fall over because the previous demo used up the rate
limit. Cache misses fall straight through to the wrapped provider.
"""

from __future__ import annotations

from accountscope.db.repository import Repository
from accountscope.logging import get_logger
from accountscope.models.source import SearchHit
from accountscope.providers.search.base import SearchProvider, query_hash

logger = get_logger(__name__)


class CachedSearchProvider(SearchProvider):
    def __init__(
        self, inner: SearchProvider, repository: Repository, ttl_hours: int = 24
    ) -> None:
        self.inner = inner
        self.repository = repository
        self.ttl_hours = ttl_hours
        self.name = f"{inner.name}+cache"

    async def search(self, query: str, max_results: int) -> list[SearchHit]:
        key = query_hash(query, max_results)

        if cached := self.repository.get_cached_search(key, self.ttl_hours):
            logger.info("search_cache_hit", extra={"query": query, "results": len(cached)})
            return cached

        hits = await self.inner.search(query, max_results)
        if hits:  # never cache an empty result — it is usually a transient block
            self.repository.put_cached_search(key, query, hits)
        return hits

    async def health(self) -> tuple[bool, str]:
        return await self.inner.health()

    def invalidate_health(self) -> None:
        self.inner.invalidate_health()
