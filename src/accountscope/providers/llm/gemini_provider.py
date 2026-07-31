"""Cloud structured inference through the Gemini API."""

from __future__ import annotations

from typing import Any

import anyio
from google import genai
from google.genai import types

from accountscope.errors import LLMUnavailableError
from accountscope.logging import get_logger
from accountscope.providers.llm.base import LLMProvider

logger = get_logger(__name__)


def _gemini_user_error(exc: Exception) -> str:
    """Turn Google API failures into actionable messages without exposing secrets."""
    detail = str(exc).lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)

    if code in {401, 403} or "api key not valid" in detail or "invalid api key" in detail:
        return (
            "Gemini rejected this API key. Create a Google AI Studio key, "
            "save it, and reboot the app."
        )
    if code == 429 or "quota" in detail or "resource_exhausted" in detail:
        return (
            "Gemini quota is exhausted for this key. Check its Google AI Studio "
            "usage limits or use another key."
        )
    if code == 404 or "model not found" in detail:
        return "The configured Gemini model is unavailable for this API key or region."
    if code == 400 or "invalid_argument" in detail or "json schema" in detail:
        return (
            "Gemini rejected the structured-output request. The API key is present, "
            "but the request format was not accepted."
        )
    return (
        f"Gemini request failed ({type(exc).__name__}). "
        "Check Google AI Studio API access and retry."
    )


class GeminiProvider(LLMProvider):
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-2.5-flash",
        temperature: float = 0.1,
    ) -> None:
        self.api_key = api_key
        self.model_name = model
        self.temperature = temperature

    def _client(self) -> genai.Client:
        return genai.Client(api_key=self.api_key)

    def _complete_sync(self, system: str, prompt: str, schema: dict[str, Any]) -> str:
        response = self._client().models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema,
                temperature=self.temperature,
            ),
        )
        return response.text or ""

    async def complete_json(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> str:
        if not self.api_key:
            raise LLMUnavailableError(
                "GEMINI_API_KEY is not configured",
                user_message="The cloud model is not configured. Add a Gemini API key and retry.",
            )
        try:
            content = await anyio.to_thread.run_sync(
                self._complete_sync, system, prompt, schema
            )
        except Exception as exc:
            raise LLMUnavailableError(
                f"Gemini request failed: {type(exc).__name__}: {exc}",
                user_message=_gemini_user_error(exc),
            ) from exc

        logger.info(
            "llm_call_complete",
            extra={
                "model": self.model_name,
                "prompt_chars": len(prompt),
                "response_chars": len(content),
            },
        )
        return content

    async def health(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "Gemini API key is not configured"
        return True, f"{self.model_name} configured"
