"""Model-level invariants: normalization, publishability, confidence derivation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from accountscope.models.account import AccountInput, normalize_domain
from accountscope.models.brief import compute_overall_confidence
from accountscope.models.run import ResearchRequest
from accountscope.models.signal import (
    Confidence,
    ReviewStatus,
    SignalCategory,
    SignalClassification,
    StoredSignal,
)
from accountscope.models.source import FetchStatus, SourceRecord, SourceType, classify_source


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.UrbanCart.com/about?x=1", "urbancart.com"),
        ("HTTP://stylehub.com", "stylehub.com"),
        ("  freshbox.com/  ", "freshbox.com"),
        ("shop.example.co.uk", "shop.example.co.uk"),
    ],
)
def test_domain_normalization(raw: str, expected: str) -> None:
    assert normalize_domain(raw) == expected


def test_account_rejects_a_non_domain() -> None:
    with pytest.raises(ValidationError):
        AccountInput(company_name="Bad", company_domain="not a domain at all")


def test_account_normalizes_on_construction() -> None:
    account = AccountInput(
        company_name="  Urban   Cart ",
        company_domain="https://www.urbancart.com/careers",
    )
    assert account.company_name == "Urban Cart"
    assert account.company_domain == "urbancart.com"


def _signal(**overrides: object) -> StoredSignal:
    defaults = {
        "signal_id": "sig-1",
        "run_id": "run-1",
        "signal_type": SignalCategory.EXPANSION,
        "statement": "Company launched shipping to the UAE.",
        "classification": SignalClassification.VERIFIED_FACT,
        "source_ids": ["s1"],
        "confidence": Confidence.HIGH,
    }
    return StoredSignal.model_validate(defaults | overrides)


def test_only_approved_and_edited_signals_are_publishable() -> None:
    assert not _signal().is_publishable  # pending by default
    assert _signal(review_status=ReviewStatus.APPROVED).is_publishable
    assert _signal(review_status=ReviewStatus.EDITED).is_publishable
    assert not _signal(review_status=ReviewStatus.REJECTED).is_publishable


def test_edited_statement_wins_when_publishing() -> None:
    signal = _signal(review_status=ReviewStatus.EDITED, edited_statement="Corrected wording.")
    assert signal.final_statement == "Corrected wording."
    assert _signal().final_statement == "Company launched shipping to the UAE."


def test_signal_source_ids_are_deduplicated() -> None:
    assert _signal(source_ids=["s1", " s1 ", "s2", ""]).source_ids == ["s1", "s2"]


def test_overall_confidence_requires_corroboration() -> None:
    verified = [_signal(signal_id=f"s{i}") for i in range(2)]
    inference = _signal(classification=SignalClassification.INFERENCE)

    assert compute_overall_confidence(verified, distinct_domains=2) is Confidence.HIGH
    # Two facts from a single domain is one source repeating itself.
    assert compute_overall_confidence(verified, distinct_domains=1) is Confidence.MEDIUM
    assert compute_overall_confidence([inference], distinct_domains=1) is Confidence.LOW
    assert compute_overall_confidence([], distinct_domains=0) is Confidence.LOW


def test_usability_follows_fetch_status() -> None:
    full = SourceRecord(
        source_id="s2", title="t", url="https://a.com", extracted_text="word " * 60
    )
    failed = SourceRecord(
        source_id="s3",
        title="t",
        url="https://a.com",
        extracted_text="word " * 60,
        fetch_status=FetchStatus.FAILED,
    )
    assert full.is_usable
    assert not failed.is_usable


def test_a_source_stays_usable_when_its_text_is_not_loaded() -> None:
    """List views omit page text; that must not make sources look unfetched.

    The fetcher rejects thin pages up front, so an OK status already means the
    text passed the bar — see test_thin_pages_are_not_treated_as_evidence.
    """
    listed = SourceRecord(source_id="s1", title="t", url="https://a.com", extracted_text="")
    assert listed.is_usable
    assert listed.word_count == 0


def test_source_classification_labels_first_party_content() -> None:
    def kind(url: str) -> SourceType:
        return classify_source(url, "urbancart.com")

    assert kind("https://urbancart.com/blog") is SourceType.COMPANY_SITE
    assert kind("https://careers.urbancart.com") is SourceType.COMPANY_SITE
    assert kind("https://linkedin.com/jobs/x") is SourceType.JOB_BOARD
    assert kind("https://techcrunch.com/x") is SourceType.NEWS
    # A lookalike domain must not be mistaken for the company's own site.
    assert kind("https://noturbancart.com") is SourceType.OTHER


def test_dedupe_key_ignores_category_order_but_not_content() -> None:
    a = ResearchRequest(signal_categories=[SignalCategory.HIRING, SignalCategory.EXPANSION])
    b = ResearchRequest(signal_categories=[SignalCategory.EXPANSION, SignalCategory.HIRING])
    c = ResearchRequest(signal_categories=[SignalCategory.HIRING])

    assert a.dedupe_key("acct") == b.dedupe_key("acct")
    assert a.dedupe_key("acct") != c.dedupe_key("acct")
    assert a.dedupe_key("acct") != a.dedupe_key("other")
