"""The research pipeline.

Search → fetch → extract → validate → compose, with every stage timed and every
failure turned into something the user can act on. This module is deliberately
free of HTTP, Streamlit and MCP concepts: it is called identically by all three
interfaces.
"""

from __future__ import annotations

import math
import time
import uuid
from datetime import UTC, datetime

from accountscope.config import Settings
from accountscope.db.repository import Repository
from accountscope.errors import (
    AccountNotFoundError,
    AccountScopeError,
    NoSourcesFoundError,
    SearchUnavailableError,
)
from accountscope.logging import get_logger, get_request_id, new_request_id
from accountscope.models.account import Account, ResearchStatus
from accountscope.models.brief import AccountBrief, BriefDraft, compute_overall_confidence
from accountscope.models.run import ResearchRequest, ResearchRun, RunStatus
from accountscope.models.signal import SignalClassification, SignalExtraction, StoredSignal
from accountscope.models.source import (
    FetchStatus,
    SearchHit,
    SourceRecord,
    classify_source,
)
from accountscope.providers.fetch.base import PageFetcher
from accountscope.providers.llm.base import LLMProvider, complete_model
from accountscope.providers.search.base import SearchProvider, build_queries
from accountscope.services import prompts
from accountscope.services.evidence import missing_categories, validate_signals

logger = get_logger(__name__)


def _elapsed_ms(started: float) -> int:
    """Milliseconds since ``started``, rounded up so real work never reads as 0 ms."""
    return math.ceil((time.perf_counter() - started) * 1000)


class ResearchService:
    def __init__(
        self,
        *,
        repository: Repository,
        search: SearchProvider,
        fetcher: PageFetcher,
        llm: LLMProvider,
        settings: Settings,
    ) -> None:
        self.repository = repository
        self.search = search
        self.fetcher = fetcher
        self.llm = llm
        self.settings = settings

    async def research_account(
        self, account_id: str, params: ResearchRequest | None = None
    ) -> ResearchRun:
        """Run the full pipeline for one account and persist the result."""
        params = params or ResearchRequest()
        account = self.repository.get_account(account_id)
        if account is None:
            raise AccountNotFoundError(f"No account with id {account_id!r}")

        dedupe_key = params.dedupe_key(account_id)
        if not params.force_refresh:
            prior = self.repository.find_reusable_run(
                dedupe_key, self.settings.duplicate_window_minutes
            )
            if prior is not None:
                logger.info(
                    "research_reused",
                    extra={"account_id": account_id, "run_id": prior.run_id},
                )
                return prior.model_copy(update={"was_reused": True})

        run = ResearchRun(
            run_id=f"run_{uuid.uuid4().hex[:12]}",
            account_id=account_id,
            request_id=get_request_id() or new_request_id(),
            status=RunStatus.RUNNING,
            dedupe_key=dedupe_key,
            account=account,
            params=params,
            model_name=self.llm.model_name,
        )

        self.repository.set_account_status(account_id, ResearchStatus.RESEARCHING)
        self.repository.save_run(run)

        started = time.perf_counter()
        try:
            await self._execute(run, account, params)
            run.status = RunStatus.COMPLETED
        except AccountScopeError as exc:
            run.status = RunStatus.FAILED
            run.error = exc.user_message
            logger.warning(
                "research_failed",
                extra={"run_id": run.run_id, "code": exc.code, "detail": exc.detail[:300]},
            )

        run.timings.total_ms = _elapsed_ms(started)
        run.completed_at = datetime.now(UTC)
        self.repository.save_run(run)
        self.repository.set_account_status(
            account_id,
            ResearchStatus.RESEARCHED if run.status is RunStatus.COMPLETED
            else ResearchStatus.FAILED,
            last_researched_at=run.completed_at,
            latest_run_id=run.run_id,
        )

        logger.info(
            "research_complete",
            extra={
                "run_id": run.run_id,
                "account_id": account_id,
                "status": run.status.value,
                "sources": len(run.usable_sources),
                "signals": len(run.signals),
                "total_ms": run.timings.total_ms,
            },
        )
        return run

    # ── Stages ───────────────────────────────────────────────────────────

    async def _execute(
        self, run: ResearchRun, account: Account, params: ResearchRequest
    ) -> None:
        max_sources = self.settings.clamp_max_sources(params.max_sources)

        hits = await self._collect_hits(run, account, params, max_sources)
        run.sources = await self._retrieve_sources(run, hits, account)

        usable = run.usable_sources
        if not usable:
            raise NoSourcesFoundError(
                f"None of the {len(run.sources)} candidate pages could be retrieved"
            )

        run.signals = await self._extract_signals(run, account, params, usable)
        run.brief = await self._compose_brief(run, account, params, usable)

    async def _collect_hits(
        self,
        run: ResearchRun,
        account: Account,
        params: ResearchRequest,
        max_sources: int,
    ) -> list[SearchHit]:
        queries = build_queries(
            account.company_name,
            account.company_domain,
            params.signal_categories,
            params.region or account.region,
        )

        started = time.perf_counter()
        seen_urls: set[str] = set()
        hits: list[SearchHit] = []
        failures = 0

        per_query = max(1, self.settings.search_max_results_per_query)
        for query in queries:
            if len(hits) >= max_sources:
                break
            try:
                results = await self.search.search(query, per_query)
            except SearchUnavailableError as exc:
                # One failing query must not sink a run that other queries can carry.
                failures += 1
                logger.warning(
                    "query_failed", extra={"run_id": run.run_id, "query": query,
                                           "error": str(exc)[:200]}
                )
                continue

            for hit in results:
                if hit.url in seen_urls:
                    continue
                seen_urls.add(hit.url)
                hits.append(hit)
                if len(hits) >= max_sources:
                    break

        run.timings.search_ms = _elapsed_ms(started)

        if not hits:
            if failures:
                raise SearchUnavailableError(
                    f"All {failures} search queries failed for {account.company_name}"
                )
            raise NoSourcesFoundError(f"No search results for {account.company_name}")

        if failures:
            run.warnings.append(
                f"{failures} of {len(queries)} search queries failed; "
                "the brief uses the results that did return."
            )
        return hits

    async def _retrieve_sources(
        self, run: ResearchRun, hits: list[SearchHit], account: Account
    ) -> list[SourceRecord]:
        started = time.perf_counter()
        fetched = await self.fetcher.fetch_many([hit.url for hit in hits])
        run.timings.fetch_ms = _elapsed_ms(started)

        sources: list[SourceRecord] = []
        for index, hit in enumerate(hits, start=1):
            result = fetched.get(hit.url)
            ok = bool(result and result.ok)
            sources.append(
                SourceRecord(
                    source_id=f"S{index}",
                    title=(result.title if result and result.title else hit.title),
                    url=hit.url,
                    source_type=classify_source(hit.url, account.company_domain),
                    extracted_text=result.text if result else "",
                    snippet=hit.snippet,
                    query=hit.query,
                    fetch_status=FetchStatus.OK if ok else FetchStatus.FAILED,
                    fetch_error=None if ok else (result.error if result else "Not fetched"),
                )
            )

        failed = [s for s in sources if s.fetch_status is not FetchStatus.OK]
        if failed and len(failed) < len(sources):
            run.warnings.append(
                f"{len(failed)} of {len(sources)} sources could not be fetched. "
                f"The brief was generated using the remaining "
                f"{len(sources) - len(failed)} sources."
            )
        return sources

    async def _extract_signals(
        self,
        run: ResearchRun,
        account: Account,
        params: ResearchRequest,
        sources: list[SourceRecord],
    ) -> list[StoredSignal]:
        started = time.perf_counter()
        extraction = await complete_model(
            self.llm,
            system=prompts.extraction_system_prompt(),
            prompt=prompts.extraction_user_prompt(
                company=account.company_name,
                domain=account.company_domain,
                persona=params.target_persona or account.target_persona,
                region=params.region or account.region,
                categories=params.signal_categories,
                sources=sources,
            ),
            response_model=SignalExtraction,
        )
        run.timings.extract_ms = _elapsed_ms(started)

        outcome = validate_signals(
            extraction.signals,
            sources,
            run_id=run.run_id,
            requested_categories=params.signal_categories,
        )
        if outcome.dropped:
            run.warnings.append(
                f"{len(outcome.dropped)} extracted signal(s) were removed by evidence "
                "validation before review."
            )
        return outcome.kept

    async def _compose_brief(
        self,
        run: ResearchRun,
        account: Account,
        params: ResearchRequest,
        sources: list[SourceRecord],
    ) -> AccountBrief:
        facts = [
            s for s in run.signals if s.classification is SignalClassification.VERIFIED_FACT
        ]
        inferences = [
            s for s in run.signals if s.classification is SignalClassification.INFERENCE
        ]
        domains = {source.domain for source in sources}

        started = time.perf_counter()
        draft = await complete_model(
            self.llm,
            system=prompts.brief_system_prompt(),
            prompt=prompts.brief_user_prompt(
                company=account.company_name,
                domain=account.company_domain,
                persona=params.target_persona or account.target_persona,
                region=params.region or account.region,
                facts=facts,
                inferences=inferences,
                source_count=len(sources),
                domain_count=len(domains),
                missing=missing_categories(params.signal_categories, run.signals),
            ),
            response_model=BriefDraft,
        )
        run.timings.brief_ms = _elapsed_ms(started)

        gaps = list(draft.research_gaps)
        for category in missing_categories(params.signal_categories, run.signals):
            note = f"No verified evidence found for: {category.label.lower()}"
            if note not in gaps:
                gaps.append(note)
        for failed in run.failed_sources:
            gaps.append(f"Could not read {failed.domain} ({failed.fetch_error})")

        return AccountBrief(
            **draft.model_dump(exclude={"research_gaps"}),
            research_gaps=gaps,
            signals=run.signals,
            # Confidence is derived from corroboration, never self-reported.
            overall_confidence=compute_overall_confidence(run.signals, len(domains)),
        )
