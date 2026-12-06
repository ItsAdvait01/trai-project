"""Keep nested TypeScript grading tests out of the reference solution."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from e2e_workflows.generators import TimeMachineCandidateGenerator as Miner


def test_typescript_patch_partition():
    source = 'diff --git a/src/types.ts b/src/types.ts\n--- a/src/types.ts\n+++ b/src/types.ts\n@@ -1 +1 @@\n-old\n+new\n'
    tests = 'diff --git a/src/__tests__/function.test.ts b/src/__tests__/function.test.ts\n--- a/src/__tests__/function.test.ts\n+++ b/src/__tests__/function.test.ts\n@@ -1 +1 @@\n-old\n+new\n'
    gold, grading = Miner.split_commit_diff(source + tests, src_prefixes=('src/',), test_prefixes=('src/',))
    assert gold == source
    assert grading == tests
    assert not Miner._is_test('src/types.ts', ('src/',))
    assert Miner._is_test('tests/test_parser.py', ('tests/',))
