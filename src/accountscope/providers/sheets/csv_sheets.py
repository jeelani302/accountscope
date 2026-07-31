"""CSV-backed sheets provider.

Serves three purposes: the app is fully usable on a fresh clone before anyone
sets up Google credentials, the test suite gets a real implementation instead
of a mock, and the spec's "fallback when Google authentication is unavailable"
is something you can actually run.

Files live in ``CSV_SHEETS_DIR`` and mirror the worksheet names exactly.
"""

from __future__ import annotations

import csv
from pathlib import Path

import anyio

from accountscope.errors import SheetsUnavailableError
from accountscope.models.account import AccountInput, account_id_for
from accountscope.providers.sheets.base import (
    ACCOUNTS_HEADERS,
    RESULTS_HEADERS,
    SOURCES_HEADERS,
    PublishPayload,
    SheetsProvider,
    parse_account_rows,
)

_SAMPLE_ACCOUNTS: list[list[str]] = [
    # Real, public e-commerce brands: invented names return nothing from a live
    # web search, which would make the very first demo look broken.
    ["", "Allbirds", "allbirds.com", "VP Operations", "Global", "Aman", "pending", ""],
    ["", "Warby Parker", "warbyparker.com", "Head of Logistics", "US", "Sara", "pending", ""],
    ["", "Gymshark", "gymshark.com", "Head of Supply Chain", "UK", "Aman", "pending", ""],
    ["", "Lenskart", "lenskart.com", "COO", "India", "Sara", "pending", ""],
    ["", "boAt", "boat-lifestyle.com", "Head of Logistics", "India", "Aman", "pending", ""],
]


class CsvSheetsProvider(SheetsProvider):
    name = "csv"

    def __init__(self, directory: Path | str, *, seed_sample_accounts: bool = True) -> None:
        self.directory = Path(directory)
        self.seed_sample_accounts = seed_sample_accounts

    @property
    def accounts_path(self) -> Path:
        return self.directory / "accounts.csv"

    @property
    def results_path(self) -> Path:
        return self.directory / "research_results.csv"

    @property
    def sources_path(self) -> Path:
        return self.directory / "sources.csv"

    def ensure_files(self) -> None:
        """Create the three files with headers, seeding a starter account list once."""
        self.directory.mkdir(parents=True, exist_ok=True)

        if not self.accounts_path.exists():
            rows = _SAMPLE_ACCOUNTS if self.seed_sample_accounts else []
            self._write_rows(self.accounts_path, ACCOUNTS_HEADERS, rows)
        for path, headers in (
            (self.results_path, RESULTS_HEADERS),
            (self.sources_path, SOURCES_HEADERS),
        ):
            if not path.exists():
                self._write_rows(path, headers, [])

    @staticmethod
    def _write_rows(path: Path, headers: list[str], rows: list[list[str]]) -> None:
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(rows)

    @staticmethod
    def _read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
        if not path.exists():
            return [], []
        with path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        if not rows:
            return [], []
        return rows[0], rows[1:]

    # ── Reads ────────────────────────────────────────────────────────────

    def _read_accounts_sync(self) -> list[AccountInput]:
        self.ensure_files()
        _, rows = self._read_rows(self.accounts_path)
        return parse_account_rows(rows)

    async def read_accounts(self) -> list[AccountInput]:
        return await anyio.to_thread.run_sync(self._read_accounts_sync)

    def _append_account_sync(self, account: AccountInput) -> bool:
        self.ensure_files()
        _, rows = self._read_rows(self.accounts_path)

        target = account_id_for(account.company_domain)
        for row in rows:
            padded = row + [""] * (len(ACCOUNTS_HEADERS) - len(row))
            if padded[2] and account_id_for(padded[2]) == target:
                return False  # already listed; never duplicate a company

        rows.append(
            [
                "",
                account.company_name,
                account.company_domain,
                account.target_persona,
                account.region or "",
                account.owner or "",
                "pending",
                "",
            ]
        )
        self._write_rows(self.accounts_path, ACCOUNTS_HEADERS, rows)
        return True

    async def append_account(self, account: AccountInput) -> bool:
        try:
            return await anyio.to_thread.run_sync(self._append_account_sync, account)
        except OSError as exc:
            raise SheetsUnavailableError(f"Could not write CSV sheets: {exc}") from exc

    # ── Writes ───────────────────────────────────────────────────────────

    def _publish_sync(self, payload: PublishPayload) -> None:
        self.ensure_files()
        account_id = payload.result.account_id

        # Results: one row per account, replaced in place.
        _, result_rows = self._read_rows(self.results_path)
        kept = [row for row in result_rows if not row or row[0] != account_id]
        kept.append(payload.result.as_row())
        self._write_rows(self.results_path, RESULTS_HEADERS, kept)

        # Sources: this account's rows are replaced wholesale so a re-publish
        # after an edit never leaves stale evidence behind.
        _, source_rows = self._read_rows(self.sources_path)
        kept_sources = [row for row in source_rows if not row or row[0] != account_id]
        kept_sources.extend(source.as_row() for source in payload.sources)
        self._write_rows(self.sources_path, SOURCES_HEADERS, kept_sources)

        # Accounts: update status and timestamp for the published account.
        _, account_rows = self._read_rows(self.accounts_path)
        for row in account_rows:
            while len(row) < len(ACCOUNTS_HEADERS):
                row.append("")
            if row[0] == account_id or account_id_for(row[2]) == account_id:
                row[6] = payload.status_update.research_status
                row[7] = payload.status_update.last_researched
        self._write_rows(self.accounts_path, ACCOUNTS_HEADERS, account_rows)

    async def publish(self, payload: PublishPayload) -> None:
        try:
            await anyio.to_thread.run_sync(self._publish_sync, payload)
        except OSError as exc:
            raise SheetsUnavailableError(f"Could not write CSV sheets: {exc}") from exc

    async def health(self) -> tuple[bool, str]:
        try:
            self.ensure_files()
        except OSError as exc:
            return False, f"CSV directory not writable: {exc}"
        return True, f"CSV sheets at {self.directory}"
