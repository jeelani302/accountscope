"""Request and response bodies.

Kept separate from the domain models so the wire format can stay stable while
internals move, and so responses never leak fields the UI has no business
seeing (full page text, for instance).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from accountscope.models.account import Account, validate_domain
from accountscope.models.run import ResearchRun
from accountscope.models.signal import Confidence, ReviewStatus, SignalCategory, StoredSignal
from accountscope.models.source import SourceRecord

MAX_EVIDENCE_PREVIEW = 400


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: str | None = None
    request_id: str | None = None


class AccountResponse(BaseModel):
    account_id: str
    company_name: str
    company_domain: str
    target_persona: str
    region: str | None
    owner: str | None
    research_status: str
    last_researched_at: datetime | None
    latest_run_id: str | None

    @classmethod
    def from_domain(cls, account: Account) -> AccountResponse:
        return cls(
            account_id=account.account_id,
            company_name=account.company_name,
            company_domain=account.company_domain,
            target_persona=account.target_persona,
            region=account.region,
            owner=account.owner,
            research_status=account.research_status.value,
            last_researched_at=account.last_researched_at,
            latest_run_id=account.latest_run_id,
        )


class AddAccountBody(BaseModel):
    """A new account typed in by a user rather than imported from a sheet."""

    company_name: str = Field(min_length=1, max_length=200)
    company_domain: str = Field(
        min_length=3,
        max_length=253,
        description="Bare domain or full URL; it is normalized and validated.",
    )
    target_persona: str = Field(default="", max_length=200)
    region: str | None = Field(default=None, max_length=100)
    owner: str | None = Field(default=None, max_length=120)

    @field_validator("company_domain")
    @classmethod
    def _check_domain(cls, value: str) -> str:
        # Validated here, on the request model, so a typo comes back as a 422
        # with a readable message instead of a 500 from inside the handler.
        return validate_domain(value)


class ImportResponse(BaseModel):
    imported: int
    provider: str
    accounts: list[AccountResponse]


class ResearchRequestBody(BaseModel):
    signal_categories: list[SignalCategory] | None = None
    max_sources: int | None = Field(default=None, ge=1, le=25)
    region: str | None = None
    target_persona: str | None = None
    force_refresh: bool = False


class SourceResponse(BaseModel):
    source_id: str
    title: str
    url: str
    domain: str
    source_type: str
    retrieved_at: datetime
    fetch_status: str
    fetch_error: str | None
    evidence_preview: str

    @classmethod
    def from_domain(cls, source: SourceRecord) -> SourceResponse:
        return cls(
            source_id=source.source_id,
            title=source.title,
            url=source.url,
            domain=source.domain,
            source_type=source.source_type.value,
            retrieved_at=source.retrieved_at,
            fetch_status=source.fetch_status.value,
            fetch_error=source.fetch_error,
            # A preview, not the page: responses stay small and readable.
            evidence_preview=source.extracted_text[:MAX_EVIDENCE_PREVIEW],
        )


class SignalResponse(BaseModel):
    signal_id: str
    signal_type: str
    signal_label: str
    statement: str
    final_statement: str
    classification: str
    confidence: str
    source_ids: list[str]
    review_status: str
    edited_statement: str | None
    reviewer_note: str | None
    validation_notes: list[str]

    @classmethod
    def from_domain(cls, signal: StoredSignal) -> SignalResponse:
        return cls(
            signal_id=signal.signal_id,
            signal_type=signal.signal_type.value,
            signal_label=signal.signal_type.label,
            statement=signal.statement,
            final_statement=signal.final_statement,
            classification=signal.classification.value,
            confidence=signal.confidence.value,
            source_ids=signal.source_ids,
            review_status=signal.review_status.value,
            edited_statement=signal.edited_statement,
            reviewer_note=signal.reviewer_note,
            validation_notes=signal.validation_notes,
        )


class BriefResponse(BaseModel):
    company_summary: str
    possible_operational_implications: list[str]
    recommended_conversation_angle: str
    discovery_questions: list[str]
    research_gaps: list[str]
    overall_confidence: Confidence


class TimingsResponse(BaseModel):
    search_ms: int
    fetch_ms: int
    extract_ms: int
    brief_ms: int
    total_ms: int


class RunResponse(BaseModel):
    run_id: str
    account_id: str
    account: AccountResponse | None
    request_id: str
    status: str
    model_name: str
    signal_categories: list[str]
    sources: list[SourceResponse]
    signals: list[SignalResponse]
    brief: BriefResponse | None
    warnings: list[str]
    error: str | None
    timings: TimingsResponse
    created_at: datetime
    completed_at: datetime | None
    published_at: datetime | None
    publish_error: str | None
    was_reused: bool
    source_count: int
    failed_source_count: int
    pending_signal_count: int
    approved_signal_count: int
    is_reviewed: bool
    is_published: bool
    time_saved_minutes: float

    @classmethod
    def from_domain(cls, run: ResearchRun, *, manual_baseline_minutes: int = 25) -> RunResponse:
        brief = run.brief
        return cls(
            run_id=run.run_id,
            account_id=run.account_id,
            account=AccountResponse.from_domain(run.account) if run.account else None,
            request_id=run.request_id,
            status=run.status.value,
            model_name=run.model_name,
            signal_categories=[c.value for c in run.params.signal_categories],
            sources=[SourceResponse.from_domain(s) for s in run.sources],
            signals=[SignalResponse.from_domain(s) for s in run.signals],
            brief=(
                BriefResponse(
                    company_summary=brief.company_summary,
                    possible_operational_implications=brief.possible_operational_implications,
                    recommended_conversation_angle=brief.recommended_conversation_angle,
                    discovery_questions=brief.discovery_questions,
                    research_gaps=brief.research_gaps,
                    overall_confidence=brief.overall_confidence,
                )
                if brief
                else None
            ),
            warnings=run.warnings,
            error=run.error,
            timings=TimingsResponse(**run.timings.model_dump()),
            created_at=run.created_at,
            completed_at=run.completed_at,
            published_at=run.published_at,
            publish_error=run.publish_error,
            was_reused=run.was_reused,
            source_count=len(run.usable_sources),
            failed_source_count=len(run.failed_sources),
            pending_signal_count=len(run.pending_signals),
            approved_signal_count=len(run.publishable_signals),
            is_reviewed=run.is_reviewed,
            is_published=run.is_published,
            time_saved_minutes=round(run.time_saved_minutes(manual_baseline_minutes), 1),
        )


class ReviewRequestBody(BaseModel):
    decision: ReviewStatus
    edited_statement: str | None = Field(default=None, max_length=400)
    note: str | None = Field(default=None, max_length=500)


class IntegrationStatus(BaseModel):
    name: str
    healthy: bool
    detail: str
    required: bool


class IntegrationsResponse(BaseModel):
    ready: bool
    integrations: list[IntegrationStatus]
