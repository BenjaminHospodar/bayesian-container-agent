import warnings
from pathlib import Path

import pytest

# Repo root on path so `faults.collect` imports work; packages come from src/ via pyproject.
REPO_ROOT = Path(__file__).resolve().parent.parent
import sys

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

warnings.filterwarnings("ignore", category=Warning, module="pandas")


@pytest.fixture(scope="session")
def df():
    from agent.data import load_steps
    return load_steps()


@pytest.fixture(scope="session")
def topo():
    from agent.data import TRAIN_TOPOLOGY
    from agent.discovery import from_labels
    return from_labels(TRAIN_TOPOLOGY)


@pytest.fixture(scope="session")
def bn(df):
    from experiments.common import fit_bn
    return fit_bn(df)
