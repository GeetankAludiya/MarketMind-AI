"""Read-only data dictionary and supported dimensions for the planner."""
from contextlib import closing

from . import market_tools

TABLES = {
    "campaigns": "The client's goal, qualifying result and campaign-wide budget.",
    "marketing_requests": "One decision. Its remaining budget and reporting cutoff govern that case.",
    "ads": "A creative. Peer ads can be comparison records only.",
    "case_scopes": "An audience and market. Ads with the same scope share one spending limit.",
    "delivery_report": "One historical ad run, linked to an ad and an audience.",
    "outcome_reports": "Snapshots of an intermediate event or confirmed result for a delivery.",
    "secondary_reports": "The quality check for one delivery and measurement window.",
    "ad_limits": "Extra spending or capacity restrictions for an ad in a scope.",
    "campaign_outputs": "Worked examples only. Excluded from planning.",
    "budget_requests": "View of supported requests and their campaign names.",
    "request_performance": "View of deliveries with the latest applicable reports at the cutoff.",
}
FIELDS = {
    "case_id": "Unique client request. Always constrain analysis to this ID.",
    "campaign_id": "Campaign associated with the client.",
    "budget_usd": "Maximum remaining spend in US dollars.",
    "as_of": "Use only evidence reported by this date.",
    "decision_deadline": "When the client needs a decision. It does not extend the evidence cutoff.",
    "success_event": "Count only outcomes for this event.",
    "secondary_metric": "Quality metric that decides eligibility.",
    "secondary_operator": "Direction of the quality threshold.",
    "secondary_limit_pct": "Required percentage, on a 0 to 100 scale.",
    "reported_on": "Date the report became available.",
    "settles_on": "Expected finalization date for a pending result.",
    "remaining_capacity": "Units still available, not dollars.",
    "eligible": "1 allows consideration. 0 excludes the placement.",
    "ad_source": "Only campaign ads can receive funds.",
    "max_spend_usd": "Upper bound in dollars at this table's level.",
    "measurement_definition": "Interpretation of the count or signed correction.",
    "numerator": "Number meeting the quality metric.",
    "denominator": "Population used to calculate the quality percentage.",
    "request_set": "Original request or example.",
    "review_reason": "Why a request falls outside the supported shortlist.",
}
DIMENSIONS = ("region", "ad_id", "platform", "device", "channel", "country", "os")
METRICS = {
    "cpa_usd": "Historical spend divided by confirmed results.",
    "quality_pct": "100 times numerator divided by denominator. Missing is unknown.",
    "ctr_pct": "100 times clicks divided by impressions.",
    "cpc_usd": "Historical spend divided by clicks.",
    "conversion_pct": "100 times confirmed results divided by clicks.",
}


def dictionary():
    """Expose metadata, never sample answers or arbitrary SQL."""
    entries = {}
    with closing(market_tools._connect()) as db:
        for table, description in TABLES.items():
            entries[table] = {
                "description": description,
                "columns": {r["name"]: {"type": r["type"] or "derived",
                                        "meaning": FIELDS.get(r["name"], r["name"].replace("_", " "))}
                            for r in db.execute(f"PRAGMA table_info({table})")},
                "relationships": {r["from"]: f"{r['table']}.{r['to']}"
                                  for r in db.execute(f"PRAGMA foreign_key_list({table})")},
            }
    return {"tables": entries, "calculations": METRICS, "filters": DIMENSIONS}


def available(rows):
    return {k: sorted({row[k] for row in rows if row[k] is not None}) for k in DIMENSIONS}


def matching_ids(case_id, filters):
    """Only allow known column names. Bind every supplied value separately."""
    if not filters.keys() <= set(DIMENSIONS):
        raise ValueError("Unsupported filter.")
    predicates = ["p.case_id = ?"]
    for name in filters:
        prefix = "p" if name in ("region", "ad_id") else "s"
        predicates.append(f"{prefix}.{name} = ?")
    query = """SELECT p.delivery_id FROM request_performance p
               JOIN case_scopes s ON s.scope_id=p.scope_id WHERE """
    with closing(market_tools._connect()) as db:
        return {r[0] for r in db.execute(query + " AND ".join(predicates),
                                         [case_id, *filters.values()])}
