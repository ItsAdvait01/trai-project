"""Gate 1 must distinguish grading failures from runner and environment failures."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e2e_workflows.runners import CommandResult
from e2e_workflows.workflow1 import _base_failure_reason


class Gate1EvidenceTests(unittest.TestCase):
    patch = "--- /dev/null\n+++ b/tests/test_grade.py\n@@ -0,0 +1 @@\n+def test_grade(): assert False\n"

    def test_no_credit_for_setup_timeout_or_unrelated_failure(self):
        for result in (
            CommandResult(2, stdout="ERROR collecting tests/test_grade.py"),
            CommandResult(1, stdout="FAILED tests/test_other.py::test_other"),
            CommandResult(1, stdout="FAILED tests/test_grade.py::test_grade\nERROR tests/test_grade.py::test_fixture"),
            CommandResult(1, stdout="FAILED tests/test_grade.py::test_grade", timed_out=True),
            CommandResult(127, stderr="pytest: command not found"),
            CommandResult(5, stdout="no tests ran"),
        ):
            with self.subTest(result=result):
                self.assertFalse(_base_failure_reason(result, self.patch)[0])

    def test_collected_pytest_failure(self):
        result = CommandResult(1, stdout="FAILED tests/test_grade.py::test_grade - AssertionError")
        self.assertTrue(_base_failure_reason(result, self.patch)[0])

    def test_registered_typescript_test_assertion_marker(self):
        ts_patch = (
            "--- /dev/null\n+++ b/tests/rules.test.ts\n"
            "@@ -0,0 +1 @@\n+test('base behavior', () => { throw new Error() })\n"
        )
        result = CommandResult(
            1,
            stderr=(
                "__E2E_GRADING_ASSERTION__ tests/rules.test.ts::base behavior\n"
                "AssertionError: expected value\n"
            ),
        )
        self.assertTrue(_base_failure_reason(result, ts_patch)[0])
        unrelated = CommandResult(
            1,
            stderr="__E2E_GRADING_ASSERTION__ tests/other.test.ts::base behavior\n",
        )
        self.assertFalse(_base_failure_reason(unrelated, ts_patch)[0])
