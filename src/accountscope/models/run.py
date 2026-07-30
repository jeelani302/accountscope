"""Research runs: one execution of the pipeline, and its audit trail."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from accountscope.models.account import Account
from accountscope.models.brief import AccountBrief
from accountscope.models.signal import SignalCategory, StoredSignal
from accountscope.models.source import SourceRecord

DEFAULT_CATEGORIES: tuple[SignalCategory, ...] = (
    SignalCategory.HIRING,
    SignalCategory.EXPANSION,
    SignalCategory.SHIPPING_CHANGE,
    SignalCategory.RETURNS_CHANGE,
    SignalCategory.TECHNOLOGY_CHANGE,
)


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ResearchRequest(BaseModel):
    """The structured form the user fills in — deliberately not a free-text prompt."""

    model_config = ConfigDict(extra="forbid")

    signal_categories: list[SignalCategory] = Field(default=list(DEFAULT_CATEGORIES))
    max_sources: int | None = Field(default=None, ge=1, le=25)
    region: str | None = None
    target_persona: str | None = None
    force_refresh: bool = False

    def dedupe_key(self, account_id: str) -> str:
        """Stable hash of the inputs that would change the result."""
        parts = [
            account_id,
            ",".join(sorted(c.value for c in self.signal_categories)),
            str(self.max_sources or ""),
            (self.region or "").lower(),
            (self.target_persona or "").lower(),
        ]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


class StageTimings(BaseModel):
    """Per-stage latency, so Run History can show where the time actually went."""

    search_ms: int = 0
    fetch_ms: int = 0
    extract_ms: int = 0
    brief_ms: int = 0
    total_ms: int = 0


class ResearchRun(BaseModel):
    """Everything produced by one pipeline execution."""

    run_id: str
    account_id: str
    request_id: str
    status: RunStatus = RunStatus.RUNNING
    dedupe_key: str = ""

    account: Account | None = None
    params: ResearchRequest = Field(default_factory=ResearchRequest)

    model_name: str = ""
    sources: list[SourceRecord] = Field(default_factory=list)
    signals: list[StoredSignal] = Field(default_factory=list)
    brief: AccountBrief | None = None

    # Non-fatal problems worth showing the user, e.g. "2 sources could not be fetched".
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None

    timings: StageTimings = Field(default_factory=StageTimings)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None

    # Publishing is a separate operation from research, and may be retried
    # without re-running any of it.
    published_at: datetime | None = None
    publish_error: str | None = None

    # Set when duplicate detection served an existing run instead of doing the
    # work again. Never persisted — it describes this response, not the run.
    was_reused: bool = Field(default=False, exclude=True)

    @property
    def usable_sources(self) -> list[SourceRecord]:
        return [s for s in self.sources if s.is_usable]

    @property
    def failed_sources(self) -> list[SourceRecord]:
        return [s for s in self.sources if not s.is_usable]

    @property
    def pending_signals(self) -> list[StoredSignal]:
        return [s for s in self.signals if s.review_status.value == "pending"]

    @property
    def publishable_signals(self) -> list[StoredSignal]:
        return [s for s in self.signals if s.is_publishable]

    @property
    def is_reviewed(self) -> bool:
        """A human has ruled on every signal."""
        return bool(self.signals) and not self.pending_signals

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    def time_saved_minutes(self, manual_baseline_minutes: int) -> float:
        """Minutes saved versus doing this research by hand — the metric GTM leads ask for."""
        return max(0.0, manual_baseline_minutes - self.timings.total_ms / 60_000)

    def source_by_id(self, source_id: str) -> SourceRecord | None:
        return next((s for s in self.sources if s.source_id == source_id), None)
