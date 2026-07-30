"""Signals: the atomic unit of account research.

Two models on purpose:

* :class:`AccountSignal` is exactly what the LLM is asked to emit. Its JSON
  schema is handed to Ollama as a decoding constraint, so it stays minimal —
  every extra field is another thing a 14B model can hallucinate.
* :class:`StoredSignal` adds identity and human-review state, which are owned
  by the application and must never be writable by the model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SignalCategory(StrEnum):
    HIRING = "hiring"
    EXPANSION = "expansion"
    SHIPPING_CHANGE = "shipping_change"
    RETURNS_CHANGE = "returns_change"
    TECHNOLOGY_CHANGE = "technology_change"
    FUNDING = "funding"

    @property
    def label(self) -> str:
        return {
            SignalCategory.HIRING: "Hiring",
            SignalCategory.EXPANSION: "Geographic expansion",
            SignalCategory.SHIPPING_CHANGE: "Shipping changes",
            SignalCategory.RETURNS_CHANGE: "Returns changes",
            SignalCategory.TECHNOLOGY_CHANGE: "Technology changes",
            SignalCategory.FUNDING: "Funding",
        }[self]


class SignalClassification(StrEnum):
    """The distinction the whole product is built around."""

    VERIFIED_FACT = "verified_fact"
    INFERENCE = "inference"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def rank(self) -> int:
        return {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}[self]

    @classmethod
    def from_rank(cls, rank: int) -> Confidence:
        return [cls.LOW, cls.MEDIUM, cls.HIGH][max(0, min(rank, 2))]


class ReviewStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EDITED = "edited"
    REJECTED = "rejected"

    @property
    def is_publishable(self) -> bool:
        """Only human-blessed signals ever reach the sales team's sheet."""
        return self in (ReviewStatus.APPROVED, ReviewStatus.EDITED)


class AccountSignal(BaseModel):
    """One researched claim about an account, as emitted by the model."""

    model_config = ConfigDict(extra="ignore")

    signal_type: SignalCategory
    statement: str = Field(min_length=10, max_length=400)
    classification: SignalClassification
    source_ids: list[str] = Field(default_factory=list)
    confidence: Confidence

    @field_validator("statement")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("source_ids")
    @classmethod
    def _dedupe(cls, value: list[str]) -> list[str]:
        seen: dict[str, None] = {}
        for item in value:
            if cleaned := item.strip():
                seen[cleaned] = None
        return list(seen)


class SignalExtraction(BaseModel):
    """Wrapper handed to the LLM as the response schema.

    A JSON-schema root of ``object`` is far more reliable for constrained
    decoding than a bare array, so the list is nested under one key.
    """

    signals: list[AccountSignal] = Field(default_factory=list)


class StoredSignal(AccountSignal):
    """A signal after validation, with identity and review state attached."""

    signal_id: str
    run_id: str
    review_status: ReviewStatus = ReviewStatus.PENDING
    edited_statement: str | None = None
    reviewer_note: str | None = None
    validation_notes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reviewed_at: datetime | None = None

    @property
    def final_statement(self) -> str:
        """What gets published: the human's wording wins over the model's."""
        return self.edited_statement or self.statement

    @property
    def is_publishable(self) -> bool:
        return self.review_status.is_publishable
