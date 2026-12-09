"""BN+MEU vs the three baselines in the simulator, on the same seeded scenarios.

For each seed: split episodes 70/30 (by episode), fit the BN on the 70%, then replay every
held-out episode through each policy. Reports mean ± std across seeds of MTTR, downtime,
unnecessary actions per incident and root-cause accuracy.

    python -m experiments.run_policies --seeds 0 1 2 3 4
"""

from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from experiments.common import DEFAULTS, fit_bn, load, out_dir, split_episodes, write_json
from simulator.runner import POLICIES, run_episode
from simulator.sim import Pools, SimBackend


def run(seeds, temper=DEFAULTS["temper"], phases=DEFAULTS["phases"], policies=POLICIES,
        max_ticks=36, df=None, quiet=False, planner_kw=None) -> pd.DataFrame:
    df = load() if df is None else df
    full = Pools(df)
    rows = []
    for seed in seeds:
        train, test = split_episodes(df, seed)
        bn = fit_bn(train, temper=temper, phases=phases)
        pools = Pools(test)
        scen = test[test["phase"] == "fault"].groupby("episode")["hyp"].first()
        none_eps = sorted(set(test["episode"]) - set(scen.index))
        scen = list(scen.items()) + [(e, frozenset()) for e in none_eps]
        for pol in policies:
            sim = SimBackend(pools, fallback=full, seed=seed)    # same RNG stream per policy
            for i, (ep, hyp) in enumerate(scen):
                r = run_episode(pol, sim, ep, hyp, bn=bn, seed=seed * 1000 + i, max_ticks=max_ticks,
                                planner_kw=planner_kw)
                r["seed"] = seed
                rows.append(r)
        if not quiet:
            print(f"seed {seed}: {len(scen)} held-out episodes x {len(policies)} policies", flush=True)
    return pd.DataFrame(rows)


def summarise(res: pd.DataFrame) -> pd.DataFrame:
    inc = res[res["had_fault"]]
    per_seed = []
    for (pol, seed), g in res.groupby(["policy", "seed"]):
        gi = inc[(inc.policy == pol) & (inc.seed == seed)]
        per_seed.append({
            "policy": pol, "seed": seed,
            "mttr_s": gi["mttr_capped_s"].mean(),
            "recovered_pct": 100 * gi["recovered"].mean(),
            "downtime_s": g["downtime_s"].mean(),
            "unnecessary_per_incident": g["unnecessary_actions"].sum() / max(len(gi), 1),
            "actions_per_episode": g["actions"].mean(),
            "false_alarm_actions": g["false_alarm_actions"].sum(),
            "disrupted_legit": g["disrupted_legit"].sum(),
            "first_action_target_pct": 100 * gi["first_action_target_correct"].dropna().astype(float).mean(),
            "rca_exact_pct": 100 * g["rca_exact"].mean() if "rca_exact" in g and g["rca_exact"].notna().any() else np.nan,
            "rca_service_pct": 100 * g["rca_service"].mean() if "rca_service" in g and g["rca_service"].notna().any() else np.nan,
        })
    ps = pd.DataFrame(per_seed)
    agg = ps.drop(columns="seed").groupby("policy").agg(["mean", "std"])
    return agg


def fmt(agg: pd.DataFrame) -> str:
    cols = sorted({c for c, _ in agg.columns}, key=list(dict.fromkeys(c for c, _ in agg.columns)).index)
    lines = ["| policy | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for pol, r in agg.iterrows():
        cells = []
        for c in cols:
            m, s = r[(c, "mean")], r[(c, "std")]
            cells.append("—" if pd.isna(m) else f"{m:.1f} ± {0 if pd.isna(s) else s:.1f}")
        lines.append(f"| {pol} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    ap.add_argument("--temper", type=float, default=DEFAULTS["temper"])
    ap.add_argument("--out", default="policies_sim")
    ap.add_argument("--cooldown-override", type=float, default=None,
                    help="experimental planner flag (off by default); use with a different --out")
    ap.add_argument("--policies", nargs="+", default=list(POLICIES))
    a = ap.parse_args()
    kw = {"cooldown_override": a.cooldown_override} if a.cooldown_override is not None else None
    res = run(a.seeds, temper=a.temper, policies=a.policies, planner_kw=kw)
    d = out_dir(a.out)
    res.to_csv(d / "episodes.csv", index=False)
    agg = summarise(res)
    table = fmt(agg)
    (d / "summary.md").write_text(f"Simulator, seeds {a.seeds}, temper {a.temper}\n\n{table}\n")
    by_fault = res[res.had_fault].groupby(["fault_types", "policy"])["mttr_capped_s"].mean().unstack().round(1)
    by_fault.to_csv(d / "mttr_by_fault.csv")
    write_json(d / "config.json", {"seeds": a.seeds, "temper": a.temper, "phases": DEFAULTS["phases"],
                                       "cooldown_override": a.cooldown_override})
    try:
        from experiments.plots import plot_policies
        plot_policies(agg, d / "policies.png")
    except Exception as e:
        print("plot skipped:", e)
    print(table)
    print(f"\nwrote {d}")


if __name__ == "__main__":
    main()
