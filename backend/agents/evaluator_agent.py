"""Check a MarketMind AI draft against SQLite without calling the planner to grade it."""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import sqlite3

from .. import catalog, market_tools as tools


BALANCE_ERROR = "Allocations and unspent money must reconcile to the budget in cents."


def amount_cents(value):
    """Validate a JSON dollar amount and return exact integer cents."""
    if isinstance(value, bool) or not isinstance(value, (float, int, Decimal)):
        raise ValueError("Money fields must be numbers.")
    amount = Decimal(str(value)) * 100
    if not amount.is_finite() or amount < 0 or amount != int(amount):
        raise ValueError("Use nonnegative amounts in whole cents.")
    return int(amount)


def _index(records):
    if not isinstance(records, list):
        raise ValueError("Expected a list of delivery records.")
    indexed = {}
    for record in records:
        key = record["delivery_id"]
        if not isinstance(key, str) or key in indexed:
            raise ValueError(f"Invalid or repeated delivery ID: {key}")
        indexed[key] = record
    return indexed


def _read_source(case_id):
    """Read raw evidence, including any special signed counts required by the question."""
    source = tools.get_performance(case_id)
    request = source["request"]
    rows = _index(source["deliveries"])
    if "signed seven-day reconciliation" in request["question"].lower():
        reports = tools.get_reports(case_id, "outcome")
        for key, row in rows.items():
            if row["eligible"] != 1 or row["ad_source"] != "campaign":
                continue
            signed = [r for r in reports if r["delivery_id"] == key
                      and (r["measurement_definition"] or "").lower().startswith("signed seven-day reconciliation")
                      and r["reported_on"] <= request["as_of"]]
            latest = max(signed, key=lambda r: r["reported_on"], default={})
            row.update(outcome_report=latest.get("report_id"), outcomes=latest.get("count"),
                       result_date=latest.get("reported_on"), outcome_due=latest.get("settles_on"),
                       measurement_definition=latest.get("measurement_definition"))
    return request, rows


def _unit_value(request, row):
    """Check prices directly from the numeric field, dated question or signed offer."""
    if request["objective"] != "net_value":
        return None
    price = request["outcome_value_usd"]
    credit = request["incentive_cost_usd"]
    if price is not None:
        return amount_cents(price) - amount_cents(credit or 0)
    text = request["question"]
    if "full-budget alternatives" in text:
        match = re.search(r"full \$([0-9.]+) booking\. Contribution is \$([0-9.]+) per qualifying order",
                          row["reason"] or "")
        if match and credit is not None and float(match[1]) == row["ad_cap_usd"] == request["budget_usd"]:
            return amount_cents(Decimal(match[2])) - amount_cents(credit)
    else:
        date = re.search(r"published and effective on (\d{4}-\d{2}-\d{2})", text)
        prices = re.findall(r"\$(\d+(?:\.\d+)?) (?:per qualifying unit )?for "
                            + re.escape(row["ad_id"]) + r"\b", text)
        if date and date[1] <= request["as_of"] and "already reflect" in text and len(prices) == 1:
            return amount_cents(Decimal(prices[0]))
    raise ValueError(f"{row['delivery_id']} has no verifiable unit contribution.")


def _exclusion(r, d):
    if d["eligible"] != 1 or d["ad_source"] != "campaign":
        return "outside the allowed audience or campaign"
    if not d["outcomes"] or not d["spend_usd"] or not d["outcome_report"]:
        return "no confirmed positive historical rate"
    if not d["secondary_report"] or d["numerator"] is None or not d["denominator"]:
        return "quality evidence is missing"
    for field in ("delivery_date", "result_date", "quality_date", "outcome_due", "quality_due",
                  "limit_date", "effective_on"):
        if d[field] and d[field] > r["as_of"]:
            return f"{field} is after the cutoff"
    actual = Fraction(100 * d["numerator"], d["denominator"])
    limit = Fraction(str(r["secondary_limit_pct"]))
    if not {"<=": actual <= limit, ">=": actual >= limit}[r["secondary_operator"]]:
        return "quality rule failed"
    minimum = re.search(r"at least (\d+) confirmed outcomes before funding an unproven", r["question"], re.I)
    if minimum and d["outcomes"] < int(minimum[1]):
        return "below the minimum for an unproven option, verify prior approval"
    if d["remaining_capacity"] == 0:
        return "no remaining capacity"
    return None


def _project(row, spend, unit, whole):
    results = Fraction(row["outcomes"] * spend, amount_cents(row["spend_usd"]))
    if whole:
        results = int(results)
    net = None if unit is None else results * unit - spend
    return results, net


def _check_choices(options, used, remaining, fixed, errors):
    """Look for an affordable better offer or a profitable move between placements."""
    if fixed:
        if sum(o["spent"] > 0 for o in options) > 1:
            errors.append("Only one full booking is allowed.")
        best = max((o["score"] for o in options), default=0)
        actual = sum(o["score"] for o in options if o["spent"])
        if actual < best:
            errors.append("A better complete booking fits the budget.")
        return
    for option in options:
        if option["spent"] >= option["cap"]:
            continue
        scope = option["scope"]
        room = used[scope] < option["shared"]
        if remaining > 0 and room:
            errors.append(f"Unused budget can still fund {option['id']}.")
        for funded in options:
            if funded["spent"] and funded["score"] < option["score"] and (room or funded["scope"] == scope):
                errors.append(f"Moving spend from {funded['id']} to {option['id']} improves the objective.")


def _check_notes(plan, request, rows, errors):
    """Verify key references in the decision notes. This does not grade free-form prose."""
    notes = plan["notes"]
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise ValueError("Invalid decision notes.")
    text = " ".join(notes)
    if plan["unallocated_usd"] and not text.strip():
        errors.append("Explain why part of the budget is unspent.")
    question = request["question"].lower()
    reference = re.search(r"\bdelivery_\d+\b", question)
    cited = set(re.findall(r"\boutcome-report_\d+\b", text))
    allowed = {d["outcome_report"] for d in rows.values()}
    if reference or "final result disagree" in question:
        reports = tools.get_reports(request["case_id"], "funnel")
        allowed.update(r["report_id"] for r in reports)
        required = [reference[0]] if reference else [key for key, d in rows.items() if d["eligible"]]
        for key in required:
            if key not in text or not any(r["delivery_id"] == key and r["report_id"] in cited for r in reports):
                errors.append(f"Missing reference or funnel evidence for {key}.")
    if cited - allowed:
        errors.append("The notes cite an unrelated, outdated or unavailable outcome report.")


def _check_rules(requirements, request, errors, review):
    """Check numeric rules against the question, independently of model priority."""
    text = request["question"]
    rules = requirements["rules"]
    if not isinstance(rules, list):
        raise ValueError("Invalid extracted rules.")
    if not rules:
        review.append("No client instruction was extracted.")
    for rule in rules:
        if not rule["quote"] or rule["quote"] not in text:
            errors.append("An extracted rule is missing its original wording.")
    minimum = re.search(r"at least (\d+) confirmed outcomes", text, re.I)
    if minimum and not any(r.get("minimum") == int(minimum[1]) and
                           r.get("applies_to") == "unproven options only" for r in rules):
        errors.append("Incorrect minimum for unproven options.")
    reference = re.search(r"\bdelivery_\d+\b", text)
    if reference and not any(r.get("delivery_id") == reference[0] for r in rules):
        errors.append("Wrong client reference delivery.")
    if "full-budget alternatives" in text or "one more $" in text:
        booking = next((r for r in rules if r["kind"] == "booking"), {})
        if booking.get("max_bookings") != 1:
            errors.append("Missing single-booking restriction.")
        if "rounding down" in text and not booking.get("round_down"):
            errors.append("Missing whole-order rule.")
    quality = re.search(r"(caps the [^?]+? at|audited rate must be at least) ([\d.]+)%", text, re.I)
    if quality:
        op = "<=" if quality[1].lower().startswith("caps") else ">="
        limit = float(quality[2])
        if (op, limit) != (request["secondary_operator"], request["secondary_limit_pct"]):
            review.append("The written quality target conflicts with the recorded target.")
        if not any(r.get("operator") == op and r.get("percent") == limit for r in rules):
            errors.append("The extracted quality target differs from the question.")


def _check_metrics(row, saved, errors):
    def divide(value, denominator):
        return value / denominator if value is not None and denominator else None

    expected = {
        "cpa_usd": divide(row["spend_usd"], row["outcomes"]),
        "quality_pct": divide(row["numerator"], row["denominator"]),
        "ctr_pct": divide(row["clicks"], row["impressions"]),
        "cpc_usd": divide(row["spend_usd"], row["clicks"]),
        "conversion_pct": divide(row["outcomes"], row["clicks"]),
    }
    for field, value in expected.items():
        if field.endswith("_pct") and value is not None:
            value *= 100
        actual = saved[field]
        if actual is None and value is None:
            continue
        if (value is None or type(actual) not in (float, int)
                or not math.isclose(actual, value, rel_tol=1e-10, abs_tol=1e-10)):
            errors.append(f"{row['delivery_id']}: incorrect {field}.")


def _audit(plan, case_id, expected_budget, errors, review, constraints):
    request, rows = _read_source(case_id)
    if plan["case_id"] != case_id or plan["requirements"]["request"] != request:
        errors.append("The case or client requirements differ from SQLite.")
    if plan["status"] not in {"Review", "Hold", "Draft"}:
        errors.append("Invalid draft status.")
    if not isinstance(plan["review"], list) or not all(isinstance(x, str) for x in plan["review"]):
        raise ValueError("Invalid review flags.")
    review.extend(plan["review"])
    if plan["status"] == "Review" and not review:
        review.append("The planner requested review.")
    model = plan["requirements"]["model"]
    if model.get("mode") == "qwen" and not model.get("matched"):
        review.append("The model and the verified requirements disagree.")
    _check_rules(plan["requirements"], request, errors, review)

    budget = amount_cents(plan["budget_usd"])
    if not 0 < budget <= amount_cents(request["budget_usd"]):
        errors.append("Budget exceeds the client limit or is zero.")
    if expected_budget is not None and budget != amount_cents(expected_budget):
        errors.append("The draft uses a different budget than the scenario requested.")
    if plan["requirements"].get("constraints") != constraints:
        errors.append("The scenario conditions differ from the requested filters.")
    matching, minimum = set(rows), None
    if constraints:
        matching = catalog.matching_ids(case_id, constraints["filters"])
        minimum = constraints["min_results"]
        if minimum is not None and (type(minimum) is not int or minimum < 1):
            raise ValueError("Invalid minimum.")
    items = _index(plan["allocations"])
    evidence = _index(plan["evidence"])
    if set(evidence) != set(rows):
        errors.append("Evidence does not cover exactly the deliveries for this case.")
    if items.keys() - rows.keys():
        errors.append("An allocation uses a delivery outside this request.")
    spent = {k: amount_cents(item["allocation_usd"]) for k, item in items.items()}
    total = sum(spent.values())
    left = amount_cents(plan["unallocated_usd"])
    if not all(spent.values()) or total != amount_cents(plan["allocated_usd"]) or total + left != budget:
        errors.append(BALANCE_ERROR)
    if plan["status"] != "Review" and plan["status"] != ("Draft" if items else "Hold"):
        errors.append("Draft status disagrees with the allocations.")

    text = request["question"]
    whole = "full-budget alternatives" in text
    block = re.search(r"one more \$([\d.]+) block", text)
    fixed = whole or bool(block)
    price = amount_cents(Decimal(block[1])) if block else amount_cents(request["budget_usd"])
    used = Counter()
    options = []
    for key, d in rows.items():
        item = items.get(key)
        amount = spent.get(key, 0)
        saved = evidence.get(key, {})
        if any(field not in saved or saved[field] != value for field, value in d.items()):
            errors.append(f"{key}: the supplied evidence differs from the source reports.")
        if saved:
            _check_metrics(d, saved, errors)
        if amount_cents(saved.get("allocation_usd", 0)) != amount:
            errors.append(f"{key}: evidence and allocation amounts disagree.")
        if item:
            fields = ("ad_id", "scope_id", "region", "outcome_report", "secondary_report", "limit_id")
            if any(field not in item or item[field] != d[field] for field in fields):
                errors.append(f"{key}: incorrect placement or source report ID.")
            if fixed and amount != price:
                errors.append(f"{key}: a full-price booking cannot be split.")
        scope = d["scope_id"]
        shared = budget if d["scope_cap_usd"] is None else amount_cents(d["scope_cap_usd"])
        cap = budget if d["ad_cap_usd"] is None else amount_cents(d["ad_cap_usd"])
        used[scope] += amount
        if used[scope] > shared:
            errors.append(f"{scope}: shared market limit exceeded.")
        if amount > cap:
            errors.append(f"{key}: ad limit exceeded.")
        if key not in matching or (minimum and (d["outcomes"] or 0) < minimum):
            if amount:
                errors.append(f"{key}: outside the additional client conditions.")
            continue
        reason = _exclusion(request, d)
        if reason:
            if amount:
                errors.append(f"{key}: {reason}.")
            continue
        unit = _unit_value(request, d)
        results, net = _project(d, amount, unit, whole)
        if d["remaining_capacity"] is not None and results > d["remaining_capacity"]:
            errors.append(f"{key}: projected results exceed remaining capacity.")
        if item:
            projected = round(float(results), 2)
            dollars = None if net is None else round(float(net) / 100, 2)
            for field, correct in [("projected_results", projected), ("projected_net_usd", dollars)]:
                if item[field] != correct or saved.get(field) != correct:
                    errors.append(f"{key}: incorrect {field}.")
            if net is not None and net <= 0:
                errors.append(f"{key}: the selected placement has no positive net contribution.")
        if fixed and price > min(cap, shared, budget):
            continue
        yield_per_cent = Fraction(d["outcomes"], amount_cents(d["spend_usd"]))
        score = yield_per_cent if unit is None else yield_per_cent * unit - 1
        if fixed:
            _, score = _project(d, price, unit, whole)
        if score > 0:
            options.append(dict(id=key, scope=scope, shared=shared, cap=cap, score=score, spent=amount))
    _check_notes(plan, request, rows, errors)
    # An explicit hold pending review must not be treated as permission to spend.
    if review and items:
        errors.append("Resolve the outstanding review before funding a placement.")
    if not review:
        _check_choices(options, used, budget - total, fixed, errors)


def evaluate(plan: dict, *, case_id: str | None = None, budget_usd=None, constraints=None) -> dict:
    """Evaluate a draft without modifying it. Pin case_id and budget_usd for external drafts."""
    errors, review = [], []
    try:
        if not isinstance(plan, dict) or not isinstance(plan.get("case_id"), str):
            raise ValueError("A draft needs a case ID.")
        if case_id is None:
            case_id = plan["case_id"]
        _audit(plan, case_id, budget_usd, errors, review, constraints)
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError) as exc:
        errors.append(f"Cannot verify the draft: {exc}")
    verdict = "FAIL" if errors else "REVIEW" if review else "PASS"
    return {"case_id": case_id, "verdict": verdict, "errors": errors, "review": review}


def run(case_id: str, *, budget_usd=None) -> dict:
    """Generate a fresh decision, then have the evaluator check it independently."""
    from .decision_agent import decide
    budget = tools.get_request(case_id)["budget_usd"] if budget_usd is None else budget_usd
    plan = decide(case_id, budget_usd=budget)
    verdict = evaluate(plan, case_id=case_id, budget_usd=budget)
    return {**verdict, "budget_usd": plan["budget_usd"], "allocated_usd": plan["allocated_usd"],
            "unallocated_usd": plan["unallocated_usd"], "allocations": plan["allocations"]}


def main():
    parser = argparse.ArgumentParser(description="Check one spending draft or all shortlisted requests.")
    parser.add_argument("case_id", nargs="?")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--all", action="store_true", help="Check every original shortlist budget.")
    source.add_argument("--draft", type=Path, help="Read an existing decision_agent.py --json file.")
    parser.add_argument("--budget", help="Expected temporary budget, in USD.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.all and (args.case_id or args.budget is not None):
        parser.error("Use --all alone or with --json.")
    try:
        if args.budget is not None:
            args.budget = Decimal(args.budget)
            amount_cents(args.budget)
        if args.all:
            results = [run(r["case_id"]) for r in tools.list_requests()]
        elif args.draft:
            plan = json.loads(args.draft.read_bytes())
            results = [evaluate(plan, case_id=args.case_id, budget_usd=args.budget)]
        else:
            results = [run(args.case_id or "case_37", budget_usd=args.budget)]
    except (ValueError, OSError, sqlite3.Error, InvalidOperation) as exc:
        parser.error(str(exc))
    counts = Counter(r["verdict"] for r in results)
    if args.json:
        print(json.dumps(results if args.all else results[0], indent=2, allow_nan=False))
    else:
        for r in results:
            if args.all and r["verdict"] == "PASS":
                continue
            print(f"{r['case_id']} | {r['verdict']}")
            if "allocations" in r:
                for a in r["allocations"]:
                    print(f"  {a['ad_id']} in {a['region']}: USD {a['allocation_usd']:.2f}")
                print(f"  Unspent: USD {r['unallocated_usd']:.2f} of USD {r['budget_usd']:.2f}")
            for note in r["errors"] + r["review"]:
                print("  " + note)
        if args.all:
            print(f"{len(results)} checked | {counts['PASS']} passed | {counts['REVIEW']} need review | "
                  f"{counts['FAIL']} failed")
        print("Checks cover source records, spending limits, quality, projections and placement choices.")
    return 1 if counts["FAIL"] else 2 if counts["REVIEW"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
