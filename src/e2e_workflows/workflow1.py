"""Workflow 1: Task Generation & Verification Flow.

Pipeline:
  [Select Mode & Repo]
    -> [Generate Candidate] -> (base.patch, gold.patch, test.patch)
    -> [Synthesize & Scrub Spec] -> Check zero private symbol leakage
    -> [Docker Gate 1: Base + test.patch] -> Must FAIL (else Discard: Trivial/Broken Test)
    -> [Docker Gate 2: Gold + test.patch] -> Must PASS (else Discard: Unsolvable Task)
    -> [Docker Gate 3: Gold + Full Suite] -> Must PASS (else Discard: Breaks Existing Code)
    -> [Gate 4: mutmut Audit >= 80%] -> Harden Tests or Discard
    -> [Commit Immutable TaskBundle to tasks/<id>/]
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from e2e_workflows.bundle import TaskBundleStore
from e2e_workflows.generators import TriModeCandidateGenerator
from e2e_workflows.leakage import LeakageChecker, SpecSynthesizer
from e2e_workflows.llm import LLMProvider
from e2e_workflows.models import (
    AuditReport,
    CandidatePatches,
    DiscardReason,
    GateResult,
    GenerationMode,
    MutmutReport,
    RepoConfig,
    Workflow1Result,
)
from e2e_workflows.patches import PatchValidator, normalize_patch
from e2e_workflows.runners import CommandResult, ExecutionRunner, LocalSubprocessRunner, MutmutRunner


def _base_failure_reason(result: CommandResult, test_patch: str) -> tuple[bool, str]:
    """Require runner evidence of a failed grading test before admitting a candidate."""
    if result.patch_apply_failed:
        return False, "Patch application failed before grading."
    if result.timed_out:
        return False, "The base test run timed out."
    if result.exit_code == 0:
        return False, "The grading tests passed on the base."
    if result.exit_code != 1:
        return False, f"The test runner exited with status {result.exit_code}."

    output = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout + "\n" + result.stderr)
    if re.search(r"(?m)^(?:ERROR (?:at |collecting |\S+::)|.*Test suite failed to run|"
                 r"(?:E\s+)?(?:ModuleNotFoundError|ImportError|SyntaxError):|"
                 r"(?:ERROR|FAIL): (?:setUp|tearDown)|.*unittest\.loader\._FailedTest)", output):
        return False, "The base run reported a setup, import, or collection error."

    paths = PatchValidator.validate(test_patch).touched_files
    for path in paths:
        escaped = re.escape(path)
        # Pytest reports a node ID for a test failure, unlike fixture/collection errors.
        if re.search(rf"(?m)^FAILED {escaped}::", output):
            return True, f"A grading test failed in {path}."
        # A lightweight Jest-compatible harness may omit Jest's usual summary
        # and source stack. Accept this marker only when it is emitted from a
        # registered grading-test callback.
        if re.search(rf"(?m)^__E2E_GRADING_ASSERTION__\s+{escaped}::", output):
            return True, f"A grading assertion failed in {path}."
        # unittest labels unexpected exceptions in the test body as ERROR too.
        if (re.search(r"(?m)^(?:FAIL|ERROR): test", output)
                and re.search(rf'File "(?:[^"\n]*/)?{escaped}", line \d+, in test', output)):
            return True, f"A grading test failed in {path}."
        # Jest prints the assertion stack on stderr and a separate failed-test count.
        if (re.search(r"(?m)^Tests:\s+.*?\b[1-9]\d* failed", output)
                and re.search(rf"(?m)^\s+at .*[( ](?:[^()\n]*/)?{escaped}:\d+:\d+", output)
                and re.search(r"(?m)^\s+expect\(received\)", output)):
            return True, f"A grading assertion failed in {path}."
    return False, "No executed failing test from the grading patch was identified."


class CandidateGenerator(Protocol):
    """Generates `(base.patch, gold.patch, test.patch)` for a mode & repo."""

    def generate_candidate(
        self, *, mode: TaskMode, repo_config: RepoConfig
    ) -> CandidatePatches: ...


class TestHardener(Protocol):
    """Hardens `test.patch` when Gate 4 mutation score falls below threshold."""

    def harden_tests(
        self,
        *,
        candidate: CandidatePatches,
        mutmut_report: MutmutReport,
        problem_statement: str,
        attempt: int,
    ) -> str: ...


class StaticCandidateGenerator:
    """Returns a pre-built CandidatePatches object (useful for pipelines & tests)."""

    def __init__(self, candidate: CandidatePatches) -> None:
        self._candidate = candidate

    def generate_candidate(
        self, *, mode: TaskMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        return self._candidate


class LLMCandidateGenerator:
    """Uses an LLMProvider to generate candidate patches from repo context."""

    def __init__(
        self,
        llm_provider: LLMProvider,
        *,
        model_name: str | None = None,
        max_context_files: int = 25,
    ) -> None:
        self.llm_provider = llm_provider
        self.model_name = model_name
        self.max_context_files = max_context_files

    def generate_candidate(
        self, *, mode: TaskMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        file_snippets = self._read_repo_summary(repo_config)
        prompt = (
            "Generate a benchmark task candidate as JSON with keys:\n"
            '  "base_patch" (string, unified diff or ""),\n'
            '  "gold_patch" (string, unified diff),\n'
            '  "test_patch" (string, unified diff),\n'
            '  "candidate_summary" (string),\n'
            '  "raw_problem_statement" (string).\n'
            f"Mode: {mode.value}\n"
            f"Repo ID: {repo_config.repo_id}\n"
            f"Base Commit: {repo_config.base_commit}\n"
            "Repository Context:\n"
            f"{file_snippets}\n"
            "Return ONLY valid JSON."
        )
        raw = self.llm_provider.generate(prompt=prompt, model=self.model_name)
        data = self._parse_json_response(raw)
        return CandidatePatches(
            base_patch=data.get("base_patch", ""),
            gold_patch=data.get("gold_patch", ""),
            test_patch=data.get("test_patch", ""),
            candidate_summary=data.get("candidate_summary", ""),
            raw_problem_statement=data.get("raw_problem_statement", ""),
            forbidden_symbols=tuple(data.get("forbidden_symbols", ())),
        )

    def _read_repo_summary(self, repo_config: RepoConfig) -> str:
        root = Path(repo_config.repo_path)
        if not root.exists():
            return "(repository path unavailable)"
        excluded = set(repo_config.excluded_tree_dirs)
        chunks: list[str] = []
        count = 0
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if any(part in excluded for part in path.parts):
                continue
            rel = path.relative_to(root).as_posix()
            try:
                content = path.read_text(encoding="utf-8", errors="replace")[:2000]
            except OSError:
                continue
            chunks.append(f"--- {rel} ---\n{content}")
            count += 1
            if count >= self.max_context_files:
                break
        return "\n\n".join(chunks)

    @staticmethod
    def _parse_json_response(raw: str) -> dict:
        stripped = raw.strip()
        fence = re.search(r"```(?:json)?\s*\n(.*?)```", stripped, re.DOTALL | re.IGNORECASE)
        if fence:
            stripped = fence.group(1).strip()
        return json.loads(stripped)


class LLMTestHardener:
    """Uses an LLMProvider to strengthen `test.patch` against surviving mutants."""

    def __init__(self, llm_provider: LLMProvider, *, model_name: str | None = None) -> None:
        self.llm_provider = llm_provider
        self.model_name = model_name

    def harden_tests(
        self,
        *,
        candidate: CandidatePatches,
        mutmut_report: MutmutReport,
        problem_statement: str,
        attempt: int,
    ) -> str:
        survivors = "\n".join(f"- {m}" for m in mutmut_report.surviving_mutants) or "(not listed)"
        prompt = (
            f"Hardening attempt #{attempt}.\n"
            f"Mutation score was {mutmut_report.score:.2%} (threshold {mutmut_report.threshold:.0%}).\n"
            f"Killed: {mutmut_report.killed}, Survived: {mutmut_report.survived}\n"
            f"Surviving mutants:\n{survivors}\n\n"
            f"Current gold.patch:\n{candidate.gold_patch}\n\n"
            f"Current test.patch:\n{candidate.test_patch}\n\n"
            "Return an improved unified diff for `test.patch` that kills the surviving mutants "
            "while still failing on base and passing on gold."
        )
        raw = self.llm_provider.generate(prompt=prompt, model=self.model_name)
        fence = re.search(r"```(?:diff|patch)?\s*\n(.*?)```", raw, re.DOTALL | re.IGNORECASE)
        if fence:
            return fence.group(1)
        return raw


@dataclass
class TaskGenerationConfig:
    """Configuration thresholds and budgets for Workflow 1."""

    mutation_threshold: float = 0.80
    max_harden_attempts: int = 2
    max_spec_retries: int = 2
    gate_timeout_seconds: int = 300
    mutmut_timeout_seconds: int = 600
    extra_forbidden_symbols: tuple[str, ...] = ()


class TaskGenerationWorkflow:
    """Orchestrates Workflow 1: Task Generation & Verification Flow."""

    def __init__(
        self,
        *,
        store: TaskBundleStore,
        runner: ExecutionRunner | None = None,
        candidate_generator: CandidateGenerator | None = None,
        spec_synthesizer: SpecSynthesizer | None = None,
        leakage_checker: LeakageChecker | None = None,
        mutmut_runner: MutmutRunner | None = None,
        test_hardener: TestHardener | None = None,
        config: TaskGenerationConfig | None = None,
    ) -> None:
        self.store = store
        self.runner = runner or LocalSubprocessRunner()
        self.candidate_generator = candidate_generator
        self.leakage_checker = leakage_checker or LeakageChecker()
        self.spec_synthesizer = spec_synthesizer or SpecSynthesizer(
            leakage_checker=self.leakage_checker
        )
        self.mutmut_runner = mutmut_runner or MutmutRunner()
        self.test_hardener = test_hardener
        self.config = config or TaskGenerationConfig()

    def run(
        self,
        *,
        task_id: str,
        mode: GenerationMode,
        repo_config: RepoConfig,
        candidate: CandidatePatches | None = None,
    ) -> Workflow1Result:
        """Execute Workflow 1 end-to-end for a candidate task."""
        # Step 1: Select Mode & Repo (and guard immutability up front)
        if self.store.exists(task_id):
            raise ValueError(
                f"Task {task_id!r} already exists in {self.store.root_dir}; bundles are immutable."
            )

        # Step 2: Generate Candidate -> (base.patch, gold.patch, test.patch)
        active_candidate = candidate
        if active_candidate is None:
            generator = self.candidate_generator or TriModeCandidateGenerator()
            active_candidate = generator.generate_candidate(
                mode=mode, repo_config=repo_config
            )

        effective_repo_config = repo_config
        if active_candidate.base_commit_override:
            effective_repo_config = replace(
                repo_config, base_commit=active_candidate.base_commit_override
            )

        active_candidate = CandidatePatches(
            base_patch=normalize_patch(active_candidate.base_patch),
            gold_patch=normalize_patch(active_candidate.gold_patch),
            test_patch=normalize_patch(active_candidate.test_patch),
            candidate_summary=active_candidate.candidate_summary,
            raw_problem_statement=active_candidate.raw_problem_statement,
            forbidden_symbols=active_candidate.forbidden_symbols,
            base_commit_override=active_candidate.base_commit_override,
            category=active_candidate.category,
            difficulty=active_candidate.difficulty,
            preserve_problem_statement=active_candidate.preserve_problem_statement,
        )

        patch_err = self._validate_candidate_patches(active_candidate)
        if patch_err is not None:
            return Workflow1Result(
                committed=False,
                task_id=task_id,
                discard_reason=DiscardReason.INVALID_PATCH,
                discard_details=patch_err,
            )

        # Step 3: Synthesize & Scrub Spec -> Check zero private symbol leakage
        problem_statement, leakage_report = self._synthesize_and_verify_spec(
            mode=mode, candidate=active_candidate
        )
        if not leakage_report.passed:
            return Workflow1Result(
                committed=False,
                task_id=task_id,
                discard_reason=DiscardReason.LEAKAGE_DETECTED,
                discard_details=leakage_report.details,
                leakage_report=leakage_report,
            )

        # Steps 4-7: Docker Gates 1-3 + Gate 4 mutmut (with optional Harden Tests loop)
        harden_attempts = 0
        while True:
            gate_results: list[GateResult] = []

            # Docker Gate 1: Base + test.patch -> Must FAIL
            gate1 = self._run_gate1_base_plus_test(effective_repo_config, active_candidate)
            gate_results.append(gate1)
            if not gate1.passed:
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.GATE1_TRIVIAL_OR_BROKEN_TEST,
                    discard_details=gate1.reason,
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    harden_attempts=harden_attempts,
                )

            # Docker Gate 2: Gold + test.patch -> Must PASS
            gate2 = self._run_gate2_gold_plus_test(effective_repo_config, active_candidate)
            gate_results.append(gate2)
            if not gate2.passed:
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.GATE2_UNSOLVABLE_TASK,
                    discard_details=gate2.reason,
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    harden_attempts=harden_attempts,
                )

            # Docker Gate 3: Gold + Full Suite -> Must PASS
            gate3 = self._run_gate3_gold_full_suite(effective_repo_config, active_candidate)
            gate_results.append(gate3)
            if not gate3.passed:
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.GATE3_BREAKS_EXISTING_CODE,
                    discard_details=gate3.reason,
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    harden_attempts=harden_attempts,
                )

            # Gate 4: mutmut Audit >= 80%
            mutmut_report = self.mutmut_runner.run_audit(
                runner=self.runner,
                repo_config=effective_repo_config,
                base_patch=active_candidate.base_patch,
                gold_patch=active_candidate.gold_patch,
                test_patch=active_candidate.test_patch,
                threshold=self.config.mutation_threshold,
                timeout_seconds=self.config.mutmut_timeout_seconds,
            )

            if mutmut_report.passed:
                break

            # Strong Tests? (No) -> Harden Tests or Discard
            if (
                self.test_hardener is None
                or harden_attempts >= self.config.max_harden_attempts
            ):
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.GATE4_WEAK_TESTS,
                    discard_details=(
                        f"Mutation score {mutmut_report.score:.2%} is below threshold "
                        f"{self.config.mutation_threshold:.0%} "
                        f"(killed={mutmut_report.killed}, survived={mutmut_report.survived})."
                    ),
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    mutmut_report=mutmut_report,
                    harden_attempts=harden_attempts,
                )

            harden_attempts += 1
            hardened_test_patch = normalize_patch(
                self.test_hardener.harden_tests(
                    candidate=active_candidate,
                    mutmut_report=mutmut_report,
                    problem_statement=problem_statement,
                    attempt=harden_attempts,
                )
            )
            test_check = PatchValidator.validate(hardened_test_patch, allow_empty=False)
            if not test_check.valid:
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.GATE4_WEAK_TESTS,
                    discard_details=(
                        f"Hardened test.patch was invalid on attempt {harden_attempts}: "
                        f"{test_check.reason}"
                    ),
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    mutmut_report=mutmut_report,
                    harden_attempts=harden_attempts,
                )

            active_candidate = CandidatePatches(
                base_patch=active_candidate.base_patch,
                gold_patch=active_candidate.gold_patch,
                test_patch=hardened_test_patch,
                candidate_summary=active_candidate.candidate_summary,
                raw_problem_statement=problem_statement,
                forbidden_symbols=active_candidate.forbidden_symbols,
                base_commit_override=active_candidate.base_commit_override,
                category=active_candidate.category,
                difficulty=active_candidate.difficulty,
            )
            # Re-verify zero leakage after test hardening
            problem_statement, leakage_report = self._synthesize_and_verify_spec(
                mode=mode, candidate=active_candidate
            )
            if not leakage_report.passed:
                return Workflow1Result(
                    committed=False,
                    task_id=task_id,
                    discard_reason=DiscardReason.LEAKAGE_DETECTED,
                    discard_details=leakage_report.details,
                    leakage_report=leakage_report,
                    gate_results=gate_results,
                    mutmut_report=mutmut_report,
                    harden_attempts=harden_attempts,
                )

        # Step 8: Commit Immutable TaskBundle to tasks/<id>/
        audit_report = AuditReport(
            leakage=leakage_report,
            gate1_base_plus_test=gate1,
            gate2_gold_plus_test=gate2,
            gate3_gold_full_suite=gate3,
            gate4_mutmut=mutmut_report,
            harden_attempts=harden_attempts,
        )
        bundle = self.store.commit(
            task_id=task_id,
            mode=mode,
            repo_id=effective_repo_config.repo_id,
            repo_path=effective_repo_config.repo_path,
            repo_url=effective_repo_config.repo_url,
            base_commit=effective_repo_config.base_commit,
            category=active_candidate.category,
            difficulty=active_candidate.difficulty,
            docker_image=effective_repo_config.docker_image,
            test_cmd=effective_repo_config.test_cmd,
            full_suite_cmd=effective_repo_config.full_suite_cmd,
            source_roots=effective_repo_config.source_roots,
            problem_statement=problem_statement,
            base_patch=active_candidate.base_patch,
            gold_patch=active_candidate.gold_patch,
            test_patch=active_candidate.test_patch,
            audit_report=audit_report,
        )
        return Workflow1Result(
            committed=True,
            task_id=task_id,
            bundle=bundle,
            bundle_path=bundle.bundle_dir,
            leakage_report=leakage_report,
            gate_results=gate_results,
            mutmut_report=mutmut_report,
            harden_attempts=harden_attempts,
        )

    def run_from_task_json(
        self,
        *,
        task_json_path: str | Path,
        repo_config: RepoConfig,
        task_id_override: str | None = None,
    ) -> Workflow1Result:
        """Verify and commit an existing Member 2 `task.json` bundle using its recorded `base_commit` and `problem_statement`."""
        loaded = TaskBundleStore.load_member2_task(task_json_path)
        task_id = task_id_override or str(loaded["task_id"])
        mode = loaded["mode"]
        candidate: CandidatePatches = loaded["candidate"]  # type: ignore[assignment]
        effective_cfg = replace(repo_config, base_commit=str(loaded["base_commit"]))
        return self.run(
            task_id=task_id,
            mode=mode,  # type: ignore[arg-type]
            repo_config=effective_cfg,
            candidate=candidate,
        )

    @staticmethod
    def _validate_candidate_patches(candidate: CandidatePatches) -> str | None:
        base_res = PatchValidator.validate(candidate.base_patch, allow_empty=True)
        if not base_res.valid:
            return f"Invalid base.patch: {base_res.reason}"
        gold_res = PatchValidator.validate(candidate.gold_patch, allow_empty=False)
        if not gold_res.valid:
            return f"Invalid gold.patch: {gold_res.reason}"
        test_res = PatchValidator.validate(candidate.test_patch, allow_empty=False)
        if not test_res.valid:
            return f"Invalid test.patch: {test_res.reason}"
        return None

    def _synthesize_and_verify_spec(
        self, *, mode: TaskMode, candidate: CandidatePatches
    ):
        attempts = max(1, self.config.max_spec_retries)
        problem_statement = ""
        report = None
        for _ in range(attempts):
            problem_statement, report = self.spec_synthesizer.synthesize_and_scrub(
                mode=mode,
                candidate=candidate,
                extra_forbidden=self.config.extra_forbidden_symbols,
            )
            if report.passed:
                return problem_statement, report
        assert report is not None
        return problem_statement, report

    def _run_gate1_base_plus_test(
        self, repo_config: RepoConfig, candidate: CandidatePatches
    ) -> GateResult:
        results = self.runner.run_steps(
            repo_config=repo_config,
            patches=[("base", candidate.base_patch), ("test", candidate.test_patch)],
            commands=[repo_config.test_cmd],
            timeout_seconds=self.config.gate_timeout_seconds,
        )
        res = results[0]
        passed, reason = _base_failure_reason(res, candidate.test_patch)
        return GateResult(
            gate_name="gate1_base_plus_test",
            passed=passed,
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_seconds=res.duration_seconds,
            reason=reason,
        )

    def _run_gate2_gold_plus_test(
        self, repo_config: RepoConfig, candidate: CandidatePatches
    ) -> GateResult:
        results = self.runner.run_steps(
            repo_config=repo_config,
            patches=[
                ("base", candidate.base_patch),
                ("gold", candidate.gold_patch),
                ("test", candidate.test_patch),
            ],
            commands=[repo_config.test_cmd],
            timeout_seconds=self.config.gate_timeout_seconds,
        )
        res = results[0]
        passed = (not res.patch_apply_failed) and (res.exit_code == 0)
        return GateResult(
            gate_name="gate2_gold_plus_test",
            passed=passed,
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_seconds=res.duration_seconds,
            reason=(
                "Gate 2 passed: gold.patch passes test.patch."
                if passed
                else "Unsolvable task: gold.patch failed to pass test.patch."
            ),
        )

    def _run_gate3_gold_full_suite(
        self, repo_config: RepoConfig, candidate: CandidatePatches
    ) -> GateResult:
        results = self.runner.run_steps(
            repo_config=repo_config,
            patches=[
                ("base", candidate.base_patch),
                ("gold", candidate.gold_patch),
                ("test", candidate.test_patch),
            ],
            commands=[repo_config.full_suite_cmd],
            timeout_seconds=self.config.gate_timeout_seconds,
        )
        res = results[0]
        passed = (not res.patch_apply_failed) and (res.exit_code == 0)
        return GateResult(
            gate_name="gate3_gold_full_suite",
            passed=passed,
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_seconds=res.duration_seconds,
            reason=(
                "Gate 3 passed: gold.patch passes full test suite."
                if passed
                else "Breaks existing code: gold.patch failed full test suite."
            ),
        )
