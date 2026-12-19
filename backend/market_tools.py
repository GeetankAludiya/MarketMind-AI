"""Read-only tools for MarketMind AI. Example: python -m backend.market_tools case_38"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3


DATABASE = Path(__file__).resolve().parents[1] / "data" / "MarketMind.sqlite"


class UnknownRequest(ValueError):
    """No marketing request exists for this ID."""


def _connect():
    db = sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def list_requests(client: str | None = None) -> list[dict]:
    """List shortlisted requests, optionally for one exact client name."""
    with closing(_connect()) as db:
        rows = db.execute("""
            SELECT case_id, client, budget_usd, objective, as_of, question
            FROM budget_requests
            WHERE ? IS NULL OR client = ? COLLATE NOCASE
            ORDER BY CAST(substr(case_id, 6) AS INTEGER)
        """, (client, client))
        return [dict(row) for row in rows]


def _request(db, case_id):
    row = db.execute("""
        SELECT b.*, r.outcome_value_usd, r.incentive_cost_usd, c.goal,
               c.qualifying_outcome, c.primary_metric, c.deadline_rule
        FROM budget_requests b
        JOIN marketing_requests r USING (case_id)
        JOIN campaigns c ON c.campaign_id = b.campaign_id
        WHERE b.case_id = ?
    """, (case_id,)).fetchone()
    if row:
        return dict(row)

    other = db.execute("""
        SELECT request_set, review_reason FROM marketing_requests WHERE case_id = ?
    """, (case_id,)).fetchone()
    if not other:
        raise UnknownRequest(f"Unknown request {case_id}. Try case_38.")
    if other["request_set"] == "sample":
        raise ValueError(f"{case_id} is a worked example. Choose a project request.")
    raise ValueError(f"{case_id} needs review. {other['review_reason']}")


def get_request(case_id: str) -> dict:
    """Get a shortlisted client's question, dates, goal, budget and quality rule."""
    with closing(_connect()) as db:
        return _request(db, case_id)


def _performance(db, case_id):
    # The view selects the latest applicable report IDs at the request cutoff.
    # Link those exact IDs to avoid counting several updates as separate runs.
    rows = db.execute("""
        SELECT p.delivery_id, p.ad_id, p.scope_id, p.region, p.eligible, p.ad_source,
               s.country, s.platform, s.channel, s.audience, s.device, s.os,
               s.language, s.age_band, p.delivery_date, d.impressions, d.clicks,
               p.spend_usd, p.outcomes, p.outcome_report, o.reported_on AS result_date,
               o.measurement_definition, p.outcome_due, p.secondary_report,
               q.numerator, q.denominator, q.reported_on AS quality_date,
               q.settles_on AS quality_due, p.scope_cap_usd, p.ad_cap_usd,
               p.remaining_capacity, p.limit_id, l.reason, l.reported_on AS limit_date,
               l.effective_on
        FROM request_performance p
        JOIN delivery_report d USING (delivery_id)
        JOIN case_scopes s ON s.scope_id = p.scope_id
        LEFT JOIN outcome_reports o ON o.report_id = p.outcome_report
        LEFT JOIN secondary_reports q ON q.report_id = p.secondary_report
        LEFT JOIN ad_limits l ON l.limit_id = p.limit_id
        WHERE p.case_id = ?
        ORDER BY p.eligible DESC, p.scope_id, p.ad_id, p.delivery_id
    """, (case_id,))
    return [dict(row) for row in rows]


def get_performance(case_id: str) -> dict:
    """Get the original request and one raw record per historical delivery."""
    with closing(_connect()) as db:
        db.execute("BEGIN")  # Both queries see the same snapshot.
        request = _request(db, case_id)
        return {"request": request, "deliveries": _performance(db, case_id)}


def _ratio(top, bottom):
    return None if top is None or not bottom else top / bottom


def _quality(request, row):
    if row["numerator"] is None or not row["denominator"]:
        return None
    # Compare before rounding. An 8.001% failure rate exceeds an 8% limit.
    left = row["numerator"] * 100
    right = request["secondary_limit_pct"] * row["denominator"]
    if request["secondary_operator"] == "<=":
        return left <= right
    if request["secondary_operator"] == ">=":
        return left >= right
    raise ValueError("Unknown quality rule")


def _status(row):
    """Return the first reason the placement must be set aside."""
    if row["eligible"] != 1 or row["ad_source"] != "campaign":
        return "Outside the request"
    if row["outcomes"] is None:
        return "Pending results"
    if row["outcomes"] <= 0 or row["spend_usd"] <= 0:
        return "No positive history"
    if row["quality_ok"] is None:
        return "Quality unknown"
    if not row["quality_ok"]:
        return "Quality rule failed"
    if row["ceiling_usd"] <= 0 or not row["has_capacity"]:
        return "No spending room"
    return "Pass"


def _price_terms(request, row):
    """Return the net unit value, source and required booking for known price formats."""
    value = request["outcome_value_usd"]
    incentive = request["incentive_cost_usd"]
    if value is not None:
        return value - (incentive or 0), "Numeric field", None

    text = request["question"]
    dates = re.findall(r"published and effective on (\d{4}-\d{2}-\d{2})", text)
    pairs = re.findall(r"\$(\d+(?:\.\d+)?) (?:per qualifying unit )?for (ad_\d+)", text)
    prices = {ad: float(amount) for amount, ad in pairs}
    block = re.search(r"one more \$(\d+(?:\.\d+)?) block", text)
    if (block and float(block[1]) == request["budget_usd"] and len(dates) == 1
            and dates[0] <= request["as_of"] and "already reflect" in text
            and len(prices) == len(pairs) and row["ad_id"] in prices):
        return prices[row["ad_id"]], "Signed question", float(block[1])

    offer = re.search(r"full \$(\d+(?:\.\d+)?) booking\. Contribution is "
                      r"\$(\d+(?:\.\d+)?) per qualifying order", row["reason"] or "")
    if (offer and "full-budget alternatives" in text and "rounding down" in text
            and float(offer[1]) == row["ad_cap_usd"] == request["budget_usd"]
            and incentive is not None):
        return round(float(offer[2]) - incentive, 2), "Reservation", float(offer[1])
    return None, "Review", None


def _project(request, row):
    """Compare a single placement at a time. Shared caps cannot be added together."""
    row.update(unit_net_usd=None, price_source=None, required_booking_usd=None,
               scenario_usd=None, expected_results=None, estimated_net_usd=None)
    if request["objective"] != "net_value" or row["status"] == "Outside the request":
        return
    value, source, booking = _price_terms(request, row)
    row.update(unit_net_usd=value, price_source=source, required_booking_usd=booking)
    spend = row["available_usd"] if booking is None else booking
    if not row["basic_pass"] or value is None or spend > row["available_usd"]:
        return

    # Only the reservation terms require rounding down to whole orders.
    results = spend * row["outcomes"] / row["spend_usd"]
    if source == "Reservation":
        results = round(100 * spend) * row["outcomes"] // round(100 * row["spend_usd"])
    if row["remaining_capacity"] is not None and results > row["remaining_capacity"]:
        return
    net = (results * round(value * 100) - round(spend * 100)) / 100
    row.update(scenario_usd=spend, expected_results=results, estimated_net_usd=net)


def get_reports(case_id: str, stage: str) -> list[dict]:
    """Retrieve reports for this case in newest-first order, including earlier snapshots."""
    if stage not in ("funnel", "outcome"):
        raise ValueError("Unknown report stage")
    with closing(_connect()) as db:
        _request(db, case_id)
        rows = db.execute("""
            SELECT o.delivery_id, o.report_id, o.event, o.count, o.reported_on,
                   o.settles_on, o.measurement_definition
            FROM budget_requests b
            JOIN case_scopes s USING (case_id)
            JOIN delivery_report d USING (scope_id)
            JOIN outcome_reports o USING (delivery_id)
            WHERE b.case_id = ? AND o.stage = ?
              AND d.delivery_date <= b.as_of AND o.reported_on <= b.as_of
              AND (o.stage = 'funnel' OR o.event = b.success_event)
            ORDER BY o.reported_on DESC, o.report_id
        """, (case_id, stage))
        return [dict(row) for row in rows]


def _apply_signed_counts(packet):
    """Use one latest signed report per delivery. Never sum successive snapshots."""
    signed = {}
    for report in get_reports(packet["request"]["case_id"], "outcome"):
        if (report["measurement_definition"] or "").lower().startswith("signed seven-day reconciliation"):
            signed.setdefault(report["delivery_id"], report)
    for row in packet["deliveries"]:
        if row["eligible"] != 1 or row["ad_source"] != "campaign":
            continue
        report = signed.get(row["delivery_id"], {})
        row.update(outcome_report=report.get("report_id"), outcomes=report.get("count"),
                   result_date=report.get("reported_on"), outcome_due=report.get("settles_on"),
                   measurement_definition=report.get("measurement_definition"))


def get_features(case_id: str, *, signed_only: bool = False) -> dict:
    """Calculate the notebook metrics and basic screening reasons. No money is allocated."""
    result = get_performance(case_id)
    if signed_only:
        _apply_signed_counts(result)
    request = result["request"]
    for row in result["deliveries"]:
        row["ctr_pct"] = _ratio(100 * row["clicks"], row["impressions"])
        row["cpc_usd"] = _ratio(row["spend_usd"], row["clicks"])
        outcomes = row["outcomes"]
        row["conversion_pct"] = _ratio(100 * outcomes, row["clicks"]) if outcomes is not None else None
        row["cpa_usd"] = _ratio(row["spend_usd"], outcomes)
        rate = _ratio(row["numerator"], row["denominator"])
        row["quality_pct"] = 100 * rate if rate is not None else None
        row["quality_ok"] = _quality(request, row)

        limits = [request["budget_usd"], row["scope_cap_usd"], row["ad_cap_usd"]]
        row["ceiling_usd"] = min(x for x in limits if x is not None)
        row["has_capacity"] = row["remaining_capacity"] is None or row["remaining_capacity"] > 0
        row["status"] = _status(row)
        row["basic_pass"] = row["status"] == "Pass"
        row["available_usd"] = row["ceiling_usd"] if row["basic_pass"] else 0
        _project(request, row)
    return result


def _display(rows):
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def _format(value, prefix="", suffix=""):
    return "Unknown" if value is None else f"{prefix}{value:.2f}{suffix}"


def main():
    parser = argparse.ArgumentParser(description="Inspect one MarketMind AI request.")
    parser.add_argument("case_id", nargs="?", default="case_38")
    parser.add_argument("--json", action="store_true", help="Include every feature and source ID.")
    args = parser.parse_args()
    try:
        result = get_features(args.case_id)
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False, ensure_ascii=True))
        return

    r = result["request"]
    print(f"{r['client']} | {r['case_id']} | Budget USD {r['budget_usd']:.2f} | As of {r['as_of']}")
    print(r["question"])
    print(f"\nQuality rule: {r['secondary_metric'].replace('_', ' ')} "
          f"{r['secondary_operator']} {r['secondary_limit_pct']:g}%\n")
    finance = r["objective"] == "net_value"
    rows = [["Ad", "Market", "Cost/result", "Quality", "Status", "Max alone"]]
    if finance:
        rows[0].append("Est. net")
    for d in result["deliveries"]:
        line = [d["ad_id"], d["region"] or d["country"], _format(d["cpa_usd"], "$"),
                _format(d["quality_pct"], suffix="%"), d["status"], _format(d["available_usd"], "$")]
        if finance:
            line.append(_format(d["estimated_net_usd"], "$") if d["basic_pass"] else "-")
        rows.append(line)
    _display(rows)
    print("\nMax alone is the ceiling for one option. Shared budgets still apply.")
    print("Pass means the basic checks passed. Review the client's terms before allocating money.")


if __name__ == "__main__":
    main()
