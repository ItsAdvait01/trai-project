"""Unit tests for DockerRunner output parsing and CLI commands."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_workflows.cli import main as cli_main
from e2e_workflows.runners import DockerRunner
from helpers import create_sample_git_repo


def _make_writable_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for root, _, files in os.walk(path):
        for fname in files:
            os.chmod(Path(root) / fname, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(path, ignore_errors=True)


class TestCliAndDockerRunner(unittest.TestCase):
    def test_docker_multistep_output_parsing(self) -> None:
        stdout = (
            "2 passed in 0.1s\n"
            "__E2E_CMD_0_EXIT__:0\n"
            "1 failed in 0.2s\n"
            "__E2E_CMD_1_EXIT__:1\n"
        )
        results = DockerRunner._parse_multistep_output(
            stdout=stdout,
            stderr="AssertionError",
            container_rc=0,
            num_commands=2,
            elapsed=0.3,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].exit_code, 0)
        self.assertIn("2 passed", results[0].stdout)
        self.assertEqual(results[1].exit_code, 1)
        self.assertIn("1 failed", results[1].stdout)

    def test_cli_generate_list_and_verify_bundle(self) -> None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="cli_test_"))
        self.addCleanup(lambda: _make_writable_rmtree(tmp_dir))

        repo_config, patches = create_sample_git_repo(tmp_dir)
        repo_json = tmp_dir / "repo_config.json"
        repo_json.write_text(json.dumps(repo_config.to_dict()), encoding="utf-8")

        cand_json = tmp_dir / "candidate.json"
        cand_json.write_text(
            json.dumps(
                {
                    "base_patch": patches["base_patch"],
                    "gold_patch": patches["gold_patch"],
                    "test_patch": patches["test_patch"],
                    "raw_problem_statement": "Raise ValueError when dividing by zero.",
                }
            ),
            encoding="utf-8",
        )
        tasks_dir = tmp_dir / "tasks"

        rc = cli_main(
            [
                "generate",
                "--task-id",
                "cli-task-1",
                "--mode",
                "ablation",
                "--repo-config",
                str(repo_json),
                "--candidate-file",
                str(cand_json),
                "--tasks-dir",
                str(tasks_dir),
                "--runner",
                "local",
            ]
        )
        self.assertEqual(rc, 0)

        self.assertEqual(
            cli_main(["list-tasks", "--tasks-dir", str(tasks_dir)]),
            0,
        )
        self.assertEqual(
            cli_main(
                ["verify-bundle", "--task-id", "cli-task-1", "--tasks-dir", str(tasks_dir)]
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
