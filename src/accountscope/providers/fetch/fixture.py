"""Scripted fetcher for tests: maps URLs to canned page text or failures."""

from __future__ import annotations

from accountscope.providers.fetch.base import FetchResult, PageFetcher


class FixturePageFetcher(PageFetcher):
    def __init__(
        self,
        pages: dict[str, str] | None = None,
        *,
        failures: dict[str, str] | None = None,
        default_text: str | None = None,
    ) -> None:
        self.pages = pages or {}
        self.failures = failures or {}
        self.default_text = default_text
        self.requested: list[str] = []

    async def fetch_many(self, urls: list[str]) -> dict[str, FetchResult]:
        self.requested.extend(urls)
        results: dict[str, FetchResult] = {}

        for url in urls:
            if error := self.failures.get(url):
                results[url] = FetchResult(url=url, ok=False, error=error)
            elif (text := self.pages.get(url, self.default_text)) is not None:
                results[url] = FetchResult(url=url, ok=True, text=text, title=f"Page at {url}")
            else:
                results[url] = FetchResult(url=url, ok=False, error="Not found in fixtures")

        return results
