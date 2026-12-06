"""Execution runners (Docker, Local subprocess) and Gate 4 mutmut runner."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from e2e_workflows.models import MutmutReport, RepoConfig
from e2e_workflows.patches import normalize_patch, touched_files_from_diff


@dataclass
class CommandResult:
    """Outcome of running a command inside an isolated environment."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    timed_out: bool = False
    patch_apply_failed: bool = False


class ExecutionRunner(Protocol):
    """Protocol for running patches + commands in an isolated fresh environment."""

    def run_steps(
        self,
        *,
        repo_config: RepoConfig,
        patches: list[tuple[str, str]],
        commands: list[str],
        timeout_seconds: int = 300,
    ) -> list[CommandResult]:
        """Materialize base_commit, apply named patches in order, and run commands sequentially.

        `patches` is a list of `(label, unified_diff_text)`.
        If applying a patch fails, returns a single `CommandResult(patch_apply_failed=True, ...)`.
        """
        ...


def _force_remove_readonly(func, path, exc_info) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _checkout_repo_snapshot(repo_path: str, base_commit: str, dest_dir: Path) -> None:
    """Create a clean checkout of `repo_path` at `base_commit` inside `dest_dir`."""
    src = Path(repo_path).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    if (src / ".git").exists():
        archive_path = dest_dir.parent / f".__archive_{dest_dir.name}.zip"
        try:
            archive_proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(src),
                    "archive",
                    "--format=zip",
                    "-o",
                    str(archive_path),
                    base_commit,
                ],
                capture_output=True,
                text=True,
            )
            if archive_proc.returncode != 0:
                raise RuntimeError(
                    f"git archive {base_commit!r} failed for {src}: {archive_proc.stderr.strip()}"
                )
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(dest_dir)
        finally:
            archive_path.unlink(missing_ok=True)
    else:
        shutil.copytree(src, dest_dir, dirs_exist_ok=True)


def _apply_patch_git(workdir: Path, label: str, patch_text: str) -> CommandResult | None:
    """Apply a unified diff inside `workdir` using `git apply`. Returns CommandResult on failure."""
    normalized = normalize_patch(patch_text)
    if not normalized:
        return None
    patch_file = workdir / f".__apply_{label}.patch"
    patch_file.write_text(normalized, encoding="utf-8", newline="\n")
    try:
        proc = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", str(patch_file)],
            cwd=str(workdir),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return CommandResult(
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=f"Failed to apply {label} patch: {proc.stderr.strip()}",
                patch_apply_failed=True,
            )
        return None
    finally:
        patch_file.unlink(missing_ok=True)


class LocalSubprocessRunner:
    """Runs isolated git-checkout + patch + command sequences locally."""

    def __init__(self, *, python_executable: str | None = None) -> None:
        self.python_executable = python_executable or sys.executable

    def run_steps(
        self,
        *,
        repo_config: RepoConfig,
        patches: list[tuple[str, str]],
        commands: list[str],
        timeout_seconds: int = 300,
    ) -> list[CommandResult]:
        tmp_dir = Path(tempfile.mkdtemp(prefix="e2e_local_run_"))
        workdir = tmp_dir / "repo"
        try:
            _checkout_repo_snapshot(repo_config.repo_path, repo_config.base_commit, workdir)
            for label, patch_text in patches:
                err = _apply_patch_git(workdir, label, patch_text)
                if err is not None:
                    return [err]

            results: list[CommandResult] = []
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            python_dir = str(Path(self.python_executable).parent)
            env["PATH"] = python_dir + os.pathsep + env.get("PATH", "")

            for command in commands:
                resolved_cmd = self._resolve_command(command)
                start = time.monotonic()
                try:
                    proc = subprocess.run(
                        resolved_cmd,
                        cwd=str(workdir),
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=timeout_seconds,
                        env=env,
                    )
                    elapsed = time.monotonic() - start
                    results.append(
                        CommandResult(
                            exit_code=proc.returncode,
                            stdout=proc.stdout,
                            stderr=proc.stderr,
                            duration_seconds=elapsed,
                        )
                    )
                    if proc.returncode != 0:
                        break
                except subprocess.TimeoutExpired as exc:
                    elapsed = time.monotonic() - start
                    results.append(
                        CommandResult(
                            exit_code=124,
                            stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                            stderr=f"Command timed out after {timeout_seconds}s",
                            duration_seconds=elapsed,
                            timed_out=True,
                        )
                    )
                    break
            return results
        finally:
            shutil.rmtree(tmp_dir, onerror=_force_remove_readonly)

    def _resolve_command(self, command: str) -> str:
        # Ensure `python` / `pytest` map reliably to active interpreter on Windows/venv
        tokens = command.strip().split(maxsplit=1)
        if not tokens:
            return command
        head = tokens[0]
        rest = tokens[1] if len(tokens) > 1 else ""
        if head in {"python", "python3"}:
            return f'"{self.python_executable}" {rest}'.strip()
        if head == "pytest":
            return f'"{self.python_executable}" -m pytest {rest}'.strip()
        if head == "mutmut":
            return f'"{self.python_executable}" -m mutmut {rest}'.strip()
        return command


class DockerRunner:
    """Runs isolated patch + command sequences inside fresh ephemeral Docker containers."""

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        network_disabled: bool = True,
    ) -> None:
        self.docker_bin = docker_bin
        self.network_disabled = network_disabled

    def run_steps(
        self,
        *,
        repo_config: RepoConfig,
        patches: list[tuple[str, str]],
        commands: list[str],
        timeout_seconds: int = 300,
    ) -> list[CommandResult]:
        if shutil.which(self.docker_bin) is None:
            raise RuntimeError(
                f"Docker binary {self.docker_bin!r} not found on PATH. "
                "Ensure Docker Desktop / Docker Engine is running or use LocalSubprocessRunner."
            )

        tmp_dir = Path(tempfile.mkdtemp(prefix="e2e_docker_run_"))
        ro_repo = tmp_dir / "repo_ro"
        patches_dir = tmp_dir / "patches"
        patches_dir.mkdir(parents=True, exist_ok=True)

        try:
            _checkout_repo_snapshot(repo_config.repo_path, repo_config.base_commit, ro_repo)

            patch_entries: list[str] = []
            for idx, (label, patch_text) in enumerate(patches):
                normalized = normalize_patch(patch_text)
                if not normalized:
                    continue
                fname = f"{idx:02d}_{label}.patch"
                (patches_dir / fname).write_text(normalized, encoding="utf-8", newline="\n")
                patch_entries.append(fname)

            # Build shell script that copies read-only repo into /workspace, applies patches, and runs commands
            results: list[CommandResult] = []
            script_lines = [
                "set -e",
                "mkdir -p /workspace",
                "cp -a /repo_ro/. /workspace/",
                "cd /workspace",
            ]
            for fname in patch_entries:
                script_lines.append(
                    f"git apply --whitespace=nowarn /patches/{shlex.quote(fname)} || exit 99"
                )

            # Run commands inside a single fresh container so state from step N carries to step N+1,
            # while capturing per-command delimiters and exit codes.
            for idx, cmd in enumerate(commands):
                marker = f"__E2E_CMD_{idx}_EXIT__"
                script_lines.append("set +e")
                script_lines.append(cmd)
                script_lines.append("rc=$?")
                script_lines.append(f'echo "{marker}:$rc"')
                script_lines.append('if [ "$rc" -ne 0 ]; then exit 0; fi')

            container_script = "\n".join(script_lines)
            docker_cmd = [
                self.docker_bin,
                "run",
                "--rm",
                "--mount",
                f"type=bind,source={ro_repo},target=/repo_ro,readonly",
                "--mount",
                f"type=bind,source={patches_dir},target=/patches,readonly",
                "-w",
                "/workspace",
                "--memory",
                repo_config.memory_limit,
                "--cpus",
                repo_config.cpus,
            ]
            if self.network_disabled:
                docker_cmd.extend(["--network", "none"])
            docker_cmd.extend(
                [repo_config.docker_image, "sh", "-c", container_script]
            )

            start = time.monotonic()
            try:
                proc = subprocess.run(
                    docker_cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                return [
                    CommandResult(
                        exit_code=124,
                        stderr=f"Docker container timed out after {timeout_seconds}s",
                        duration_seconds=time.monotonic() - start,
                        timed_out=True,
                    )
                ]

            elapsed = time.monotonic() - start
            if proc.returncode == 99:
                return [
                    CommandResult(
                        exit_code=99,
                        stdout=proc.stdout,
                        stderr=proc.stderr or "git apply failed inside container",
                        duration_seconds=elapsed,
                        patch_apply_failed=True,
                    )
                ]

            results = self._parse_multistep_output(
                proc.stdout, proc.stderr, proc.returncode, len(commands), elapsed
            )
            return results
        finally:
            shutil.rmtree(tmp_dir, onerror=_force_remove_readonly)

    @staticmethod
    def _parse_multistep_output(
        stdout: str,
        stderr: str,
        container_rc: int,
        num_commands: int,
        elapsed: float,
    ) -> list[CommandResult]:
        if num_commands == 0:
            return []
        results: list[CommandResult] = []
        remaining = stdout
        for idx in range(num_commands):
            marker = f"__E2E_CMD_{idx}_EXIT__:"
            pos = remaining.find(marker)
            if pos == -1:
                results.append(
                    CommandResult(
                        exit_code=container_rc or 1,
                        stdout=remaining,
                        stderr=stderr,
                        duration_seconds=elapsed,
                    )
                )
                break
            chunk = remaining[:pos]
            after = remaining[pos + len(marker) :]
            nl = after.find("\n")
            if nl == -1:
                rc_str, remaining = after.strip(), ""
            else:
                rc_str, remaining = after[:nl].strip(), after[nl + 1 :]
            rc = int(rc_str) if rc_str.isdigit() else 1
            results.append(
                CommandResult(
                    exit_code=rc,
                    stdout=chunk,
                    stderr=stderr if rc != 0 else "",
                    duration_seconds=elapsed,
                )
            )
            if rc != 0:
                break
        return results


class MutmutRunner:
    """Runs Gate 4 mutmut mutation audit and parses score & surviving mutants."""

    _KILLED_RE = re.compile(r"killed\s*[:=]\s*(\d+)", re.IGNORECASE)
    _SURVIVED_RE = re.compile(r"survived\s*[:=]\s*(\d+)", re.IGNORECASE)
    _TIMEOUT_RE = re.compile(r"timeout\s*[:=]\s*(\d+)", re.IGNORECASE)
    _SUSPICIOUS_RE = re.compile(r"suspicious\s*[:=]\s*(\d+)", re.IGNORECASE)
    _SKIPPED_RE = re.compile(r"skipped\s*[:=]\s*(\d+)", re.IGNORECASE)
    _EMOJI_HEADER_RE = re.compile(
        r"(Killed|Survived|Timeout|Suspicious|Skipped)[^\n(]*\((\d+)\)",
        re.IGNORECASE,
    )
    _LEGEND_RE = re.compile(r"🎉\s*(\d+)\s*.*?🙁\s*(\d+)")

    def run_audit(
        self,
        *,
        runner: ExecutionRunner,
        repo_config: RepoConfig,
        base_patch: str,
        gold_patch: str,
        test_patch: str,
        threshold: float = 0.80,
        timeout_seconds: int = 300,
    ) -> MutmutReport:
        mutated_paths = self._select_mutated_paths(repo_config, gold_patch)
        paths_arg = ",".join(mutated_paths)
        mutmut_run_cmd = repo_config.mutmut_cmd_template.format(paths=paths_arg)
        mutmut_results_cmd = repo_config.mutmut_results_cmd

        cmd_results = runner.run_steps(
            repo_config=repo_config,
            patches=[
                ("base", base_patch),
                ("gold", gold_patch),
                ("test", test_patch),
            ],
            commands=[mutmut_run_cmd, mutmut_results_cmd],
            timeout_seconds=timeout_seconds,
        )

        # Note: `mutmut run` may return non-zero when mutants survive depending on flags;
        # if step 1 failed only because of surviving mutants, still try running results alone
        # if step 2 wasn't reached.
        if len(cmd_results) == 1 and not cmd_results[0].patch_apply_failed:
            combined_out = cmd_results[0].stdout + "\n" + cmd_results[0].stderr
            if self._has_parseable_counts(combined_out):
                report = self.parse_output(combined_out, threshold=threshold)
                report.mutated_paths = mutated_paths
                return report
            # Re-run combined in one shell command so `mutmut results` executes even if `mutmut run` exits non-zero
            combined_cmd = f"{mutmut_run_cmd} ; {mutmut_results_cmd}"
            cmd_results = runner.run_steps(
                repo_config=repo_config,
                patches=[
                    ("base", base_patch),
                    ("gold", gold_patch),
                    ("test", test_patch),
                ],
                commands=[combined_cmd],
                timeout_seconds=timeout_seconds,
            )

        raw_output = "\n".join(
            part
            for res in cmd_results
            for part in (res.stdout, res.stderr)
            if part
        )
        report = self.parse_output(raw_output, threshold=threshold)
        report.mutated_paths = mutated_paths
        return report

    @staticmethod
    def _select_mutated_paths(repo_config: RepoConfig, gold_patch: str) -> list[str]:
        touched = [
            p
            for p in touched_files_from_diff(gold_patch)
            if p.endswith(".py") and not Path(p).name.startswith("test_")
        ]
        if touched:
            return touched
        return list(repo_config.source_roots)

    @classmethod
    def _has_parseable_counts(cls, text: str) -> bool:
        return bool(
            cls._KILLED_RE.search(text)
            or cls._SURVIVED_RE.search(text)
            or cls._EMOJI_HEADER_RE.search(text)
            or cls._LEGEND_RE.search(text)
        )

    @classmethod
    def parse_output(cls, text: str, *, threshold: float = 0.80) -> MutmutReport:
        """Parse mutmut CLI output (supports key=value, summary headers, and mutmut 2/3 formats)."""
        report = MutmutReport(threshold=threshold, raw_output=text)

        # 1. Explicit key:value or key=value lines
        m_k = cls._KILLED_RE.findall(text)
        m_s = cls._SURVIVED_RE.findall(text)
        m_t = cls._TIMEOUT_RE.findall(text)
        m_su = cls._SUSPICIOUS_RE.findall(text)
        m_sk = cls._SKIPPED_RE.findall(text)

        if m_k:
            report.killed = int(m_k[-1])
        if m_s:
            report.survived = int(m_s[-1])
        if m_t:
            report.timeout = int(m_t[-1])
        if m_su:
            report.suspicious = int(m_su[-1])
        if m_sk:
            report.skipped = int(m_sk[-1])

        # 2. Section header counts e.g. "Survived 🙁 (2)"
        for label, num in cls._EMOJI_HEADER_RE.findall(text):
            low = label.lower()
            val = int(num)
            if low == "killed" and not m_k:
                report.killed = val
            elif low == "survived" and not m_s:
                report.survived = val
            elif low == "timeout" and not m_t:
                report.timeout = val
            elif low == "suspicious" and not m_su:
                report.suspicious = val
            elif low == "skipped" and not m_sk:
                report.skipped = val

        # 3. Legend counts e.g. "🎉 8  ⏰ 0  🤔 0  🙁 2"
        if report.killed == 0 and report.survived == 0:
            legend = cls._LEGEND_RE.findall(text)
            if legend:
                report.killed = int(legend[-1][0])
                report.survived = int(legend[-1][1])

        # 4. Extract surviving mutant identifiers if listed
        surviving: list[str] = []
        in_survived = False
        for line in text.splitlines():
            stripped = line.strip()
            if re.match(r"^survived\b", stripped, re.IGNORECASE):
                in_survived = True
                continue
            if in_survived:
                if not stripped or re.match(
                    r"^(killed|timeout|suspicious|skipped)\b", stripped, re.IGNORECASE
                ):
                    in_survived = False
                    continue
                if stripped.startswith(("-", "*")):
                    surviving.append(stripped.lstrip("-* ").strip())
                elif ":" in stripped or "." in stripped:
                    surviving.append(stripped)
        report.surviving_mutants = surviving
        report.compute_score()
        return report
