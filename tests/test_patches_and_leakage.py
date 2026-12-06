"""Unit tests for patch validation, diff extraction, symbol extraction, and spec scrubbing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e2e_workflows.leakage import LeakageChecker, SpecSynthesizer, SymbolExtractor
from e2e_workflows.models import CandidatePatches, GenerationMode
from e2e_workflows.patches import DiffExtractor, PatchValidator, touched_files_from_diff


class TestPatchesAndLeakage(unittest.TestCase):
    def test_patch_validator_accepts_valid_and_empty_when_allowed(self) -> None:
        self.assertTrue(PatchValidator.validate("", allow_empty=True).valid)
        self.assertFalse(PatchValidator.validate("", allow_empty=False).valid)

        valid_diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,2 +1,2 @@\n"
            " x = 1\n"
            "-y = 2\n"
            "+y = 3\n"
        )
        res = PatchValidator.validate(valid_diff)
        self.assertTrue(res.valid)
        self.assertEqual(res.touched_files, ["src/a.py"])
        self.assertEqual(res.hunk_count, 1)

    def test_patch_validator_rejects_bad_hunk_counts(self) -> None:
        bad_diff = (
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,5 +1,5 @@\n"
            " x = 1\n"
            "+y = 2\n"
        )
        res = PatchValidator.validate(bad_diff)
        self.assertFalse(res.valid)
        self.assertIn("mismatch", res.reason.lower())

    def test_diff_extractor_parses_fenced_block_and_rejects_prose(self) -> None:
        prose_only = "I think you should change line 4 to raise ValueError."
        extracted, res = DiffExtractor.extract(prose_only)
        self.assertIsNone(extracted)
        self.assertFalse(res.valid)

        fenced = (
            "Here is the fix:\n\n"
            "```diff\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-return 1\n"
            "+return 2\n"
            "```\n"
        )
        extracted2, res2 = DiffExtractor.extract(fenced)
        self.assertIsNotNone(extracted2)
        self.assertTrue(res2.valid)
        self.assertEqual(touched_files_from_diff(extracted2 or ""), ["src/a.py"])

    def test_symbol_extractor_and_spec_scrubbing_zero_leakage(self) -> None:
        gold_patch = (
            "--- a/src/mod.py\n"
            "+++ b/src/mod.py\n"
            "@@ -1,1 +1,4 @@\n"
            "+def _secret_internal_helper(x):\n"
            "+    return x * 2\n"
            "+_PRIVATE_FLAG = True\n"
            " def public_api(x):\n"
        )
        test_patch = (
            "--- /dev/null\n"
            "+++ b/tests/test_mod.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+def test_secret_edge_case():\n"
            "+    assert True\n"
        )
        syms = SymbolExtractor.extract_from_patch(gold_patch)
        self.assertIn("_secret_internal_helper", syms)
        self.assertIn("_PRIVATE_FLAG", syms)

        candidate = CandidatePatches(
            base_patch="",
            gold_patch=gold_patch,
            test_patch=test_patch,
            raw_problem_statement=(
                "Fix public_api by calling _secret_internal_helper with _PRIVATE_FLAG "
                "so test_secret_edge_case passes."
            ),
        )
        checker = LeakageChecker()
        pre_report = checker.check(candidate.raw_problem_statement, candidate)
        self.assertFalse(pre_report.passed)
        self.assertEqual(
            set(pre_report.leaked_symbols),
            {"_secret_internal_helper", "_PRIVATE_FLAG", "test_secret_edge_case"},
        )

        synth = SpecSynthesizer(leakage_checker=checker)
        scrubbed, post_report = synth.synthesize_and_scrub(
            mode=GenerationMode.ABLATION, candidate=candidate
        )
        self.assertTrue(post_report.passed)
        self.assertEqual(post_report.leaked_symbols, [])
        self.assertGreaterEqual(post_report.scrubbed_count, 3)
        self.assertNotIn("_secret_internal_helper", scrubbed)
        self.assertNotIn("test_secret_edge_case", scrubbed)


if __name__ == "__main__":
    unittest.main()
