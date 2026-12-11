import sys
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]

# generate.py loads openenv/casuro_api.py as `casuro_api`, the name the sidecar imports.
sys.path.insert(0, str(HARBOR))
import generate  # noqa: E402,F401

sys.path.insert(0, str(HARBOR / "sidecar"))
sys.path.insert(0, str(HARBOR / "tests"))
