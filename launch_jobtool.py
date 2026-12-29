"""Launch the source or frozen desktop GUI."""
from pathlib import Path
import sys

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
from jobtool.startup import run

if __name__ == '__main__':
    raise SystemExit(run())
