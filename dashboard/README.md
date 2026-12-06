# Observatory Dashboard

The dashboard reads the project's task bundle folders and Workflow 2 evaluation logs. It does not ship sample tasks or model scores.

## Run

Install project and dashboard dependencies from the repository root:

```sh
python3 -m pip install -e ".[dev]"
python3 -m pip install -e ./dashboard
npm --prefix dashboard/frontend ci
npm --prefix dashboard/frontend run build
python3 scripts/serve_dashboard.py
```

Open `http://127.0.0.1:8000`.

The dashboard reads bundles from `tasks/` and Workflow 2 JSONL records from `eval_logs/`. Set `TRAI_PROJECT_ROOT`, `TRAI_TASKS_DIR`, or `TRAI_EVALUATIONS_DIR` when the project lives elsewhere. It supports both Member 2's `task.json` bundles and Member 3's immutable `manifest.json` bundles. A bundle is counted as verified only when it has a complete successful verification record. Local replay logs alone do not imply a mutation result.

## Generate and verify a task

The Generate action calls Member 3's Workflow 1 and stores any accepted bundle under the configured task directory. It needs a local checkout for the selected repository. By default, the dashboard looks under `repositories/click` and `repositories/zod`. Override paths with `TRAI_CLICK_REPO` and `TRAI_ZOD_REPO`. Set `TRAI_CLICK_COMMIT` or `TRAI_ZOD_COMMIT` to choose a starting revision.

The workflow uses Docker by default, matching the project sandbox configuration. To run it locally for development, set `TRAI_RUNNER=local`. Local mode does not provide Docker isolation. A failed or rejected candidate is shown with the real Workflow 1 reason and is not added to the verified task list.

## Model Arena

Workflow 2 JSONL records are read from `eval_logs/`. Pass@1 uses the first recorded attempt for each model and task. With no run records, the dashboard shows an empty state instead of example scores.

The category is assigned by the generator. Generation streams keepalive messages while verification is running. The inspector reads the actual sibling patch files for every bundle format.
