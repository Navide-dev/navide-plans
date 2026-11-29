"""Makes the backend's own modules importable from tests that load
plans_backend.py by file path (it imports report_blocks beside it)."""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = str(Path(__file__).resolve().parents[1])
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
