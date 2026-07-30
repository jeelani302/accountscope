"""MCP server exposing AccountScope to MCP-compatible clients.

The point of this module is what it does *not* contain: no research logic, no
SQL, no prompt. Every tool is a thin call into the same services the API and
dashboard use, which is the whole argument for keeping business logic in plain
Python services.

Note what is deliberately missing from the tool list: nothing here can approve a
signal. An MCP client can research, read and publish, but the human review gate
is not something an automated caller gets to bypass.

Run with:  python -m accountscope.mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from accountscope import __version__
from accountscope.config import get_settings
from accountscope.container import Container
from accountscope.errors import AccountScopeError
from accountscope.logging import configure_logging, get_logger
from accountscope.models.run import DEFAULT_CATEGORIES, ResearchRequest
from accountscope.models.signal import SignalCategory

logger = get_logger(__name__)

server: MCPServer[Any] = MCPServer(
    name="accountscope",
    version=__version__,
    instructions=(
        "Account research for e-commerce GTM teams. Research an account against "
        "public web sources, read the resulting evidence-backed brief, and publish "
        "approved results to the connected sheet. Signals must be approved by a "
        "human in the AccountScope dashboard before they can be published."
    ),
)

_container: Container | None = None


def get_container() -> Container:
    """Built on first use so importing this module stays cheap and side-effect free."""
    global _container
    if _container is None:
        _container = Container(get_settings())
    return _container


def _fail(exc: AccountScopeError) -> dict[str, Any]:
    """Return errors as data. An MCP client can act on this; a traceback it cannot."""
    return {"error": exc.code, "message": exc.user_message, "detail": exc.detail}


@server.tool(
    name="list_pending_accounts",
    description=(
        "List accounts in the research queue, newest activity first. Optionally "
        "filter to a single research status such as 'pending' or 'researched'."
    ),
)
def list_pending_accounts(status: str | None = None) -> dict[str, Any]:
    repository = get_container().repository

    accounts = repository.list_accounts()
    if status:
        accounts = [a for a in accounts if a.research_status.value == status]

    return {
        "count": len(accounts),
        "accounts": [
            {
                "account_id": a.account_id,
                "company_name": a.company_name,
                "company_domain": a.company_domain,
                "target_persona": a.target_persona,
                "region": a.region,
                "owner": a.owner,
                "research_status": a.research_status.value,
                "last_researched_at": (
                    a.last_researched_at.isoformat() if a.last_researched_at else None
                ),
                "latest_run_id": a.latest_run_id,
            }
            for a in accounts
        ],
    }


@server.tool(
    name="research_account",
    description=(
        "Run web research for one account and return the resulting signals and "
        "brief. Signals come back as 'pending' — a human must approve them in the "
        "dashboard before they can be published. This can take a minute because "
        "it searches, fetches pages and runs a local model."
    ),
)
async def research_account(
    account_id: str,
    signal_categories: list[str] | None = None,
    max_sources: int | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    container = get_container()

    try:
        categories = (
            [SignalCategory(c) for c in signal_categories]
            if signal_categories
            else list(DEFAULT_CATEGORIES)
        )
    except ValueError as exc:
        return {
            "error": "invalid_category",
            "message": f"{exc}. Valid categories: {[c.value for c in SignalCategory]}",
        }

    try:
        run = await container.research_service.research_account(
            account_id,
            ResearchRequest(
                signal_categories=categories,
                max_sources=max_sources,
                force_refresh=force_refresh,
            ),
        )
    except AccountScopeError as exc:
        return _fail(exc)

    return {
        "run_id": run.run_id,
        "status": run.status.value,
        "error": run.error,
        "warnings": run.warnings,
        "was_reused": run.was_reused,
        "sources_used": len(run.usable_sources),
        "sources_failed": len(run.failed_sources),
        "duration_ms": run.timings.total_ms,
        "signals": [
            {
                "signal_id": s.signal_id,
                "type": s.signal_type.value,
                "statement": s.statement,
                "classification": s.classification.value,
                "confidence": s.confidence.value,
                "source_ids": s.source_ids,
                "review_status": s.review_status.value,
                "validation_notes": s.validation_notes,
            }
            for s in run.signals
        ],
        "next_step": (
            "Review these signals in the AccountScope dashboard, then call "
            "publish_account_research."
        ),
    }


@server.tool(
    name="get_account_brief",
    description=(
        "Get the account brief for a research run, or for an account's most recent "
        "run when no run_id is given. Supply exactly one of run_id or account_id."
    ),
)
def get_account_brief(
    run_id: str | None = None, account_id: str | None = None
) -> dict[str, Any]:
    try:
        run = _resolve_run(run_id, account_id)
    except AccountScopeError as exc:
        return _fail(exc)

    if run.brief is None:
        return {
            "run_id": run.run_id,
            "status": run.status.value,
            "error": run.error,
            "message": "This run produced no brief.",
        }

    brief = run.brief
    return {
        "run_id": run.run_id,
        "account_id": run.account_id,
        "company_name": run.account.company_name if run.account else run.account_id,
        "company_summary": brief.company_summary,
        "possible_operational_implications": brief.possible_operational_implications,
        "recommended_conversation_angle": brief.recommended_conversation_angle,
        "discovery_questions": brief.discovery_questions,
        "research_gaps": brief.research_gaps,
        "overall_confidence": brief.overall_confidence.value,
        "verified_facts": [s.final_statement for s in brief.verified_signals],
        "inferences": [s.final_statement for s in brief.inferences],
        "approved_signal_count": len(run.publishable_signals),
        "pending_signal_count": len(run.pending_signals),
        "is_published": run.is_published,
    }


@server.tool(
    name="get_account_sources",
    description=(
        "List the sources a research run retrieved, including the ones that could "
        "not be fetched and why. Use this to check the evidence behind a claim."
    ),
)
def get_account_sources(
    run_id: str | None = None, account_id: str | None = None
) -> dict[str, Any]:
    try:
        run = _resolve_run(run_id, account_id)
    except AccountScopeError as exc:
        return _fail(exc)

    return {
        "run_id": run.run_id,
        "sources": [
            {
                "source_id": s.source_id,
                "title": s.title,
                "url": s.url,
                "domain": s.domain,
                "source_type": s.source_type.value,
                "query": s.query,
                "fetch_status": s.fetch_status.value,
                "fetch_error": s.fetch_error,
                "word_count": s.word_count,
                "retrieved_at": s.retrieved_at.isoformat(),
            }
            for s in run.sources
        ],
    }


@server.tool(
    name="publish_account_research",
    description=(
        "Publish a run's human-approved signals to the connected sheet. Fails if "
        "no signal has been approved yet. Safe to retry after a sheet outage — it "
        "never re-runs the research."
    ),
)
async def publish_account_research(run_id: str) -> dict[str, Any]:
    container = get_container()
    try:
        run = await container.sheet_service.publish_research(run_id)
    except AccountScopeError as exc:
        return _fail(exc)

    return {
        "run_id": run.run_id,
        "published": run.is_published,
        "published_at": run.published_at.isoformat() if run.published_at else None,
        "signals_published": len(run.publishable_signals),
        "signals_withheld": len(run.signals) - len(run.publishable_signals),
        "provider": container.sheets.name,
    }


def _resolve_run(run_id: str | None, account_id: str | None) -> Any:
    """Look up a run directly, or the latest run for an account."""
    from accountscope.errors import AccountNotFoundError, RunNotFoundError

    repository = get_container().repository

    if run_id:
        run = repository.get_run(run_id)
        if run is None:
            raise RunNotFoundError(f"No run with id {run_id!r}")
        return run

    if not account_id:
        raise RunNotFoundError(
            "Provide a run_id or an account_id",
            user_message="Provide either run_id or account_id.",
        )

    account = repository.get_account(account_id)
    if account is None:
        raise AccountNotFoundError(f"No account with id {account_id!r}")

    runs = repository.list_runs(account_id=account_id, limit=1)
    if not runs:
        raise RunNotFoundError(
            f"Account {account_id!r} has not been researched yet",
            user_message=f"{account.company_name} has not been researched yet.",
        )

    resolved = repository.get_run(runs[0].run_id)
    if resolved is None:
        raise RunNotFoundError(f"No run with id {runs[0].run_id!r}")
    return resolved


def main() -> None:
    """Console-script entry point: ``accountscope-mcp``."""
    configure_logging(get_settings().log_level)
    logger.info("mcp_server_starting", extra={"version": __version__})
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
