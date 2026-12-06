"""Core data models, enums, and blueprint repository presets."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


class GenerationMode(str, Enum):
    """Tri-Mode Task Factory generation modes (Blueprint Section 2.2 / 3.1)."""

    ABLATION = "ablation"
    TIMEMACHINE = "timemachine"
    RULEMIXER = "rulemixer"


# Backwards-compatible alias
TaskMode = GenerationMode


class BehavioralCategory(str, Enum):
    """Behavioral axes for generated tasks (Blueprint Section 2.2)."""

    CLI_ARGUMENT_PARSING = "cli_argument_parsing"
    STATE_ENV_RESOLUTION = "state_env_resolution"
    TYPE_COERCION_VALIDATION = "type_coercion_validation"
    ERROR_HANDLING_EDGE_CASES = "error_handling_edge_cases"
    CROSS_MODULE_INTERACTION = "cross_module_interaction"


class DiscardReason(str, Enum):
    """Canonical reasons a candidate task is discarded in Workflow 1."""

    INVALID_PATCH = "INVALID_PATCH"
    LEAKAGE_DETECTED = "LEAKAGE_DETECTED"
    GATE1_TRIVIAL_OR_BROKEN_TEST = "GATE1_TRIVIAL_OR_BROKEN_TEST"
    GATE2_UNSOLVABLE_TASK = "GATE2_UNSOLVABLE_TASK"
    GATE3_BREAKS_EXISTING_CODE = "GATE3_BREAKS_EXISTING_CODE"
    GATE4_WEAK_TESTS = "GATE4_WEAK_TESTS"


class EvaluationOutcome(str, Enum):
    """Canonical outcome labels logged by Workflow 2 (FR-5 & Workflow 2)."""

    PATCH_ERROR = "PATCH_ERROR"
    FEATURE_FAIL = "FEATURE_FAIL"
    REGRESSION_FAIL = "REGRESSION_FAIL"
    TIMEOUT = "TIMEOUT"
    VERIFIED_PASS = "VERIFIED_PASS"


class FailureTaxonomy(str, Enum):
    """Actionable failure taxonomy labels (Blueprint Section 2.2 / 4.2)."""

    INVALID_DIFF = "INVALID_DIFF"
    HAPPY_PATH_ONLY = "HAPPY_PATH_ONLY"
    REGRESSION_BREAK = "REGRESSION_BREAK"
    TIMEOUT = "TIMEOUT"


@dataclass(frozen=True)
class RepoConfig:
    """Target repository, sandbox limits, and test execution configuration."""

    repo_id: str
    repo_path: str
    base_commit: str
    repo_url: str = ""
    language: str = "python"
    docker_image: str = "click-sandbox:latest"
    test_cmd: str = "pytest -q"
    full_suite_cmd: str = "pytest -q"
    mutmut_cmd_template: str = 'mutmut run --paths-to-mutate={paths} --runner="python -m pytest -q"'
    mutmut_results_cmd: str = "mutmut results"
    python_bin: str = "python"
    source_roots: tuple[str, ...] = ("src/click",)
    test_roots: tuple[str, ...] = ("tests",)
    memory_limit: str = "1g"
    cpus: str = "1.0"
    gate_timeout_seconds: int = 30
    excluded_tree_dirs: tuple[str, ...] = (
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".venv",
        "venv",
        ".mutmut-cache",
        "node_modules",
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepoConfig:
        return cls(
            repo_id=data["repo_id"],
            repo_path=data["repo_path"],
            base_commit=data["base_commit"],
            repo_url=data.get("repo_url", ""),
            language=data.get("language", "python"),
            docker_image=data.get("docker_image", "click-sandbox:latest"),
            test_cmd=data.get("test_cmd", "pytest -q"),
            full_suite_cmd=data.get("full_suite_cmd", "pytest -q"),
            mutmut_cmd_template=data.get(
                "mutmut_cmd_template", "mutmut run --paths-to-mutate={paths}"
            ),
            mutmut_results_cmd=data.get("mutmut_results_cmd", "mutmut results"),
            python_bin=data.get("python_bin", "python"),
            source_roots=tuple(data.get("source_roots", ("src/click",))),
            test_roots=tuple(data.get("test_roots", ("tests",))),
            memory_limit=data.get("memory_limit", "1g"),
            cpus=data.get("cpus", "1.0"),
            gate_timeout_seconds=int(data.get("gate_timeout_seconds", 30)),
            excluded_tree_dirs=tuple(
                data.get(
                    "excluded_tree_dirs",
                    (
                        ".git",
                        "__pycache__",
                        ".pytest_cache",
                        ".venv",
                        "venv",
                        ".mutmut-cache",
                        "node_modules",
                    ),
                )
            ),
        )

    @classmethod
    def from_preset(
        cls,
        repo_name: str,
        *,
        repo_path: str,
        base_commit: str = "HEAD",
    ) -> RepoConfig:
        """Build a RepoConfig from a blueprint repository preset (`pallets/click` or `colinhacks/zod`)."""
        key = repo_name.strip().lower()
        if key not in BLUEPRINT_REPOS:
            supported = ", ".join(sorted(BLUEPRINT_REPOS))
            raise ValueError(
                f"Unknown blueprint repository {repo_name!r}. Supported presets: {supported}"
            )
        preset = BLUEPRINT_REPOS[key]
        return cls(
            repo_id=preset["repo_id"],
            repo_path=repo_path,
            base_commit=base_commit,
            repo_url=preset["repo_url"],
            language=preset["language"],
            docker_image=preset["docker_image"],
            test_cmd=preset["test_cmd"],
            full_suite_cmd=preset["full_suite_cmd"],
            source_roots=preset["source_roots"],
            test_roots=preset["test_roots"],
            memory_limit=preset["memory_limit"],
            cpus=preset["cpus"],
            gate_timeout_seconds=preset["gate_timeout_seconds"],
        )


BLUEPRINT_REPOS: dict[str, dict[str, Any]] = {
    "pallets/click": {
        "repo_id": "pallets/click",
        "repo_url": "https://github.com/pallets/click.git",
        "language": "python",
        "docker_image": "click-sandbox:latest",
        "test_cmd": "pytest -q",
        "full_suite_cmd": "pytest -q",
        "source_roots": ("src/click",),
        "test_roots": ("tests",),
        "memory_limit": "1g",
        "cpus": "1.0",
        "gate_timeout_seconds": 30,
    },
    "colinhacks/zod": {
        "repo_id": "colinhacks/zod",
        "repo_url": "https://github.com/colinhacks/zod.git",
        "language": "typescript",
        "docker_image": "zod-sandbox:latest",
        "test_cmd": "pnpm test",
        "full_suite_cmd": "pnpm test",
        "source_roots": ("packages", "src"),
        "test_roots": ("packages", "src"),
        "memory_limit": "1g",
        "cpus": "1.0",
        "gate_timeout_seconds": 30,
    },
}


@dataclass
class CandidatePatches:
    """Generated candidate patches and optional initial problem context."""

    base_patch: str
    gold_patch: str
    test_patch: str
    candidate_summary: str = ""
    raw_problem_statement: str = ""
    forbidden_symbols: tuple[str, ...] = ()
    base_commit_override: str | None = None
    category: BehavioralCategory = BehavioralCategory.ERROR_HANDLING_EDGE_CASES
    difficulty: str = "medium"
    preserve_problem_statement: bool = False


@dataclass
class LeakageReport:
    """Result of checking problem_statement for zero private symbol leakage."""

    passed: bool
    extracted_symbols: list[str] = field(default_factory=list)
    leaked_symbols: list[str] = field(default_factory=list)
    scrubbed_symbols: list[str] = field(default_factory=list)
    scrubbed_count: int = 0
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LeakageReport:
        return cls(**data)


@dataclass
class GateResult:
    """Execution outcome of a single verification gate."""

    gate_name: str
    passed: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GateResult:
        return cls(**data)


@dataclass
class MutmutReport:
    """Parsed mutation testing metrics from Gate 4."""

    killed: int = 0
    survived: int = 0
    timeout: int = 0
    suspicious: int = 0
    skipped: int = 0
    threshold: float = 0.80
    score: float = 0.0
    passed: bool = False
    raw_output: str = ""
    surviving_mutants: list[str] = field(default_factory=list)
    mutated_paths: list[str] = field(default_factory=list)

    @property
    def total_evaluated(self) -> int:
        return self.killed + self.survived

    @property
    def score_percent(self) -> float:
        return round(self.score * 100.0, 2)

    def compute_score(self) -> float:
        denom = self.killed + self.survived
        if denom == 0:
            self.score = 0.0
        else:
            self.score = self.killed / denom
        self.passed = self.score >= self.threshold and denom > 0
        return self.score

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_evaluated"] = self.total_evaluated
        data["score_percent"] = self.score_percent
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MutmutReport:
        filtered = {
            k: v for k, v in data.items() if k not in {"total_evaluated", "score_percent"}
        }
        return cls(**filtered)


@dataclass
class VerificationReport:
    """Blueprint Section 2.2 VerificationReport contract (written to verification.json)."""

    gate_1_base_fails: bool
    gate_2_gold_passes: bool
    gate_3_regression_passes: bool
    mutation_score: float  # 0.0 - 100.0
    mutants_killed: int
    mutants_total: int
    execution_time_sec: float
    is_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerificationReport:
        return cls(**data)


@dataclass
class AuditReport:
    """Full verification audit attached to a TaskBundle."""

    leakage: LeakageReport
    gate1_base_plus_test: GateResult
    gate2_gold_plus_test: GateResult
    gate3_gold_full_suite: GateResult
    gate4_mutmut: MutmutReport
    harden_attempts: int = 0

    def to_verification_report(self) -> VerificationReport:
        total_time = (
            self.gate1_base_plus_test.duration_seconds
            + self.gate2_gold_plus_test.duration_seconds
            + self.gate3_gold_full_suite.duration_seconds
        )
        is_valid = (
            self.leakage.passed
            and self.gate1_base_plus_test.passed
            and self.gate2_gold_plus_test.passed
            and self.gate3_gold_full_suite.passed
            and self.gate4_mutmut.passed
        )
        return VerificationReport(
            gate_1_base_fails=self.gate1_base_plus_test.passed,
            gate_2_gold_passes=self.gate2_gold_plus_test.passed,
            gate_3_regression_passes=self.gate3_gold_full_suite.passed,
            mutation_score=self.gate4_mutmut.score_percent,
            mutants_killed=self.gate4_mutmut.killed,
            mutants_total=self.gate4_mutmut.total_evaluated,
            execution_time_sec=round(total_time, 4),
            is_valid=is_valid,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "leakage": self.leakage.to_dict(),
            "gate1_base_plus_test": self.gate1_base_plus_test.to_dict(),
            "gate2_gold_plus_test": self.gate2_gold_plus_test.to_dict(),
            "gate3_gold_full_suite": self.gate3_gold_full_suite.to_dict(),
            "gate4_mutmut": self.gate4_mutmut.to_dict(),
            "harden_attempts": self.harden_attempts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditReport:
        return cls(
            leakage=LeakageReport.from_dict(data["leakage"]),
            gate1_base_plus_test=GateResult.from_dict(data["gate1_base_plus_test"]),
            gate2_gold_plus_test=GateResult.from_dict(data["gate2_gold_plus_test"]),
            gate3_gold_full_suite=GateResult.from_dict(data["gate3_gold_full_suite"]),
            gate4_mutmut=MutmutReport.from_dict(data["gate4_mutmut"]),
            harden_attempts=data.get("harden_attempts", 0),
        )


@dataclass
class TaskBundleManifest:
    """Manifest metadata and integrity hashes for an immutable TaskBundle."""

    task_id: str
    mode: GenerationMode
    repo_id: str
    base_commit: str
    docker_image: str
    test_cmd: str
    full_suite_cmd: str
    created_at: str
    checksums: dict[str, str]
    schema_version: str = "1.0"
    immutable: bool = True
    repo_path: str = ""
    repo_url: str = ""
    category: BehavioralCategory = BehavioralCategory.ERROR_HANDLING_EDGE_CASES
    difficulty: str = "medium"
    leaked_symbols_removed: list[str] = field(default_factory=list)
    target_files: list[str] = field(default_factory=list)
    mutation_score: float = 0.0
    source_roots: tuple[str, ...] = ("src/click",)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "task_id": self.task_id,
            "mode": self.mode.value,
            "repo_id": self.repo_id,
            "repo_name": self.repo_id,
            "repo_path": self.repo_path,
            "repo_url": self.repo_url,
            "base_commit": self.base_commit,
            "category": self.category.value,
            "difficulty": self.difficulty,
            "leaked_symbols_removed": list(self.leaked_symbols_removed),
            "target_files": list(self.target_files),
            "docker_image": self.docker_image,
            "test_cmd": self.test_cmd,
            "full_suite_cmd": self.full_suite_cmd,
            "source_roots": list(self.source_roots),
            "mutation_score": self.mutation_score,
            "created_at": self.created_at,
            "immutable": self.immutable,
            "checksums": dict(self.checksums),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskBundleManifest:
        return cls(
            schema_version=data.get("schema_version", "1.0"),
            task_id=data["task_id"],
            mode=GenerationMode(data["mode"]),
            repo_id=data.get("repo_id") or data["repo_name"],
            repo_path=data.get("repo_path", ""),
            repo_url=data.get("repo_url", ""),
            base_commit=data["base_commit"],
            category=BehavioralCategory(
                data.get("category", BehavioralCategory.ERROR_HANDLING_EDGE_CASES.value)
            ),
            difficulty=data.get("difficulty", "medium"),
            leaked_symbols_removed=list(data.get("leaked_symbols_removed", [])),
            target_files=list(data.get("target_files", [])),
            docker_image=data.get("docker_image", "click-sandbox:latest"),
            test_cmd=data["test_cmd"],
            full_suite_cmd=data["full_suite_cmd"],
            source_roots=tuple(data.get("source_roots", ("src/click",))),
            mutation_score=float(data.get("mutation_score", 0.0)),
            created_at=data["created_at"],
            immutable=bool(data.get("immutable", True)),
            checksums=dict(data["checksums"]),
        )


@dataclass
class TaskBundle:
    """Verified, immutable task artifact committed to tasks/<id>/."""

    manifest: TaskBundleManifest
    problem_statement: str
    base_patch: str
    gold_patch: str
    test_patch: str
    audit_report: AuditReport
    verification: VerificationReport
    bundle_dir: str = ""

    @property
    def task_id(self) -> str:
        return self.manifest.task_id


@dataclass
class Workflow1Result:
    """Final result of Workflow 1 (either committed bundle or discard reason)."""

    committed: bool
    task_id: str
    bundle: TaskBundle | None = None
    bundle_path: str | None = None
    discard_reason: DiscardReason | None = None
    discard_details: str = ""
    leakage_report: LeakageReport | None = None
    gate_results: list[GateResult] = field(default_factory=list)
    mutmut_report: MutmutReport | None = None
    harden_attempts: int = 0


@dataclass
class EvaluationRecord:
    """Structured log entry emitted by Workflow 2 (aligned with ModelEvaluationResult)."""

    run_id: str
    task_id: str
    model_name: str
    outcome: EvaluationOutcome
    timestamp: str = field(default_factory=utc_now_iso)
    extracted_diff: str = ""
    raw_response: str = ""
    details: str = ""
    passed_feature_tests: bool = False
    passed_regression_tests: bool = False
    failure_taxonomy: str | None = None
    tokens_used: int = 0
    test_exit_code: int | None = None
    full_suite_exit_code: int | None = None
    duration_seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["outcome"] = self.outcome.value
        data["generated_patch"] = self.extracted_diff
        data["latency_sec"] = round(self.duration_seconds, 4)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvaluationRecord:
        copy = {
            k: v
            for k, v in data.items()
            if k not in {"generated_patch", "latency_sec"}
        }
        copy["outcome"] = EvaluationOutcome(copy["outcome"])
        return cls(**copy)


@dataclass
class Workflow2Result:
    """Result returned by Workflow 2 for a single model evaluation."""

    record: EvaluationRecord
    log_path: str | None = None
    prompt_used: str = ""
    repo_file_tree: list[str] = field(default_factory=list)
