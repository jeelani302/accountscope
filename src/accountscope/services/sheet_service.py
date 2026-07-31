"""Importing accounts from, and publishing approved research to, the sheet.

Publishing is a separate operation from research on purpose. If the sheet is
unreachable, the research run is already saved locally and publishing can be
retried on its own — the expensive work is never repeated because of an
integration outage.
"""

from __future__ import annotations

from datetime import UTC, datetime

from accountscope.config import Settings
from accountscope.db.repository import Repository
from accountscope.errors import (
    NothingToPublishError,
    RunNotFoundError,
    SheetsUnavailableError,
)
from accountscope.logging import get_logger
from accountscope.models.account import Account, AccountInput, ResearchStatus
from accountscope.models.run import ResearchRun
from accountscope.models.signal import SignalClassification, StoredSignal
from accountscope.providers.sheets.base import (
    AccountStatusUpdate,
    PublishPayload,
    ResearchResultRow,
    SheetsProvider,
    SourceRow,
)

logger = get_logger(__name__)

MAX_EVIDENCE_CHARS = 500


class SheetService:
    def __init__(
        self,
        *,
        repository: Repository,
        sheets: SheetsProvider,
        settings: Settings,
    ) -> None:
        self.repository = repository
        self.sheets = sheets
        self.settings = settings

    async def import_accounts(self) -> list[Account]:
        """Read the Accounts worksheet into the local queue, idempotently."""
        rows = await self.sheets.read_accounts()
        imported = [self.repository.upsert_account(row) for row in rows]
        logger.info(
            "accounts_imported",
            extra={"provider": self.sheets.name, "count": len(imported)},
        )
        return imported

    async def add_account(self, account: AccountInput) -> Account:
        """Add one account to the queue and to the sheet behind it.

        The local queue is what research runs against, so it is written first
        and unconditionally. Writing the sheet is best-effort: a Sheets outage
        should not stop someone adding an account, and the row can be added
        later — so the failure is logged rather than raised, matching how
        publishing keeps research and the sheet independent.
        """
        stored = self.repository.upsert_account(account)

        try:
            appended = await self.sheets.append_account(account)
        except SheetsUnavailableError as exc:
            logger.warning(
                "account_not_written_to_sheet",
                extra={"account_id": stored.account_id, "error": exc.detail[:200]},
            )
        else:
            logger.info(
                "account_added",
                extra={
                    "account_id": stored.account_id,
                    "provider": self.sheets.name,
                    "written_to_sheet": appended,
                },
            )
        return stored

    async def publish_research(self, run_id: str) -> ResearchRun:
        """Write the approved parts of a run back to the sheet.

        Raises :class:`SheetsUnavailableError` on an integration failure, leaving
        the run untouched and retryable.
        """
        run = self.repository.get_run(run_id)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")

        approved = run.publishable_signals
        if not approved:
            raise NothingToPublishError(
                f"Run {run_id} has no approved signals ({len(run.signals)} total)"
            )

        payload = self._build_payload(run, approved)

        try:
            await self.sheets.publish(payload)
        except SheetsUnavailableError as exc:
            self.repository.mark_publish_failed(run_id, exc.user_message)
            logger.error(
                "publish_failed", extra={"run_id": run_id, "error": exc.detail[:300]}
            )
            raise

        published_at = datetime.now(UTC)
        self.repository.mark_published(run_id, published_at)
        self.repository.set_account_status(
            run.account_id, ResearchStatus.PUBLISHED, last_researched_at=published_at
        )
        logger.info(
            "research_published",
            extra={
                "run_id": run_id,
                "account_id": run.account_id,
                "signals_published": len(approved),
                "signals_withheld": len(run.signals) - len(approved),
            },
        )

        refreshed = self.repository.get_run(run_id)
        return refreshed if refreshed is not None else run

    def _build_payload(
        self, run: ResearchRun, approved: list[StoredSignal]
    ) -> PublishPayload:
        brief = run.brief
        account_id = run.account_id

        facts = [
            s for s in approved if s.classification is SignalClassification.VERIFIED_FACT
        ]
        strongest = max(
            facts or approved, key=lambda s: s.confidence.rank, default=None
        )

        result = ResearchResultRow(
            account_id=account_id,
            company_summary=brief.company_summary if brief else "",
            strongest_signal=strongest.final_statement if strongest else "",
            operational_implication=(
                "; ".join(brief.possible_operational_implications) if brief else ""
            ),
            recommended_angle=brief.recommended_conversation_angle if brief else "",
            discovery_questions=(
                " | ".join(brief.discovery_questions) if brief else ""
            ),
            confidence=brief.overall_confidence.value if brief else "",
            review_status=f"{len(approved)} of {len(run.signals)} signals approved",
        )

        # One row per (signal, source) pair, so each link is clickable in the sheet.
        source_rows: list[SourceRow] = []
        for signal in approved:
            for source_id in signal.source_ids:
                source = run.source_by_id(source_id)
                if source is None:
                    continue
                source_rows.append(
                    SourceRow(
                        account_id=account_id,
                        signal_id=signal.signal_id,
                        source_title=source.title,
                        source_url=source.url,
                        evidence_text=signal.final_statement[:MAX_EVIDENCE_CHARS],
                        classification=signal.classification.value,
                        confidence=signal.confidence.value,
                        retrieved_at=source.retrieved_at.strftime("%Y-%m-%d %H:%M"),
                    )
                )

        return PublishPayload(
            result=result,
            sources=source_rows,
            status_update=AccountStatusUpdate(
                account_id=account_id,
                research_status=ResearchStatus.PUBLISHED.value,
                last_researched=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
            ),
        )
