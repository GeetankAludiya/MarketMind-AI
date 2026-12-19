"""Positive and negative controls for the independent evaluator. All mutations stay in memory."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from backend.agents import decision_agent
from backend.agents import evaluator_agent as evaluator


def change_spend(plan, amounts):
    """Make a different draft with balanced totals and consistent evidence amounts."""
    plan["allocations"] = []
    for row in plan["evidence"]:
        amount = amounts.get(row["delivery_id"], 0)
        row.update(allocation_usd=amount, projected_results=None, projected_net_usd=None)
        if not amount:
            row["decision_reason"] = "Request budget used"
            continue
        row["decision_reason"] = "Selected"
        if row["outcomes"] is not None:
            results = row["outcomes"] * amount / row["spend_usd"]
            if row["price_source"] == "Reservation":
                results = int(results)
            row["projected_results"] = round(results, 2)
            if row["unit_net_usd"] is not None:
                row["projected_net_usd"] = round(results * row["unit_net_usd"] - amount, 2)
        keys = ("delivery_id", "ad_id", "region", "scope_id", "outcome_report",
                "secondary_report", "limit_id", "allocation_usd", "projected_results", "projected_net_usd")
        plan["allocations"].append({k: row[k] for k in keys})
    plan["allocated_usd"] = sum(amounts.values())
    plan["unallocated_usd"] = plan["budget_usd"] - plan["allocated_usd"]


class EvaluatorTests(unittest.TestCase):
    def rejected(self, plan, reason, **kwargs):
        result = evaluator.evaluate(plan, **kwargs)
        self.assertEqual(result["verdict"], "FAIL", result)
        self.assertIn(reason, " ".join(result["errors"]))

    def test_original_and_half_budgets(self):
        cases = evaluator.tools.list_requests()
        self.assertEqual(len(cases), 228)
        for case in cases:
            for budget in (case["budget_usd"], case["budget_usd"] / 2):
                with self.subTest(case=case["case_id"], budget=budget):
                    result = evaluator.run(case["case_id"], budget_usd=budget)
                    self.assertEqual(result["verdict"], "PASS", result)
                    json.dumps(result, allow_nan=False)

    def test_grades_without_planner_or_feature_flags(self):
        draft = decision_agent.decide("case_37", budget_usd=90)
        before = deepcopy(draft)
        with patch.object(decision_agent, "decide", side_effect=AssertionError), \
             patch.object(evaluator.tools, "get_features", side_effect=AssertionError):
            self.assertEqual(evaluator.evaluate(draft)["verdict"], "PASS")
        self.assertEqual(draft, before)
        self.rejected(draft, "different budget", budget_usd=80)
        self.rejected(draft, "requirements", case_id="case_38")

    def test_bad_totals_and_duplicate_entries(self):
        draft = decision_agent.decide("case_37")
        draft["unallocated_usd"] = 0
        self.rejected(draft, "reconcile")
        draft["allocations"].append(draft["allocations"][0])
        self.rejected(draft, "repeated delivery")
        draft = decision_agent.decide("case_38")
        draft["budget_usd"] = 500
        draft["unallocated_usd"] = 355
        self.rejected(draft, "client limit")

    def test_balanced_but_shared_limit_exceeded(self):
        draft = decision_agent.decide("case_37")
        change_spend(draft, {"delivery_1314": 65, "delivery_1315": 65})
        self.rejected(draft, "shared market limit")

    def test_more_expensive_ad_and_unused_budget(self):
        draft = decision_agent.decide("case_38")
        change_spend(draft, {"delivery_815": 145})
        self.rejected(draft, "improves the objective")
        change_spend(draft, {"delivery_814": 125})
        self.rejected(draft, "Unused budget")

    def test_unavailable_or_ineligible(self):
        for case, key, reason in [
            ("case_38", "delivery_816", "outside the allowed"),
            ("case_139", "delivery_901", "no confirmed"),
            ("case_189", "delivery_947", "quality evidence is missing"),
            ("case_148", "delivery_1412", "no remaining capacity"),
        ]:
            with self.subTest(case=case):
                draft = decision_agent.decide(case)
                change_spend(draft, {key: draft["budget_usd"]})
                self.rejected(draft, reason)
        draft = decision_agent.decide("case_360")
        failed = next(d for d in draft["evidence"] if d["eligible"] and d["ad_id"] == "ad_67")
        change_spend(draft, {failed["delivery_id"]: 145})
        self.rejected(draft, "quality rule failed")

    def test_signed_reports_and_future_evidence(self):
        draft = decision_agent.decide("case_323")
        draft["evidence"][0]["outcomes"] = 27
        self.rejected(draft, "differs from the source")
        draft = decision_agent.decide("case_164")
        draft["allocations"][0]["outcome_report"] = "outcome-report_1882"
        self.rejected(draft, "source report ID")
        draft = decision_agent.decide("case_65")
        draft["notes"].append("Use outcome-report_1689")
        self.rejected(draft, "unavailable outcome report")
        draft = decision_agent.decide("case_46")
        draft["notes"] = []
        self.rejected(draft, "Missing reference")

    def test_booking_and_contribution(self):
        draft = decision_agent.decide("case_59")
        change_spend(draft, {"delivery_831": 135})
        self.rejected(draft, "better complete booking")
        change_spend(draft, {"delivery_832": 100})
        self.rejected(draft, "full-price booking")
        change_spend(draft, {"delivery_832": 67, "delivery_831": 68})
        self.rejected(draft, "Only one full booking")
        draft = decision_agent.decide("case_59")
        draft["allocations"][0]["projected_net_usd"] = 999
        self.rejected(draft, "incorrect projected_net_usd")

    def test_legitimate_hold_and_review_are_different(self):
        hold = decision_agent.decide("case_59", budget_usd=100)
        self.assertEqual(evaluator.evaluate(hold)["verdict"], "PASS")
        focus = {"focus": "booking", "quote": "Wrong quotation", "sentence": 1}
        with patch.object(decision_agent.requirement_agent.qwen_reader, "select_focus", return_value=focus):
            draft = decision_agent.decide("case_43", use_qwen=True)
        self.assertEqual(evaluator.evaluate(draft)["verdict"], "REVIEW")
        draft["status"] = "Draft"
        change_spend(draft, {"delivery_820": 160})
        self.rejected(draft, "outstanding review")

    def test_altered_extraction_and_metrics(self):
        draft = decision_agent.decide("case_43")
        draft["requirements"]["rules"][0]["minimum"] = 2
        self.rejected(draft, "Incorrect minimum")
        draft = decision_agent.decide("case_38")
        draft["evidence"][0]["cpa_usd"] = 0.01
        self.rejected(draft, "incorrect cpa_usd")
        draft["requirements"]["rules"][0]["percent"] = 20
        self.rejected(draft, "extracted quality target")

    def test_malformed_drafts_are_rejected(self):
        for value in (None, -0.01, True, "15", 1.123, float("nan"), float("inf")):
            draft = decision_agent.decide("case_38")
            draft["allocations"][0]["allocation_usd"] = value
            self.assertEqual(evaluator.evaluate(draft)["verdict"], "FAIL")
        for bad in (None, [], {}, {"case_id": "case_01"}, {"case_id": "case_58"}):
            self.assertEqual(evaluator.evaluate(bad)["verdict"], "FAIL")


if __name__ == "__main__":
    unittest.main()
