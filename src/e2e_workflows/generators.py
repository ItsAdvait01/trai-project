"""Tri-Mode Task Generation Engines (Ablation, Git Time-Machine, Rule-Mixer)."""

from __future__ import annotations

import ast
import difflib
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

from e2e_workflows.models import (
    BehavioralCategory,
    CandidatePatches,
    GenerationMode,
    RepoConfig,
)
from e2e_workflows.patches import normalize_patch
from e2e_workflows.runners import _checkout_repo_snapshot, _force_remove_readonly


def _unified_diff(rel_path: str, old_text: str, new_text: str, *, is_new: bool = False) -> str:
    old_lines = [] if is_new else old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    fromfile = "/dev/null" if is_new else f"a/{rel_path}"
    tofile = f"b/{rel_path}"
    diff = list(difflib.unified_diff(old_lines, new_lines, fromfile=fromfile, tofile=tofile))
    if not diff:
        return ""
    header = (
        f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
        if is_new
        else f"diff --git a/{rel_path} b/{rel_path}\n"
    )
    return header + "".join(diff)


class AblationCandidateGenerator:
    """Engine 1: Coverage-Guided / AST Feature Ablation (Blueprint Section 2.3 A)."""

    def __init__(self, *, seed: int = 42, target_file: str | None = None) -> None:
        self.seed = seed
        self.target_file = target_file

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        tmp_dir = Path(tempfile.mkdtemp(prefix="e2e_ablation_"))
        snapshot_dir = tmp_dir / "repo"
        try:
            _checkout_repo_snapshot(
                repo_config.repo_path, repo_config.base_commit, snapshot_dir
            )
            return self._generate_from_snapshot(snapshot_dir, repo_config)
        finally:
            shutil.rmtree(tmp_dir, onerror=_force_remove_readonly)

    def _generate_from_snapshot(
        self, root: Path, repo_config: RepoConfig
    ) -> CandidatePatches:
        py_files = self._discover_source_files(root, repo_config.source_roots)
        if not py_files:
            raise RuntimeError(
                f"No Python source files found under {repo_config.source_roots} in {root}"
            )

        rng = random.Random(self.seed)
        candidates: list[tuple[Path, str, ast.FunctionDef, str]] = []
        for fpath in py_files:
            rel = fpath.relative_to(root).as_posix()
            if self.target_file and rel != self.target_file:
                continue
            source = fpath.read_text(encoding="utf-8")
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                    if node.end_lineno and (node.end_lineno - node.lineno) >= 1:
                        candidates.append((fpath, rel, node, source))

        if not candidates:
            raise RuntimeError(f"No suitable top-level AST functions found for ablation in {root}")

        fpath, rel, fn_node, orig_source = rng.choice(candidates)
        lines = orig_source.splitlines(keepends=True)
        # Keep signature + optional docstring, replace body with NotImplementedError stub
        body_start_idx = fn_node.body[0].lineno - 1
        if (
            isinstance(fn_node.body[0], ast.Expr)
            and isinstance(fn_node.body[0].value, ast.Constant)
            and isinstance(fn_node.body[0].value.value, str)
            and len(fn_node.body) > 1
        ):
            body_start_idx = fn_node.body[1].lineno - 1

        indent = " " * (fn_node.body[0].col_offset or 4)
        stub_line = f'{indent}raise NotImplementedError("Ablated feature: {fn_node.name}")\n'
        ablated_lines = (
            lines[:body_start_idx] + [stub_line] + lines[fn_node.end_lineno :]
        )
        ablated_source = "".join(ablated_lines)

        base_patch = _unified_diff(rel, orig_source, ablated_source)
        gold_patch = _unified_diff(rel, ablated_source, orig_source)

        # Synthesize a regression test patch if tests don't already cover or as explicit task test
        test_rel = f"tests/test_ablation_{fn_node.name}.py"
        module_import = rel[:-3].replace("/", ".")
        test_code = (
            "import inspect\n"
            "import unittest\n"
            f"from {module_import} import {fn_node.name}\n\n"
            f"class TestAblated_{fn_node.name}(unittest.TestCase):\n"
            f"    def test_{fn_node.name}_implemented(self):\n"
            f"        self.assertTrue(callable({fn_node.name}))\n"
            f"        src = inspect.getsource({fn_node.name})\n"
            f'        self.assertNotIn("NotImplementedError", src)\n'
        )
        test_patch = _unified_diff(test_rel, "", test_code, is_new=True)

        return CandidatePatches(
            base_patch=base_patch,
            gold_patch=gold_patch,
            test_patch=test_patch,
            candidate_summary=f"Implement `{fn_node.name}` in `{rel}`.",
            raw_problem_statement=(
                f"Implement `{fn_node.name}` in `{rel}` so that its full expected behavior "
                "is restored and all unit tests pass."
            ),
            category=BehavioralCategory.CROSS_MODULE_INTERACTION,
            difficulty="medium",
        )

    @staticmethod
    def _discover_source_files(root: Path, source_roots: tuple[str, ...]) -> list[Path]:
        files: list[Path] = []
        for sroot in source_roots:
            base = root / sroot
            if not base.exists():
                continue
            for p in sorted(base.rglob("*.py")):
                if p.name != "__init__.py":
                    files.append(p)
        return files


class TimeMachineCandidateGenerator:
    """Engine 2: Git Time-Machine Miner (Blueprint Section 2.3 B)."""

    def __init__(self, *, min_lines: int = 15, max_lines: int = 120) -> None:
        self.min_lines = min_lines
        self.max_lines = max_lines

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        root = Path(repo_config.repo_path).resolve()
        log_proc = subprocess.run(
            ["git", "-C", str(root), "log", "--no-merges", "--format=%H %s", "-n", "100"],
            capture_output=True,
            text=True,
            check=True,
        )
        src_prefixes = tuple(s.rstrip("/") + "/" for s in repo_config.source_roots)
        test_prefixes = tuple(t.rstrip("/") + "/" for t in repo_config.test_roots)

        for line in log_proc.stdout.splitlines():
            if not line.strip():
                continue
            commit_hash, _, subject = line.partition(" ")
            numstat = subprocess.run(
                ["git", "-C", str(root), "show", "--numstat", "--format=", commit_hash],
                capture_output=True,
                text=True,
                check=True,
            )
            has_src = False
            has_test = False
            total_changed = 0
            for stat_line in numstat.stdout.splitlines():
                parts = stat_line.split("\t")
                if len(parts) != 3:
                    continue
                add_s, del_s, fpath = parts
                if add_s == "-" or del_s == "-":
                    continue
                total_changed += int(add_s) + int(del_s)
                if fpath.startswith(src_prefixes) and fpath.endswith(".py"):
                    has_src = True
                if fpath.startswith(test_prefixes) and Path(fpath).name.startswith("test_"):
                    has_test = True

            if has_src and has_test and self.min_lines <= total_changed <= self.max_lines:
                parent_proc = subprocess.run(
                    ["git", "-C", str(root), "rev-parse", f"{commit_hash}~1"],
                    capture_output=True,
                    text=True,
                )
                if parent_proc.returncode != 0:
                    continue
                parent_commit = parent_proc.stdout.strip()
                diff_proc = subprocess.run(
                    ["git", "-C", str(root), "diff", f"{parent_commit}..{commit_hash}"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                gold_patch, test_patch = self.split_commit_diff(
                    diff_proc.stdout, src_prefixes=src_prefixes, test_prefixes=test_prefixes
                )
                if gold_patch and test_patch:
                    return CandidatePatches(
                        base_patch="",
                        gold_patch=gold_patch,
                        test_patch=test_patch,
                        base_commit_override=parent_commit,
                        candidate_summary=subject.strip(),
                        raw_problem_statement=(
                            f"Implement the requested repository change: {subject.strip()}"
                        ),
                        category=BehavioralCategory.ERROR_HANDLING_EDGE_CASES,
                        difficulty="hard",
                    )

        raise RuntimeError(
            f"No historical commit matched Time-Machine criteria ({self.min_lines}-{self.max_lines} lines) in {root}."
        )

    @staticmethod
    def split_commit_diff(
        full_diff: str,
        *,
        src_prefixes: tuple[str, ...] = ("src/",),
        test_prefixes: tuple[str, ...] = ("tests/",),
    ) -> tuple[str, str]:
        """Split a git commit diff into `gold.patch` (source hunks) and `test.patch` (test hunks)."""
        sections: list[str] = []
        current: list[str] = []
        for line in full_diff.splitlines(keepends=True):
            if line.startswith("diff --git ") and current:
                sections.append("".join(current))
                current = [line]
            else:
                current.append(line)
        if current:
            sections.append("".join(current))

        gold_sections: list[str] = []
        test_sections: list[str] = []
        for sec in sections:
            first_line = sec.splitlines()[0]
            # Format: diff --git a/path b/path
            tokens = first_line.split()
            rel = tokens[-1][2:] if len(tokens) >= 4 and tokens[-1].startswith("b/") else ""
            if rel.startswith(test_prefixes) and Path(rel).name.startswith("test_"):
                test_sections.append(sec)
            elif rel.startswith(src_prefixes):
                gold_sections.append(sec)

        return normalize_patch("".join(gold_sections)), normalize_patch("".join(test_sections))


class RuleMixerCandidateGenerator:
    """Engine 3: Parametric Rule-Mixer DSL (Blueprint Section 2.3 C)."""

    CONSTRAINTS = (
        "mutually_exclusive_flags",  # Constraint A: --json vs --csv
        "conditional_requirement",   # Constraint B: --ssl-cert requires --ssl-key
        "cascading_fallback",        # Constraint C: CLI Flag > Env Var > Config Dict > Default
        "boundary_coercion",         # Constraint D: range-bounded integer lists
    )

    def __init__(self, *, seed: int = 42, target_module_rel: str = "src/click/rule_constraints.py") -> None:
        self.seed = seed
        self.target_module_rel = target_module_rel

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        rng = random.Random(self.seed)
        selected = rng.sample(self.CONSTRAINTS, k=2)
        root = Path(repo_config.repo_path).resolve()
        target_rel = self._pick_module_path(repo_config)
        target_abs = root / target_rel
        existing_text = target_abs.read_text(encoding="utf-8") if target_abs.exists() else ""

        impl_block = (
            "\n\n"
            "def validate_cli_constraints(\n"
            "    *, json_flag: bool = False, csv_flag: bool = False,\n"
            "    ssl_cert: str | None = None, ssl_key: str | None = None,\n"
            "    cli_timeout: int | None = None, env_timeout: str | None = None,\n"
            "    config_timeout: int | None = None, ports: list[str | int] | None = None,\n"
            ") -> dict[str, object]:\n"
            "    if json_flag and csv_flag:\n"
            '        raise ValueError("Mutually exclusive options: --json and --csv")\n'
            "    if ssl_cert and not ssl_key:\n"
            '        raise ValueError("--ssl-cert requires --ssl-key")\n'
            "    resolved_timeout = 30\n"
            "    if cli_timeout is not None:\n"
            "        resolved_timeout = int(cli_timeout)\n"
            "    elif env_timeout is not None:\n"
            "        resolved_timeout = int(env_timeout)\n"
            "    elif config_timeout is not None:\n"
            "        resolved_timeout = int(config_timeout)\n"
            "    coerced_ports: list[int] = []\n"
            "    for p in ports or []:\n"
            "        val = int(p)\n"
            "        if not (1 <= val <= 65535):\n"
            '            raise ValueError(f"Port out of range: {val}")\n'
            "        coerced_ports.append(val)\n"
            '    return {"timeout": resolved_timeout, "ports": coerced_ports}\n'
        )
        new_text = (existing_text.rstrip() + impl_block).lstrip("\n") + "\n"
        gold_patch = _unified_diff(
            target_rel, existing_text, new_text, is_new=not target_abs.exists()
        )

        module_import = target_rel[:-3].replace("/", ".")
        test_rel = "tests/test_rule_mixer_constraints.py"
        test_code = (
            "import unittest\n"
            f"from {module_import} import validate_cli_constraints\n\n"
            "class TestRuleMixerConstraints(unittest.TestCase):\n"
            "    def test_mutually_exclusive_flags(self):\n"
            "        with self.assertRaises(ValueError):\n"
            "            validate_cli_constraints(json_flag=True, csv_flag=True)\n\n"
            "    def test_conditional_ssl_requirement(self):\n"
            "        with self.assertRaises(ValueError):\n"
            '            validate_cli_constraints(ssl_cert="cert.pem", ssl_key=None)\n\n'
            "    def test_cascading_fallback_priority(self):\n"
            "        res = validate_cli_constraints(\n"
            '            cli_timeout=None, env_timeout="45", config_timeout=60\n'
            "        )\n"
            '        self.assertEqual(res["timeout"], 45)\n'
            "        res_cli = validate_cli_constraints(\n"
            '            cli_timeout=10, env_timeout="45", config_timeout=60\n'
            "        )\n"
            '        self.assertEqual(res_cli["timeout"], 10)\n\n'
            "    def test_boundary_port_coercion(self):\n"
            '        res = validate_cli_constraints(ports=["80", 443])\n'
            '        self.assertEqual(res["ports"], [80, 443])\n'
            "        with self.assertRaises(ValueError):\n"
            "            validate_cli_constraints(ports=[70000])\n"
        )
        test_patch = _unified_diff(test_rel, "", test_code, is_new=True)

        return CandidatePatches(
            base_patch="",
            gold_patch=gold_patch,
            test_patch=test_patch,
            candidate_summary=(
                f"Enforce parametric CLI constraints ({', '.join(selected)}) in `{target_rel}`."
            ),
            raw_problem_statement=(
                f"Implement `validate_cli_constraints` in `{target_rel}` supporting:\n"
                "1. Mutually exclusive `--json` vs `--csv` flags (raising `ValueError`).\n"
                "2. Conditional requirement where `--ssl-cert` requires `--ssl-key`.\n"
                "3. Cascading timeout resolution (`cli_timeout` > `env_timeout` > `config_timeout` > default 30).\n"
                "4. Boundary coercion for integer port lists in `[1, 65535]`."
            ),
            category=BehavioralCategory.CLI_ARGUMENT_PARSING,
            difficulty="hard",
        )

    def _pick_module_path(self, repo_config: RepoConfig) -> str:
        if repo_config.source_roots:
            root_prefix = repo_config.source_roots[0].rstrip("/")
            return f"{root_prefix}/rule_constraints.py"
        return self.target_module_rel


class TriModeCandidateGenerator:
    """Dispatches candidate generation across Ablation, Time-Machine, and Rule-Mixer."""

    def __init__(
        self,
        *,
        ablation: AblationCandidateGenerator | None = None,
        timemachine: TimeMachineCandidateGenerator | None = None,
        rulemixer: RuleMixerCandidateGenerator | None = None,
    ) -> None:
        self.ablation = ablation or AblationCandidateGenerator()
        self.timemachine = timemachine or TimeMachineCandidateGenerator()
        self.rulemixer = rulemixer or RuleMixerCandidateGenerator()

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        if mode == GenerationMode.ABLATION:
            return self.ablation.generate_candidate(mode=mode, repo_config=repo_config)
        if mode == GenerationMode.TIMEMACHINE:
            return self.timemachine.generate_candidate(mode=mode, repo_config=repo_config)
        if mode == GenerationMode.RULEMIXER:
            return self.rulemixer.generate_candidate(mode=mode, repo_config=repo_config)
        raise ValueError(f"Unsupported GenerationMode: {mode!r}")
