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
        '    return name.strip().lstrip("-").replace("_", "-")\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_parser.py").write_text(
        "import unittest\n"
        "from src.click.parser import normalize_flag\n\n"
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
        test_cmd="python -m unittest discover -s tests",
        full_suite_cmd="python -m unittest discover -s tests",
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
        self.assertIn("validate_cli_constraints", res_rm.bundle.gold_patch)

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


if __name__ == "__main__":
    unittest.main()
