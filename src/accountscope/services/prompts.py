"""Prompt loading and rendering.

Prompts live in ``prompts/*.md`` rather than in string literals so they can be
reviewed and diffed like any other artefact — a prompt change is a behaviour
change and deserves to show up in a pull request. ``string.Template`` is used
instead of ``str.format`` because prompt text contains braces.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from string import Template

from accountscope.models.signal import SignalCategory, StoredSignal
from accountscope.models.source import SourceRecord

# Per-source excerpt ceiling. Six sources at this size sit comfortably inside an
# 8k context window alongside the instructions.
MAX_SOURCE_CHARS = 2_500


@lru_cache(maxsize=16)
def load_prompt(name: str) -> str:
    return resources.files("accountscope.prompts").joinpath(name).read_text(encoding="utf-8")


def _render(name: str, **values: str) -> str:
    return Template(load_prompt(name)).safe_substitute(**values)


def format_sources(sources: list[SourceRecord]) -> str:
    """Number every excerpt so the model has a concrete id to cite."""
    blocks: list[str] = []
    for source in sources:
        excerpt = source.extracted_text[:MAX_SOURCE_CHARS].strip()
        if len(source.extracted_text) > MAX_SOURCE_CHARS:
            excerpt += " […truncated]"
        blocks.append(
            f"[{source.source_id}] {source.title or source.url}\n"
            f"URL: {source.url}\n"
            f"Retrieved: {source.retrieved_at:%Y-%m-%d}\n"
            f"---\n{excerpt}\n"
        )
    return "\n".join(blocks)


def _format_signals(signals: list[StoredSignal]) -> str:
    if not signals:
        return "(none)"
    return "\n".join(
        f"- [{s.signal_type.value}] {s.statement} "
        f"(confidence: {s.confidence.value}; sources: {', '.join(s.source_ids)})"
        for s in signals
    )


def extraction_system_prompt() -> str:
    return load_prompt("extract_signals.system.md")


def extraction_user_prompt(
    *,
    company: str,
    domain: str,
    persona: str,
    region: str | None,
    categories: list[SignalCategory],
    sources: list[SourceRecord],
) -> str:
    return _render(
        "extract_signals.user.md",
        company=company,
        domain=domain,
        persona=persona or "not specified",
        region=region or "not specified",
        categories="\n".join(f"- {c.value} ({c.label})" for c in categories),
        sources=format_sources(sources),
    )


def brief_system_prompt() -> str:
    return load_prompt("compose_brief.system.md")


def brief_user_prompt(
    *,
    company: str,
    domain: str,
    persona: str,
    region: str | None,
    facts: list[StoredSignal],
    inferences: list[StoredSignal],
    source_count: int,
    domain_count: int,
    missing: list[SignalCategory],
) -> str:
    return _render(
        "compose_brief.user.md",
        company=company,
        domain=domain,
        persona=persona or "not specified",
        region=region or "not specified",
        facts=_format_signals(facts),
        inferences=_format_signals(inferences),
        source_count=str(source_count),
        domain_count=str(domain_count),
        missing="\n".join(f"- {c.label}" for c in missing) or "(none)",
    )
