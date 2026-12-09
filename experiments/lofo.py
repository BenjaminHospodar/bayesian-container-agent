"""Leave-One-Fault-Type-Out: can the agent cope with a fault type it has never seen?

For each injector fault type F: drop every episode containing F from training, fit the BN,
then test on the single-fault F episodes. Plain accuracy on F is 0 by construction (the model
has no state for it), so we score what still matters:
  localization  — top hypothesis blames exactly the right service
  anomaly       — P(all healthy) < 0.5 (it noticed something is wrong)
  remediation   — in the simulator, within 5 min, the agent's actions recover the service (for legit load:
                  it does NOT disrupt the users with a restart/redeploy)
  mapped_to     — which known cause it was mistaken for (a confusion row)

    python -m experiments.lofo
"""

from __future__ import annotations

import argparse
from collections import Counter

import pandas as pd

from experiments.common import DEFAULTS, df_to_md, fit_bn, load, out_dir, write_json
from experiments.diagnosis_cv import evaluate, type_of
from simulator.runner import run_episode
from simulator.sim import Pools, SimBackend

FAULT_TYPES = ["crash", "hang", "cpu_spike", "memory_leak", "cache_full", "net_delay", "net_partition",
               "bad_config", "bad_deploy", "traffic_spike", "jellyfin_stream"]
LEGIT = {"traffic_spike", "jellyfin_stream"}


def run(temper=DEFAULTS["temper"], seed=0, types=FAULT_TYPES, planner_kw=None):
    df = load()
    full = Pools(df)
    rows, per_row = [], []
    for F in types:
        has = df["fault_set"].map(lambda s: F in s)
        train = df[~df["episode"].isin(set(df.loc[has, "episode"]))]
        test = df[has & (df["fault_set"].map(len) == 1)]
        test_eps = set(test["episode"])
        test = df[df["episode"].isin(test_eps)]
        if test.empty:
            continue
        bn = fit_bn(train, temper=temper)
        r = evaluate(bn, test)
        f = r[r["phase"] == "fault"].copy()
        f["held_out"] = F
        per_row.append(f)
        # remediation in the simulator with the LOFO model
        sim = SimBackend(Pools(test), fallback=full, seed=seed)
        scen = test[test["phase"] == "fault"].groupby("episode")["hyp"].first()
        # 5 min: a never-seen fault needs several tries, and each outcome takes the 30 s
        # evidence window (+1 tick) to judge, so 3 min turns remediation into a race with the cap
        sims = [run_episode("bn_meu", sim, ep, h, bn=bn, seed=seed, max_ticks=60, planner_kw=planner_kw) for ep, h in scen.items()]
        sims = pd.DataFrame(sims)
        if F in LEGIT:
            remed = 100 * (sims["disrupted_legit"] == 0).mean()
        else:
            remed = 100 * sims["recovered"].mean()
        mapped = Counter(f["filtered_type"]).most_common(4)
        rows.append({
            "held_out": F, "test_episodes": len(scen), "fault_rows": len(f),
            "localization_pct": round(100 * f["filtered_service"].mean(), 1),
            "anomaly_pct": round(100 * (f["p_healthy"] < 0.5).mean(), 1),
            "remediation_pct": round(remed, 1),
            "sim_mttr_s": round(sims.loc[sims.had_fault, "mttr_capped_s"].mean(), 1) if sims.had_fault.any() else None,
            "mapped_to": ", ".join(f"{k} {100 * v / len(f):.0f}%" for k, v in mapped),
        })
        print(rows[-1], flush=True)
    return pd.DataFrame(rows), pd.concat(per_row, ignore_index=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--temper", type=float, default=DEFAULTS["temper"])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cooldown-override", type=float, default=None,
                    help="experimental planner flag (off by default); results go to lofo_override/")
    ap.add_argument("--types", nargs="+", default=FAULT_TYPES)
    a = ap.parse_args()
    kw = {"cooldown_override": a.cooldown_override} if a.cooldown_override is not None else None
    table, rows = run(a.temper, a.seed, types=a.types, planner_kw=kw)
    d = out_dir("lofo" if kw is None else "lofo_override")
    table.to_csv(d / "lofo.csv", index=False)
    rows.to_csv(d / "rows.csv", index=False)
    conf = pd.crosstab(rows["held_out"], rows["filtered_type"])
    conf.to_csv(d / "confusion.csv")
    md = df_to_md(table)
    extra = "" if kw is None else f", cooldown_override {a.cooldown_override}"
    (d / "summary.md").write_text(f"LOFO (temper {a.temper}, seed {a.seed}{extra})\n\n{md}\n")
    write_json(d / "config.json", {"temper": a.temper, "seed": a.seed, "cooldown_override": a.cooldown_override})
    try:
        from experiments.plots import plot_confusion, plot_lofo
        plot_lofo(table, d / "lofo.png")
        plot_confusion(conf, d / "confusion.png", "LOFO: held-out fault type → what the agent called it")
    except Exception as e:
        print("plot skipped:", e)
    print(table.to_string(index=False))
    print(f"\nwrote {d}")


if __name__ == "__main__":
    main()
