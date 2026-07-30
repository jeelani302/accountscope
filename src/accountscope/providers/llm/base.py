"""LLM contract plus the structured-output helper every caller goes through.

The helper is where the spec's "one automatic repair attempt" lives. Keeping it
outside the Ollama client means the repair path is exercised by the fake
provider in tests, rather than only in production.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from accountscope.errors import InvalidModelOutputError
from accountscope.logging import get_logger

logger = get_logger(__name__)


class LLMProvider(Protocol):
    """A model that can be constrained to emit JSON matching a schema."""

    model_name: str

    async def complete_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
    ) -> str:
        """Return the raw model response, expected to be a JSON document."""
        ...

    async def health(self) -> tuple[bool, str]: ...


def _strip_code_fence(raw: str) -> str:
    """Small models sometimes wrap JSON in markdown despite the schema constraint."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else text
        text = text.removesuffix("```").strip()
        text = text.removeprefix("json").strip()
    return text


async def complete_model[T: BaseModel](
    provider: LLMProvider,
    *,
    system: str,
    prompt: str,
    response_model: type[T],
) -> T:
    """Get a validated Pydantic object from the model, with one repair attempt.

    Raises :class:`InvalidModelOutputError` when the repair also fails, which
    the UI renders as "The model returned an invalid structure."
    """
    schema = response_model.model_json_schema()
    raw = await provider.complete_json(system=system, prompt=prompt, schema=schema)

    try:
        return response_model.model_validate_json(_strip_code_fence(raw))
    except (ValidationError, ValueError) as exc:
        # Python unbinds `exc` at the end of the except block, so keep the text.
        first_error = str(exc)
        logger.warning(
            "model_output_invalid",
            extra={"model": provider.model_name, "error": first_error[:500]},
        )

    repair_prompt = (
        f"{prompt}\n\n"
        "Your previous response could not be parsed. It failed with:\n"
        f"{first_error[:1000]}\n\n"
        "Return only a single JSON object matching this schema. No prose, no markdown:\n"
        f"{json.dumps(schema)}"
    )
    repaired = await provider.complete_json(system=system, prompt=repair_prompt, schema=schema)

    try:
        result = response_model.model_validate_json(_strip_code_fence(repaired))
    except (ValidationError, ValueError) as repair_error:
        logger.error(
            "model_repair_failed",
            extra={"model": provider.model_name, "error": str(repair_error)[:500]},
        )
        raise InvalidModelOutputError(
            f"{response_model.__name__} could not be parsed after one repair attempt: "
            f"{repair_error}"
        ) from repair_error

    logger.info("model_output_repaired", extra={"model": provider.model_name})
    return result
