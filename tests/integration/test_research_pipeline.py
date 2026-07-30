"""End-to-end pipeline behaviour against test doubles.

These are the tests that matter most: they cover the happy path and each of the
four failure states the product promises to handle visibly.
"""

from __future__ import annotations

import pytest

from accountscope.config import Settings
from accountscope.db.repository import Repository
from accountscope.errors import LLMUnavailableError, SearchUnavailableError
from accountscope.models.account import AccountInput, ResearchStatus
from accountscope.models.run import ResearchRequest, RunStatus
from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    SignalCategory,
    SignalClassification,
    SignalExtraction,
)
from accountscope.providers.fetch.fixture import FixturePageFetcher
from accountscope.providers.llm.fake import FakeLLMProvider
from accountscope.providers.search.fixture import FixtureSearchProvider
from accountscope.services.research_service import ResearchService
from tests.fixtures.samples import BRIEF, EXTRACTION, HITS, PAGES, UAE_PAGE


@pytest.fixture
def pipeline(
    repository: Repository, settings: Settings
) -> tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider]:
    search = FixtureSearchProvider(default_hits=HITS)
    fetcher = FixturePageFetcher(PAGES)
    llm = FakeLLMProvider([EXTRACTION, BRIEF])
    service = ResearchService(
        repository=repository, search=search, fetcher=fetcher, llm=llm, settings=settings
    )
    return service, search, fetcher, llm


@pytest.fixture
def account_id(repository: Repository, account_input: AccountInput) -> str:
    return repository.upsert_account(account_input).account_id


PARAMS = ResearchRequest(
    signal_categories=[SignalCategory.EXPANSION, SignalCategory.HIRING], max_sources=2
)


# ── Happy path ───────────────────────────────────────────────────────────


async def test_full_pipeline_produces_a_reviewable_brief(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
    repository: Repository,
) -> None:
    service, _, _, llm = pipeline
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.COMPLETED
    assert run.error is None
    assert len(run.usable_sources) == 2
    assert len(run.signals) == 2
    assert llm.call_count == 2  # one extraction, one brief — no repairs needed

    assert run.brief is not None
    assert run.brief.company_summary.startswith("UrbanCart is an Indian")
    assert len(run.brief.discovery_questions) == 2
    assert run.brief.strongest_signal is not None

    # Everything starts pending: nothing is publishable without a human.
    assert len(run.pending_signals) == 2
    assert run.publishable_signals == []
    assert not run.is_reviewed

    persisted = repository.get_run(run.run_id)
    assert persisted is not None and persisted.status is RunStatus.COMPLETED
    account = repository.get_account(account_id)
    assert account is not None and account.research_status is ResearchStatus.RESEARCHED


async def test_pipeline_records_per_stage_latency(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, _, _, _ = pipeline
    run = await service.research_account(account_id, PARAMS)

    assert run.timings.total_ms > 0
    assert run.timings.total_ms >= run.timings.extract_ms
    assert run.time_saved_minutes(manual_baseline_minutes=25) > 20


async def test_only_selected_categories_are_searched(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, search, _, _ = pipeline
    await service.research_account(
        account_id, ResearchRequest(signal_categories=[SignalCategory.RETURNS_CHANGE])
    )
    assert all("returns policy" in q for q in search.queries)


async def test_source_cap_is_enforced(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, _, fetcher, _ = pipeline
    await service.research_account(account_id, ResearchRequest(max_sources=1))
    assert len(fetcher.requested) == 1


# ── Duplicate detection ──────────────────────────────────────────────────


async def test_identical_request_reuses_the_previous_run(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, _, _, llm = pipeline
    first = await service.research_account(account_id, PARAMS)
    second = await service.research_account(account_id, PARAMS)

    assert second.run_id == first.run_id
    assert second.was_reused
    assert llm.call_count == 2  # the model was not called a second time


async def test_force_refresh_bypasses_duplicate_detection(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, _, _, llm = pipeline
    first = await service.research_account(account_id, PARAMS)
    llm.queue(EXTRACTION)
    llm.queue(BRIEF)

    second = await service.research_account(
        account_id, PARAMS.model_copy(update={"force_refresh": True})
    )
    assert second.run_id != first.run_id
    assert not second.was_reused
    assert llm.call_count == 4


async def test_different_categories_are_not_treated_as_duplicates(
    pipeline: tuple[ResearchService, FixtureSearchProvider, FixturePageFetcher, FakeLLMProvider],
    account_id: str,
) -> None:
    service, _, _, llm = pipeline
    first = await service.research_account(account_id, PARAMS)
    llm.queue(EXTRACTION)
    llm.queue(BRIEF)

    second = await service.research_account(
        account_id, ResearchRequest(signal_categories=[SignalCategory.SHIPPING_CHANGE])
    )
    assert second.run_id != first.run_id


# ── Failure state 1: search returned nothing ─────────────────────────────


async def test_no_search_results_fails_the_run_with_the_spec_message(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=[]),
        fetcher=FixturePageFetcher(),
        llm=FakeLLMProvider([]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.FAILED
    assert run.error is not None
    assert "no usable sources" in run.error
    account = repository.get_account(account_id)
    assert account is not None and account.research_status is ResearchStatus.FAILED


async def test_search_outage_is_reported_as_a_rate_limit(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(fail_with=SearchUnavailableError("429")),
        fetcher=FixturePageFetcher(),
        llm=FakeLLMProvider([]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.FAILED
    assert "rate limiting" in (run.error or "")


# ── Failure state 2: some pages could not be fetched ─────────────────────


async def test_partial_fetch_failure_still_produces_a_brief(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    fetcher = FixturePageFetcher(
        {"https://news.example.com/uae": UAE_PAGE},
        failures={"https://jobs.example.org/urbancart": "HTTP 403"},
    )
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=fetcher,
        llm=FakeLLMProvider([EXTRACTION, BRIEF]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.COMPLETED
    assert len(run.failed_sources) == 1
    assert any("could not be fetched" in w for w in run.warnings)
    # The signal citing the unreadable source is dropped by validation.
    assert [s.signal_type for s in run.signals] == [SignalCategory.EXPANSION]
    assert run.brief is not None
    assert any("jobs.example.org" in gap for gap in run.brief.research_gaps)


async def test_every_page_failing_fails_the_run(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher(failures={hit.url: "Timed out" for hit in HITS}),
        llm=FakeLLMProvider([]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.FAILED
    assert "no usable sources" in (run.error or "")


# ── Failure state 3: the model returned an invalid structure ─────────────


async def test_invalid_model_output_is_repaired_once(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher(
            {hit.url: UAE_PAGE for hit in HITS},
        ),
        llm=FakeLLMProvider(["I could not do that", EXTRACTION, BRIEF]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.COMPLETED
    assert len(run.signals) >= 1


async def test_failed_repair_fails_the_run_with_the_spec_message(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher({hit.url: UAE_PAGE for hit in HITS}),
        llm=FakeLLMProvider(["nonsense", "still nonsense"]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.FAILED
    assert run.error is not None
    assert "One automatic repair attempt failed" in run.error


async def test_unreachable_model_fails_cleanly(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher({hit.url: UAE_PAGE for hit in HITS}),
        llm=FakeLLMProvider(fail_with=LLMUnavailableError("connection refused")),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.FAILED
    assert "ollama serve" in (run.error or "")
    # A failed run is still saved, so the user sees why it failed.
    assert repository.get_run(run.run_id) is not None


# ── Evidence validation inside the pipeline ──────────────────────────────


async def test_hallucinated_signals_never_reach_the_reviewer(
    repository: Repository, settings: Settings, account_id: str
) -> None:
    hallucinated = SignalExtraction(
        signals=[
            AccountSignal(
                signal_type=SignalCategory.FUNDING,
                statement="UrbanCart raised a 200 million dollar Series D led by Sequoia.",
                classification=SignalClassification.VERIFIED_FACT,
                source_ids=["S1"],
                confidence=Confidence.HIGH,
            ),
            AccountSignal(
                signal_type=SignalCategory.EXPANSION,
                statement="UrbanCart cites a source that does not exist.",
                classification=SignalClassification.VERIFIED_FACT,
                source_ids=["S99"],
                confidence=Confidence.HIGH,
            ),
        ]
    )
    service = ResearchService(
        repository=repository,
        search=FixtureSearchProvider(default_hits=HITS[:1]),
        fetcher=FixturePageFetcher({HITS[0].url: UAE_PAGE}),
        llm=FakeLLMProvider([hallucinated, BRIEF]),
        settings=settings,
    )
    run = await service.research_account(account_id, PARAMS)

    assert run.status is RunStatus.COMPLETED
    assert run.signals == []
    assert any("removed by evidence validation" in w for w in run.warnings)
