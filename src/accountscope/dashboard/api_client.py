"""HTTP client the dashboard uses to talk to the API.

The dashboard deliberately does not import the services directly. Going over
HTTP keeps the separation honest — if a route is missing or a response shape
drifts, the UI breaks in an obvious way instead of quietly reaching around the
API. It also means the dashboard can point at a remote deployment unchanged.
"""

from __future__ import annotations

from typing import Any

import httpx

DEFAULT_TIMEOUT = 30.0
# Research is synchronous and runs two local model calls, so it needs its own
# much longer budget.
RESEARCH_TIMEOUT = 600.0


class ApiError(Exception):
    """An error the API reported, carrying the message written for the user."""

    def __init__(self, message: str, *, code: str = "error", detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.detail = detail


class ApiClient:
    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        try:
            response = httpx.request(
                method,
                f"{self.base_url}{path}",
                json=json,
                params=params,
                timeout=timeout or self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ApiError(
                f"Could not reach the API at {self.base_url}. Is it running?",
                code="api_unreachable",
                detail=str(exc),
            ) from exc

        if response.status_code >= 400:
            raise self._to_error(response)
        return response.json()

    @staticmethod
    def _to_error(response: httpx.Response) -> ApiError:
        try:
            body = response.json()
        except ValueError:
            return ApiError(f"API error {response.status_code}", detail=response.text[:500])

        if isinstance(body, dict) and "message" in body:
            return ApiError(
                str(body["message"]),
                code=str(body.get("code", "error")),
                detail=str(body.get("detail", "")),
            )
        # FastAPI validation errors have a different shape.
        return ApiError(f"API error {response.status_code}", detail=str(body)[:500])

    # ── Endpoints ────────────────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        return dict(self._request("GET", "/health/live", timeout=5.0))

    def integrations(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Fetch integration status. ``force_refresh`` re-probes instead of
        reusing the server-side cache, for an explicit user request."""
        return dict(
            self._request(
                "GET",
                "/api/v1/integrations/status",
                params={"refresh": "true"} if force_refresh else None,
                timeout=30.0,
            )
        )

    def import_accounts(self) -> dict[str, Any]:
        return dict(self._request("POST", "/api/v1/sheets/import", timeout=60.0))

    def list_accounts(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/api/v1/accounts"))

    def add_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request("POST", "/api/v1/accounts", json=payload, timeout=60.0))

    def research(self, account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(
            self._request(
                "POST",
                f"/api/v1/accounts/{account_id}/research",
                json=payload,
                timeout=RESEARCH_TIMEOUT,
            )
        )

    def get_run(self, run_id: str) -> dict[str, Any]:
        return dict(self._request("GET", f"/api/v1/research-runs/{run_id}"))

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(self._request("GET", "/api/v1/research-runs", params={"limit": limit}))

    def review_signal(
        self,
        run_id: str,
        signal_id: str,
        decision: str,
        *,
        edited_statement: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        return dict(
            self._request(
                "PATCH",
                f"/api/v1/research-runs/{run_id}/signals/{signal_id}",
                json={
                    "decision": decision,
                    "edited_statement": edited_statement,
                    "note": note,
                },
            )
        )

    def approve_all(self, run_id: str) -> dict[str, Any]:
        return dict(self._request("POST", f"/api/v1/research-runs/{run_id}/approve-all"))

    def publish(self, run_id: str) -> dict[str, Any]:
        return dict(
            self._request("POST", f"/api/v1/research-runs/{run_id}/publish", timeout=60.0)
        )

    def export_csv(self, run_id: str, *, approved_only: bool = True) -> str:
        try:
            response = httpx.get(
                f"{self.base_url}/api/v1/research-runs/{run_id}/export",
                params={"approved_only": approved_only},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ApiError("Could not reach the API to export.", detail=str(exc)) from exc

        if response.status_code >= 400:
            raise self._to_error(response)
        return response.text
