"""MCP tools, exercised through the server's own dispatch.

Calling ``server.call_tool`` rather than the Python functions directly means the
registration, the generated schemas and the argument coercion are all covered —
which is where an MCP integration actually breaks.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from accountscope.config import Settings
from accountscope.container import Container
from accountscope.mcp import server as mcp_server
from accountscope.models.signal import ReviewStatus
from accountscope.providers.fetch.fixture import FixturePageFetcher
from accountscope.providers.llm.fake import FakeLLMProvider
from accountscope.providers.search.fixture import FixtureSearchProvider
from accountscope.providers.sheets.csv_sheets import CsvSheetsProvider
from accountscope.services.review_service import ReviewService
from tests.fixtures.samples import BRIEF, EXTRACTION, HITS, PAGES

EXPECTED_TOOLS = {
    "list_pending_accounts",
    "research_account",
    "get_account_brief",
    "get_account_sources",
    "publish_account_research",
}


@pytest.fixture
def container(make_container: Callable[..., Container], settings: Settings) -> Container:
    return make_container(
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher(PAGES),
        llm=FakeLLMProvider([EXTRACTION, BRIEF]),
        sheets=CsvSheetsProvider(settings.csv_sheets_dir),
    )


@pytest.fixture(autouse=True)
def wired_container(container: Container) -> Any:
    """Point the module-level server at the test container."""
    mcp_server._container = container
    yield container
    mcp_server._container = None


async def call(name: str, **arguments: Any) -> dict[str, Any]:
    """Invoke a tool the way an MCP client would, and decode its JSON result."""
    result = await mcp_server.server.call_tool(name, arguments)

    # The SDK returns the dict as structured content, and the same payload
    # serialized into a text block for clients that cannot read structured data.
    if result.structured_content is not None:
        return dict(result.structured_content)

    text = getattr(result.content[0], "text", "")
    return dict(json.loads(text))


async def test_every_documented_tool_is_registered() -> None:
    listed = {tool.name for tool in await mcp_server.server.list_tools()}
    assert listed >= EXPECTED_TOOLS


async def test_no_tool_can_approve_a_signal() -> None:
    """The human review gate must not be reachable from an automated client."""
    listed = {tool.name for tool in await mcp_server.server.list_tools()}
    assert not any("approve" in name or "review" in name for name in listed)


async def test_tools_expose_descriptions_and_schemas() -> None:
    tools = {tool.name: tool for tool in await mcp_server.server.list_tools()}
    for name in EXPECTED_TOOLS:
        tool = tools[name]
        assert tool.description and len(tool.description) > 40
        assert tool.input_schema["type"] == "object"


async def test_listing_accounts_before_import_is_empty() -> None:
    result = await call("list_pending_accounts")
    assert result["count"] == 0
    assert result["accounts"] == []


async def test_full_flow_through_the_tools(container: Container) -> None:
    await container.sheet_service.import_accounts()

    listed = await call("list_pending_accounts")
    assert listed["count"] == 5
    assert any(a["account_id"] == "allbirds-com" for a in listed["accounts"])

    researched = await call(
        "research_account",
        account_id="allbirds-com",
        signal_categories=["expansion", "hiring"],
        max_sources=2,
    )
    assert researched["status"] == "completed"
    assert researched["signals"]
    # Everything comes back pending — the tool cannot approve anything.
    assert all(s["review_status"] == "pending" for s in researched["signals"])
    assert "dashboard" in researched["next_step"]

    run_id = researched["run_id"]

    brief = await call("get_account_brief", run_id=run_id)
    assert brief["company_summary"]
    assert brief["discovery_questions"]
    assert brief["approved_signal_count"] == 0

    sources = await call("get_account_sources", run_id=run_id)
    assert len(sources["sources"]) == 2
    assert all(s["url"].startswith("http") for s in sources["sources"])

    # Publishing is refused until a human has approved something.
    refused = await call("publish_account_research", run_id=run_id)
    assert refused["error"] == "nothing_to_publish"

    review = ReviewService(container.repository)
    review.review_signal(
        run_id,
        researched["signals"][0]["signal_id"],
        decision=ReviewStatus.APPROVED,
    )

    published = await call("publish_account_research", run_id=run_id)
    assert published["published"] is True
    assert published["signals_published"] == 1
    assert published["signals_withheld"] == len(researched["signals"]) - 1


async def test_brief_can_be_resolved_by_account(container: Container) -> None:
    await container.sheet_service.import_accounts()
    await call("research_account", account_id="allbirds-com", max_sources=2)

    brief = await call("get_account_brief", account_id="allbirds-com")
    assert brief["company_name"] == "Allbirds"


async def test_errors_are_returned_as_data_not_raised() -> None:
    unknown_account = await call("research_account", account_id="ghost-com")
    assert unknown_account["error"] == "account_not_found"
    assert "message" in unknown_account

    unknown_run = await call("get_account_brief", run_id="run_missing")
    assert unknown_run["error"] == "run_not_found"

    no_identifier = await call("get_account_brief")
    assert no_identifier["error"] == "run_not_found"


async def test_an_invalid_category_is_reported_helpfully(container: Container) -> None:
    await container.sheet_service.import_accounts()
    result = await call(
        "research_account", account_id="allbirds-com", signal_categories=["astrology"]
    )

    assert result["error"] == "invalid_category"
    assert "expansion" in result["message"]
