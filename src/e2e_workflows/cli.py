"""Command-line interface for Workflow 1 (Task Generation) and Workflow 2 (Model Evaluation)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from e2e_workflows.bundle import TaskBundleStore
from e2e_workflows.generators import TriModeCandidateGenerator
from e2e_workflows.leakage import LeakageChecker, SpecSynthesizer
from e2e_workflows.llm import (
    GeminiProvider,
    LLMProvider,
    OpenAICompatibleProvider,
)
from e2e_workflows.models import (
    BLUEPRINT_REPOS,
    CandidatePatches,
    GenerationMode,
    RepoConfig,
)
from e2e_workflows.runners import DockerRunner, ExecutionRunner, LocalSubprocessRunner
from e2e_workflows.workflow1 import (
    LLMCandidateGenerator,
    LLMTestHardener,
    StaticCandidateGenerator,
    TaskGenerationConfig,
    TaskGenerationWorkflow,
)
from e2e_workflows.workflow2 import EvaluationConfig, ModelEvaluationWorkflow


def _build_runner(runner_kind: str) -> ExecutionRunner:
    if runner_kind == "docker":
        return DockerRunner()
    if runner_kind == "local":
        return LocalSubprocessRunner()
    raise ValueError(f"Unknown runner kind: {runner_kind!r}")


def _build_llm(provider_kind: str, model: str | None) -> LLMProvider:
    if provider_kind == "gemini":
        return GeminiProvider(default_model=model or "gemini-2.5-pro")
    if provider_kind == "openai":
        return OpenAICompatibleProvider(default_model=model or "gpt-4o")
    raise ValueError(f"Unknown LLM provider: {provider_kind!r}")


def _resolve_repo_config(args: argparse.Namespace) -> RepoConfig:
    if args.repo_config:
        repo_data = json.loads(Path(args.repo_config).read_text(encoding="utf-8"))
        return RepoConfig.from_dict(repo_data)
    if args.repo_preset:
        if not args.repo_path:
            raise ValueError("--repo-path is required when using --repo-preset")
        return RepoConfig.from_preset(
            args.repo_preset,
            repo_path=args.repo_path,
            base_commit=args.base_commit or "HEAD",
        )
    raise ValueError("Provide either --repo-config or --repo-preset + --repo-path")


def _cmd_generate(args: argparse.Namespace) -> int:
    repo_config = _resolve_repo_config(args)
    store = TaskBundleStore(root_dir=args.tasks_dir, lock_readonly=not args.no_readonly)
    runner = _build_runner(args.runner)

    candidate = None
    candidate_gen = None
    test_hardener = None
    spec_synth = SpecSynthesizer(leakage_checker=LeakageChecker())

    if args.candidate_file:
        cand_data = json.loads(Path(args.candidate_file).read_text(encoding="utf-8"))
        candidate = CandidatePatches(
            base_patch=cand_data.get("base_patch", ""),
            gold_patch=cand_data["gold_patch"],
            test_patch=cand_data["test_patch"],
            candidate_summary=cand_data.get("candidate_summary", ""),
            raw_problem_statement=cand_data.get("raw_problem_statement", ""),
            forbidden_symbols=tuple(cand_data.get("forbidden_symbols", ())),
        )
        candidate_gen = StaticCandidateGenerator(candidate)
    elif args.generator == "llm":
        llm = _build_llm(args.provider, args.model)
        candidate_gen = LLMCandidateGenerator(llm, model_name=args.model)
        spec_synth = SpecSynthesizer(llm_provider=llm, leakage_checker=LeakageChecker())
        if args.harden:
            test_hardener = LLMTestHardener(llm, model_name=args.model)
    else:
        candidate_gen = TriModeCandidateGenerator()

    wf1 = TaskGenerationWorkflow(
        store=store,
        runner=runner,
        candidate_generator=candidate_gen,
        spec_synthesizer=spec_synth,
        test_hardener=test_hardener,
        config=TaskGenerationConfig(
            mutation_threshold=args.mutation_threshold,
            max_harden_attempts=args.max_harden_attempts,
        ),
    )

    if args.task_json:
        loaded = TaskBundleStore.load_member2_task(args.task_json)
        task_id = args.task_id or str(loaded["task_id"])
        result = wf1.run_from_task_json(
            task_json_path=args.task_json,
            repo_config=repo_config,
            task_id_override=task_id,
        )
        output = {
            "committed": result.committed,
            "task_id": result.task_id,
            "mode": loaded["mode"].value,
            "base_commit": loaded["base_commit"],
            "bundle_path": result.bundle_path,
            "discard_reason": (
                result.discard_reason.value if result.discard_reason else None
            ),
            "discard_details": result.discard_details,
            "mutation_score": (
                result.mutmut_report.score_percent if result.mutmut_report else None
            ),
            "harden_attempts": result.harden_attempts,
        }
        print(json.dumps(output, indent=2))
        return 0 if result.committed else 2

    modes = list(GenerationMode) if args.mode == "all" else [GenerationMode(args.mode)]
    outputs = []
    all_ok = True
    for m in modes:
        for idx in range(args.count):
            tid = (
                args.task_id
                if len(modes) == 1 and args.count == 1
                else f"{args.task_id}-{m.value}-{idx + 1}"
            )
            result = wf1.run(
                task_id=tid,
                mode=m,
                repo_config=repo_config,
                candidate=candidate,
            )
            if not result.committed:
                all_ok = False
            outputs.append(
                {
                    "committed": result.committed,
                    "task_id": result.task_id,
                    "mode": m.value,
                    "bundle_path": result.bundle_path,
                    "discard_reason": (
                        result.discard_reason.value if result.discard_reason else None
                    ),
                    "discard_details": result.discard_details,
                    "mutation_score": (
                        result.mutmut_report.score_percent if result.mutmut_report else None
                    ),
                    "harden_attempts": result.harden_attempts,
                }
            )

    print(json.dumps(outputs[0] if len(outputs) == 1 else outputs, indent=2))
    return 0 if all_ok else 2


def _cmd_evaluate(args: argparse.Namespace) -> int:
    store = TaskBundleStore(root_dir=args.tasks_dir)
    runner = _build_runner(args.runner)
    llm = _build_llm(args.provider, args.model)

    wf2 = ModelEvaluationWorkflow(
        store=store,
        llm_provider=llm,
        runner=runner,
        config=EvaluationConfig(
            model_name=args.model,
            logs_dir=args.logs_dir,
            repo_path_override=args.repo_path,
        ),
    )
    result = wf2.evaluate(task_id=args.task_id, run_id=args.run_id, model_name=args.model)
    print(json.dumps(result.record.to_dict(), indent=2))
    return 0 if result.record.outcome.value == "VERIFIED_PASS" else 1


def _cmd_list_tasks(args: argparse.Namespace) -> int:
    store = TaskBundleStore(root_dir=args.tasks_dir)
    print(json.dumps(store.list_task_ids(), indent=2))
    return 0


def _cmd_verify_bundle(args: argparse.Namespace) -> int:
    store = TaskBundleStore(root_dir=args.tasks_dir)
    bundle = store.load(args.task_id, verify_integrity=True)
    print(
        json.dumps(
            {
                "valid": True,
                "task_id": bundle.task_id,
                "repo_name": bundle.manifest.repo_id,
                "mode": bundle.manifest.mode.value,
                "category": bundle.manifest.category.value,
                "mutation_score": bundle.verification.mutation_score,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="e2e-workflows",
        description="Tri-Mode Coding Task Factory CLI (Workflow 1 & Workflow 2)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Workflow 1
    gen = sub.add_parser("generate", help="Run Workflow 1: Task Generation & Verification")
    gen.add_argument("--task-id", default=None)
    gen.add_argument(
        "--mode",
        default="rulemixer",
        choices=[m.value for m in GenerationMode] + ["all"],
    )
    gen.add_argument("--task-json", help="Path to Member 2 task.json handoff file")
    gen.add_argument("--count", type=int, default=1)
    gen.add_argument("--repo-config", help="Path to RepoConfig JSON file")
    gen.add_argument(
        "--repo-preset",
        choices=sorted(BLUEPRINT_REPOS),
        help="Blueprint repository preset (pallets/click or colinhacks/zod)",
    )
    gen.add_argument("--repo-path", help="Local clone path when using --repo-preset")
    gen.add_argument("--base-commit", default="HEAD")
    gen.add_argument("--candidate-file", help="Optional CandidatePatches JSON file")
    gen.add_argument("--generator", choices=["tri-mode", "llm"], default="tri-mode")
    gen.add_argument("--tasks-dir", default="tasks")
    gen.add_argument("--runner", choices=["docker", "local"], default="docker")
    gen.add_argument("--provider", choices=["gemini", "openai"], default="gemini")
    gen.add_argument("--model", default=None)
    gen.add_argument("--mutation-threshold", type=float, default=0.80)
    gen.add_argument("--max-harden-attempts", type=int, default=2)
    gen.add_argument("--harden", action="store_true")
    gen.add_argument("--no-readonly", action="store_true")
    gen.set_defaults(func=_cmd_generate)

    # Workflow 2
    ev = sub.add_parser("evaluate", help="Run Workflow 2: AI Model Evaluation")
    ev.add_argument("--task-id", required=True)
    ev.add_argument("--run-id", default=None)
    ev.add_argument("--tasks-dir", default="tasks")
    ev.add_argument("--logs-dir", default="eval_logs")
    ev.add_argument("--repo-path", default=None, help="Optional override for base repo path")
    ev.add_argument("--runner", choices=["docker", "local"], default="docker")
    ev.add_argument("--provider", choices=["gemini", "openai"], default="gemini")
    ev.add_argument("--model", default=None)
    ev.set_defaults(func=_cmd_evaluate)

    # Utilities
    lt = sub.add_parser("list-tasks", help="List committed TaskBundles")
    lt.add_argument("--tasks-dir", default="tasks")
    lt.set_defaults(func=_cmd_list_tasks)

    vb = sub.add_parser("verify-bundle", help="Verify checksums & audit report of a TaskBundle")
    vb.add_argument("--task-id", required=True)
    vb.add_argument("--tasks-dir", default="tasks")
    vb.set_defaults(func=_cmd_verify_bundle)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
