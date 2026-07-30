-- AccountScope local store. SQLite is deliberate: the run history has to survive
-- restarts and be inspectable with a single file, and nothing here needs a server.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    account_id          TEXT PRIMARY KEY,
    sheet_row_id        TEXT,
    company_name        TEXT NOT NULL,
    company_domain      TEXT NOT NULL,
    target_persona      TEXT NOT NULL DEFAULT '',
    region              TEXT,
    owner               TEXT,
    research_status     TEXT NOT NULL DEFAULT 'pending',
    last_researched_at  TEXT,
    latest_run_id       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts (research_status);

CREATE TABLE IF NOT EXISTS research_runs (
    run_id              TEXT PRIMARY KEY,
    account_id          TEXT NOT NULL REFERENCES accounts (account_id) ON DELETE CASCADE,
    request_id          TEXT NOT NULL,
    status              TEXT NOT NULL,
    dedupe_key          TEXT NOT NULL DEFAULT '',
    model_name          TEXT NOT NULL DEFAULT '',
    params_json         TEXT NOT NULL DEFAULT '{}',
    brief_json          TEXT,
    warnings_json       TEXT NOT NULL DEFAULT '[]',
    error               TEXT,
    timings_json        TEXT NOT NULL DEFAULT '{}',
    created_at          TEXT NOT NULL,
    completed_at        TEXT,
    published_at        TEXT,
    publish_error       TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_account ON research_runs (account_id, created_at DESC);
-- Powers duplicate-request detection: most recent completed run for a param set.
CREATE INDEX IF NOT EXISTS idx_runs_dedupe ON research_runs (dedupe_key, status, created_at DESC);

CREATE TABLE IF NOT EXISTS sources (
    source_id       TEXT NOT NULL,
    run_id          TEXT NOT NULL REFERENCES research_runs (run_id) ON DELETE CASCADE,
    title           TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL,
    source_type     TEXT NOT NULL DEFAULT 'other',
    retrieved_at    TEXT NOT NULL,
    extracted_text  TEXT NOT NULL DEFAULT '',
    snippet         TEXT NOT NULL DEFAULT '',
    query           TEXT NOT NULL DEFAULT '',
    fetch_status    TEXT NOT NULL DEFAULT 'ok',
    fetch_error     TEXT,
    PRIMARY KEY (run_id, source_id)
);

CREATE TABLE IF NOT EXISTS signals (
    signal_id           TEXT PRIMARY KEY,
    run_id              TEXT NOT NULL REFERENCES research_runs (run_id) ON DELETE CASCADE,
    signal_type         TEXT NOT NULL,
    statement           TEXT NOT NULL,
    classification      TEXT NOT NULL,
    confidence          TEXT NOT NULL,
    source_ids_json     TEXT NOT NULL DEFAULT '[]',
    review_status       TEXT NOT NULL DEFAULT 'pending',
    edited_statement    TEXT,
    reviewer_note       TEXT,
    validation_notes_json TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL,
    reviewed_at         TEXT,
    position            INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_signals_run ON signals (run_id, position);

-- Append-only audit of every human decision. Never updated, only inserted.
CREATE TABLE IF NOT EXISTS review_events (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id       TEXT NOT NULL REFERENCES signals (signal_id) ON DELETE CASCADE,
    run_id          TEXT NOT NULL,
    from_status     TEXT NOT NULL,
    to_status       TEXT NOT NULL,
    note            TEXT,
    edited_statement TEXT,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_review_events_run ON review_events (run_id, created_at);

-- Cached search results. Keeps demos alive when DuckDuckGo rate limits, and
-- avoids re-issuing identical queries during a retry.
CREATE TABLE IF NOT EXISTS search_cache (
    query_hash  TEXT PRIMARY KEY,
    query       TEXT NOT NULL,
    results_json TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
