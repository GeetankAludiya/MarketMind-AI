"""Run the local MarketMind agents in order. See docs/guide.md for examples."""
import argparse
from collections import Counter
from copy import deepcopy
import json
import sqlite3
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from . import market_tools
from .agents import decision_agent, evaluator_agent, requirement_agent


class WorkflowState(TypedDict, total=False):
    case_id: str
    budget_usd: float
    use_qwen: bool
    constraints: dict
    model_info: dict
    requirements: dict
    draft: dict
    checks: list[dict]
    steps: list[str]


def _requirements(state):
    record = requirement_agent.understand(state["case_id"], use_qwen=state["use_qwen"])
    steps = ["Requirements"]
    if state.get("model_info"):
        record["model"] = state["model_info"]
        steps.insert(0, "Manual filters" if record["model"]["mode"] == "manual" else "Gemini selected plan_budget")
    if state.get("constraints"):
        record["constraints"] = deepcopy(state["constraints"])
    return {"requirements": record, "steps": steps}


def _decision(state):
    # Preserve the original interpretation even if a draft later needs correction.
    plan = decision_agent.build_plan(deepcopy(state["requirements"]), budget_usd=state["budget_usd"])
    return {"draft": plan, "steps": state["steps"] + ["Decision"]}


def _evaluate(state):
    check = evaluator_agent.evaluate(state["draft"], case_id=state["case_id"],
                                    budget_usd=state["budget_usd"], constraints=state.get("constraints"))
    return {"checks": state["checks"] + [check],
            "steps": state["steps"] + ["Evaluation " + check["verdict"]]}


def _route(state):
    check = state["checks"][-1]
    # Human review always takes precedence. Never retry a model disagreement.
    if check["verdict"] == "FAIL" and not check["review"] and len(state["checks"]) == 1:
        return "correct"
    return END


def _correct(state):
    """Repair an accounting error or rebuild once from the original request and fresh evidence."""
    draft = state["draft"]
    errors = state["checks"][-1]["errors"]
    if errors == [evaluator_agent.BALANCE_ERROR]:
        total = sum(evaluator_agent.amount_cents(a["allocation_usd"]) for a in draft["allocations"])
        budget = evaluator_agent.amount_cents(state["budget_usd"])
        if total <= budget:
            corrected = dict(draft, allocated_usd=total / 100, unallocated_usd=(budget - total) / 100)
            return {"draft": corrected, "steps": state["steps"] + ["Recalculate totals"]}
    # Never let a failed draft set the new budget or change client requirements.
    fresh = decision_agent.build_plan(deepcopy(state["requirements"]), budget_usd=state["budget_usd"])
    return {"draft": fresh, "steps": state["steps"] + ["Rebuild from SQLite"]}


def _build_graph():
    graph = StateGraph(WorkflowState)
    graph.add_node("understand", _requirements)
    graph.add_node("decide", _decision)
    graph.add_node("evaluate", _evaluate)
    graph.add_node("correct", _correct)
    graph.add_edge(START, "understand")
    graph.add_edge("understand", "decide")
    graph.add_edge("decide", "evaluate")
    graph.add_conditional_edges("evaluate", _route, ["correct", END])
    graph.add_edge("correct", "evaluate")
    return graph.compile()


_GRAPH = _build_graph()


def run_workflow(case_id: str, *, budget_usd=None, use_qwen: bool = False,
                 constraints=None, model_info=None) -> dict:
    """Return the checked plan, or a review/failure record with no proposed spending."""
    request = market_tools.get_request(case_id)
    cents = decision_agent.scenario_budget(request, budget_usd)
    # Keep campaign data local even when a shell has tracing configured.
    with tracing_context(enabled=False):
        state = _GRAPH.invoke({"case_id": case_id, "budget_usd": cents / 100,
                               "use_qwen": use_qwen, "constraints": constraints,
                               "model_info": model_info, "checks": []})
    check = state["checks"][-1]
    accepted = check["verdict"] == "PASS"
    return {
        "case_id": case_id, "budget_usd": cents / 100, "verdict": check["verdict"],
        "steps": state["steps"], "checks": state["checks"], "model": state["requirements"]["model"],
        "plan": state["draft"] if accepted else None,
    }


def _show(result):
    print(" -> ".join(result["steps"]))
    for index, check in enumerate(result["checks"], 1):
        for note in check["errors"] + check["review"]:
            print(f"Check {index}: {note}")
    if result["plan"] is None:
        print("No recommendation released. Review the issues above.")
    else:
        decision_agent._describe(result["plan"])


def main():
    parser = argparse.ArgumentParser(description="Run the MarketMind AI LangGraph workflow.")
    parser.add_argument("case_id", nargs="?", help="Shortlisted request ID. Default: case_37.")
    parser.add_argument("--budget", help="Temporary USD budget within the original limit.")
    parser.add_argument("--qwen", action="store_true", help="Ask local Qwen3 to check the requirement.")
    parser.add_argument("--all", action="store_true", help="Run all shortlisted cases in Python mode.")
    parser.add_argument("--json", action="store_true", help="Print the full checked result.")
    args = parser.parse_args()
    if args.all and (args.case_id or args.budget is not None or args.qwen):
        parser.error("Use --all alone or with --json. For a budget or Qwen3, select one request.")
    try:
        cases = [r["case_id"] for r in market_tools.list_requests()] if args.all else [args.case_id or "case_37"]
        results = [run_workflow(key, budget_usd=args.budget, use_qwen=args.qwen) for key in cases]
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    counts = Counter(r["verdict"] for r in results)
    if args.json:
        print(json.dumps(results if args.all else results[0], indent=2, allow_nan=False))
    elif args.all:
        for result in results:
            if result["verdict"] != "PASS" or len(result["checks"]) > 1:
                print(result["case_id"], " -> ".join(result["steps"]))
        print(f"{len(results)} requests | {counts['PASS']} passed | {counts['REVIEW']} need review | "
              f"{counts['FAIL']} failed")
    else:
        _show(results[0])
    return 1 if counts["FAIL"] else 2 if counts["REVIEW"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
