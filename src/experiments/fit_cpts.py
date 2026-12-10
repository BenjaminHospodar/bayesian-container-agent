"""Fit the BN on all of faults/data/steps.csv and write the model the live agent loads.

    python -m experiments.fit_cpts            # -> src/agent/artifacts/model.json
"""

from __future__ import annotations

import argparse
from pathlib import Path

from agent.loop import DEFAULT_MODEL
from experiments.common import DEFAULTS, fit_bn, load


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(DEFAULT_MODEL))
    ap.add_argument("--temper", type=float, default=DEFAULTS["temper"])
    ap.add_argument("--alpha", type=float, default=DEFAULTS["alpha"])
    a = ap.parse_args()
    df = load()
    bn = fit_bn(df, temper=a.temper, alpha=a.alpha)
    bn.save(a.out)
    n_tables = len(bn.spec)
    print(f"fit on {df['episode'].nunique()} episodes / {len(df)} rows; {len(bn.features)} evidence nodes, "
          f"{len(bn.hyps)} hypotheses, {n_tables} learned CPT rows (alpha={a.alpha}, temper={a.temper})")
    print("states:", bn.states_by_svc)
    print("wrote", Path(a.out))


if __name__ == "__main__":
    main()
