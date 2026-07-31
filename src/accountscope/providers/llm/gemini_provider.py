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
                user_message="The cloud model request failed. Check the API key and retry.",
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
