"""Domain models. Pydantic everywhere, so bad data fails at the boundary."""

from accountscope.models.account import (
    Account,
    AccountInput,
    ResearchStatus,
    account_id_for,
    normalize_domain,
)
from accountscope.models.brief import AccountBrief, BriefDraft, compute_overall_confidence
from accountscope.models.run import (
    DEFAULT_CATEGORIES,
    ResearchRequest,
    ResearchRun,
    RunStatus,
    StageTimings,
)
from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    ReviewStatus,
    SignalCategory,
    SignalClassification,
    SignalExtraction,
    StoredSignal,
)
from accountscope.models.source import (
    FetchStatus,
    SearchHit,
    SourceRecord,
    SourceType,
    classify_source,
)

__all__ = [
    "DEFAULT_CATEGORIES",
    "Account",
    "AccountBrief",
    "AccountInput",
    "AccountSignal",
    "BriefDraft",
    "Confidence",
    "FetchStatus",
    "ResearchRequest",
    "ResearchRun",
    "ResearchStatus",
    "ReviewStatus",
    "RunStatus",
    "SearchHit",
    "SignalCategory",
    "SignalClassification",
    "SignalExtraction",
    "SourceRecord",
    "SourceType",
    "StageTimings",
    "StoredSignal",
    "account_id_for",
    "classify_source",
    "compute_overall_confidence",
    "normalize_domain",
]
