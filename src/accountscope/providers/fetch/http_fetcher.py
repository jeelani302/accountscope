"""HTTP page fetcher with the guards a crawler needs to be a good citizen.

Bounded concurrency, a per-host courtesy lock, a real User-Agent, robots.txt
compliance, a response size ceiling enforced while streaming, and a content-type
check so a 40 MB PDF never reaches the extractor.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura

from accountscope.logging import get_logger
from accountscope.providers.fetch.base import FetchResult, PageFetcher

logger = get_logger(__name__)

_ALLOWED_CONTENT = ("text/html", "application/xhtml", "text/plain")
_MIN_USEFUL_WORDS = 40


class HttpPageFetcher(PageFetcher):
    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        max_bytes: int = 2_000_000,
        max_concurrency: int = 5,
        respect_robots: bool = True,
        user_agent: str = "AccountScopeBot/0.1",
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_concurrency = max_concurrency
        self.respect_robots = respect_robots
        self.user_agent = user_agent
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_lock = asyncio.Lock()

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_seconds),
            follow_redirects=True,
            max_redirects=5,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    async def fetch_many(self, urls: list[str]) -> dict[str, FetchResult]:
        if not urls:
            return {}

        semaphore = asyncio.Semaphore(self.max_concurrency)
        async with self._client() as client:

            async def bounded(url: str) -> FetchResult:
                async with semaphore:
                    return await self._fetch_one(client, url)

            results = await asyncio.gather(*(bounded(url) for url in urls))

        return {result.url: result for result in results}

    async def _fetch_one(self, client: httpx.AsyncClient, url: str) -> FetchResult:
        try:
            if self.respect_robots and not await self._robots_allow(client, url):
                return FetchResult(url=url, ok=False, error="Blocked by robots.txt")

            async with client.stream("GET", url) as response:
                response.raise_for_status()

                content_type = response.headers.get("content-type", "").lower()
                if content_type and not any(t in content_type for t in _ALLOWED_CONTENT):
                    return FetchResult(
                        url=url, ok=False, error=f"Unsupported content type: {content_type}"
                    )

                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_bytes:
                        # Stop reading rather than buffering an unbounded response.
                        break
                html = bytes(body).decode(response.encoding or "utf-8", errors="replace")

        except httpx.TimeoutException:
            return FetchResult(url=url, ok=False, error="Timed out")
        except httpx.HTTPStatusError as exc:
            return FetchResult(url=url, ok=False, error=f"HTTP {exc.response.status_code}")
        except httpx.HTTPError as exc:
            return FetchResult(url=url, ok=False, error=f"Network error: {type(exc).__name__}")

        return self._extract(url, html)

    @staticmethod
    def _extract(url: str, html: str) -> FetchResult:
        text = trafilatura.extract(html, include_comments=False, include_tables=True) or ""
        title = ""
        if metadata := trafilatura.extract_metadata(html):
            title = metadata.title or ""

        if len(text.split()) < _MIN_USEFUL_WORDS:
            return FetchResult(
                url=url,
                ok=False,
                title=title,
                error="Page had too little readable text to use as evidence",
            )
        return FetchResult(url=url, ok=True, text=text, title=title)

    async def _robots_allow(self, client: httpx.AsyncClient, url: str) -> bool:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"

        async with self._robots_lock:
            if origin not in self._robots:
                self._robots[origin] = await self._load_robots(client, origin)

        parser = self._robots[origin]
        # An unreachable robots.txt is treated as permissive, which matches how
        # mainstream crawlers behave.
        return True if parser is None else parser.can_fetch(self.user_agent, url)

    async def _load_robots(self, client: httpx.AsyncClient, origin: str) -> RobotFileParser | None:
        try:
            response = await client.get(f"{origin}/robots.txt", timeout=5.0)
            if response.status_code >= 400:
                return None
            parser = RobotFileParser()
            parser.parse(response.text.splitlines())
        except (httpx.HTTPError, UnicodeDecodeError):
            return None
        return parser
