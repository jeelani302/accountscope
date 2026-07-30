"""Structured logging: JSON shape, request-id propagation, and stream choice."""

from __future__ import annotations

import io
import json
import logging

from accountscope.logging import (
    configure_logging,
    get_logger,
    get_request_id,
    new_request_id,
    request_context,
)


def _capture() -> tuple[io.StringIO, logging.Logger]:
    stream = io.StringIO()
    configure_logging("INFO", stream)
    return stream, get_logger("accountscope.test")


def _lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().strip().splitlines() if line]


def test_every_line_is_one_json_object() -> None:
    stream, logger = _capture()
    logger.info("something_happened", extra={"account_id": "urbancart-com", "count": 3})

    (record,) = _lines(stream)
    assert record["message"] == "something_happened"
    assert record["level"] == "INFO"
    assert record["logger"] == "accountscope.test"
    assert record["account_id"] == "urbancart-com"
    assert record["count"] == 3
    assert "timestamp" in record


def test_request_id_follows_the_call_without_being_passed() -> None:
    stream, logger = _capture()

    with request_context("req-123"):
        logger.info("inside")
    logger.info("outside")

    inside, outside = _lines(stream)
    assert inside["request_id"] == "req-123"
    assert "request_id" not in outside


def test_request_context_restores_the_previous_id() -> None:
    with request_context("outer"):
        with request_context("inner"):
            assert get_request_id() == "inner"
        assert get_request_id() == "outer"
    assert get_request_id() is None


def test_exceptions_are_serialized_into_the_record() -> None:
    stream, logger = _capture()
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("it_failed")

    (record,) = _lines(stream)
    assert "ValueError: boom" in str(record["exception"])


def test_logs_default_to_stderr_not_stdout() -> None:
    """The MCP server speaks JSON-RPC over stdout; a log line there corrupts it."""
    import sys

    configure_logging("INFO")
    (handler,) = logging.getLogger().handlers
    assert isinstance(handler, logging.StreamHandler)
    assert handler.stream is sys.stderr


def test_request_ids_are_unique() -> None:
    assert len({new_request_id() for _ in range(200)}) == 200
