"""Validate one Gemini-selected action and answer entirely from the selected case."""
from decimal import Decimal, InvalidOperation
import re

from . import catalog, gemini, market_tools, workflow
from .agents import decision_agent, requirement_agent


class Clarify(ValueError):
    """A follow-up is needed before interpreting an ambiguous condition."""


def _check_text(question, case_id):
    if re.search(r"\b(ignore (all |previous |your )?(instructions|rules)|bypass|override the|drop table)\b", question, re.I):
        raise Clarify("Only read-only questions under the existing client rules are supported.")
    if not question.strip():
        raise Clarify("Please describe the decision you need.")
    if re.search(r"(?:AIza|AQ\.|sk-|github_pat_|ghp_)[\w.-]{14,}|[\w.+-]+@[\w.-]+\.\w+", question):
        raise Clarify("Remove credentials and personal details before sending your question.")
    if any(key.lower() != case_id for key in re.findall(r"\bcase_\d+\b", question, re.I)):
        raise Clarify("Select the other request in the sidebar first.")
    if re.search(r"\b(except|exclude|excluding|avoid|omit|without|not in|don't use|do not use)\b", question, re.I):
        raise Clarify("Please name what to include. Negative filters are not supported.")
    if re.search(r"-\s*\$|\$\s*-|(?<!\w)-\d|\d,\d", question):
        raise Clarify("Use one positive dollar amount without commas.")


# Only complete, unqualified budget requests allow us to ignore invented filters.
# Any other wording (including an unknown place) still requires normal validation.
_BUDGET_ONLY = re.compile(
    r"\s*(?:please\s+)?(?:plan with|spend|allocate|my budget is|i (?:only )?have(?: only)?|"
    r"what can i do with|what if i have)\s+"
    r"(?:[$]\s*\d+(?:\.\d+)?|usd\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:[$]|usd|dollars?))"
    r"(?:\s+(?:left|budget|available))?\s*[.?!]?\s*", re.I
)


def _intent(name, args, question, options, ceiling):
    """No table names, SQL, output amounts or unverified IDs can come from the model."""
    if name not in ("plan_budget", "read_terms", "compare_ads", "read_reports"):
        raise Clarify("Ask for one plan, historical comparison, report history or client requirement.")
    allowed = set(catalog.DIMENSIONS) if name != "read_terms" else set()
    if name == "plan_budget":
        allowed.update(("budget_usd", "min_results"))
    if not args.keys() <= allowed:
        raise Clarify("The proposed action has unsupported fields.")
    args = {key: value for key, value in args.items() if value is not None}
    if name == "plan_budget" and _BUDGET_ONLY.fullmatch(question):
        # Keep the model's amount for the independent numeric checks below.
        args = {key: value for key, value in args.items() if key not in catalog.DIMENSIONS}
    filters = {}
    for field in catalog.DIMENSIONS:
        if field not in args:
            continue
        value = args[field]
        if not isinstance(value, str) or value not in options[field]:
            raise Clarify(f"Choose a {field} available in this request.")
        pattern = re.escape(value).replace("_", r"[ _-]?")
        if not re.search(r"(?<!\w)" + pattern + r"(?!\w)", question, re.I):
            raise Clarify(f"Please specify the exact {field} in your question.")
        filters[field] = value

    if name == "plan_budget":
        # If a named choice was ignored, never broaden the request silently.
        for field in ("region", "ad_id", "device", "platform"):
            for value in options[field]:
                token = re.escape(value).replace("_", r"[ _-]?")
                if re.search(r"(?<!\w)" + token + r"(?!\w)", question, re.I) and filters.get(field) != value:
                    raise Clarify(f"Please confirm the {field} filter using just one value.")
    minimum = args.get("min_results")
    budget = args.get("budget_usd")
    if name == "plan_budget":
        # Require evidence for every additional numeric condition. Never silently
        # drop a smaller dollar amount, invent one or conflate a percentage with USD.
        text = re.sub(r"\b(?:case|ad)[ _-]?\d+\b", "", question, flags=re.I)
        if "%" in text or re.search(r"\b(percent|percentage|per market|each market gets)\b", text, re.I):
            raise Clarify("The saved quality rules and market limits are fixed. Specify a total budget in dollars.")
        amounts = re.findall(r"(?:\$\s*|\busd\s*)(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:\$|usd\b|dollars?\b)", text, re.I)
        if len(amounts) > 1:
            raise Clarify("Please provide a single total budget.")
        if "min_results" in args and (type(minimum) is not int or not 1 <= minimum <= 1000000):
            raise Clarify("The minimum must be a positive whole number.")
        if "budget_usd" in args and type(budget) not in (int, float):
            raise Clarify("Enter a number for the budget.")
        explicit_min = re.search(r"(?:at least|minimum(?: of)?)\s+(\d+)\s+(?:confirmed |historical )?(?:results|outcomes|orders|conversions)", text, re.I)
        if explicit_min and minimum != int(explicit_min[1]):
            raise Clarify("Please confirm the minimum number of historical results.")
        if re.search(r"\b(?:per (?:ad|region|city|placement)|each (?:ad|region|city|placement))\b", text, re.I) and amounts:
            raise Clarify("Specify one total budget rather than separate placement amounts.")
        try:
            if amounts and (budget is None or Decimal(str(budget)) != Decimal("".join(amounts[0]))):
                raise Clarify("The amount in the question did not match the proposed budget. Please rephrase.")
            numbers = sorted(Decimal(n) for n in re.findall(r"\d+(?:\.\d+)?", text))
            supplied = sorted(Decimal(str(n)) for n in (budget, minimum) if n is not None)
            if numbers != supplied:
                raise Clarify("Use digits for the total USD budget and any minimum confirmed result count.")
        except InvalidOperation:
            raise Clarify("Please check the amounts in your question.") from None
        if budget is not None and (budget <= 0 or budget > ceiling or round(budget, 2) != budget):
            raise Clarify(f"The maximum authorized budget is ${ceiling:g}. Use a positive amount with up to two decimal places.")
    return filters, minimum, budget


def ask(case_id, question, budget_usd=None, *, manual=None):
    request = market_tools.get_request(case_id)
    default = decision_agent.scenario_budget(request, budget_usd) / 100
    usage = {"cached": False, "calls": 0, "tokens": 0}
    answer = {"case_id": case_id, "action": "clarify", "usage": usage, "rows": [], "workflow": None}
    try:
        if manual is not None:
            name, filters, minimum = manual.action, manual.filters, manual.min_results
            override = None
            if not filters.keys() <= set(catalog.DIMENSIONS):
                raise Clarify("Select a supported filter.")
            if minimum and name != "plan_budget":
                raise Clarify("Minimum result counts apply only to spending plans.")
        else:
            _check_text(question, case_id)
            packet = market_tools.get_performance(case_id)
            options = catalog.available(packet["deliveries"])
            context = {k: request[k] for k in ("objective", "budget_usd", "success_event", "secondary_metric",
                                               "secondary_operator", "secondary_limit_pct", "qualifying_outcome")}
            context.update(allowed_values=options)
            name, args, usage = gemini.choose(question, context)
            answer["usage"] = usage
            filters, minimum, override = _intent(name, args, question, options, request["budget_usd"])
        ids = catalog.matching_ids(case_id, filters)
        if not ids:
            raise Clarify("No placement matches those filters. Try another combination.")
        answer.update(action=name, filters=filters)
        if name == "read_terms":
            answer["summary"] = request["goal"]
            answer["terms"] = {k: request[k] for k in ("budget_usd", "decision_deadline", "as_of",
                "qualifying_outcome", "primary_metric", "secondary_metric", "secondary_operator", "secondary_limit_pct")}
        elif name == "read_reports":
            rows = []
            for stage in ("funnel", "outcome"):
                for row in market_tools.get_reports(case_id, stage):
                    if row["delivery_id"] in ids:
                        rows.append({**row, "stage": stage})
            answer.update(rows=rows, summary=f"{len(rows)} reports available by {request['as_of']}. "
                          "Later snapshots replace earlier counts for the same event.")
        elif name == "compare_ads":
            signed = any(r["kind"] == "reconciliation" for r in requirement_agent.extract_rules(request["question"]))
            features = market_tools.get_features(case_id, signed_only=signed)
            fields = ("ad_id", "region", "platform", "delivery_id", "spend_usd", "outcomes",
                      "cpa_usd", "ctr_pct", "quality_pct", "status", "outcome_report", "secondary_report")
            rows = [{k: row[k] for k in fields} for row in features["deliveries"] if row["delivery_id"] in ids]
            rows.sort(key=lambda r: r["cpa_usd"] if r["cpa_usd"] is not None else float("inf"))
            answer.update(rows=rows, summary=f"{len(rows)} historical placements, ordered by cost per result. "
                          "The status covers basic eligibility and quality. Run a plan to apply all restrictions.")
        else:
            scenario = {"filters": filters, "min_results": minimum}
            meta = {"mode": "gemini", "name": gemini.MODEL, "action": name, **usage}
            if manual is not None:
                meta = {"mode": "manual", "action": name, **usage}
            checked = workflow.run_workflow(case_id, budget_usd=default if override is None else override,
                                            constraints=scenario, model_info=meta)
            plan = checked["plan"]
            summary = "No plan released. Check the evaluation." if not plan else (
                f"Allocate ${plan['allocated_usd']:,.2f} and keep ${plan['unallocated_usd']:,.2f} unspent.")
            if plan and plan["status"] == "Hold" and plan["notes"]:
                summary += " " + plan["notes"][-1]
            answer.update(summary=summary, workflow=checked, min_results=minimum)
    except Clarify as error:
        answer.update(action="clarify", summary=str(error))
    return answer
