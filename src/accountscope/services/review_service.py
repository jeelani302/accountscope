"""Human review of extracted signals.

The gate the whole product exists for: nothing the model produced reaches the
sales team's sheet until a person has approved it. Every decision is recorded
in an append-only audit table, including the reviewer's replacement wording.
"""

from __future__ import annotations

from datetime import UTC, datetime

from accountscope.db.repository import Repository
from accountscope.errors import (
    InvalidReviewTransitionError,
    RunNotFoundError,
    SignalNotFoundError,
)
from accountscope.logging import get_logger
from accountscope.models.account import ResearchStatus
from accountscope.models.run import ResearchRun
from accountscope.models.signal import ReviewStatus, StoredSignal

logger = get_logger(__name__)


class ReviewService:
    def __init__(self, repository: Repository) -> None:
        self.repository = repository

    def review_signal(
        self,
        run_id: str,
        signal_id: str,
        *,
        decision: ReviewStatus,
        edited_statement: str | None = None,
        note: str | None = None,
    ) -> StoredSignal:
        """Record a decision on one signal and return its new state."""
        run = self.repository.get_run(run_id, include_text=False)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")

        signal = self.repository.get_signal(run_id, signal_id)
        if signal is None:
            raise SignalNotFoundError(f"No signal {signal_id!r} in run {run_id!r}")

        if decision is ReviewStatus.PENDING:
            raise InvalidReviewTransitionError(
                "A signal cannot be moved back to pending",
                user_message="A reviewed signal cannot be returned to the pending state.",
            )

        cleaned_edit = (edited_statement or "").strip() or None
        if decision is ReviewStatus.EDITED and not cleaned_edit:
            raise InvalidReviewTransitionError(
                "Edited decisions require replacement text",
                user_message="Provide the corrected wording before saving an edit.",
            )
        if decision is not ReviewStatus.EDITED:
            # Approving or rejecting discards any half-finished edit.
            cleaned_edit = None

        updated = signal.model_copy(
            update={
                "review_status": decision,
                "edited_statement": cleaned_edit,
                "reviewer_note": (note or "").strip() or None,
                "reviewed_at": datetime.now(UTC),
            }
        )
        self.repository.update_signal_review(updated, from_status=signal.review_status)

        self._sync_account_status(run_id, run.account_id)
        logger.info(
            "signal_reviewed",
            extra={
                "run_id": run_id,
                "signal_id": signal_id,
                "from": signal.review_status.value,
                "to": decision.value,
            },
        )
        return updated

    def approve_all(self, run_id: str) -> int:
        """Bulk-approve every pending signal. Returns how many were approved."""
        run = self.repository.get_run(run_id, include_text=False)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")

        approved = 0
        for signal in run.pending_signals:
            self.review_signal(run_id, signal.signal_id, decision=ReviewStatus.APPROVED)
            approved += 1
        return approved

    def get_run(self, run_id: str) -> ResearchRun:
        run = self.repository.get_run(run_id)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")
        return run

    def _sync_account_status(self, run_id: str, account_id: str) -> None:
        """Move the account to 'reviewed' once no signal is still pending."""
        run = self.repository.get_run(run_id, include_text=False)
        if run is None or not run.is_reviewed:
            return
        account = self.repository.get_account(account_id)
        if account and account.research_status is not ResearchStatus.PUBLISHED:
            self.repository.set_account_status(account_id, ResearchStatus.REVIEWED)
