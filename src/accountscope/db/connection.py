"""SQLite connection management.

Stdlib ``sqlite3``, no ORM: the schema is small, fixed, and easier to read as
SQL than as model classes. Connections are per-thread because FastAPI runs sync
repository work in a thread pool and SQLite objects are not shareable across
threads.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

from accountscope.logging import get_logger

logger = get_logger(__name__)


def _load_schema() -> str:
    return resources.files("accountscope.db").joinpath("schema.sql").read_text(encoding="utf-8")


class Database:
    """Owns the SQLite file and hands out thread-local connections."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialized = False
        # Every connection handed out, so shutdown can close the ones opened on
        # worker threads too — not just the caller's. This needs its own lock:
        # `initialize` holds `_init_lock` while opening a connection, so reusing
        # that lock here would deadlock on a non-reentrant Lock.
        self._registry_lock = threading.Lock()
        self._all: list[sqlite3.Connection] = []

    def _connect(self) -> sqlite3.Connection:
        if self.path.parent and str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(
            self.path,
            timeout=15.0,
            isolation_level=None,  # explicit transactions via the `transaction` helper
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        if str(self.path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @property
    def connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
            with self._registry_lock:
                self._all.append(conn)
        return conn

    def initialize(self) -> None:
        """Create the schema if it is missing. Idempotent and safe to call at startup."""
        with self._init_lock:
            if self._initialized:
                return
            self.connection.executescript(_load_schema())
            self._initialized = True
            logger.info("database_initialized", extra={"database_path": str(self.path)})

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a block atomically; any exception rolls the whole block back."""
        conn = self.connection
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    def close(self) -> None:
        """Close every connection, including those opened on worker threads."""
        with self._registry_lock:
            for conn in self._all:
                # Already closed, or closed from another thread — either is fine.
                with contextlib.suppress(sqlite3.Error):
                    conn.close()
            self._all.clear()
        self._local.conn = None
