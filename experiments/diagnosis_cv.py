"""In-distribution diagnosis accuracy: grouped k-fold by episode (never test on an episode it trained on).

Two views per held-out episode:
  static   — one 30 s snapshot at a time (each `fault` row on its own)
  filtered — the forward filter run over the whole episode; scored on its `fault` rows

    python -m experiments.diagnosis_cv --folds 5 --seed 0
"""

from __future__ import annotations

import argparse
from collections import Counter

import numpy as np
import pandas as pd

from agent.bn_diagnosis import BeliefFilter
from agent.causes import hyp_str
from experiments.common import DEFAULTS, fit_bn, load, out_dir, write_json


def type_of(h) -> str:
    """Hypothesis -> confusion-matrix class: the cause state, 'healthy', or 'multi'."""
    if not h:
        return "healthy"
    if len(h) > 1:
        return "multi"
    (_, c), = h
    return c


def services(h) -> frozenset:
    return frozenset(s for s, _ in h)


def evaluate(bn, test: pd.DataFrame, p_stay: float = DEFAULTS["p_stay"]) -> pd.DataFrame:
    rows = []
    for ep, g in test.groupby("episode", sort=False):
        g = g.sort_values("t")
        B = bn.disc.transform_frame(g, bn.features)
        ll = bn.loglik_batch(B)
        static = ll + np.log(bn.prior)
        filt = BeliefFilter(bn, p_stay)
        for i, (_, r) in enumerate(g.iterrows()):
            filt.predict()
            b = filt.update(B[i])
            if r["phase"] not in ("fault", "pre"):
                continue
            ps = bn.hyps[int(static[i].argmax())]
            pf = bn.hyps[int(b.argmax())]
            rows.append({"episode": ep, "phase": r["phase"], "true": hyp_str(r["hyp"]),
                         "true_type": type_of(r["hyp"]), "n_faults": len(r["hyp"]),
                         "static": hyp_str(ps), "static_type": type_of(ps),
                         "filtered": hyp_str(pf), "filtered_type": type_of(pf),
                         "static_exact": ps == r["hyp"], "filtered_exact": pf == r["hyp"],
                         "static_service": services(ps) == services(r["hyp"]),
                         "filtered_service": services(pf) == services(r["hyp"]),
                         "p_healthy": float(b[0])})
    return pd.DataFrame(rows)


def run(folds=5, seed=0, temper=DEFAULTS["temper"], phases=DEFAULTS["phases"], df=None):
    df = load() if df is None else df
    eps = np.array(sorted(df["episode"].unique()))
    np.random.default_rng(seed).shuffle(eps)
    parts = np.array_split(eps, folds)
    out = []
    for k, test_eps in enumerate(parts):
        test = df[df["episode"].isin(set(test_eps))]
        train = df[~df["episode"].isin(set(test_eps))]
        bn = fit_bn(train, temper=temper, phases=phases)
        r = evaluate(bn, test)
        r["fold"] = k
        out.append(r)
    return pd.DataFrame(pd.concat(out, ignore_index=True))


def confusion(res: pd.DataFrame, which: str = "filtered") -> pd.DataFrame:
    f = res[res["phase"] == "fault"]
    return pd.crosstab(f["true_type"], f[f"{which}_type"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--temper", type=float, default=DEFAULTS["temper"])
    a = ap.parse_args()
    res = run(a.folds, a.seed, a.temper)
    d = out_dir("diagnosis_cv")
    res.to_csv(d / "rows.csv", index=False)
    f = res[res["phase"] == "fault"]
    single = f[f["n_faults"] == 1]
    per_fold = f.groupby("fold")[["static_exact", "filtered_exact", "static_service", "filtered_service"]].mean() * 100
    summary = {
        "folds": a.folds, "seed": a.seed, "temper": a.temper, "fault_rows": len(f),
        "accuracy_pct": {c: [round(per_fold[c].mean(), 1), round(per_fold[c].std(), 1)] for c in per_fold},
        "single_fault_filtered_exact_pct": round(100 * single["filtered_exact"].mean(), 1),
        "healthy_rows_called_healthy_pct": round(100 * (res[res.phase == "pre"]["filtered"] == "healthy").mean(), 1),
        "per_fault_filtered_exact_pct": (single.groupby("true_type")["filtered_exact"].mean() * 100).round(1).to_dict(),
        "per_fault_filtered_service_pct": (single.groupby("true_type")["filtered_service"].mean() * 100).round(1).to_dict(),
        "top_confusions": Counter(zip(f.loc[~f.filtered_exact, "true"], f.loc[~f.filtered_exact, "filtered"])).most_common(10),
    }
    write_json(d / "summary.json", summary)
    confusion(res, "filtered").to_csv(d / "confusion_filtered.csv")
    confusion(res, "static").to_csv(d / "confusion_static.csv")
    try:
        from experiments.plots import plot_confusion
        plot_confusion(confusion(res, "filtered"), d / "confusion_filtered.png",
                       "Diagnosis confusion (5-fold by episode, filtered, fault rows)")
    except Exception as e:  # plotting is optional
        print("plot skipped:", e)
    for k, v in summary.items():
        print(f"{k}: {v}")
    print(f"\nwrote {d}")


if __name__ == "__main__":
    main()
