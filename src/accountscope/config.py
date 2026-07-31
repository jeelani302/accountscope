"""Environment-driven configuration.

Every setting has a default that works without credentials, so a fresh clone
runs immediately against the CSV sheets provider. Real integrations switch on
only when their configuration is supplied.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SheetsProviderName = Literal["csv", "google"]
LLMProviderName = Literal["ollama", "gemini"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core
    accountscope_env: str = "local"
    log_level: str = "INFO"
    database_path: Path = Path("data/accountscope.db")

    # LLM
    llm_provider: LLMProviderName = "ollama"
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "phi4"
    ollama_timeout_seconds: float = 180.0
    ollama_temperature: float = 0.1
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Search
    search_max_results_per_query: int = Field(default=5, ge=1, le=25)
    search_cache_ttl_hours: int = Field(default=24, ge=0)
    search_timeout_seconds: float = 20.0

    # Fetch
    fetch_timeout_seconds: float = 15.0
    fetch_max_bytes: int = Field(default=2_000_000, ge=10_000)
    fetch_max_concurrency: int = Field(default=5, ge=1, le=20)
    fetch_respect_robots: bool = True
    fetch_user_agent: str = "AccountScopeBot/0.1 (+https://github.com/amirraza/accountscope)"

    # Research
    research_default_max_sources: int = Field(default=6, ge=1)
    research_hard_max_sources: int = Field(default=12, ge=1)
    duplicate_window_minutes: int = Field(default=10, ge=0)
    manual_research_baseline_minutes: int = Field(default=25, ge=0)

    # Sheets
    sheets_provider: SheetsProviderName = "csv"
    csv_sheets_dir: Path = Path("data/sheets")
    google_credentials_path: Path = Path("credentials/service-account.json")
    google_spreadsheet_id: str = ""

    # Optional integrations
    slack_webhook_url: str = ""

    # Dashboard
    api_base_url: str = "http://localhost:8000"

    @field_validator("log_level")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.upper()

    @property
    def google_sheets_configured(self) -> bool:
        """True when the Google provider has everything it needs to connect."""
        return bool(self.google_spreadsheet_id) and self.google_credentials_path.is_file()

    @property
    def slack_configured(self) -> bool:
        return self.slack_webhook_url.startswith("https://")

    def clamp_max_sources(self, requested: int | None) -> int:
        """Never let a caller ask for more sources than the hard ceiling."""
        value = self.research_default_max_sources if requested is None else requested
        return max(1, min(value, self.research_hard_max_sources))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton. Call ``get_settings.cache_clear()`` in tests."""
    return Settings()
