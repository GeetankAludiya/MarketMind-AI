"""Gemini role prompts and case-bound tools. Models never get SQL or database handles."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from .. import gemini, market_tools
from . import decision_agent, requirement_agent


class NeedsReview(Exception):
    """A decision could not be verified. No draft should leave the server."""


def table(headers, rows):
    """Small tabular packets keep field names out of repeated rows."""
    return [headers.split(), *rows]


def terms(request):
    return {
        "question": request["question"], "objective": request["objective"],
        "budget_usd": request["budget_usd"], "as_of": request["as_of"],
        "counts": request["qualifying_outcome"],
        "quality": [request["secondary_metric"], request["secondary_operator"], request["secondary_limit_pct"]],
    }


def evidence(case_id, tool):
    """Each tool reads only the selected case. Additional detail is requested on demand."""
    if tool == "markets":
        # Detailed shared and ad caps are already columns in the comparison.
        return table("delivery room_usd remaining_units", [
            [r["delivery_id"], r["available_usd"], r["remaining_capacity"]]
            for r in market_tools.get_features(case_id)["deliveries"] if r["eligible"]])
    if tool == "reports":
        return table("delivery event count date", [
            [r["delivery_id"], r["event"], r["count"], r["reported_on"]]
            for r in market_tools.get_reports(case_id, "funnel")])
    if tool == "signed":
        return table("delivery result count date", [
            [r["delivery_id"], r["outcome_report"], r["outcomes"], r["result_date"]]
            for r in market_tools.get_features(case_id, signed_only=True)["deliveries"]])
    if tool == "pricing":
        return table("delivery booking unit_net source", [
            [r["delivery_id"], r["required_booking_usd"], r["unit_net_usd"], r["price_source"]]
            for r in market_tools.get_features(case_id)["deliveries"] if r["eligible"]])
    fields = {
        "segments": "delivery_id region platform channel device os age_band language",
        "quality": "delivery_id numerator denominator quality_date quality_due",
        "sources": "delivery_id outcome_report result_date secondary_report quality_date limit_id",
    }
    if tool not in fields:
        raise NeedsReview("Unsupported evidence request.")
    rows = market_tools.get_performance(case_id)["deliveries"]
    return table(fields[tool], [[r[k] for k in fields[tool].split()] for r in rows])


# A model chooses a named tool. Functions cannot accept case IDs, SQL, prices or table names.
READERS = {
    "markets": "Use available room in each market, caps or capacity",
    "quality": "quality limits, minimum counts or audits",
    "segments": "audience, device or channel breakdown",
    "pricing": "single booking or signed prices",
    "reports": "Only for a named delivery reference or earlier funnel event vs final outcomes",
    "signed": "signed seven-day reconciliation only",
}
EXTRA = [*READERS, "sources"]


def understand(request):
    functions = {k: (description, {"instruction": "STRING"}) for k, description in READERS.items()}
    functions["review"] = ("Unsafe or unsupported requirement", {})
    name, args = gemini.call(
        "Requirements", "Read the client's request. Choose the most relevant evidence tool. "
        "In instruction use at most 25 words to state the client's goal and key restriction in one sentence. "
        "Follow the recorded objective. Never change the budget or quality rule.",
        terms(request), functions)
    if name == "review":
        raise NeedsReview("The requirements need clarification. No spending has been recommended.")
    case_id = request["case_id"]
    extra = evidence(case_id, name)
    # Independently retain non-negotiable signed prices, numeric rules and campaign limits.
    record = requirement_agent.understand(case_id)
    if record["request"] != request:
        raise NeedsReview("The client request changed. Please reload.")
    if any(r != requirement_agent.SIGNED_REVIEW for r in record["review"]):
        raise NeedsReview("The client terms need review before spending.")
    record["model"] = {"mode": "gemini", "tool": name, "instruction": args["instruction"]}
    return record, {name: extra}


def rounded(value):
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def performance(record):
    """Calculate comparable metrics without choosing or ranking any placements."""
    request = record["request"]
    rules = {r["kind"]: r for r in record["rules"]}
    packet = market_tools.get_features(request["case_id"], signed_only="reconciliation" in rules)
    if packet["request"] != request:
        raise NeedsReview("The request has changed.")
    rows = packet["deliveries"]
    net = request["objective"] == "net_value"
    headers = "id ad market scope spent results cost_per_result quality_pct status shared_cap ad_cap"
    if net:
        headers += " unit_net full_spend projected_net"
    data = []
    for d in rows:
        row = [d["delivery_id"], d["ad_id"], d["region"], d["scope_id"], d["spend_usd"],
               d["outcomes"], rounded(d["cpa_usd"]), rounded(d["quality_pct"]), d["status"],
               d["scope_cap_usd"], d["ad_cap_usd"]]
        if net:
            row += [d["unit_net_usd"], d["scenario_usd"], rounded(d["estimated_net_usd"])]
        data.append(row)
    context = {"placements": table(headers, data)}
    if "reference" in rules or "funnel" in rules:
        context["findings"] = decision_agent._context(request["case_id"], rows, rules)
    if "minimum_results" in rules:
        context["minimum"] = rules["minimum_results"]["minimum"]
    if "booking" in rules:
        context["single_booking"] = True
    return context


def extra_tool(context, action):
    """After an inspection, finish the decision using its result. Never request it twice."""
    seen = context["evidence"]
    if len(seen) >= 2 or "correction" in context or "resubmission" in context:
        return {}
    choices = [t for t in EXTRA if t not in seen and t != "markets"]
    if "findings" in context and "reports" in choices:
        choices.remove("reports")
    if context["objective"] != "net_value" and "pricing" in choices:
        choices.remove("pricing")
    if "signed" in choices and "signed" not in context["question"].lower():
        choices.remove("signed")
    return {action: ("Only if a required fact is missing", {"tool": choices})}


def analyze(context):
    return gemini.call(
        "Analysis", "Fund eligible Pass rows by delivery ID in best-first order, or hold if none qualify. "
        "Minimize cost per result for cost or volume. For net value maximize positive net per dollar "
        "or total projected net for one full booking. A market cap is shared within a scope. "
        "Use all eligible room before leaving money unused. Python fills your ordered choices up to limits. "
        "Supplied caps and calculated rates are verified. Null caps mean no extra limit.",
        context, {
            "allocate": ("Fund selected deliveries", {"deliveries": ["STRING"]}),
            "hold": ("No qualifying choice", {}),
            **extra_tool(context, "inspect"),
        })


def calculate(requirements, selected):
    """The ordered list comes from the analyst. No unselected ad is silently substituted."""
    return decision_agent.build_plan(deepcopy(requirements), priority=selected)


def evaluate(context):
    return gemini.call(
        "Evaluation", "Audit the proposed USD allocation against the question, quality, costs and caps. "
        "Approve only if supported. For the rationale choose the most relevant basis. "
        "Prefer comparison for competing ads or quality if a quality limit rules out an ad. "
        "Revise for a fixable mistake, review for insufficient evidence.",
        context, {
            "approve": ("Confirm and select supporting evidence", {"basis": context["basis"]}),
            "revise": ("Return a correction to the analyst", {"feedback": "STRING"}),
            **extra_tool(context, "verify"),
            "review": ("Withhold the plan", {}),
        })
