"""Mine a Click feature and its regression tests from pinned Git history."""
import argparse
import ast
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .ablation_engine import REPO, REVISION, ROOT, category_for, patch as unified_patch


def git(*args):
    return subprocess.check_output(["git", "-C", REPO, *args], text=True)


@dataclass
class Change:
    commit: str
    parent: str
    subject: str
    sources: list[str]
    tests: list[str]
    nodes: list[str]


def test_names(commit, path):
    if not git("ls-tree", "--name-only", commit, "--", path).strip():
        return set()
    module = ast.parse(git("show", f"{commit}:{path}"))
    return {node.name for node in module.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")}


def discover(limit):
    history = git("log", "--no-merges", f"--max-count={limit}", "--format=%H%x09%P%x09%s", REVISION)
    for entry in history.splitlines():
        commit, parent, subject = entry.split("\t", 2)
        if not parent:
            continue
        stats = git("diff", "--no-renames", "--numstat", parent, commit)
        files = {}
        size = 0
        for row in stats.splitlines():
            added, removed, path = row.split("\t", 2)
            if not added.isdigit() or not removed.isdigit():
                break
            size += int(added) + int(removed)
            files[path] = int(added)
        else:
            sources = sorted(p for p in files if p.startswith("src/click/") and p.endswith(".py"))
            tests = sorted(p for p in files if Path(p).match("tests/test_*.py"))
            if not sources or not tests or not 15 <= size <= 120:
                continue
            nodes = []
            for path in tests:
                if files[path]:
                    new = test_names(commit, path) - test_names(parent, path)
                    nodes.extend(f"{path}::{name}" for name in sorted(new))
            if nodes:
                yield Change(commit, parent, subject, sources, tests, nodes)


def generate(limit=100, index=0):
    for number, change in enumerate(discover(limit)):
        if number == index:
            break
    else:
        raise ValueError("No matching candidate at that index. Check clone depth and scan limit.")

    def patch(paths):
        return git("diff", "--no-ext-diff", "--no-color", "--no-renames", "--full-index",
                   change.parent, change.commit, "--", *paths)

    task_id = f"click-timemachine-{change.commit[:12]}"
    bundle = dict(task_id=task_id, repo_name="pallets/click", base_commit=change.parent,
                  mode="timemachine", category=category_for(change.sources[0]), difficulty="medium",
                  problem_statement=change.subject, leaked_symbols_removed=[],
                  target_files=change.sources, base_patch="", gold_patch=patch(change.sources),
                  test_patch=patch(change.tests), verification=None)
    if change.commit == "bf1e8be90c46428f8bf8b45f295af80cfaf2e188":
        path = "tests/test_defaults.py"
        extra = (Path(__file__).parent / "grading/bf1e8be90c46.py.txt").read_text()
        original = git("show", f"{change.parent}:{path}")
        hardened = git("show", f"{change.commit}:{path}") + "\n\n" + extra
        bundle["test_patch"] = unified_patch(path, original, hardened)
        change.nodes.append(f"{path}::{ast.parse(extra).body[0].name}")
    out = ROOT / "tasks" / task_id
    out.mkdir(parents=True, exist_ok=True)
    for kind in ("base", "gold", "test"):
        (out / f"{kind}.patch").write_text(bundle[f"{kind}_patch"])
    (out / "task.json").write_text(json.dumps(bundle, indent=2) + "\n")
    (out / "test_nodes.txt").write_text("\n".join(change.nodes) + "\n")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100, help="maximum commits to inspect")
    parser.add_argument("--index", type=int, default=0, help="zero-based eligible candidate index")
    args = parser.parse_args()
    if args.limit < 1 or args.index < 0:
        parser.error("limit must be positive and index must be nonnegative")
    print(generate(args.limit, args.index))
