import sys
from pathlib import Path

# Import the package as the server does when it runs from its own folder (uvicorn server.app:app).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
