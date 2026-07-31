"""Cloud structured inference through the Gemini API."""

from __future__ import annotations

from typing import Any

from google import genai
from google.genai import types

from accountscope.errors import LLMUnavailableError
from accountscope.logging import get_logger
from accountscope.providers.llm.base import LLMProvider

logger = get_logger(__name__)


def inline_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Return an equivalent schema with ``$defs``/``$ref`` resolved inline.

    Pydantic emits a ``$ref`` into ``$defs`` for every nested model and enum, so
    ``SignalExtraction`` arrives here as a reference graph rather than a literal
    schema. Gemini's structured-output support for references is inconsistent
    across models and API versions, and a rejection surfaces as an opaque 400.
    Inlining sidesteps the question entirely: the resulting schema is
    semantically identical and self-contained.
    """
    defs = schema.get("$defs")
    if not defs:
        return schema

    def resolve(node: Any, seen: frozenset[str]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref.removeprefix("#/$defs/")
                if name in seen:
                    # Only reachable for self-referential models, which this
                    # project does not have. Degrade rather than recurse forever.
                    return {"type": "object"}
                target = resolve(defs.get(name, {}), seen | {name})
                siblings = {k: v for k, v in node.items() if k != "$ref"}
                return {**target, **siblings}
            return {k: resolve(v, seen) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(item, seen) for item in node]
        return node

    resolved: dict[str, Any] = resolve(
        {k: v for k, v in schema.items() if k != "$defs"}, frozenset()
    )
    return resolved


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

    async def _complete(self, system: str, prompt: str, schema: dict[str, Any]) -> str:
        client = self._client()
        try:
            response = await client.aio.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_json_schema=inline_schema_refs(schema),
                    temperature=self.temperature,
                ),
            )
            return response.text or ""
        finally:
            await client.aio.aclose()

    async def complete_json(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> str:
        if not self.api_key:
            raise LLMUnavailableError(
                "GEMINI_API_KEY is not configured",
                user_message="The cloud model is not configured. Add a Gemini API key and retry.",
            )
        try:
            content = await self._complete(system, prompt, schema)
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
