"""Replay two generated Click challenges in independent clean checkouts."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.generators import ablation_engine as engine


def hashes(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.iterdir()) if p.is_file()}


def run(args, cwd, env=None):
    return subprocess.check_output(args, cwd=cwd, env=env, text=True, stderr=subprocess.STDOUT)


def replay(seed, result, work):
    with patch.object(engine, "ROOT", work):
        bundle = engine.generate(seed)
    stored = ROOT / "tasks" / bundle.name
    if not stored.exists():
        shutil.copytree(bundle, stored)
    expected = hashes(stored)
    assert hashes(bundle) == expected
    with patch.object(engine, "ROOT", work / "repeat"):
        assert hashes(engine.generate(seed)) == expected

    checkout = work / "checkout"
    run(["git", "clone", "-q", "--no-checkout", "--local", engine.REPO, checkout], work)
    run(["git", "checkout", "-q", "--detach", engine.REVISION], checkout)
    assert not run(["git", "status", "--porcelain"], checkout)
    env = dict(os.environ, PYTHONPATH=str(checkout / "src"), PYTEST_ADDOPTS="")
    origin = run([sys.executable, "-c", "import click; print(click.__file__)"], checkout, env)
    assert Path(origin.strip()).is_relative_to(checkout / "src")
    nodes = (bundle / "test_nodes.txt").read_text().splitlines()

    def pytest(stage, targets, status, counts):
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "--tb=long", *targets],
                              cwd=checkout, env=env, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT)
        (result / f"{stage}.log").write_text(proc.stdout)
        assert proc.returncode == status, f"See {result}/{stage}.log"
        summary = proc.stdout.strip().splitlines()[-1]
        observed = {label: count for count, label in re.findall(
            r"(\d+) (passed|skipped|xfailed|failed|errors?|xpassed)", summary)}
        assert observed == counts, summary
        return proc.stdout

    baseline = {"passed": "627", "skipped": "22", "xfailed": "1"}
    pytest("baseline", [], 0, baseline)
    run(["git", "apply", bundle / "base.patch"], checkout)
    for node in nodes:
        path, name = node.split("::")
        tree = ast.parse((checkout / path).read_text())
        assert name.split("[")[0] not in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    run(["git", "apply", bundle / "test.patch"], checkout)
    target, = json.loads((bundle / "task.json").read_text())["target_files"]
    assert run(["git", "diff", "--name-only"], checkout).splitlines() == [target]
    base = pytest("base", nodes, 1, {"failed": str(len(nodes))})
    assert all(f"FAILED {node}" in base for node in nodes)
    run(["git", "apply", bundle / "gold.patch"], checkout)
    assert not run(["git", "diff", "HEAD"], checkout)
    pytest("gold", nodes, 0, {"passed": str(len(nodes))})
    pytest("regression", [], 0, baseline)
    assert hashes(stored) == expected
    (result / "result.json").write_text(json.dumps(dict(seed=seed, bundle=bundle.name,
        commit=engine.REVISION, test_nodes=nodes, held_out=True, base_only_changed=target,
        gold_restored_original=True, repeat_identical=True, sha256=expected), indent=2) + "\n")
    return stored, expected


if __name__ == "__main__":
    reports = ROOT / "reports/phase2"
    reports.mkdir(parents=True, exist_ok=True)
    batch = Path(tempfile.mkdtemp(prefix="batch-", dir=reports))
    print(batch, flush=True)
    before = {p: hashes(p) for p in (ROOT / "tasks").iterdir() if p.is_dir()}
    for seed in (0, 6):
        result = batch / f"seed-{seed}"
        result.mkdir()
        with tempfile.TemporaryDirectory() as tmp:
            stored, expected = replay(seed, result, Path(tmp))
        assert all(hashes(p) == digest for p, digest in before.items())
        before[stored] = expected
        print(f"PASS seed {seed}: {stored.name}", flush=True)
