"""The user-facing recommendation graph. Run only after explicit selection."""
from collections import OrderedDict
from threading import Lock
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from . import market_tools, gemini, rationale
from .agents import team, evaluator_agent
from .agents.team import NeedsReview


class State(TypedDict, total=False):
    request: dict
    requirements: dict
    evidence: dict
    comparison: dict
    draft: dict
    feedback: str | dict
    rationale: str
    route: str
    calls: int


def requirements(state):
    record, evidence = team.understand(state["request"])
    return {"requirements": record, "evidence": evidence,
            "comparison": team.performance(record), "calls": 1}


def _context(state):
    return {**team.terms(state["request"]),
            "instruction": state["requirements"]["model"]["instruction"],
            **state["comparison"], "evidence": state["evidence"]}


def _inspect(state, tool, route, calls):
    if tool in state["evidence"]:
        raise NeedsReview("The requested evidence was already checked. Please review the request.")
    extra = team.evidence(state["request"]["case_id"], tool)
    return {"evidence": {**state["evidence"], tool: extra}, "calls": calls, "route": route}


def _correction(state, feedback, calls):
    if state.get("feedback") or calls > MAX_CALLS - 2:
        raise NeedsReview("The proposed allocation needs human review. No plan was released.")
    return {"feedback": feedback, "route": "analysis", "calls": calls}


MAX_CALLS = 6


def analysis(state):
    calls = state["calls"] + 1
    if calls >= MAX_CALLS:
        raise NeedsReview("The analysis could not be verified within the call limit.")
    context = _context(state)
    if state.get("feedback"):
        context["correction"] = state["feedback"]
    name, args = team.analyze(context)
    if name == "inspect":
        return _inspect(state, args["tool"], "analysis", calls)
    selected = args["deliveries"] if name == "allocate" else []
    try:
        draft = team.calculate(state["requirements"], selected)
    except ValueError:
        return _correction(state, "Use only eligible delivery IDs exactly as shown, with no duplicates.", calls)
    check = _audit(state, draft)
    if check["review"]:
        raise NeedsReview("The available evidence needs human review.")
    if check["verdict"] != "PASS":
        return _correction(state, {"previous": selected, "issues": check["errors"][:4]}, calls)
    return {"draft": draft, "route": "evaluation", "calls": calls}


def _audit(state, draft):
    request = state["request"]
    return evaluator_agent.evaluate(draft, case_id=request["case_id"], budget_usd=request["budget_usd"])


def _proposal(draft):
    return {
        "fund": [[a["delivery_id"], a["allocation_usd"]] for a in draft["allocations"]],
        "est_results_net": [[a["projected_results"], a["projected_net_usd"]] for a in draft["allocations"]],
        "allocated": draft["allocated_usd"], "unspent": draft["unallocated_usd"],
        "notes": draft["notes"],
    }


def evaluation(state):
    calls = state["calls"] + 1
    if calls > MAX_CALLS:
        raise NeedsReview("The review needs more evidence than the call limit allows.")
    context = {**_context(state), "proposal": _proposal(state["draft"])}
    # Check the original request independently of the first agent's summary.
    context.pop("instruction")
    context.pop("findings", None)  # Already included in the draft's notes.
    context["basis"] = [k for k in rationale.facts(state["draft"]) if k != "decision"]
    if state.get("feedback"):
        context["resubmission"] = True
    name, args = team.evaluate(context)
    if name == "verify":
        return _inspect(state, args["tool"], "evaluation", calls)
    if name == "revise":
        return _correction(state, {"proposal": context["proposal"], "issue": args["feedback"]}, calls)
    if name != "approve":
        raise NeedsReview("The evaluation agent could not confirm this recommendation.")
    text = rationale.explain(state["draft"], args["basis"])
    return {"rationale": text, "calls": calls, "route": "release"}


def release(state):
    if _audit(state, state["draft"])["verdict"] != "PASS":
        raise NeedsReview("A final check against the database failed. No plan was released.")
    return {"route": "done"}


def _graph():
    graph = StateGraph(State)
    graph.add_node("requirements", requirements)
    graph.add_node("analysis", analysis)
    graph.add_node("evaluation", evaluation)
    graph.add_node("release", release)
    graph.add_edge(START, "requirements")
    graph.add_edge("requirements", "analysis")
    graph.add_conditional_edges("analysis", lambda s: s["route"], ["analysis", "evaluation"])
    graph.add_conditional_edges("evaluation", lambda s: s["route"], ["evaluation", "analysis", "release"])
    graph.add_edge("release", END)
    return graph.compile()


GRAPH = _graph()


def _metric(request, row):
    """Use the objective's units. Keep unavailable measurements null, never zero."""
    objective = request["objective"]
    if objective == "net_value":
        primary = ("projected_net", row["estimated_net_usd"], "USD")
    elif objective == "max_confirmed_outcomes":
        rate = row["outcomes"] / row["spend_usd"] if row["outcomes"] is not None and row["spend_usd"] else None
        primary = ("outcomes_per_dollar", rate, "outcomes/USD")
    else:
        primary = ("cost_per_outcome", row["cpa_usd"], "USD")
    status = row["decision_reason"]
    if status in ("Not proposed", "Shared scope limit reached", "Request budget used", "Another offer won the single booking"):
        status = "Eligible"
    return {
        "ad_id": row["ad_id"], "region": row["region"], "spend_usd": row["spend_usd"],
        "qualifying_outcomes": row["outcomes"], "primary_metric": primary[0],
        "primary_value": team.rounded(primary[1]), "primary_unit": primary[2],
        "secondary_metric": request["secondary_metric"], "secondary_value": team.rounded(row["quality_pct"]),
        "limit": request["secondary_limit_pct"], "operator": request["secondary_operator"], "status": status,
    }


def output(state):
    request, draft = state["request"], state["draft"]
    return {
        "case_id": request["case_id"],
        "allocations_json": [{k: a[k] for k in ("ad_id", "region", "allocation_usd")} for a in draft["allocations"]],
        "unallocated_budget_usd": draft["unallocated_usd"],
        "decision_metrics_json": [_metric(request, d) for d in draft["evidence"]],
        "rationale": state["rationale"],
    }


class Busy(Exception):
    pass


_lock = Lock()
_cache = OrderedDict()
_interrupted = OrderedDict()


def _invoke(key, request):
    # Replay identical, validated tool selections only after a provider interruption.
    # Re-read SQLite and check the full graph again, including the final audit.
    now = time.monotonic()
    for expired in [k for k, (until, _) in _interrupted.items() if until <= now]:
        del _interrupted[expired]
    _, steps = _interrupted.get(key, (0, {}))
    gemini.check_budget(max(1, 3 - len(steps)))
    _interrupted.pop(key, None)
    token = gemini.run_steps.set(steps)
    try:
        with tracing_context(enabled=False):
            return GRAPH.invoke({"request": request})
    except gemini.Interrupted:
        if steps:
            _interrupted[key] = (time.monotonic() + 600, steps)
            if len(_interrupted) > 8:
                _interrupted.popitem(last=False)
        raise
    finally:
        gemini.run_steps.reset(token)


def _version():
    db = market_tools.DATABASE
    wal = db.with_name(db.name + "-wal")
    return (db, db.stat().st_mtime_ns, wal.stat().st_mtime_ns if wal.exists() else None, gemini.MODEL)


def recommend(case_id):
    """Only verified results are cached. Bound concurrency and never retry network errors."""
    if not _lock.acquire(blocking=False):
        raise Busy("A recommendation is running. Please wait for it to finish.")
    try:
        request = market_tools.get_request(case_id)
        key = (case_id, _version())
        if key in _cache:
            return _cache[key]
        result = _invoke(key, request)
        if key[1] != _version():
            raise NeedsReview("The evidence changed. Reload the client request.")
        answer = output(result)
        _cache[key] = answer
        if len(_cache) > 64:
            _cache.popitem(last=False)
        return answer
    finally:
        _lock.release()
