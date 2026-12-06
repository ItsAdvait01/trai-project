"""End-to-end tests for Workflow 1: Task Generation & Verification Flow."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_workflows.bundle import TaskBundleStore
from e2e_workflows.leakage import LeakageChecker, SpecSynthesizer
from e2e_workflows.models import (
    CandidatePatches,
    DiscardReason,
    GenerationMode,
    MutmutReport,
)
from e2e_workflows.runners import LocalSubprocessRunner
from e2e_workflows.workflow1 import (
    StaticCandidateGenerator,
    TaskGenerationConfig,
    TaskGenerationWorkflow,
)
from helpers import create_sample_git_repo, make_unified_diff


def _make_writable_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for root, _, files in os.walk(path):
        for fname in files:
            os.chmod(Path(root) / fname, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(path, ignore_errors=True)


class _StubHardener:
    def __init__(self, strengthened_test_patch: str) -> None:
        self.strengthened_test_patch = strengthened_test_patch
        self.calls = 0

    def harden_tests(
        self,
        *,
        candidate: CandidatePatches,
        mutmut_report: MutmutReport,
        problem_statement: str,
        attempt: int,
    ) -> str:
        self.calls += 1
        return self.strengthened_test_patch


class TestWorkflow1(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="wf1_test_"))
        self.addCleanup(lambda: _make_writable_rmtree(self.tmp_dir))
        self.repo_config, self.patches = create_sample_git_repo(self.tmp_dir)
        self.store = TaskBundleStore(self.tmp_dir / "tasks", lock_readonly=True)
        self.runner = LocalSubprocessRunner()

    def _valid_candidate(self) -> CandidatePatches:
        return CandidatePatches(
            base_patch=self.patches["base_patch"],
            gold_patch=self.patches["gold_patch"],
            test_patch=self.patches["test_patch"],
            candidate_summary="Make divide() raise ValueError when divisor is zero.",
            raw_problem_statement=(
                "Update divide(a, b) using _validate_divisor so test_divide_by_zero_raises_value_error passes."
            ),
        )

    def test_workflow1_happy_path_commits_immutable_bundle_with_zero_leakage(self) -> None:
        wf1 = TaskGenerationWorkflow(
            store=self.store,
            runner=self.runner,
            candidate_generator=StaticCandidateGenerator(self._valid_candidate()),
        )
        result = wf1.run(
            task_id="calc-div-zero",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
        )
        self.assertTrue(result.committed, result.discard_details)
        self.assertIsNotNone(result.bundle)
        self.assertIsNotNone(result.leakage_report)
        self.assertTrue(result.leakage_report.passed)
        self.assertNotIn("_validate_divisor", result.bundle.problem_statement)
        self.assertNotIn("test_divide_by_zero_raises_value_error", result.bundle.problem_statement)
        self.assertAlmostEqual(result.mutmut_report.score, 0.90)

        # Verify bundle loads and passes integrity check
        loaded = self.store.load("calc-div-zero", verify_integrity=True)
        self.assertEqual(loaded.task_id, "calc-div-zero")
        self.assertTrue(loaded.audit_report.gate1_base_plus_test.passed)
        self.assertTrue(loaded.audit_report.gate2_gold_plus_test.passed)
        self.assertTrue(loaded.audit_report.gate3_gold_full_suite.passed)
        self.assertTrue(loaded.audit_report.gate4_mutmut.passed)

        # Re-running with same task_id must be rejected due to immutability
        with self.assertRaises(ValueError):
            wf1.run(
                task_id="calc-div-zero",
                mode=GenerationMode.ABLATION,
                repo_config=self.repo_config,
            )

    def test_workflow1_discards_invalid_patch(self) -> None:
        bad = CandidatePatches(
            base_patch="",
            gold_patch="not a valid diff",
            test_patch=self.patches["test_patch"],
        )
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        result = wf1.run(
            task_id="bad-patch",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=bad,
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.INVALID_PATCH)

    def test_workflow1_discards_unscrubbed_leakage(self) -> None:
        class _LeakingSynth(SpecSynthesizer):
            def synthesize_and_scrub(self, *, mode, candidate, extra_forbidden=(), model_name="default"):
                text = "Call _validate_divisor directly."
                report = LeakageChecker().check(text, candidate, extra_forbidden=extra_forbidden)
                return text, report

        wf1 = TaskGenerationWorkflow(
            store=self.store,
            runner=self.runner,
            spec_synthesizer=_LeakingSynth(),
            config=TaskGenerationConfig(max_spec_retries=1),
        )
        result = wf1.run(
            task_id="leak-task",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=self._valid_candidate(),
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.LEAKAGE_DETECTED)
        self.assertIn("_validate_divisor", result.leakage_report.leaked_symbols)

    def test_workflow1_gate1_discards_trivial_test_that_passes_on_base(self) -> None:
        trivial_test = (
            "import unittest\n"
            "from src.calculator import add\n\n"
            "class TestTrivial(unittest.TestCase):\n"
            "    def test_trivial(self):\n"
            "        self.assertEqual(add(1, 1), 2)\n"
        )
        trivial_patch = make_unified_diff(
            "tests/test_divide_task.py", "", trivial_test, is_new_file=True
        )
        cand = CandidatePatches(
            base_patch=self.patches["base_patch"],
            gold_patch=self.patches["gold_patch"],
            test_patch=trivial_patch,
            raw_problem_statement="Fix division by zero.",
        )
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        result = wf1.run(
            task_id="gate1-fail",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=cand,
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.GATE1_TRIVIAL_OR_BROKEN_TEST)

    def test_workflow1_gate2_discards_unsolvable_task(self) -> None:
        # gold_patch does NOT fix divide-by-zero
        noop_gold = make_unified_diff(
            "src/calculator.py",
            self.patches["calc_with_base_patch"],
            self.patches["calc_with_base_patch"] + "\n# harmless comment\n",
        )
        cand = CandidatePatches(
            base_patch=self.patches["base_patch"],
            gold_patch=noop_gold,
            test_patch=self.patches["test_patch"],
            raw_problem_statement="Fix division by zero.",
        )
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        result = wf1.run(
            task_id="gate2-fail",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=cand,
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.GATE2_UNSOLVABLE_TASK)

    def test_workflow1_gate3_discards_regression_breaking_existing_suite(self) -> None:
        # gold_patch fixes divide(10, 0) but breaks add(2, 3) tested in tests/test_existing.py
        broken_add_gold = (
            '"""Calculator utilities."""\n'
            "def add(a: int, b: int) -> int:\n"
            "    return a - b\n\n"
            "def divide(a: float, b: float) -> float:\n"
            "    if b == 0:\n"
            '        raise ValueError("zero")\n'
            "    return a / b\n"
        )
        gold_patch = make_unified_diff(
            "src/calculator.py",
            self.patches["calc_with_base_patch"],
            broken_add_gold,
        )
        cand = CandidatePatches(
            base_patch=self.patches["base_patch"],
            gold_patch=gold_patch,
            test_patch=self.patches["test_patch"],
            raw_problem_statement="Fix division by zero.",
        )
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        result = wf1.run(
            task_id="gate3-fail",
            mode=GenerationMode.ABLATION,
            repo_config=self.repo_config,
            candidate=cand,
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.GATE3_BREAKS_EXISTING_CODE)

    def test_workflow1_gate4_discards_weak_tests_when_below_80_percent(self) -> None:
        weak_mutmut_repo = replace(
            self.repo_config,
            mutmut_cmd_template="echo Killed: 6 && echo Survived: 4",
            mutmut_results_cmd="echo Killed: 6 && echo Survived: 4",
        )
        wf1 = TaskGenerationWorkflow(store=self.store, runner=self.runner)
        result = wf1.run(
            task_id="gate4-weak",
            mode=GenerationMode.ABLATION,
            repo_config=weak_mutmut_repo,
            candidate=self._valid_candidate(),
        )
        self.assertFalse(result.committed)
        self.assertEqual(result.discard_reason, DiscardReason.GATE4_WEAK_TESTS)
        self.assertAlmostEqual(result.mutmut_report.score, 0.60)

    def test_workflow1_gate4_hardens_tests_and_commits_on_retry(self) -> None:
        # On first test.patch (without extra assertion), mutmut returns 60%;
        # after hardener adds another assertion, mutmut returns 90%!
        # We simulate this cleanly by having mutmut command check for `test_extra_edge` in tests/test_divide_task.py.
        script = (
            'python -c "import pathlib; '
            "t = pathlib.Path('tests/test_divide_task.py').read_text(); "
            "print('Killed: 9\\nSurvived: 1' if 'test_extra_edge' in t else 'Killed: 6\\nSurvived: 4')\""
        )
        dynamic_repo = replace(
            self.repo_config,
            mutmut_cmd_template=script,
            mutmut_results_cmd="echo done",
        )
        hardened_test = (
            "import unittest\n"
            "from src.calculator import divide\n\n"
            "class TestDivideZero(unittest.TestCase):\n"
            "    def test_divide_by_zero_raises_value_error(self):\n"
            "        with self.assertRaises(ValueError):\n"
            "            divide(10, 0)\n"
            "    def test_extra_edge(self):\n"
            "        self.assertEqual(divide(-10, 2), -5.0)\n"
        )
        hardened_patch = make_unified_diff(
            "tests/test_divide_task.py", "", hardened_test, is_new_file=True
        )
        hardener = _StubHardener(hardened_patch)
        wf1 = TaskGenerationWorkflow(
            store=self.store,
            runner=self.runner,
            test_hardener=hardener,
            config=TaskGenerationConfig(mutation_threshold=0.80, max_harden_attempts=2),
        )
        result = wf1.run(
            task_id="gate4-hardened",
            mode=GenerationMode.ABLATION,
            repo_config=dynamic_repo,
            candidate=self._valid_candidate(),
        )
        self.assertTrue(result.committed, result.discard_details)
        self.assertEqual(hardener.calls, 1)
        self.assertEqual(result.harden_attempts, 1)
        self.assertAlmostEqual(result.mutmut_report.score, 0.90)


if __name__ == "__main__":
    unittest.main()
