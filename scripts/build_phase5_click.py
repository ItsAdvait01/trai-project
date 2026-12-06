"""Build 20 distinct Click candidates with local fail-to-pass and full-suite evidence."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.generators import ablation_engine as ablation, timemachine_engine as history

REPORT = ROOT / "reports/phase5/click"


def replay(bundle, work, report):
    task = json.loads((bundle / "task.json").read_text())
    subprocess.run(["git", "clone", "-q", "--local", "--no-checkout", ablation.REPO, work], check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", task["base_commit"]], cwd=work, check=True)
    nodes = (bundle / "test_nodes.txt").read_text().splitlines()
    env = dict(os.environ, PYTHONPATH=str(work / "src"), PYTHONDONTWRITEBYTECODE="1")
    for stage, patches, args in [("base", ["base", "test"], nodes),
                                 ("gold", ["gold"], nodes), ("regression", [], [])]:
        for name in patches:
            if task[f"{name}_patch"]:
                subprocess.run(["git", "apply", "--whitespace=nowarn", bundle / f"{name}.patch"], cwd=work, check=True)
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", *args], cwd=work,
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        (report / f"{stage}.log").write_text(run.stdout)
        if stage == "base":
            if run.returncode != 1 or not all(f"FAILED {n}" in run.stdout for n in nodes):
                return False
        elif run.returncode or (stage == "gold" and f"{len(nodes)} passed" not in run.stdout):
            return False
    return True


def main():
    REPORT.mkdir(parents=True, exist_ok=True)
    accepted = []
    seen = set()
    for module, index in [(history, i) for i in range(1, 7)] + [(ablation, i) for i in range(160)]:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            with patch.object(module, "ROOT", stage):
                bundle = module.generate(index=index) if module is history else module.generate(seed=index)
            if bundle.name in seen:
                continue
            seen.add(bundle.name)
            report = REPORT / bundle.name
            report.mkdir(exist_ok=True)
            if not replay(bundle, stage / "checkout", report):
                print("Skipped", bundle.name, flush=True)
                continue
            dest = ROOT / "tasks" / bundle.name
            if dest.exists():
                assert all((dest / f.name).read_bytes() == f.read_bytes() for f in bundle.iterdir())
            else:
                shutil.copytree(bundle, dest)
            accepted.append({"task": bundle.name, "index" if module is history else "seed": index})
            print(len(accepted), bundle.name, flush=True)
            if len(accepted) == 20:
                break
    (REPORT / "collection.json").write_text(json.dumps(accepted, indent=2) + "\n")
    if len(accepted) < 20:
        raise SystemExit("Insufficient passing tasks")


if __name__ == "__main__":
    main()
