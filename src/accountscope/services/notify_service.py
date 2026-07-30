"""Slack notifications.

Optional by design: with no webhook configured this does nothing and says so.
A notification failure must never fail the research that triggered it, so every
error here is swallowed after being logged.
"""

from __future__ import annotations

import httpx

from accountscope.logging import get_logger
from accountscope.models.run import ResearchRun
from accountscope.models.signal import SignalClassification

logger = get_logger(__name__)

TIMEOUT_SECONDS = 10.0


class NotifyService:
    def __init__(self, webhook_url: str = "") -> None:
        self.webhook_url = webhook_url

    @property
    def enabled(self) -> bool:
        return self.webhook_url.startswith("https://")

    async def notify_research_complete(self, run: ResearchRun) -> bool:
        """Announce a finished run. Returns whether a message was actually sent."""
        if not self.enabled:
            return False
        return await self._send(self._compose(run))

    def _compose(self, run: ResearchRun) -> str:
        company = run.account.company_name if run.account else run.account_id

        if run.error:
            return f":warning: Research failed for *{company}*: {run.error}"

        facts = [
            s for s in run.signals if s.classification is SignalClassification.VERIFIED_FACT
        ]
        # Read the headline off the run, not the brief: the run always holds the
        # signals, whereas the brief's copy is a convenience for rendering.
        headline = max(
            facts or run.signals, key=lambda s: s.confidence.rank, default=None
        )
        confidence = run.brief.overall_confidence.value if run.brief else "unknown"

        parts = [
            f":mag: Research completed for *{company}*.",
            f"{len(run.signals)} signal(s) found ({len(facts)} verified) "
            f"from {len(run.usable_sources)} sources. Confidence: {confidence}.",
        ]
        if headline:
            parts.append(f"Strongest signal: {headline.final_statement}")
        parts.append("The account brief is ready for review.")
        return "\n".join(parts)

    async def _send(self, text: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(self.webhook_url, json={"text": text})
                response.raise_for_status()
        except httpx.HTTPError as exc:
            # Deliberately not raised: a Slack outage is not a research failure.
            logger.warning("slack_notify_failed", extra={"error": str(exc)[:200]})
            return False
        return True

    async def health(self) -> tuple[bool, str]:
        if not self.enabled:
            return False, "No webhook configured (optional)"
        return True, "Webhook configured"
