"""Google Sheets provider, against an in-memory stand-in for gspread.

Nothing here touches Google. The point is to cover the logic the provider owns:
worksheet creation, upsert-vs-append, replacing an account's source rows, status
updates, and the translation of gspread failures into a retryable domain error.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from gspread.exceptions import APIError, SpreadsheetNotFound, WorksheetNotFound

from accountscope.errors import SheetsUnavailableError
from accountscope.providers.sheets.base import (
    ACCOUNTS_HEADERS,
    RESULTS_HEADERS,
    AccountStatusUpdate,
    PublishPayload,
    ResearchResultRow,
    SourceRow,
)
from accountscope.providers.sheets.google_sheets import GoogleSheetsProvider


class FakeWorksheet:
    def __init__(self, title: str, rows: list[list[str]] | None = None) -> None:
        self.title = title
        self.rows = rows or []
        self.cleared = 0

    def get_all_values(self) -> list[list[str]]:
        return [list(row) for row in self.rows]

    def row_values(self, index: int) -> list[str]:
        return list(self.rows[index - 1]) if len(self.rows) >= index else []

    def col_values(self, index: int) -> list[str]:
        return [row[index - 1] if len(row) >= index else "" for row in self.rows]

    def append_row(self, row: list[str], **_: Any) -> None:
        self.rows.append(list(row))

    def clear(self) -> None:
        self.rows = []
        self.cleared += 1

    def update(self, range_name: str = "A1", values: list[list[str]] | None = None) -> None:
        """Enough of the real semantics to be meaningful: write at a row offset."""
        values = values or []
        start = int("".join(ch for ch in range_name.split(":")[0] if ch.isdigit()) or 1)
        while len(self.rows) < start - 1 + len(values):
            self.rows.append([])

        for offset, row in enumerate(values):
            index = start - 1 + offset
            if range_name.startswith("G"):  # a column-ranged status update
                existing = self.rows[index] + [""] * (len(ACCOUNTS_HEADERS) - len(self.rows[index]))
                existing[6:8] = row
                self.rows[index] = existing
            else:
                self.rows[index] = list(row)


class FakeSpreadsheet:
    title = "Test Sheet"

    def __init__(self, worksheets: dict[str, FakeWorksheet] | None = None) -> None:
        self.worksheets = worksheets or {}
        self.created: list[str] = []

    def worksheet(self, title: str) -> FakeWorksheet:
        if title not in self.worksheets:
            raise WorksheetNotFound(title)
        return self.worksheets[title]

    def add_worksheet(self, title: str, rows: int, cols: int) -> FakeWorksheet:
        self.created.append(title)
        self.worksheets[title] = FakeWorksheet(title)
        return self.worksheets[title]


def _provider(spreadsheet: FakeSpreadsheet, tmp_path: Path) -> GoogleSheetsProvider:
    credentials = tmp_path / "service-account.json"
    credentials.write_text("{}", encoding="utf-8")

    provider = GoogleSheetsProvider(credentials_path=credentials, spreadsheet_id="sheet-1")
    provider._spreadsheet = spreadsheet  # type: ignore[assignment]
    return provider


def _payload(account_id: str = "urbancart-com", url: str = "https://a.com") -> PublishPayload:
    return PublishPayload(
        result=ResearchResultRow(
            account_id=account_id, company_summary="Summary", confidence="high"
        ),
        sources=[SourceRow(account_id=account_id, signal_id="sig-1", source_url=url)],
        status_update=AccountStatusUpdate(
            account_id=account_id, research_status="published", last_researched="2026-07-31"
        ),
    )


# ── Configuration failures ───────────────────────────────────────────────


async def test_a_missing_spreadsheet_id_is_a_clear_error(tmp_path: Path) -> None:
    credentials = tmp_path / "sa.json"
    credentials.write_text("{}", encoding="utf-8")
    provider = GoogleSheetsProvider(credentials_path=credentials, spreadsheet_id="")

    healthy, detail = await provider.health()
    assert not healthy
    assert "SETUP.md" in detail


async def test_missing_credentials_point_at_the_setup_guide(tmp_path: Path) -> None:
    provider = GoogleSheetsProvider(
        credentials_path=tmp_path / "absent.json", spreadsheet_id="sheet-1"
    )

    healthy, detail = await provider.health()
    assert not healthy
    assert "not found" in detail.lower()
    assert "SETUP.md" in detail


async def test_health_reports_the_connected_spreadsheet(tmp_path: Path) -> None:
    provider = _provider(FakeSpreadsheet(), tmp_path)
    healthy, detail = await provider.health()

    assert healthy
    assert "Test Sheet" in detail


# ── Reading ──────────────────────────────────────────────────────────────


async def test_reading_creates_the_worksheet_when_it_is_missing(tmp_path: Path) -> None:
    spreadsheet = FakeSpreadsheet()
    accounts = await _provider(spreadsheet, tmp_path).read_accounts()

    assert accounts == []
    assert spreadsheet.created == ["Accounts"]
    # A freshly created worksheet gets the documented headers.
    assert spreadsheet.worksheets["Accounts"].rows[0] == ACCOUNTS_HEADERS


async def test_reading_parses_rows_and_skips_unusable_ones(tmp_path: Path) -> None:
    spreadsheet = FakeSpreadsheet(
        {
            "Accounts": FakeWorksheet(
                "Accounts",
                [
                    ACCOUNTS_HEADERS,
                    ["", "UrbanCart", "urbancart.com", "Head of Logistics", "India", "Aman"],
                    ["", "", "nodomain.com", "COO"],  # no company name
                    ["", "Bad Co", "not a domain", "COO"],  # invalid domain
                    ["", "StyleHub", "https://www.stylehub.com/", "VP Ops"],
                ],
            )
        }
    )
    accounts = await _provider(spreadsheet, tmp_path).read_accounts()

    assert [a.company_name for a in accounts] == ["UrbanCart", "StyleHub"]
    assert accounts[1].company_domain == "stylehub.com"  # normalized on the way in
    assert accounts[0].sheet_row_id == "2"  # mirrors the real sheet row number


# ── Publishing ───────────────────────────────────────────────────────────


async def test_publishing_appends_a_new_result_row(tmp_path: Path) -> None:
    spreadsheet = FakeSpreadsheet()
    await _provider(spreadsheet, tmp_path).publish(_payload())

    results = spreadsheet.worksheets["Research Results"]
    assert results.rows[0] == RESULTS_HEADERS
    assert results.rows[1][0] == "urbancart-com"
    assert results.rows[1][1] == "Summary"


async def test_publishing_twice_updates_the_row_instead_of_duplicating_it(
    tmp_path: Path,
) -> None:
    spreadsheet = FakeSpreadsheet()
    provider = _provider(spreadsheet, tmp_path)

    await provider.publish(_payload())
    await provider.publish(
        PublishPayload(
            result=ResearchResultRow(account_id="urbancart-com", company_summary="Updated"),
            sources=[],
            status_update=AccountStatusUpdate(
                account_id="urbancart-com", research_status="published"
            ),
        )
    )

    results = spreadsheet.worksheets["Research Results"]
    account_rows = [row for row in results.rows[1:] if row and row[0] == "urbancart-com"]
    assert len(account_rows) == 1
    assert account_rows[0][1] == "Updated"


async def test_republishing_replaces_only_that_accounts_source_rows(
    tmp_path: Path,
) -> None:
    spreadsheet = FakeSpreadsheet()
    provider = _provider(spreadsheet, tmp_path)

    await provider.publish(_payload("urbancart-com", "https://old.com"))
    await provider.publish(_payload("stylehub-com", "https://other.com"))
    await provider.publish(_payload("urbancart-com", "https://new.com"))

    urls = [row[3] for row in spreadsheet.worksheets["Sources"].rows[1:] if len(row) > 3]
    assert "https://new.com" in urls
    assert "https://old.com" not in urls  # stale evidence removed
    assert "https://other.com" in urls  # the other account is untouched


async def test_publishing_updates_the_matching_account_status_row(
    tmp_path: Path,
) -> None:
    spreadsheet = FakeSpreadsheet(
        {
            "Accounts": FakeWorksheet(
                "Accounts",
                [
                    ACCOUNTS_HEADERS,
                    ["", "StyleHub", "stylehub.com", "VP Ops", "", "Sara", "pending", ""],
                    ["", "UrbanCart", "urbancart.com", "Head of Logistics", "", "Aman",
                     "pending", ""],
                ],
            )
        }
    )
    await _provider(spreadsheet, tmp_path).publish(_payload())

    rows = spreadsheet.worksheets["Accounts"].rows
    # Matched by domain even though the Account ID column is blank.
    assert rows[2][6] == "published"
    assert rows[2][7] == "2026-07-31"
    assert rows[1][6] == "pending"  # the other account is left alone


# ── Failure translation ──────────────────────────────────────────────────


async def test_an_api_error_becomes_a_retryable_domain_error(tmp_path: Path) -> None:
    class FakeResponse:
        """gspread builds APIError from a requests Response, so mimic one."""

        text = '{"error": {"code": 503, "message": "backend error"}}'
        status_code = 503

        @staticmethod
        def json() -> dict[str, Any]:
            return {"error": {"code": 503, "message": "backend error", "status": "UNAVAILABLE"}}

    class BrokenSpreadsheet(FakeSpreadsheet):
        def worksheet(self, title: str) -> FakeWorksheet:
            raise APIError(FakeResponse())  # type: ignore[arg-type]

    provider = _provider(BrokenSpreadsheet(), tmp_path)

    with pytest.raises(SheetsUnavailableError) as exc_info:
        await provider.publish(_payload())

    # The user-facing message is the one the publish flow knows how to retry.
    assert "Retry publishing without rerunning research" in exc_info.value.user_message


async def test_a_missing_spreadsheet_explains_the_sharing_step(tmp_path: Path) -> None:
    credentials = tmp_path / "sa.json"
    credentials.write_text("{}", encoding="utf-8")
    provider = GoogleSheetsProvider(credentials_path=credentials, spreadsheet_id="missing")

    def raise_not_found(*_: object, **__: object) -> None:
        raise SpreadsheetNotFound("missing")

    provider._open = raise_not_found  # type: ignore[method-assign]

    healthy, detail = await provider.health()
    assert not healthy
    assert "SpreadsheetNotFound" in detail or "not found" in detail.lower()
