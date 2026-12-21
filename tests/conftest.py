"""Pytest bootstrap: use a fresh temporary database before importing the app."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP_DB = Path(tempfile.gettempdir()) / f"twiggy-test-{os.getpid()}.json"
try:
    _TMP_DB.unlink()
except FileNotFoundError:
    pass
os.environ["DB_FILE"] = str(_TMP_DB)
