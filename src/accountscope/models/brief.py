"""The account brief handed to a salesperson.

Split in two, for the same reason signals are: :class:`BriefDraft` is the
narrative the model writes, while :class:`AccountBrief` is assembled in code
from *validated* signals. Notably ``overall_confidence`` is computed rather
than generated — a model asked to rate its own confidence will say "high",
so the number is derived from how many independent sources survived validation.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from accountscope.models.signal import (
    Confidence,
    SignalClassification,
    StoredSignal,
)


class BriefDraft(BaseModel):
    """The LLM-authored portion of a brief. Schema kept flat for constrained decoding.

    Every field is required rather than defaulted. Pydantic puts only
    non-defaulted fields in the JSON schema's ``required`` list, and that list
    is what Ollama's constrained decoding enforces — a defaulted field is one
    the model is free to omit, and it will.
    """

    model_config = ConfigDict(extra="ignore")

    company_summary: str = Field(max_length=1200)
    possible_operational_implications: list[str]
    recommended_conversation_angle: str = Field(max_length=600)
    discovery_questions: list[str]
    research_gaps: list[str]

    @field_validator(
        "possible_operational_implications", "discovery_questions", "research_gaps"
    )
    @classmethod
    def _tidy_list(cls, value: list[str]) -> list[str]:
        cleaned = [" ".join(item.split()) for item in value]
        return [item for item in cleaned if item][:6]

    @field_validator("company_summary", "recommended_conversation_angle")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return " ".join(value.split())


class AccountBrief(BriefDraft):
    """A complete brief: model narrative plus the evidence that survived validation.

    The narrative fields regain their defaults here. Strictness belongs on the
    way in from the model; this object is assembled in code and also has to
    deserialize briefs written by earlier versions.
    """

    company_summary: str = Field(default="", max_length=1200)
    possible_operational_implications: list[str] = Field(default_factory=list)
    recommended_conversation_angle: str = Field(default="", max_length=600)
    discovery_questions: list[str] = Field(default_factory=list)
    research_gaps: list[str] = Field(default_factory=list)

    signals: list[StoredSignal] = Field(default_factory=list)
    overall_confidence: Confidence = Confidence.LOW

    @property
    def verified_signals(self) -> list[StoredSignal]:
        return [
            s for s in self.signals if s.classification is SignalClassification.VERIFIED_FACT
        ]

    @property
    def inferences(self) -> list[StoredSignal]:
        return [s for s in self.signals if s.classification is SignalClassification.INFERENCE]

    @property
    def strongest_signal(self) -> StoredSignal | None:
        """Highest-confidence verified fact, falling back to the best inference."""
        pool = self.verified_signals or self.inferences
        if not pool:
            return None
        return max(pool, key=lambda s: s.confidence.rank)


def compute_overall_confidence(
    signals: list[StoredSignal], distinct_domains: int
) -> Confidence:
    """Derive brief confidence from corroboration, not from the model's self-report.

    High requires at least two verified facts backed by two or more distinct
    domains; medium requires one verified fact or broad inference coverage.
    """
    verified = [s for s in signals if s.classification is SignalClassification.VERIFIED_FACT]

    if len(verified) >= 2 and distinct_domains >= 2:
        return Confidence.HIGH
    if verified or (len(signals) >= 3 and distinct_domains >= 2):
        return Confidence.MEDIUM
    return Confidence.LOW
