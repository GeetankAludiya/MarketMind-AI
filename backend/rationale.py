"""Build explanations from verified facts. Never print model-authored figures."""
import re


def _ad(row):
    return row["ad_id"].replace("ad_", "Ad ")


def _detail(draft):
    """Include evidence explicitly requested by the client, even for a short rationale."""
    rules = {r["kind"] for r in draft["requirements"]["rules"]}
    notes = draft["notes"]
    if "reference" in rules:
        return re.sub(r" \(outcome-report_[\d, _a-z-]+\)", "", notes[0])
    if "reconciliation" in rules:
        return " ".join(n for n in notes if "signed seven-day" in n)
    if "funnel" in rules:
        rows = {d["delivery_id"]: _ad(d) for d in draft["evidence"]}
        parts = []
        for note in notes:
            if " | " in note:
                key, text = note.split(" | ", 1)
                parts.append(rows[key] + " recorded " + re.sub(r" \(outcome-report_\d+\)", "", text))
        return " ".join(parts)
    if "breakdown" in rules:
        return " ".join("The funded segment covers " + n.split(" covers ", 1)[1].split(". Compare")[0].replace("_", " ") + "."
                        for n in notes if " covers " in n)
    if "minimum_results" in rules:
        return next(n for n in notes if n.startswith("Unproven"))
    return ""


def facts(draft):
    """Each fact key is an available emphasis the evaluation agent can select."""
    request = draft["requirements"]["request"]
    rows = draft["evidence"]
    wins = [r for r in rows if r["allocation_usd"]]
    if not wins:
        return {"hold": draft["notes"][-1]}
    net = request["objective"] == "net_value"
    reasons = []
    for row in wins:
        label = f"{_ad(row)} in {row['region']}"
        if net:
            reasons.append(f"{label} has a projected net contribution of ${row['projected_net_usd']:,.2f}.")
        else:
            reasons.append(f"{label} cost ${row['cpa_usd']:,.2f} per confirmed result.")
    supporting = {}
    for row in wins:
        alternatives = [d for d in rows if not d["allocation_usd"] and d["basic_pass"]
                        and d["scope_id"] == row["scope_id"]]
        if alternatives and not net:
            alt = min(alternatives, key=lambda r: r["cpa_usd"])
            supporting["comparison"] = (
                f"In {row['region']}, {_ad(alt)} cost ${alt['cpa_usd']:,.2f} per result.")
            break
    limit = request["secondary_limit_pct"]
    quality = request["secondary_metric"].replace("_", " ")
    rule = "maximum" if request["secondary_operator"] == "<=" else "minimum"
    rates = " and ".join(f"{r['quality_pct']:.2f}% in {r['region']}" for r in wins)
    supporting["quality"] = f"The {quality} was {rates}, meeting the {limit:g}% {rule}."
    supporting["history"] = " ".join(
        f"{_ad(r)} recorded {r['outcomes']} confirmed results on ${r['spend_usd']:,.2f} in {r['region']}."
        for r in wins)
    return {"decision": " ".join(reasons), **supporting}


def explain(draft, basis):
    options = facts(draft)
    if "hold" in options:
        return options["hold"]
    parts = [options["decision"], options[basis], _detail(draft)]
    if draft["unallocated_usd"]:
        parts.append(f"The eligible placements reached their spending limits, leaving "
                     f"${draft['unallocated_usd']:,.2f} unspent.")
    return " ".join(part for part in parts if part)
