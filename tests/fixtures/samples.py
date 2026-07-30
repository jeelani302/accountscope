"""Recorded sample data shared by the integration tests.

Standing in for one real research run: two pages, the signals a model should
extract from them, and the brief it should write. Because they are recorded
rather than generated, the whole suite is deterministic and offline.
"""

from __future__ import annotations

from accountscope.models.brief import BriefDraft
from accountscope.models.signal import (
    AccountSignal,
    Confidence,
    SignalCategory,
    SignalClassification,
    SignalExtraction,
)
from accountscope.models.source import SearchHit

UAE_PAGE = (
    "UrbanCart announced today that it has begun shipping to the United Arab "
    "Emirates, its first market in the Middle East. Orders will be fulfilled from "
    "a new regional partner warehouse located in Dubai. The retailer said "
    "cross-border delivery times should fall to three days. " * 4
)

HIRING_PAGE = (
    "UrbanCart is hiring a Senior Logistics Manager based in Bengaluru to own "
    "carrier relationships and returns operations across India. The role reports "
    "to the Head of Supply Chain and focuses on reverse logistics. " * 4
)

HITS = [
    SearchHit(title="UrbanCart expands to the UAE", url="https://news.example.com/uae"),
    SearchHit(title="Senior Logistics Manager", url="https://jobs.example.org/urbancart"),
]

PAGES = {HITS[0].url: UAE_PAGE, HITS[1].url: HIRING_PAGE}

EXTRACTION = SignalExtraction(
    signals=[
        AccountSignal(
            signal_type=SignalCategory.EXPANSION,
            statement=(
                "UrbanCart has begun shipping to the United Arab Emirates, fulfilled "
                "from a partner warehouse in Dubai."
            ),
            classification=SignalClassification.VERIFIED_FACT,
            source_ids=["S1"],
            confidence=Confidence.HIGH,
        ),
        AccountSignal(
            signal_type=SignalCategory.HIRING,
            statement=(
                "UrbanCart is hiring a Senior Logistics Manager in Bengaluru to own "
                "carrier relationships and returns operations."
            ),
            classification=SignalClassification.VERIFIED_FACT,
            source_ids=["S2"],
            confidence=Confidence.MEDIUM,
        ),
    ]
)

BRIEF = BriefDraft(
    company_summary="UrbanCart is an Indian direct-to-consumer retailer now selling cross-border.",
    possible_operational_implications=[
        "Cross-border shipments to the Middle East add customs and carrier complexity."
    ],
    recommended_conversation_angle="Shipment visibility across newly added markets.",
    discovery_questions=[
        "How are you handling delivery tracking for UAE orders today?",
        "Who owns returns for cross-border shipments?",
    ],
    research_gaps=["The current carrier or 3PL stack could not be verified."],
)
