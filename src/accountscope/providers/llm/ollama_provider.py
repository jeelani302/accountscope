"""Local inference through Ollama.

The response schema is passed to Ollama's ``format`` parameter, so decoding is
constrained to valid JSON for that schema. This matters a great deal with a
14B local model: without it, a meaningful share of responses come back as prose
around the JSON, and the repair loop ends up doing the work of a grammar.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from ollama import AsyncClient, ResponseError

from accountscope.errors import LLMUnavailableError
from accountscope.logging import get_logger
from accountscope.providers.llm.base import LLMProvider

logger = get_logger(__name__)


class OllamaProvider(LLMProvider):
    def __init__(
        self,
        *,
        host: str = "http://localhost:11434",
        model: str = "phi4",
        timeout_seconds: float = 180.0,
        temperature: float = 0.1,
    ) -> None:
        self.host = host
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature

    def _client(self) -> AsyncClient:
        return AsyncClient(host=self.host, timeout=self.timeout_seconds)

    async def complete_json(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> str:
        try:
            response = await self._client().chat(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                format=schema,
                options={
                    # Near-zero temperature: this is extraction, not writing.
                    "temperature": self.temperature,
                    "num_ctx": 8192,
                },
                stream=False,
            )
        except ResponseError as exc:
            if exc.status_code == httpx.codes.NOT_FOUND:
                raise LLMUnavailableError(
                    f"Model {self.model_name!r} is not installed",
                    user_message=(
                        f"The model '{self.model_name}' is not installed. "
                        f"Run 'ollama pull {self.model_name}' and try again."
                    ),
                ) from exc
            raise LLMUnavailableError(f"Ollama returned an error: {exc}") from exc
        except (httpx.HTTPError, ConnectionError) as exc:
            raise LLMUnavailableError(f"Cannot reach Ollama at {self.host}: {exc}") from exc

        content = response.message.content or ""
        logger.info(
            "llm_call_complete",
            extra={
                "model": self.model_name,
                "prompt_chars": len(prompt),
                "response_chars": len(content),
                "eval_count": getattr(response, "eval_count", None),
            },
        )
        return content

    async def health(self) -> tuple[bool, str]:
        try:
            listed = await self._client().list()
        except (ResponseError, httpx.HTTPError, ConnectionError) as exc:
            return False, f"Cannot reach Ollama at {self.host}: {exc}"

        installed = {
            str(getattr(item, "model", "") or "").split(":")[0] for item in listed.models
        }
        wanted = self.model_name.split(":")[0]
        if wanted not in installed:
            return False, f"Model '{self.model_name}' is not installed (run: ollama pull {wanted})"
        return True, f"{self.model_name} ready"

    def __repr__(self) -> str:
        return f"OllamaProvider(host={self.host!r}, model={self.model_name!r})"


def schema_hint(schema: dict[str, Any]) -> str:
    """Compact schema rendering for inclusion in a prompt."""
    return json.dumps(schema, separators=(",", ":"))
