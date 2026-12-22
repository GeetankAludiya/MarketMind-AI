"""Local API. From MarketMind-AI run python -m uvicorn backend.api:app."""
from decimal import Decimal
from pathlib import Path as FilePath
import sqlite3
from threading import Lock
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Path, Header
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import assistant, catalog, gemini, market_tools, workflow, recommendation


app = FastAPI(
    title="MarketMind AI",
    description="Choose a request and generate a checked recommendation. No money is spent.",
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
frontend = FilePath(__file__).resolve().parents[1] / "frontend"
app.mount("/assets", StaticFiles(directory=frontend), name="assets")
model_lock = Lock()
CaseId = Annotated[str, Path(pattern=r"^case_[0-9]{1,10}$", examples=["case_37"])]


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_usd: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2,
        description="Temporary amount up to the client's budget. Omit to use the original amount.",
        examples=[90],
    )
    use_qwen: StrictBool = Field(False, description="Ask local Qwen3 to check the requirement.")


class Plan(BaseModel):
    status: Literal["Draft", "Hold"]
    case_id: str
    budget_usd: float
    allocated_usd: float
    unallocated_usd: float
    policy: str
    allocations: list[dict]
    notes: list[str]
    review: list[str]
    evidence: list[dict]
    requirements: dict


class Result(BaseModel):
    case_id: str
    budget_usd: float
    verdict: Literal["PASS", "REVIEW", "FAIL"]
    steps: list[str]
    checks: list[dict]
    model: dict
    plan: Plan | None


@app.exception_handler(sqlite3.Error)
async def database_unavailable(request, error):
    return JSONResponse(status_code=503, content={"detail": "Cannot read the MarketMind database."})


@app.exception_handler(market_tools.UnknownRequest)
async def unknown_case(request, error):
    return JSONResponse(status_code=404, content={"detail": str(error)})


@app.exception_handler(ValueError)
async def invalid_scenario(request, error):
    return JSONResponse(status_code=422, content={"detail": str(error)})


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(frontend / "index.html")


@app.get("/api/requests")
def list_requests(client: str | None = None) -> list[dict]:
    """List supported requests, optionally filtered by exact client name, such as PUMA."""
    return market_tools.list_requests(client)


@app.get("/api/requests/{case_id}")
def request_details(case_id: CaseId) -> dict:
    """Read the question, original budget, deadline, goal and quality limits."""
    return market_tools.get_request(case_id)


@app.post("/api/requests/{case_id}/plan", response_model=Result)
def create_plan(case_id: CaseId, scenario: Scenario) -> dict:
    """Run all three agents. Send {} for the original budget. Only PASS releases a plan."""
    if scenario.use_qwen and not model_lock.acquire(blocking=False):
        raise HTTPException(429, "Local Qwen3 is busy. Try again shortly.")
    try:
        return workflow.run_workflow(
            case_id, budget_usd=scenario.budget_usd, use_qwen=scenario.use_qwen
        )
    finally:
        if scenario.use_qwen:
            model_lock.release()

class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=500)
    budget_usd: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)


@app.exception_handler(gemini.Unavailable)
async def model_unavailable(request, error):
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.get("/api/dictionary")
def data_dictionary():
    """Explore the local schema, relationships and calculated metrics."""
    return catalog.dictionary()


@app.get("/api/gemini/status")
def usage():
    """Local counts since midnight UTC. No external request."""
    return gemini.status()


@app.post("/api/requests/{case_id}/ask")
def ask(case_id: CaseId, body: Question):
    """Use at most one cloud request to select an allowed local action."""
    return assistant.ask(case_id, body.question.strip(), body.budget_usd)


class LocalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["plan_budget", "compare_ads", "read_reports", "read_terms"]
    budget_usd: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    min_results: int | None = Field(None, strict=True, gt=0, le=1000000)
    filters: dict[str, str] = Field(default_factory=dict, max_length=7)


@app.get("/api/requests/{case_id}/options")
def available_values(case_id: CaseId):
    return catalog.available(market_tools.get_performance(case_id)["deliveries"])


@app.post("/api/requests/{case_id}/local")
def local_action(case_id: CaseId, body: LocalAction):
    """Use an explicit tool and filters without sending any data to Gemini."""
    return assistant.ask(case_id, "", body.budget_usd, manual=body)


class Allocation(BaseModel):
    ad_id: str
    region: str
    allocation_usd: float


class Metric(BaseModel):
    ad_id: str
    region: str
    spend_usd: float
    qualifying_outcomes: int | None
    primary_metric: str
    primary_value: float | None
    primary_unit: str
    secondary_metric: str
    secondary_value: float | None
    limit: float
    operator: Literal["<=", ">="]
    status: str


class Recommendation(BaseModel):
    case_id: str
    allocations_json: list[Allocation]
    unallocated_budget_usd: float
    decision_metrics_json: list[Metric]
    rationale: str


@app.post("/api/requests/{case_id}/recommendation", response_model=Recommendation)
def recommend(case_id: CaseId, x_marketmind: Annotated[str | None, Header()] = None):
    """Send X-MarketMind set to generate for a Gemini run or a cached, verified recommendation."""
    # Browsers cannot trigger a paid run via a foreign form or an embedded image.
    if x_marketmind != "generate":
        raise HTTPException(403, "Use Generate recommendation in MarketMind.")
    try:
        return recommendation.recommend(case_id)
    except recommendation.Busy as exc:
        raise HTTPException(429, str(exc)) from None
    except recommendation.NeedsReview as exc:
        raise HTTPException(409, str(exc)) from None
    except OSError:
        raise HTTPException(503, "The local campaign database is unavailable.") from None
