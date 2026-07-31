"""Repository behaviour: idempotent import, atomic run persistence, audit trail."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from accountscope.db.repository import Repository, account_id_for
from accountscope.models.account import AccountInput, ResearchStatus
from accountscope.models.brief import AccountBrief
from accountscope.models.run import ResearchRequest, ResearchRun, RunStatus, StageTimings
from accountscope.models.signal import (
    Confidence,
    ReviewStatus,
    SignalCategory,
    SignalClassification,
    StoredSignal,
)
from accountscope.models.source import SearchHit, SourceRecord


def _run(account_id: str, run_id: str = "run-1", **overrides: object) -> ResearchRun:
    defaults: dict[str, object] = {
        "run_id": run_id,
        "account_id": account_id,
        "request_id": "req-1",
        "status": RunStatus.COMPLETED,
        "dedupe_key": "key-1",
        "model_name": "phi4",
        "params": ResearchRequest(),
        "sources": [
            SourceRecord(
                source_id="s1",
                title="UrbanCart expands to UAE",
                url="https://news.example.com/uae",
                extracted_text="word " * 80,
                query='"UrbanCart" international expansion',
            )
        ],
        "signals": [
            StoredSignal(
                signal_id="sig-1",
                run_id=run_id,
                signal_type=SignalCategory.EXPANSION,
                statement="UrbanCart launched shipping to the UAE.",
                classification=SignalClassification.VERIFIED_FACT,
                source_ids=["s1"],
                confidence=Confidence.HIGH,
            )
        ],
        "brief": AccountBrief(company_summary="An Indian D2C retailer."),
        "warnings": ["1 source could not be fetched."],
        "timings": StageTimings(search_ms=100, total_ms=4200),
        "completed_at": datetime.now(UTC),
    }
    return ResearchRun.model_validate(defaults | overrides)


def test_account_id_is_stable_across_url_forms() -> None:
    assert account_id_for("https://www.UrbanCart.com/x") == account_id_for("urbancart.com")
    assert account_id_for("urbancart.com") == "urbancart-com"


def test_reimporting_an_account_updates_without_losing_research_state(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.set_account_status(
        account.account_id, ResearchStatus.REVIEWED, latest_run_id="run-1"
    )

    renamed = account_input.model_copy(update={"company_name": "UrbanCart India"})
    again = repository.upsert_account(renamed)

    assert again.account_id == account.account_id
    assert again.company_name == "UrbanCart India"
    # The re-import must not wipe out work already done on the account.
    assert again.research_status is ResearchStatus.REVIEWED
    assert again.latest_run_id == "run-1"
    assert len(repository.list_accounts()) == 1


def test_run_round_trips_with_sources_signals_and_brief(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(_run(account.account_id))

    loaded = repository.get_run("run-1")
    assert loaded is not None
    assert loaded.status is RunStatus.COMPLETED
    assert loaded.account is not None and loaded.account.company_name == "UrbanCart"
    assert [s.source_id for s in loaded.sources] == ["s1"]
    assert loaded.sources[0].extracted_text != ""
    assert loaded.signals[0].statement == "UrbanCart launched shipping to the UAE."
    assert loaded.brief is not None and loaded.brief.company_summary == "An Indian D2C retailer."
    assert loaded.warnings == ["1 source could not be fetched."]
    assert loaded.timings.total_ms == 4200


def test_history_listing_omits_page_text(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(_run(account.account_id))

    (listed,) = repository.list_runs()
    assert listed.sources[0].extracted_text == ""
    assert listed.sources[0].url == "https://news.example.com/uae"

    # Regression: dropping the page text must not make the run look sourceless.
    # Run History reported "0 sources used" for every completed run because
    # usability was re-derived from text that the list view never loads.
    assert len(listed.usable_sources) == 1
    assert listed.failed_sources == []


def test_saving_a_run_twice_does_not_duplicate_evidence(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    run = _run(account.account_id)
    repository.save_run(run)
    repository.save_run(run)

    loaded = repository.get_run("run-1")
    assert loaded is not None
    assert len(loaded.sources) == 1
    assert len(loaded.signals) == 1


def test_reusable_run_lookup_respects_the_time_window(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(_run(account.account_id))

    assert repository.find_reusable_run("key-1", within_minutes=10) is not None
    assert repository.find_reusable_run("key-1", within_minutes=0) is None
    assert repository.find_reusable_run("other-key", within_minutes=10) is None


def test_failed_runs_are_never_reused(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(
        _run(account.account_id, status=RunStatus.FAILED, error="model unavailable")
    )
    assert repository.find_reusable_run("key-1", within_minutes=10) is None


def test_stale_runs_fall_outside_the_window(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    old = datetime.now(UTC) - timedelta(hours=3)
    repository.save_run(_run(account.account_id, created_at=old))
    assert repository.find_reusable_run("key-1", within_minutes=10) is None


def test_review_decisions_are_persisted_and_audited(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(_run(account.account_id))

    signal = repository.get_signal("run-1", "sig-1")
    assert signal is not None
    updated = signal.model_copy(
        update={
            "review_status": ReviewStatus.EDITED,
            "edited_statement": "UrbanCart now ships to the UAE.",
            "reviewer_note": "Tightened the wording.",
            "reviewed_at": datetime.now(UTC),
        }
    )
    repository.update_signal_review(updated, from_status=ReviewStatus.PENDING)

    reloaded = repository.get_signal("run-1", "sig-1")
    assert reloaded is not None
    assert reloaded.review_status is ReviewStatus.EDITED
    assert reloaded.final_statement == "UrbanCart now ships to the UAE."
    assert reloaded.reviewed_at is not None
    assert repository.count_review_events("run-1") == 1


def test_publish_state_is_recorded_separately_from_the_run(
    repository: Repository, account_input: AccountInput
) -> None:
    account = repository.upsert_account(account_input)
    repository.save_run(_run(account.account_id))

    repository.mark_publish_failed("run-1", "Google Sheets unavailable")
    failed = repository.get_run("run-1")
    assert failed is not None
    assert failed.publish_error == "Google Sheets unavailable"
    assert not failed.is_published

    repository.mark_published("run-1", datetime.now(UTC))
    published = repository.get_run("run-1")
    assert published is not None
    assert published.is_published
    # Retrying successfully must clear the previous error.
    assert published.publish_error is None


def test_search_cache_round_trip_and_ttl(repository: Repository) -> None:
    hits = [SearchHit(title="UAE launch", url="https://a.com", snippet="...", query="q")]
    repository.put_cached_search("hash-1", "q", hits)

    assert repository.get_cached_search("hash-1", ttl_hours=24) == hits
    assert repository.get_cached_search("hash-1", ttl_hours=0) is None
    assert repository.get_cached_search("missing", ttl_hours=24) is None
