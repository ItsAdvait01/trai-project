"""Serve the built dashboard and API together from the repository root."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dashboard"), str(ROOT / "src")]

if __name__ == "__main__":
    if not (ROOT / "dashboard/frontend/dist/index.html").is_file():
        raise SystemExit("Build the frontend first: npm --prefix dashboard/frontend run build")
    import uvicorn
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000)
