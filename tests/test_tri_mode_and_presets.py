"""Tests for blueprint repositories (pallets/click, colinhacks/zod), Tri-Mode engines, and TIMEOUT."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_workflows.bundle import TaskBundleStore
from e2e_workflows.generators import RuleMixerCandidateGenerator
from e2e_workflows.llm import MockLLMProvider
from e2e_workflows.models import (
    CandidatePatches,
    EvaluationOutcome,
    FailureTaxonomy,
    GenerationMode,
    RepoConfig,
)
from e2e_workflows.runners import CommandResult, LocalSubprocessRunner
from e2e_workflows.workflow1 import TaskGenerationWorkflow
from e2e_workflows.workflow2 import EvaluationConfig, ModelEvaluationWorkflow
from helpers import create_sample_git_repo


def _make_writable_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for root, _, files in os.walk(path):
        for fname in files:
            os.chmod(Path(root) / fname, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(path, ignore_errors=True)


def _create_click_like_git_repo(root: Path) -> tuple[RepoConfig, str]:
    """Create a local pallets/click-structured git repo with commit history for Tri-Mode tests."""
    repo = root / "click_repo"
    (repo / "src" / "click").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)

    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "click" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")

    # Commit 1: initial baseline
    (repo / "src" / "click" / "parser.py").write_text(
        "def normalize_flag(name: str) -> str:\n"
        '    return name.strip().lstrip("-").replace("_", "-")\n\n'
        "def split_envvar_list(raw: str | None) -> list[str]:\n"
        "    return None\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_parser.py").write_text(
        "import unittest\n"
        "from src.click.parser import normalize_flag, split_envvar_list\n\n"
        "class TestParser(unittest.TestCase):\n"
        "    def test_normalize_flag(self):\n"
        '        self.assertEqual(normalize_flag("--dry_run"), "dry-run")\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "--quiet"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "initial click baseline"], cwd=str(repo), check=True)
    c1 = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True
    ).stdout.strip()

    # Commit 2: realistic 15+ line feature commit touching both src/click/*.py and tests/test_*.py
    (repo / "src" / "click" / "parser.py").write_text(
        "def normalize_flag(name: str) -> str:\n"
        '    return name.strip().lstrip("-").replace("_", "-")\n\n'
        "def split_envvar_list(raw: str | None) -> list[str]:\n"
        "    if not raw:\n"
        "        return []\n"
        "    items: list[str] = []\n"
        '    for part in raw.split(","):\n'
        "        cleaned = part.strip()\n"
        "        if cleaned:\n"
        "            items.append(cleaned)\n"
        "    return items\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_parser.py").write_text(
        "import unittest\n"
        "from src.click.parser import normalize_flag, split_envvar_list\n\n"
        "class TestParser(unittest.TestCase):\n"
        "    def test_normalize_flag(self):\n"
        '        self.assertEqual(normalize_flag("--dry_run"), "dry-run")\n\n'
        "    def test_split_envvar_list_handles_spaces_and_empty(self):\n"
        '        self.assertEqual(split_envvar_list(None), [])\n'
        '        self.assertEqual(split_envvar_list(""), [])\n'
        '        self.assertEqual(split_envvar_list(" , "), [])\n'
        '        self.assertEqual(split_envvar_list("FOO"), ["FOO"])\n'
        '        self.assertEqual(split_envvar_list(" X , Y "), ["X", "Y"])\n'
        '        self.assertEqual(split_envvar_list("FOO, BAR , ,BAZ"), ["FOO", "BAR", "BAZ"])\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "Add split_envvar_list helper and tests"],
        cwd=str(repo),
        check=True,
    )

    preset = RepoConfig.from_preset(
        "pallets/click",
        repo_path=str(repo),
        base_commit=c1,
    )
    config = replace(
        preset,
        test_cmd="pytest -q",
        full_suite_cmd="pytest -q",
        mutmut_cmd_template="echo Killed: 9 && echo Survived: 1",
        mutmut_results_cmd="echo Killed: 9 && echo Survived: 1",
    )
    return config, c1


class TestTriModeAndBlueprintPresets(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="tri_mode_"))
        self.addCleanup(lambda: _make_writable_rmtree(self.tmp_dir))

    def test_blueprint_repo_presets_pallets_click_and_colinhacks_zod(self) -> None:
        click_cfg = RepoConfig.from_preset("pallets/click", repo_path="/tmp/click")
        self.assertEqual(click_cfg.repo_id, "pallets/click")
        self.assertEqual(click_cfg.docker_image, "click-sandbox:latest")
        self.assertEqual(click_cfg.memory_limit, "1g")
        self.assertEqual(click_cfg.cpus, "1.0")
        self.assertEqual(click_cfg.gate_timeout_seconds, 30)
        self.assertIn("src/click", click_cfg.source_roots)

        zod_cfg = RepoConfig.from_preset("colinhacks/zod", repo_path="/tmp/zod")
        self.assertEqual(zod_cfg.repo_id, "colinhacks/zod")
        self.assertEqual(zod_cfg.language, "typescript")
        self.assertEqual(zod_cfg.docker_image, "zod-sandbox:latest")

    def test_workflow1_all_three_modes_ablation_timemachine_rulemixer(self) -> None:
        click_cfg, c1 = _create_click_like_git_repo(self.tmp_dir)
        store = TaskBundleStore(self.tmp_dir / "tasks", lock_readonly=True)
        runner = LocalSubprocessRunner()
        wf1 = TaskGenerationWorkflow(store=store, runner=runner)

        # 1. Mode: ABLATION
        res_ablation = wf1.run(
            task_id="click-ablation-1",
            mode=GenerationMode.ABLATION,
            repo_config=click_cfg,
        )
        self.assertTrue(res_ablation.committed, res_ablation.discard_details)
        self.assertEqual(res_ablation.bundle.manifest.mode, GenerationMode.ABLATION)
        self.assertTrue(res_ablation.bundle.verification.is_valid)
        self.assertEqual(res_ablation.bundle.verification.mutation_score, 90.0)

        # 2. Mode: TIMEMACHINE (mines Commit 2 and checks out Commit 1)
        head_cfg = replace(click_cfg, base_commit="HEAD")
        res_tm = wf1.run(
            task_id="click-timemachine-1",
            mode=GenerationMode.TIMEMACHINE,
            repo_config=head_cfg,
        )
        self.assertTrue(res_tm.committed, res_tm.discard_details)
        self.assertEqual(res_tm.bundle.manifest.base_commit, c1)
        self.assertEqual(res_tm.bundle.manifest.mode, GenerationMode.TIMEMACHINE)

        # 3. Mode: RULEMIXER
        res_rm = wf1.run(
            task_id="click-rulemixer-1",
            mode=GenerationMode.RULEMIXER,
            repo_config=click_cfg,
        )
        self.assertTrue(res_rm.committed, res_rm.discard_details)
        self.assertEqual(res_rm.bundle.manifest.mode, GenerationMode.RULEMIXER)
        self.assertIn("validate_cli_rules_0", res_rm.bundle.gold_patch)

    def test_workflow2_timeout_outcome_and_failure_taxonomy(self) -> None:
        repo_cfg, patches = create_sample_git_repo(self.tmp_dir)
        store = TaskBundleStore(self.tmp_dir / "tasks", lock_readonly=True)
        runner = LocalSubprocessRunner()
        wf1 = TaskGenerationWorkflow(store=store, runner=runner)
        gen_res = wf1.run(
            task_id="timeout-task",
            mode=GenerationMode.ABLATION,
            repo_config=repo_cfg,
            candidate=CandidatePatches(
                base_patch=patches["base_patch"],
                gold_patch=patches["gold_patch"],
                test_patch=patches["test_patch"],
                raw_problem_statement="Fix division by zero.",
            ),
        )
        self.assertTrue(gen_res.committed, gen_res.discard_details)

        class _TimeoutRunner:
            def run_steps(self, *, repo_config, patches, commands, timeout_seconds=300):
                return [
                    CommandResult(
                        exit_code=124,
                        stderr="Timed out after 30s",
                        duration_seconds=30.0,
                        timed_out=True,
                    )
                ]

        llm = MockLLMProvider(
            name="mock-model",
            responses=[f"```diff\n{patches['gold_patch']}```\n"],
        )
        wf2 = ModelEvaluationWorkflow(
            store=store,
            llm_provider=llm,
            runner=_TimeoutRunner(),
            config=EvaluationConfig(logs_dir=str(self.tmp_dir / "logs")),
        )
        res = wf2.evaluate(task_id="timeout-task", run_id="run-timeout")
        self.assertEqual(res.record.outcome, EvaluationOutcome.TIMEOUT)
        self.assertEqual(res.record.failure_taxonomy, FailureTaxonomy.TIMEOUT.value)
        self.assertFalse(res.record.passed_feature_tests)
        self.assertFalse(res.record.passed_regression_tests)

    def test_rule_mixer_16_distinct_click_tasks_with_hypothesis_and_base_assertions(self) -> None:
        click_cfg, _ = _create_click_like_git_repo(self.tmp_dir)
        seen_impls: set[str] = set()
        seen_tests: set[str] = set()
        for seed in range(16):
            gen = RuleMixerCandidateGenerator(seed=seed)
            cand = gen.generate_candidate(
                mode=GenerationMode.RULEMIXER, repo_config=click_cfg
            )
            self.assertTrue(cand.base_patch.strip())
            self.assertIn("from hypothesis import given", cand.test_patch)
            self.assertIn("@given(", cand.test_patch)
            seen_impls.add(cand.gold_patch)
            seen_tests.add(cand.test_patch)

        self.assertEqual(len(seen_impls), 16)
        self.assertEqual(len(seen_tests), 16)

    def test_member2_task_json_handoff_preserves_prompt_and_recorded_base_commit(self) -> None:
        import json

        click_cfg, c1 = _create_click_like_git_repo(self.tmp_dir)
        # Deliberately pass HEAD in repo_config to prove run_from_task_json uses task.json's recorded c1!
        head_cfg = replace(click_cfg, base_commit="HEAD")

        # Build a Member 2 style task.json pinned to c1 with an explicit original problem_statement
        calc_repo_cfg, patches = create_sample_git_repo(self.tmp_dir)
        original_prompt = "Restore the exact division-by-zero ValueError behavior."
        m2_task = {
            "task_id": "m2-handoff-task",
            "repo_name": "sample-calc",
            "base_commit": calc_repo_cfg.base_commit,
            "mode": "ablation",
            "category": "error_handling_edge_cases",
            "difficulty": "medium",
            "problem_statement": original_prompt,
            "leaked_symbols_removed": [],
            "target_files": ["src/calculator.py"],
            "base_patch": patches["base_patch"],
            "gold_patch": patches["gold_patch"],
            "test_patch": patches["test_patch"],
            "verification": None,
        }
        task_json_path = self.tmp_dir / "task.json"
        task_json_path.write_text(json.dumps(m2_task), encoding="utf-8")

        store = TaskBundleStore(self.tmp_dir / "handoff_tasks", lock_readonly=True)
        wf1 = TaskGenerationWorkflow(store=store, runner=LocalSubprocessRunner())
        # Supply a different base_commit in repo_config; handoff must override with task.json's base_commit
        wrong_commit_cfg = replace(calc_repo_cfg, base_commit="0000000000000000000000000000000000000000")
        res = wf1.run_from_task_json(
            task_json_path=task_json_path,
            repo_config=wrong_commit_cfg,
        )
        self.assertTrue(res.committed, res.discard_details)
        self.assertEqual(res.bundle.manifest.base_commit, calc_repo_cfg.base_commit)
        self.assertEqual(res.bundle.problem_statement, original_prompt)

    def test_zod_rule_mixer_generates_typescript_and_jest_failing_base_passing_gold(self) -> None:
        zod_repo = self.tmp_dir / "zod_repo"
        (zod_repo / "src" / "__tests__").mkdir(parents=True)
        (zod_repo / "package.json").write_text('{"name": "zod-mini"}\n', encoding="utf-8")
        shim_js = (
            "import fs from 'node:fs';\n"
            "import vm from 'node:vm';\n"
            "import assert from 'node:assert/strict';\n"
            "import { stripTypeScriptTypes } from 'node:module';\n"
            "const implTs = fs.readFileSync('src/ruleConstraints_0.ts', 'utf8');\n"
            "const testTs = fs.readFileSync('src/__tests__/ruleConstraints_0.test.ts', 'utf8');\n"
            "const implJs = stripTypeScriptTypes(implTs).replace(/export /g, '');\n"
            "const testJs = stripTypeScriptTypes(testTs).replace(/^import .*?;\\r?\\n/m, '');\n"
            "const tests = [];\n"
            "const describe = (_n, fn) => fn();\n"
            "const test = (n, fn) => tests.push([n, fn]);\n"
            "const expect = (v) => ({\n"
            "  toBe: (e) => assert.strictEqual(v, e),\n"
            "  toEqual: (e) => assert.deepStrictEqual(v, e),\n"
            "  toThrow: () => assert.throws(v),\n"
            "});\n"
            "const ctx = vm.createContext({ describe, test, expect, Number, Boolean, Error });\n"
            "vm.runInContext(implJs + '\\n' + testJs, ctx);\n"
            "for (const [_n, fn] of tests) {\n"
            "  try { fn(); } catch (error) {\n"
            "    console.error('__E2E_GRADING_ASSERTION__ src/__tests__/ruleConstraints_0.test.ts::' + _n);\n"
            "    throw error;\n"
            "  }\n"
            "}\n"
        )
        (zod_repo / "run_jest_shim.mjs").write_text(shim_js, encoding="utf-8")
        subprocess.run(["git", "init", "--quiet"], cwd=str(zod_repo), check=True)
        subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(zod_repo), check=True)
        subprocess.run(["git", "config", "user.name", "Dev"], cwd=str(zod_repo), check=True)
        subprocess.run(["git", "add", "."], cwd=str(zod_repo), check=True)
        subprocess.run(["git", "commit", "--quiet", "-m", "init zod"], cwd=str(zod_repo), check=True)

        jest_node_runner = "node run_jest_shim.mjs"

        zod_cfg = replace(
            RepoConfig.from_preset("colinhacks/zod", repo_path=str(zod_repo)),
            test_cmd=jest_node_runner,
            full_suite_cmd=jest_node_runner,
            mutmut_cmd_template="echo Killed: 9 && echo Survived: 1",
            mutmut_results_cmd="echo Killed: 9 && echo Survived: 1",
        )
        gen = RuleMixerCandidateGenerator(seed=0)
        cand = gen.generate_candidate(mode=GenerationMode.RULEMIXER, repo_config=zod_cfg)

        self.assertIn(".ts", cand.base_patch)
        self.assertIn(".test.ts", cand.test_patch)
        self.assertNotIn(".py", cand.gold_patch)
        self.assertIn("describe(", cand.test_patch)
        self.assertIn("expect(", cand.test_patch)

        store = TaskBundleStore(self.tmp_dir / "zod_tasks", lock_readonly=True)
        wf1 = TaskGenerationWorkflow(
            store=store,
            runner=LocalSubprocessRunner(),
        )
        res = wf1.run(
            task_id="zod-rulemixer-0",
            mode=GenerationMode.RULEMIXER,
            repo_config=zod_cfg,
            candidate=cand,
        )
        self.assertTrue(res.committed, res.discard_details)
        self.assertTrue(res.bundle.verification.gate_1_base_fails)
        self.assertTrue(res.bundle.verification.gate_2_gold_passes)
        self.assertTrue(res.bundle.verification.gate_3_regression_passes)


if __name__ == "__main__":
    unittest.main()
