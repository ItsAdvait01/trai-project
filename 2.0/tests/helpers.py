"""Shared test repository builders and diff helpers."""

from __future__ import annotations

import difflib
import subprocess
from pathlib import Path

from e2e_workflows.models import RepoConfig


def make_unified_diff(
    rel_path: str, old_text: str, new_text: str, *, is_new_file: bool = False
) -> str:
    """Create a valid git-compatible unified diff for a single file."""
    old_lines = [] if is_new_file else old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    fromfile = "/dev/null" if is_new_file else f"a/{rel_path}"
    tofile = f"b/{rel_path}"
    diff_lines = list(
        difflib.unified_diff(old_lines, new_lines, fromfile=fromfile, tofile=tofile)
    )
    if is_new_file:
        header = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
    else:
        header = f"diff --git a/{rel_path} b/{rel_path}\n"
    return header + "".join(diff_lines)


def create_sample_git_repo(root: Path) -> tuple[RepoConfig, dict[str, str]]:
    """Initialize a real git repository with baseline math module and existing tests."""
    repo_dir = root / "sample_repo"
    (repo_dir / "src").mkdir(parents=True, exist_ok=True)
    (repo_dir / "tests").mkdir(parents=True, exist_ok=True)

    init_src = ""
    calc_base = (
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n"
        "\n"
        "def divide(a: float, b: float) -> float:\n"
        "    return a / b\n"
    )
    existing_test = (
        "import unittest\n"
        "from src.calculator import add\n\n"
        "class TestExisting(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n"
    )

    (repo_dir / "src" / "__init__.py").write_text(init_src, encoding="utf-8")
    (repo_dir / "src" / "calculator.py").write_text(calc_base, encoding="utf-8")
    (repo_dir / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (repo_dir / "tests" / "test_existing.py").write_text(existing_test, encoding="utf-8")

    subprocess.run(["git", "init", "--quiet"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "initial"], cwd=str(repo_dir), check=True)
    base_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_dir),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    # Base patch adds a small docstring/comment to prove base.patch is mounted & applied
    calc_with_base_patch = (
        '"""Calculator utilities."""\n' + calc_base
    )
    base_patch = make_unified_diff("src/calculator.py", calc_base, calc_with_base_patch)

    # Gold patch fixes divide-by-zero using a private helper `_validate_divisor`
    calc_gold = (
        '"""Calculator utilities."""\n'
        "def _validate_divisor(b: float) -> None:\n"
        "    if b == 0:\n"
        '        raise ValueError("divisor cannot be zero")\n\n'
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n"
        "\n"
        "def divide(a: float, b: float) -> float:\n"
        "    _validate_divisor(b)\n"
        "    return a / b\n"
    )
    gold_patch = make_unified_diff("src/calculator.py", calc_with_base_patch, calc_gold)

    # Test patch verifies divide(1, 0) raises ValueError
    new_test = (
        "import unittest\n"
        "from src.calculator import divide\n\n"
        "class TestDivideZero(unittest.TestCase):\n"
        "    def test_divide_by_zero_raises_value_error(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            divide(10, 0)\n"
        "        self.assertEqual(divide(10, 2), 5.0)\n"
    )
    test_patch = make_unified_diff("tests/test_divide_task.py", "", new_test, is_new_file=True)

    repo_config = RepoConfig(
        repo_id="sample-calc",
        repo_path=str(repo_dir),
        base_commit=base_commit,
        docker_image="python:3.11-slim",
        test_cmd="python -m unittest tests/test_divide_task.py",
        full_suite_cmd="python -m unittest discover -s tests",
        mutmut_cmd_template="echo Killed: 9 && echo Survived: 1",
        mutmut_results_cmd="echo Killed: 9 && echo Survived: 1",
        source_roots=("src",),
    )
    patches = {
        "base_patch": base_patch,
        "gold_patch": gold_patch,
        "test_patch": test_patch,
        "calc_with_base_patch": calc_with_base_patch,
    }
    return repo_config, patches
