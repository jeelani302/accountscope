"""Account queue and research endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Query, status

from accountscope.api.deps import NotifyDep, ResearchDep, SettingsDep, SheetDep
from accountscope.api.schemas import (
    AccountResponse,
    AddAccountBody,
    ImportResponse,
    ResearchRequestBody,
    RunResponse,
)
from accountscope.errors import AccountNotFoundError
from accountscope.models.account import AccountInput, ResearchStatus
from accountscope.models.run import DEFAULT_CATEGORIES, ResearchRequest

router = APIRouter(prefix="/api/v1", tags=["accounts"])


@router.post("/sheets/import", response_model=ImportResponse)
async def import_accounts(sheets: SheetDep) -> ImportResponse:
    """Pull the account list from the configured sheet into the local queue."""
    accounts = await sheets.import_accounts()
    return ImportResponse(
        imported=len(accounts),
        provider=sheets.sheets.name,
        accounts=[AccountResponse.from_domain(a) for a in accounts],
    )


@router.get("/accounts", response_model=list[AccountResponse])
async def list_accounts(
    sheets: SheetDep,
    research_status: ResearchStatus | None = Query(default=None),
) -> list[AccountResponse]:
    accounts = sheets.repository.list_accounts(research_status)
    return [AccountResponse.from_domain(a) for a in accounts]


@router.post(
    "/accounts", response_model=AccountResponse, status_code=status.HTTP_201_CREATED
)
async def add_account(body: AddAccountBody, sheets: SheetDep) -> AccountResponse:
    """Add one account to the queue and to the sheet behind it.

    Adding an existing domain updates that account rather than creating a
    second one, so the queue can never hold the same company twice.
    """
    account = await sheets.add_account(
        AccountInput(
            company_name=body.company_name,
            company_domain=body.company_domain,
            target_persona=body.target_persona,
            region=body.region,
            owner=body.owner,
        )
    )
    return AccountResponse.from_domain(account)


@router.get("/accounts/{account_id}", response_model=AccountResponse)
async def get_account(account_id: str, sheets: SheetDep) -> AccountResponse:
    account = sheets.repository.get_account(account_id)
    if account is None:
        raise AccountNotFoundError(f"No account with id {account_id!r}")
    return AccountResponse.from_domain(account)


@router.post(
    "/accounts/{account_id}/research",
    response_model=RunResponse,
    status_code=status.HTTP_200_OK,
)
async def research_account(
    account_id: str,
    research: ResearchDep,
    notify: NotifyDep,
    settings: SettingsDep,
    body: ResearchRequestBody | None = None,
) -> RunResponse:
    """Run the research pipeline synchronously and return the full result.

    Synchronous on purpose: with a small source cap and hard timeouts the wait
    is bounded, and a queue would add moving parts this workload does not need.
    """
    body = body or ResearchRequestBody()
    params = ResearchRequest(
        signal_categories=body.signal_categories or list(DEFAULT_CATEGORIES),
        max_sources=body.max_sources,
        region=body.region,
        target_persona=body.target_persona,
        force_refresh=body.force_refresh,
    )

    run = await research.research_account(account_id, params)
    if not run.was_reused:
        await notify.notify_research_complete(run)

    return RunResponse.from_domain(
        run, manual_baseline_minutes=settings.manual_research_baseline_minutes
    )


@router.get("/accounts/{account_id}/runs", response_model=list[RunResponse])
async def list_account_runs(
    account_id: str,
    research: ResearchDep,
    settings: SettingsDep,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[RunResponse]:
    runs = research.repository.list_runs(account_id=account_id, limit=limit)
    return [
        RunResponse.from_domain(
            run, manual_baseline_minutes=settings.manual_research_baseline_minutes
        )
        for run in runs
    ]
