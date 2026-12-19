"""Run with python -m unittest discover -s tests from the project root."""
from collections import Counter
import json
import unittest
from unittest.mock import patch

from backend.agents import requirement_agent as agent
from backend import qwen_reader


class RequirementsTests(unittest.TestCase):
    def test_shortlist_and_citations(self):
        kinds, reviews = Counter(), []
        for case in agent.tools.list_requests():
            result = agent.understand(case["case_id"])
            json.dumps(result, allow_nan=False)
            self.assertEqual(result["request"]["budget_usd"], case["budget_usd"])
            self.assertEqual(result["request"]["objective"], case["objective"])
            self.assertTrue(result["rules"], case["case_id"])
            for rule in result["rules"]:
                self.assertIn(rule["quote"], case["question"])
                kinds[rule["kind"]] += 1
            if result["review"]:
                reviews.append(case["case_id"])
        self.assertEqual(kinds, {"minimum_results": 38, "reference": 36, "booking": 10,
                                "audit": 8, "quality": 30, "funnel": 12, "breakdown": 40,
                                "capacity": 26, "market_split": 26, "reconciliation": 2})
        self.assertEqual(reviews, ["case_164", "case_323"])

    def test_minimum_is_conditional(self):
        rule = agent.understand("case_43")["rules"][0]
        self.assertEqual(rule["minimum"], 9)
        self.assertEqual(rule["applies_to"], "unproven options only")
        self.assertEqual({d["confirmed"] for d in rule["evidence"]}, {11, 20})

    def test_price_is_scoped_to_the_request(self):
        for case, value in [("case_36", 22), ("case_532", 18)]:
            rule = agent.understand(case)["rules"][0]
            self.assertEqual(rule["block_usd"], 125)
            prices = {p["ad_id"]: p["unit_net_usd"] for p in rule["pricing"]}
            self.assertEqual(prices["ad_09"], value)
        offer = agent.understand("case_59")["rules"][0]
        self.assertTrue(offer["round_down"] and offer["positive_net_only"])
        self.assertEqual(offer["max_bookings"], 1)
        self.assertEqual({p["unit_net_usd"] for p in offer["pricing"]}, {8.65, 5.75})

    def test_reference_and_audit(self):
        ref = agent.understand("case_46")["rules"][0]
        self.assertEqual(ref["delivery_id"], "delivery_1963")
        self.assertIn("reference_scope", ref)
        audit = agent.understand("case_189")["rules"][0]
        self.assertEqual((audit["operator"], audit["percent"]), (">=", 82))
        self.assertEqual(audit["missing_quality"], ["delivery_947"])

    def test_conflict_preserves_sqlite_values(self):
        packet = agent.tools.get_performance("case_38")
        request = packet["request"]
        request["question"] = request["question"].replace("$145", "$900").replace("8%", "25%")
        with patch.object(agent.tools, "get_request", return_value=request), \
             patch.object(agent.tools, "get_performance", return_value=packet):
            result = agent.understand("case_38")
        self.assertEqual(len(result["review"]), 2)
        self.assertEqual(result["request"]["budget_usd"], 145)
        self.assertEqual(result["request"]["secondary_limit_pct"], 8)

    def test_model_cannot_invent_a_quote_or_change_budget(self):
        text = agent.tools.get_request("case_43")["question"]
        for reply in [{"focus": "none", "sentence": 2}, {"focus": "minimum_results", "sentence": 99},
                      {"focus": "booking", "sentence": 1, "budget": 99},
                      {"focus": "quality", "sentence": True}]:
            with self.assertRaises(ValueError):
                qwen_reader.validate(text, reply)
        for number, matches in [(3, True), (1, False)]:
            focus = qwen_reader.validate(text, {"focus": "minimum_results", "sentence": number})
            with patch.object(qwen_reader, "select_focus", return_value=focus):
                result = agent.understand("case_43", use_qwen=True)
            self.assertEqual(result["model"]["matched"], matches)
            self.assertEqual(bool(result["review"]), not matches)
            self.assertEqual(result["rules"][0]["minimum"], 9)

    def test_booking_cannot_become_minimum_results(self):
        question = agent.tools.get_request("case_59")["question"]
        wrong = qwen_reader.validate(question, {"focus": "minimum_results", "sentence": 5})
        with patch.object(qwen_reader, "select_focus", return_value=wrong):
            result = agent.understand("case_59", use_qwen=True)
        self.assertTrue(result["review"])
        self.assertFalse(result["model"]["matched"])
        self.assertEqual(result["rules"][0]["kind"], "booking")
        self.assertEqual(result["rules"][0]["max_bookings"], 1)

    def test_offline_and_out_of_scope(self):
        with patch.object(qwen_reader, "select_focus", side_effect=TimeoutError) as model:
            for case in ["case_01", "case_58", "case_99999"]:
                with self.assertRaises(ValueError):
                    agent.understand(case, use_qwen=True)
            model.assert_not_called()
            result = agent.understand("case_43", use_qwen=True)
            self.assertEqual(result["model"]["mode"], "fallback")
            self.assertEqual(result["rules"][0]["minimum"], 9)


if __name__ == "__main__":
    unittest.main()
