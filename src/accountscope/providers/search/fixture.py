"""Deterministic search for tests and offline demos.

Replays recorded results keyed by query substring, so the pipeline can be
exercised end to end without touching the network.
"""

from __future__ import annotations

import json
from pathlib import Path

from accountscope.errors import SearchUnavailableError
from accountscope.models.source import SearchHit
from accountscope.providers.search.base import SearchProvider


class FixtureSearchProvider(SearchProvider):
    name = "fixture"

    def __init__(
        self,
        hits_by_query: dict[str, list[SearchHit]] | None = None,
        *,
        default_hits: list[SearchHit] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.hits_by_query = hits_by_query or {}
        self.default_hits = default_hits or []
        self.fail_with = fail_with
        self.queries: list[str] = []

    @classmethod
    def from_file(cls, path: Path) -> FixtureSearchProvider:
        """Load ``{"query fragment": [{title, url, snippet}, ...]}`` from disk."""
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            {
                key: [SearchHit.model_validate(hit) for hit in hits]
                for key, hits in payload.items()
            }
        )

    async def search(self, query: str, max_results: int) -> list[SearchHit]:
        self.queries.append(query)
        if self.fail_with:
            raise self.fail_with

        for fragment, hits in self.hits_by_query.items():
            if fragment.lower() in query.lower():
                return [hit.model_copy(update={"query": query}) for hit in hits[:max_results]]

        return [hit.model_copy(update={"query": query}) for hit in self.default_hits[:max_results]]

    async def health(self) -> tuple[bool, str]:
        if self.fail_with:
            raise SearchUnavailableError(str(self.fail_with))
        return True, "fixture provider"
