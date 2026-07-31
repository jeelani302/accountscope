"""Search provider contract and the query templates that drive research.

The queries are fixed templates rather than model-generated text: an SDR needs
the same research shape for every account, and a template is auditable in a way
a generated query is not.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from accountscope.models.signal import SignalCategory
from accountscope.models.source import SearchHit

# One or more queries per signal category. `{company}` is quoted to keep the
# search anchored on the brand rather than on generic industry pages.
QUERY_TEMPLATES: dict[SignalCategory, tuple[str, ...]] = {
    SignalCategory.HIRING: (
        '"{company}" logistics hiring',
        "site:{domain} careers logistics",
    ),
    SignalCategory.EXPANSION: (
        '"{company}" international expansion',
        '"{company}" new warehouse',
    ),
    SignalCategory.SHIPPING_CHANGE: (
        '"{company}" shipping policy',
        '"{company}" supply chain',
    ),
    SignalCategory.RETURNS_CHANGE: ('"{company}" returns policy',),
    SignalCategory.TECHNOLOGY_CHANGE: ('"{company}" ecommerce platform technology',),
    SignalCategory.FUNDING: ('"{company}" funding round',),
}


def build_queries(
    company_name: str,
    company_domain: str,
    categories: list[SignalCategory],
    region: str | None = None,
) -> list[str]:
    """Expand the selected categories into concrete search queries, in order."""
    queries: list[str] = []
    for category in categories:
        for template in QUERY_TEMPLATES.get(category, ()):
            query = template.format(company=company_name, domain=company_domain)
            if region and category is SignalCategory.EXPANSION:
                query = f"{query} {region}"
            if query not in queries:
                queries.append(query)
    return queries


def query_hash(query: str, max_results: int) -> str:
    return hashlib.sha256(f"{query}|{max_results}".encode()).hexdigest()[:32]


class SearchProvider(Protocol):
    """Anything that can turn a query into ranked public web results."""

    name: str

    async def search(self, query: str, max_results: int) -> list[SearchHit]: ...

    async def health(self) -> tuple[bool, str]:
        """Return ``(healthy, human readable detail)`` for the status endpoint."""
        ...

    def invalidate_health(self) -> None:
        """Discard any cached health result before the next probe.

        Providers may cache health so that rendering a status page does not
        spend the search quota research needs. A user clicking "Refresh status"
        is explicitly asking for a real check, so that cache must be skippable —
        otherwise the button silently does nothing.
        """
        return None
