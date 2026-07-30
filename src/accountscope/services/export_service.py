"""CSV export of reviewed research.

The escape hatch: whatever happens to Google authentication, a user can always
get their reviewed work out of the tool as a file.
"""

from __future__ import annotations

import csv
import io

from accountscope.db.repository import Repository
from accountscope.errors import RunNotFoundError
from accountscope.models.run import ResearchRun
from accountscope.models.signal import ReviewStatus

SIGNAL_HEADERS = [
    "Account",
    "Domain",
    "Run ID",
    "Signal ID",
    "Category",
    "Statement",
    "Classification",
    "Confidence",
    "Review Status",
    "Reviewer Note",
    "Source URLs",
    "Researched At",
]


class ExportService:
    def __init__(self, repository: Repository) -> None:
        self.repository = repository

    def export_run_csv(self, run_id: str, *, approved_only: bool = True) -> str:
        run = self.repository.get_run(run_id, include_text=False)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")
        return self._render([run], approved_only=approved_only)

    def export_all_csv(self, *, approved_only: bool = True, limit: int = 200) -> str:
        return self._render(self.repository.list_runs(limit=limit), approved_only=approved_only)

    def _render(self, runs: list[ResearchRun], *, approved_only: bool) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(SIGNAL_HEADERS)

        for run in runs:
            signals = run.publishable_signals if approved_only else run.signals
            for signal in signals:
                urls = [
                    source.url
                    for source_id in signal.source_ids
                    if (source := run.source_by_id(source_id)) is not None
                ]
                writer.writerow(
                    [
                        run.account.company_name if run.account else run.account_id,
                        run.account.company_domain if run.account else "",
                        run.run_id,
                        signal.signal_id,
                        signal.signal_type.value,
                        signal.final_statement,
                        signal.classification.value,
                        signal.confidence.value,
                        signal.review_status.value,
                        signal.reviewer_note or "",
                        " ".join(urls),
                        run.completed_at.strftime("%Y-%m-%d %H:%M") if run.completed_at else "",
                    ]
                )

        return buffer.getvalue()

    def export_filename(self, run: ResearchRun) -> str:
        company = (run.account.company_name if run.account else run.account_id).lower()
        slug = "".join(ch if ch.isalnum() else "-" for ch in company).strip("-")
        stamp = run.created_at.strftime("%Y%m%d")
        return f"accountscope-{slug}-{stamp}.csv"


def review_summary(run: ResearchRun) -> dict[str, int]:
    """Counts per review state, for status strips and notifications."""
    counts = dict.fromkeys((status.value for status in ReviewStatus), 0)
    for signal in run.signals:
        counts[signal.review_status.value] += 1
    return counts
