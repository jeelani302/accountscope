"""Scripted LLM for tests.

Responses are queued and returned in order, so a test can script "invalid JSON
first, valid JSON second" to exercise the repair path, or two invalid responses
to exercise the failure path.
"""

from __future__ import annotations

import json
from collections import deque
from typing import Any

from pydantic import BaseModel

from accountscope.errors import LLMUnavailableError
from accountscope.providers.llm.base import LLMProvider


class FakeLLMProvider(LLMProvider):
    model_name = "fake-model"

    def __init__(
        self,
        responses: list[str | dict[str, Any] | BaseModel] | None = None,
        *,
        fail_with: Exception | None = None,
    ) -> None:
        self._responses: deque[str] = deque(
            self._serialize(response) for response in (responses or [])
        )
        self.fail_with = fail_with
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _serialize(response: str | dict[str, Any] | BaseModel) -> str:
        if isinstance(response, BaseModel):
            return response.model_dump_json()
        if isinstance(response, dict):
            return json.dumps(response)
        return response

    def queue(self, response: str | dict[str, Any] | BaseModel) -> None:
        self._responses.append(self._serialize(response))

    async def complete_json(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> str:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.fail_with:
            raise self.fail_with
        if not self._responses:
            raise AssertionError(
                f"FakeLLMProvider ran out of scripted responses on call {len(self.calls)}"
            )
        return self._responses.popleft()

    @property
    def call_count(self) -> int:
        return len(self.calls)

    @property
    def last_prompt(self) -> str:
        return self.calls[-1]["prompt"] if self.calls else ""

    async def health(self) -> tuple[bool, str]:
        if self.fail_with:
            raise LLMUnavailableError(str(self.fail_with))
        return True, "fake provider"
