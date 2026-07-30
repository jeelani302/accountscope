"""Evidence validation: the non-LLM check that stands between the model and the user.

A language model asked to only state what a source says will still, sometimes,
state something a source does not say. Prompting reduces that; it does not
remove it. So every extracted signal is re-checked here against the retrieved
text, with plain deterministic rules:

1. A signal must cite at least one source that actually exists in this run.
2. Its wording must overlap the cited text enough to be a paraphrase of it.
   Weak overlap downgrades a "verified fact" to an "inference"; no overlap
   drops the signal entirely.
3. "High" confidence requires corroboration from two distinct domains — one
   page repeating itself is not two sources.
4. Signals outside the requested categories, and near-duplicates, are removed.

Every action is recorded so the reviewer can see what was changed and why.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from accountscope.logging import get_logger
from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    SignalCategory,
    SignalClassification,
    StoredSignal,
)
from accountscope.models.source import SourceRecord

logger = get_logger(__name__)

# Below this, the statement is not a paraphrase of the cited text — drop it.
DROP_BELOW_OVERLAP = 0.35
# Below this, it is loosely related — keep it, but only as an inference.
DOWNGRADE_BELOW_OVERLAP = 0.60
# Two statements sharing this much wording within a category are the same claim.
DUPLICATE_OVERLAP = 0.75

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Function words plus a few business filler words. "company" is on the list
# deliberately: nearly every statement contains it, so it inflates every score.
_STOPWORDS = frozenset([
    "a", "an", "the", "and", "or", "but", "if", "then", "than", "that", "this",
    "these", "those", "of", "to", "in", "on", "at", "by", "for", "with", "from",
    "into", "over", "under", "about", "as", "is", "are", "was", "were", "be",
    "been", "being", "has", "have", "had", "do", "does", "did", "will", "would",
    "can", "could", "should", "may", "might", "must", "it", "its", "they",
    "them", "their", "there", "here", "we", "our", "you", "your", "company",
    "companies", "business", "new", "more", "most", "also", "which", "who",
    "whom", "what", "when", "where", "how", "why",
])


def _stem(token: str) -> str:
    """Crude suffix stripping so "ships", "shipping" and "shipped" compare equal.

    A real stemmer would be more accurate, but this runs on both sides of the
    comparison, so all it has to be is consistent. Without it, an accurate
    paraphrase scores low purely on verb tense — and a wrongly dropped signal
    is the most damaging mistake this validator can make.
    """
    for suffix in ("ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) > len(suffix) + 2:
            base = token[: -len(suffix)]
            if len(base) > 2 and base[-1] == base[-2] and base[-1] not in "aeiou":
                base = base[:-1]  # shipp -> ship
            return base
    return token


def _tokens(text: str) -> set[str]:
    """Content words only — stopword overlap would make every claim look supported."""
    return {
        _stem(token)
        for token in _TOKEN_RE.findall(text.lower())
        if len(token) > 2 and token not in _STOPWORDS
    }


def overlap_ratio(statement: str, evidence: str) -> float:
    """Share of the statement's content words that appear in the evidence."""
    statement_tokens = _tokens(statement)
    if not statement_tokens:
        return 0.0
    return len(statement_tokens & _tokens(evidence)) / len(statement_tokens)


@dataclass
class DroppedSignal:
    signal: AccountSignal
    reason: str


@dataclass
class ValidationOutcome:
    kept: list[StoredSignal] = field(default_factory=list)
    dropped: list[DroppedSignal] = field(default_factory=list)

    @property
    def dropped_reasons(self) -> list[str]:
        return [f"{d.reason}: “{d.signal.statement[:80]}…”" for d in self.dropped]


def validate_signals(
    signals: list[AccountSignal],
    sources: list[SourceRecord],
    *,
    run_id: str,
    requested_categories: list[SignalCategory] | None = None,
) -> ValidationOutcome:
    """Check every extracted signal against the evidence that was actually retrieved."""
    outcome = ValidationOutcome()
    by_id = {source.source_id: source for source in sources}
    allowed = set(requested_categories) if requested_categories else None

    for signal in signals:
        if allowed is not None and signal.signal_type not in allowed:
            outcome.dropped.append(DroppedSignal(signal, "Outside the requested categories"))
            continue

        known_ids = [sid for sid in signal.source_ids if sid in by_id]
        if not known_ids:
            outcome.dropped.append(
                DroppedSignal(signal, "Cited a source that does not exist in this run")
            )
            continue

        cited = [by_id[sid] for sid in known_ids]
        evidence = "\n".join(f"{s.title}\n{s.snippet}\n{s.extracted_text}" for s in cited)
        ratio = overlap_ratio(signal.statement, evidence)

        if ratio < DROP_BELOW_OVERLAP:
            outcome.dropped.append(
                DroppedSignal(signal, f"Not supported by its sources (overlap {ratio:.0%})")
            )
            continue

        notes: list[str] = []
        classification = signal.classification
        confidence = signal.confidence

        if (
            classification is SignalClassification.VERIFIED_FACT
            and ratio < DOWNGRADE_BELOW_OVERLAP
        ):
            classification = SignalClassification.INFERENCE
            confidence = Confidence.from_rank(min(confidence.rank, Confidence.MEDIUM.rank))
            notes.append(
                f"Reclassified as an inference: only {ratio:.0%} of the wording appears "
                "in the cited sources."
            )

        distinct_domains = {source.domain for source in cited}
        if confidence is Confidence.HIGH and len(distinct_domains) < 2:
            confidence = Confidence.MEDIUM
            notes.append("Confidence capped at medium: only one source domain supports this.")

        if duplicate := _find_duplicate(outcome.kept, signal):
            if confidence.rank <= duplicate.confidence.rank:
                outcome.dropped.append(
                    DroppedSignal(signal, "Duplicate of a stronger signal already kept")
                )
                continue
            outcome.kept.remove(duplicate)
            outcome.dropped.append(
                DroppedSignal(duplicate, "Superseded by a higher-confidence duplicate")
            )

        outcome.kept.append(
            StoredSignal(
                signal_id=f"sig_{uuid.uuid4().hex[:10]}",
                run_id=run_id,
                signal_type=signal.signal_type,
                statement=signal.statement,
                classification=classification,
                source_ids=known_ids,
                confidence=confidence,
                validation_notes=notes,
            )
        )

    logger.info(
        "evidence_validated",
        extra={
            "run_id": run_id,
            "extracted": len(signals),
            "kept": len(outcome.kept),
            "dropped": len(outcome.dropped),
        },
    )
    return outcome


def _find_duplicate(kept: list[StoredSignal], candidate: AccountSignal) -> StoredSignal | None:
    """A near-identical claim in the same category is the same claim."""
    candidate_tokens = _tokens(candidate.statement)
    if not candidate_tokens:
        return None

    for existing in kept:
        if existing.signal_type is not candidate.signal_type:
            continue
        existing_tokens = _tokens(existing.statement)
        union = candidate_tokens | existing_tokens
        if union and len(candidate_tokens & existing_tokens) / len(union) >= DUPLICATE_OVERLAP:
            return existing
    return None


def missing_categories(
    requested: list[SignalCategory], kept: list[StoredSignal]
) -> list[SignalCategory]:
    """Categories the user asked about where nothing survived validation."""
    found = {signal.signal_type for signal in kept}
    return [category for category in requested if category not in found]
