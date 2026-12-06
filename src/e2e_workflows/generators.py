"""Tri-Mode Task Generation Engines (Ablation, Git Time-Machine, Rule-Mixer)."""

from __future__ import annotations

import ast
import difflib
import itertools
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

    @staticmethod
    def _is_test(path: str, prefixes: tuple[str, ...]) -> bool:
        name = Path(path).name
        return path.startswith(prefixes) and (
            name.startswith("test_") and name.endswith(".py")
            or name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".test.js", ".spec.js"))
        )

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        root = Path(repo_config.repo_path).resolve()
        log_proc = subprocess.run(
            ["git", "-C", str(root), "log", "--no-merges", "--format=%H %s", "-n", "100", repo_config.base_commit],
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
                is_test = self._is_test(fpath, test_prefixes)
                suffixes = (".ts", ".tsx", ".js", ".jsx") if repo_config.language == "typescript" else (".py",)
                if is_test:
                    has_test = True
                elif fpath.startswith(src_prefixes) and fpath.endswith(suffixes):
                    has_src = True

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
            tokens = first_line.split()
            rel = tokens[-1][2:] if len(tokens) >= 4 and tokens[-1].startswith("b/") else ""
            if TimeMachineCandidateGenerator._is_test(rel, test_prefixes):
                test_sections.append(sec)
            elif rel.startswith(src_prefixes):
                gold_sections.append(sec)

        return normalize_patch("".join(gold_sections)), normalize_patch("".join(test_sections))


class RuleMixerCandidateGenerator:
    """Engine 3: Parametric Rule-Mixer DSL (Blueprint Section 2.3 C).

    Supports both Python (`pytest` + `hypothesis`) and TypeScript (`jest`) targets,
    generating distinct implementations/tests per seed with a collectable `base.patch` stub.
    """

    CONSTRAINTS = (
        "mutually_exclusive_flags",
        "conditional_requirement",
        "cascading_fallback",
        "boundary_coercion",
    )

    _MUTEX_PAIRS = (
        ("json_flag", "csv_flag", "--json", "--csv"),
        ("verbose", "quiet", "--verbose", "--quiet"),
        ("yaml_flag", "toml_flag", "--yaml", "--toml"),
        ("dry_run", "force", "--dry-run", "--force"),
        ("stdin_mode", "file_mode", "--stdin", "--file"),
    )
    _CONDITIONAL_PAIRS = (
        ("ssl_cert", "ssl_key", "--ssl-cert", "--ssl-key"),
        ("auth_token", "auth_user", "--auth-token", "--auth-user"),
        ("proxy_host", "proxy_port", "--proxy-host", "--proxy-port"),
        ("output_file", "output_format", "--output-file", "--output-format"),
    )
    _FALLBACK_SPECS = (
        ("timeout", 30),
        ("retries", 3),
        ("max_workers", 4),
        ("batch_size", 100),
    )
    _BOUNDARY_SPECS = (
        ("ports", 1, 65535),
        ("percent", 0, 100),
        ("priority", 1, 10),
        ("ttl", 60, 86400),
    )

    def __init__(self, *, seed: int = 0) -> None:
        self.seed = seed

    def _select_spec(self, seed: int) -> dict[str, object]:
        """Deterministically map `seed` to a distinct constraint combination & parameters."""
        # All 2- and 3-element subsets of CONSTRAINTS (10 distinct rule combinations)
        subsets = list(itertools.combinations(self.CONSTRAINTS, 2)) + list(
            itertools.combinations(self.CONSTRAINTS, 3)
        )
        rng = random.Random(seed)
        # Ensure consecutive seeds walk distinct subsets + parameterizations
        selected = subsets[seed % len(subsets)]
        mutex = self._MUTEX_PAIRS[(seed + rng.randrange(len(self._MUTEX_PAIRS))) % len(self._MUTEX_PAIRS)]
        cond = self._CONDITIONAL_PAIRS[(seed // len(subsets) + rng.randrange(len(self._CONDITIONAL_PAIRS))) % len(self._CONDITIONAL_PAIRS)]
        fallback = self._FALLBACK_SPECS[(seed + 1) % len(self._FALLBACK_SPECS)]
        boundary = self._BOUNDARY_SPECS[(seed * 3 + 1) % len(self._BOUNDARY_SPECS)]
        return {
            "seed": seed,
            "selected": selected,
            "mutex": mutex,
            "cond": cond,
            "fallback": fallback,
            "boundary": boundary,
        }

    def generate_candidate(
        self, *, mode: GenerationMode, repo_config: RepoConfig
    ) -> CandidatePatches:
        spec = self._select_spec(self.seed)
        if repo_config.language.lower() == "typescript":
            return self._generate_typescript(repo_config, spec)
        return self._generate_python(repo_config, spec)

    def _generate_python(
        self, repo_config: RepoConfig, spec: dict[str, object]
    ) -> CandidatePatches:
        seed = int(spec["seed"])  # type: ignore[arg-type]
        selected: tuple[str, ...] = spec["selected"]  # type: ignore[assignment]
        m_a, m_b, m_cli_a, m_cli_b = spec["mutex"]  # type: ignore[misc]
        c_req, c_dep, c_cli_req, c_cli_dep = spec["cond"]  # type: ignore[misc]
        fb_name, fb_default = spec["fallback"]  # type: ignore[misc]
        bd_name, bd_min, bd_max = spec["boundary"]  # type: ignore[misc]

        root_prefix = (
            repo_config.source_roots[0].rstrip("/") if repo_config.source_roots else "src"
        )
        target_rel = f"{root_prefix}/rule_constraints_{seed}.py"
        fn_name = f"validate_cli_rules_{seed}"

        params: list[str] = []
        base_ret: list[str] = []
        gold_body: list[str] = []
        gold_ret: list[str] = []
        gold_defaults_ret: list[str] = []
        spec_lines: list[str] = []

        if "mutually_exclusive_flags" in selected:
            params.extend([f"{m_a}: bool = False", f"{m_b}: bool = False"])
            gold_body.extend(
                [
                    f"    if {m_a} and {m_b}:",
                    f'        raise ValueError("Mutually exclusive options: {m_cli_a} and {m_cli_b}")',
                ]
            )
            gold_ret.append(f'"{m_a}": {m_a}, "{m_b}": {m_b}')
            base_ret.append(f'"{m_a}": False, "{m_b}": False')
            gold_defaults_ret.append(f'"{m_a}": False, "{m_b}": False')
            spec_lines.append(
                f"- Mutually exclusive `{m_cli_a}` (`{m_a}`) and `{m_cli_b}` (`{m_b}`): raise `ValueError` if both are truthy."
            )

        if "conditional_requirement" in selected:
            params.extend([f"{c_req}: str | None = None", f"{c_dep}: str | None = None"])
            gold_body.extend(
                [
                    f"    if {c_req} and not {c_dep}:",
                    f'        raise ValueError("{c_cli_req} requires {c_cli_dep}")',
                ]
            )
            gold_ret.append(f'"{c_req}": {c_req}, "{c_dep}": {c_dep}')
            base_ret.append(f'"{c_req}": None, "{c_dep}": None')
            gold_defaults_ret.append(f'"{c_req}": None, "{c_dep}": None')
            spec_lines.append(
                f"- Conditional requirement: `{c_cli_req}` (`{c_req}`) requires `{c_cli_dep}` (`{c_dep}`), otherwise raise `ValueError`."
            )

        if "cascading_fallback" in selected:
            params.extend(
                [
                    f"cli_{fb_name}: int | None = None",
                    f"env_{fb_name}: str | None = None",
                    f"config_{fb_name}: int | None = None",
                ]
            )
            gold_body.extend(
                [
                    f"    resolved_{fb_name} = {fb_default}",
                    f"    if cli_{fb_name} is not None:",
                    f"        resolved_{fb_name} = int(cli_{fb_name})",
                    f"    elif env_{fb_name} is not None:",
                    f"        resolved_{fb_name} = int(env_{fb_name})",
                    f"    elif config_{fb_name} is not None:",
                    f"        resolved_{fb_name} = int(config_{fb_name})",
                ]
            )
            gold_ret.append(f'"{fb_name}": resolved_{fb_name}')
            base_ret.append(f'"{fb_name}": None')
            gold_defaults_ret.append(f'"{fb_name}": {fb_default}')
            spec_lines.append(
                f"- Cascading fallback for `{fb_name}`: `cli_{fb_name}` > `env_{fb_name}` > `config_{fb_name}` > default `{fb_default}`."
            )

        if "boundary_coercion" in selected:
            params.append(f"{bd_name}: list[str | int] | None = None")
            gold_body.extend(
                [
                    f"    coerced_{bd_name}: list[int] = []",
                    f"    for item in {bd_name} or []:",
                    "        val = int(item)",
                    f"        if not ({bd_min} <= val <= {bd_max}):",
                    f'            raise ValueError(f"{bd_name} value out of range [{bd_min}, {bd_max}]: {{val}}")',
                    f"        coerced_{bd_name}.append(val)",
                ]
            )
            gold_ret.append(f'"{bd_name}": coerced_{bd_name}')
            base_ret.append(f'"{bd_name}": []')
            gold_defaults_ret.append(f'"{bd_name}": []')
            spec_lines.append(
                f"- Boundary coercion for `{bd_name}`: coerce each element to `int` and enforce `[{bd_min}, {bd_max}]` (raise `ValueError` if out of range)."
            )

        sig_params = ", ".join(params)
        base_source = (
            f"def {fn_name}(*, {sig_params}) -> dict[str, object]:\n"
            f'    """Validate parametric CLI constraints (rule set #{seed})."""\n'
            f"    return {{{', '.join(base_ret)}}}\n"
        )
        gold_source = (
            f"def {fn_name}(*, {sig_params}) -> dict[str, object]:\n"
            f'    """Validate parametric CLI constraints (rule set #{seed})."""\n'
            + "\n".join(gold_body)
            + f"\n    return {{{', '.join(gold_ret)}}}\n"
        )

        base_patch = _unified_diff(target_rel, "", base_source, is_new=True)
        gold_patch = _unified_diff(target_rel, base_source, gold_source, is_new=False)

        module_import = target_rel[:-3].replace("/", ".")
        test_rel = f"tests/test_rule_mixer_{seed}.py"
        test_parts = [
            "import pytest",
            "from hypothesis import given, settings, strategies as st",
            f"from {module_import} import {fn_name}",
            "",
            f"def test_defaults_{seed}():",
            f"    res = {fn_name}()",
            f"    assert res == {{{', '.join(gold_defaults_ret)}}}",
            "",
        ]

        if "mutually_exclusive_flags" in selected:
            test_parts.extend(
                [
                    f"def test_mutex_{m_a}_{m_b}():",
                    "    with pytest.raises(ValueError) as exc:",
                    f"        {fn_name}({m_a}=True, {m_b}=True)",
                    f'    assert str(exc.value) == "Mutually exclusive options: {m_cli_a} and {m_cli_b}"',
                    f"    res = {fn_name}({m_a}=True, {m_b}=False)",
                    f'    assert res["{m_a}"] is True',
                    f'    assert res["{m_b}"] is False',
                    f"    res2 = {fn_name}({m_a}=False, {m_b}=True)",
                    f'    assert res2["{m_a}"] is False',
                    f'    assert res2["{m_b}"] is True',
                    "",
                    "@settings(max_examples=15)",
                    "@given(a=st.booleans(), b=st.booleans())",
                    f"def test_prop_mutex_{m_a}_{m_b}(a, b):",
                    "    if a and b:",
                    f'        with pytest.raises(ValueError, match="{m_cli_b}"):',
                    f"            {fn_name}({m_a}=a, {m_b}=b)",
                    "    else:",
                    f"        res = {fn_name}({m_a}=a, {m_b}=b)",
                    f'        assert res["{m_a}"] is a and res["{m_b}"] is b',
                    "",
                ]
            )

        if "conditional_requirement" in selected:
            test_parts.extend(
                [
                    f"def test_conditional_{c_req}_requires_{c_dep}():",
                    "    with pytest.raises(ValueError) as exc:",
                    f'        {fn_name}({c_req}="val", {c_dep}=None)',
                    f'    assert str(exc.value) == "{c_cli_req} requires {c_cli_dep}"',
                    f'    res = {fn_name}({c_req}="val", {c_dep}="dep")',
                    f'    assert res["{c_req}"] == "val"',
                    f'    assert res["{c_dep}"] == "dep"',
                    f'    res_none = {fn_name}({c_req}=None, {c_dep}="dep")',
                    f'    assert res_none["{c_req}"] is None',
                    f'    assert res_none["{c_dep}"] == "dep"',
                    "",
                    "@settings(max_examples=15)",
                    "@given(req=st.text(min_size=1, max_size=12))",
                    f"def test_prop_conditional_{c_req}(req):",
                    f'    with pytest.raises(ValueError, match="{c_cli_req}"):',
                    f"        {fn_name}({c_req}=req, {c_dep}=None)",
                    "",
                ]
            )

        if "cascading_fallback" in selected:
            test_parts.extend(
                [
                    f"def test_cascading_fallback_{fb_name}():",
                    f"    assert {fn_name}()[\"{fb_name}\"] == {fb_default}",
                    f'    assert {fn_name}(config_{fb_name}=77)[\"{fb_name}\"] == 77',
                    f'    assert {fn_name}(env_{fb_name}="55", config_{fb_name}=77)[\"{fb_name}\"] == 55',
                    f'    assert {fn_name}(cli_{fb_name}=12, env_{fb_name}="55", config_{fb_name}=77)[\"{fb_name}\"] == 12',
                    "",
                    "@settings(max_examples=15)",
                    "@given(cli_v=st.integers(1, 500), env_v=st.integers(1, 500), cfg_v=st.integers(1, 500))",
                    f"def test_prop_cascading_{fb_name}(cli_v, env_v, cfg_v):",
                    f'    assert {fn_name}(cli_{fb_name}=cli_v, env_{fb_name}=str(env_v), config_{fb_name}=cfg_v)["{fb_name}"] == cli_v',
                    f'    assert {fn_name}(env_{fb_name}=str(env_v), config_{fb_name}=cfg_v)["{fb_name}"] == env_v',
                    "",
                ]
            )

        if "boundary_coercion" in selected:
            mid = (bd_min + bd_max) // 2
            test_parts.extend(
                [
                    f"def test_boundary_coercion_{bd_name}():",
                    f'    res = {fn_name}({bd_name}=[str({bd_min}), {mid}, {bd_max}])',
                    f'    assert res["{bd_name}"] == [{bd_min}, {mid}, {bd_max}]',
                    f'    with pytest.raises(ValueError, match="{bd_name} value out of range"):',
                    f"        {fn_name}({bd_name}=[{bd_max + 1}])",
                    f'    with pytest.raises(ValueError, match="{bd_name} value out of range"):',
                    f"        {fn_name}({bd_name}=[{bd_min - 1}])",
                    "",
                    "@settings(max_examples=15)",
                    f"@given(valid=st.integers(min_value={bd_min}, max_value={bd_max}))",
                    f"def test_prop_boundary_valid_{bd_name}(valid):",
                    f'    assert {fn_name}({bd_name}=[str(valid)])["{bd_name}"] == [valid]',
                    "",
                    "@settings(max_examples=15)",
                    f"@given(bad=st.one_of(st.integers(max_value={bd_min - 1}), st.integers(min_value={bd_max + 1})))",
                    f"def test_prop_boundary_invalid_{bd_name}(bad):",
                    f'    with pytest.raises(ValueError, match="{bd_name} value out of range"):',
                    f"        {fn_name}({bd_name}=[bad])",
                    "",
                ]
            )

        test_code = "\n".join(test_parts)
        test_patch = _unified_diff(test_rel, "", test_code, is_new=True)

        return CandidatePatches(
            base_patch=base_patch,
            gold_patch=gold_patch,
            test_patch=test_patch,
            candidate_summary=(
                f"Implement `{fn_name}` ({', '.join(selected)}) in `{target_rel}`."
            ),
            raw_problem_statement=(
                f"Complete `{fn_name}` in `{target_rel}` to enforce the following CLI rules:\n"
                + "\n".join(spec_lines)
            ),
            category=BehavioralCategory.CLI_ARGUMENT_PARSING,
            difficulty="hard" if len(selected) >= 3 else "medium",
        )

    def _generate_typescript(
        self, repo_config: RepoConfig, spec: dict[str, object]
    ) -> CandidatePatches:
        """Generate TypeScript implementation + Jest test patch for TypeScript repos (e.g. colinhacks/zod)."""
        seed = int(spec["seed"])  # type: ignore[arg-type]
        selected: tuple[str, ...] = spec["selected"]  # type: ignore[assignment]
        m_a, m_b, m_cli_a, m_cli_b = spec["mutex"]  # type: ignore[misc]
        c_req, c_dep, c_cli_req, c_cli_dep = spec["cond"]  # type: ignore[misc]
        fb_name, fb_default = spec["fallback"]  # type: ignore[misc]
        bd_name, bd_min, bd_max = spec["boundary"]  # type: ignore[misc]

        src_root = self._pick_ts_src_root(repo_config)
        target_rel = f"{src_root}/ruleConstraints_{seed}.ts"
        fn_name = f"validateSchemaRules_{seed}"
        input_iface = f"RuleInput_{seed}"
        output_iface = f"RuleOutput_{seed}"

        iface_in: list[str] = []
        iface_out: list[str] = []
        base_ret: list[str] = []
        gold_body: list[str] = []
        gold_ret: list[str] = []
        spec_lines: list[str] = []
        jest_tests: list[str] = []

        if "mutually_exclusive_flags" in selected:
            iface_in.extend([f"  {m_a}?: boolean;", f"  {m_b}?: boolean;"])
            iface_out.extend([f"  {m_a}: boolean;", f"  {m_b}: boolean;"])
            base_ret.extend([f"    {m_a}: false,", f"    {m_b}: false,"])
            gold_body.extend(
                [
                    f"  const flagA = Boolean(input.{m_a});",
                    f"  const flagB = Boolean(input.{m_b});",
                    "  if (flagA && flagB) {",
                    f'    throw new Error("Mutually exclusive options: {m_cli_a} and {m_cli_b}");',
                    "  }",
                ]
            )
            gold_ret.extend([f"    {m_a}: flagA,", f"    {m_b}: flagB,"])
            spec_lines.append(
                f"- Mutually exclusive `{m_cli_a}` (`{m_a}`) and `{m_cli_b}` (`{m_b}`)."
            )
            jest_tests.extend(
                [
                    f'  test("rejects mutually exclusive {m_a} and {m_b}", () => {{',
                    f"    expect(() => {fn_name}({{ {m_a}: true, {m_b}: true }})).toThrow();",
                    f"    const ok = {fn_name}({{ {m_a}: true, {m_b}: false }});",
                    f"    expect(ok.{m_a}).toBe(true);",
                    f"    expect(ok.{m_b}).toBe(false);",
                    "  });",
                ]
            )

        if "conditional_requirement" in selected:
            iface_in.extend([f"  {c_req}?: string;", f"  {c_dep}?: string;"])
            iface_out.extend([f"  {c_req}?: string;", f"  {c_dep}?: string;"])
            gold_body.extend(
                [
                    f"  if (input.{c_req} && !input.{c_dep}) {{",
                    f'    throw new Error("{c_cli_req} requires {c_cli_dep}");',
                    "  }",
                ]
            )
            gold_ret.extend(
                [
                    f"    {c_req}: input.{c_req},",
                    f"    {c_dep}: input.{c_dep},",
                ]
            )
            spec_lines.append(
                f"- Conditional requirement: `{c_cli_req}` (`{c_req}`) requires `{c_cli_dep}` (`{c_dep}`)."
            )
            jest_tests.extend(
                [
                    f'  test("enforces conditional {c_req} -> {c_dep}", () => {{',
                    f'    expect(() => {fn_name}({{ {c_req}: "cert" }})).toThrow();',
                    f'    const ok = {fn_name}({{ {c_req}: "cert", {c_dep}: "key" }});',
                    f'    expect(ok.{c_req}).toBe("cert");',
                    f'    expect(ok.{c_dep}).toBe("key");',
                    "  });",
                ]
            )

        if "cascading_fallback" in selected:
            iface_in.extend(
                [
                    f"  cli_{fb_name}?: number;",
                    f"  env_{fb_name}?: string;",
                    f"  config_{fb_name}?: number;",
                ]
            )
            iface_out.append(f"  {fb_name}: number;")
            base_ret.append(f"    {fb_name}: -1,")
            gold_body.extend(
                [
                    f"  let resolved_{fb_name} = {fb_default};",
                    f"  if (input.cli_{fb_name} !== undefined) {{",
                    f"    resolved_{fb_name} = Number(input.cli_{fb_name});",
                    f"  }} else if (input.env_{fb_name} !== undefined) {{",
                    f"    resolved_{fb_name} = Number(input.env_{fb_name});",
                    f"  }} else if (input.config_{fb_name} !== undefined) {{",
                    f"    resolved_{fb_name} = Number(input.config_{fb_name});",
                    "  }",
                ]
            )
            gold_ret.append(f"    {fb_name}: resolved_{fb_name},")
            spec_lines.append(
                f"- Cascading fallback for `{fb_name}`: `cli_{fb_name}` > `env_{fb_name}` > `config_{fb_name}` > `{fb_default}`."
            )
            jest_tests.extend(
                [
                    f'  test("applies cascading fallback for {fb_name}", () => {{',
                    f"    expect({fn_name}({{}}).{fb_name}).toBe({fb_default});",
                    f'    expect({fn_name}({{ env_{fb_name}: "55", config_{fb_name}: 77 }}).{fb_name}).toBe(55);',
                    f'    expect({fn_name}({{ cli_{fb_name}: 12, env_{fb_name}: "55" }}).{fb_name}).toBe(12);',
                    "  });",
                ]
            )

        if "boundary_coercion" in selected:
            iface_in.append(f"  {bd_name}?: Array<string | number>;")
            iface_out.append(f"  {bd_name}: number[];")
            base_ret.append(f"    {bd_name}: [],")
            gold_body.extend(
                [
                    f"  const coerced_{bd_name}: number[] = [];",
                    f"  for (const raw of input.{bd_name} ?? []) {{",
                    "    const val = Number(raw);",
                    f"    if (!Number.isInteger(val) || val < {bd_min} || val > {bd_max}) {{",
                    f'      throw new Error(`{bd_name} value out of range [{bd_min}, {bd_max}]: ${{raw}}`);',
                    "    }",
                    f"    coerced_{bd_name}.push(val);",
                    "  }",
                ]
            )
            gold_ret.append(f"    {bd_name}: coerced_{bd_name},")
            spec_lines.append(
                f"- Boundary coercion for `{bd_name}` within `[{bd_min}, {bd_max}]`."
            )
            jest_tests.extend(
                [
                    f'  test("coerces and validates {bd_name} bounds", () => {{',
                    f'    expect({fn_name}({{ {bd_name}: ["{bd_min}", {bd_max}] }}).{bd_name}).toEqual([{bd_min}, {bd_max}]);',
                    f"    expect(() => {fn_name}({{ {bd_name}: [{bd_max + 1}] }})).toThrow();",
                    "  });",
                ]
            )

        iface_block = (
            f"export interface {input_iface} {{\n"
            + "\n".join(iface_in)
            + "\n}\n\n"
            + f"export interface {output_iface} {{\n"
            + "\n".join(iface_out)
            + "\n}\n\n"
        )
        base_source = (
            iface_block
            + f"export function {fn_name}(input: {input_iface}): {output_iface} {{\n"
            + "  return {\n"
            + "\n".join(base_ret)
            + "\n  };\n}\n"
        )
        gold_source = (
            iface_block
            + f"export function {fn_name}(input: {input_iface}): {output_iface} {{\n"
            + "\n".join(gold_body)
            + "\n  return {\n"
            + "\n".join(gold_ret)
            + "\n  };\n}\n"
        )

        base_patch = _unified_diff(target_rel, "", base_source, is_new=True)
        gold_patch = _unified_diff(target_rel, base_source, gold_source, is_new=False)

        test_rel = f"{src_root}/__tests__/ruleConstraints_{seed}.test.ts"
        test_code = (
            f'import {{ {fn_name} }} from "../ruleConstraints_{seed}";\n\n'
            f'describe("{fn_name}", () => {{\n'
            + "\n".join(jest_tests)
            + "\n});\n"
        )
        test_patch = _unified_diff(test_rel, "", test_code, is_new=True)

        return CandidatePatches(
            base_patch=base_patch,
            gold_patch=gold_patch,
            test_patch=test_patch,
            candidate_summary=(
                f"Implement `{fn_name}` ({', '.join(selected)}) in `{target_rel}`."
            ),
            raw_problem_statement=(
                f"Implement `{fn_name}` in `{target_rel}` to enforce:\n"
                + "\n".join(spec_lines)
            ),
            category=BehavioralCategory.TYPE_COERCION_VALIDATION,
            difficulty="hard" if len(selected) >= 3 else "medium",
        )

    @staticmethod
    def _pick_ts_src_root(repo_config: RepoConfig) -> str:
        root = Path(repo_config.repo_path)
        for candidate in repo_config.source_roots:
            if (root / candidate).exists():
                return candidate.rstrip("/")
        return "src"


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
