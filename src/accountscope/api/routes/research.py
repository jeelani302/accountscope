"""Research run retrieval, review, publishing and export."""

from __future__ import annotations

from fastapi import APIRouter, Query, Response

from accountscope.api.deps import ExportDep, ReviewDep, SettingsDep, SheetDep
from accountscope.api.schemas import (
    ReviewRequestBody,
    RunResponse,
    SignalResponse,
)

router = APIRouter(prefix="/api/v1", tags=["research"])


@router.get("/research-runs", response_model=list[RunResponse])
async def list_runs(
    review: ReviewDep,
    settings: SettingsDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[RunResponse]:
    """Run history, newest first."""
    runs = review.repository.list_runs(limit=limit)
    return [
        RunResponse.from_domain(
            run, manual_baseline_minutes=settings.manual_research_baseline_minutes
        )
        for run in runs
    ]


@router.get("/research-runs/{run_id}", response_model=RunResponse)
async def get_run(run_id: str, review: ReviewDep, settings: SettingsDep) -> RunResponse:
    return RunResponse.from_domain(
        review.get_run(run_id),
        manual_baseline_minutes=settings.manual_research_baseline_minutes,
    )


@router.patch(
    "/research-runs/{run_id}/signals/{signal_id}", response_model=SignalResponse
)
async def review_signal(
    run_id: str, signal_id: str, body: ReviewRequestBody, review: ReviewDep
) -> SignalResponse:
    """Approve, edit or reject a single signal."""
    signal = review.review_signal(
        run_id,
        signal_id,
        decision=body.decision,
        edited_statement=body.edited_statement,
        note=body.note,
    )
    return SignalResponse.from_domain(signal)


@router.post("/research-runs/{run_id}/approve-all", response_model=RunResponse)
async def approve_all(run_id: str, review: ReviewDep, settings: SettingsDep) -> RunResponse:
    review.approve_all(run_id)
    return RunResponse.from_domain(
        review.get_run(run_id),
        manual_baseline_minutes=settings.manual_research_baseline_minutes,
    )


@router.post("/research-runs/{run_id}/publish", response_model=RunResponse)
async def publish_run(
    run_id: str, sheets: SheetDep, settings: SettingsDep
) -> RunResponse:
    """Write approved signals to the sheet. Retryable and independent of research."""
    run = await sheets.publish_research(run_id)
    return RunResponse.from_domain(
        run, manual_baseline_minutes=settings.manual_research_baseline_minutes
    )


@router.get("/research-runs/{run_id}/export", response_class=Response)
async def export_run(
    run_id: str,
    export: ExportDep,
    review: ReviewDep,
    approved_only: bool = Query(default=True),
) -> Response:
    """CSV of the run's signals — the fallback when Sheets is not available."""
    csv_text = export.export_run_csv(run_id, approved_only=approved_only)
    filename = export.export_filename(review.get_run(run_id))
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
