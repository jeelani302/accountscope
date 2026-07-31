"""Sheets contract and the exact row shapes written back.

Three worksheets rather than one JSON blob in a cell: a salesperson has to be
able to filter, sort and read this without a viewer, and sources need one row
each so a link is clickable.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field

from accountscope.logging import get_logger
from accountscope.models.account import AccountInput

logger = get_logger(__name__)

ACCOUNTS_SHEET = "Accounts"
RESULTS_SHEET = "Research Results"
SOURCES_SHEET = "Sources"

ACCOUNTS_HEADERS = [
    "Account ID",
    "Company Name",
    "Domain",
    "Target Persona",
    "Region",
    "Owner",
    "Research Status",
    "Last Researched",
]

RESULTS_HEADERS = [
    "Account ID",
    "Company Summary",
    "Strongest Signal",
    "Operational Implication",
    "Recommended Angle",
    "Discovery Questions",
    "Confidence",
    "Review Status",
]

SOURCES_HEADERS = [
    "Account ID",
    "Signal ID",
    "Source Title",
    "Source URL",
    "Evidence Text",
    "Classification",
    "Confidence",
    "Retrieved At",
]


def parse_account_rows(rows: list[list[str]]) -> list[AccountInput]:
    """Turn raw Accounts rows into validated accounts, skipping unusable ones.

    Shared by both sheet providers. One malformed row must never abort an
    import — the sales team's sheet is hand-maintained and will contain blanks,
    notes and half-finished entries.
    """
    accounts: list[AccountInput] = []

    for index, row in enumerate(rows, start=2):  # +1 for 1-based rows, +1 for the header
        padded = list(row) + [""] * (len(ACCOUNTS_HEADERS) - len(row))
        if not padded[1].strip() or not padded[2].strip():
            continue
        try:
            accounts.append(
                AccountInput(
                    sheet_row_id=padded[0].strip() or str(index),
                    company_name=padded[1],
                    company_domain=padded[2],
                    target_persona=padded[3],
                    region=padded[4] or None,
                    owner=padded[5] or None,
                )
            )
        except ValueError as exc:
            logger.warning("sheet_row_skipped", extra={"row": index, "reason": str(exc)[:200]})

    return accounts


class ResearchResultRow(BaseModel):
    """One row of the Research Results worksheet, keyed by Account ID."""

    account_id: str
    company_summary: str = ""
    strongest_signal: str = ""
    operational_implication: str = ""
    recommended_angle: str = ""
    discovery_questions: str = ""
    confidence: str = ""
    review_status: str = ""

    def as_row(self) -> list[str]:
        return [
            self.account_id,
            self.company_summary,
            self.strongest_signal,
            self.operational_implication,
            self.recommended_angle,
            self.discovery_questions,
            self.confidence,
            self.review_status,
        ]


class SourceRow(BaseModel):
    account_id: str
    signal_id: str = ""
    source_title: str = ""
    source_url: str = ""
    evidence_text: str = ""
    classification: str = ""
    confidence: str = ""
    retrieved_at: str = ""

    def as_row(self) -> list[str]:
        return [
            self.account_id,
            self.signal_id,
            self.source_title,
            self.source_url,
            self.evidence_text,
            self.classification,
            self.confidence,
            self.retrieved_at,
        ]


class AccountStatusUpdate(BaseModel):
    account_id: str
    research_status: str
    last_researched: str = ""


class PublishPayload(BaseModel):
    """Everything one publish writes, so the provider can do it in one pass."""

    result: ResearchResultRow
    sources: list[SourceRow] = Field(default_factory=list)
    status_update: AccountStatusUpdate


class SheetsProvider(Protocol):
    name: str

    async def read_accounts(self) -> list[AccountInput]: ...

    async def append_account(self, account: AccountInput) -> bool:
        """Add one account to the Accounts worksheet.

        Returns whether a row was written; ``False`` means the domain is already
        listed. Keeping the sheet authoritative matters: an account added from
        the dashboard should survive the next import, and should show up in the
        sales team's own spreadsheet rather than only in this tool's database.
        """
        ...

    async def publish(self, payload: PublishPayload) -> None:
        """Upsert the result row, replace that account's source rows, update status."""
        ...

    async def health(self) -> tuple[bool, str]: ...
