<h1 align="center">
  <img src="docs/marketmind.svg" width="100%" alt="MarketMind AI — Multi-agent campaign budget planner. PUMA request 37 has $130 available, with $65 for Colorado, $35 for Texas and $30 unspent.">
</h1>

<p align="center">
  <a href="https://github.com/GeetankAludiya/MarketMind-AI/tree/feature/agentic-planner"><strong>Agent implementation</strong></a> &nbsp; · &nbsp;
  <a href="#a-recommendation-in-action">Product demo</a> &nbsp; · &nbsp;
  <a href="#how-the-agents-work">Architecture</a> &nbsp; · &nbsp;
  <a href="#run-locally">Quick start</a> &nbsp; · &nbsp;
  <a href="#verification">Tests</a>
</p>

**Which ad should get the next dollar, and when should the team stop spending?** MarketMind uses historical results to recommend a budget for each ad and market. Three Gemini agents select and review placements. Python checks every dollar against the client's limits in SQLite.

> The [three-agent app](https://github.com/GeetankAludiya/MarketMind-AI/tree/feature/agentic-planner) lives on `feature/agentic-planner`. The quick start uses that branch. `main` preserves the earlier rules-based planner.

## A recommendation in action

**PUMA · Request 37** — The client has **$130** left and wants more fulfilled first app orders. The seven-day uninstall rate must stay at or below **10%**.

| Market | Ad | Past spend | Fulfilled orders | Cost per order | Uninstall rate | Recommended |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Colorado | 98 | $1,045.00 | 154 | **$6.79** | 7.91% | **$65** |
| Colorado | 97 | $1,045.00 | 88 | $11.88 | 5.88% | $0 |
| Texas | 98 | $1,110.34 | 55 | $20.19 | 6.25% | **$35** |

Both Colorado ads passed the quality check. At the same historical spend, Ad 98 delivered 66 more fulfilled orders. It gets Colorado's entire $65 allowance. Texas can take another $35. The two Colorado ads **share one market limit**, so switching ads cannot unlock the remaining **$30**.

<p align="center">
  <a href="docs/planner.png"><img src="docs/planner.png" width="680" alt="MarketMind browser showing the PUMA client question, the proposed split, the rationale and all three historical placements."></a>
</p>

<details>
<summary><strong>Why the cheapest ad lost · Amul request 60</strong></summary>

The offline reference planner checked three historical placements against a $150 budget and a 10% maximum invalid-code rate.

| Placement | Cost per verified purchase | Invalid codes | Decision |
| :--- | ---: | ---: | :--- |
| Ad 72 in Nashik | $5.56 | 9% | Outside the approved scope |
| Ad 72 in Parbhani | $6.22 | 11% | Exceeds the quality limit |
| Ad 71 in Nashik | $9.34 | 8% | Eligible for the full $150 |

Ranking by cost alone would fund a placement the client did not approve.

</details>

## How the agents work

[LangGraph](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/recommendation.py) coordinates three roles using [Gemini function calling](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/agents/team.py). Each role can choose from a limited set of tools scoped to the selected request.

| Agent | Decision | Tools and checks |
| :--- | :--- | :--- |
| **1 · Requirements** | What counts as success, and which evidence matters? | Reads the brief and selects market limits, quality reports, audience segments, prices, funnel events or signed results. |
| **2 · Analysis** | Which placements deserve funding, in what order? | Compares eligible deliveries, can request more evidence, and proposes an ordered list of delivery IDs or a hold. |
| **3 · Evaluation** | Does the proposal satisfy the brief? | Can inspect source records, request one correction, withhold the plan or approve it and choose supporting facts. |

<details>
<summary><strong>See the LangGraph workflow</strong></summary>

```mermaid
flowchart TD
    R[Requirements agent] -->|Select evidence| D[(SQLite)]
    D --> A[Analysis agent]
    A -->|Rank placements or hold| C[Calculate and audit]
    C -->|Pass| E[Evaluation agent]
    C -->|Correct| A
    E -->|Revise| A
    E -->|Approve| G[Final check against SQLite]
    G -->|Pass| P[Release recommendation]
    G -->|Fail| H[Hold for review]
    E -->|Insufficient evidence| H
    classDef agent fill:#ede9fe,stroke:#7455dd,color:#30215b
    classDef success fill:#ccfbf1,stroke:#0d9488,color:#134e4a
    classDef stop fill:#fff1db,stroke:#cc8d26,color:#713f12
    class R,A,E agent
    class P success
    class H stop
```

The graph allows one extra evidence lookup and one correction per run. If the revised plan still fails a check, the app withholds it.

</details>

### Safeguards

- **Time-aware SQL.** The [performance view](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/database/schema.sql#L134) selects reports available by the client's cutoff. Later updates cannot influence earlier decisions. A pending count stays unknown.
- **Exact budget arithmetic.** The [calculator](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/agents/decision_agent.py) allocates in cents and applies market caps, ad limits and full-booking rules. The model cannot submit its own dollar amounts or SQL.
- **Independent verification.** The [auditor](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/agents/evaluator_agent.py) reads the source records again and checks for overspending, missing evidence and better eligible choices. An unresolved failure blocks release.
- **Traceable explanations.** The evaluator selects an explanation such as a cost comparison. [Python renders the figures](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/rationale.py) from checked records.

<details>
<summary><strong>API response, recovery and model costs</strong></summary>

The [FastAPI endpoint](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/backend/api.py) accepts `POST /api/requests/{case_id}/recommendation` with the header `X-MarketMind: generate`. A successful response contains five fields.

| Field | Meaning |
| :--- | :--- |
| `case_id` | The selected client request |
| `allocations_json` | Array of ad IDs, regions and proposed amounts |
| `unallocated_budget_usd` | Remaining dollars |
| `decision_metrics_json` | Array of historical results, objective metrics, quality limits and eligibility decisions |
| `rationale` | Explanation assembled from verified facts |

A fresh successful run uses **3–6 Gemini calls**. The app limits usage to six calls per minute and 40 per UTC day. It caches up to 64 verified results until the database changes or the server restarts.

After a provider interruption, retry within ten minutes to reuse completed steps with identical inputs. Browsing requests and expanding metrics use no Gemini calls.

</details>

## Data and scope

The [database builder](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/database/build.py) combines CSV requests, campaign terms and SQLite reports into nine tables and two views. Of **500 requests across 30 campaigns**, the planner supports **228 requests across 26 campaigns**.

| Objective | Requests | Ranking criterion |
| :--- | ---: | :--- |
| Minimize cost per outcome | 178 | Cost per confirmed result |
| Maximize net value | 38 | Net contribution per dollar, or total net contribution for a complete booking |
| Maximize confirmed outcomes | 12 | Confirmed results per dollar |

The other 272 requests are flagged for review, including cases that may need creative assets or experiment data. The 37 worked examples stay separate from planning inputs. Historical results do not guarantee future performance.

**Explore the data** · [Exploratory analysis](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/notebooks/01_EDA.ipynb) · [Feature engineering](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/notebooks/02_Feature_Engineering.ipynb) · [SQL schema](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/database/schema.sql) · [Code walkthrough](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/docs/guide.md)

## Run locally

Use **Python 3.13**, Git and [uv](https://docs.astral.sh/uv/). Start in the folder where you keep your projects. The database builder preserves an existing database, so run the build step only once.

```bash
git clone --branch feature/agentic-planner https://github.com/GeetankAludiya/MarketMind-AI.git
cd MarketMind-AI
uv sync --locked --no-dev
uv run --no-sync python -m database.build
```

### Try the examples without an API key

The offline planner uses the same data and budget checks with rule-based selections.

```bash
uv run --no-sync python -m backend.workflow case_37
uv run --no-sync python -m backend.workflow case_60
```

### Run the three-agent web app

Set `GEMINI_API_KEY` in your environment or create a private `.env` file in the repository root.

```dotenv
GEMINI_API_KEY=your_key_here
```

```bash
uv run --no-sync python -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

Open [the planner](http://127.0.0.1:8000/), select **PUMA · case_37** and click **Generate recommendation**. Expand **Decision metrics** to inspect each placement. [Interactive API docs](http://127.0.0.1:8000/docs) are available while the server runs.

Keep the key out of Git. Generating a plan sends the selected question, campaign constraints and relevant evidence to Google. Use only data you have permission to share. The local app has no login.

## Verification

```bash
uv run --no-sync python -m unittest discover -s tests -q
```

**78 offline tests passed.** The [agent integration tests](https://github.com/GeetankAludiya/MarketMind-AI/blob/feature/agentic-planner/tests/test_recommendation.py) exercise all 228 supported requests with simulated model selections. They check tool arguments, correction limits, response structure, caching and recovery. Live model accuracy across all 228 requests remains unmeasured.

The **live Gemini check** used PUMA request 37. The browser returned the $65 / $35 split shown above. A repeat click reused the verified result with zero additional model calls.
