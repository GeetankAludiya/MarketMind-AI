"""Check the decision drafts against the SQLite evidence and linked client rules."""
from collections import Counter
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from backend.agents import decision_agent as agent


def amounts(case, budget=None):
    plan = agent.decide(case, budget_usd=budget)
    return [(a["ad_id"], a["allocation_usd"]) for a in plan["allocations"]]


class DecisionTests(unittest.TestCase):
    def test_budget_and_evidence_across_shortlist(self):
        cases = agent.tools.list_requests()
        self.assertEqual(len(cases), 228)
        partial = 0
        for r in cases:
            for budget in (r["budget_usd"], r["budget_usd"] / 2):
                with self.subTest(case=r["case_id"], budget=budget):
                    plan = agent.decide(r["case_id"], budget_usd=budget)
                    json.dumps(plan, allow_nan=False)
                    by_scope = Counter()
                    by_id = {d["delivery_id"]: d for d in plan["evidence"]}
                    self.assertEqual(len(by_id), len(plan["evidence"]))
                    for item in plan["allocations"]:
                        d = by_id[item["delivery_id"]]
                        amount = Decimal(str(item["allocation_usd"]))
                        self.assertGreater(amount, 0)
                        self.assertLessEqual(amount, Decimal(str(d["available_usd"])))
                        self.assertEqual(d["ad_source"], "campaign")
                        self.assertTrue(d["eligible"] and d["basic_pass"] and d["quality_ok"])
                        self.assertTrue(item["outcome_report"] and item["secondary_report"])
                        self.assertGreater(d["outcomes"], 0)
                        for key in ["result_date", "quality_date", "delivery_date", "limit_date", "effective_on"]:
                            if d[key]:
                                self.assertLessEqual(d[key], r["as_of"])
                        by_scope[d["scope_id"]] += amount
                        if d["scope_cap_usd"] is not None:
                            self.assertLessEqual(by_scope[d["scope_id"]], Decimal(str(d["scope_cap_usd"])))
                        if d["required_booking_usd"] is not None:
                            self.assertEqual(len(plan["allocations"]), 1)
                            self.assertEqual(item["allocation_usd"], d["required_booking_usd"])
                        if r["objective"] == "net_value":
                            self.assertGreater(item["projected_net_usd"], 0)
                    total = sum(by_scope.values())
                    self.assertEqual(total, Decimal(str(plan["allocated_usd"])))
                    self.assertGreaterEqual(plan["unallocated_usd"], 0)
                    self.assertEqual(total + Decimal(str(plan["unallocated_usd"])), Decimal(str(budget)))
                    if budget == r["budget_usd"]:
                        partial += plan["unallocated_usd"] > 0
        self.assertEqual(partial, 58)

    def test_shared_caps_and_cents(self):
        self.assertEqual(amounts("case_37"), [("ad_98", 65), ("ad_98", 35)])
        self.assertEqual(amounts("case_37", "90.50"), [("ad_98", 65), ("ad_98", 25.50)])
        self.assertEqual(agent.decide("case_37")["unallocated_usd"], 30)
        for value in [0, -1, 131, "0.001", "NaN", "bad"]:
            with self.assertRaises(ValueError):
                agent.decide("case_37", budget_usd=value)
        for case in ["case_01", "case_58", "missing"]:
            with self.assertRaises(ValueError):
                agent.decide(case)

    def test_evidence_changes_the_decision(self):
        self.assertEqual(amounts("case_38"), [("ad_67", 145)])
        self.assertEqual(amounts("case_360"), [("ad_68", 145)])
        self.assertEqual(amounts("case_139"), [("ad_42", 80)])
        self.assertEqual(amounts("case_189"), [("ad_139", 130)])
        self.assertEqual(amounts("case_148"), [("ad_47", 60)])
        self.assertEqual(amounts("case_115"), [("ad_09", 125)])

    def test_signed_only_before_cutoff(self):
        for case, count, report, winner in [
                ("case_164", 23, "outcome-report_1879", "ad_01"),
                ("case_323", 13, "outcome-report_2200", "ad_05")]:
            result = agent.decide(case)
            row = next(d for d in result["evidence"] if d["ad_id"] == "ad_01" and d["eligible"])
            self.assertEqual((row["outcomes"], row["outcome_report"]), (count, report))
            self.assertEqual(result["allocations"][0]["ad_id"], winner)
            self.assertEqual(result["review"], [])
        with patch.object(agent.tools, "get_reports", return_value=[]):
            draft = agent.decide("case_323")
            self.assertEqual(draft["status"], "Review")
            self.assertEqual(draft["unallocated_usd"], 120)

    def test_finance(self):
        self.assertEqual(amounts("case_36"), [("ad_09", 125)])
        self.assertEqual(amounts("case_532"), [("ad_11", 125)])
        draft = agent.decide("case_59")
        offer, = draft["allocations"]
        self.assertEqual((offer["ad_id"], offer["projected_results"], offer["projected_net_usd"]),
                         ("ad_101", 21, 46.65))
        reduced = agent.decide("case_59", budget_usd=134.99)
        self.assertEqual(reduced["allocations"], [])
        self.assertEqual(reduced["unallocated_usd"], 134.99)
        offer, = agent.decide("case_150", budget_usd=31)["allocations"]
        # Use the historical counts directly. Halving the rounded $62 result loses precision.
        expected = Decimal(31) * 184 * 26 / Decimal("589.20") - 31
        self.assertEqual(Decimal(str(offer["projected_net_usd"])), round(expected, 2))

    def test_benchmarks_and_earlier_steps(self):
        self.assertIn("5.00%", " ".join(agent.decide("case_46")["notes"]))
        self.assertIn("partial export", " ".join(agent.decide("case_99")["notes"]))
        notes = " ".join(agent.decide("case_65")["notes"])
        self.assertIn("288", notes)
        self.assertIn("69 confirmed", notes)
        self.assertNotIn("outcome-report_1689", notes)

    def test_hold_on_unresolved_model_disagreement(self):
        wrong = {"focus": "minimum_results", "quote": "Unverified", "sentence": 1}
        with patch.object(agent.requirement_agent.qwen_reader, "select_focus", return_value=wrong):
            plan = agent.decide("case_59", use_qwen=True)
        self.assertEqual(plan["status"], "Review")
        self.assertEqual(plan["allocated_usd"], 0)
        self.assertEqual(plan["unallocated_usd"], 135)


if __name__ == "__main__":
    unittest.main()
