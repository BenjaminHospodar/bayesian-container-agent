"""Report / demo figures from experiment artifacts.

    python -m experiments.plots timeline runs/agent-….jsonl --out src/experiments/results/timeline.png
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

COLORS = ["#2a6fdb", "#e07b39", "#3aa17e", "#c4453c", "#8a5cc2", "#6b7280"]
plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})


def plot_confusion(ct: pd.DataFrame, path: Path, title: str):
    m = ct.div(ct.sum(axis=1), axis=0).fillna(0)
    fig, ax = plt.subplots(figsize=(1 + 0.55 * m.shape[1], 1 + 0.45 * m.shape[0]))
    ax.imshow(m.values, cmap="Blues", vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(m.shape[1]), m.columns, rotation=45, ha="right")
    ax.set_yticks(range(m.shape[0]), m.index)
    for i in range(m.shape[0]):
        for j in range(m.shape[1]):
            v = m.values[i, j]
            if v >= 0.005:
                ax.text(j, i, f"{100 * v:.0f}", ha="center", va="center", fontsize=8,
                        color="white" if v > 0.6 else "black")
    ax.set_xlabel("predicted (filtered belief)")
    ax.set_ylabel("true cause")
    ax.set_title(title, fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def plot_lofo(table: pd.DataFrame, path: Path):
    cols = [("localization_pct", "right service"), ("anomaly_pct", "noticed anomaly"),
            ("remediation_pct", "remediated / no disruption")]
    x = np.arange(len(table))
    w = 0.27
    fig, ax = plt.subplots(figsize=(10, 3.6))
    for k, (c, lab) in enumerate(cols):
        ax.bar(x + (k - 1) * w, table[c], w, label=lab, color=COLORS[k])
    ax.set_xticks(x, table["held_out"], rotation=30, ha="right")
    ax.set_ylabel("% of held-out episodes / rows")
    ax.set_ylim(0, 105)
    ax.set_title("Leave-one-fault-type-out: never-seen fault types", fontsize=10)
    ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.32))
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def plot_policies(agg: pd.DataFrame, path: Path):
    metrics = [("mttr_s", "MTTR (s)"), ("downtime_s", "downtime per episode (s)"),
               ("unnecessary_per_incident", "unnecessary actions / incident")]
    order = [p for p in ["bn_meu", "threshold_rules", "docker_restart", "random_policy"] if p in agg.index]
    fig, axes = plt.subplots(1, len(metrics), figsize=(11, 3.2))
    for ax, (m, lab) in zip(axes, metrics):
        mean = agg.loc[order, (m, "mean")]
        std = agg.loc[order, (m, "std")].fillna(0)
        ax.bar(range(len(order)), mean, yerr=std, capsize=3,
               color=[COLORS[0] if p == "bn_meu" else COLORS[5] for p in order])
        ax.set_xticks(range(len(order)), [p.replace("_", "\n") for p in order], fontsize=8)
        ax.set_title(lab, fontsize=10)
    fig.suptitle("Simulator, held-out episodes, mean ± std over seeds", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def plot_timeline(audit: Path | str, path: Path, title: str | None = None, step_s: float = 5.0):
    recs = [json.loads(l) for l in Path(audit).read_text().splitlines() if l.strip()]
    if not recs:
        raise ValueError("empty audit log")
    t0 = recs[0]["timestamp"]
    t = np.array([r["timestamp"] - t0 for r in recs])
    svcs = sorted({s for r in recs for s in r["posteriors"]["by_service"]})
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 5.2), sharex=True,
                                   gridspec_kw={"height_ratios": [1, 1.3]})
    err = [((r.get("metrics") or {}).get("webapp_err_ratio")) for r in recs]
    p95 = [((r.get("metrics") or {}).get("webapp_p95_s")) for r in recs]
    ax1.plot(t, [np.nan if v is None else 100 * v for v in err], color=COLORS[3], label="webapp 5xx %")
    ax1.set_ylabel("5xx %")
    ax1b = ax1.twinx()
    ax1b.plot(t, [np.nan if v is None else v for v in p95], color=COLORS[1], label="webapp p95 (s)")
    ax1b.set_ylabel("p95 (s)")
    ax1.set_title(title or "Incident timeline: symptoms, beliefs and actions", fontsize=10)
    for k, s in enumerate(svcs):
        pf = [1 - r["posteriors"]["by_service"].get(s, {}).get("healthy", 0) for r in recs]
        ax2.plot(t, pf, color=COLORS[k % len(COLORS)], label=f"P({s} faulty)")
    ax2.set_ylim(-0.02, 1.02)
    ax2.set_ylabel("belief")
    ax2.set_xlabel("seconds")
    for r, tt in zip(recs, t):
        ch = r["chosen_action"]
        if ch["action"] != "noop":
            for ax in (ax1, ax2):
                ax.axvline(tt, color="black", lw=0.8, ls="--")
            ax2.text(tt, 1.0, f" {ch['action']}:{ch['target']}", fontsize=7, rotation=90, va="top")
        gt = r.get("ground_truth_fault") or []
        if gt and gt != ["none"]:
            ax2.axvspan(tt, tt + step_s, color="#f2c94c", alpha=0.12, lw=0)
    ax2.legend(frameon=False, fontsize=8, loc="center left", bbox_to_anchor=(1.01, 0.5))
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=["timeline"])
    ap.add_argument("audit")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title")
    a = ap.parse_args()
    plot_timeline(a.audit, Path(a.out), a.title)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
