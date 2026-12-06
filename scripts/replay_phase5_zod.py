"""Mine and replay the historical subdomain validation change using Zod's Jest suite."""
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT / "repositories/zod"
DEPS = ROOT / "repositories/phase5-js/node_modules"
COMMIT = "15de22a3ba6144c7d8d2276e8e56174bcdfa7225"
TEST = "src/__tests__/string.test.ts"
TITLE = "more email validations"


def git(*args):
    return subprocess.check_output(["git", "-C", REPO, *args], text=True)


def main():
    parent = git("rev-parse", COMMIT + "^").strip()
    task_id = "zod-timemachine-" + COMMIT[:12]
    dest = ROOT / "tasks" / task_id
    report = ROOT / "reports/phase5/zod"
    report.mkdir(parents=True, exist_ok=True)
    source = "src/types.ts"
    bundle = dict(task_id=task_id, repo_name="colinhacks/zod", base_commit=parent,
                  mode="timemachine", category="type_coercion_validation", difficulty="medium",
                  problem_statement="Email validation should accept subdomains and hyphenated domain labels, including nested subdomains, while rejecting an empty label before the top-level domain.",
                  leaked_symbols_removed=[], target_files=[source], base_patch="", verification=None)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        subprocess.run(["git", "clone", "-q", "--no-checkout", "--local", REPO, work], check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", parent], cwd=work, check=True)
        (work / "node_modules").symlink_to(DEPS)
        for stage, path in [("base", TEST), ("gold", source), ("regression", None)]:
            if path:
                diff = git("diff", "--full-index", parent, COMMIT, "--", path)
                bundle["test_patch" if stage == "base" else "gold_patch"] = diff
                subprocess.run(["git", "apply", "-"], cwd=work, text=True, input=diff, check=True)
            args = [str(DEPS / ".bin/jest"), "--ci", "--runInBand", "--config", "jest.config.json"]
            if path:
                args += ["--runTestsByPath", TEST, "-t", "^" + TITLE + "$"]
            run = subprocess.run(args, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            (report / f"{stage}.log").write_text(run.stdout)
            if stage == "base":
                assert run.returncode == 1 and "Expected:" in run.stdout and "1 failed" in run.stdout, run.stdout[-2000:]
            else:
                assert run.returncode == 0 and "passed" in run.stdout, run.stdout[-2000:]
    dest.mkdir(parents=True, exist_ok=True)
    for name in ["base", "gold", "test"]:
        (dest / f"{name}.patch").write_text(bundle[f"{name}_patch"])
    (dest / "task.json").write_text(json.dumps(bundle, indent=2) + "\n")
    (dest / "test_nodes.txt").write_text(f"{TEST}::{TITLE}\n")
    print(dest)


if __name__ == "__main__":
    main()
