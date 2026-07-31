# AccountScope

[![CI](https://github.com/jeelani302/accountscope/actions/workflows/ci.yml/badge.svg)](https://github.com/jeelani302/accountscope/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](#licence)

**Evidence-backed account research for e-commerce GTM teams.**

**[Try the live app →](https://accountscope-7wqstf4nihelwbgnq6mcyu.streamlit.app/)**

![AccountScope workflow demo](docs/accountscope-demo.gif)

An SDR researching a named account spends 20–30 minutes per company reading job
boards, press releases and shipping policy pages, then pastes a paragraph into a
spreadsheet. AccountScope does the collection and drafting, separates what a
source actually *said* from what a model *inferred*, and requires a human to
approve each claim before any of it reaches the sales team's sheet.

It is not a chatbot. It is a structured workflow tool with a queue, a review
gate, and an audit trail.

```mermaid
flowchart LR
    A[Google Sheets<br/>account list] --> B[Account queue]
    B --> C[Web research<br/>search + fetch]
    C --> D[Signal extraction<br/>local LLM]
    D --> E[Evidence validation<br/>deterministic]
    E --> F[Account brief]
    F --> G{Human review<br/>approve / edit / reject}
    G -->|approved only| H[Published to Sheets]
    G -->|rejected| I[Discarded]
```

---

## What makes it more than an LLM wrapper

**Claims are checked against the sources they cite.** After the model extracts
signals, a deterministic validator ([`services/evidence.py`](src/accountscope/services/evidence.py))
re-reads the retrieved page text and:

- drops any signal citing a source id that does not exist in the run;
- measures how much of the claim's wording actually appears in the cited text,
  dropping unsupported claims and demoting weakly supported "facts" to inferences;
- caps confidence at medium unless two *distinct domains* corroborate the claim;
- removes near-duplicates and anything outside the requested categories.

Every action is recorded and shown to the reviewer, so an approval is an informed
decision rather than a rubber stamp.

**Confidence is computed, not self-reported.** A model asked to rate its own
confidence says "high". The brief's overall confidence is derived from how many
independent sources survived validation.

**Nothing is published without a human.** Signals are created `pending`. Publish
refuses to run with zero approvals, and writes only approved or edited signals —
this is enforced in the service and covered by a dedicated test.

**Publishing is separate from research.** If Google Sheets is down, the run is
already saved; you retry the publish alone. Expensive work is never repeated
because of an integration outage.

**One core, three interfaces.** The business logic lives in plain Python
services. The FastAPI routes, the Streamlit dashboard and the MCP server are all
thin callers of the same objects — which is also why the entire test suite runs
with no network, no model and no credentials.

---

## Architecture

```
Streamlit dashboard ─┐
FastAPI routes ──────┼──→ services/ ──→ providers/ ──→ SQLite
MCP server ──────────┘                       │
                                             ├── search   (DuckDuckGo, cached, or fixture)
                                             ├── fetch    (httpx + trafilatura, or fixture)
                                             ├── llm      (Ollama, or fake)
                                             └── sheets   (Google, or CSV)
```

Each provider is a `Protocol` with a real implementation and a test double. The
composition root ([`container.py`](src/accountscope/container.py)) is the only
place that decides which is which.

```
src/accountscope/
├── config.py            env-driven settings, every value defaulted
├── logging.py           JSON logs with a request id carried via contextvar
├── errors.py            domain exceptions carrying user-facing messages
├── container.py         composition root
├── models/              Pydantic domain models
├── providers/           search · fetch · llm · sheets (+ doubles)
├── services/            research · evidence · review · sheets · notify · export
├── prompts/             prompts as reviewable .md files, not string literals
├── db/                  schema.sql + repository (stdlib sqlite3, no ORM)
├── api/                 FastAPI routes, schemas, DI
├── mcp/                 MCP server — five tools, no logic
└── dashboard/           Streamlit, five screens
```

---

## Quickstart

```bash
ollama serve &            # in its own terminal
ollama pull phi4

python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

uvicorn accountscope.api.app:app --reload            # terminal 1
streamlit run src/accountscope/dashboard/app.py      # terminal 2
```

Open http://localhost:8501 → **Account Queue** → **Import from sheet**.

No credentials are needed to start: the CSV sheets provider creates a starter
account list of five real e-commerce brands, so the first research run returns
real sources. See [SETUP.md](SETUP.md) to connect a real Google Sheet, Slack, or
an MCP client.

### Deploy free on Streamlit Community Cloud

1. Create an app from this GitHub repository.
2. Set the entrypoint to `src/accountscope/dashboard/app.py` and Python to 3.12.
3. In **Advanced settings -> Secrets**, add:

   ```toml
   GEMINI_API_KEY = "your-key"
   ```

The hosted dashboard starts the FastAPI service in the same app process and uses
Gemini 2.5 Flash for structured extraction. Local development continues to use
Ollama by default. Community Cloud storage is ephemeral, so hosted demo data may
reset when the app restarts.

---

## The five screens

| Screen | What it does |
| --- | --- |
| **Account Queue** | Accounts imported from the sheet, with status and last-researched time. Research / Retry / Results / Brief. |
| **Research** | A structured form — company, persona, region, signal-category checkboxes, source cap — not a prompt box. |
| **Review** | Verified facts, inferences and research gaps in separate sections. Every claim links to its source and shows what the validator changed. Approve, edit or reject each one. |
| **Account Brief** | Summary, implications, conversation angle, two discovery questions, gaps, confidence. Publish or export CSV. |
| **Run History** | Model used, per-stage latency, sources used and failed, review state, publish state. |

---

## API

```
POST  /api/v1/sheets/import                                  import accounts
GET   /api/v1/accounts                                       the queue
POST  /api/v1/accounts                                       add one account by hand
POST  /api/v1/accounts/{account_id}/research                 run the pipeline
GET   /api/v1/research-runs/{run_id}                         one run
PATCH /api/v1/research-runs/{run_id}/signals/{signal_id}     approve / edit / reject
POST  /api/v1/research-runs/{run_id}/publish                 publish approved only
GET   /api/v1/research-runs/{run_id}/export                  CSV fallback
GET   /api/v1/integrations/status                            drives the status strip
GET   /health/live   GET /health/ready
```

Interactive docs at http://localhost:8000/docs.

Research is synchronous. With a capped source count and hard timeouts the wait
is bounded, so a queue would add moving parts this workload does not need.
Measured on an M-series Mac with `phi4`: **40–60 s** per account, of which
roughly 70% is model inference.

Every response carries an `X-Request-ID` that appears in every log line for that
request. Domain failures return a typed body:

```json
{
  "code": "sheets_unavailable",
  "message": "The research run was saved locally but could not be published. Retry publishing without rerunning research.",
  "request_id": "b3f1a2c4d5e6f708"
}
```

---

## Failure handling

Failures are visible and actionable, never a stack trace:

| Situation | What the user sees |
| --- | --- |
| Search returns nothing | "Web search returned no usable sources. Try again or enter a source URL manually." |
| Some pages blocked | "2 of 5 sources could not be fetched. The brief was generated using the remaining 3 sources." |
| Model emits invalid JSON | One automatic repair attempt; if that fails, "The model returned an invalid structure." |
| Sheets unreachable | "The research run was saved locally but could not be published. Retry publishing without rerunning research." |
| Ollama not running | "The local model is not reachable. Start it with 'ollama serve' and try again." |

Partial failures degrade rather than abort: a run continues on the sources that
did load, and says so.

---

## Testing

```bash
pytest                      # 154 tests
pytest --cov=accountscope   # with coverage
ruff check . && mypy        # lint, and mypy --strict
```

The suite needs **no network, no Ollama and no credentials** — every external
dependency has a test double behind the same protocol as the real one. What is
covered:

- the full pipeline: search → fetch → extract → validate → compose;
- all five failure states above, each asserted on the message the user sees;
- the evidence validator, rule by rule (unknown sources, unsupported claims,
  tense-insensitive matching, single-domain confidence caps, duplicates);
- the review state machine and its audit trail;
- **the invariant that publish writes approved signals only**;
- duplicate-request detection and force-refresh;
- the API surface, driven through the real ASGI app;
- the MCP tools, driven through the server's own dispatch;
- that logs go to stderr — the MCP server speaks JSON-RPC over stdout, and a log
  line there corrupts the protocol.

---

## Configuration

Everything is env-driven with a working default; see [`.env.example`](.env.example).

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_MODEL` | `phi4` | Local model used for extraction and the brief |
| `SHEETS_PROVIDER` | `csv` | `csv` (no credentials) or `google` |
| `RESEARCH_DEFAULT_MAX_SOURCES` | `6` | Sources per run; the hard ceiling is separate |
| `DUPLICATE_WINDOW_MINUTES` | `10` | Reuse an identical recent run instead of repeating it |
| `SEARCH_CACHE_TTL_HOURS` | `24` | Cache search results — DuckDuckGo rate limits aggressively |
| `FETCH_RESPECT_ROBOTS` | `true` | Honour robots.txt when fetching pages |
| `MANUAL_RESEARCH_BASELINE_MINUTES` | `25` | Baseline used to report time saved |
| `SLACK_WEBHOOK_URL` | *(blank)* | Optional; disabled when unset |

---

## Design decisions

**SQLite, not Postgres.** The run history must survive restarts and be
inspectable as one file. Nothing here needs a server.

**Stdlib `sqlite3`, no ORM.** The schema is small and fixed, and reads better as
SQL than as model classes. All SQL is confined to the repository.

**Prompts as `.md` files.** A prompt change is a behaviour change and should
show up in a pull request like any other diff.

**JSON-schema constrained decoding.** The response schema is passed to Ollama's
`format` parameter, so decoding is restricted to valid JSON for that schema.
With a 14B local model this matters a great deal — without it, a meaningful
share of responses arrive as prose wrapped around the JSON.

**Required fields, not defaulted ones.** Pydantic lists only non-defaulted
fields as `required` in the JSON schema, and that list is what constrained
decoding enforces. A defaulted field is one the model is free to omit — and it
will. `BriefDraft` is strict on the way in; `AccountBrief` regains defaults
because it is assembled in code.

**The dashboard talks HTTP, not Python.** It could import the services directly.
Going over the API keeps the separation honest and means the dashboard can point
at a remote deployment unchanged.

**Real companies in the sample data.** The spec's illustrative `UrbanCart` and
`StyleHub` return nothing from a live web search, which would make the first run
look broken. The starter list uses real public brands; the fictional names live
in test fixtures.

---

## Limitations

Stated plainly, because they are real:

- **Small-model extraction is imperfect.** `phi4` will occasionally file an
  executive appointment under "hiring" or phrase an inference as a fact. The
  evidence validator catches unsupported claims; category judgement is left to
  the reviewer. That is the design, not a workaround.
- **Lexical overlap is not entailment.** The validator catches claims whose
  wording is absent from the source. It cannot catch a fluent, well-worded claim
  that contradicts its source.
- **DuckDuckGo rate limits.** Mitigated with backoff and a 24-hour cache, but
  heavy sequential use will still hit it; the UI shows this rather than hiding it.
- **Single-user.** No authentication, by design — this is an internal tool for a
  small GTM team.
- **Docker is validated in CI, not on the development machine.** Docker is not
  installed locally, so the image is built and started by the CI `docker build`
  job, which asserts the running container serves `/health/live`.

---

## Licence

MIT
