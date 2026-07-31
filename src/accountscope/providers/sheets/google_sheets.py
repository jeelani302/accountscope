"""Google Sheets through a service account.

Service account rather than OAuth: there is no user to send through a consent
screen, and a background job should not depend on someone's refresh token. The
credentials file stays outside the repository and is referenced by path.

Worksheets are created on demand with the correct headers, so pointing the app
at an empty spreadsheet is enough to get started. Every gspread call is wrapped
so an outage surfaces as :class:`SheetsUnavailableError` — the error the publish
flow knows how to retry.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import anyio
import gspread
from google.auth.exceptions import GoogleAuthError
from google.oauth2.service_account import Credentials
from gspread.exceptions import APIError, GSpreadException, SpreadsheetNotFound, WorksheetNotFound
from gspread.utils import ValueInputOption

from accountscope.errors import SheetsUnavailableError
from accountscope.logging import get_logger
from accountscope.models.account import AccountInput, account_id_for
from accountscope.providers.sheets.base import (
    ACCOUNTS_HEADERS,
    ACCOUNTS_SHEET,
    RESULTS_HEADERS,
    RESULTS_SHEET,
    SOURCES_HEADERS,
    SOURCES_SHEET,
    PublishPayload,
    SheetsProvider,
    parse_account_rows,
)

logger = get_logger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]


class GoogleSheetsProvider(SheetsProvider):
    name = "google"

    def __init__(self, *, credentials_path: Path | str, spreadsheet_id: str) -> None:
        self.credentials_path = Path(credentials_path)
        self.spreadsheet_id = spreadsheet_id
        self._spreadsheet: gspread.Spreadsheet | None = None

    # ── Connection ───────────────────────────────────────────────────────

    def _open(self) -> gspread.Spreadsheet:
        """Open the spreadsheet, reusing the connection across calls."""
        if self._spreadsheet is not None:
            return self._spreadsheet

        if not self.spreadsheet_id:
            raise SheetsUnavailableError(
                "GOOGLE_SPREADSHEET_ID is not set",
                user_message="No Google spreadsheet is configured. See SETUP.md.",
            )
        if not self.credentials_path.is_file():
            raise SheetsUnavailableError(
                f"Credentials file not found at {self.credentials_path}",
                user_message=(
                    f"Google credentials were not found at {self.credentials_path}. "
                    "See SETUP.md for the one-time setup."
                ),
            )

        try:
            credentials = Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                str(self.credentials_path), scopes=SCOPES
            )
            client = gspread.authorize(credentials)
            self._spreadsheet = client.open_by_key(self.spreadsheet_id)
        except GoogleAuthError as exc:
            raise SheetsUnavailableError(
                f"Google authentication failed: {exc}",
                user_message=(
                    "Google rejected the service account credentials. "
                    "Check that the JSON key is valid and the Sheets API is enabled."
                ),
            ) from exc
        except SpreadsheetNotFound as exc:
            raise SheetsUnavailableError(
                f"Spreadsheet {self.spreadsheet_id} not found",
                user_message=(
                    "That spreadsheet was not found. Share it with the service "
                    "account's client_email as an Editor, then try again."
                ),
            ) from exc
        except APIError as exc:
            raise SheetsUnavailableError(f"Google Sheets API error: {exc}") from exc

        return self._spreadsheet

    def _worksheet(self, title: str, headers: list[str]) -> gspread.Worksheet:
        """Fetch a worksheet, creating it with headers if it does not exist yet."""
        spreadsheet = self._open()
        try:
            worksheet = spreadsheet.worksheet(title)
        except WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(
                title=title, rows=200, cols=max(len(headers), 8)
            )
            worksheet.update(range_name="A1", values=[headers])
            logger.info("worksheet_created", extra={"worksheet": title})
            return worksheet

        if not worksheet.row_values(1):
            worksheet.update(range_name="A1", values=[headers])
        return worksheet

    # ── Reads ────────────────────────────────────────────────────────────

    def _read_accounts_sync(self) -> list[AccountInput]:
        worksheet = self._worksheet(ACCOUNTS_SHEET, ACCOUNTS_HEADERS)
        return parse_account_rows(worksheet.get_all_values()[1:])  # drop the header row

    async def read_accounts(self) -> list[AccountInput]:
        return await anyio.to_thread.run_sync(self._guard(self._read_accounts_sync))

    def _append_account_sync(self, account: AccountInput) -> bool:
        worksheet = self._worksheet(ACCOUNTS_SHEET, ACCOUNTS_HEADERS)
        target = account_id_for(account.company_domain)

        for row in worksheet.get_all_values()[1:]:
            padded = list(row) + [""] * (len(ACCOUNTS_HEADERS) - len(row))
            if padded[2] and account_id_for(padded[2]) == target:
                return False

        worksheet.append_row(
            [
                "",
                account.company_name,
                account.company_domain,
                account.target_persona,
                account.region or "",
                account.owner or "",
                "pending",
                "",
            ],
            value_input_option=ValueInputOption.raw,
        )
        return True

    async def append_account(self, account: AccountInput) -> bool:
        return await anyio.to_thread.run_sync(
            self._guard(self._append_account_sync), account
        )

    # ── Writes ───────────────────────────────────────────────────────────

    def _publish_sync(self, payload: PublishPayload) -> None:
        account_id = payload.result.account_id

        results = self._worksheet(RESULTS_SHEET, RESULTS_HEADERS)
        self._upsert_row(results, account_id, payload.result.as_row())

        sources = self._worksheet(SOURCES_SHEET, SOURCES_HEADERS)
        self._replace_rows(sources, account_id, [s.as_row() for s in payload.sources])

        self._update_account_status(payload)

    @staticmethod
    def _upsert_row(
        worksheet: gspread.Worksheet, key: str, row: list[str]
    ) -> None:
        """Replace the row whose first column matches ``key``, or append it."""
        keys = worksheet.col_values(1)
        if key in keys[1:]:
            row_number = keys.index(key) + 1
            worksheet.update(range_name=f"A{row_number}", values=[row])
        else:
            worksheet.append_row(row, value_input_option=ValueInputOption.raw)

    @staticmethod
    def _replace_rows(
        worksheet: gspread.Worksheet, key: str, rows: list[list[str]]
    ) -> None:
        """Drop every row for this account, then append the current ones.

        Rewriting the whole sheet in one update is both faster than deleting
        row by row and safe against the index shifting under us mid-delete.
        """
        existing = worksheet.get_all_values()
        header = existing[0] if existing else []
        kept = [row for row in existing[1:] if not row or row[0] != key]

        worksheet.clear()
        worksheet.update(range_name="A1", values=[header, *kept, *rows])

    def _update_account_status(self, payload: PublishPayload) -> None:
        worksheet = self._worksheet(ACCOUNTS_SHEET, ACCOUNTS_HEADERS)

        for index, row in enumerate(worksheet.get_all_values()[1:], start=2):
            padded = list(row) + [""] * (len(ACCOUNTS_HEADERS) - len(row))
            matches_id = padded[0] == payload.status_update.account_id
            matches_domain = (
                bool(padded[2]) and account_id_for(padded[2]) == payload.status_update.account_id
            )
            if matches_id or matches_domain:
                worksheet.update(
                    range_name=f"G{index}:H{index}",
                    values=[
                        [
                            payload.status_update.research_status,
                            payload.status_update.last_researched,
                        ]
                    ],
                )
                return

    async def publish(self, payload: PublishPayload) -> None:
        await anyio.to_thread.run_sync(self._guard(self._publish_sync), payload)

    # ── Health ───────────────────────────────────────────────────────────

    async def health(self) -> tuple[bool, str]:
        def check() -> tuple[bool, str]:
            spreadsheet = self._open()
            return True, f"Connected to '{spreadsheet.title}'"

        try:
            return await anyio.to_thread.run_sync(check)
        except SheetsUnavailableError as exc:
            return False, exc.user_message
        except (GSpreadException, OSError) as exc:
            return False, f"{type(exc).__name__}: {exc}"[:200]

    @staticmethod
    def _guard[**P, R](func: Callable[P, R]) -> Callable[P, R]:
        """Translate gspread and network failures into a retryable domain error."""

        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return func(*args, **kwargs)
            except SheetsUnavailableError:
                raise  # already carries a user-facing message
            except (GSpreadException, OSError, GoogleAuthError) as exc:
                raise SheetsUnavailableError(
                    f"Google Sheets is unavailable: {type(exc).__name__}: {exc}"
                ) from exc

        return wrapper
