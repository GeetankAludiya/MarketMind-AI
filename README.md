# MarketMind AI

MarketMind helps a marketing team decide which ads to fund, in which markets, and how much of the client's remaining budget to keep unspent. It uses historical delivery records, confirmed outcomes, market limits and the client's quality target. A recommendation never places an order or changes a campaign.

## Run locally

Use Python 3.13 and `uv`. Open the repository root in PowerShell.

```powershell
uv sync --locked
if (-not (Test-Path -LiteralPath '.\data\MarketMind.sqlite')) {
    .\.venv\Scripts\python.exe -m database.build
}
```

Set `GEMINI_API_KEY` in a private `.env` file at the project root or in your server environment. The key stays on the server. Do not add it to Git. Start one local server.

```powershell
.\.venv\Scripts\python.exe -B -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

Open [MarketMind AI](http://127.0.0.1:8000/). Choose a client request, read the question and click **Generate recommendation**. Browsing requests and expanding **Decision metrics** are free of model calls. Opening a direct link preselects the request and waits for your click.

## Example

For [PUMA #37](http://127.0.0.1:8000/#case_37), the client has $130. In Colorado, Ad 98 cost $6.79 per fulfilled first order compared with $11.88 for Ad 97. The approved Colorado placement can take $65 and Texas can take $35. Those limits leave $30 unspent.

![PUMA request 37 with verified allocations and decision metrics](docs/planner.png)

## How it works

```mermaid
flowchart TD
    Client[Selected request] --> Requirements[Gemini requirements agent]
    Requirements --> Evidence[Read the selected evidence from SQLite]
    Evidence --> Analysis[Gemini analysis agent]
    Analysis -->|Inspect| Extra[Additional evidence]
    Extra --> Analysis
    Analysis -->|Rank delivery IDs or hold| Calc[Python budget calculator and audit]
    Calc -->|Pass| Evaluation[Gemini evaluation agent]
    Evaluation -->|Verify| Sources[Read supporting records]
    Sources --> Evaluation
    Calc -->|Correct| Analysis
    Evaluation -->|Revise| Analysis
    Evaluation -->|Approve| Guard[Final independent SQLite checks]
    Guard -->|Pass| Output[Five-field recommendation]
    Guard -->|Fail| Review[Withhold recommendation]
    Evaluation -->|Review| Review
```

The three roles use Gemini 3.1 Flash-Lite and native function calls. LangGraph controls which actions are available. The analyst chooses the ordered deliveries. Python applies exact cent arithmetic and shared caps to those choices. An independent auditor checks the draft against the original database, including missed better options. The evaluator chooses which verified facts support the explanation. Python renders those facts so free-form model claims never reach the customer.

The planner can inspect one extra set of records and send one correction back to analysis. Unsupported or unsafe decisions, failed checks and provider errors return no recommendation. It never switches to the offline baseline silently.

## Scope and usage

- The working database includes 500 project requests and 37 sample answers. The UI offers 228 supported requests. The remaining 272 are outside the current feature set. Sample answers are excluded from planning.
- The app sends the chosen question, outcome definition, budget, objective, quality limits and relevant compact evidence to Google. Only use campaign data you are authorized to send. The app is for local use and has no login.
- A fresh successful recommendation uses 3–6 Gemini requests. The local limits are 6 calls per minute and 40 per UTC day across this single server. Token use varies by request. If the provider is interrupted, click Generate recommendation again within ten minutes to reuse completed model calls with identical inputs. There are no automatic network retries. A verified result stays in memory for up to 64 distinct requests and is invalidated when the database changes or the process restarts.
- Results are decision support based on historical data. They do not guarantee future performance. Have a person check any proposed spend.

## Verification and learning

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
```

The automated suite runs offline, including a simulation over all 228 requests using reference selections. This checks routing, data contracts, tool validation and the budget safeguards. It does not measure the live model's accuracy on 228 cases.

Read the [learning guide](docs/guide.md) for the file map, example, API and database. The [EDA notebook](notebooks/01_EDA.ipynb) and [feature engineering notebook](notebooks/02_Feature_Engineering.ipynb) explain the data. The application runs without executing either notebook.
