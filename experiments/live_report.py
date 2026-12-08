"""Score a live run: join the agent's JSONL audit with inject.py's episode records.

    python -m experiments.live_report runs/first-live            # dir with agent.jsonl + episodes.jsonl
    python -m experiments.live_report runs/first-live --plots     # + one incident timeline per episode

Per episode: fault, MTTR / recovered / downtime (measured by inject.py's own 1 s probes),
the agent's actions inside the episode, whether the first action hit the true target with an
action that actually fixes that fault (SIM_EFFECT = the injector's mechanics), the agent's top
diagnosis when it first acted, and actions taken during the healthy warm-up (false alarms).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from agent.causes import FAULT_TO_STATE, LEGIT_STATES
from experiments.common import df_to_md
from simulator.sim import SIM_EFFECT


def load_jsonl(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def top_belief(first: dict | None, during: list[dict]) -> str:
    rec = first or (during[min(6, len(during) - 1)] if during else None)
    if not rec or "posteriors" not in rec:          # baselines keep no belief
        return ""
    return rec["posteriors"]["top"][0][0]


def fixes(action: str, fault: str, params: dict) -> bool:
    state = FAULT_TO_STATE.get(fault, fault)
    if fault == "jellyfin_stream" and params.get("mode") == "direct":
        state = "stream_direct"
    return bool(SIM_EFFECT.get(action, {}).get(state))


def score(run_dir: Path) -> pd.DataFrame:
    a = run_dir / "agent.jsonl"          # absent for docker_restart (no process: Docker itself acts)
    audit = load_jsonl(a) if a.exists() else []
    eps = load_jsonl(run_dir / "episodes.jsonl")
    rows = []
    for ep in eps:
        f = ep["faults"][0] if ep["faults"] else {"fault": "none", "target": None, "params": {}}
        t_w, t0, t1 = ep["t_warmup"], ep["t_start"], ep["t_end"]
        during = [r for r in audit if t0 <= r["timestamp"] <= t1]
        warm = [r for r in audit if t_w <= r["timestamp"] < t0]
        acts = [r for r in during if r["chosen_action"]["action"] not in ("noop",)]
        first = acts[0] if acts else None
        legit = bool(f.get("legit"))
        state = FAULT_TO_STATE.get(f["fault"], f["fault"])
        disruptive = [a for a in acts if a["chosen_action"]["action"] in ("restart_container", "redeploy_known_good")
                      and a["chosen_action"]["target"] == f["target"] and legit]
        useful = [a for a in acts if a["chosen_action"]["target"] == f["target"]
                  and fixes(a["chosen_action"]["action"], f["fault"], f.get("params", {}))]
        rows.append({
            "episode": ep["episode"], "fault": f["fault"], "target": f["target"],
            "params": ",".join(f"{k}={v}" for k, v in (f.get("params") or {}).items()
                               if k in ("mode", "variant", "delay_ms", "error_rate", "viewers")),
            "recovered": not ep.get("timed_out", True), "mttr_s": ep.get("mttr_s"),
            "downtime_s": ep.get("downtime_s"),
            "first_action": (f"{first['chosen_action']['action']}:{first['chosen_action']['target']}"
                             f" @{first['timestamp'] - t0:.0f}s") if first else "none",
            "first_top_belief": top_belief(first, during),
            "actions": len(acts),
            "fixing_action_taken": bool(useful) if not legit or state == "transcode" else None,
            "unnecessary": len(acts) - len(useful[:1]),
            "disrupted_legit": len(disruptive),
            "warmup_false_alarms": sum(1 for r in warm if r["chosen_action"]["action"] != "noop"),
        })
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir")
    ap.add_argument("--plots", action="store_true")
    a = ap.parse_args()
    d = Path(a.run_dir)
    res = score(d)
    res.to_csv(d / "live_scores.csv", index=False)
    md = df_to_md(res.drop(columns=["episode"]))
    (d / "live_summary.md").write_text(md + "\n")
    print(md)
    inc = res[res["fault"].isin([k for k, v in FAULT_TO_STATE.items() if v not in LEGIT_STATES])]
    print(f"\nfaults: {len(inc)}  recovered: {inc.recovered.sum()}  "
          f"mean MTTR (recovered): {inc.loc[inc.recovered, 'mttr_s'].mean():.1f}s  "
          f"downtime total: {res.downtime_s.sum():.0f}s  "
          f"unnecessary actions: {res.unnecessary.sum()}  warm-up false alarms: {res.warmup_false_alarms.sum()}")
    if a.plots:
        from experiments.plots import plot_timeline
        audit = load_jsonl(d / "agent.jsonl")
        for ep in load_jsonl(d / "episodes.jsonl"):
            recs = [r for r in audit if ep["t_warmup"] <= r["timestamp"] <= ep["t_end"] + 15]
            if not recs:
                continue
            tmp = d / f"_tl_{ep['episode']}.jsonl"
            tmp.write_text("\n".join(json.dumps(r) for r in recs))
            name = "+".join(ep["causes"])
            plot_timeline(tmp, d / f"timeline_{name.replace(':', '_')}.png", title=f"Live: {name}")
            tmp.unlink()


if __name__ == "__main__":
    main()
