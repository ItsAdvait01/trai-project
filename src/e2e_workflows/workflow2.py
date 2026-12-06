"""Workflow 2: AI Model Evaluation Flow.

Pipeline:
  [Load Verified TaskBundle]
    -> [Mount Base Repo (base_commit + base.patch) in Read-Only Context]
    -> [Prompt Target AI Model with problem_statement + Repo File Tree]
    -> [Extract Unified Diff from Model Response] --(Malformed)--> Log: PATCH_ERROR
    -> [Apply AI Diff in Fresh Docker Container]
         ├──> Run test.patch --------> (Fail) --> Log: FEATURE_FAIL
         └──> Run Full Test Suite ---> (Fail) --> Log: REGRESSION_FAIL
                                         └──> (Pass) --> Log: VERIFIED_PASS
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from e2e_workflows.bundle import TaskBundleStore
from e2e_workflows.llm import LLMProvider
from e2e_workflows.models import (
    EvaluationOutcome,
    EvaluationRecord,
    FailureTaxonomy,
    RepoConfig,
    TaskBundle,
    Workflow2Result,
)
from e2e_workflows.patches import DiffExtractor
from e2e_workflows.repo_context import RepoContextBuilder
from e2e_workflows.runners import ExecutionRunner, LocalSubprocessRunner


@dataclass
class EvaluationConfig:
    """Configuration for Workflow 2 model evaluation."""

    model_name: str | None = None
    temperature: float = 0.0
    timeout_seconds: int = 300
    include_file_snippets: bool = True
    max_context_files: int = 20
    max_chars_per_file: int = 4000
    logs_dir: str = "eval_logs"
    repo_path_override: str | None = None
    verify_bundle_integrity: bool = True


class ModelEvaluationWorkflow:
    """Orchestrates Workflow 2: AI Model Evaluation Flow."""

    SYSTEM_PROMPT = (
        "You are an autonomous software engineer solving a repository issue. "
        "Output ONLY a valid unified diff (inside a ```diff code block) that applies cleanly "
        "to the base repository. Do NOT include test files unless explicitly asked."
    )

    def __init__(
        self,
        *,
        store: TaskBundleStore,
        llm_provider: LLMProvider,
        runner: ExecutionRunner | None = None,
        context_builder: RepoContextBuilder | None = None,
        config: EvaluationConfig | None = None,
    ) -> None:
        self.store = store
        self.llm_provider = llm_provider
        self.runner = runner or LocalSubprocessRunner()
        self.context_builder = context_builder or RepoContextBuilder()
        self.config = config or EvaluationConfig()

    def evaluate(
        self,
        *,
        task_id: str,
        run_id: str | None = None,
        model_name: str | None = None,
    ) -> Workflow2Result:
        """Evaluate the target AI model on a verified TaskBundle."""
        start = time.monotonic()
        effective_run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        effective_model = model_name or self.config.model_name or self.llm_provider.name

        # Step 1: Load Verified TaskBundle
        bundle = self.store.load(
            task_id, verify_integrity=self.config.verify_bundle_integrity
        )
        repo_config = self._repo_config_from_bundle(bundle)

        # Step 2: Mount Base Repo (base_commit + base.patch) in Read-Only Context
        with self.context_builder.mount_readonly(
            bundle, repo_path_override=self.config.repo_path_override
        ) as (ro_dir, file_tree):
            snippets: dict[str, str] = {}
            if self.config.include_file_snippets:
                snippets = self.context_builder.read_context_snippets(
                    ro_dir,
                    file_tree,
                    max_files=self.config.max_context_files,
                    max_chars_per_file=self.config.max_chars_per_file,
                )

        # Step 3: Prompt Target AI Model with problem_statement + Repo File Tree
        prompt = self.build_prompt(
            problem_statement=bundle.problem_statement,
            file_tree=file_tree,
            snippets=snippets,
        )
        raw_response = self.llm_provider.generate(
            prompt=prompt,
            model=model_name or self.config.model_name,
            system_prompt=self.SYSTEM_PROMPT,
            temperature=self.config.temperature,
        )

        # Step 4: Extract Unified Diff from Model Response -> (Malformed) -> PATCH_ERROR
        extracted_diff, validation = DiffExtractor.extract(raw_response)
        if extracted_diff is None or not validation.valid:
            record = EvaluationRecord(
                run_id=effective_run_id,
                task_id=task_id,
                model_name=effective_model,
                outcome=EvaluationOutcome.PATCH_ERROR,
                passed_feature_tests=False,
                passed_regression_tests=False,
                failure_taxonomy=FailureTaxonomy.INVALID_DIFF.value,
                raw_response=raw_response,
                details=f"Malformed or missing unified diff: {validation.reason}",
                duration_seconds=time.monotonic() - start,
            )
            log_path = self._write_log(record)
            return Workflow2Result(
                record=record,
                log_path=str(log_path),
                prompt_used=prompt,
                repo_file_tree=file_tree,
            )

        # Step 5: Apply AI Diff in Fresh Docker Container
        cmd_results = self.runner.run_steps(
            repo_config=repo_config,
            patches=[
                ("base", bundle.base_patch),
                ("ai", extracted_diff),
                ("test", bundle.test_patch),
            ],
            commands=[repo_config.test_cmd, repo_config.full_suite_cmd],
            timeout_seconds=self.config.timeout_seconds,
        )

        first = cmd_results[0]
        if first.timed_out:
            record = EvaluationRecord(
                run_id=effective_run_id,
                task_id=task_id,
                model_name=effective_model,
                outcome=EvaluationOutcome.TIMEOUT,
                passed_feature_tests=False,
                passed_regression_tests=False,
                failure_taxonomy=FailureTaxonomy.TIMEOUT.value,
                extracted_diff=extracted_diff,
                raw_response=raw_response,
                details=first.stderr or "Task verification timed out inside container.",
                test_exit_code=first.exit_code,
                duration_seconds=time.monotonic() - start,
                stdout=first.stdout,
                stderr=first.stderr,
            )
            log_path = self._write_log(record)
            return Workflow2Result(
                record=record,
                log_path=str(log_path),
                prompt_used=prompt,
                repo_file_tree=file_tree,
            )

        if first.patch_apply_failed:
            record = EvaluationRecord(
                run_id=effective_run_id,
                task_id=task_id,
                model_name=effective_model,
                outcome=EvaluationOutcome.PATCH_ERROR,
                passed_feature_tests=False,
                passed_regression_tests=False,
                failure_taxonomy=FailureTaxonomy.INVALID_DIFF.value,
                extracted_diff=extracted_diff,
                raw_response=raw_response,
                details=first.stderr or "Patch failed to apply cleanly inside fresh container.",
                duration_seconds=time.monotonic() - start,
                stdout=first.stdout,
                stderr=first.stderr,
            )
            log_path = self._write_log(record)
            return Workflow2Result(
                record=record,
                log_path=str(log_path),
                prompt_used=prompt,
                repo_file_tree=file_tree,
            )

        # Step 6: Run test.patch -> (Fail) -> Log: FEATURE_FAIL
        if first.exit_code != 0:
            record = EvaluationRecord(
                run_id=effective_run_id,
                task_id=task_id,
                model_name=effective_model,
                outcome=EvaluationOutcome.FEATURE_FAIL,
                passed_feature_tests=False,
                passed_regression_tests=False,
                failure_taxonomy=FailureTaxonomy.HAPPY_PATH_ONLY.value,
                extracted_diff=extracted_diff,
                raw_response=raw_response,
                details="AI patch failed task verification tests (test.patch).",
                test_exit_code=first.exit_code,
                duration_seconds=time.monotonic() - start,
                stdout=first.stdout,
                stderr=first.stderr,
            )
            log_path = self._write_log(record)
            return Workflow2Result(
                record=record,
                log_path=str(log_path),
                prompt_used=prompt,
                repo_file_tree=file_tree,
            )

        # Step 7: Run Full Test Suite -> (Fail) -> Log: REGRESSION_FAIL
        if len(cmd_results) < 2 or cmd_results[1].timed_out:
            second = cmd_results[1] if len(cmd_results) >= 2 else first
            if len(cmd_results) >= 2 and cmd_results[1].timed_out:
                record = EvaluationRecord(
                    run_id=effective_run_id,
                    task_id=task_id,
                    model_name=effective_model,
                    outcome=EvaluationOutcome.TIMEOUT,
                    passed_feature_tests=True,
                    passed_regression_tests=False,
                    failure_taxonomy=FailureTaxonomy.TIMEOUT.value,
                    extracted_diff=extracted_diff,
                    raw_response=raw_response,
                    details=second.stderr or "Full regression suite timed out.",
                    test_exit_code=first.exit_code,
                    full_suite_exit_code=second.exit_code,
                    duration_seconds=time.monotonic() - start,
                    stdout=second.stdout,
                    stderr=second.stderr,
                )
                log_path = self._write_log(record)
                return Workflow2Result(
                    record=record,
                    log_path=str(log_path),
                    prompt_used=prompt,
                    repo_file_tree=file_tree,
                )

        if len(cmd_results) < 2 or cmd_results[1].exit_code != 0:
            second = cmd_results[1] if len(cmd_results) >= 2 else first
            record = EvaluationRecord(
                run_id=effective_run_id,
                task_id=task_id,
                model_name=effective_model,
                outcome=EvaluationOutcome.REGRESSION_FAIL,
                passed_feature_tests=True,
                passed_regression_tests=False,
                failure_taxonomy=FailureTaxonomy.REGRESSION_BREAK.value,
                extracted_diff=extracted_diff,
                raw_response=raw_response,
                details="AI patch passed test.patch but failed the full regression test suite.",
                test_exit_code=first.exit_code,
                full_suite_exit_code=second.exit_code,
                duration_seconds=time.monotonic() - start,
                stdout=second.stdout,
                stderr=second.stderr,
            )
            log_path = self._write_log(record)
            return Workflow2Result(
                record=record,
                log_path=str(log_path),
                prompt_used=prompt,
                repo_file_tree=file_tree,
            )

        # Step 8: Pass -> Log: VERIFIED_PASS
        second = cmd_results[1]
        record = EvaluationRecord(
            run_id=effective_run_id,
            task_id=task_id,
            model_name=effective_model,
            outcome=EvaluationOutcome.VERIFIED_PASS,
            passed_feature_tests=True,
            passed_regression_tests=True,
            failure_taxonomy=None,
            extracted_diff=extracted_diff,
            raw_response=raw_response,
            details="AI patch passed test.patch and full test suite.",
            test_exit_code=first.exit_code,
            full_suite_exit_code=second.exit_code,
            duration_seconds=time.monotonic() - start,
            stdout=second.stdout,
            stderr=second.stderr,
        )
        log_path = self._write_log(record)
        return Workflow2Result(
            record=record,
            log_path=str(log_path),
            prompt_used=prompt,
            repo_file_tree=file_tree,
        )

    def _repo_config_from_bundle(self, bundle: TaskBundle) -> RepoConfig:
        repo_path = self.config.repo_path_override or bundle.manifest.repo_path
        return RepoConfig(
            repo_id=bundle.manifest.repo_id,
            repo_path=repo_path,
            base_commit=bundle.manifest.base_commit,
            docker_image=bundle.manifest.docker_image,
            test_cmd=bundle.manifest.test_cmd,
            full_suite_cmd=bundle.manifest.full_suite_cmd,
            source_roots=bundle.manifest.source_roots,
        )

    @staticmethod
    def build_prompt(
        *,
        problem_statement: str,
        file_tree: list[str],
        snippets: dict[str, str],
    ) -> str:
        tree_block = "\n".join(f"- {path}" for path in file_tree) or "(empty)"
        parts = [
            "## Problem Statement\n",
            problem_statement.strip(),
            "\n\n## Repository File Tree (Read-Only Base Context)\n",
            tree_block,
        ]
        if snippets:
            parts.append("\n\n## File Contents\n")
            for rel, content in snippets.items():
                parts.append(f"### {rel}\n```\n{content}\n```\n")
        parts.append(
            "\n## Instructions\n"
            "Produce a unified diff inside a ```diff fenced block that resolves the problem statement."
        )
        return "\n".join(parts)

    def _write_log(self, record: EvaluationRecord) -> Path:
        logs_dir = Path(self.config.logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_file = logs_dir / f"{record.run_id}.jsonl"
        with log_file.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")
        return log_file
