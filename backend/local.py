"""Serve the app on this machine from ./data and ./frontend/dist, without a password.

    python -m backend.refresh --data ./data     # once, to build the catalogue
    python -m backend.local                     # http://localhost:8000
"""
from pathlib import Path

import uvicorn

from .web import create_app

ROOT = Path(__file__).resolve().parent.parent
app = create_app(ROOT / "data", ROOT / "frontend" / "dist")

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
