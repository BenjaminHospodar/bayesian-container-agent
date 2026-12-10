"""Replay one fault scenario in the simulator with any policy, writing the same JSONL audit as live.

    python -m simulator.run --fault cache_full:redis --policy bn_meu --audit runs/sim-cache.jsonl
    python -m simulator.run --fault hang:postgres --seed 3
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agent.bn_diagnosis import BNDiagnosis
from agent.causes import hyp_str, parse_label
from agent.data import TRAIN_TOPOLOGY, load_steps
from agent.discovery import from_labels
from agent.loop import DEFAULT_MODEL
from simulator.runner import make_policy, score
from simulator.sim import Pools, SimBackend


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fault", required=True, help="steps.csv label, e.g. hang:postgres or crash:redis+traffic_spike:webapp")
    ap.add_argument("--policy", default="bn_meu")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--audit")
    a = ap.parse_args()
    df = load_steps()
    want = "+".join(sorted(a.fault.split("+")))
    eps = sorted(df.loc[(df["label"] == want) & (df["phase"] == "fault"), "episode"].unique())
    if not eps:
        raise SystemExit(f"no recorded episode with label {want!r}")
    ep = eps[a.seed % len(eps)]
    hyp = df.loc[(df["episode"] == ep) & (df["phase"] == "fault"), "hyp"].iloc[0]
    sim = SimBackend(Pools(df), seed=a.seed)
    bn = BNDiagnosis.load(a.model).compile(from_labels(TRAIN_TOPOLOGY)) if a.policy == "bn_meu" else None
    sim.start(ep, hyp)
    pol = make_policy(a.policy, sim, bn, a.seed)
    out = open(a.audit, "w") if a.audit else None
    while not sim.done:
        rec = pol.step()
        rec.setdefault("timestamp", sim.now())
        if out:
            out.write(json.dumps(rec, default=str) + "\n")
        ch = rec["chosen_action"]
        if ch["action"] != "noop" or rec["tick"] in (sim.ep.warmup, sim.ep.warmup + 1):
            top = rec.get("posteriors", {}).get("top", [["-", 0]])[0]
            print(f"t={sim.now():6.0f}s belief={top} -> {ch['action']}:{ch['target']}  truth={rec.get('ground_truth_fault')}")
        sim.advance()
    print(json.dumps(score(a.policy, sim, pol, hyp, sim.ep.warmup), default=str, indent=1))
    if out:
        print("audit:", Path(a.audit))
    print("scenario:", ep, hyp_str(hyp), "(", hyp_str(parse_label(want)), ")")


if __name__ == "__main__":
    main()
