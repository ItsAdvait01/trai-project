"""Read actual task bundles and model evaluation records from the project workspace."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(os.environ.get("TRAI_PROJECT_ROOT", Path(__file__).resolve().parents[2]))
TASKS_ROOT = Path(os.environ.get("TRAI_TASKS_DIR", PROJECT_ROOT / "tasks"))
EVALUATIONS_ROOT = Path(os.environ.get("TRAI_EVALUATIONS_DIR", PROJECT_ROOT / "eval_logs"))
VERIFICATION_REPORTS = ("verification.json", "verification_report.json")


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _legacy_bundle(directory: Path) -> dict[str, Any] | None:
    task = _read_json(directory / "task.json")
    if not task:
        return None
    verification = task.get("verification")
    for name in VERIFICATION_REPORTS:
        verification = verification or _read_json(directory / name)
    return {
        "id": task.get("task_id", directory.name),
        "repo": task.get("repo_id") or task.get("repo_name", "unknown"),
        "mode": _mode_label(task.get("mode", "unknown")),
        "difficulty": str(task.get("difficulty", "unknown")).title(),
        "category": _category_label(task.get("category", "unknown")),
        "title": task.get("problem_statement", task.get("task_id", directory.name)).splitlines()[0],
        "created_at": task.get("created_at", ""),
        "problem_statement": task.get("problem_statement", ""),
        "scrubbed_symbols": task.get("leaked_symbols_removed", []),
        "patches": {f"{name}_patch": (directory / f"{name}.patch").read_text(encoding="utf-8")
                    if (directory / f"{name}.patch").is_file() else task.get(f"{name}_patch", "")
                    for name in ("base", "gold", "test")},
        "verification": verification,
    }


def _manifest_bundle(directory: Path) -> dict[str, Any] | None:
    manifest = _read_json(directory / "manifest.json")
    if not manifest:
        return None
    problem = (directory / "problem_statement.md").read_text(encoding="utf-8")
    audit = _read_json(directory / "audit_report.json") or {}
    verification = _read_json(directory / "verification.json")
    leakage = audit.get("leakage", {})
    if verification is not None:
        verification["audit_report"] = audit
    return {
        "id": manifest["task_id"],
        "repo": manifest.get("repo_id", manifest.get("repo_name", "unknown")),
        "mode": _mode_label(manifest.get("mode", "unknown")),
        "difficulty": str(manifest.get("difficulty", "unknown")).title(),
        "category": _category_label(manifest.get("category", "unknown")),
        "title": problem.splitlines()[0].lstrip("# ").strip() or manifest["task_id"],
        "created_at": manifest.get("created_at", ""),
        "problem_statement": problem,
        "scrubbed_symbols": leakage.get("scrubbed_symbols", []),
        "patches": {f"{name}_patch": (directory / f"{name}.patch").read_text(encoding="utf-8")
                    for name in ("base", "gold", "test")},
        "verification": verification,
    }


def _mode_label(mode: str) -> str:
    return {"ablation": "Ablation", "timemachine": "Time-Machine",
            "rulemixer": "Rule-Mixer"}.get(str(mode).lower(), str(mode))


def _category_label(category: str) -> str:
    return str(category).replace("_", " ").title()


def load_tasks() -> list[dict[str, Any]]:
    if not TASKS_ROOT.is_dir():
        return []
    tasks = []
    for directory in sorted(TASKS_ROOT.iterdir()):
        if not directory.is_dir():
            continue
        task = _manifest_bundle(directory) if (directory / "manifest.json").is_file() else _legacy_bundle(directory)
        if task:
            tasks.append(task)
    return sorted(tasks, key=lambda task: task["created_at"], reverse=True)


def load_evaluations() -> list[dict[str, Any]]:
    if not EVALUATIONS_ROOT.is_dir():
        return []
    records = []
    for path in sorted(EVALUATIONS_ROOT.rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("task_id"):
                records.append(record)
    return records


def verification_gates(task: dict[str, Any]) -> dict[str, Any]:
    verification = task["verification"] or {}
    audit = verification.get("audit_report", verification)
    gates = {
        "gate1_base_fail": (audit.get("gate1_base_plus_test") or {}).get("passed",
            verification.get("gate_1_base_fails")),
        "gate2_gold_pass": (audit.get("gate2_gold_plus_test") or {}).get("passed",
            verification.get("gate_2_gold_passes")),
        "gate3_regression_pass": (audit.get("gate3_gold_full_suite") or {}).get("passed",
            verification.get("gate_3_regression_passes")),
    }
    mutation = audit.get("gate4_mutmut", {})
    mutation_score = mutation.get("score_percent")
    if mutation_score is None:
        mutation_score = verification.get("mutation_score")
    killed = mutation.get("killed", verification.get("mutants_killed", 0)) or 0
    total = mutation.get("total_evaluated", verification.get("mutants_total", 0)) or 0
    if mutation_score is None and total:
        mutation_score = killed / total * 100
    return {
        **{key: {"value": value, "detail": _gate_detail(key, value)}
           for key, value in gates.items()},
        "mutation": {"score": mutation_score, "killed": killed, "total": total},
        "is_valid": verification.get("is_valid", False),
    }


def _gate_detail(key: str, value: Any) -> str:
    if value is None:
        return "No recorded verifier result"
    descriptions = {
        "gate1_base_fail": "Grading tests fail on the incomplete starting code",
        "gate2_gold_pass": "Grading tests pass with the reference solution",
        "gate3_regression_pass": "Existing test suite passes with the reference solution",
    }
    return descriptions[key] if value else f"Verifier recorded a failure for {descriptions[key].lower()}"


def dashboard_task(task: dict[str, Any]) -> dict[str, Any]:
    gates = verification_gates(task)
    statuses = {}
    for key in ("gate1_base_fail", "gate2_gold_pass", "gate3_regression_pass"):
        item = gates[key]
        value = item["value"]
        statuses[key] = {
            "status": "pending" if value is None else ("pass" if value else "fail"),
            "label": "Pending" if value is None else ("Passed" if value else "Failed"),
            "detail": item["detail"],
        }
    mutation = gates["mutation"]
    score = mutation["score"]
    statuses["mutation"] = {
        "status": "pending" if score is None else ("pass" if score >= 80 else "fail"),
        "label": "Pending" if score is None else f"Mutation: {score:g}%",
        "detail": "No mutation audit recorded" if score is None else
            f"{mutation['killed']}/{mutation['total']} mutants killed",
        "score": score or 0,
        "killed": mutation["killed"],
        "total": mutation["total"],
        "survived": max(mutation["total"] - mutation["killed"], 0),
    }
    return {
        "id": task["id"], "repo": task["repo"], "mode": task["mode"],
        "difficulty": task["difficulty"], "category": task["category"],
        "title": task["title"], "created_at": task["created_at"],
        "gates": statuses, "problem_statement": task["problem_statement"],
        "scrubbed_symbols": task["scrubbed_symbols"], "patches": task["patches"],
    }


def benchmark_data(tasks: list[dict[str, Any]], records: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {task["id"]: task for task in tasks}
    by_model: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_model.setdefault(record.get("model_name", "unknown"), []).append(record)
    models = []
    for name, runs in sorted(by_model.items()):
        def pass_rate(mode: str | None) -> float:
            first_by_task: dict[str, dict[str, Any]] = {}
            for run in sorted(runs, key=lambda item: item.get("timestamp", "")):
                first_by_task.setdefault(run["task_id"], run)
            selected = [run for run in first_by_task.values() if mode is None or
                        by_id.get(run["task_id"], {}).get("mode") == mode]
            return round(100 * sum(r.get("outcome") == "VERIFIED_PASS" for r in selected)
                         / len(selected), 1) if selected else 0.0
        regression = [r for r in runs if r.get("outcome") == "REGRESSION_FAIL"]
        models.append({
            "model": name, "provider": "Recorded run",
            "ablation_pass1": pass_rate("Ablation"),
            "time_machine_pass1": pass_rate("Time-Machine"),
            "rule_mixer_pass1": pass_rate("Rule-Mixer"),
            "overall_pass1": pass_rate(None),
            "regression_break_rate": round(100 * len(regression) / len(runs), 1),
            "avg_latency_s": round(sum(r.get("duration_seconds", r.get("latency_sec", 0)) for r in runs) / len(runs), 2),
        })

    failures: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        outcome = record.get("outcome")
        if outcome == "VERIFIED_PASS":
            continue
        label = record.get("failure_taxonomy") or outcome or "Unknown"
        failures.setdefault(label, []).append(record)
    colors = ["#D9A566", "#CC777B", "#B38BA8", "#7D9FB5", "#8FAE7B"]
    taxonomy = [{
        "category": label.replace("_", " ").title(), "count": len(items),
        "percentage": round(100 * len(items) / sum(map(len, failures.values())), 1),
        "color": colors[i % len(colors)], "description": label.replace("_", " ").title(),
    } for i, (label, items) in enumerate(sorted(failures.items()))] if failures else []
    autopsies = []
    for index, record in enumerate(records):
        if record.get("outcome") == "VERIFIED_PASS":
            continue
        task = by_id.get(record["task_id"], {})
        autopsies.append({
            "id": record.get("run_id", f"run-{index}"), "task_id": record["task_id"],
            "repo": task.get("repo", "unknown"), "mode": task.get("mode", "Ablation"),
            "model": record.get("model_name", "unknown"),
            "failure_category": record.get("failure_taxonomy") or record.get("outcome", "Unknown"),
            "summary": record.get("details", ""), "gold_patch": task.get("patches", {}).get("gold_patch", ""),
            "ai_generated_patch": record.get("extracted_diff", record.get("generated_patch", "")),
            "traceback": record.get("stderr", "") or record.get("stdout", ""),
        })
    return {"models": models, "failure_taxonomy": taxonomy, "autopsies": autopsies}
