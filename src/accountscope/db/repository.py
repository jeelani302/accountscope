"""Persistence for accounts, runs, sources, signals and review history.

All SQL lives here; services never touch a cursor. Writes that span tables go
through a single transaction so a run and its evidence can never be half-saved.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from accountscope.db.connection import Database
from accountscope.models.account import Account, AccountInput, ResearchStatus, account_id_for
from accountscope.models.brief import AccountBrief
from accountscope.models.run import ResearchRequest, ResearchRun, RunStatus, StageTimings
from accountscope.models.signal import ReviewStatus, StoredSignal
from accountscope.models.source import SearchHit, SourceRecord

__all__ = ["Repository", "account_id_for"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ── Accounts ─────────────────────────────────────────────────────────

    def upsert_account(self, account: AccountInput) -> Account:
        """Insert or refresh an account, preserving its research state on re-import."""
        account_id = account_id_for(account.company_domain)
        now = _now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO accounts (account_id, sheet_row_id, company_name, company_domain,
                                      target_persona, region, owner, research_status,
                                      created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT (account_id) DO UPDATE SET
                    sheet_row_id   = COALESCE(excluded.sheet_row_id, accounts.sheet_row_id),
                    company_name   = excluded.company_name,
                    target_persona = excluded.target_persona,
                    region         = COALESCE(excluded.region, accounts.region),
                    owner          = COALESCE(excluded.owner, accounts.owner),
                    updated_at     = excluded.updated_at
                """,
                (
                    account_id,
                    account.sheet_row_id,
                    account.company_name,
                    account.company_domain,
                    account.target_persona,
                    account.region,
                    account.owner,
                    now,
                    now,
                ),
            )
        stored = self.get_account(account_id)
        assert stored is not None
        return stored

    def get_account(self, account_id: str) -> Account | None:
        row = self.db.connection.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        return self._row_to_account(row) if row else None

    def list_accounts(self, status: ResearchStatus | None = None) -> list[Account]:
        sql = "SELECT * FROM accounts"
        params: tuple[Any, ...] = ()
        if status is not None:
            sql += " WHERE research_status = ?"
            params = (status.value,)
        sql += " ORDER BY company_name COLLATE NOCASE"
        rows = self.db.connection.execute(sql, params).fetchall()
        return [self._row_to_account(row) for row in rows]

    def set_account_status(
        self,
        account_id: str,
        status: ResearchStatus,
        *,
        last_researched_at: datetime | None = None,
        latest_run_id: str | None = None,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE accounts
                   SET research_status    = ?,
                       last_researched_at = COALESCE(?, last_researched_at),
                       latest_run_id      = COALESCE(?, latest_run_id),
                       updated_at         = ?
                 WHERE account_id = ?
                """,
                (status.value, _iso(last_researched_at), latest_run_id, _now(), account_id),
            )

    @staticmethod
    def _row_to_account(row: sqlite3.Row) -> Account:
        return Account(
            account_id=row["account_id"],
            sheet_row_id=row["sheet_row_id"],
            company_name=row["company_name"],
            company_domain=row["company_domain"],
            target_persona=row["target_persona"],
            region=row["region"],
            owner=row["owner"],
            research_status=ResearchStatus(row["research_status"]),
            last_researched_at=_parse_dt(row["last_researched_at"]),
            latest_run_id=row["latest_run_id"],
        )

    # ── Runs ─────────────────────────────────────────────────────────────

    def save_run(self, run: ResearchRun) -> None:
        """Write the run and all of its evidence atomically."""
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO research_runs (run_id, account_id, request_id, status, dedupe_key,
                                           model_name, params_json, brief_json, warnings_json,
                                           error, timings_json, created_at, completed_at,
                                           published_at, publish_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (run_id) DO UPDATE SET
                    status        = excluded.status,
                    model_name    = excluded.model_name,
                    brief_json    = excluded.brief_json,
                    warnings_json = excluded.warnings_json,
                    error         = excluded.error,
                    timings_json  = excluded.timings_json,
                    completed_at  = excluded.completed_at,
                    published_at  = excluded.published_at,
                    publish_error = excluded.publish_error
                """,
                (
                    run.run_id,
                    run.account_id,
                    run.request_id,
                    run.status.value,
                    run.dedupe_key,
                    run.model_name,
                    run.params.model_dump_json(),
                    run.brief.model_dump_json() if run.brief else None,
                    json.dumps(run.warnings),
                    run.error,
                    run.timings.model_dump_json(),
                    _iso(run.created_at),
                    _iso(run.completed_at),
                    _iso(run.published_at),
                    run.publish_error,
                ),
            )

            conn.execute("DELETE FROM sources WHERE run_id = ?", (run.run_id,))
            conn.executemany(
                """
                INSERT INTO sources (source_id, run_id, title, url, source_type, retrieved_at,
                                     extracted_text, snippet, query, fetch_status, fetch_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s.source_id,
                        run.run_id,
                        s.title,
                        s.url,
                        s.source_type.value,
                        _iso(s.retrieved_at),
                        s.extracted_text,
                        s.snippet,
                        s.query,
                        s.fetch_status.value,
                        s.fetch_error,
                    )
                    for s in run.sources
                ],
            )

            # Signals are replaced wholesale only while the run is being written;
            # review state is updated in place afterwards by `update_signal_review`.
            conn.execute("DELETE FROM signals WHERE run_id = ?", (run.run_id,))
            conn.executemany(
                """
                INSERT INTO signals (signal_id, run_id, signal_type, statement, classification,
                                     confidence, source_ids_json, review_status, edited_statement,
                                     reviewer_note, validation_notes_json, created_at,
                                     reviewed_at, position)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s.signal_id,
                        run.run_id,
                        s.signal_type.value,
                        s.statement,
                        s.classification.value,
                        s.confidence.value,
                        json.dumps(s.source_ids),
                        s.review_status.value,
                        s.edited_statement,
                        s.reviewer_note,
                        json.dumps(s.validation_notes),
                        _iso(s.created_at),
                        _iso(s.reviewed_at),
                        position,
                    )
                    for position, s in enumerate(run.signals)
                ],
            )

    def get_run(self, run_id: str, *, include_text: bool = True) -> ResearchRun | None:
        row = self.db.connection.execute(
            "SELECT * FROM research_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return self._row_to_run(row, include_text=include_text) if row else None

    def list_runs(self, account_id: str | None = None, limit: int = 50) -> list[ResearchRun]:
        """History view: skips page text, which is large and never shown in a list."""
        sql = "SELECT * FROM research_runs"
        params: tuple[Any, ...] = ()
        if account_id:
            sql += " WHERE account_id = ?"
            params = (account_id,)
        sql += " ORDER BY created_at DESC LIMIT ?"
        rows = self.db.connection.execute(sql, (*params, limit)).fetchall()
        return [self._row_to_run(row, include_text=False) for row in rows]

    def find_reusable_run(self, dedupe_key: str, within_minutes: int) -> ResearchRun | None:
        """Duplicate-request detection: a recent, successful, identical run."""
        if within_minutes <= 0:
            return None
        cutoff = (datetime.now(UTC) - timedelta(minutes=within_minutes)).isoformat()
        row = self.db.connection.execute(
            """
            SELECT * FROM research_runs
             WHERE dedupe_key = ? AND status = ? AND created_at >= ?
             ORDER BY created_at DESC LIMIT 1
            """,
            (dedupe_key, RunStatus.COMPLETED.value, cutoff),
        ).fetchone()
        return self._row_to_run(row, include_text=True) if row else None

    def mark_published(self, run_id: str, published_at: datetime) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE research_runs SET published_at = ?, publish_error = NULL WHERE run_id = ?",
                (_iso(published_at), run_id),
            )

    def mark_publish_failed(self, run_id: str, error: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE research_runs SET publish_error = ? WHERE run_id = ?", (error, run_id)
            )

    def _row_to_run(self, row: sqlite3.Row, *, include_text: bool) -> ResearchRun:
        run_id = row["run_id"]
        brief_json = row["brief_json"]
        return ResearchRun(
            run_id=run_id,
            account_id=row["account_id"],
            request_id=row["request_id"],
            status=RunStatus(row["status"]),
            dedupe_key=row["dedupe_key"],
            account=self.get_account(row["account_id"]),
            params=ResearchRequest.model_validate_json(row["params_json"]),
            model_name=row["model_name"],
            sources=self._load_sources(run_id, include_text=include_text),
            signals=self._load_signals(run_id),
            brief=AccountBrief.model_validate_json(brief_json) if brief_json else None,
            warnings=json.loads(row["warnings_json"]),
            error=row["error"],
            timings=StageTimings.model_validate_json(row["timings_json"]),
            created_at=_parse_dt(row["created_at"]) or datetime.now(UTC),
            completed_at=_parse_dt(row["completed_at"]),
            published_at=_parse_dt(row["published_at"]),
            publish_error=row["publish_error"],
        )

    def _load_sources(self, run_id: str, *, include_text: bool) -> list[SourceRecord]:
        text_col = "extracted_text" if include_text else "'' AS extracted_text"
        rows = self.db.connection.execute(
            f"""
            SELECT source_id, title, url, source_type, retrieved_at, {text_col},
                   snippet, query, fetch_status, fetch_error
              FROM sources WHERE run_id = ? ORDER BY rowid
            """,
            (run_id,),
        ).fetchall()
        return [
            SourceRecord(
                source_id=r["source_id"],
                title=r["title"],
                url=r["url"],
                source_type=r["source_type"],
                retrieved_at=_parse_dt(r["retrieved_at"]) or datetime.now(UTC),
                extracted_text=r["extracted_text"],
                snippet=r["snippet"],
                query=r["query"],
                fetch_status=r["fetch_status"],
                fetch_error=r["fetch_error"],
            )
            for r in rows
        ]

    def _load_signals(self, run_id: str) -> list[StoredSignal]:
        rows = self.db.connection.execute(
            "SELECT * FROM signals WHERE run_id = ? ORDER BY position", (run_id,)
        ).fetchall()
        return [self._row_to_signal(r) for r in rows]

    @staticmethod
    def _row_to_signal(row: sqlite3.Row) -> StoredSignal:
        return StoredSignal(
            signal_id=row["signal_id"],
            run_id=row["run_id"],
            signal_type=row["signal_type"],
            statement=row["statement"],
            classification=row["classification"],
            confidence=row["confidence"],
            source_ids=json.loads(row["source_ids_json"]),
            review_status=ReviewStatus(row["review_status"]),
            edited_statement=row["edited_statement"],
            reviewer_note=row["reviewer_note"],
            validation_notes=json.loads(row["validation_notes_json"]),
            created_at=_parse_dt(row["created_at"]) or datetime.now(UTC),
            reviewed_at=_parse_dt(row["reviewed_at"]),
        )

    # ── Review ───────────────────────────────────────────────────────────

    def get_signal(self, run_id: str, signal_id: str) -> StoredSignal | None:
        row = self.db.connection.execute(
            "SELECT * FROM signals WHERE run_id = ? AND signal_id = ?", (run_id, signal_id)
        ).fetchone()
        return self._row_to_signal(row) if row else None

    def update_signal_review(
        self,
        signal: StoredSignal,
        *,
        from_status: ReviewStatus,
    ) -> None:
        """Apply a review decision and append an immutable audit record."""
        now = _now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE signals
                   SET review_status    = ?,
                       edited_statement = ?,
                       reviewer_note    = ?,
                       reviewed_at      = ?
                 WHERE signal_id = ?
                """,
                (
                    signal.review_status.value,
                    signal.edited_statement,
                    signal.reviewer_note,
                    _iso(signal.reviewed_at) or now,
                    signal.signal_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO review_events (signal_id, run_id, from_status, to_status, note,
                                           edited_statement, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.signal_id,
                    signal.run_id,
                    from_status.value,
                    signal.review_status.value,
                    signal.reviewer_note,
                    signal.edited_statement,
                    now,
                ),
            )

    def count_review_events(self, run_id: str) -> int:
        row = self.db.connection.execute(
            "SELECT COUNT(*) AS n FROM review_events WHERE run_id = ?", (run_id,)
        ).fetchone()
        return int(row["n"])

    # ── Search cache ─────────────────────────────────────────────────────

    def get_cached_search(self, query_hash: str, ttl_hours: int) -> list[SearchHit] | None:
        if ttl_hours <= 0:
            return None
        cutoff = (datetime.now(UTC) - timedelta(hours=ttl_hours)).isoformat()
        row = self.db.connection.execute(
            "SELECT results_json FROM search_cache WHERE query_hash = ? AND created_at >= ?",
            (query_hash, cutoff),
        ).fetchone()
        if not row:
            return None
        return [SearchHit.model_validate(item) for item in json.loads(row["results_json"])]

    def put_cached_search(self, query_hash: str, query: str, hits: list[SearchHit]) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO search_cache (query_hash, query, results_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (query_hash) DO UPDATE SET
                    results_json = excluded.results_json,
                    created_at   = excluded.created_at
                """,
                (query_hash, query, json.dumps([h.model_dump() for h in hits]), _now()),
            )
