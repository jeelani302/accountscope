"""The evidence validator, tested rule by rule."""

from __future__ import annotations

from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    SignalCategory,
    SignalClassification,
)
from accountscope.models.source import SourceRecord
from accountscope.services.evidence import (
    missing_categories,
    overlap_ratio,
    validate_signals,
)

UAE_TEXT = (
    "UrbanCart announced that it has begun shipping to the United Arab Emirates, "
    "its first market in the Middle East. Orders will be fulfilled from a new "
    "regional partner warehouse located in Dubai."
)


def _source(source_id: str = "S1", url: str = "https://news.example.com/uae") -> SourceRecord:
    return SourceRecord(
        source_id=source_id, title="UrbanCart expands", url=url, extracted_text=UAE_TEXT
    )


def _signal(**overrides: object) -> AccountSignal:
    defaults: dict[str, object] = {
        "signal_type": SignalCategory.EXPANSION,
        "statement": "UrbanCart has begun shipping to the United Arab Emirates.",
        "classification": SignalClassification.VERIFIED_FACT,
        "source_ids": ["S1"],
        "confidence": Confidence.MEDIUM,
    }
    return AccountSignal.model_validate(defaults | overrides)


def test_overlap_ignores_stopwords() -> None:
    # Only function words in common — no real support.
    assert overlap_ratio("The company is in the business of it", UAE_TEXT) == 0.0


def test_overlap_survives_a_change_of_tense() -> None:
    # The source says "shipping"; a paraphrase saying "ships" is still supported.
    assert overlap_ratio("UrbanCart ships to the United Arab Emirates", UAE_TEXT) == 1.0
    assert overlap_ratio("UrbanCart shipped to the United Arab Emirates", UAE_TEXT) == 1.0


def test_a_supported_signal_is_kept_intact() -> None:
    outcome = validate_signals([_signal()], [_source()], run_id="run-1")

    assert len(outcome.kept) == 1
    kept = outcome.kept[0]
    assert kept.classification is SignalClassification.VERIFIED_FACT
    assert kept.validation_notes == []
    assert kept.signal_id.startswith("sig_")
    assert kept.run_id == "run-1"


def test_a_signal_citing_an_unknown_source_is_dropped() -> None:
    outcome = validate_signals([_signal(source_ids=["S99"])], [_source()], run_id="run-1")

    assert outcome.kept == []
    assert "does not exist" in outcome.dropped[0].reason


def test_an_unsupported_claim_is_dropped_entirely() -> None:
    fabricated = _signal(
        statement="UrbanCart raised a 200 million dollar Series D led by Sequoia Capital."
    )
    outcome = validate_signals([fabricated], [_source()], run_id="run-1")

    assert outcome.kept == []
    assert "Not supported" in outcome.dropped[0].reason


def test_a_weakly_supported_fact_is_demoted_to_an_inference() -> None:
    # Roughly half of this wording is in the source; the rest is interpretation.
    partly = _signal(
        statement=(
            "UrbanCart began shipping to the United Arab Emirates, which will increase "
            "customs workload"
        ),
        confidence=Confidence.HIGH,
    )
    outcome = validate_signals([partly], [_source()], run_id="run-1")

    assert len(outcome.kept) == 1
    kept = outcome.kept[0]
    assert kept.classification is SignalClassification.INFERENCE
    assert kept.confidence is not Confidence.HIGH
    assert any("Reclassified" in note for note in kept.validation_notes)


def test_high_confidence_requires_two_domains() -> None:
    single = validate_signals([_signal(confidence=Confidence.HIGH)], [_source()], run_id="r")
    assert single.kept[0].confidence is Confidence.MEDIUM
    assert any("capped at medium" in n for n in single.kept[0].validation_notes)

    corroborated = validate_signals(
        [_signal(confidence=Confidence.HIGH, source_ids=["S1", "S2"])],
        [_source(), _source("S2", "https://other-site.org/uae")],
        run_id="r",
    )
    assert corroborated.kept[0].confidence is Confidence.HIGH


def test_two_sources_on_one_domain_do_not_corroborate() -> None:
    outcome = validate_signals(
        [_signal(confidence=Confidence.HIGH, source_ids=["S1", "S2"])],
        [_source(), _source("S2", "https://news.example.com/other-article")],
        run_id="r",
    )
    assert outcome.kept[0].confidence is Confidence.MEDIUM


def test_signals_outside_the_requested_categories_are_removed() -> None:
    outcome = validate_signals(
        [_signal(signal_type=SignalCategory.FUNDING)],
        [_source()],
        run_id="r",
        requested_categories=[SignalCategory.EXPANSION],
    )
    assert outcome.kept == []
    assert "Outside the requested" in outcome.dropped[0].reason


def test_duplicate_claims_collapse_to_the_strongest() -> None:
    weak = _signal(confidence=Confidence.LOW)
    strong = _signal(confidence=Confidence.HIGH, source_ids=["S1", "S2"])
    sources = [_source(), _source("S2", "https://other-site.org/uae")]

    outcome = validate_signals([weak, strong], sources, run_id="r")

    assert len(outcome.kept) == 1
    assert outcome.kept[0].confidence is Confidence.HIGH
    assert "Superseded" in outcome.dropped[0].reason


def test_unknown_source_ids_are_stripped_from_a_kept_signal() -> None:
    outcome = validate_signals([_signal(source_ids=["S1", "S42"])], [_source()], run_id="r")
    assert outcome.kept[0].source_ids == ["S1"]


def test_missing_categories_reports_what_produced_nothing() -> None:
    outcome = validate_signals([_signal()], [_source()], run_id="r")
    missing = missing_categories(
        [SignalCategory.EXPANSION, SignalCategory.HIRING], outcome.kept
    )
    assert missing == [SignalCategory.HIRING]
