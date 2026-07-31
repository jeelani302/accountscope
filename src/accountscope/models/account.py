"""Accounts: the rows the sales team maintains in their sheet."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def normalize_domain(raw: str) -> str:
    """``https://www.UrbanCart.com/about?x=1`` -> ``urbancart.com``."""
    value = raw.strip().lower()
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value)
    value = value.split("/", 1)[0].split("?", 1)[0]
    value = value.removeprefix("www.")
    return value.rstrip(".")


def account_id_for(domain: str) -> str:
    """One account per domain — re-importing a sheet must not duplicate rows."""
    return _SLUG_RE.sub("-", normalize_domain(domain)).strip("-")


def validate_domain(raw: str) -> str:
    """Normalize and check a company domain, raising ValueError if it is not one.

    Shared with the API request models so a domain typed into the dashboard is
    rejected at the request boundary — where Pydantic turns it into a 422 with a
    readable message — rather than blowing up inside a handler as a 500.
    """
    domain = normalize_domain(raw)
    if not _DOMAIN_RE.match(domain):
        raise ValueError(f"{raw!r} is not a valid company domain")
    return domain


class ResearchStatus(StrEnum):
    PENDING = "pending"
    RESEARCHING = "researching"
    RESEARCHED = "researched"  # run finished, waiting on a human
    REVIEWED = "reviewed"  # human has ruled on the signals
    PUBLISHED = "published"
    FAILED = "failed"


class AccountInput(BaseModel):
    """An account as it arrives from a sheet row or an API caller."""

    model_config = ConfigDict(extra="ignore")

    sheet_row_id: str | None = None
    company_name: str = Field(min_length=1, max_length=200)
    company_domain: str = Field(min_length=3, max_length=253)
    target_persona: str = Field(default="", max_length=200)
    region: str | None = Field(default=None, max_length=100)
    owner: str | None = Field(default=None, max_length=120)

    @field_validator("company_domain")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return validate_domain(value)

    @field_validator("company_name", "target_persona")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return " ".join(value.split())


class Account(AccountInput):
    """A persisted account, keyed by a stable id derived from its domain."""

    account_id: str
    research_status: ResearchStatus = ResearchStatus.PENDING
    last_researched_at: datetime | None = None
    latest_run_id: str | None = None

    @property
    def display_persona(self) -> str:
        return self.target_persona or "—"
