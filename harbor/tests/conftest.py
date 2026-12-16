import sys
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]

# generate loads the sidecar's API client as `casuro_api`, the name the sidecar imports it by.
from casuro_harbor import generate  # noqa: E402,F401

sys.path.insert(0, str(HARBOR / "casuro_harbor" / "sidecar"))
sys.path.insert(0, str(HARBOR / "tests"))
