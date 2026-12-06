"""Module entrypoint for `python -m e2e_workflows`."""

import sys

from e2e_workflows.cli import main

if __name__ == "__main__":
    sys.exit(main())
