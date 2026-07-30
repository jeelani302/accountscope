"""Shared fixtures.

Everything the suite needs is a local object: a temp SQLite file, fake
providers, and recorded fixtures. No test touches the network, Ollama, or
Google — which is what lets CI run the full suite on a clean machine.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from accountscope.config import Settings
from accountscope.container import Container
from accountscope.db.connection import Database
from accountscope.db.repository import Repository
from accountscope.models.account import AccountInput


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_path=tmp_path / "test.db",
        csv_sheets_dir=tmp_path / "sheets",
        sheets_provider="csv",
        search_cache_ttl_hours=0,
        duplicate_window_minutes=10,
        research_default_max_sources=4,
        fetch_respect_robots=False,
        slack_webhook_url="",
    )


@pytest.fixture
def database(settings: Settings) -> Iterator[Database]:
    db = Database(settings.database_path)
    db.initialize()
    yield db
    db.close()


@pytest.fixture
def make_container(settings: Settings) -> Iterator[Callable[..., Container]]:
    """Build containers that are closed when the test ends.

    Containers own a database, and a container built by a test owns its own
    lifetime — the API's lifespan deliberately does not close an injected one.
    """
    built: list[Container] = []

    def _build(**overrides: object) -> Container:
        container = Container(settings, **overrides)  # type: ignore[arg-type]
        built.append(container)
        return container

    yield _build

    for container in built:
        container.close()


@pytest.fixture
def repository(database: Database) -> Repository:
    return Repository(database)


@pytest.fixture
def account_input() -> AccountInput:
    return AccountInput(
        sheet_row_id="2",
        company_name="UrbanCart",
        company_domain="urbancart.com",
        target_persona="Head of Logistics",
        region="India",
        owner="Aman",
    )
