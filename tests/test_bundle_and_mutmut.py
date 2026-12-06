"""Unit tests for TaskBundle immutability/checksums and MutmutReport parsing."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e2e_workflows.bundle import TaskBundleError, TaskBundleStore
from e2e_workflows.models import (
    AuditReport,
    GateResult,
    GenerationMode,
    LeakageReport,
    MutmutReport,
)
from e2e_workflows.runners import MutmutRunner


class TestBundleAndMutmut(unittest.TestCase):
    def _sample_audit(self) -> AuditReport:
        return AuditReport(
            leakage=LeakageReport(passed=True),
            gate1_base_plus_test=GateResult("gate1", True, 1),
            gate2_gold_plus_test=GateResult("gate2", True, 0),
            gate3_gold_full_suite=GateResult("gate3", True, 0),
            gate4_mutmut=MutmutReport(killed=8, survived=2, threshold=0.80, score=0.80, passed=True),
        )

    def test_bundle_immutability_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskBundleStore(Path(tmp) / "tasks", lock_readonly=True)
            bundle = store.commit(
                task_id="task-001",
                mode=GenerationMode.ABLATION,
                repo_id="pallets/click",
                repo_path="/tmp/repo",
                base_commit="abc123",
                docker_image="python:3.11-slim",
                test_cmd="pytest -q",
                full_suite_cmd="pytest -q",
                source_roots=("src",),
                problem_statement="Raise ValueError on zero divisor.",
                base_patch="",
                gold_patch="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
                test_patch="--- a/t.py\n+++ b/t.py\n@@ -1 +1 @@\n-c\n+d\n",
                audit_report=self._sample_audit(),
            )
            self.assertEqual(bundle.task_id, "task-001")
            self.assertEqual(store.list_task_ids(), ["task-001"])

            loaded = store.load("task-001")
            self.assertEqual(loaded.problem_statement, "Raise ValueError on zero divisor.")

            # Second commit to same task_id must fail
            with self.assertRaises(TaskBundleError):
                store.commit(
                    task_id="task-001",
                    mode=GenerationMode.ABLATION,
                    repo_id="pallets/click",
                    repo_path="/tmp/repo",
                    base_commit="abc123",
                    docker_image="python:3.11-slim",
                    test_cmd="pytest -q",
                    full_suite_cmd="pytest -q",
                    source_roots=("src",),
                    problem_statement="Overwrite attempt",
                    base_patch="",
                    gold_patch="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
                    test_patch="--- a/t.py\n+++ b/t.py\n@@ -1 +1 @@\n-c\n+d\n",
                    audit_report=self._sample_audit(),
                )

            # Tampering with problem_statement.md must trigger TaskBundleError
            ps_path = Path(tmp) / "tasks" / "task-001" / "problem_statement.md"
            os.chmod(ps_path, stat.S_IWRITE | stat.S_IREAD)
            ps_path.write_text("TAMPERED", encoding="utf-8")
            with self.assertRaises(TaskBundleError) as ctx:
                store.load("task-001")
            self.assertIn("Checksum mismatch", str(ctx.exception))

            # Clean up read-only permissions for TemporaryDirectory cleanup on Windows
            for p in (Path(tmp) / "tasks" / "task-001").iterdir():
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)

    def test_mutmut_output_parsers(self) -> None:
        kv_out = "Killed: 9\nSurvived: 1\nTimeout: 0\n"
        r1 = MutmutRunner.parse_output(kv_out, threshold=0.80)
        self.assertEqual(r1.killed, 9)
        self.assertEqual(r1.survived, 1)
        self.assertAlmostEqual(r1.score, 0.90)
        self.assertTrue(r1.passed)

        emoji_out = (
            "Legend for output:\n"
            "🎉 Killed   ⏰ Timeout   🤔 Suspicious   🙁 Survived   🔇 Skipped\n"
            "Survived 🙁 (3)\n"
            "- src/calculator.py:12\n"
            "- src/calculator.py:18\n"
            "- src/calculator.py:25\n"
            "Killed 🎉 (7)\n"
        )
        r2 = MutmutRunner.parse_output(emoji_out, threshold=0.80)
        self.assertEqual(r2.killed, 7)
        self.assertEqual(r2.survived, 3)
        self.assertAlmostEqual(r2.score, 0.70)
        self.assertFalse(r2.passed)
        self.assertEqual(len(r2.surviving_mutants), 3)


if __name__ == "__main__":
    unittest.main()
