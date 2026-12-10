"""Raw feature values -> 5 ordinal bins, with an explicit 'missing' state.

Thresholds come from healthy rows (what normal looks like) and, for 'very high', from the
anomalous rows. A vanished metric (crashed container, partitioned exporter) is informative,
so it gets its own bin instead of being imputed.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

MISSING, LOW, NORMAL, HIGH, VHIGH = range(5)
BIN_NAMES = ["missing", "low", "normal", "high", "very_high"]
NBINS = 5


class Discretizer:
    def __init__(self):
        self.th: dict[str, tuple[float, float, float]] = {}   # feature -> (low, high, very_high)
        # features that never reported while a new service settled in: for that service a
        # missing value is normal, not evidence (e.g. an idle container with no disk reads)
        self.absent_ok: set[str] = set()

    def fit(self, healthy: pd.DataFrame, anomalous: pd.DataFrame, features: list[str]) -> "Discretizer":
        for f in features:
            h = healthy[f].dropna().to_numpy(dtype=float) if f in healthy else np.array([])
            a = anomalous[f].dropna().to_numpy(dtype=float) if f in anomalous else np.array([])
            if len(h) == 0:
                continue
            self.th[f] = self._rule(h, a)
        return self

    @staticmethod
    def _rule(h: np.ndarray, a: np.ndarray) -> tuple[float, float, float]:
        q01, q995 = np.quantile(h, 0.01), np.quantile(h, 0.995)
        spread = max(np.quantile(h, 0.75) - np.quantile(h, 0.25), 1e-9)
        low = q01 * 0.5 if q01 > 0 else -math.inf
        high = max(q995 * 1.5, q995 + 2 * spread, 1e-9)
        above = a[a > high]
        vhigh = float(np.median(above)) if len(above) >= 5 else high * 4
        return float(low), float(high), float(max(vhigh, high * 1.5))

    def fit_online(self, samples: dict[str, list]) -> list[str]:
        """Thresholds for a newly discovered service from what it looked like while settling in
        (assumed healthy). A few ticks is a thin sample, so the healthy rule's margins apply."""
        learned = []
        for f, vals in samples.items():
            h = np.array([float(v) for v in vals
                          if v is not None and not (isinstance(v, float) and math.isnan(v))])
            if len(h) == 0:
                self.absent_ok.add(f)
                continue
            self.th[f] = self._rule(h, np.array([]))
            learned.append(f)
        return learned

    def thresholds(self, feature: str, ftype: str | None = None):
        if feature in self.th:
            return self.th[feature]
        if ftype:                         # new service: borrow the median thresholds of its type
            same = [v for k, v in self.th.items() if k.endswith("_" + ftype)]
            if same:
                return tuple(float(np.median([s[i] for s in same])) for i in range(3))
        return None

    def bin(self, feature: str, value, ftype: str | None = None) -> int:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return NORMAL if feature in self.absent_ok else MISSING
        t = self.thresholds(feature, ftype)
        if t is None:
            return NORMAL
        low, high, vhigh = t
        v = float(value)
        if v < low:
            return LOW
        if v > vhigh:
            return VHIGH
        if v > high:
            return HIGH
        return NORMAL

    def transform_row(self, row: dict, features: list[str], ftypes: list[str] | None = None) -> np.ndarray:
        ftypes = ftypes or [None] * len(features)
        return np.array([self.bin(f, row.get(f), t) for f, t in zip(features, ftypes)], dtype=np.int8)

    def transform_frame(self, df: pd.DataFrame, features: list[str]) -> np.ndarray:
        out = np.full((len(df), len(features)), NORMAL, dtype=np.int8)
        for j, f in enumerate(features):
            if f not in df:
                out[:, j] = MISSING
                continue
            col = df[f].to_numpy(dtype=float)
            t = self.thresholds(f)
            if t is None:
                out[:, j] = np.where(np.isnan(col), MISSING, NORMAL)
                continue
            low, high, vhigh = t
            b = np.full(len(col), NORMAL, dtype=np.int8)
            b[col > high] = HIGH
            b[col > vhigh] = VHIGH
            b[col < low] = LOW
            b[np.isnan(col)] = MISSING
            out[:, j] = b
        return out

    def to_json(self) -> dict:
        return {k: list(v) for k, v in self.th.items()}

    @classmethod
    def from_json(cls, d: dict) -> "Discretizer":
        x = cls()
        x.th = {k: tuple(v) for k, v in d.items()}
        return x

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=1))
