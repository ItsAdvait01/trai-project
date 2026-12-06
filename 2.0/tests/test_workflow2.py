"""End-to-end tests for Workflow 2: AI Model Evaluation Flow."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_workflows.bundle import TaskBundleError, TaskBundleStore
from e2e_workflows.llm import MockLLMProvider
from e2e_workflows.models import (
    CandidatePatches,
    EvaluationOutcome,
    FailureTaxonomy,
    GenerationMode,
)
from e2e_workflows.runners import LocalSubprocessRunner
from e2e_workflows.workflow1 import TaskGenerationWorkflow
from e2e_workflows.workflow2 import EvaluationConfig, ModelEvaluationWorkflow
from helpers import create_sample_git_repo, make_unified_diff


def _make_writable_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for root, _, files in os.walk(path):
        for fname in files:
            os.chmod(Path(root) / fname, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(path, ignore_errors=True)


class TestWorkflow2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="wf2_test_"))
        self.addCleanup(lambda: _make_writable_rmtree(self.tmp_dir))
        self.repo_config, self.patches = create_sample_git_repo(self.tmp_dir)
        self.store = TaskBundleStore(self.tmp_dir / "tasks", lock_readonly=True)
        self.runner = LocalSubprocessRunner()
        self.logs_dir = self.tmp_dir / "eval_logs"

        # Produce a verified immutable TaskBundle first
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        res = wf1.run(
            task_id="eval-task-1",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=CandidatePatches(
                base_patch=self.patches["base_patch"],
                gold_patch=self.patches["gold_patch"],
                test_patch=self.patches["test_patch"],
                raw_problem_statement=(
                    "Update `divide(a, b)` in `src/calculator.py` so dividing by zero raises `ValueError`."
                ),
            ),
        )
        assert res.committed, res.discard_details

    def test_workflow2_verified_pass_and_readonly_context(self) -> None:
        ai_fix = (
            '"""Calculator utilities."""\n'
            "def add(a: int, b: int) -> int:\n"
            "    return a + b\n"
            "\n"
            "def divide(a: float, b: float) -> float:\n"
            "    if b == 0:\n"
            '        raise ValueError("Cannot divide by zero")\n'
            "    return a / b\n"
        )
        ai_diff = make_unified_diff(
            "src/calculator.py", self.patches["calc_with_base_patch"], ai_fix
        )
        llm = MockLLMProvider(
            name="gemini-test",
            responses=[f"Here is the fix:\n```diff\n{ai_diff}```\n"],
        )
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        result = wf2.evaluate(task_id="eval-task-1", run_id="run-pass")

        self.assertEqual(result.record.outcome, EvaluationOutcome.VERIFIED_PASS)
        self.assertEqual(result.record.test_exit_code, 0)
        self.assertEqual(result.record.full_suite_exit_code, 0)
        self.assertIn("src/calculator.py", result.repo_file_tree)
        self.assertIn("tests/test_existing.py", result.repo_file_tree)
        # Ensure base.patch docstring is visible in mounted read-only context prompt
        self.assertIn("Calculator utilities.", result.prompt_used)
        # Ensure .git is never exposed in file tree
        self.assertFalse(any(p.startswith(".git") for p in result.repo_file_tree))

        log_lines = Path(result.log_path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log_lines), 1)
        logged = json.loads(log_lines[0])
        self.assertEqual(logged["outcome"], "VERIFIED_PASS")

    def test_workflow2_logs_patch_error_on_malformed_response(self) -> None:
        llm = MockLLMProvider(
            name="gemini-test",
            responses=["Sorry, I cannot provide a patch right now."],
        )
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        result = wf2.evaluate(task_id="eval-task-1", run_id="run-malformed")
        self.assertEqual(result.record.outcome, EvaluationOutcome.PATCH_ERROR)
        self.assertIn("Malformed", result.record.details)

    def test_workflow2_logs_patch_error_when_diff_does_not_apply(self) -> None:
        non_applying_diff = (
            "--- a/src/calculator.py\n"
            "+++ b/src/calculator.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-this line does not exist in base repo\n"
            "+replacement line\n"
        )
        llm = MockLLMProvider(
            name="gemini-test",
            responses=[f"```diff\n{non_applying_diff}```\n"],
        )
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        result = wf2.evaluate(task_id="eval-task-1", run_id="run-apply-fail")
        self.assertEqual(result.record.outcome, EvaluationOutcome.PATCH_ERROR)

    def test_workflow2_logs_feature_fail_when_test_patch_fails(self) -> None:
        # AI raises ZeroDivisionError or returns 0 instead of raising ValueError
        wrong_fix = (
            '"""Calculator utilities."""\n'
            "def add(a: int, b: int) -> int:\n"
            "    return a + b\n"
            "\n"
            "def divide(a: float, b: float) -> float:\n"
            "    if b == 0:\n"
            "        return 0.0\n"
            "    return a / b\n"
        )
        ai_diff = make_unified_diff(
            "src/calculator.py", self.patches["calc_with_base_patch"], wrong_fix
        )
        llm = MockLLMProvider(
            name="gemini-test",
            responses=[f"```diff\n{ai_diff}```\n"],
        )
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        result = wf2.evaluate(task_id="eval-task-1", run_id="run-feature-fail")
        self.assertEqual(result.record.outcome, EvaluationOutcome.FEATURE_FAIL)
        self.assertNotEqual(result.record.test_exit_code, 0)
        self.assertIsNone(result.record.full_suite_exit_code)

    def test_workflow2_logs_regression_fail_when_full_suite_breaks(self) -> None:
        # AI fixes divide(10, 0) -> passes test.patch, but breaks add(2, 3) -> fails full suite!
        regression_fix = (
            '"""Calculator utilities."""\n'
            "def add(a: int, b: int) -> int:\n"
            "    return a - b\n"
            "\n"
            "def divide(a: float, b: float) -> float:\n"
            "    if b == 0:\n"
            '        raise ValueError("zero")\n'
            "    return a / b\n"
        )
        ai_diff = make_unified_diff(
            "src/calculator.py", self.patches["calc_with_base_patch"], regression_fix
        )
        llm = MockLLMProvider(
            name="gemini-test",
            responses=[f"```diff\n{ai_diff}```\n"],
        )
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        result = wf2.evaluate(task_id="eval-task-1", run_id="run-regression-fail")
        self.assertEqual(result.record.outcome, EvaluationOutcome.REGRESSION_FAIL)
        self.assertEqual(result.record.test_exit_code, 0)
        self.assertNotEqual(result.record.full_suite_exit_code, 0)

    def test_workflow2_rejects_tampered_task_bundle(self) -> None:
        ps_file = self.tmp_dir / "tasks" / "eval-task-1" / "problem_statement.md"
        os.chmod(ps_file, stat.S_IWRITE | stat.S_IREAD)
        ps_file.write_text("Tampered prompt", encoding="utf-8")

        llm = MockLLMProvider(name="gemini-test", responses=["unused"])
        wf2 = ModelEvaluationWorkflow(
            store=self.store,
            llm_provider=llm,
            runner=self.runner,
            config=EvaluationConfig(logs_dir=str(self.logs_dir)),
        )
        with self.assertRaises(TaskBundleError):
            wf2.evaluate(task_id="eval-task-1", run_id="run-tampered")


if __name__ == "__main__":
    unittest.main()
