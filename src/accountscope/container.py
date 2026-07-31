"""Composition root.

One place decides which concrete providers back the services, so the FastAPI
app, the Streamlit dashboard, the MCP server and the tests all assemble the
same objects. Tests build a container with fakes and everything downstream is
unchanged — that seam is what keeps the suite offline.
"""

from __future__ import annotations

from accountscope.config import Settings, get_settings
from accountscope.db.connection import Database
from accountscope.db.repository import Repository
from accountscope.logging import get_logger
from accountscope.providers.fetch.base import PageFetcher
from accountscope.providers.fetch.http_fetcher import HttpPageFetcher
from accountscope.providers.llm.base import LLMProvider
from accountscope.providers.llm.gemini_provider import GeminiProvider
from accountscope.providers.llm.ollama_provider import OllamaProvider
from accountscope.providers.search.base import SearchProvider
from accountscope.providers.search.cached import CachedSearchProvider
from accountscope.providers.search.duckduckgo import DuckDuckGoSearchProvider
from accountscope.providers.sheets.base import SheetsProvider
from accountscope.providers.sheets.csv_sheets import CsvSheetsProvider
from accountscope.services.export_service import ExportService
from accountscope.services.notify_service import NotifyService
from accountscope.services.research_service import ResearchService
from accountscope.services.review_service import ReviewService
from accountscope.services.sheet_service import SheetService

logger = get_logger(__name__)


def build_llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "gemini":
        return GeminiProvider(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            temperature=settings.ollama_temperature,
        )
    return OllamaProvider(
        host=settings.ollama_host,
        model=settings.ollama_model,
        timeout_seconds=settings.ollama_timeout_seconds,
        temperature=settings.ollama_temperature,
    )


def build_sheets_provider(settings: Settings) -> SheetsProvider:
    """Google when it is configured, CSV otherwise — never a hard failure at startup."""
    if settings.sheets_provider == "google":
        # Imported lazily so a missing google dependency cannot break CSV users.
        from accountscope.providers.sheets.google_sheets import GoogleSheetsProvider

        return GoogleSheetsProvider(
            credentials_path=settings.google_credentials_path,
            spreadsheet_id=settings.google_spreadsheet_id,
        )
    return CsvSheetsProvider(settings.csv_sheets_dir)


class Container:
    """Lazily built, long-lived application objects."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        search: SearchProvider | None = None,
        fetcher: PageFetcher | None = None,
        llm: LLMProvider | None = None,
        sheets: SheetsProvider | None = None,
    ) -> None:
        self.settings = settings or get_settings()

        self.database = Database(self.settings.database_path)
        self.database.initialize()
        self.repository = Repository(self.database)

        self.llm = llm or build_llm_provider(self.settings)
        self.fetcher = fetcher or HttpPageFetcher(
            timeout_seconds=self.settings.fetch_timeout_seconds,
            max_bytes=self.settings.fetch_max_bytes,
            max_concurrency=self.settings.fetch_max_concurrency,
            respect_robots=self.settings.fetch_respect_robots,
            user_agent=self.settings.fetch_user_agent,
        )
        self.search = search or CachedSearchProvider(
            DuckDuckGoSearchProvider(timeout_seconds=self.settings.search_timeout_seconds),
            self.repository,
            ttl_hours=self.settings.search_cache_ttl_hours,
        )
        self.sheets = sheets or build_sheets_provider(self.settings)

        self.research_service = ResearchService(
            repository=self.repository,
            search=self.search,
            fetcher=self.fetcher,
            llm=self.llm,
            settings=self.settings,
        )
        self.review_service = ReviewService(self.repository)
        self.sheet_service = SheetService(
            repository=self.repository, sheets=self.sheets, settings=self.settings
        )
        self.notify_service = NotifyService(self.settings.slack_webhook_url)
        self.export_service = ExportService(self.repository)

        logger.info(
            "container_ready",
            extra={
                "sheets_provider": self.sheets.name,
                "search_provider": self.search.name,
                "model": self.llm.model_name,
            },
        )

    def close(self) -> None:
        self.database.close()
