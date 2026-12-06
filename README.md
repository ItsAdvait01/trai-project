# Tri-Mode Coding Task Factory

The Ablation engine scans Click 8.1.8 for documented public functions and methods exercised by 2–8 pytest cases. A seed selects one candidate reproducibly from the coverage run. It replaces the implementation with a stub and holds out the covering module-level test functions, including their decorators. For parametrized tests the whole function is held out and the recorded node IDs identify the grading cases.

## Reproduce the candidate

From the project root, using Python 3.10:

```sh
git clone --depth 1 --branch 8.1.8 https://github.com/pallets/click.git repositories/click
python3 -m venv .venv
.venv/bin/pip install 'pytest==8.4.2' 'pytest-cov==5.0.0' 'coverage==7.16.2' -e ./repositories/click
(cd repositories/click && ../../.venv/bin/python -m pytest --cov=click --cov-context=test --cov-report=)
.venv/bin/python -m src.generators.ablation_engine --seed 0
```

The generator checks the pinned commit and prints the generated task directory under `tasks/`. The original shell registration example is also available there. Changing the seed can select a different target. Prompts come from public docstrings and category labels are provisional. To prepare solver files, export the original Git revision without its history and apply only `base.patch`. Keep the task folder with the grader. In a grading copy, apply `test.patch` and run the node IDs in `test_nodes.txt` with the copy's `src` directory first on PYTHONPATH. Apply `gold.patch` and rerun those nodes and the full suite. Docker verification and the mutation audit are pending.

## Reproduce the Git Time-Machine candidate

The miner reads commits from the pinned Click revision without switching the checkout. For a shallow clone, fetch the release history once:

```sh
git -C repositories/click fetch --unshallow --no-tags origin refs/tags/8.1.8
.venv/bin/python -m src.generators.timemachine_engine --limit 100 --index 1
```

The index selects from non-merge commits with 15–120 added and deleted lines across the commit, changes to both Click source and test files, and at least one newly named module-level test function. The commit subject supplies a draft prompt. In a fresh export of the recorded parent commit, skip the empty base patch, apply the test patch and run the nodes in test_nodes.txt, then apply the gold patch and rerun those nodes and the full suite. Use the export's src directory first on PYTHONPATH. Index 1 reproduces the example that corrects flag defaults in help output. Mining alone does not establish a fail-to-pass result.

## Reproduce the Phase 5 handoff

With Click history and per-test coverage available as above, run:

```sh
.venv/bin/python scripts/build_phase5_click.py
```

The script replays each candidate in a clean historical checkout. It selects 20 distinct bundles for which all selected tests fail on the base, pass on the gold solution, and the full suite succeeds. The accepted list and seed or history index are in `reports/phase5/click/collection.json`. The report directory also retains logs for candidates that were skipped. Task verification fields remain unset for Member 1.

For the TypeScript proof, fetch the historical Zod release and install the Jest runner in a separate directory:

```sh
git clone --depth 80 --branch v3.22.4 https://github.com/colinhacks/zod.git repositories/zod
npm install --prefix repositories/phase5-js --no-audit --no-fund jest@29.7.0 ts-jest@29.1.2 typescript@4.9.5 @types/jest@29.5.14 @types/node@18 ts-morph@14.0.0
.venv/bin/python scripts/replay_phase5_zod.py
```

The proof extracts the TypeScript implementation and Jest test changes from commit `15de22a3ba6144c7d8d2276e8e56174bcdfa7225`. It starts from the parent commit, tests the npm source tree, then runs the full Jest suite. Logs are in `reports/phase5/zod/`. Member 1's verifier needs a TypeScript runner and mutation auditor to sign off on this bundle.

## End-to-End Operational Workflows (`src/e2e_workflows/`)

### Workflow 1: Task Generation & Verification Flow (`src/e2e_workflows/workflow1.py`)
- **Select Mode & Repo**: Supports `ablation`, `timemachine`, and `rulemixer` modes and presets for `pallets/click` and `colinhacks/zod`.
- **Generate Candidate**: Produces `(base.patch, gold.patch, test.patch)` via `TriModeCandidateGenerator`, `LLMCandidateGenerator`, or `StaticCandidateGenerator`.
- **Synthesize & Scrub Spec**: AST + regex extraction (`SymbolExtractor`, `LeakageChecker`, `SpecSynthesizer`) ensures zero private symbol leakage.
- **Gates 1–4**:
  - Gate 1 (`Base + test.patch`): Must fail, else discard (`GATE1_TRIVIAL_OR_BROKEN_TEST`).
  - Gate 2 (`Gold + test.patch`): Must pass, else discard (`GATE2_UNSOLVABLE_TASK`).
  - Gate 3 (`Gold + Full Suite`): Must pass, else discard (`GATE3_BREAKS_EXISTING_CODE`).
  - Gate 4 (`mutmut` Audit `>= 80%`): Optional test-hardening retry loop or discard (`GATE4_WEAK_TESTS`).
- **Commit Immutable `TaskBundle`**: Atomically writes `manifest.json`, `verification.json`, `audit_report.json`, `problem_statement.md`, `base.patch`, `gold.patch`, and `test.patch` with SHA-256 checksums and read-only permissions.

### Workflow 2: AI Model Evaluation Flow (`src/e2e_workflows/workflow2.py`)
- **Load Verified `TaskBundle`**: Verifies manifest immutability, SHA-256 checksums, and Gate 1–4 proof.
- **Mount Base Repo in Read-Only Context**: Checks out `base_commit + base.patch` without `.git` metadata and builds the repository file tree.
- **Prompt Target AI Model**: Supports `GeminiProvider`, `OpenAICompatibleProvider`, and `MockLLMProvider`.
- **Extract Unified Diff**: Malformed diffs log `PATCH_ERROR` (`INVALID_DIFF`).
- **Evaluate in Fresh Container/Workspace**: Applies AI diff + `test.patch` and logs `FEATURE_FAIL` (`HAPPY_PATH_ONLY`), `REGRESSION_FAIL` (`REGRESSION_BREAK`), `TIMEOUT`, or `VERIFIED_PASS` to `eval_logs/<run_id>.jsonl`.

### Running the Workflow Test Suite

```bash
python -m unittest discover -s tests -v
```

## Member 1 Task Factory and Verifier

Member 1's schema, CLI, sandbox verifier, mutation auditor, and ten task bundles
are included alongside the operational workflows. The bundle loader accepts
both the older `task.json` format with embedded patch text and the separate
patch-file format. Full Member 1 setup and CLI documentation is in
[`docs/member1/README.md`](docs/member1/README.md); install its declared
dependencies with `pip install -r requirements.txt`.
