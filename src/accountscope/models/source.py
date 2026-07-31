"""Sources: the evidence a signal must point at.

A signal with no retrievable source is an opinion, so every source records how
it was found, whether the fetch actually succeeded, and why it failed if not.
Failed sources are kept rather than dropped — the UI has to be able to say
"two sources could not be fetched".
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, computed_field

# Hosts whose pages are almost always the company talking about itself vs.
# someone else talking about them. Used only to label sources for the reviewer.
_JOB_BOARDS = ("linkedin.com", "indeed.", "greenhouse.io", "lever.co", "workable.com",
               "naukri.com", "glassdoor.")
_NEWS_HINTS = ("techcrunch.", "reuters.", "bloomberg.", "economictimes.", "forbes.",
               "businesswire.", "prnewswire.", "retaildive.", "yourstory.", "inc42.")


class SourceType(StrEnum):
    COMPANY_SITE = "company_site"
    JOB_BOARD = "job_board"
    NEWS = "news"
    OTHER = "other"


class FetchStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class SearchHit(BaseModel):
    """A raw search result, before any page has been retrieved."""

    title: str
    url: str
    snippet: str = ""
    query: str = ""


class SourceRecord(BaseModel):
    """A source after retrieval was attempted."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    title: str
    url: str
    source_type: SourceType = SourceType.OTHER
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    extracted_text: str = ""
    snippet: str = ""
    query: str = ""
    fetch_status: FetchStatus = FetchStatus.OK
    fetch_error: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def domain(self) -> str:
        return urlparse(self.url).netloc.removeprefix("www.")

    @property
    def word_count(self) -> int:
        return len(self.extracted_text.split())

    @property
    def is_usable(self) -> bool:
        """Whether this source contributed evidence.

        Decided solely by ``fetch_status``. The fetcher already rejects pages
        with too little readable text, so a source marked OK is one that passed
        that bar. Re-checking ``word_count`` here would be wrong as well as
        redundant: list views load sources without their text to keep responses
        small, which would make every source look empty.
        """
        return self.fetch_status is FetchStatus.OK


def classify_source(url: str, company_domain: str) -> SourceType:
    """Label a source so the reviewer can weigh first-party vs third-party claims."""
    host = urlparse(url).netloc.lower().removeprefix("www.")
    company = company_domain.lower().removeprefix("www.")

    if company and (host == company or host.endswith(f".{company}")):
        return SourceType.COMPANY_SITE
    if any(board in host for board in _JOB_BOARDS):
        return SourceType.JOB_BOARD
    if any(news in host for news in _NEWS_HINTS):
        return SourceType.NEWS
    return SourceType.OTHER
