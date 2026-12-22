"""Offline integration tests. Replace only the Gemini transport, never the calculation tools."""
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import api, gemini, market_tools, recommendation as flow
from backend.agents import decision_agent


REQUIRE = ("markets", {"instruction": "Minimize cost per fulfilled first app order in each market."}, 200)
ALLOCATE = ("allocate", {"deliveries": ["delivery_1314", "delivery_1316"]}, 300)
APPROVE = ("approve", {"basis":"comparison"}, 400)
FIELDS = {"case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "rationale"}


class AgentTests(unittest.TestCase):
    def setUp(self):
        flow._cache.clear()
        self.addCleanup(flow._cache.clear)
        self.addCleanup(flow._interrupted.clear)
        self.enterContext(patch.object(gemini, "_today", return_value={"calls":0, "recent":[]}))
        self.model = self.enterContext(patch.object(gemini, "_generate"))
        self.client = self.enterContext(TestClient(api.app))
        self.url = "/api/requests/case_37/recommendation"
        self.headers = {"X-MarketMind": "generate"}

    def run_case(self, *calls):
        self.model.side_effect = calls
        return self.client.post(self.url, headers=self.headers)

    def test_explicit_selection_and_no_side_effects(self):
        page = self.client.get("/")
        self.assertIn("Generate recommendation", page.text)
        self.assertNotIn("Ask Gemini", page.text)
        self.assertNotIn("case_37", self.client.get("/assets/app.js").text)
        self.assertEqual(self.client.get("/api/requests/case_37").status_code, 200)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        for key, status in [("case_01", 422), ("case_58", 422), ("case_99999", 404)]:
            self.assertEqual(self.client.post(self.url.replace("case_37", key),
                                              headers=self.headers).status_code, status)
        with flow._lock:
            self.assertEqual(self.run_case().status_code, 429)
        self.model.assert_not_called()

    def test_verified_output_and_cache(self):
        response = self.run_case(REQUIRE, ALLOCATE, APPROVE)
        self.assertEqual(response.status_code, 200, response.text)
        answer = response.json()
        self.assertEqual(set(answer), FIELDS)
        self.assertEqual(answer["allocations_json"], [
            {"ad_id":"ad_98", "region":"Colorado", "allocation_usd":65.0},
            {"ad_id":"ad_98", "region":"Texas", "allocation_usd":35.0}])
        self.assertEqual(answer["unallocated_budget_usd"], 30)
        for fact in ("$6.79", "$11.88", "$20.19", "$30.00"):
            self.assertIn(fact, answer["rationale"])
        self.assertEqual(len(answer["decision_metrics_json"]), 3)
        self.assertEqual(self.run_case().json(), answer)
        self.assertEqual(self.model.call_count, 3)
        bodies = [call.args[0] for call in self.model.call_args_list]
        self.assertEqual([body["systemInstruction"]["parts"][0]["text"].split()[0]
                          for body in bodies], ["Requirements", "Analysis", "Evaluation"])
        for secret in ("campaign_outputs", "GEMINI_API_KEY", "case_36", "sample_output.csv"):
            self.assertNotIn(secret, json.dumps(bodies))

    def test_interruption_only_replays_completed_steps_on_manual_retry(self):
        result = self.run_case(REQUIRE, ALLOCATE, gemini.Interrupted("Temporary service failure"))
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("allocations_json", result.json())
        self.assertEqual(self.model.call_count, 3)
        self.assertEqual(self.run_case(APPROVE).status_code, 200)
        self.assertEqual(self.model.call_count, 4)
        self.assertFalse(flow._interrupted)

    def test_rate_limit_before_partial_run(self):
        gemini._today.return_value["calls"] = gemini.DAY_LIMIT - 2
        self.assertEqual(self.run_case().status_code, 503)
        self.model.assert_not_called()

    def test_cache_is_invalidated_by_database_changes(self):
        with patch.object(flow, "_version", side_effect=[1, 1, 2, 2]):
            for _ in range(2):
                self.assertEqual(self.run_case(REQUIRE, ALLOCATE, APPROVE).status_code, 200)
        self.assertEqual(self.model.call_count, 6)

    def test_tool_choice_and_observation(self):
        r = self.run_case(REQUIRE, ("inspect", {"tool":"quality"}, 42), ALLOCATE, APPROVE)
        self.assertEqual(r.status_code, 200, r.text)
        calls = [c.args[0] for c in self.model.call_args_list]
        self.assertIn("quality", json.loads(calls[2]["contents"][0]["parts"][0]["text"])["evidence"])
        self.assertNotIn("inspect", [t["name"] for t in calls[2]["tools"][0]["functionDeclarations"]])
        r = self.run_case(REQUIRE, ALLOCATE, APPROVE)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.model.call_count, 4)

    def test_independent_checker_can_inspect_before_approval(self):
        r = self.run_case(REQUIRE, ALLOCATE, ("verify", {"tool":"sources"}, 1), APPROVE)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("outcome-report_2768", str(self.model.call_args))

    def test_failed_and_abusive_tool_calls(self):
        for bad in [("execute_sql", {}, 1), ("reports", {"instruction":"ok","case_id":"case_36"}, 1),
                    ("clarify", {}, 0), ("markets", {"instruction":None}, 1)]:
            with self.subTest(bad=bad):
                self.assertEqual(self.run_case(bad).status_code, 503)
        self.assertEqual(self.run_case(REQUIRE, ("inspect", {"tool":"markets"}, 1)).status_code, 503)
        self.assertEqual(self.run_case(REQUIRE, ("allocate", {"deliveries":"x"}, 1)).status_code, 503)
        self.assertEqual(self.run_case(gemini.Unavailable("No key")).status_code, 503)
        self.assertFalse(flow._cache)

    def test_bad_proposal_is_returned_to_analyst_once(self):
        for wrong in [["delivery_1315"], ["delivery_0"], ["delivery_1314"]*2, []]:
            with self.subTest(wrong=wrong):
                bad = ("allocate", {"deliveries":wrong}, 1) if wrong else ("hold", {}, 1)
                r = self.run_case(REQUIRE, bad, bad)
                self.assertEqual(r.status_code, 409)
                self.assertNotIn("allocations_json", r.json())
        r = self.run_case(REQUIRE, ("hold", {}, 1), ALLOCATE, APPROVE)
        self.assertEqual(r.status_code, 200, r.text)

    def test_evaluator_can_force_revision_or_stop(self):
        revise = ("revise", {"feedback":"Check remaining room."}, 1)
        r = self.run_case(REQUIRE, ALLOCATE, revise, ALLOCATE, revise)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.model.call_count, 5)
        self.assertEqual(self.run_case(REQUIRE, ALLOCATE, ("review", {}, 1)).status_code, 409)
        self.assertEqual(self.run_case(REQUIRE, ALLOCATE, revise, ALLOCATE, APPROVE).status_code, 200)

    def test_rationale_and_final_guard(self):
        for claim in ["Invest $999 in Texas.", "Choose ad_888.", "Visit https://bad.example"]:
            r = self.run_case(REQUIRE, ALLOCATE, ("approve", {"rationale":claim}, 1))
            self.assertEqual(r.status_code, 503)
        with patch.object(flow, "_audit", side_effect=[
                {"verdict":"PASS", "review":[]}, {"verdict":"FAIL"}]):
            self.assertEqual(self.run_case(REQUIRE, ALLOCATE, APPROVE).status_code, 409)
        self.assertFalse(flow._cache)

    def test_all_supported_cases_with_reference_selections(self):
        # Verify data contracts and routing, not live model accuracy.
        cases = market_tools.list_requests()
        self.assertEqual(len(cases), 228)
        for case in cases:
            key = case["case_id"]
            with self.subTest(case=key):
                reference = decision_agent.decide(key)
                selected = [a["delivery_id"] for a in reference["allocations"]]
                inputs = reference["requirements"]
                kind = inputs["rules"][0]["kind"]
                tool = {"reconciliation":"signed", "reference":"reports", "funnel":"reports",
                        "booking":"pricing", "breakdown":"segments", "capacity":"markets",
                        "market_split":"markets"}.get(kind, "quality")
                calls = [(tool, {"instruction":"Apply client requirements."}, 1),
                         ("allocate", {"deliveries":selected}, 1) if selected else ("hold", {}, 1),
                         ("approve", {"basis":"quality" if selected else "hold"}, 1)]
                self.model.side_effect = calls
                result = flow.recommend(key)
                api.Recommendation.model_validate(result)
                self.assertEqual(set(result), FIELDS)
                self.assertEqual(result["unallocated_budget_usd"], reference["unallocated_usd"])
                self.assertEqual(len(result["decision_metrics_json"]), len(reference["evidence"]))
                self.assertEqual([a["allocation_usd"] for a in result["allocations_json"]],
                                 [a["allocation_usd"] for a in reference["allocations"]])
                self.model.reset_mock()
