"""Page fetching contract.

A fetch failure is data, not an exception: the brief is still worth generating
from whatever was retrieved, and the reviewer needs to see which sources were
missing when they judge the result.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel


class FetchResult(BaseModel):
    url: str
    ok: bool
    text: str = ""
    title: str = ""
    error: str | None = None


class PageFetcher(Protocol):
    async def fetch_many(self, urls: list[str]) -> dict[str, FetchResult]:
        """Retrieve every URL, returning one result per URL — successes and failures."""
        ...
