"""Review and publishing — including the invariant the product rests on:
nothing reaches the sheet that a human did not approve.
"""

from __future__ import annotations

import pytest

from accountscope.config import Settings
from accountscope.db.repository import Repository
from accountscope.errors import (
    InvalidReviewTransitionError,
    NothingToPublishError,
    RunNotFoundError,
    SheetsUnavailableError,
    SignalNotFoundError,
)
from accountscope.models.account import AccountInput, ResearchStatus
from accountscope.models.brief import AccountBrief
from accountscope.models.run import ResearchRun, RunStatus
from accountscope.models.signal import (
    Confidence,
    ReviewStatus,
    SignalCategory,
    SignalClassification,
    StoredSignal,
)
from accountscope.models.source import SourceRecord
from accountscope.providers.sheets.base import PublishPayload, SheetsProvider
from accountscope.providers.sheets.csv_sheets import CsvSheetsProvider
from accountscope.services.review_service import ReviewService
from accountscope.services.sheet_service import SheetService


class BrokenSheetsProvider(SheetsProvider):
    """Stands in for Google Sheets being unreachable at publish time."""

    name = "broken"

    def __init__(self) -> None:
        self.publish_attempts = 0

    async def read_accounts(self) -> list[AccountInput]:
        raise SheetsUnavailableError("Sheets API unreachable")

    async def publish(self, payload: PublishPayload) -> None:
        self.publish_attempts += 1
        raise SheetsUnavailableError("Sheets API unreachable")

    async def append_account(self, account: AccountInput) -> bool:
        raise SheetsUnavailableError("Sheets API unreachable")

    async def health(self) -> tuple[bool, str]:
        return False, "unreachable"


def _signal(signal_id: str, run_id: str, statement: str, **overrides: object) -> StoredSignal:
    defaults: dict[str, object] = {
        "signal_id": signal_id,
        "run_id": run_id,
        "signal_type": SignalCategory.EXPANSION,
        "statement": statement,
        "classification": SignalClassification.VERIFIED_FACT,
        "source_ids": ["S1"],
        "confidence": Confidence.HIGH,
    }
    return StoredSignal.model_validate(defaults | overrides)


@pytest.fixture
def run(repository: Repository, account_input: AccountInput) -> ResearchRun:
    account = repository.upsert_account(account_input)
    run = ResearchRun(
        run_id="run-1",
        account_id=account.account_id,
        request_id="req-1",
        status=RunStatus.COMPLETED,
        account=account,
        model_name="phi4",
        sources=[
            SourceRecord(
                source_id="S1",
                title="UrbanCart expands to the UAE",
                url="https://news.example.com/uae",
                extracted_text="word " * 80,
            )
        ],
        signals=[
            _signal("sig-1", "run-1", "UrbanCart launched shipping to the UAE."),
            _signal(
                "sig-2",
                "run-1",
                "UrbanCart is hiring logistics staff in Bengaluru.",
                signal_type=SignalCategory.HIRING,
            ),
            _signal(
                "sig-3",
                "run-1",
                "UrbanCart may be replatforming its storefront.",
                classification=SignalClassification.INFERENCE,
                confidence=Confidence.LOW,
            ),
        ],
        brief=AccountBrief(
            company_summary="An Indian D2C retailer expanding cross-border.",
            possible_operational_implications=["More customs complexity."],
            recommended_conversation_angle="Shipment visibility across markets.",
            discovery_questions=["How do you track UAE orders?", "Who owns returns?"],
            overall_confidence=Confidence.HIGH,
        ),
    )
    repository.save_run(run)
    return run


@pytest.fixture
def review(repository: Repository) -> ReviewService:
    return ReviewService(repository)


@pytest.fixture
def sheets(tmp_path_factory: pytest.TempPathFactory) -> CsvSheetsProvider:
    return CsvSheetsProvider(tmp_path_factory.mktemp("sheets"), seed_sample_accounts=False)


@pytest.fixture
def publisher(
    repository: Repository, sheets: CsvSheetsProvider, settings: Settings
) -> SheetService:
    return SheetService(repository=repository, sheets=sheets, settings=settings)


# ── Review ───────────────────────────────────────────────────────────────


def test_approving_a_signal_records_the_decision(
    review: ReviewService, run: ResearchRun, repository: Repository
) -> None:
    updated = review.review_signal("run-1", "sig-1", decision=ReviewStatus.APPROVED)

    assert updated.review_status is ReviewStatus.APPROVED
    assert updated.is_publishable
    assert repository.count_review_events("run-1") == 1


def test_editing_replaces_the_wording_but_keeps_the_original(
    review: ReviewService, run: ResearchRun, repository: Repository
) -> None:
    updated = review.review_signal(
        "run-1",
        "sig-1",
        decision=ReviewStatus.EDITED,
        edited_statement="UrbanCart now ships to the UAE from a Dubai warehouse.",
        note="Added the fulfilment detail.",
    )

    assert updated.final_statement == "UrbanCart now ships to the UAE from a Dubai warehouse."
    # The model's original wording is preserved for the audit trail.
    assert updated.statement == "UrbanCart launched shipping to the UAE."
    assert updated.reviewer_note == "Added the fulfilment detail."

    stored = repository.get_signal("run-1", "sig-1")
    assert stored is not None and stored.review_status is ReviewStatus.EDITED


def test_an_edit_without_replacement_text_is_rejected(
    review: ReviewService, run: ResearchRun
) -> None:
    with pytest.raises(InvalidReviewTransitionError):
        review.review_signal("run-1", "sig-1", decision=ReviewStatus.EDITED)
    with pytest.raises(InvalidReviewTransitionError):
        review.review_signal(
            "run-1", "sig-1", decision=ReviewStatus.EDITED, edited_statement="   "
        )


def test_a_signal_cannot_be_returned_to_pending(
    review: ReviewService, run: ResearchRun
) -> None:
    with pytest.raises(InvalidReviewTransitionError):
        review.review_signal("run-1", "sig-1", decision=ReviewStatus.PENDING)


def test_rejecting_after_editing_discards_the_edit(
    review: ReviewService, run: ResearchRun
) -> None:
    review.review_signal(
        "run-1", "sig-1", decision=ReviewStatus.EDITED, edited_statement="Some correction."
    )
    rejected = review.review_signal("run-1", "sig-1", decision=ReviewStatus.REJECTED)

    assert rejected.edited_statement is None
    assert not rejected.is_publishable


def test_review_decisions_accumulate_in_the_audit_log(
    review: ReviewService, run: ResearchRun, repository: Repository
) -> None:
    review.review_signal("run-1", "sig-1", decision=ReviewStatus.APPROVED)
    review.review_signal("run-1", "sig-1", decision=ReviewStatus.REJECTED)
    assert repository.count_review_events("run-1") == 2


def test_account_moves_to_reviewed_only_once_nothing_is_pending(
    review: ReviewService, run: ResearchRun, repository: Repository
) -> None:
    review.review_signal("run-1", "sig-1", decision=ReviewStatus.APPROVED)
    account = repository.get_account(run.account_id)
    assert account is not None and account.research_status is not ResearchStatus.REVIEWED

    review.review_signal("run-1", "sig-2", decision=ReviewStatus.APPROVED)
    review.review_signal("run-1", "sig-3", decision=ReviewStatus.REJECTED)

    account = repository.get_account(run.account_id)
    assert account is not None and account.research_status is ResearchStatus.REVIEWED


def test_bulk_approval_covers_only_pending_signals(
    review: ReviewService, run: ResearchRun
) -> None:
    review.review_signal("run-1", "sig-3", decision=ReviewStatus.REJECTED)
    assert review.approve_all("run-1") == 2

    reviewed = review.get_run("run-1")
    assert len(reviewed.publishable_signals) == 2
    assert reviewed.is_reviewed


def test_unknown_ids_raise_typed_errors(review: ReviewService, run: ResearchRun) -> None:
    with pytest.raises(RunNotFoundError):
        review.review_signal("nope", "sig-1", decision=ReviewStatus.APPROVED)
    with pytest.raises(SignalNotFoundError):
        review.review_signal("run-1", "nope", decision=ReviewStatus.APPROVED)


# ── Publishing ───────────────────────────────────────────────────────────


async def test_publishing_writes_only_approved_signals(
    review: ReviewService,
    publisher: SheetService,
    sheets: CsvSheetsProvider,
    run: ResearchRun,
) -> None:
    """The core safety property of the whole application."""
    review.review_signal("run-1", "sig-1", decision=ReviewStatus.APPROVED)
    review.review_signal(
        "run-1",
        "sig-2",
        decision=ReviewStatus.EDITED,
        edited_statement="UrbanCart is hiring a logistics lead in Bengaluru.",
    )
    review.review_signal("run-1", "sig-3", decision=ReviewStatus.REJECTED)

    published = await publisher.publish_research("run-1")

    assert published.is_published
    assert published.publish_error is None

    sources_csv = sheets.sources_path.read_text(encoding="utf-8")
    assert "UrbanCart launched shipping to the UAE." in sources_csv
    assert "UrbanCart is hiring a logistics lead in Bengaluru." in sources_csv
    # The rejected signal must be absent, and so must the pre-edit wording.
    assert "replatforming" not in sources_csv
    assert "hiring logistics staff" not in sources_csv

    results_csv = sheets.results_path.read_text(encoding="utf-8")
    assert "2 of 3 signals approved" in results_csv


async def test_publishing_without_approval_is_refused(
    publisher: SheetService, run: ResearchRun, sheets: CsvSheetsProvider
) -> None:
    with pytest.raises(NothingToPublishError):
        await publisher.publish_research("run-1")

    sheets.ensure_files()
    assert "run-1" not in sheets.results_path.read_text(encoding="utf-8")


async def test_publishing_marks_the_account_published(
    review: ReviewService, publisher: SheetService, run: ResearchRun, repository: Repository
) -> None:
    review.approve_all("run-1")
    await publisher.publish_research("run-1")

    account = repository.get_account(run.account_id)
    assert account is not None and account.research_status is ResearchStatus.PUBLISHED


async def test_a_sheets_outage_leaves_the_run_intact_and_retryable(
    review: ReviewService,
    repository: Repository,
    settings: Settings,
    sheets: CsvSheetsProvider,
    run: ResearchRun,
) -> None:
    """The spec's most important failure case: research survives a publish failure."""
    review.approve_all("run-1")
    broken = BrokenSheetsProvider()
    failing = SheetService(repository=repository, sheets=broken, settings=settings)

    with pytest.raises(SheetsUnavailableError):
        await failing.publish_research("run-1")

    stored = repository.get_run("run-1")
    assert stored is not None
    assert not stored.is_published
    assert stored.publish_error is not None
    assert "Retry publishing without rerunning research" in stored.publish_error
    # The research itself is untouched — signals and brief are still there.
    assert len(stored.signals) == 3
    assert stored.brief is not None

    # Retrying against a working sheet succeeds without re-running research.
    working = SheetService(repository=repository, sheets=sheets, settings=settings)
    published = await working.publish_research("run-1")
    assert published.is_published
    assert published.publish_error is None


async def test_republishing_after_an_edit_replaces_the_earlier_rows(
    review: ReviewService,
    publisher: SheetService,
    sheets: CsvSheetsProvider,
    run: ResearchRun,
) -> None:
    review.review_signal("run-1", "sig-1", decision=ReviewStatus.APPROVED)
    await publisher.publish_research("run-1")

    review.review_signal(
        "run-1",
        "sig-1",
        decision=ReviewStatus.EDITED,
        edited_statement="Corrected: UrbanCart ships to the UAE.",
    )
    await publisher.publish_research("run-1")

    sources_csv = sheets.sources_path.read_text(encoding="utf-8")
    assert "Corrected: UrbanCart ships to the UAE." in sources_csv
    assert "UrbanCart launched shipping to the UAE." not in sources_csv


async def test_publishing_an_unknown_run_is_a_typed_error(publisher: SheetService) -> None:
    with pytest.raises(RunNotFoundError):
        await publisher.publish_research("does-not-exist")


async def test_importing_accounts_is_idempotent(
    repository: Repository, settings: Settings, tmp_path_factory: pytest.TempPathFactory
) -> None:
    provider = CsvSheetsProvider(tmp_path_factory.mktemp("import"))
    service = SheetService(repository=repository, sheets=provider, settings=settings)

    first = await service.import_accounts()
    second = await service.import_accounts()

    assert len(first) == len(second) == 5
    assert len(repository.list_accounts()) == 5


# ── Adding accounts ──────────────────────────────────────────────────────


async def test_adding_an_account_writes_the_queue_and_the_sheet(
    repository: Repository, settings: Settings, tmp_path_factory: pytest.TempPathFactory
) -> None:
    provider = CsvSheetsProvider(tmp_path_factory.mktemp("add"), seed_sample_accounts=False)
    service = SheetService(repository=repository, sheets=provider, settings=settings)

    added = await service.add_account(
        AccountInput(
            company_name="Zara",
            company_domain="https://www.zara.com/",
            target_persona="Head of Logistics",
            region="Spain",
        )
    )

    assert added.account_id == "zara-com"
    assert added.company_domain == "zara.com"  # normalized on the way in
    assert added.research_status is ResearchStatus.PENDING
    assert [a.company_name for a in repository.list_accounts()] == ["Zara"]

    # The sheet is the source of truth, so the row must survive a re-import.
    assert "zara.com" in provider.accounts_path.read_text(encoding="utf-8")
    reimported = await service.import_accounts()
    assert [a.company_name for a in reimported] == ["Zara"]


async def test_adding_the_same_domain_twice_does_not_duplicate_it(
    repository: Repository, settings: Settings, tmp_path_factory: pytest.TempPathFactory
) -> None:
    provider = CsvSheetsProvider(tmp_path_factory.mktemp("dupe"), seed_sample_accounts=False)
    service = SheetService(repository=repository, sheets=provider, settings=settings)

    await service.add_account(AccountInput(company_name="Zara", company_domain="zara.com"))
    again = await service.add_account(
        AccountInput(company_name="Zara Home", company_domain="https://zara.com/home")
    )

    assert again.company_name == "Zara Home"  # updated, not duplicated
    assert len(repository.list_accounts()) == 1
    rows = provider.accounts_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(rows) == 2  # header plus one account


async def test_adding_an_account_survives_a_sheets_outage(
    repository: Repository, settings: Settings
) -> None:
    """A sheet failure must not stop someone adding an account to the queue."""
    service = SheetService(
        repository=repository, sheets=BrokenSheetsProvider(), settings=settings
    )

    added = await service.add_account(
        AccountInput(company_name="Zara", company_domain="zara.com")
    )

    assert added.account_id == "zara-com"
    assert len(repository.list_accounts()) == 1
