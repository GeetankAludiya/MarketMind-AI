"""Regression checks for the current simplified MarketMind snapshot."""
from collections import Counter
import json
import unittest

from backend import market_tools as tools


class MarketToolsTests(unittest.TestCase):
    def test_all_shortlisted_requests(self):
        cases = tools.list_requests()
        self.assertEqual(len(cases), 228)
        self.assertEqual(len({r["case_id"] for r in cases}), len(cases))
        self.assertEqual(len({r["client"] for r in cases}), 26)
        counts = Counter()
        seen = set()
        estimated = set()
        for case in cases:
            case_id = case["case_id"]
            result = tools.get_features(case_id)
            json.dumps(result, allow_nan=False)
            self.assertEqual(case_id, result["request"]["case_id"])
            self.assertTrue(any(d["basic_pass"] for d in result["deliveries"]), case_id)
            for d in result["deliveries"]:
                self.assertNotIn(d["delivery_id"], seen)
                seen.add(d["delivery_id"])
                for field in ("delivery_date", "result_date", "quality_date", "limit_date", "effective_on"):
                    if d[field]:
                        self.assertLessEqual(d[field], case["as_of"], d["delivery_id"])
                counts[d["status"]] += 1
                self.assertLessEqual(d["available_usd"], case["budget_usd"])
                if not d["basic_pass"]:
                    self.assertEqual(d["available_usd"], 0)
                    self.assertIsNone(d["estimated_net_usd"])
                if d["estimated_net_usd"] is not None:
                    self.assertEqual(case["objective"], "net_value")
                    estimated.add(case_id)
        self.assertEqual(len(seen), 758)
        self.assertEqual(len(estimated), 38)
        self.assertEqual(dict(counts), {
            "Pass": 427, "Outside the request": 242, "No spending room": 47,
            "Quality rule failed": 22, "Pending results": 19, "Quality unknown": 1
        })

    def test_scope_and_unknown_cases(self):
        self.assertTrue(any(x["case_id"] == "case_38" for x in tools.list_requests("red bull")))
        self.assertEqual(tools.list_requests("unlisted client"), [])
        for case_id, message in [("case_01", "worked example"), ("case_58", "needs review"),
                                 ("case_38' OR 1=1 --", "Unknown request")]:
            for tool in (tools.get_request, tools.get_performance, tools.get_features):
                with self.assertRaisesRegex(ValueError, message):
                    tool(case_id)

    def test_same_question_different_results(self):
        first = tools.get_request("case_38")
        self.assertEqual(first["question"], tools.get_request("case_360")["question"])
        self.assertEqual(first["budget_usd"], 145)
        raw = tools.get_performance("case_38")["deliveries"]
        self.assertNotIn("basic_pass", raw[0])
        for case, passes in [("case_38", True), ("case_360", False)]:
            rows = tools.get_features(case)["deliveries"]
            ad = next(d for d in rows if d["eligible"] and d["ad_id"] == "ad_67")
            self.assertEqual(ad["quality_ok"], passes)
            self.assertEqual(ad["basic_pass"], passes)

    def test_pending_and_zero(self):
        self.assertIsNone(tools._ratio(20, 0))
        self.assertIsNone(tools._ratio(None, 5))
        self.assertEqual(tools._ratio(0, 20), 0)
        for case, status, fields in [
                ("case_87", "Pending results", ["conversion_pct", "cpa_usd"]),
                ("case_189", "Quality unknown", ["quality_ok", "quality_pct"])]:
            row = next(d for d in tools.get_features(case)["deliveries"] if d["status"] == status)
            for field in fields:
                self.assertIsNone(row[field])

    def test_unrounded_quality_and_shared_market(self):
        request = {"secondary_operator": "<=", "secondary_limit_pct": 8}
        row = {"numerator": 8001, "denominator": 100000}
        self.assertFalse(tools._quality(request, row))
        request["secondary_operator"] = ">="
        self.assertTrue(tools._quality(request, row))
        group = [d for d in tools.get_features("case_37")["deliveries"] if d["scope_id"] == "scope_655"]
        self.assertEqual(len(group), 2)
        self.assertEqual([d["available_usd"] for d in group], [65, 65])
        self.assertTrue(all(d["scope_cap_usd"] == 65 for d in group))

    def test_net_contribution_and_future_terms(self):
        result = tools.get_features("case_59")
        net = {d["ad_id"]: d["estimated_net_usd"] for d in result["deliveries"] if d["basic_pass"]}
        self.assertEqual(net, {"ad_101": 46.65, "ad_102": 26.0})
        result = tools.get_features("case_36")
        ad = next(d for d in result["deliveries"] if d["ad_id"] == "ad_09" and d["eligible"])
        self.assertEqual(ad["unit_net_usd"], 22)
        request = dict(result["request"], as_of="2026-12-14")
        self.assertEqual(tools._price_terms(request, ad), (None, "Review", None))


if __name__ == "__main__":
    unittest.main()
