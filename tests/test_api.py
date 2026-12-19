"""Exercise the HTTP interface with the real read-only database. No Ollama required."""
import sqlite3
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import api


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        self.addCleanup(self.client.close)

    def test_planner_and_static_files(self):
        home = self.client.get("/", follow_redirects=False)
        self.assertEqual(home.status_code, 200)
        self.assertIn("Campaign planner", home.text)
        for name in ("app.js", "styles.css"):
            self.assertIn("/assets/" + name, home.text)
            self.assertEqual(self.client.get("/assets/" + name).status_code, 200)
        self.assertEqual(self.client.get("/docs").status_code, 200)
        self.assertEqual(self.client.get("/assets/MarketMind.sqlite").status_code, 404)
        self.assertEqual(self.client.get("/assets/%2e%2e/MarketMind.sqlite").status_code, 404)

    def test_docs_and_shortlist(self):
        schema = self.client.get("/openapi.json").json()
        self.assertIn("post", schema["paths"]["/api/requests/{case_id}/plan"])
        rows = self.client.get("/api/requests").json()
        self.assertEqual(len(rows), 228)
        puma = self.client.get("/api/requests?client=puma").json()
        self.assertTrue(puma)
        self.assertTrue(all(row["client"] == "PUMA" for row in puma))

    def test_scenario_does_not_replace_the_original(self):
        url = "/api/requests/case_37"
        response = self.client.post(url + "/plan", json={"budget_usd": 90.50})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["model"]["mode"], "rules")
        self.assertEqual([(a["region"], a["allocation_usd"]) for a in result["plan"]["allocations"]],
                         [("Colorado", 65), ("Texas", 25.50)])
        self.assertEqual(self.client.get(url).json()["budget_usd"], 130)
        self.assertEqual(self.client.post(url + "/plan", json={}).json()["budget_usd"], 130)

    def test_hold(self):
        result = self.client.post("/api/requests/case_59/plan", json={"budget_usd": 100}).json()
        self.assertEqual(result["plan"]["status"], "Hold")
        self.assertEqual(result["plan"]["unallocated_usd"], 100)

    def test_unavailable_cases_and_bad_budgets(self):
        with patch.object(api.workflow.requirement_agent.qwen_reader, "select_focus") as model:
            for case, status in [("case_99999", 404), ("case_58", 422), ("case_01", 422), ("abc", 422)]:
                url = "/api/requests/" + case
                self.assertEqual(self.client.get(url).status_code, status)
                self.assertEqual(self.client.post(url + "/plan", json={"use_qwen": True}).status_code, status)
            for body in [{"budget_usd": x} for x in [0, -1, 131, 90.001, True, "NaN"]] + [
                    {"budget": 90}, {"use_qwen": "false"}]:
                with self.subTest(body=body):
                    self.assertEqual(self.client.post("/api/requests/case_37/plan", json=body).status_code, 422)
            model.assert_not_called()

    def test_model_disagreement_withholds_plan(self):
        selection = {"focus": "booking", "quote": "Unsupported condition", "sentence": 1}
        with patch.object(api.workflow.requirement_agent.qwen_reader, "select_focus", return_value=selection):
            result = self.client.post("/api/requests/case_43/plan", json={"use_qwen": True}).json()
        self.assertEqual(result["verdict"], "REVIEW")
        self.assertIsNone(result["plan"])
        self.assertTrue(result["checks"][0]["review"])

    def test_model_busy_does_not_block_python(self):
        with api.model_lock:
            path = "/api/requests/case_37/plan"
            self.assertEqual(self.client.post(path, json={"use_qwen": True}).status_code, 429)
            self.assertEqual(self.client.post(path, json={}).status_code, 200)

    def test_database_error_is_safe_to_display(self):
        with patch.object(api.market_tools, "list_requests", side_effect=sqlite3.OperationalError("hidden")):
            response = self.client.get("/api/requests")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("hidden", response.text)


if __name__ == "__main__":
    unittest.main()
