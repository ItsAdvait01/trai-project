"""Generate a reproducible Click ablation task from per-test coverage."""
import argparse
import ast
import difflib
import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from coverage import CoverageData

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "repositories/click"
REVISION = "934813e4d421071a1b3db3973c02fe2721359a6e"


@dataclass
class Candidate:
    path: str
    name: str
    description: str
    start: int  # Zero-based line where the implementation begins.
    end: int    # Exclusive end line.
    nodes: list[str]


def discover():
    data = CoverageData(basename=str(REPO / ".coverage"))
    data.read()
    candidates = []
    for measured in sorted(data.measured_files()):
        file = (REPO / measured).resolve()
        if not file.is_relative_to(REPO / "src/click") or file.suffix != ".py":
            continue
        path = file.relative_to(REPO).as_posix()
        source = file.read_text()
        module = ast.parse(source)
        contexts = data.contexts_by_lineno(measured)
        for item in module.body:
            methods = isinstance(item, ast.ClassDef)
            for fn in item.body if methods else [item]:
                if not isinstance(fn, ast.FunctionDef) or fn.name.startswith("_"):
                    continue
                # A public docstring supplies a behavioral prompt for this first generator.
                doc = ast.get_docstring(fn)
                if not doc or len(fn.body) < 2:
                    continue
                start = fn.body[0].end_lineno
                if fn.body[1].lineno <= start:
                    continue
                nodes = sorted({ctx[:-4] for line in range(start + 1, fn.end_lineno + 1)
                                for ctx in contexts.get(line, []) if ctx.endswith("|run")})
                if not 2 <= len(nodes) <= 8:
                    continue
                if not all(n.partition("[")[0].count("::") == 1 and n.startswith("tests/") for n in nodes):
                    continue
                name = f"{item.name}.{fn.name}" if methods else fn.name
                candidates.append(Candidate(path, name, doc.split("\n\n")[0], start, fn.end_lineno, nodes))
    return candidates


def patch(path, before, after):
    return "".join(difflib.unified_diff(
        before.splitlines(True), after.splitlines(True), f"a/{path}", f"b/{path}"
    ))


def category_for(path):
    # Provisional category by module, pending review during integration.
    return {
        "types": "type_coercion_validation",
        "parser": "cli_argument_parsing",
        "core": "cli_argument_parsing",
        "exceptions": "error_handling_edge_cases",
        "shell_completion": "state_env_resolution",
    }.get(Path(path).stem, "cross_module_interaction")


def generate(seed=0):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=REPO, check=True)
    if revision != REVISION:
        raise ValueError(f"Expected Click revision {REVISION}")
    candidates = discover()
    if not candidates:
        raise ValueError("No eligible targets. Collect per-test coverage in the pinned checkout first.")

    def rank(candidate):
        key = f"{seed}:{candidate.path}:{candidate.name}"
        return hashlib.sha256(key.encode()).digest()

    target = min(candidates, key=rank)
    nodes = target.nodes
    source = (REPO / target.path).read_text()
    lines = source.splitlines(True)
    definition = next(line for line in lines[target.start:target.end] if line.strip())
    indent = definition[:len(definition) - len(definition.lstrip())]
    stub = "".join(lines[:target.start] + [indent + "raise NotImplementedError\n"] + lines[target.end:])
    ast.parse(stub)
    base = patch(target.path, source, stub)
    gold = patch(target.path, stub, source)
    tests = ""
    by_file = {}
    for node in nodes:
        path, name = node.split("::", 1)
        by_file.setdefault(path, set()).add(name.split("[", 1)[0])
    for path, names in sorted(by_file.items()):
        original = (REPO / path).read_text()
        lines = original.splitlines(True)
        functions = [n for n in ast.parse(original).body if isinstance(n, ast.FunctionDef) and n.name in names]
        if {n.name for n in functions} != names:
            raise ValueError(f"Expected module-level test functions in {path}")
        for n in reversed(functions):
            first = min([n.lineno] + [d.lineno for d in n.decorator_list])
            del lines[first - 1:n.end_lineno]
        held_out = "".join(lines)
        base += patch(path, original, held_out)
        tests += patch(path, held_out, original)

    task_id = f"click-ablation-{Path(target.path).stem}-{target.name}".lower().replace(".", "-")
    bundle = dict(task_id=task_id, repo_name="pallets/click", base_commit=revision,
                  mode="ablation", category=category_for(target.path), difficulty="medium",
                  problem_statement=f"Restore the documented behavior of {target.name}. {target.description}",
                  leaked_symbols_removed=[], target_files=[target.path], base_patch=base, gold_patch=gold,
                  test_patch=tests, verification=None)
    out = ROOT / "tasks" / task_id
    out.mkdir(parents=True, exist_ok=True)
    for name, value in [("base.patch", base), ("gold.patch", gold), ("test.patch", tests),
                        ("task.json", json.dumps(bundle, indent=2) + "\n"),
                        ("test_nodes.txt", "\n".join(nodes) + "\n")]:
        (out / name).write_text(value)

    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    print(generate(parser.parse_args().seed))
