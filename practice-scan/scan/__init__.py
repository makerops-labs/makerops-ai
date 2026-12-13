"""Practice scan: a weekly, local-model scan of credible AI practice findings.

Collect (code) -> screen (model) -> grade (model, grounded by code) -> experiment
cards + brief. See ../README.md.
"""

from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # makerops-ai/practice-scan
AI_ROOT = HERE.parent                                   # makerops-ai
WORKSPACE = Path(os.environ.get("PRACTICE_SCAN_WORKSPACE", AI_ROOT.parent))  # holds both repos
DATA = Path(os.environ.get("PRACTICE_SCAN_DATA", HERE / "data"))
STATE = DATA / "state"
SOURCES = HERE / "sources.yaml"
