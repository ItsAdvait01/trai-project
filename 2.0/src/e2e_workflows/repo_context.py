"""Read-only base repository context materialization for Workflow 2."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from e2e_workflows.models import TaskBundle
from e2e_workflows.patches import normalize_patch
from e2e_workflows.runners import _checkout_repo_snapshot


def _make_tree_readonly(root: Path) -> None:
    """Set all files under `root` to read-only permissions."""
    for dirpath, _, filenames in os.walk(root):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                os.chmod(fpath, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
            except OSError:
                pass


def _force_remove_readonly(func, path, exc_info) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


class RepoContextBuilder:
    """Mounts `base_commit + base.patch` in a temporary read-only context and builds the file tree."""

    @contextmanager
    def mount_readonly(
        self,
        bundle: TaskBundle,
        *,
        repo_path_override: str | None = None,
    ) -> Iterator[tuple[Path, list[str]]]:
        """Context manager yielding `(readonly_repo_dir, sorted_file_tree)`."""
        repo_path = repo_path_override or bundle.manifest.repo_path
        if not repo_path or not Path(repo_path).exists():
            raise FileNotFoundError(
                f"Repository path {repo_path!r} does not exist for task {bundle.task_id!r}."
            )

        tmp_dir = Path(tempfile.mkdtemp(prefix=f"e2e_ro_{bundle.task_id}_"))
        ro_dir = tmp_dir / "base_ro"
        try:
            _checkout_repo_snapshot(repo_path, bundle.manifest.base_commit, ro_dir)

            base_patch = normalize_patch(bundle.base_patch)
            if base_patch:
                patch_file = ro_dir / ".__base.patch"
                patch_file.write_text(base_patch, encoding="utf-8", newline="\n")
                try:
                    subprocess.run(
                        ["git", "apply", "--whitespace=nowarn", str(patch_file)],
                        cwd=str(ro_dir),
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                finally:
                    patch_file.unlink(missing_ok=True)

            _make_tree_readonly(ro_dir)
            file_tree = self.collect_file_tree(ro_dir)
            yield ro_dir, file_tree
        finally:
            shutil.rmtree(tmp_dir, onerror=_force_remove_readonly)

    @staticmethod
    def collect_file_tree(
        root: Path,
        excluded_dirs: tuple[str, ...] = (
            ".git",
            "__pycache__",
            ".pytest_cache",
            ".venv",
            "venv",
            ".mutmut-cache",
            "node_modules",
        ),
    ) -> list[str]:
        """Return sorted POSIX-style relative file paths inside `root`."""
        excluded = set(excluded_dirs)
        files: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in excluded)
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                rel = full.relative_to(root).as_posix()
                files.append(rel)
        return sorted(files)

    @staticmethod
    def read_context_snippets(
        root: Path,
        file_tree: list[str],
        *,
        max_files: int = 20,
        max_chars_per_file: int = 4000,
    ) -> dict[str, str]:
        """Read bounded source snapshots from the read-only mounted repository."""
        snippets: dict[str, str] = {}
        for rel in file_tree[:max_files]:
            full = root / rel
            if not full.is_file():
                continue
            try:
                content = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if len(content) > max_chars_per_file:
                content = content[:max_chars_per_file] + "\n... [truncated]"
            snippets[rel] = content
        return snippets
