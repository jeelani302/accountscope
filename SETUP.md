# Setup

AccountScope runs with **no credentials at all** using the CSV sheets provider.
Follow this guide only when you want it reading and writing a real Google Sheet.

---

## 1. Prerequisites

```bash
# Python 3.12 or newer
python3 --version

# Ollama, for local inference
brew install ollama          # macOS; see ollama.com for other platforms
ollama serve                 # leave running in its own terminal
ollama pull phi4             # ~9 GB, one time
```

Install the project:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Verify:

```bash
pytest                       # 154 tests, no network required
ruff check . && mypy         # lint and types
```

---

## 2. Run it

Two terminals:

```bash
# Terminal 1 — API
uvicorn accountscope.api.app:app --reload

# Terminal 2 — dashboard
streamlit run src/accountscope/dashboard/app.py
```

Open http://localhost:8501, go to **Account Queue**, and click **Import from
sheet**. With the default CSV provider this creates `data/sheets/accounts.csv`
with five real e-commerce companies, so research returns actual results
immediately.

The sidebar shows the health of every integration. If something is misconfigured
you will see it there before it costs you a research run.

> **Port already in use?** Pick another with `--port 8010`, and point the
> dashboard at it with `API_BASE_URL=http://localhost:8010`.

---

## 3. Google Sheets (optional, about 10 minutes)

Writing to a spreadsheet requires a credential — there is no keyless way to do
it. A **service account** is the shortest path: no OAuth consent screen, no user
login, no billing card. You share the sheet with a robot's email address, the
same way you would share it with a colleague.

### 3.1 Create the service account

1. Go to https://console.cloud.google.com and create a project (any name).
2. **APIs & Services → Library** → search **Google Sheets API** → **Enable**.
3. **APIs & Services → Credentials → Create credentials → Service account**.
   - Name it `accountscope`. Skip the optional role and access steps.
4. Open the new service account → **Keys** → **Add key** → **Create new key** →
   **JSON** → **Create**. A `.json` file downloads.

### 3.2 Install the key

```bash
mkdir -p credentials
mv ~/Downloads/your-project-*.json credentials/service-account.json
```

`credentials/` is gitignored. Never commit this file — it is a live credential.

### 3.3 Share your spreadsheet with it

1. Open `credentials/service-account.json` and copy the `client_email` value.
   It looks like `accountscope@your-project.iam.gserviceaccount.com`.
2. Create a Google Sheet (a blank one is fine — the worksheets are created for
   you on first use).
3. Click **Share**, paste that email, give it **Editor**, and send.

   Without this step every call fails with "spreadsheet not found". The service
   account can only see documents that have been shared with it.

4. Copy the spreadsheet id from its URL:

   ```
   https://docs.google.com/spreadsheets/d/1AbC...XyZ/edit
                                          ^^^^^^^^^^^ this part
   ```

### 3.4 Point AccountScope at it

In `.env`:

```bash
SHEETS_PROVIDER=google
GOOGLE_CREDENTIALS_PATH=credentials/service-account.json
GOOGLE_SPREADSHEET_ID=1AbC...XyZ
```

Restart the API. The sidebar should now read **Sheets (google) — Connected to
'<your sheet name>'**. Click **Import from sheet** and your accounts load.

### 3.5 The three worksheets

Created automatically with these headers:

| Worksheet | Columns |
| --- | --- |
| **Accounts** | Account ID, Company Name, Domain, Target Persona, Region, Owner, Research Status, Last Researched |
| **Research Results** | Account ID, Company Summary, Strongest Signal, Operational Implication, Recommended Angle, Discovery Questions, Confidence, Review Status |
| **Sources** | Account ID, Signal ID, Source Title, Source URL, Evidence Text, Classification, Confidence, Retrieved At |

Only **Company Name** and **Domain** are required to import a row. Rows missing
either are skipped with a logged warning rather than failing the whole import.

### Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| "That spreadsheet was not found" | The sheet was not shared with the service account's `client_email`. Share it as Editor. |
| "Google rejected the service account credentials" | Wrong or truncated JSON key, or the Sheets API was never enabled in step 3.1. |
| "Google credentials were not found at …" | `GOOGLE_CREDENTIALS_PATH` does not point at the file. Use a path relative to the repository root. |
| Publish fails but research is fine | Expected and by design. The run is saved locally — click **Publish** again once the sheet is reachable. Research is never repeated. |

---

## 4. Slack notifications (optional)

1. https://api.slack.com/apps → **Create New App** → **From scratch**.
2. **Incoming Webhooks** → enable → **Add New Webhook to Workspace** → pick a channel.
3. Copy the URL into `.env`:

```bash
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
```

A message is posted when a research run finishes. If the webhook fails the
research is unaffected — the failure is logged and dropped.

---

## 5. MCP client (optional)

Expose AccountScope to any MCP-compatible client. For Claude Desktop, add this
to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "accountscope": {
      "command": "/absolute/path/to/commerce-ai/.venv/bin/python",
      "args": ["-m", "accountscope.mcp.server"],
      "env": { "DATABASE_PATH": "/absolute/path/to/commerce-ai/data/accountscope.db" }
    }
  }
}
```

Use absolute paths — the client does not launch the server from your project
directory. Five tools become available: `list_pending_accounts`,
`research_account`, `get_account_brief`, `get_account_sources`,
`publish_account_research`.

Note there is no tool for approving a signal. An MCP client can research and
publish, but the human review gate is not something an automated caller can
bypass.

---

## 6. Docker

```bash
docker compose up --build
```

The API is on http://localhost:8000, the dashboard on http://localhost:8501.
Ollama is expected to be running **on the host**; the containers reach it at
`host.docker.internal:11434`, which is already configured in `docker-compose.yml`.
