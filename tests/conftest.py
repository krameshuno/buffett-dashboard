"""Point the pipeline at a temporary data folder before any project module loads."""

import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="buffett-test-")
os.environ.setdefault("SEC_USER_AGENT", "Test Suite test@example.com")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
