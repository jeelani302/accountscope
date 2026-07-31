"""API contract tests, driven through the real ASGI app with fake providers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from accountscope.api.app import create_app
from accountscope.config import Settings
from accountscope.container import Container
from accountscope.providers.fetch.fixture import FixturePageFetcher
from accountscope.providers.llm.fake import FakeLLMProvider
from accountscope.providers.search.fixture import FixtureSearchProvider
from accountscope.providers.sheets.csv_sheets import CsvSheetsProvider
from tests.fixtures.samples import BRIEF, EXTRACTION, HITS, UAE_PAGE

ACCOUNT_ID = "allbirds-com"


@pytest.fixture
def container(make_container: Callable[..., Container], settings: Settings) -> Container:
    llm = FakeLLMProvider([EXTRACTION, BRIEF])
    return make_container(
        search=FixtureSearchProvider(default_hits=HITS),
        fetcher=FixturePageFetcher(default_text=UAE_PAGE),
        llm=llm,
        sheets=CsvSheetsProvider(settings.csv_sheets_dir),
    )


@pytest.fixture
async def client(container: Container, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, container)
    async with (
        httpx.ASGITransport(app=app) as transport,
        httpx.AsyncClient(transport=transport, base_url="http://test") as http_client,
    ):
        yield http_client


# ── Health ───────────────────────────────────────────────────────────────


async def test_liveness_does_not_depend_on_integrations(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_readiness_reports_the_checks_it_ran(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": True, "llm": True}


async def test_integration_status_lists_every_dependency(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/v1/integrations/status")
    assert response.status_code == 200

    body = response.json()
    assert body["ready"] is True
    names = [i["name"] for i in body["integrations"]]
    assert any("LLM" in n for n in names)
    assert any("search" in n for n in names)
    assert any("Sheets" in n for n in names)
    # Slack is optional, so it is unhealthy without failing readiness.
    slack = next(i for i in body["integrations"] if i["name"] == "Slack")
    assert slack["required"] is False


async def test_every_response_carries_a_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.headers["X-Request-ID"]


async def test_a_supplied_request_id_is_echoed_back(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": "trace-abc"})
    assert response.headers["X-Request-ID"] == "trace-abc"


# ── Import and listing ───────────────────────────────────────────────────


async def test_import_then_list_accounts(client: httpx.AsyncClient) -> None:
    imported = await client.post("/api/v1/sheets/import")
    assert imported.status_code == 200
    assert imported.json()["imported"] == 5
    assert imported.json()["provider"] == "csv"

    listed = await client.get("/api/v1/accounts")
    assert listed.status_code == 200
    assert {a["account_id"] for a in listed.json()} >= {ACCOUNT_ID}
    assert all(a["research_status"] == "pending" for a in listed.json())


async def test_accounts_can_be_filtered_by_status(client: httpx.AsyncClient) -> None:
    await client.post("/api/v1/sheets/import")

    pending = await client.get("/api/v1/accounts", params={"research_status": "pending"})
    published = await client.get("/api/v1/accounts", params={"research_status": "published"})

    assert len(pending.json()) == 5
    assert published.json() == []


async def test_an_unknown_account_returns_a_typed_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/accounts/not-a-real-account")
    assert response.status_code == 404

    body = response.json()
    assert body["code"] == "account_not_found"
    assert "Import it from the sheet first" in body["message"]
    assert body["request_id"]


# ── Research ─────────────────────────────────────────────────────────────


async def test_research_returns_a_complete_run(client: httpx.AsyncClient) -> None:
    await client.post("/api/v1/sheets/import")
    response = await client.post(
        f"/api/v1/accounts/{ACCOUNT_ID}/research",
        json={"signal_categories": ["expansion", "hiring"], "max_sources": 2},
    )
    assert response.status_code == 200

    run = response.json()
    assert run["status"] == "completed"
    assert run["source_count"] == 2
    assert run["brief"]["company_summary"]
    assert run["pending_signal_count"] == len(run["signals"]) > 0
    assert run["approved_signal_count"] == 0  # nothing is approved automatically
    assert run["is_reviewed"] is False
    assert run["time_saved_minutes"] > 0
    # Full page text must never be shipped to the client.
    assert all(len(s["evidence_preview"]) <= 400 for s in run["sources"])


async def test_research_accepts_an_empty_body(client: httpx.AsyncClient) -> None:
    await client.post("/api/v1/sheets/import")
    response = await client.post(f"/api/v1/accounts/{ACCOUNT_ID}/research")
    assert response.status_code == 200
    assert response.json()["status"] == "completed"


async def test_researching_an_unknown_account_is_a_404(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/accounts/ghost-com/research", json={})
    assert response.status_code == 404
    assert response.json()["code"] == "account_not_found"


async def test_an_invalid_category_is_rejected_by_validation(
    client: httpx.AsyncClient,
) -> None:
    await client.post("/api/v1/sheets/import")
    response = await client.post(
        f"/api/v1/accounts/{ACCOUNT_ID}/research",
        json={"signal_categories": ["astrology"]},
    )
    assert response.status_code == 422


async def test_a_repeated_request_is_served_from_the_previous_run(
    client: httpx.AsyncClient,
) -> None:
    await client.post("/api/v1/sheets/import")
    body = {"signal_categories": ["expansion"], "max_sources": 2}

    first = await client.post(f"/api/v1/accounts/{ACCOUNT_ID}/research", json=body)
    second = await client.post(f"/api/v1/accounts/{ACCOUNT_ID}/research", json=body)

    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.json()["was_reused"] is False
    assert second.json()["was_reused"] is True


# ── Review, publish, export ──────────────────────────────────────────────


async def _completed_run(client: httpx.AsyncClient) -> dict[str, object]:
    await client.post("/api/v1/sheets/import")
    response = await client.post(
        f"/api/v1/accounts/{ACCOUNT_ID}/research",
        json={"signal_categories": ["expansion", "hiring"], "max_sources": 2},
    )
    return dict(response.json())


async def test_reviewing_a_signal_updates_it(client: httpx.AsyncClient) -> None:
    run = await _completed_run(client)
    signal_id = run["signals"][0]["signal_id"]  # type: ignore[index]

    response = await client.patch(
        f"/api/v1/research-runs/{run['run_id']}/signals/{signal_id}",
        json={"decision": "edited", "edited_statement": "Corrected wording.", "note": "n"},
    )
    assert response.status_code == 200
    assert response.json()["review_status"] == "edited"
    assert response.json()["final_statement"] == "Corrected wording."


async def test_an_edit_without_text_is_a_typed_conflict(client: httpx.AsyncClient) -> None:
    run = await _completed_run(client)
    signal_id = run["signals"][0]["signal_id"]  # type: ignore[index]

    response = await client.patch(
        f"/api/v1/research-runs/{run['run_id']}/signals/{signal_id}",
        json={"decision": "edited"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_review_transition"


async def test_publishing_before_review_is_refused(client: httpx.AsyncClient) -> None:
    run = await _completed_run(client)
    response = await client.post(f"/api/v1/research-runs/{run['run_id']}/publish")

    assert response.status_code == 409
    assert response.json()["code"] == "nothing_to_publish"
    assert "Approve at least one signal" in response.json()["message"]


async def test_approve_all_then_publish(client: httpx.AsyncClient) -> None:
    run = await _completed_run(client)
    run_id = run["run_id"]

    approved = await client.post(f"/api/v1/research-runs/{run_id}/approve-all")
    assert approved.status_code == 200
    assert approved.json()["is_reviewed"] is True
    assert approved.json()["pending_signal_count"] == 0

    published = await client.post(f"/api/v1/research-runs/{run_id}/publish")
    assert published.status_code == 200
    assert published.json()["is_published"] is True
    assert published.json()["publish_error"] is None

    account = await client.get(f"/api/v1/accounts/{ACCOUNT_ID}")
    assert account.json()["research_status"] == "published"


async def test_run_history_lists_newest_first(client: httpx.AsyncClient) -> None:
    await _completed_run(client)
    response = await client.get("/api/v1/research-runs")

    assert response.status_code == 200
    assert len(response.json()) >= 1
    assert response.json()[0]["model_name"] == "fake-model"


async def test_fetching_an_unknown_run_is_a_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/research-runs/run_missing")
    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"


async def test_csv_export_contains_only_approved_signals(
    client: httpx.AsyncClient,
) -> None:
    run = await _completed_run(client)
    run_id = run["run_id"]
    signal_id = run["signals"][0]["signal_id"]  # type: ignore[index]

    await client.patch(
        f"/api/v1/research-runs/{run_id}/signals/{signal_id}",
        json={"decision": "approved"},
    )

    response = await client.get(f"/api/v1/research-runs/{run_id}/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment; filename=" in response.headers["content-disposition"]

    lines = response.text.strip().splitlines()
    assert lines[0].startswith("Account,Domain,Run ID")
    assert len(lines) == 2  # header plus the single approved signal


async def test_openapi_document_is_generated(client: httpx.AsyncClient) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200

    paths = response.json()["paths"]
    for path in (
        "/api/v1/sheets/import",
        "/api/v1/accounts",
        "/api/v1/accounts/{account_id}/research",
        "/api/v1/research-runs/{run_id}",
        "/api/v1/research-runs/{run_id}/signals/{signal_id}",
        "/api/v1/research-runs/{run_id}/publish",
        "/api/v1/integrations/status",
        "/health/live",
        "/health/ready",
    ):
        assert path in paths, f"{path} missing from the OpenAPI document"


async def test_adding_an_account_through_the_api(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/accounts",
        json={
            "company_name": "Zara",
            "company_domain": "https://www.zara.com/",
            "target_persona": "Head of Logistics",
            "region": "Spain",
        },
    )
    assert response.status_code == 201

    body = response.json()
    assert body["account_id"] == "zara-com"
    assert body["company_domain"] == "zara.com"
    assert body["research_status"] == "pending"

    listed = await client.get("/api/v1/accounts")
    assert "zara-com" in {a["account_id"] for a in listed.json()}


async def test_a_new_account_can_be_researched_immediately(
    client: httpx.AsyncClient,
) -> None:
    await client.post(
        "/api/v1/accounts", json={"company_name": "Zara", "company_domain": "zara.com"}
    )
    run = await client.post("/api/v1/accounts/zara-com/research", json={"max_sources": 1})

    assert run.status_code == 200
    assert run.json()["status"] == "completed"


async def test_an_invalid_domain_is_rejected_with_422(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/accounts",
        json={"company_name": "Nonsense", "company_domain": "not a domain at all"},
    )
    assert response.status_code == 422


async def test_a_blank_company_name_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/accounts", json={"company_name": "", "company_domain": "zara.com"}
    )
    assert response.status_code == 422
