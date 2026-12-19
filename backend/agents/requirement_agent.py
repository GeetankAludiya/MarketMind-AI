"""Read client requirements. Run python -m backend.agents.requirement_agent case_43 --qwen"""
import argparse
import http.client
import json
import re
import sqlite3

from .. import market_tools as tools, qwen_reader


SIGNED_REVIEW = "Verify signed seven-day reports before relying on the dashboard totals."

# Each pattern has a matching example in the shortlist. Keep the original sentence as evidence.
PATTERNS = {
    "minimum_results": r"require at least (\d+) confirmed outcomes before funding an unproven option",
    "reference": r"\b(delivery_\d+)\b",
    "booking": r"\bone more \$([\d.]+) block\b|\bfull-budget alternatives\b",
    "audit": r"audited rate must be at least (\d+(?:\.\d+)?)%",
    "quality": r"caps the [^?]+? at (\d+(?:\.\d+)?)%",
    "capacity": r"additional spend.*operating cutoff",
    "market_split": r"available room in each approved market",
    "reconciliation": r"latest signed seven-day reconciliation",
    "funnel": r"final result disagree",
    "breakdown": r"explain which breakdown matters",
}


def extract_rules(question):
    """Parse the supported conditions, keeping scope and evidence for each one."""
    rules = []
    for sentence in qwen_reader.sentences(question):
        for kind, pattern in PATTERNS.items():
            match = re.search(pattern, sentence, flags=re.I)
            if not match:
                continue
            rule = {"kind": kind, "quote": sentence}
            if kind == "minimum_results":
                rule.update(minimum=int(match[1]), applies_to="unproven options only")
            elif kind == "reference":
                rule["delivery_id"] = match[1].lower()
            elif kind in ("audit", "quality"):
                rule.update(operator=">=" if kind == "audit" else "<=", percent=float(match[1]))
            elif kind == "booking":
                if match[1]:
                    rule.update(block_usd=float(match[1]), max_bookings=1)
                else:
                    text = question.lower()
                    rule.update(full_budget=True, max_bookings=1 if "at most one" in text else None,
                                round_down="rounding down" in text,
                                positive_net_only="positive net value" in text)
                rule["terms"] = [s for s in qwen_reader.sentences(question)
                                 if re.search(r"published and effective|already reflect|at most one|"
                                              r"rounding down|before incentives", s, re.I)]
            rules.append(rule)
    return rules


def _read_focus(question, rules, review):
    """A local model may prioritize a check or flag a sentence outside the known rules."""
    try:
        selection = qwen_reader.select_focus(question)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, RuntimeError) as error:
        return {"mode": "fallback", "warning": f"Local model unavailable or invalid ({type(error).__name__}). "
                                              "Only the Python rules ran."}
    focus, quote = selection["focus"], selection["quote"]
    # Only accept a claim if the cited sentence actually contains the supported rule.
    matches = [r for r in rules if focus == r["kind"] and quote in [r["quote"], *r.get("terms", [])]]
    if matches:
        rules.insert(0, rules.pop(rules.index(matches[0])))
    elif focus != "none" or rules:
        review.append("Check the local model's selection against the question. Python kept the verified rules.")
    return {"mode": "qwen", "selection": selection, "matched": bool(matches)}


def _check_rule(rule, request, rows, review):
    """Return supporting IDs and required next checks. Do not allocate a budget."""
    kind = rule["kind"]
    allowed = [d for d in rows if d["eligible"] == 1 and d["ad_source"] == "campaign"]
    if kind == "reference":
        match = next((d for d in rows if d["delivery_id"] == rule["delivery_id"]), None)
        if match is None:
            review.append("The reference delivery is unavailable for this case and cutoff.")
        else:
            rule["reference_scope"] = match["scope_id"]
            rule["reference_eligible"] = match in allowed
        return "Compare the reference audience and outcome definition before using it as a benchmark."
    if kind == "minimum_results":
        rule["evidence"] = [{"delivery_id": d["delivery_id"], "confirmed": d["outcomes"],
                            "report": d["outcome_report"]} for d in allowed]
        return f"Require {rule['minimum']} confirmed results for unproven options only. Check which options are unproven."
    if kind in ("quality", "audit"):
        if (rule["operator"], rule["percent"]) != (request["secondary_operator"], request["secondary_limit_pct"]):
            review.append("The written percentage or direction differs from the database rule.")
        rule["missing_quality"] = [d["delivery_id"] for d in allowed if d["numerator"] is None
                                   or not d["denominator"]]
        return "Use the latest quality report by the cutoff. Leave missing rates unknown."
    if kind == "booking":
        if rule.get("block_usd", request["budget_usd"]) != request["budget_usd"]:
            review.append("The block price differs from the recorded request budget.")
        if rule.get("full_budget") and not all(rule.get(k) for k in ("max_bookings", "round_down", "positive_net_only")):
            review.append("Confirm reservation, rounding and profitability terms.")
        rule["pricing"] = [{"ad_id": d["ad_id"], "scope_id": d["scope_id"], "limit_id": d["limit_id"],
                            "source": d["price_source"], "unit_net_usd": d["unit_net_usd"],
                            "booking_usd": d["required_booking_usd"]} for d in allowed]
        if not rule["pricing"] or any(p["unit_net_usd"] is None or p["booking_usd"] is None
                                     for p in rule["pricing"]):
            review.append("Verify missing signed prices before comparing bookings.")
        return "Compare one full booking at a time using the signed contribution for each ad."
    if kind == "reconciliation":
        review.append(SIGNED_REVIEW)
        return "Use the latest signed seven-day reconciliation available by the cutoff."
    if kind in ("capacity", "market_split"):
        rule["limits"] = [{"delivery_id": d["delivery_id"], "scope_id": d["scope_id"],
                           "scope_cap_usd": d["scope_cap_usd"], "ad_cap_usd": d["ad_cap_usd"],
                           "remaining_capacity": d["remaining_capacity"]} for d in allowed]
        return "Apply each shared market limit once and check local capacity before spending."
    if kind == "funnel":
        return "Explain how the earlier event differs from the final result. Retrieve both stages for comparison."
    return "Compare performance by eligible audience and placement and explain the relevant difference."


def understand(case_id: str, *, use_qwen: bool = False) -> dict:
    """Produce an evidence-backed requirement record from one shortlisted request."""
    request = tools.get_request(case_id)
    question = request["question"]
    rules = extract_rules(question)
    review = []
    model = _read_focus(question, rules, review) if use_qwen else {"mode": "rules"}
    if not rules:
        review.append("No supported extra instruction was recognized. Read the full request.")
    # A quoted budget is a cross-check, never a replacement for the database amount.
    amounts = re.findall(r"(?:next |last |has |one more )\$(\d+(?:\.\d+)?)\b", question, re.I)
    if any(float(amount) != request["budget_usd"] for amount in amounts):
        review.append("The budget in the question conflicts with the database.")
    pricing = any(rule["kind"] == "booking" for rule in rules)
    evidence = tools.get_features(case_id) if pricing else tools.get_performance(case_id)
    if evidence["request"] != request:
        raise ValueError("The request changed during analysis. Please retry.")
    rows = evidence["deliveries"]
    if not any(d["eligible"] == 1 and d["ad_source"] == "campaign" for d in rows):
        review.append("No eligible client delivery found.")
    for rule in rules:
        rule["instruction"] = _check_rule(rule, request, rows, review)
    return {"request": request, "rules": rules, "review": review, "model": model,
            "tools": ["get_request", "get_features" if pricing else "get_performance"]}


def main():
    parser = argparse.ArgumentParser(description="Read the client's requirements for one shortlisted case.")
    parser.add_argument("case_id", nargs="?", default="case_43")
    parser.add_argument("--qwen", action="store_true", help="Ask local Qwen3 to identify the key condition.")
    parser.add_argument("--json", action="store_true", help="Show the full structured record.")
    args = parser.parse_args()
    try:
        result = understand(args.case_id, use_qwen=args.qwen)
    except (ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
        return
    r = result["request"]
    print(f"{r['client']} | {r['case_id']} | USD {r['budget_usd']:.2f} | Mode: {result['model']['mode']}")
    print(f"Use evidence through {r['as_of']}. Decision due {r['decision_deadline']}.")
    goals = {"cost_per_outcome": "Minimize cost per result",
             "max_confirmed_outcomes": "Maximize confirmed results",
             "net_value": "Maximize net contribution"}
    print("Goal:", goals[r["objective"]])
    print("What counts:", r["qualifying_outcome"])
    print(f"Quality: {r['secondary_metric'].replace('_', ' ')} {r['secondary_operator']} {r['secondary_limit_pct']:g}%")
    print("\nClient question:", r["question"])
    model = result["model"]
    if "warning" in model:
        print(model["warning"])
    if "selection" in model:
        print("Qwen3 highlighted:", model["selection"]["quote"] or "No sentence selected")
        if model["matched"]:
            print("Verified category:", model["selection"]["focus"].replace("_", " "))
    for rule in result["rules"]:
        print("\nCheck:", rule["instruction"])
        if rule["kind"] == "reference":
            print("Reference:", rule["delivery_id"])
        if rule.get("missing_quality"):
            print("Missing quality evidence:", ", ".join(rule["missing_quality"]))
        if rule.get("round_down"):
            print("Round down to whole orders. Leave the budget unused if neither booking earns positive net value.")
    for note in result["review"]:
        print("Review:", note)


if __name__ == "__main__":
    main()
