# MarketMind AI

MarketMind helps a marketing team decide which ads to fund, where to run them and how much money to keep unspent. It compares past results, applies the client's spending and quality limits, and shows the records behind each decision.

## Run locally

Use Python 3.13 and `uv`. In PowerShell, open the **MarketMind-AI** folder and run these commands.

```powershell
uv sync --locked
if (-not (Test-Path -LiteralPath '.\data\MarketMind.sqlite')) {
    .\.venv\Scripts\python.exe -m database.build
}
.\.venv\Scripts\python.exe -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

Open the [planner](http://127.0.0.1:8000/) or [API documentation](http://127.0.0.1:8000/docs). The server runs locally without a login. Keep the client records and exports private.

## Try the PUMA example

Open [request #37](http://127.0.0.1:8000/#case_37). Colorado can use $65 and Texas can use $35. The original $130 budget leaves $30 unspent. Enter **90** and click **Run plan**. The proposed split becomes $65 and $25. Open **Evidence** to compare the ads. The planner never places an order or modifies the saved budget.

## Ask Gemini or use local filters

Open **Ask Gemini** and select **Set conditions manually** to compare ads, inspect reports or try extra conditions without an API key. To enable natural language, set `GEMINI_API_KEY` in a private `.env` file in this folder. Only explicit Gemini questions send context to Google. Standard plans and tests are offline.

The backend limits Gemini to one request per question, 6 per minute and 40 per UTC day. It reuses repeated interpretations in memory. Read the [usage and privacy guide](docs/guide.md#ask-a-new-question-about-a-request) for details.

## Project layout

| Folder | Purpose |
| --- | --- |
| [backend](backend/) | FastAPI, the LangGraph workflow, SQLite queries and optional Gemini tool selection |
| [backend/agents](backend/agents/) | Read the client's requirements, calculate a plan and check the draft |
| [frontend](frontend/) | HTML, CSS and JavaScript served by FastAPI |
| [database](database/) | Builder, table definitions, saved queries and the table explorer template |
| `data/` | Working database `MarketMind.sqlite` and the offline explorer `Open tables.html` |
| [dataset](dataset/) | Original inputs used to build the working database |
| [notebooks](notebooks/) | Start with [data exploration](notebooks/01_EDA.ipynb), then try [feature engineering](notebooks/02_Feature_Engineering.ipynb) |
| [tests](tests/) | Automated checks for the database, API, agents and workflow |
| [docs](docs/) | [Learning guide](docs/guide.md) with individual commands, a table reference and worked examples |

## Scope and checks

The planner supports 228 of the 500 original requests. The remaining 272 are flagged for review, including requests that may need visual assets or experiment data. The database keeps 37 worked examples separate. Cost and outcome estimates depend on historical performance.

Standard plans use Python rules and SQL. **Ask Gemini** adds natural-language questions for a selected case. The evaluator checks each allocation. A failed or ambiguous interpretation can require manual selection.

Run these commands from the project root in a second terminal.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m backend.workflow case_37 --budget 90
.\.venv\Scripts\python.exe -m backend.workflow --all
```

## Database

The builder reads `dataset/` directly. It extracts selected campaign terms and uses links to experiment and video records to flag unsupported requests. It does not copy media, complete briefs, experiment records or video segments into the working tables.

When the working database already exists, the builder protects it from replacement. To refresh only the offline explorer, run `.\.venv\Scripts\python.exe -m database.build --viewer`. Open `data/Open tables.html` directly in a browser to inspect the tables and their relationships.
