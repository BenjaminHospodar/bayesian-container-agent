"""Repo layout: Python code at the root, Docker testbed under infra/."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_ROOT = Path(os.environ.get("SELFHEAL_INFRA", REPO_ROOT / "infra"))
FAULTS_ROOT = INFRA_ROOT / "faults"
STEPS_CSV = FAULTS_ROOT / "data" / "steps.csv"
EPISODES_CSV = FAULTS_ROOT / "data" / "episodes.csv"
DEFAULT_STATE_FILE = FAULTS_ROOT / "state" / "active.json"