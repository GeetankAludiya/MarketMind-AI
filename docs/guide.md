# Follow a recommendation through MarketMind

Start at [PUMA request 37](http://127.0.0.1:8000/#case_37) after [starting the server](../README.md#run-locally). This is a project request. Sample case 22 is a different PUMA request with a different budget.

## Read these files in order

| File | What to follow |
| --- | --- |
| [frontend/app.js](../frontend/app.js) | `init` loads the shortlist. `select` shows the saved question. Only the generate button sends a recommendation request. |
| [backend/api.py](../backend/api.py) | `recommend` checks the header and passes the selected case ID to the graph. |
| [backend/recommendation.py](../backend/recommendation.py) | `recommend` checks the cache. `_graph` shows the path between the three agents and the final audit. |
| [backend/agents/team.py](../backend/agents/team.py) | `understand`, `analyze` and `evaluate` define the roles, allowed tools and evidence packets. |
| [backend/gemini.py](../backend/gemini.py) | `call` validates a single structured tool call. `_generate` limits usage and calls the model. |
| [backend/market_tools.py](../backend/market_tools.py) | Read-only SQL, outcome snapshots, performance metrics and quality checks. |
| [backend/agents/requirement_agent.py](../backend/agents/requirement_agent.py) | Local checks for known client constraints, such as full bookings, written prices and signed reports. |
| [backend/agents/decision_agent.py](../backend/agents/decision_agent.py) | `build_plan` passes the model's ordered IDs to `_allocate`. Only selected eligible deliveries receive funds. |
| [backend/agents/evaluator_agent.py](../backend/agents/evaluator_agent.py) | `evaluate` re-reads source records to check eligibility, arithmetic, constraints and opportunities for better allocation. |
| [backend/rationale.py](../backend/rationale.py) | `facts` supplies eligible explanation choices. `explain` combines the selected evidence with the decision. |
| [frontend/app.js](../frontend/app.js) | `display` turns the verified response into the allocation, rationale and expandable historical metrics. |

## Follow the data for PUMA

1. The user chooses `case_37`. The saved budget is $130 and the quality limit is a seven-day uninstall rate of at most 10%.
2. Gemini interprets the request and selects an evidence tool. The possible sources cover market limits, quality, audience segments, pricing, funnel events and signed results.
3. Python retrieves the delivery rows for the selected case at its reporting cutoff. For Colorado, $1,045 divided by 154 fulfilled first orders is about $6.79 per order for Ad 98. Ad 97 recorded 88 orders for the same spend.
4. The analyst can inspect more evidence, propose an ordered list such as `delivery_1314` and `delivery_1316`, or hold the budget. It cannot change the request ID or invent a dollar limit.
5. The calculator allocates $65 in Colorado and $35 in Texas. The independent audit detects invalid, incomplete or inefficient selections. A rejected draft may be returned once for correction.
6. The evaluator can request verification, revise, withhold or approve with a supporting reason. The final audit must pass. The browser receives the result and shows the $30 left over.

## API

`GET /api/requests` lists the shortlist. `GET /api/requests/case_37` retrieves a client request. The following command invokes the same workflow as the button and may consume Gemini quota.

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/requests/case_37/recommendation -Headers @{'X-MarketMind'='generate'}
```

| Output field | Value |
| --- | --- |
| `case_id` | Selected request |
| `allocations_json` | Array of ad IDs, regions and dollars |
| `unallocated_budget_usd` | Dollars remaining |
| `decision_metrics_json` | Ad and region, historical spend and results, objective-specific measure, quality rule and selection status |
| `rationale` | Explanation using verified records |

The two arrays are native JSON. The CSV uses JSON strings to fit arrays into cells. Projected net is calculated for the amount available to each placement in isolation. Shared limits still apply across the final allocation.

`GET /api/gemini/status` reads local usage counters. A 409 response means the draft was withheld. A 429 means another recommendation is running. A 503 can indicate a missing key, exhausted local allowance or a provider failure. Check the displayed message before trying again. No request is automatically retried after a network failure.

## Offline reference

The earlier `backend/workflow.py` graph and `/plan` endpoint provide a deterministic reference for testing. The older question, manual and optional Qwen paths are retained for compatibility. The new browser does not call them. Run the reference calculation without Gemini as follows.

```powershell
.\.venv\Scripts\python.exe -B -m backend.workflow case_37
```

## Database and notebooks

[database/build.py](../database/build.py) loads the selected source data using [database/schema.sql](../database/schema.sql). The backend reads `data/MarketMind.sqlite`. The notebooks explain EDA and feature engineering. They never run as part of a live request.

```sql
SELECT ad_id, region, eligible, spend_usd, outcomes, cost_per_outcome_usd, secondary_pct
FROM request_performance
WHERE case_id = 'case_37'
ORDER BY region, cost_per_outcome_usd;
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
