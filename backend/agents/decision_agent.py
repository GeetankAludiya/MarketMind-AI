"""Create a read-only spending draft. Try python -m backend.agents.decision_agent case_37"""
import argparse
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
import sqlite3

from .. import market_tools as tools
from . import requirement_agent


def _cents(amount):
    try:
        value = Decimal(str(amount)) * 100
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Enter a dollar amount, for example 90 or 90.50.") from exc
    if not value.is_finite() or value < 0 or value != int(value):
        raise ValueError("Use a nonnegative dollar amount with at most two decimal places.")
    return int(value)


def _rate(row):
    """Historical results per cent. Compare exact rates before rounding."""
    return Fraction(row["outcomes"], _cents(row["spend_usd"]))


def _projection(row, spend):
    """Recalculate at the actual proposed spend, including any partial allocation."""
    results = _rate(row) * spend
    if row["price_source"] == "Reservation":
        results = int(results)
    net = None
    if row["unit_net_usd"] is not None:
        net = results * _cents(row["unit_net_usd"]) - spend
    return results, net


def _context(case_id, rows, rules):
    """Look up earlier steps separately so they cannot replace confirmed outcomes."""
    notes = []
    if "reconciliation" in rules:
        for row in rows:
            if row["eligible"] and row["outcome_report"]:
                notes.append(f"{row['delivery_id']} uses the signed seven-day count of {row['outcomes']} "
                             f"from {row['outcome_report']} dated {row['result_date']}.")
    if "reference" not in rules and "funnel" not in rules:
        return notes

    groups = {}
    for report in tools.get_reports(case_id, "funnel"):
        events = groups.setdefault(report["delivery_id"], {})
        events.setdefault(report["event"], report)  # newest snapshot for each event
    if "reference" in rules:
        ref = rules["reference"]["delivery_id"]
        events = groups.get(ref, {})
        comparable = [(r, groups[r["delivery_id"]]["outbound_click"]) for r in rows
                      if r["eligible"] and "outbound_click" in groups.get(r["delivery_id"], {})]
        if "outbound_click" in events and comparable:
            old = next(d for d in rows if d["delivery_id"] == ref)
            current, clicks = comparable[0]
            previous = events["outbound_click"]
            if old["impressions"] and current["impressions"]:
                notes.append(f"Paid click rate: {100 * previous['count'] / old['impressions']:.2f}% "
                             f"on {ref} ({previous['report_id']}) versus "
                             f"{100 * clicks['count'] / current['impressions']:.2f}% "
                             f"on {current['delivery_id']} ({clicks['report_id']}). "
                             "Use this only to compare clicks. The older run lacks a confirmed result count.")
        elif "landing_engaged_session" in events and "landing_page_session" in events:
            engaged, total = events["landing_engaged_session"], events["landing_page_session"]
            notes.append(f"{ref} recorded {engaged['count']} engaged sessions out of {total['count']} "
                         f"({engaged['report_id']}, {total['report_id']}). "
                         f"{engaged['measurement_definition']} Session engagement and the current "
                         "click rate use different denominators. Exclude this benchmark.")
        else:
            notes.append(f"Insufficient like-for-like evidence for {ref}.")
        if not rules["reference"].get("reference_eligible"):
            notes.append(f"{ref} is outside the eligible scope. Exclude it from the spending comparison.")
    if "funnel" in rules:
        for row in rows:
            if row["eligible"] and row["ad_source"] == "campaign":
                for event, report in groups.get(row["delivery_id"], {}).items():
                    notes.append(f"{row['delivery_id']} | {event.replace('_', ' ')}: {report['count']} "
                                 f"({report['report_id']}). Only the {row['outcomes']} confirmed results "
                                 f"({row['outcome_report']}) count toward the goal.")
                    if row["measurement_definition"]:
                        notes.append(row["measurement_definition"])
    return notes


def _allocate(rows, budget, objective, rules, hold, priority=None):
    """Rank allowed placements and consume shared room only when a placement is funded."""
    options = []
    room = {}
    booking = rules.get("booking")
    minimum = rules.get("minimum_results", {}).get("minimum")
    for row in rows:
        row.update(allocation_usd=0, projected_results=None, projected_net_usd=None,
                   decision_reason=row["status"])
        if not row["basic_pass"]:
            continue
        if hold:
            row["decision_reason"] = "Waiting for requirement review"
            continue
        if minimum and row["outcomes"] < minimum:
            row["decision_reason"] = f"Below {minimum} confirmed results. Verify prior approval before funding."
            continue

        scope = row["scope_id"]
        shared = row["scope_cap_usd"]
        room[scope] = min(room.get(scope, budget), budget if shared is None else _cents(shared))
        cap = min(budget, _cents(row["available_usd"]), room[scope])
        rate = _rate(row)
        if row["remaining_capacity"] is not None:
            # A count of appointments or products cannot automatically be converted to dollars.
            if cap * rate > row["remaining_capacity"]:
                row["decision_reason"] = "Confirm capacity units before booking"
                continue

        if booking:
            cost = row["required_booking_usd"]
            if cost is None or _cents(cost) <= 0 or _cents(cost) > cap:
                row["decision_reason"] = "Full booking does not fit the available budget or caps"
                continue
            cap = _cents(cost)
        score = rate
        if objective == "net_value":
            if row["unit_net_usd"] is None:
                row["decision_reason"] = "Missing verified contribution"
                continue
            _, net = _projection(row, cap)
            if net <= 0:
                row["decision_reason"] = "No positive net contribution"
                continue
            # Compare complete reservations by total net, divisible ads by net per cent.
            score = net if booking else net / cap
        options.append((score, cap, row))

    remaining = budget
    booked = False
    if priority is None:
        # Deterministic reference run for offline checks.
        ordered = sorted(options, key=lambda x: (-x[0], x[2]["delivery_id"]))
    else:
        by_id = {item[2]["delivery_id"]: item for item in options}
        if len(set(priority)) != len(priority) or any(key not in by_id for key in priority):
            raise ValueError("Choose each eligible, affordable delivery at most once.")
        ordered = [by_id[key] for key in priority]
        for key, (_, _, candidate) in by_id.items():
            if key not in priority:
                candidate["decision_reason"] = "Not proposed"
    for score, cap, row in ordered:
        scope = row["scope_id"]
        if booked:
            row["decision_reason"] = "Another offer won the single booking"
            continue
        spend = min(remaining, room[scope], cap)
        if not spend:
            row["decision_reason"] = "Request budget used" if not remaining else "Shared scope limit reached"
            continue
        results, net = _projection(row, spend)
        row.update(allocation_usd=spend / 100, projected_results=round(float(results), 2),
                   projected_net_usd=None if net is None else round(float(net) / 100, 2),
                   decision_reason="Selected")
        remaining -= spend
        room[scope] -= spend
        booked = bool(booking)
    return remaining


def decide(case_id: str, *, budget_usd=None, use_qwen: bool = False) -> dict:
    """Read one shortlisted case, verify its evidence and propose a budget split."""
    requirements = requirement_agent.understand(case_id, use_qwen=use_qwen)
    return build_plan(requirements, budget_usd=budget_usd)


def scenario_budget(request: dict, budget_usd=None) -> int:
    """Return the authorized scenario amount in cents."""
    original = _cents(request["budget_usd"])
    budget = original if budget_usd is None else _cents(budget_usd)
    if not 0 < budget <= original:
        raise ValueError(f"Choose a positive budget up to USD {original / 100:.2f}.")
    return budget


def build_plan(requirements: dict, *, budget_usd=None, priority=None) -> dict:
    """Use the requirements already extracted for this run, including review flags."""
    request = requirements["request"]
    case_id = request["case_id"]
    budget = scenario_budget(request, budget_usd)

    rules = {r["kind"]: r for r in requirements["rules"]}
    signed = "reconciliation" in rules
    data = tools.get_features(case_id, signed_only=signed)
    if data["request"] != request:
        raise ValueError("Request changed during retrieval. Please retry.")
    rows = data["deliveries"]
    review = list(requirements["review"])
    if signed:
        eligible = [d for d in rows if d["eligible"] and d["ad_source"] == "campaign"]
        if eligible and all(d["outcomes"] is not None and d["outcome_report"] for d in eligible):
            review = [msg for msg in review if msg != requirement_agent.SIGNED_REVIEW]

    objective = request["objective"]
    policy = {
        "cost_per_outcome": "Lowest historical cost per confirmed result first.",
        "max_confirmed_outcomes": "Most confirmed results per dollar first.",
        "net_value": ("Choose the single full booking with the highest positive net contribution."
                      if "booking" in rules else "Highest positive net contribution per dollar first.")
    }[objective]
    notes = _context(case_id, rows, rules)
    scenario = requirements.get("constraints")
    if scenario:
        filters, minimum = scenario["filters"], scenario["min_results"]
        for row in rows:
            if not all(row[key] == value for key, value in filters.items()):
                row.update(basic_pass=False, status="Outside the selected filters", available_usd=0)
            elif minimum and (row["outcomes"] or 0) < minimum:
                row.update(basic_pass=False, status=f"Fewer than {minimum} confirmed results", available_usd=0)
        if filters:
            notes.append("Selected placements only. " + ", ".join(f"{k} = {v}" for k,v in filters.items()))
        if minimum:
            notes.append(f"Each placement must have at least {minimum} historical confirmed results.")
    if "minimum_results" in rules:
        minimum = rules["minimum_results"]["minimum"]
        notes.append(f"Unproven options need at least {minimum} confirmed results. Pending counts are excluded.")
    if "market_split" in rules or "capacity" in rules:
        notes.append("Shared limits apply once per scope. Each proposed amount respects local placement caps.")
    remaining = _allocate(rows, budget, objective, rules, hold=bool(review), priority=priority)
    allocations = []
    for row in rows:
        if row["allocation_usd"]:
            allocations.append({k: row[k] for k in (
                "delivery_id", "scope_id", "ad_id", "region", "allocation_usd",
                "projected_results", "projected_net_usd", "outcome_report", "secondary_report", "limit_id")})
        if row["decision_reason"].startswith(("Confirm capacity", "Below ", "Missing verified")):
            review.append(f"{row['delivery_id']}: {row['decision_reason']}")
    if "breakdown" in rules and allocations:
        for row in rows:
            if row["allocation_usd"]:
                dimensions = [row[k] for k in ("region", "channel", "device", "os", "language", "age_band")]
                notes.append(f"{row['scope_id']} covers " + ", ".join(filter(None, dimensions))
                             + ". Compare only approved combinations of market and audience.")
    if remaining:
        if review:
            notes.append("Hold the unused amount pending review.")
        elif "booking" in rules:
            costs = [_cents(row["required_booking_usd"]) for row in rows
                     if row["basic_pass"] and row["required_booking_usd"] is not None]
            if costs and min(costs) > budget:
                price = min(costs)
                notes.append(f"A full booking costs at least ${price / 100:,.2f}. "
                             f"This budget is ${(price - budget) / 100:,.2f} short. Partial bookings are not allowed.")
            else:
                notes.append("Only one complete, affordable, positive-net booking is allowed.")
        elif allocations:
            notes.append("The remaining budget exceeds what the eligible placements can use under the current limits.")
        else:
            notes.append("No placement meets the funding conditions. See the reasons for each ad.")
    return dict(case_id=case_id, status="Review" if review else ("Draft" if allocations else "Hold"),
                budget_usd=budget / 100, allocated_usd=(budget - remaining) / 100,
                unallocated_usd=remaining / 100, policy=policy, allocations=allocations,
                notes=notes, review=review, evidence=rows, requirements=requirements)


def _describe(result):
    request = result["requirements"]["request"]
    print(f"{request['client']} | {request['case_id']} | {result['status']} | As of {request['as_of']}")
    print(f"Budget USD {result['budget_usd']:.2f}   Proposed USD {result['allocated_usd']:.2f}   "
          f"Unspent USD {result['unallocated_usd']:.2f}")
    print(result["policy"])
    print("What counts:", request["qualifying_outcome"])
    print(f"Quality rule: {request['secondary_metric'].replace('_', ' ')} "
          f"{request['secondary_operator']} {request['secondary_limit_pct']:g}%")
    for item in result["allocations"]:
        print(f"\nAllocate USD {item['allocation_usd']:.2f} to {item['ad_id']} in {item['region']} "
              f"({item['scope_id']}).")
        print(f"Estimated results at the historical rate: {item['projected_results']:g}")
        if item["projected_net_usd"] is not None:
            print(f"Estimated net contribution: USD {item['projected_net_usd']:.2f}")
    print("\nPlacement checks")
    for row in result["evidence"]:
        place = row["region"] or row["country"]
        if any(rule["kind"] == "breakdown" for rule in result["requirements"]["rules"]):
            place += " / " + " / ".join(str(row[k]) for k in ("device", "os", "channel") if row[k])
        cost = "unknown" if row["cpa_usd"] is None else f"USD {row['cpa_usd']:.2f}"
        quality = "unknown" if row["quality_pct"] is None else f"{row['quality_pct']:.2f}%"
        reason = row["decision_reason"]
        if row["status"] in ("Pending results", "Quality unknown"):
            due = row["outcome_due"] if row["status"] == "Pending results" else row["quality_due"]
            if due:
                reason += f" (due {due})"
        if (row["required_booking_usd"] and row["estimated_net_usd"] is not None
                and row["scenario_usd"] <= result["budget_usd"]):
            reason += f" (net at USD {row['scenario_usd']:.2f}: USD {row['estimated_net_usd']:.2f})"
        if row["eligible"] and row["scope_cap_usd"] is not None:
            reason += f" | shared cap USD {row['scope_cap_usd']:.2f}"
        if row["eligible"] and row["ad_cap_usd"] is not None:
            reason += f" | ad cap USD {row['ad_cap_usd']:.2f}"
        print(f"{row['ad_id']} | {place} | {row['delivery_id']} | cost/result {cost} | quality {quality} | {reason}")
    for note in result["notes"] + result["review"]:
        print(note)
    warning = result["requirements"]["model"].get("warning")
    if warning:
        print(warning)


def main():
    parser = argparse.ArgumentParser(description="Draft an allocation for one MarketMind AI request.")
    parser.add_argument("case_id", nargs="?", default="case_37")
    parser.add_argument("--budget", help="Temporary budget in USD, within the request limit.")
    parser.add_argument("--qwen", action="store_true", help="Ask local Qwen3 to check the client instruction.")
    parser.add_argument("--json", action="store_true", help="Include all source IDs, terms and calculations.")
    args = parser.parse_args()
    try:
        result = decide(args.case_id, budget_usd=args.budget, use_qwen=args.qwen)
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, ensure_ascii=True, allow_nan=False, indent=2))
    else:
        _describe(result)


if __name__ == "__main__":
    main()
