"""LangGraph routing checks. All faults are injected in memory, with no live model calls."""
import json
import unittest
from unittest.mock import patch

from backend import workflow


class WorkflowTests(unittest.TestCase):
    def test_shortlist(self):
        cases = workflow.market_tools.list_requests()
        self.assertEqual(len(cases), 228)
        for case in cases:
            with self.subTest(case=case["case_id"]):
                result = workflow.run_workflow(case["case_id"])
                self.assertEqual(result["steps"], ["Requirements", "Decision", "Evaluation PASS"])
                self.assertEqual(result["plan"]["budget_usd"], case["budget_usd"])
                self.assertEqual(result["plan"]["case_id"], case["case_id"])
                json.dumps(result, allow_nan=False)

    def test_temporary_budget_and_hold(self):
        result = workflow.run_workflow("case_37", budget_usd="90.50")
        self.assertEqual([a["allocation_usd"] for a in result["plan"]["allocations"]], [65, 25.50])
        self.assertEqual(workflow.run_workflow("case_37")["plan"]["budget_usd"], 130)
        hold = workflow.run_workflow("case_59", budget_usd=100)
        self.assertEqual(hold["verdict"], "PASS")
        self.assertEqual(hold["plan"]["status"], "Hold")
        self.assertEqual(hold["plan"]["unallocated_usd"], 100)

    def test_totals_repaired_and_checked_again(self):
        bad = workflow.decision_agent.decide("case_37")
        bad["unallocated_usd"] = 0
        with patch.object(workflow.decision_agent, "build_plan", return_value=bad) as planner:
            result = workflow.run_workflow("case_37")
        planner.assert_called_once()
        self.assertEqual([c["verdict"] for c in result["checks"]], ["FAIL", "PASS"])
        self.assertEqual(result["steps"][3], "Recalculate totals")
        self.assertEqual(result["plan"]["unallocated_usd"], 30)
        self.assertEqual(bad["unallocated_usd"], 0)

    def test_bad_evidence_rebuilt_once_with_same_budget(self):
        build = workflow.decision_agent.build_plan
        calls = []

        def corrupt_first(requirements, *, budget_usd):
            calls.append(budget_usd)
            draft = build(requirements, budget_usd=budget_usd)
            if len(calls) == 1:
                draft["allocations"][0]["outcome_report"] = "unrelated-report"
            return draft

        with patch.object(workflow.decision_agent, "build_plan", side_effect=corrupt_first), \
             patch.object(workflow.requirement_agent, "understand",
                          wraps=workflow.requirement_agent.understand) as reader:
            result = workflow.run_workflow("case_38", budget_usd=80)
        reader.assert_called_once()
        self.assertEqual(calls, [80, 80])
        self.assertEqual([c["verdict"] for c in result["checks"]], ["FAIL", "PASS"])
        self.assertEqual(result["steps"][3], "Rebuild from SQLite")
        self.assertEqual(result["plan"]["allocated_usd"], 80)

    def test_persistent_failure_withholds_plan(self):
        bad = workflow.decision_agent.decide("case_38")
        bad["allocations"][0]["projected_results"] = 999
        with patch.object(workflow.decision_agent, "build_plan", return_value=bad) as planner:
            result = workflow.run_workflow("case_38")
        self.assertEqual(planner.call_count, 2)
        self.assertEqual([c["verdict"] for c in result["checks"]], ["FAIL", "FAIL"])
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIsNone(result["plan"])

    def test_qwen_disagreement_stops_without_retry(self):
        focus = {"focus": "booking", "quote": "Unsupported condition", "sentence": 1}
        with patch.object(workflow.requirement_agent.qwen_reader, "select_focus", return_value=focus) as model:
            result = workflow.run_workflow("case_43", use_qwen=True)
        model.assert_called_once()
        self.assertEqual(result["verdict"], "REVIEW")
        self.assertEqual(len(result["checks"]), 1)
        self.assertIsNone(result["plan"])
        self.assertTrue(result["checks"][0]["review"])

    def test_model_unavailable_preserves_warning(self):
        with patch.object(workflow.requirement_agent.qwen_reader, "select_focus", side_effect=TimeoutError):
            result = workflow.run_workflow("case_43", use_qwen=True)
        self.assertEqual(result["model"]["mode"], "fallback")
        self.assertIn("warning", result["model"])
        self.assertEqual(result["verdict"], "PASS")

    def test_invalid_input_rejected_before_model_call(self):
        with patch.object(workflow.requirement_agent.qwen_reader, "select_focus") as model:
            for case, budget in [("case_58", None), ("case_01", None), ("case_37", 131),
                                 ("case_37", 0), ("case_38", "0.001")]:
                with self.assertRaises(ValueError):
                    workflow.run_workflow(case, budget_usd=budget, use_qwen=True)
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
