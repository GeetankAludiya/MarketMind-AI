# MarketMind AI ? Learning guide

Open **data/Open tables.html** in your browser. It works offline. Click any row to see the meaning of each column and follow its links. Choose **Relationships** to see all ten foreign keys.

**MarketMind.sqlite** contains the actual tables. It is one file so SQLite can enforce relationships between them. The HTML file is a read-only snapshot. Both files contain project data. Keep them local.

## Open the campaign planner

Open PowerShell in **MarketMind-AI**. For a fresh environment, use `uv sync --locked` once and make sure `data/MarketMind.sqlite` is present. Start the planner with one command.

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

Open [MarketMind AI](http://127.0.0.1:8000/) in your browser. The same server provides the page and the data. No separate frontend server or build command is needed.

### Try one real request

1. Open [PUMA request #37](http://127.0.0.1:8000/#case_37). In **Client request**, read what the client wants. The original budget is $130.
2. Open **Plan**. Ad 98 can use $65 in Colorado and $35 in Texas. The other $30 stays unallocated because the placements have reached their limits.
3. In **Plan settings**, enter `90` and click **Run plan**. Colorado still gets $65. Texas gets the remaining $25. **Reset** restores the budget field. Run again to recalculate.
4. Open **Evidence**. Expand the Colorado ads. Ad 98 historically cost $6.79 per result and Ad 97 cost $11.88. They share one $65 limit.
5. Open **Agent activity** to see the checks and the planning mode. Choose **Export plan** to download a checked result and its evidence as JSON. Keep the file private.

Try [CHAGEE request #59](http://127.0.0.1:8000/#case_59) at $100 to see a hold. No full booking fits. Estimates depend on past performance. Changing views, testing budgets and exporting plans do not spend money or change SQLite.

### How the page works

- `frontend/index.html` defines the page and `styles.css` controls its desktop and phone layout.
- `frontend/app.js` fetches the shortlist and request details. It sends your budget to the plan endpoint and displays the response.
- `backend/api.py` serves the page and sends planning requests to `workflow.py`. Python chooses the ads, calculates allocations and checks the result.
- Use **Ask Gemini** for new questions or select a zero-token manual action. The offline planner still works without API keys.

## Ask a new question about a request

The four shortcut buttons run locally with zero Gemini tokens. Each runs immediately using the original client rules and no extra filters. A typed question stays in the editor. The budget shortcut uses 75% of the original request budget. For [Target #36](http://127.0.0.1:8000/#case_36), the $93.75 shortcut leaves all $93.75 unspent because a full booking costs $125. The shortfall is $31.25.

Open [PUMA #37](http://127.0.0.1:8000/#case_37) and choose **Ask Gemini**. You can test the same tools without a key. Open **Set conditions manually**, set the budget to 90 and select Texas. The market limit is $35, so the plan holds $55. Open **View full plan** to inspect the allocations and export a checked result.

For natural language, configure `GEMINI_API_KEY` locally in the root `.env` file or your server environment. Never put the key in the frontend or commit it. The server loads it when a call is needed. An example question is “With $90 available, use Texas only. What can I allocate?” Check the displayed conditions before following the advice. The model can miss an instruction. A standard plan removes additional filters. Each new question uses the displayed budget and a fresh set of filters.

| Selected action | Local work |
| --- | --- |
| `read_terms` | Return the original goal, quality threshold, budget and deadline. |
| `compare_ads` | Calculate performance and check basic eligibility. |
| `read_reports` | Retrieve dated outcome and funnel records through the reporting cutoff. |
| `plan_budget` | Apply optional filters, budget and minimum confirmed results. Run the three agents and verify the draft. |
| `clarify` | Withhold an ambiguous action. Use manual conditions or ask a narrower question. |

**What leaves your computer** — Only an explicit Gemini submission sends the typed question, original budget, objective, success event, qualifying outcome, quality rule, available filter values and tool descriptions to Google. The server keeps report rows, allocations and model-independent calculations local. Keep personal information out of the question. Manual actions and opening the site never call Gemini.

**Request limits** — The local single-server limits are 6 requests per minute and 40 per UTC day, configured in `backend/gemini.py`. The server stores counts and recent timestamps in `data/gemini_usage.json`. These counts cover only this app. Failed attempts count toward the request cap. Tokens count when the API provides usage metadata. Repeated identical questions with the same context can use the last 128 in-memory interpretations, cleared on restart. The server always retrieves fresh local evidence. There are no automatic paid retries.

**What the model controls** — Gemini 3.1 Flash-Lite selects one function and proposes arguments. The server pins the selected request, validates fields and amounts, and binds filter values to local SQL. It never accepts generated SQL or trusts a model-provided allocation. The original marketing request still uses the existing supported rules. This is for new questions about the 228 supported cases. It does not create a new campaign or handle arbitrary client policies.

The local [data dictionary](http://127.0.0.1:8000/api/dictionary) lists all nine tables, two views, foreign keys and metrics. From the UI, open **Data dictionary** in Ask Gemini. For the API, see the [interactive documentation](http://127.0.0.1:8000/docs). Use `GET /api/gemini/status` for local usage and `GET /api/requests/case_37/options` for filter values.

Example bodies for the endpoints below follow the same request ID.

```text
POST /api/requests/case_37/ask
{"question":"Spend $90 in Texas only"}

POST /api/requests/case_37/local
{"action":"plan_budget","budget_usd":90,"filters":{"region":"Texas"}}
```

## Try the FastAPI backend

With the planner running, you can inspect the same requests and results directly through FastAPI.

Open [the interactive API page](http://127.0.0.1:8000/docs). Use the green **POST** row to try a plan.

1. Click **Try it out**. Enter `case_37` in the `case_id` field.
2. Replace the request body with `{"budget_usd": 90, "use_qwen": false}` and click **Execute**.
3. Under **Response body**, find `verdict` and `plan.allocations`. For this example, the checks pass and PUMA gets $65 for Colorado and $25 for Texas.
4. Send `{}` to try the original $130 budget. A temporary budget never overwrites the request.

| Method and path | What it does |
| --- | --- |
| [GET /api/requests](http://127.0.0.1:8000/api/requests) | Lists 228 supported requests. Add `?client=PUMA` to filter by name. |
| [GET /api/requests/case_37](http://127.0.0.1:8000/api/requests/case_37) | Shows the question, original budget, deadline and rules. |
| POST /api/requests/case_37/plan | Runs the agents with the options in the JSON body. Use `"use_qwen": true` for the optional local model. |

A successful HTTP response means the workflow finished. Read `verdict` before displaying a recommendation. For `REVIEW` or `FAIL`, the API returns `plan: null`. Read `checks` for the reasons. A `PASS` with `status: "Hold"` means keep the money unspent.

An unknown request returns HTTP 404. Invalid budgets, sample cases and requests outside the shortlist return 422. A second simultaneous model request returns 429. A database error returns 503.

Keep the server local. It has no login and serves client data. To stop a server started in your terminal, press **Ctrl+C** in that terminal.

## Run the full workflow

Open PowerShell in **MarketMind-AI**. For a fresh environment, run `uv sync --locked` once to install the project dependencies, including LangGraph.

Try a temporary $90 budget for PUMA.

```powershell
.\.venv\Scripts\python.exe -m backend.workflow case_37 --budget 90
```

The example assigns $65 to Colorado and $25 to Texas. The full $90 is accounted for. This command leaves the stored budget unchanged and spends no money.

LangGraph runs three steps in order.

1. The Requirement Agent reads the client's question and identifies the limits.
2. The Decision Agent uses those limits and the historical reports in SQLite to propose a spending plan.
3. The Evaluator Agent checks the draft against the request and the evidence.

A **PASS** returns the plan. A valid plan can hold the entire budget if the required booking is too expensive. A **REVIEW** asks a person to check the issue and withholds the plan. If a draft fails without a review flag, the workflow tries one correction. It fixes a totals error or rebuilds the plan from SQLite using the original requirements. A second **FAIL** ends the run without releasing a plan.

Use `--json` to see the steps, each evaluation in `checks`, the model status and the final plan. Use `--qwen` for an optional local Qwen3 check of a single request. If Qwen3 is unavailable, the workflow reports the fallback and uses Python rules. Use `--all` to check all 228 shortlisted requests at their original budgets using Python rules.

```powershell
.\.venv\Scripts\python.exe -m backend.workflow case_43 --qwen --json
.\.venv\Scripts\python.exe -m backend.workflow --all
```

You can also call the workflow from Python at the project root.

```python
from backend.workflow import run_workflow

result = run_workflow("case_37", budget_usd=90)
print(result["steps"])
print(result["verdict"])
print(result["plan"])
```

The new planner uses this workflow. A pass means the plan met the implemented checks. Actual ad performance can differ.

## Check a spending draft

Run these commands in PowerShell from **MarketMind-AI**.

```powershell
.\.venv\Scripts\python.exe -m backend.agents.evaluator_agent case_37
.\.venv\Scripts\python.exe -m backend.agents.evaluator_agent case_37 --budget 90
.\.venv\Scripts\python.exe -m backend.agents.evaluator_agent --all
```

The first command generates a PUMA draft and checks it. The two Colorado placements share USD 65. Texas allows another USD 35. A valid plan can spend USD 100 and leave USD 30 unused. With the USD 90 scenario the same placements can use USD 65 and USD 25.

| Verdict | Meaning |
| --- | --- |
| PASS | The draft passed the implemented checks. Holding the entire budget can be correct. |
| REVIEW | A required decision still needs a person, for example an unresolved disagreement about a client rule. |
| FAIL | The draft violates a check or lacks evidence needed for verification. Read the error messages. |

The evaluator reads fresh SQLite records using the same retrieval tools. It recomputes rates and projected results, checks spending against shared limits, and looks for a better eligible placement. It also checks client thresholds, signed counts, booking prices and the IDs behind comparisons. It never edits a plan, writes to the database or asks an LLM for a verdict. It cannot guarantee that every interpretation of a client's words or every statement in the explanation is correct.

### Check a draft you already have

The first command below saves a local copy of the full draft. Use a fresh file name to preserve any earlier export. The second checks that copy against the specified request and budget. Skip the first command if you already have an exported draft.

```powershell
.\.venv\Scripts\python.exe -m backend.agents.decision_agent case_37 --budget 90 --json > draft_37.json
.\.venv\Scripts\python.exe -m backend.agents.evaluator_agent case_37 --budget 90 --draft draft_37.json
```

Add `--json` for machine-readable verdicts. Exit codes are 0 for pass, 1 for failed checks and 2 for review or invalid command arguments. Pass the expected case and budget when checking an external draft. If omitted, the evaluator uses the draft's own identifiers and checks its budget against the original request ceiling.

To see a failure safely, change a copy in memory.

```python
from backend.agents.decision_agent import decide
from backend.agents.evaluator_agent import evaluate

plan = decide("case_37")
print(evaluate(plan))  # PASS
plan["unallocated_usd"] = 0  # The unused USD 30 is now missing.
print(evaluate(plan))  # FAIL
```

## Try a spending decision

Open PowerShell in **MarketMind-AI** and run one command at a time.

```powershell
.\.venv\Scripts\python.exe -m backend.agents.decision_agent case_37
.\.venv\Scripts\python.exe -m backend.agents.decision_agent case_37 --budget 90
.\.venv\Scripts\python.exe -m backend.agents.decision_agent case_59 --json
```

PUMA has USD 130 in request #37. The two Colorado ads share USD 65. Ad 98 has the lower cost per result, so it gets the Colorado budget. The same ad can use USD 35 in Texas. That leaves USD 30 unspent. With a temporary USD 90 budget, the split becomes USD 65 and USD 25.

### How a decision is made

1. The requirement agent reads the goal, time window, budget and extra rules. Add `--qwen` for an optional local second opinion on the question. A disagreement triggers review and holds the budget. A model outage falls back to the Python checks with a warning.
2. The retrieval tools read the relevant reports using the request cutoff. The agent can retrieve funnel events separately and use signed reconciliation reports where required.
3. The decision agent checks audience eligibility, settled outcomes, quality, spending limits and special terms. It compares cost or results per dollar for divisible spend. For net value it compares positive net per dollar, or total net for a single full booking.
4. It subtracts each amount from the remaining budget and the shared scope limit in cents. Unusable money stays unallocated. The result includes the proposed amounts, source report IDs, estimated outcomes and reasons for each placement.

**Draft** means the agent proposed a plan. **Hold** means no supported booking fits. **Review** means a check needs human attention. Estimates assume past results per dollar continue. No ads are launched. The command only reads SQLite.

| Example | What to inspect |
| --- | --- |
| `case_38` and `case_360` | The same Red Bull question leads to different choices under the 8% cancellation limit. |
| `case_139` | Samsung has a pending report and a USD 80 cap on the remaining ad. |
| `case_59` | Compare full bookings by net contribution. Try `--budget 100` to see a hold. |
| `case_164` and `case_323` | The latest eligible signed report changes the IKEA decision. |
| `case_46` and `case_65` | Check why clicks and intermediate events cannot replace confirmed final results. |

To call the agent from the project root in Python, use the following example.

```python
from backend.agents.decision_agent import decide

plan = decide("case_37", budget_usd=90)
for item in plan["allocations"]:
    print(item["ad_id"], item["region"], item["allocation_usd"])
print("Money left", plan["unallocated_usd"])
```

Use the top-level `review` list for unresolved items. `requirements` retains the original agent's notes, including requests for signed reports that the retrieval step may have resolved. `evidence` gives one row per ad run. Its `available_usd` is a ceiling for that placement alone. Only `allocation_usd` is proposed spending.

## Read a client's requirements

In a terminal in **MarketMind-AI**, run the first command for a quick example. The second command prints the full record, including the original sentences and supporting IDs.

```powershell
.\.venv\Scripts\python.exe -m backend.agents.requirement_agent case_43
.\.venv\Scripts\python.exe -m backend.agents.requirement_agent case_43 --json
```

Samsung has USD 160 available and a maximum return rate of 10%. The question adds a minimum of nine confirmed outcomes **before funding an unproven option**. The agent preserves that condition so the decision step can check whether it applies. It makes no booking.

### Optional legacy Qwen3 check in the CLI

With Ollama running locally and `qwen3:latest` installed, add `--qwen`. If Ollama is stopped, start it with `ollama serve` in a separate terminal. A local response may take several minutes on CPU.

```powershell
.\.venv\Scripts\python.exe -m backend.agents.requirement_agent case_43 --qwen
```

1. The agent calls `get_request` for the shortlisted question, budget, dates, goal and quality rule.
2. Python extracts supported conditions from the client's words. In Qwen mode, the model reads the question and selects a priority condition and sentence number. Python finds the original words at that position. Model disagreement goes into `review`. If the model fails, the answer reports `fallback`.
3. The agent checks cited deliveries, quality limits and placement restrictions with `get_performance`. For full bookings it calls `get_features` to check pricing and credits. Original database values remain unchanged.
4. Read `rules` together with `review`. An empty review list means the implemented checks found no conflict. A human or the next agent must still examine the client terms.

Try `case_46` for a reference delivery, `case_59` for whole orders and contribution, or `case_164` for signed reports that need review. The current scope is the 228 shortlisted requests.

```python
from backend.agents.requirement_agent import understand

record = understand("case_43", use_qwen=False)
print(record["rules"][0]["minimum"])
print(record["rules"][0]["applies_to"])
```

Run the combined tests with `.\.venv\Scripts\python.exe -m unittest discover -s tests`. Automated model checks use simulated replies, so these tests work offline.

## Run the Python and SQL tools

Open a terminal in **MarketMind-AI** and run the following commands one at a time. The standalone SQL tools below use the Python 3.13 standard library. The full workflow also requires LangGraph.

```powershell
.\.venv\Scripts\python.exe -m backend.market_tools case_38
.\.venv\Scripts\python.exe -m backend.market_tools case_59
.\.venv\Scripts\python.exe -m backend.market_tools case_38 --json
.\.venv\Scripts\python.exe -m unittest tests.test_market_tools
```

Request 38 shows the same Red Bull comparison as the feature notebook. Both London ads pass. They share a single USD 145 budget. **Max alone** is the ceiling for one ad if considered individually. The West Midlands placement is outside the request. Request 59 compares two alternative bookings with different contributions. The JSON option includes source report IDs, dates and unrounded calculations.

### Call the tools from Python

From the project root, an agent or script can import these ordinary functions. The calls use only this folder's SQLite file and return Python lists or dictionaries.

```python
from backend.market_tools import list_requests, get_request, get_performance, get_features

print(list_requests("Red Bull"))
print(get_request("case_38")["question"])
print(get_performance("case_38")["deliveries"][0]["clicks"])

result = get_features("case_38")
for row in result["deliveries"]:
    print(row["ad_id"], row["region"], row["status"], row["available_usd"])
```

- `list_requests` shows the shortlist. Omit the client name for all candidates.
- `get_request` reads one client's question, goals and limits.
- `get_performance` adds past runs and the reports available on the decision date.
- `get_features` adds the feature calculations, first reason for exclusion and any supported net contribution estimate.

Unknown IDs, worked examples and flagged cases raise a descriptive `ValueError`. Missing ratios stay blank in Python as `None` and appear as `null` in JSON. These tools leave the database unchanged. Before spending, the decision step must still interpret additional client instructions, respect shared budgets and check any required full bookings. Pricing extraction covers the patterns taught in notebook 02. Check `price_source` for unrecognized terms marked `Review`.

## Follow one request

1. In `marketing_requests`, search for `case_38` and open it. Red Bull has $145 available for this decision. It wants low cost per fulfilled multipack order and a stock-related cancellation rate of at most 8%.
2. Follow `case_scopes` to see which markets are allowed. You can follow a scope to its historical runs in `delivery_report`.
3. Click **Explore request #38**. This opens `request_performance`, a saved query that joins the records. The West Midlands run has `eligible = 0`, so exclude it. In Greater London, Ad 67 cost $1,007.36 for 384 results, or $2.62 each. Ad 68 cost $3.31 each. These figures describe past performance. Check placement limits and the original question before assigning money.

To see the same results with SQL, open MarketMind.sqlite in a SQLite browser and run this query.

```sql
SELECT ad_id, region, eligible, spend_usd, outcomes,
       cost_per_outcome_usd, secondary_pct
FROM request_performance
WHERE case_id = 'case_38'
ORDER BY eligible DESC, cost_per_outcome_usd;
```

## Where each record lives

| Table | What a row represents |
| --- | --- |
| campaigns | A client campaign with its goal, qualifying result, budget and deadline rule |
| marketing_requests | One decision with its own budget and dates |
| ads | One client or comparison ad, with text and brand |
| case_scopes | An audience and placement with eligibility and a shared limit |
| delivery_report | One historical run of one ad in one scope |
| ad_limits | A rule for a specific ad and scope together |
| outcome_reports | A funnel event or final result for a delivery |
| secondary_reports | A quality measurement for a delivery |
| campaign_outputs | An example answer with proposed allocations, unused money and reasoning |

## What the planner covers

- All 500 original requests and 37 worked examples are available. Examples are labeled `sample`. Their answers are for studying, separate from the planning inputs.
- The second saved query, `budget_requests`, lists 228 candidates from 26 campaigns. Of the 272 flagged requests, 102 have linked experiment or video records. The other 170 were flagged by wording in questions or placement rules. Check `review_reason` in `marketing_requests`. The screen can miss requirements or flag ordinary wording. It does not prove an answer is possible.
- The database keeps selected campaign terms and ordinary performance numbers. It excludes full briefs, media files, media paths, A/B test records and video segment reports. Original questions and sample explanations may still mention them. Request 58 remains visible for study because its comparison needs omitted A/B evidence.
- The 45 historical deliveries without a linked request remain in the raw tables. The joined view includes 2,110 linked deliveries. Do not add together repeated runs without checking for overlap.
- The joined view uses the latest applicable record available by `as_of`. A blank count can mean a result is still pending. Avoid treating it as zero. Use unrounded rates for decisions.

## Build the database

See the [project setup](../README.md#run-locally) for a first build. The [schema](../database/schema.sql) defines the tables and views. To regenerate only the table explorer, run `.\.venv\Scripts\python.exe -m database.build --viewer` from the project root.
