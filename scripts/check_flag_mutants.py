"""Run inside a disposable historical Click checkout with /bundle mounted read-only."""
from pathlib import Path
import os
import subprocess
import sys

bundle = Path("/bundle")
nodes = (bundle / "test_nodes.txt").read_text().splitlines()
env = dict(os.environ, PYTHONPATH=f"{Path.cwd()}/src:/deps",
           PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1")


def pytest(args, expected_status):
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", *args], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print(result.stdout, flush=True)
    if result.returncode != expected_status:
        raise RuntimeError(f"Unexpected pytest exit {result.returncode}")
    return result.stdout


def apply(name):
    subprocess.run(["git", "apply", bundle / name], check=True)


apply("test.patch")
base = pytest(nodes, 1)
assert all(f"FAILED {node}" in base for node in nodes)
apply("gold.patch")
pytest(nodes, 0)
pytest([], 0)

source = Path("src/click/core.py")
gold = source.read_text()
anchor = "(self.opts if default_value else self.secondary_opts)[0]"
assert gold.count(anchor) == 1
# Each variant replaces only the condition in the historical one-line fix.
conditions = ["self.default", "not default_value", "True", "False",
              "default_value and self.default", "default_value or self.default",
              "default_value if default_value else self.default"]
try:
    for condition in conditions:
        print("Mutant:", condition, flush=True)
        source.write_text(gold.replace(anchor, anchor.replace("default_value", f"({condition})")))
        result = pytest(nodes, 1)
        assert any(f"FAILED {node}" in result for node in nodes) and "AssertionError" in result
finally:
    source.write_text(gold)
print("Targeted mutants caught: 7/7")
