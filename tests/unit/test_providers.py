"""Provider-level behaviour, each exercised in isolation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from accountscope.db.repository import Repository
from accountscope.errors import InvalidModelOutputError, SearchUnavailableError
from accountscope.models.brief import BriefDraft
from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    SignalCategory,
    SignalClassification,
    SignalExtraction,
)
from accountscope.models.source import SearchHit
from accountscope.providers.fetch.http_fetcher import HttpPageFetcher
from accountscope.providers.llm.base import complete_model
from accountscope.providers.llm.fake import FakeLLMProvider
from accountscope.providers.llm.gemini_provider import (
    _gemini_user_error,
    inline_schema_refs,
)
from accountscope.providers.search.base import build_queries
from accountscope.providers.search.cached import CachedSearchProvider
from accountscope.providers.search.fixture import FixtureSearchProvider
from accountscope.providers.sheets.base import (
    AccountStatusUpdate,
    PublishPayload,
    ResearchResultRow,
    SourceRow,
)
from accountscope.providers.sheets.csv_sheets import CsvSheetsProvider

# ── Query building ───────────────────────────────────────────────────────


def test_queries_cover_only_the_selected_categories() -> None:
    queries = build_queries(
        "UrbanCart", "urbancart.com", [SignalCategory.HIRING, SignalCategory.RETURNS_CHANGE]
    )
    assert '"UrbanCart" logistics hiring' in queries
    assert "site:urbancart.com careers logistics" in queries
    assert '"UrbanCart" returns policy' in queries
    assert not any("warehouse" in q for q in queries)


def test_region_narrows_only_expansion_queries() -> None:
    queries = build_queries(
        "UrbanCart", "urbancart.com", [SignalCategory.EXPANSION, SignalCategory.HIRING], "UAE"
    )
    assert '"UrbanCart" international expansion UAE' in queries
    assert '"UrbanCart" logistics hiring' in queries  # untouched by region


def test_queries_are_deduplicated() -> None:
    queries = build_queries(
        "UrbanCart", "urbancart.com", [SignalCategory.HIRING, SignalCategory.HIRING]
    )
    assert len(queries) == len(set(queries))


# ── Search caching ───────────────────────────────────────────────────────


async def test_cache_prevents_a_second_call_to_the_search_engine(
    repository: Repository,
) -> None:
    inner = FixtureSearchProvider(default_hits=[SearchHit(title="t", url="https://a.com")])
    cached = CachedSearchProvider(inner, repository, ttl_hours=24)

    first = await cached.search("urbancart hiring", max_results=3)
    second = await cached.search("urbancart hiring", max_results=3)

    assert first == second
    assert len(inner.queries) == 1


async def test_empty_results_are_not_cached(repository: Repository) -> None:
    """An empty result is usually a transient block, not a fact about the query."""
    inner = FixtureSearchProvider(default_hits=[])
    cached = CachedSearchProvider(inner, repository, ttl_hours=24)

    await cached.search("nothing here", max_results=3)
    await cached.search("nothing here", max_results=3)

    assert len(inner.queries) == 2


async def test_search_failures_propagate() -> None:
    provider = FixtureSearchProvider(fail_with=SearchUnavailableError("rate limited"))
    with pytest.raises(SearchUnavailableError):
        await provider.search("anything", max_results=3)


# ── Structured LLM output ────────────────────────────────────────────────


def _extraction() -> SignalExtraction:
    return SignalExtraction(
        signals=[
            AccountSignal(
                signal_type=SignalCategory.EXPANSION,
                statement="UrbanCart launched shipping to the UAE.",
                classification=SignalClassification.VERIFIED_FACT,
                source_ids=["s1"],
                confidence=Confidence.HIGH,
            )
        ]
    )


async def test_valid_output_is_returned_without_a_repair_call() -> None:
    llm = FakeLLMProvider([_extraction()])
    result = await complete_model(
        llm, system="sys", prompt="prompt", response_model=SignalExtraction
    )
    assert result.signals[0].signal_type is SignalCategory.EXPANSION
    assert llm.call_count == 1


async def test_markdown_fenced_json_is_still_accepted() -> None:
    fenced = f"```json\n{_extraction().model_dump_json()}\n```"
    llm = FakeLLMProvider([fenced])
    result = await complete_model(
        llm, system="sys", prompt="prompt", response_model=SignalExtraction
    )
    assert len(result.signals) == 1
    assert llm.call_count == 1  # a fence is not a reason to spend a second call


async def test_one_repair_attempt_recovers_broken_output() -> None:
    llm = FakeLLMProvider(["not json at all", _extraction()])
    result = await complete_model(
        llm, system="sys", prompt="prompt", response_model=SignalExtraction
    )
    assert len(result.signals) == 1
    assert llm.call_count == 2
    # The repair prompt must tell the model what went wrong.
    assert "could not be parsed" in llm.last_prompt


async def test_two_bad_responses_surface_the_spec_failure() -> None:
    llm = FakeLLMProvider(["still not json", "{ broken"])
    with pytest.raises(InvalidModelOutputError) as exc_info:
        await complete_model(llm, system="s", prompt="p", response_model=SignalExtraction)

    assert llm.call_count == 2  # exactly one repair, never a third try
    assert "One automatic repair attempt failed" in exc_info.value.user_message


# ── HTTP fetching ────────────────────────────────────────────────────────

_PAGE = (
    "<html><head><title>UrbanCart expands</title></head><body><article>"
    + "<p>UrbanCart announced it now ships to the United Arab Emirates. </p>" * 12
    + "</article></body></html>"
)


def _fetcher(handler: httpx.MockTransport) -> HttpPageFetcher:
    fetcher = HttpPageFetcher(respect_robots=False, max_concurrency=2)
    fetcher._client = lambda: httpx.AsyncClient(transport=handler, follow_redirects=True)  # type: ignore[method-assign]
    return fetcher


async def test_successful_fetch_extracts_readable_text() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, text=_PAGE, headers={"content-type": "text/html; charset=utf-8"}
        )
    )
    results = await _fetcher(transport).fetch_many(["https://news.example.com/uae"])

    result = results["https://news.example.com/uae"]
    assert result.ok
    assert "United Arab Emirates" in result.text
    assert "<p>" not in result.text  # markup stripped


async def test_partial_failures_are_reported_not_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "blocked" in str(request.url):
            return httpx.Response(403, text="denied")
        if "boom" in str(request.url):
            raise httpx.ConnectError("dns failure")
        return httpx.Response(200, text=_PAGE, headers={"content-type": "text/html"})

    urls = [
        "https://ok.example.com/a",
        "https://blocked.example.com/b",
        "https://boom.example.com/c",
    ]
    results = await _fetcher(httpx.MockTransport(handler)).fetch_many(urls)

    assert results[urls[0]].ok
    assert not results[urls[1]].ok
    assert results[urls[1]].error == "HTTP 403"
    assert not results[urls[2]].ok
    # Every URL is accounted for, so the UI can say how many sources were lost.
    assert len(results) == 3


async def test_non_html_content_is_rejected_before_extraction() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=b"%PDF-1.7 binary", headers={"content-type": "application/pdf"}
        )
    )
    results = await _fetcher(transport).fetch_many(["https://example.com/report.pdf"])

    result = results["https://example.com/report.pdf"]
    assert not result.ok
    assert "Unsupported content type" in (result.error or "")


async def test_thin_pages_are_not_treated_as_evidence() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, text="<html><body><p>Coming soon.</p></body></html>",
            headers={"content-type": "text/html"},
        )
    )
    results = await _fetcher(transport).fetch_many(["https://example.com/soon"])
    assert not results["https://example.com/soon"].ok


async def test_robots_disallow_is_honoured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        return httpx.Response(200, text=_PAGE, headers={"content-type": "text/html"})

    fetcher = HttpPageFetcher(respect_robots=True, user_agent="AccountScopeBot/0.1")
    fetcher._client = lambda: httpx.AsyncClient(  # type: ignore[method-assign]
        transport=httpx.MockTransport(handler), follow_redirects=True
    )

    results = await fetcher.fetch_many(
        ["https://example.com/private/page", "https://example.com/public/page"]
    )
    assert results["https://example.com/private/page"].error == "Blocked by robots.txt"
    assert results["https://example.com/public/page"].ok


async def test_empty_url_list_short_circuits() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(500))
    assert await _fetcher(transport).fetch_many([]) == {}


# ── CSV sheets ───────────────────────────────────────────────────────────


async def test_csv_provider_seeds_and_reads_accounts(tmp_path: Path) -> None:
    provider = CsvSheetsProvider(tmp_path / "sheets")
    accounts = await provider.read_accounts()

    assert len(accounts) == 5
    assert {a.company_domain for a in accounts} >= {"allbirds.com", "lenskart.com"}
    assert all(a.sheet_row_id for a in accounts)


async def test_csv_provider_skips_unusable_rows(tmp_path: Path) -> None:
    provider = CsvSheetsProvider(tmp_path / "sheets", seed_sample_accounts=False)
    provider.ensure_files()
    header = ",".join(
        ["Account ID", "Company Name", "Domain", "Target Persona",
         "Region", "Owner", "Research Status", "Last Researched"]
    )
    provider.accounts_path.write_text(
        f"{header}\n"
        ",Good Co,goodco.com,COO,US,Aman,pending,\n"
        ",,nodomain.com,COO,US,Aman,pending,\n"
        ",Bad Domain Co,not a domain,COO,US,Aman,pending,\n",
        encoding="utf-8",
    )
    accounts = await provider.read_accounts()

    # A malformed row must not abort the whole import.
    assert [a.company_name for a in accounts] == ["Good Co"]


async def test_publish_upserts_results_and_replaces_sources(tmp_path: Path) -> None:
    provider = CsvSheetsProvider(tmp_path / "sheets")
    await provider.read_accounts()  # seeds the account list

    def payload(summary: str, source_url: str) -> PublishPayload:
        return PublishPayload(
            result=ResearchResultRow(
                account_id="allbirds-com", company_summary=summary, confidence="high"
            ),
            sources=[SourceRow(account_id="allbirds-com", source_url=source_url)],
            status_update=AccountStatusUpdate(
                account_id="allbirds-com",
                research_status="published",
                last_researched="2026-07-31",
            ),
        )

    await provider.publish(payload("First summary", "https://a.com"))
    await provider.publish(payload("Second summary", "https://b.com"))

    results = provider.results_path.read_text(encoding="utf-8")
    assert results.count("allbirds-com") == 1  # upserted, not appended
    assert "Second summary" in results
    assert "First summary" not in results

    sources = provider.sources_path.read_text(encoding="utf-8")
    assert "https://b.com" in sources
    assert "https://a.com" not in sources  # stale evidence removed

    accounts = provider.accounts_path.read_text(encoding="utf-8")
    assert "published" in accounts
    assert "2026-07-31" in accounts


async def test_publishing_one_account_leaves_the_others_alone(tmp_path: Path) -> None:
    provider = CsvSheetsProvider(tmp_path / "sheets")
    await provider.read_accounts()

    for account_id in ("allbirds-com", "gymshark-com"):
        await provider.publish(
            PublishPayload(
                result=ResearchResultRow(account_id=account_id, company_summary=account_id),
                sources=[SourceRow(account_id=account_id, source_url=f"https://{account_id}")],
                status_update=AccountStatusUpdate(
                    account_id=account_id, research_status="published"
                ),
            )
        )

    results = provider.results_path.read_text(encoding="utf-8")
    assert "allbirds-com" in results
    assert "gymshark-com" in results

class _GoogleError(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def test_gemini_error_explains_invalid_key() -> None:
    message = _gemini_user_error(_GoogleError("API key not valid", 400))
    assert "rejected this API key" in message


def test_gemini_error_explains_quota() -> None:
    message = _gemini_user_error(_GoogleError("RESOURCE_EXHAUSTED: quota", 429))
    assert "quota is exhausted" in message


# ── Gemini schema flattening ─────────────────────────────────────────────


def test_nested_model_schemas_are_inlined_for_gemini() -> None:
    """Gemini's structured output rejects $ref graphs on some models/versions."""
    schema = SignalExtraction.model_json_schema()
    assert "$defs" in schema  # what Pydantic produces

    flat = inline_schema_refs(schema)

    assert "$defs" not in json.dumps(flat)
    assert "$ref" not in json.dumps(flat)
    # The nested signal object survived inlining, with its enum intact.
    signal = flat["properties"]["signals"]["items"]
    assert signal["type"] == "object"
    assert "statement" in signal["properties"]
    assert set(signal["properties"]["classification"]["enum"]) == {
        "verified_fact",
        "inference",
    }


def test_a_flat_schema_is_returned_unchanged() -> None:
    schema = BriefDraft.model_json_schema()
    assert inline_schema_refs(schema) == schema


def test_inlining_preserves_sibling_keywords() -> None:
    schema = {
        "$defs": {"Colour": {"type": "string", "enum": ["red"]}},
        "type": "object",
        "properties": {"shade": {"$ref": "#/$defs/Colour", "description": "the shade"}},
    }
    flat = inline_schema_refs(schema)

    assert flat["properties"]["shade"] == {
        "type": "string",
        "enum": ["red"],
        "description": "the shade",
    }
