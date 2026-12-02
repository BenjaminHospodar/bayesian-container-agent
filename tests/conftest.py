import sys
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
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
