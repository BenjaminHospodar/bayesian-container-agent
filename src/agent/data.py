"""Load faults/data/steps.csv into a frame with a parsed hypothesis per row."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from agent.causes import parse_label

# src/agent/data.py → repo root is parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]
STEPS_CSV = REPO_ROOT / "faults" / "data" / "steps.csv"
TRAIN_SERVICES = ["jellyfin", "postgres", "redis", "webapp"]
# Training-time topology = the compose labels the data was collected under.
TRAIN_TOPOLOGY = [
    {"name": "webapp", "labels": {"selfheal.managed": "true", "selfheal.priority": "high",
                                  "selfheal.depends_on": "postgres,redis"}},
    {"name": "postgres", "labels": {"selfheal.managed": "true", "selfheal.priority": "high"}},
    {"name": "redis", "labels": {"selfheal.managed": "true", "selfheal.priority": "high"}},
    {"name": "jellyfin", "labels": {"selfheal.managed": "true", "selfheal.priority": "low"}},
]
# jellyfin_stream mode isn't in steps.csv: transcode burns CPU (~75% of limit), direct doesn't.
TRANSCODE_CPU = 0.05


def load_steps(path: Path | str = STEPS_CSV) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df.sort_values(["episode", "t"]).reset_index(drop=True).copy()
    mode = {}
    js = df[df["label"].str.contains("jellyfin_stream", na=False) & (df["phase"] == "fault")]
    for ep, g in js.groupby("episode"):
        mode[ep] = "transcode" if g["jellyfin_cpu_pct"].mean() > TRANSCODE_CPU else "direct"
    df["hyp"] = [parse_label(l, mode.get(e)) for l, e in zip(df["label"], df["episode"])]
    df["fault_set"] = df["label"].map(lambda l: frozenset(
        p.split(":")[0] for p in str(l).split("+")) if l != "none" else frozenset())
    return df


def train_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Rows with a clean label: healthy warm-up and fully-injected fault windows."""
    return df[df["phase"].isin(["pre", "fault"])]
