"""Run the tray app: ``pythonw -m tray --config config.yaml``."""

import os
import sys
from pathlib import Path

# Run from the repo root so relative paths in config.yaml resolve the same way.
os.chdir(Path(__file__).resolve().parents[1])
sys.path.insert(0, os.getcwd())

from tray.app import main  # noqa: E402

main()
