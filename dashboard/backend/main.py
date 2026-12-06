from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.repository import (
    EVALUATIONS_ROOT,
    PROJECT_ROOT,
    TASKS_ROOT,
    benchmark_data,
    dashboard_task,
    load_evaluations,
    load_tasks,
    verification_gates,
)

app = FastAPI(title="Observatory Dashboard API", version="1.0.0")
MODES = ["Ablation", "Time-Machine", "Rule-Mixer"]
CATEGORIES = [
    "CLI Argument Parsing", "State Env Resolution", "Type Coercion Validation",
    "Error Handling Edge Cases", "Cross Module Interaction",
]
REPOS = ["pallets/click", "colinhacks/zod"]


def overview_data() -> dict[str, Any]:
    source_tasks = load_tasks()
    tasks = [dashboard_task(task) for task in source_tasks]
    verified = sum(verification_gates(task)["is_valid"] for task in source_tasks)
    gate_counts = {
        "raw": len(source_tasks),
        "gate1": sum(verification_gates(t)["gate1_base_fail"]["value"] is True for t in source_tasks),
        "gate2": sum(verification_gates(t)["gate2_gold_pass"]["value"] is True for t in source_tasks),
        "gate3": sum(verification_gates(t)["gate3_regression_pass"]["value"] is True for t in source_tasks),
        "mutation": sum((verification_gates(t)["mutation"]["score"] or 0) >= 80 for t in source_tasks),
    }
    raw = len(source_tasks)
    funnel = [
        ("Raw candidates", "Candidate bundles found"),
        ("Base FAIL", "Grading tests fail on the incomplete code"),
        ("Gold PASS", "Grading tests pass with the reference fix"),
        ("Regression PASS", "Repository suite passes with the reference fix"),
        ("Mutation ≥ 80%", "Mutation audit meets the target"),
    ]
    counts = [gate_counts[key] for key in ("raw", "gate1", "gate2", "gate3", "mutation")]
    return {
        "tasks": tasks,
        "kpis": {
            "verified_tasks": verified,
            "raw_candidates": raw,
            "gate_pass_validity_rate": round(100 * verified / raw, 1) if raw else 0.0,
            "avg_mutation_kill_score": _average_mutation(source_tasks),
            "repos_supported": REPOS,
            "inspectable_bundles": len(tasks),
        },
        "funnel": [
            {"stage": title, "count": count,
             "rate": round(count / raw * 100, 1) if raw else 0.0,
             "color": "#D4A36A", "description": description}
            for (title, description), count in zip(funnel, counts)
        ],
        "options": {"repos": REPOS, "modes": MODES, "categories": CATEGORIES},
    }


def _average_mutation(tasks: list[dict[str, Any]]) -> float:
    scores = [score for task in tasks
              if (score := verification_gates(task)["mutation"]["score"]) is not None]
    return round(sum(scores) / len(scores), 1) if scores else 0.0


@app.get("/api/overview")
def get_overview() -> dict[str, Any]:
    data = overview_data()
    return {"kpis": data["kpis"], "funnel": data["funnel"], "options": data["options"]}


@app.get("/api/tasks")
def get_tasks() -> dict[str, Any]:
    return {"tasks": overview_data()["tasks"]}


@app.get("/api/benchmark")
def get_benchmark() -> dict[str, Any]:
    return benchmark_data(load_tasks(), load_evaluations())


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "tasks_dir": str(TASKS_ROOT),
        "tasks_dir_exists": TASKS_ROOT.is_dir(),
        "evaluation_dir": str(EVALUATIONS_ROOT),
        "evaluation_dir_exists": EVALUATIONS_ROOT.is_dir(),
        "project_root": str(PROJECT_ROOT),
    }


def _workflow_config(repo: str):
    from e2e_workflows.models import RepoConfig

    env_key = "TRAI_CLICK_REPO" if repo == "pallets/click" else "TRAI_ZOD_REPO"
    default_path = PROJECT_ROOT / "repositories" / ("click" if repo == "pallets/click" else "zod")
    repo_path = Path(os.environ.get(env_key, default_path)).expanduser().resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(
            f"Repository checkout for {repo} is missing. Set {env_key} to its local clone."
        )
    commit = os.environ.get("TRAI_CLICK_COMMIT" if repo == "pallets/click" else "TRAI_ZOD_COMMIT", "HEAD")
    return RepoConfig.from_preset(repo, repo_path=str(repo_path), base_commit=commit)


def _run_factory(repo: str, mode: str):
    from e2e_workflows.bundle import TaskBundleStore
    from e2e_workflows.models import GenerationMode
    from e2e_workflows.runners import DockerRunner, LocalSubprocessRunner
    from e2e_workflows.workflow1 import TaskGenerationWorkflow

    mode_value = {"Ablation": "ablation", "Time-Machine": "timemachine", "Rule-Mixer": "rulemixer"}[mode]
    runner_kind = os.environ.get("TRAI_RUNNER", "docker").lower()
    if runner_kind not in {"docker", "local"}:
        raise ValueError("TRAI_RUNNER must be docker or local")
    runner = DockerRunner() if runner_kind == "docker" else LocalSubprocessRunner()
    task_id = f"dashboard-{repo.rsplit('/', 1)[-1]}-{mode_value}-{uuid4().hex[:10]}"
    workflow = TaskGenerationWorkflow(
        store=TaskBundleStore(root_dir=TASKS_ROOT),
        runner=runner,
    )
    result = workflow.run(
        task_id=task_id,
        mode=GenerationMode(mode_value),
        repo_config=_workflow_config(repo),
    )
    return result


@app.get("/api/factory/generate")
async def generate_task_stream(
    repo: str = Query("pallets/click"),
    mode: str = Query("Ablation"),
    category: str = Query("CLI Argument Parsing"),
) -> StreamingResponse:
    if repo not in REPOS or mode not in MODES or category not in CATEGORIES:
        return StreamingResponse(_events([("failed", {"message": "Unsupported repository, mode, or category."})]),
                                media_type="text/event-stream")

    async def event_generator():
        yield _sse("log", _log("INFO", f"[factory] Starting real Workflow 1 for {repo} in {mode}."))
        yield _sse("log", _log("INFO", f"[factory] Saving task bundles under {TASKS_ROOT}."))
        try:
            work = asyncio.create_task(asyncio.to_thread(_run_factory, repo, mode))
            while not work.done():
                done, _ = await asyncio.wait({work}, timeout=10)
                if not done:
                    yield ": workflow running\n\n"
            result = await work
        except Exception as exc:
            yield _sse("failed", {"message": f"Workflow could not run: {exc}"})
            return

        gate_names = (
            ("gate1_base_plus_test", "gate1_base_fail"),
            ("gate2_gold_plus_test", "gate2_gold_pass"),
            ("gate3_gold_full_suite", "gate3_regression_pass"),
        )
        for gate_name, stage in gate_names:
            gate = next((item for item in result.gate_results if item.gate_name == gate_name), None)
            if gate:
                level = "PASS" if gate.passed else "ERROR"
                yield _sse("log", _log(level,
                    f"[{stage}] {gate.reason} (exit {gate.exit_code})"))
        if result.mutmut_report:
            report = result.mutmut_report
            yield _sse("log", _log("INFO",
                f"[mutation] {report.killed}/{report.total_evaluated} mutants killed "
                f"({report.score_percent:.1f}%)."))
        if not result.committed or not result.bundle:
            yield _sse("failed", {
                "message": f"Task rejected: {result.discard_reason}. {result.discard_details}",
                "task_id": result.task_id,
            })
            return

        data = overview_data()
        task = next(item for item in data["tasks"] if item["id"] == result.task_id)
        yield _sse("log", _log("PASS", f"[registry] Saved verified bundle {result.task_id}."))
        yield _sse("complete", {"task": task, "kpis": data["kpis"], "funnel": data["funnel"]})

    return StreamingResponse(event_generator(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"})


def _events(events):
    async def stream():
        for name, payload in events:
            yield _sse(name, payload)
    return stream()


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _log(level: str, message: str) -> dict[str, str]:
    return {"stage": "workflow", "level": level,
            "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3],
            "message": message}


FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if FRONTEND_DIST.exists():
    if (FRONTEND_DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Unknown API endpoint")
        target = (FRONTEND_DIST / full_path).resolve()
        if target.is_relative_to(FRONTEND_DIST) and target.is_file():
            return FileResponse(str(target))
        return FileResponse(str(FRONTEND_DIST / "index.html"))
