"""Connection handling: thread isolation, atomic transactions, clean shutdown."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from accountscope.db.connection import Database


def test_initialize_is_idempotent_and_does_not_deadlock(tmp_path: Path) -> None:
    """Regression: `initialize` opens a connection while holding the init lock."""
    db = Database(tmp_path / "a.db")
    db.initialize()
    db.initialize()

    tables = {
        row["name"]
        for row in db.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert {"accounts", "research_runs", "sources", "signals", "review_events"} <= tables
    db.close()


def test_each_thread_gets_its_own_connection(tmp_path: Path) -> None:
    db = Database(tmp_path / "b.db")
    db.initialize()

    seen: list[int] = []
    lock = threading.Lock()

    def use_connection(_: int) -> None:
        conn = db.connection
        conn.execute("SELECT 1").fetchone()
        with lock:
            seen.append(id(conn))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(use_connection, range(8)))

    # SQLite objects are not shareable across threads, so distinct threads must
    # not receive the same connection.
    assert len(set(seen)) > 1
    db.close()


def test_close_releases_connections_opened_on_worker_threads(tmp_path: Path) -> None:
    db = Database(tmp_path / "c.db")
    db.initialize()

    opened: list[sqlite3.Connection] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: opened.append(db.connection), range(3)))

    db.close()

    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_close_is_safe_to_call_twice(tmp_path: Path) -> None:
    db = Database(tmp_path / "d.db")
    db.initialize()
    db.close()
    db.close()


def test_a_failing_transaction_rolls_the_whole_block_back(tmp_path: Path) -> None:
    db = Database(tmp_path / "e.db")
    db.initialize()

    with pytest.raises(RuntimeError), db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO accounts (account_id, company_name, company_domain,
                                  created_at, updated_at)
            VALUES ('x', 'X', 'x.com', '2026-01-01', '2026-01-01')
            """
        )
        raise RuntimeError("something went wrong halfway through")

    remaining = db.connection.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()
    assert remaining["n"] == 0
    db.close()


def test_foreign_keys_are_enforced(tmp_path: Path) -> None:
    db = Database(tmp_path / "f.db")
    db.initialize()

    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO research_runs (run_id, account_id, request_id, status, created_at)
            VALUES ('r1', 'no-such-account', 'req', 'completed', '2026-01-01')
            """
        )
    db.close()
