"""Immutable TaskBundle storage, integrity verification, and loading."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

from e2e_workflows.models import (
    AuditReport,
    BehavioralCategory,
    GenerationMode,
    TaskBundle,
    TaskBundleManifest,
    VerificationReport,
    utc_now_iso,
)
from e2e_workflows.patches import touched_files_from_diff

BUNDLE_FILES = (
    "problem_statement.md",
    "base.patch",
    "gold.patch",
    "test.patch",
    "audit_report.json",
    "verification.json",
)


class TaskBundleError(Exception):
    """Raised when committing, loading, or verifying a TaskBundle fails."""


def sha256_text(content: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text normalized with LF endings."""
    normalized = content.replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


class TaskBundleStore:
    """Manages immutable TaskBundles under `<root>/<task_id>/`."""

    def __init__(self, root_dir: str | Path = "tasks", lock_readonly: bool = True) -> None:
        self.root_dir = Path(root_dir)
        self.lock_readonly = lock_readonly

    def bundle_path(self, task_id: str) -> Path:
        if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
            raise TaskBundleError(f"Invalid task_id: {task_id!r}")
        return self.root_dir / task_id

    def exists(self, task_id: str) -> bool:
        target = self.bundle_path(task_id)
        return (target / "manifest.json").is_file()

    def list_task_ids(self) -> list[str]:
        if not self.root_dir.exists():
            return []
        return sorted(
            p.name
            for p in self.root_dir.iterdir()
            if p.is_dir() and (p / "manifest.json").is_file()
        )

    def commit(
        self,
        *,
        task_id: str,
        mode: GenerationMode,
        repo_id: str,
        repo_path: str,
        base_commit: str,
        docker_image: str,
        test_cmd: str,
        full_suite_cmd: str,
        source_roots: tuple[str, ...],
        problem_statement: str,
        base_patch: str,
        gold_patch: str,
        test_patch: str,
        audit_report: AuditReport,
        repo_url: str = "",
        category: BehavioralCategory = BehavioralCategory.ERROR_HANDLING_EDGE_CASES,
        difficulty: str = "medium",
    ) -> TaskBundle:
        """Atomically write an immutable TaskBundle to `tasks/<task_id>/`."""
        target_dir = self.bundle_path(task_id)
        if (target_dir / "manifest.json").exists():
            raise TaskBundleError(
                f"TaskBundle {task_id!r} already exists at {target_dir}; bundles are immutable."
            )

        self.root_dir.mkdir(parents=True, exist_ok=True)
        verification = audit_report.to_verification_report()
        audit_json = json.dumps(audit_report.to_dict(), indent=2, sort_keys=True) + "\n"
        verification_json = json.dumps(verification.to_dict(), indent=2, sort_keys=True) + "\n"

        files_content = {
            "problem_statement.md": problem_statement.replace("\r\n", "\n"),
            "base.patch": base_patch.replace("\r\n", "\n"),
            "gold.patch": gold_patch.replace("\r\n", "\n"),
            "test.patch": test_patch.replace("\r\n", "\n"),
            "audit_report.json": audit_json,
            "verification.json": verification_json,
        }
        checksums = {name: sha256_text(text) for name, text in files_content.items()}

        target_files = sorted(
            set(touched_files_from_diff(base_patch))
            | set(touched_files_from_diff(gold_patch))
        )
        manifest = TaskBundleManifest(
            task_id=task_id,
            mode=mode,
            repo_id=repo_id,
            repo_path=repo_path,
            repo_url=repo_url,
            base_commit=base_commit,
            category=category,
            difficulty=difficulty,
            leaked_symbols_removed=list(audit_report.leakage.scrubbed_symbols),
            target_files=target_files,
            docker_image=docker_image,
            test_cmd=test_cmd,
            full_suite_cmd=full_suite_cmd,
            source_roots=source_roots,
            mutation_score=verification.mutation_score,
            created_at=utc_now_iso(),
            immutable=True,
            checksums=checksums,
        )
        manifest_json = json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n"

        staging_dir = Path(
            tempfile.mkdtemp(prefix=f".staging_{task_id}_", dir=str(self.root_dir))
        )
        try:
            for name, text in files_content.items():
                file_path = staging_dir / name
                file_path.write_text(text, encoding="utf-8", newline="\n")
            manifest_path = staging_dir / "manifest.json"
            manifest_path.write_text(manifest_json, encoding="utf-8", newline="\n")

            if self.lock_readonly:
                for path in staging_dir.iterdir():
                    os.chmod(path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)

            if target_dir.exists():
                for path in staging_dir.iterdir():
                    dest = target_dir / path.name
                    if dest.exists():
                        os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                    os.replace(path, dest)
                shutil.rmtree(staging_dir, ignore_errors=True)
            else:
                os.replace(staging_dir, target_dir)
        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise TaskBundleError(f"Failed to commit TaskBundle {task_id!r}: {exc}") from exc

        return TaskBundle(
            manifest=manifest,
            problem_statement=files_content["problem_statement.md"],
            base_patch=files_content["base.patch"],
            gold_patch=files_content["gold.patch"],
            test_patch=files_content["test.patch"],
            audit_report=audit_report,
            verification=verification,
            bundle_dir=str(target_dir),
        )

    def load(self, task_id: str, verify_integrity: bool = True) -> TaskBundle:
        """Load and verify a committed TaskBundle."""
        target_dir = self.bundle_path(task_id)
        if not target_dir.is_dir():
            raise TaskBundleError(f"TaskBundle {task_id!r} not found at {target_dir}")

        manifest_path = target_dir / "manifest.json"
        if not manifest_path.is_file():
            raise TaskBundleError(f"Missing manifest.json in {target_dir}")

        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = TaskBundleManifest.from_dict(manifest_data)
        except Exception as exc:
            raise TaskBundleError(f"Corrupt manifest.json in {target_dir}: {exc}") from exc

        if manifest.task_id != task_id:
            raise TaskBundleError(
                f"Manifest task_id {manifest.task_id!r} does not match directory {task_id!r}"
            )
        if verify_integrity and not manifest.immutable:
            raise TaskBundleError(f"TaskBundle {task_id!r} is not marked immutable")

        loaded_texts: dict[str, str] = {}
        for name in BUNDLE_FILES:
            file_path = target_dir / name
            if not file_path.is_file():
                raise TaskBundleError(f"Missing {name} in TaskBundle {task_id!r}")
            raw_bytes = file_path.read_bytes()
            text = raw_bytes.decode("utf-8").replace("\r\n", "\n")
            if verify_integrity:
                expected = manifest.checksums.get(name)
                if not expected:
                    raise TaskBundleError(f"Missing checksum for {name} in manifest.json")
                actual = sha256_text(text)
                if actual != expected:
                    raise TaskBundleError(
                        f"Checksum mismatch for {name} in {task_id!r}: "
                        f"expected {expected}, got {actual}"
                    )
            loaded_texts[name] = text

        try:
            audit_report = AuditReport.from_dict(json.loads(loaded_texts["audit_report.json"]))
            verification = VerificationReport.from_dict(
                json.loads(loaded_texts["verification.json"])
            )
        except Exception as exc:
            raise TaskBundleError(
                f"Corrupt audit/verification report in {target_dir}: {exc}"
            ) from exc

        if verify_integrity:
            if not audit_report.leakage.passed:
                raise TaskBundleError(f"TaskBundle {task_id!r} failed leakage check")
            if not audit_report.gate1_base_plus_test.passed:
                raise TaskBundleError(f"TaskBundle {task_id!r} failed Gate 1")
            if not audit_report.gate2_gold_plus_test.passed:
                raise TaskBundleError(f"TaskBundle {task_id!r} failed Gate 2")
            if not audit_report.gate3_gold_full_suite.passed:
                raise TaskBundleError(f"TaskBundle {task_id!r} failed Gate 3")
            if not audit_report.gate4_mutmut.passed or not verification.is_valid:
                raise TaskBundleError(f"TaskBundle {task_id!r} failed Gate 4")

        return TaskBundle(
            manifest=manifest,
            problem_statement=loaded_texts["problem_statement.md"],
            base_patch=loaded_texts["base.patch"],
            gold_patch=loaded_texts["gold.patch"],
            test_patch=loaded_texts["test.patch"],
            audit_report=audit_report,
            verification=verification,
            bundle_dir=str(target_dir),
        )

    @staticmethod
    def load_member2_task(task_json_path: str | Path) -> dict[str, object]:
        """Load a Member 2 `task.json` handoff artifact preserving `problem_statement` and `base_commit`."""
        from e2e_workflows.models import CandidatePatches

        path = Path(task_json_path)
        if not path.is_file():
            raise TaskBundleError(f"Member 2 task.json not found at {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        base_commit = data["base_commit"]
        candidate = CandidatePatches(
            base_patch=data.get("base_patch", ""),
            gold_patch=data["gold_patch"],
            test_patch=data["test_patch"],
            raw_problem_statement=data["problem_statement"],
            forbidden_symbols=tuple(data.get("leaked_symbols_removed", ())),
            base_commit_override=base_commit,
            category=BehavioralCategory(
                data.get("category", BehavioralCategory.ERROR_HANDLING_EDGE_CASES.value)
            ),
            difficulty=data.get("difficulty", "medium"),
            preserve_problem_statement=True,
        )
        return {
            "task_id": data["task_id"],
            "repo_name": data["repo_name"],
            "base_commit": base_commit,
            "mode": GenerationMode(data["mode"]),
            "candidate": candidate,
            "target_files": list(data.get("target_files", [])),
        }
