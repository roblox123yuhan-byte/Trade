"""One-command entrypoint. Launches the Streamlit dashboard, which boots
the engine on first load.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    cmd = [
        sys.executable, "-m", "streamlit", "run",
        str(ROOT / "dashboard.py"),
        "--server.headless=true",
        "--server.port=" + os.getenv("PORT", "8501"),
    ]
    print("Starting paper trading dashboard:", " ".join(cmd))
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
