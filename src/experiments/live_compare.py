"""Aggregate the overnight live comparison: one row per policy, mean ± std over rounds.

    python -m experiments.live_compare runs/overnight        # dirs <policy>-r<round>/
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from experiments.common import df_to_md
from experiments.live_report import score

LEGIT = {"traffic_spike", "jellyfin_stream"}
ORDER = ["bn_meu", "threshold_rules", "docker_restart", "random_policy"]


def collect(root: Path) -> pd.DataFrame:
    frames = []
    for d in sorted(root.glob("*-r*")):
        if not (d / "episodes.jsonl").exists() or not (d / "episodes.jsonl").stat().st_size:
            continue
        policy, _, rnd = d.name.rpartition("-r")
        df = score(d)
        df["policy"], df["round"] = policy, int(rnd)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def summarise(res: pd.DataFrame) -> pd.DataFrame:
    inc = res[~res["fault"].isin(LEGIT)]
    per_round = []
    for (pol, rnd), g in res.groupby(["policy", "round"]):
        gi = inc[(inc.policy == pol) & (inc["round"] == rnd)]
        cap = 120.0                                   # unrecovered episodes count as the full window
        per_round.append({
            "policy": pol, "round": rnd,
            "recovered_pct": 100 * gi["recovered"].mean(),
            "mttr_s": gi["mttr_s"].fillna(cap).mean(),
            "downtime_s": g["downtime_s"].sum(),
            "unnecessary_per_incident": g["unnecessary"].sum() / max(len(gi), 1),
            "disrupted_legit": g["disrupted_legit"].sum(),
            "warmup_false_alarms": g["warmup_false_alarms"].sum(),
        })
    pr = pd.DataFrame(per_round)
    agg = pr.drop(columns="round").groupby("policy").agg(["mean", "std"])
    rows = []
    for pol in [p for p in ORDER if p in agg.index]:
        r = {"policy": pol, "rounds": int((pr.policy == pol).sum())}
        for c in ["recovered_pct", "mttr_s", "downtime_s", "unnecessary_per_incident", "disrupted_legit", "warmup_false_alarms"]:
            m, s = agg.loc[pol, (c, "mean")], agg.loc[pol, (c, "std")]
            r[c] = f"{m:.1f} ± {0 if pd.isna(s) else s:.1f}"
        rows.append(r)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root")
    ap.add_argument("--out", default="src/experiments/results/live_overnight")
    a = ap.parse_args()
    res = collect(Path(a.root))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res.to_csv(out / "episodes_scored.csv", index=False)
    table = summarise(res)
    by_fault = res.pivot_table(index="fault", columns="policy", values="recovered", aggfunc="mean").mul(100).round(0)
    mttr = res.pivot_table(index="fault", columns="policy", values="mttr_s", aggfunc="mean").round(1)
    md = ("MTTR counts unrecovered episodes as 120 s. Downtime = seconds of failing probes per round "
          "(11 episodes).\n\n" + df_to_md(table) + "\n\nRecovered % by fault:\n\n" + df_to_md(by_fault.reset_index())
          + "\n\nMean MTTR (s, recovered only) by fault:\n\n" + df_to_md(mttr.reset_index()) + "\n")
    (out / "summary.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
