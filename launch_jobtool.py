"""Launch the desktop app using the repository source tree."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from jobtool.ui import run

if __name__ == "__main__":
    raise SystemExit(run())
