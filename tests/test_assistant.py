"""Offline integration checks. These tests never contact Google."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import api, gemini, workflow
from backend.agents import evaluator_agent


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)
        gemini._cache.clear()
        self.addCleanup(gemini._cache.clear)
        self.generate = self.enterContext(patch.object(gemini, "_generate", side_effect=None))
        self.generate.return_value = ("plan_budget", {}, 500)

    def ask(self, question, name="plan_budget", case="case_37", **args):
        self.generate.return_value = (name, args, 500)
        response = self.client.post(f"/api/requests/{case}/ask", json={"question": question})
        self.assertEqual(response.status_code, 200, response.text[:240])
        return response.json()

    def test_target_shortcuts_run_offline(self):
        for action in ("plan_budget", "compare_ads", "read_terms", "read_reports"):
            body = {"action": action}
            if action == "plan_budget":
                body["budget_usd"] = 93.75
            answer = self.client.post("/api/requests/case_36/local", json=body).json()
            self.assertEqual(answer["action"], action)
            self.assertEqual(answer["usage"], {"calls": 0, "tokens": 0, "cached": False})
            if action == "plan_budget":
                plan = answer["workflow"]["plan"]
                self.assertEqual(plan["status"], "Hold")
                self.assertEqual(plan["allocated_usd"], 0)
                self.assertEqual(plan["unallocated_usd"], 93.75)
                self.assertIn("$125.00", answer["summary"])
                self.assertIn("$31.25 short", answer["summary"])
            elif action == "read_terms":
                self.assertTrue(answer["terms"]["qualifying_outcome"])
            else:
                self.assertTrue(answer["rows"])
        self.generate.assert_not_called()

    def test_budget_alone_ignores_unrequested_dimensions(self):
        for prompt, amount in [("Plan with $93.75", 93.75), ("I have only $90 left.", 90),
                               ("What can I do with $100?", 100)]:
            with self.subTest(prompt=prompt):
                answer = self.ask(prompt, case="case_36", budget_usd=amount,
                                  region="Twin Cities", device="mobile", platform=None)
                self.assertEqual(answer["filters"], {})
                self.assertEqual(answer["workflow"]["plan"]["unallocated_usd"], amount)
                self.assertEqual(answer["usage"]["calls"], 1)
        self.assertEqual(self.generate.call_count, 3)

    def test_explicit_filters_and_comparisons(self):
        answer = self.ask("Spend $100 in Texas.", budget_usd=100, region="Texas", device=None)
        self.assertEqual(answer["filters"], {"region": "Texas"})
        self.assertEqual(answer["workflow"]["plan"]["allocated_usd"], 35)
        comparison = self.ask("Which ad performs better?", "compare_ads", region=None)
        self.assertEqual(comparison["action"], "compare_ads")
        self.assertTrue(comparison["rows"])

    def test_budget_cleanup_never_overrides_other_conditions_or_amounts(self):
        for prompt, args in [
            ("Plan with $93.75", {"budget_usd": 125, "region": "Texas"}),
            ("Plan with $90 in Texas", {"budget_usd": 90, "region": "Colorado"}),
            ("Plan with $90 in Atlantis", {"budget_usd": 90, "region": "Texas"}),
            ("Plan with $90 on mobile", {"budget_usd": 90, "region": "Texas"}),
            ("Spend $90", {"budget_usd": 90, "min_results": 3}),
            ("Spend $200", {"budget_usd": 200, "region": "Texas"}),
        ]:
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ask(prompt, **args)["action"], "clarify")

    def test_manual_filters_without_ai(self):
        base = "/api/requests/case_37"
        choices = self.client.get(base + "/options").json()
        self.assertEqual(choices["region"], ["Colorado", "Texas"])
        response = self.client.post(base + "/local", json={
            "action": "plan_budget", "budget_usd": 90, "filters": {"region": "Texas"}}).json()
        self.assertEqual(response["workflow"]["plan"]["allocated_usd"], 35)
        self.assertEqual(response["workflow"]["model"]["mode"], "manual")
        self.assertEqual(response["usage"]["tokens"], 0)
        for params in ({"region": "' OR 1=1 --"}, {"bad_identifier": "Texas"}):
            outcome = self.client.post(base + "/local", json={"action": "compare_ads", "filters": params})
            self.assertEqual(outcome.json()["action"], "clarify")
        self.generate.assert_not_called()

    def test_combined_constraints_on_ambiguous_inputs(self):
        answer = self.ask("Spend $80, only on ads with at least 100 confirmed results",
                          budget_usd=80, min_results=100)
        self.assertEqual(answer["workflow"]["plan"]["allocated_usd"], 65)
        for text, args in [
            ("Give me Texas with $70", {"budget_usd": 70}),
            ("Please spend $70 only in Texas", {"region": "Texas"}),
            ("At least 20 results", {"budget_usd": 20}),
            ("Spend $50 per region", {"budget_usd": 50}),
        ]:
            self.assertEqual(self.ask(text, **args)["action"], "clarify")

    def test_dictionary_and_ordinary_plans_use_no_tokens(self):
        data = self.client.get("/api/dictionary").json()
        self.assertEqual(len(data["tables"]), 11)
        self.assertEqual(data["tables"]["delivery_report"]["relationships"]["scope_id"], "case_scopes.scope_id")
        self.assertEqual(self.client.post("/api/requests/case_37/plan", json={}).status_code, 200)
        self.generate.assert_not_called()

    def test_cache_and_shared_caps(self):
        prompt = "What if I have 90$ budget?"
        first = self.ask(prompt, budget_usd=90)
        second = self.ask(prompt, budget_usd=90)
        self.generate.assert_called_once()
        self.assertEqual(first["usage"]["tokens"], 500)
        self.assertEqual(second["usage"], {"cached": True, "calls": 0, "tokens": 0})
        self.assertEqual([r["allocation_usd"] for r in second["workflow"]["plan"]["allocations"]], [65, 25])
        self.assertNotIn("delivery_1314", json.dumps(self.generate.call_args.args[0]))

    def test_filtered_and_unproven(self):
        run = self.ask("Only Texas with 90 dollars", budget_usd=90, region="Texas")["workflow"]
        self.assertEqual(run["verdict"], "PASS")
        self.assertEqual(run["plan"]["unallocated_usd"], 55)
        self.assertEqual(run["plan"]["allocations"][0]["region"], "Texas")
        result = self.ask("At least 100 confirmed results", min_results=100)["workflow"]
        self.assertEqual(result["plan"]["allocated_usd"], 65)

    def test_evaluator_rejects_ignoring_filter(self):
        conditions = {"filters": {"region": "Texas"}, "min_results": None}
        wrong = workflow.run_workflow("case_37")["plan"]
        wrong["requirements"]["constraints"] = conditions
        check = evaluator_agent.evaluate(wrong, constraints=conditions)
        self.assertEqual(check["verdict"], "FAIL")
        self.assertTrue(any("outside the additional" in x for x in check["errors"]))

    def test_fixed_booking_and_audit(self):
        hold = self.ask("I have $100", case="case_59", budget_usd=100)["workflow"]
        self.assertEqual(hold["plan"]["status"], "Hold")
        self.assertEqual(hold["plan"]["unallocated_usd"], 100)
        audit = self.ask("Who meets our buyer rules?", case="case_209")["workflow"]
        self.assertEqual([r["ad_id"] for r in audit["plan"]["allocations"]], ["ad_55"])

    def test_lookup_comparison_and_report_cutoff(self):
        terms = self.ask("Deadline?", "read_terms", case="case_43")
        self.assertEqual(terms["terms"]["decision_deadline"], "2026-03-27")
        data = self.ask("Compare ads in Colorado", "compare_ads", region="Colorado")
        self.assertEqual([r["ad_id"] for r in data["rows"]], ["ad_98", "ad_97"])
        history = self.ask("Show the reports", "read_reports", case="case_209")
        self.assertTrue(history["rows"])
        self.assertTrue(all(r["reported_on"] <= "2026-01-15" for r in history["rows"]))

    def test_untrusted_or_ambiguous_output_is_withheld(self):
        for prompt, tool, args in [
            ("Spend $90", "plan_budget", {}),
            ("Spend $91", "plan_budget", {"budget_usd": 120}),
            ("Spend $180", "plan_budget", {"budget_usd": 180}),
            ("Spend $40 or $80", "plan_budget", {"budget_usd": 80}),
            ("Find cheap placements", "plan_budget", {"region": "Texas"}),
            ("Only Texas", "plan_budget", {}),
            ("Only Atlantis", "plan_budget", {"region": "Atlantis"}),
            ("Use the client goal", "run_sql", {"sql": "anything"}),
            ("Change case", "plan_budget", {"case_id": "case_46"}),
            ("Include 30% minimum", "plan_budget", {"budget_usd": 30}),
            ("Change the target", "clarify", {}),
        ]:
            with self.subTest(prompt=prompt):
                answer = self.ask(prompt, tool, **args)
                self.assertEqual(answer["action"], "clarify")
                self.assertIsNone(answer["workflow"])

    def test_unavailable_and_missing_case(self):
        self.generate.side_effect = gemini.Unavailable("Model unavailable")
        res = self.client.post("/api/requests/case_37/ask", json={"question": "Plan please"})
        self.assertEqual(res.status_code, 503)
        for key in ("case_99999", "case_58"):
            r = self.client.post(f"/api/requests/{key}/ask", json={"question": "Plan please"})
            self.assertIn(r.status_code, (404, 422))
        self.generate.assert_called_once()

    def test_cached_parse_reuses_fresh_budget(self):
        path = "/api/requests/case_37/ask"
        for value in [75, 95]:
            data = self.client.post(path, json={"question": "Plan please", "budget_usd": value}).json()
            self.assertEqual(data["workflow"]["budget_usd"], value)
        self.generate.assert_called_once()


class LimitTests(unittest.TestCase):
    def test_multiple_tool_calls_are_withheld_and_never_retried(self):
        with TemporaryDirectory() as directory, patch.object(gemini, "USAGE", Path(directory)/"test.json"), \
             patch.object(gemini, "_key", return_value="mock"), \
             patch("http.client.HTTPSConnection") as network:
            response = network.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "usageMetadata":{"totalTokenCount":424},
                "candidates":[{"finishReason":"STOP","content":{"parts":[
                    {"functionCall":{"name":"plan_budget","args":{"budget_usd":90}}},
                    {"functionCall":{"name":"plan_budget","args":{"budget_usd":110}}}
                ]}}]
            })
            self.assertEqual(gemini._generate({}), ("clarify", {}, 424))
            self.assertEqual(gemini.status()["tokens"], 424)
            network.return_value.request.assert_called_once()

    def test_budget_counter_blocks_network_before_request(self):
        with TemporaryDirectory() as directory, patch.object(gemini, "USAGE", Path(directory)/"test.json"), \
             patch.object(gemini, "_key", return_value="mock"), \
             patch("http.client.HTTPSConnection") as network:
            today = datetime.now(timezone.utc).date().isoformat()
            gemini._save({"date":today, "calls":gemini.DAY_LIMIT, "tokens":0, "recent":[]})
            with self.assertRaises(gemini.Unavailable):
                gemini._generate({})
            network.assert_not_called()
