"""Health and integration status.

``/health/live`` answers "is the process up"; ``/health/ready`` answers "can it
actually do the job", which means the database and the model must both respond.
The split matters: a restart loop caused by a slow model would be worse than
serving a clear error.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query, Response, status

from accountscope import __version__
from accountscope.api.deps import ContainerDep
from accountscope.api.schemas import IntegrationsResponse, IntegrationStatus

router = APIRouter(tags=["health"])

PROBE_TIMEOUT_SECONDS = 8.0


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@router.get("/health/ready")
async def ready(container: ContainerDep, response: Response) -> dict[str, object]:
    checks: dict[str, bool] = {}

    try:
        container.database.connection.execute("SELECT 1").fetchone()
        checks["database"] = True
    except Exception:  # any DB failure at all means "not ready"
        checks["database"] = False

    healthy, _ = await _probe(container.llm.health())
    checks["llm"] = healthy

    if not all(checks.values()):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {"status": "ok" if all(checks.values()) else "degraded", "checks": checks}


@router.get("/api/v1/integrations/status", response_model=IntegrationsResponse)
async def integrations_status(
    container: ContainerDep,
    refresh: bool = Query(
        default=False,
        description="Re-probe instead of reusing a cached result. Set by the "
        "dashboard's 'Refresh status' button.",
    ),
) -> IntegrationsResponse:
    """Drives the status strip in the dashboard, so setup problems are visible."""
    if refresh:
        # Otherwise a cached search-health result would make the button a no-op.
        container.search.invalidate_health()

    llm_ok, llm_detail = await _probe(container.llm.health())
    sheets_ok, sheets_detail = await _probe(container.sheets.health())
    search_ok, search_detail = await _probe(container.search.health())
    slack_ok, slack_detail = await _probe(container.notify_service.health())

    integrations = [
        IntegrationStatus(
            name=f"LLM ({container.llm.model_name})",
            healthy=llm_ok,
            detail=llm_detail,
            required=True,
        ),
        IntegrationStatus(
            name=f"Web search ({container.search.name})",
            healthy=search_ok,
            detail=search_detail,
            required=True,
        ),
        IntegrationStatus(
            name=f"Sheets ({container.sheets.name})",
            healthy=sheets_ok,
            detail=sheets_detail,
            required=True,
        ),
        IntegrationStatus(
            name="Slack", healthy=slack_ok, detail=slack_detail, required=False
        ),
    ]
    return IntegrationsResponse(
        ready=all(i.healthy for i in integrations if i.required),
        integrations=integrations,
    )


async def _probe(coro: object) -> tuple[bool, str]:
    """Run a health coroutine without letting a slow or broken one hang the page."""
    assert asyncio.iscoroutine(coro)
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            healthy, detail = await coro
    except TimeoutError:
        return False, f"Timed out after {PROBE_TIMEOUT_SECONDS:.0f}s"
    except Exception as exc:  # a status page must never itself return a 500
        return False, f"{type(exc).__name__}: {exc}"[:200]
    return healthy, detail
