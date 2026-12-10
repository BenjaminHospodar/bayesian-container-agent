"""Shared helpers: seeded train/test split by episode, model fitting, result folders."""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from agent.bn_diagnosis import BNDiagnosis
from agent.data import TRAIN_TOPOLOGY, load_steps
from agent.discovery import from_labels

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS = REPO_ROOT / "runs"
RESULTS = Path(__file__).resolve().parent / "results"

DEFAULTS = {"temper": 3.0, "alpha": 1.0, "pool_alpha": 5.0, "phases": ("pre", "onset", "fault"),
            "p_stay": 0.9}


def topology():
    return from_labels(TRAIN_TOPOLOGY)


def split_episodes(df: pd.DataFrame, seed: int, test_frac: float = 0.3) -> tuple[pd.DataFrame, pd.DataFrame]:
    eps = np.array(sorted(df["episode"].unique()))
    rng = np.random.default_rng(seed)
    rng.shuffle(eps)
    test = set(eps[: int(len(eps) * test_frac)])
    m = df["episode"].isin(test)
    return df[~m], df[m]


def fit_bn(df: pd.DataFrame, temper=DEFAULTS["temper"], phases=DEFAULTS["phases"], **kw) -> BNDiagnosis:
    topo = topology()
    tr = df[df["phase"].isin(phases)]
    bn = BNDiagnosis(temper=temper, alpha=kw.get("alpha", DEFAULTS["alpha"]),
                     pool_alpha=kw.get("pool_alpha", DEFAULTS["pool_alpha"])).fit(tr, topo)
    return bn.compile(topo)


def out_dir(name: str) -> Path:
    d = RESULTS / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


def load():
    return load_steps()


def stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%S")


def df_to_md(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        out.append("| " + " | ".join("" if pd.isna(v) else str(v) for v in r) + " |")
    return "\n".join(out)
