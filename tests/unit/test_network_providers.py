"""The adapters that talk to the outside world, with the outside world replaced.

Covers the parts that only run when something goes wrong: search rate-limit
backoff, Ollama error translation, and Slack failing without taking a research
run down with it.
"""

from __future__ import annotations

from typing import Any

import httpx
import ollama
import pytest
from ddgs.exceptions import DDGSException, RatelimitException

from accountscope.errors import LLMUnavailableError, SearchUnavailableError
from accountscope.models.brief import AccountBrief
from accountscope.models.run import ResearchRun, RunStatus, StageTimings
from accountscope.models.signal import (
    Confidence,
    SignalCategory,
    SignalClassification,
    StoredSignal,
)
from accountscope.models.source import SourceRecord
from accountscope.providers.llm.ollama_provider import OllamaProvider
from accountscope.providers.search.duckduckgo import DuckDuckGoSearchProvider
from accountscope.services.notify_service import NotifyService

# ── DuckDuckGo ───────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def no_real_sleeping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backoff is real seconds; the test only cares that it was attempted."""

    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("accountscope.providers.search.duckduckgo.asyncio.sleep", instant)


async def test_results_are_mapped_into_search_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = DuckDuckGoSearchProvider()
    monkeypatch.setattr(
        provider,
        "_search_sync",
        lambda query, max_results: [
            {"title": " UAE launch ", "href": "https://a.com/x", "body": " snippet "},
            {"title": "No link", "body": "dropped because it has no href"},
        ],
    )

    hits = await provider.search("urbancart uae", max_results=5)

    assert len(hits) == 1  # the result without a URL is unusable
    assert hits[0].title == "UAE launch"
    assert hits[0].url == "https://a.com/x"
    assert hits[0].query == "urbancart uae"


async def test_a_rate_limit_is_retried_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = DuckDuckGoSearchProvider()
    attempts = {"n": 0}

    def flaky(query: str, max_results: int) -> list[dict[str, Any]]:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RatelimitException("429")
        return [{"title": "t", "href": "https://a.com", "body": "b"}]

    monkeypatch.setattr(provider, "_search_sync", flaky)
    hits = await provider.search("q", max_results=3)

    assert attempts["n"] == 3
    assert len(hits) == 1


async def test_persistent_rate_limiting_raises_a_typed_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DuckDuckGoSearchProvider()
    attempts = {"n": 0}

    def always_limited(query: str, max_results: int) -> list[dict[str, Any]]:
        attempts["n"] += 1
        raise RatelimitException("429")

    monkeypatch.setattr(provider, "_search_sync", always_limited)

    with pytest.raises(SearchUnavailableError) as exc_info:
        await provider.search("q", max_results=3)

    assert attempts["n"] == 3  # bounded, not infinite
    assert "rate limiting" in exc_info.value.user_message


async def test_a_non_rate_limit_failure_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DuckDuckGoSearchProvider()
    attempts = {"n": 0}

    def broken(query: str, max_results: int) -> list[dict[str, Any]]:
        attempts["n"] += 1
        raise DDGSException("malformed query")

    monkeypatch.setattr(provider, "_search_sync", broken)

    with pytest.raises(SearchUnavailableError):
        await provider.search("q", max_results=3)

    assert attempts["n"] == 1  # retrying would not help


async def test_search_health_reports_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = DuckDuckGoSearchProvider()

    def always_limited(query: str, max_results: int) -> list[dict[str, Any]]:
        raise RatelimitException("429")

    monkeypatch.setattr(provider, "_search_sync", always_limited)
    healthy, detail = await provider.health()

    assert not healthy
    assert "Rate limited" in detail


async def test_the_health_probe_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The status strip must stay responsive; backoff belongs to real searches."""
    provider = DuckDuckGoSearchProvider()
    attempts = {"n": 0}

    def limited(query: str, max_results: int) -> list[dict[str, Any]]:
        attempts["n"] += 1
        raise RatelimitException("429")

    monkeypatch.setattr(provider, "_search_sync", limited)
    await provider.health()

    assert attempts["n"] == 1  # a real search would have tried 3 times


async def test_health_is_cached_so_the_status_strip_cannot_hammer_the_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: the sidebar searched on every page load, spending the rate
    limit that research needs — the check caused the outage it reported."""
    provider = DuckDuckGoSearchProvider()
    calls = {"n": 0}

    def counted(query: str, max_results: int) -> list[dict[str, Any]]:
        calls["n"] += 1
        return [{"title": "t", "href": "https://a.com", "body": "b"}]

    monkeypatch.setattr(provider, "_search_sync", counted)

    for _ in range(10):
        healthy, _detail = await provider.health()
        assert healthy

    assert calls["n"] == 1  # ten sidebar renders, one network call


async def test_a_known_rate_limit_is_reported_without_probing_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once a real search is rate limited, health says so from memory."""
    provider = DuckDuckGoSearchProvider()
    calls = {"n": 0}

    def limited(query: str, max_results: int) -> list[dict[str, Any]]:
        calls["n"] += 1
        raise RatelimitException("429")

    monkeypatch.setattr(provider, "_search_sync", limited)

    with pytest.raises(SearchUnavailableError):
        await provider.search("q", max_results=3)
    during_search = calls["n"]

    healthy, detail = await provider.health()

    assert not healthy
    assert "retry in about" in detail
    assert calls["n"] == during_search  # health added no further requests


# ── Ollama ───────────────────────────────────────────────────────────────


class FakeOllamaClient:
    def __init__(self, *, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def chat(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response

    async def list(self) -> Any:
        if self.error:
            raise self.error
        return self.response


class FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class FakeChatResponse:
    def __init__(self, content: str) -> None:
        self.message = FakeMessage(content)
        self.eval_count = 42


def _listing(*model_tags: str) -> Any:
    """Mimic the shape of ollama's `list()` result: an object with `.models`."""
    entries = [type("Entry", (), {"model": tag})() for tag in model_tags]
    return type("Listing", (), {"models": entries})()


def _with_client(provider: OllamaProvider, client: FakeOllamaClient) -> OllamaProvider:
    provider._client = lambda: client  # type: ignore[method-assign, return-value]
    return provider


async def test_the_response_schema_is_passed_to_ollama_as_a_decoding_constraint() -> None:
    client = FakeOllamaClient(response=FakeChatResponse('{"ok": true}'))
    provider = _with_client(OllamaProvider(model="phi4"), client)

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    content = await provider.complete_json(system="sys", prompt="p", schema=schema)

    assert content == '{"ok": true}'
    call = client.calls[0]
    assert call["format"] == schema  # this is what makes small models reliable
    assert call["options"]["temperature"] == pytest.approx(0.1)
    assert [m["role"] for m in call["messages"]] == ["system", "user"]


async def test_a_missing_model_tells_the_user_how_to_install_it() -> None:
    client = FakeOllamaClient(error=ollama.ResponseError("model not found", 404))
    provider = _with_client(OllamaProvider(model="phi4"), client)

    with pytest.raises(LLMUnavailableError) as exc_info:
        await provider.complete_json(system="s", prompt="p", schema={})

    assert "ollama pull phi4" in exc_info.value.user_message


async def test_an_unreachable_server_is_a_typed_error() -> None:
    client = FakeOllamaClient(error=httpx.ConnectError("connection refused"))
    provider = _with_client(OllamaProvider(model="phi4"), client)

    with pytest.raises(LLMUnavailableError) as exc_info:
        await provider.complete_json(system="s", prompt="p", schema={})

    assert "ollama serve" in exc_info.value.user_message


async def test_llm_health_detects_a_model_that_is_not_installed() -> None:
    listing = _listing("llama3:latest")
    provider = _with_client(OllamaProvider(model="phi4"), FakeOllamaClient(response=listing))
    healthy, detail = await provider.health()

    assert not healthy
    assert "ollama pull phi4" in detail


async def test_llm_health_passes_when_the_model_is_present() -> None:
    listing = _listing("phi4:latest")
    provider = _with_client(OllamaProvider(model="phi4"), FakeOllamaClient(response=listing))
    healthy, detail = await provider.health()

    assert healthy
    assert "phi4" in detail


async def test_llm_health_reports_an_unreachable_server() -> None:
    provider = _with_client(
        OllamaProvider(model="phi4"), FakeOllamaClient(error=httpx.ConnectError("refused"))
    )
    healthy, detail = await provider.health()

    assert not healthy
    assert "Cannot reach Ollama" in detail


# ── Slack ────────────────────────────────────────────────────────────────


def _run(**overrides: object) -> ResearchRun:
    defaults: dict[str, object] = {
        "run_id": "run-1",
        "account_id": "urbancart-com",
        "request_id": "req-1",
        "status": RunStatus.COMPLETED,
        "sources": [
            SourceRecord(
                source_id="S1", title="t", url="https://a.com", extracted_text="word " * 80
            )
        ],
        "signals": [
            StoredSignal(
                signal_id="sig-1",
                run_id="run-1",
                signal_type=SignalCategory.EXPANSION,
                statement="UrbanCart launched shipping to the UAE.",
                classification=SignalClassification.VERIFIED_FACT,
                source_ids=["S1"],
                confidence=Confidence.HIGH,
            )
        ],
        "brief": AccountBrief(company_summary="s", overall_confidence=Confidence.HIGH),
        "timings": StageTimings(total_ms=4000),
    }
    return ResearchRun.model_validate(defaults | overrides)


async def test_notifications_are_skipped_when_no_webhook_is_configured() -> None:
    service = NotifyService("")
    assert not service.enabled
    assert await service.notify_research_complete(_run()) is False


async def test_a_completed_run_produces_a_readable_message() -> None:
    service = NotifyService("https://hooks.slack.com/services/test")
    text = service._compose(_run())

    assert "Research completed" in text
    assert "1 signal(s) found (1 verified)" in text
    assert "UrbanCart launched shipping to the UAE." in text
    assert "ready for review" in text


async def test_a_failed_run_is_announced_as_a_failure() -> None:
    service = NotifyService("https://hooks.slack.com/services/test")
    text = service._compose(_run(status=RunStatus.FAILED, error="Search returned nothing"))

    assert "failed" in text.lower()
    assert "Search returned nothing" in text


async def test_a_slack_outage_never_fails_the_research(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = NotifyService("https://hooks.slack.com/services/test")

    class ExplodingClient:
        async def __aenter__(self) -> ExplodingClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def post(self, *_: object, **__: object) -> None:
            raise httpx.ConnectError("slack is down")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: ExplodingClient())

    # Returns False rather than raising: a notification is not worth a run.
    assert await service.notify_research_complete(_run()) is False


async def test_an_explicit_refresh_bypasses_the_health_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 'Refresh status' button must actually re-check, not read the cache."""
    provider = DuckDuckGoSearchProvider()
    calls = {"n": 0}

    def counted(query: str, max_results: int) -> list[dict[str, Any]]:
        calls["n"] += 1
        return [{"title": "t", "href": "https://a.com", "body": "b"}]

    monkeypatch.setattr(provider, "_search_sync", counted)

    await provider.health()
    await provider.health()
    assert calls["n"] == 1  # second call served from cache

    provider.invalidate_health()
    await provider.health()
    assert calls["n"] == 2  # forced re-probe


async def test_invalidating_health_also_clears_a_rate_limit_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DuckDuckGoSearchProvider()
    monkeypatch.setattr(
        provider, "_search_sync", lambda q, m: (_ for _ in ()).throw(RatelimitException("429"))
    )
    with pytest.raises(SearchUnavailableError):
        await provider.search("q", max_results=1)

    provider.invalidate_health()

    # A user asking to re-check gets a real attempt, not the remembered cooldown.
    monkeypatch.setattr(provider, "_search_sync", lambda q, m: [
        {"title": "t", "href": "https://a.com", "body": "b"}
    ])
    healthy, detail = await provider.health()
    assert healthy
    assert detail == "reachable"
