"""The agent tick: observe → filter (predict + update) → MEU → act → JSONL audit.

    python -m agent.loop --prom http://localhost:9090 --dry-run          # watch, log, don't act
    python -m agent.loop --prom http://localhost:9090 --audit runs/live.jsonl
    python -m agent.loop --remote root@10.0.0.224 --dry-run             # from a laptop over ssh
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from agent import features as F
from agent.bn_diagnosis import BeliefFilter, BNDiagnosis
from agent.discretize import BIN_NAMES, NORMAL
from agent.meu_planner import MEUPlanner
from agent.paths import DEFAULT_STATE_FILE, REPO_ROOT

ROOT = REPO_ROOT
DEFAULT_MODEL = ROOT / "agent" / "artifacts" / "model.json"
KEY_METRICS = ["webapp_err_ratio", "webapp_p95_s", "webapp_req_rate", "lxc_cpu_cores"]
WINDOW_TICKS = F.WINDOW_S // F.STEP_S


def evidence_weights(bn: BNDiagnosis, since_action: int, window_ticks: int = WINDOW_TICKS):
    """Per-feature likelihood weights for the tick `since_action` ticks after an executed action.

    The belief already absorbed the pre-action evidence, and apply_action() then moved mass to
    "fixed". Windowed features (rates, log counts, p95 over the trailing 30 s) keep showing the
    pre-action symptoms until the window has turned over, plus the action's own disruption
    (restart downtime, hung requests that complete after an unpause). Counting them again
    re-applies the old symptoms against the post-action state: live, the belief drifted to
    whatever still matched them (redis:net_delay+webapp:mem after a webapp redeploy) and the
    agent acted again the moment the cooldown lifted (overnight run, demo rehearsal, Dec 10).
    So for ticks 1..W after an action, windowed features get weight 0 and only instant gauges
    (running, reachable, ...) update the belief. The planner judges the outcome at W + 1, on the
    first fully post-action window. Returns None (full weight) otherwise."""
    if not 1 <= since_action <= window_ticks:
        return None
    return np.array([1.0 if t in F.INSTANT_FTYPES else 0.0 for t in bn.ftypes])


class Agent:
    def __init__(self, bn: BNDiagnosis, backend, planner: MEUPlanner | None = None,
                 audit_path: Path | str | None = None, dry_run: bool = False, p_stay: float = 0.9,
                 episode: str | None = None):
        self.bn, self.backend = bn, backend
        self.planner = planner or MEUPlanner()
        self.dry_run, self.p_stay, self.episode = dry_run, p_stay, episode
        self.audit = open(audit_path, "a") if audit_path else None
        self.tick = 0
        self.sig = None
        self.filter: BeliefFilter | None = None
        if bn.topology is not None and len(bn.hyps):     # already compiled: reuse it
            self.sig = bn.topology.signature()
            self.filter = BeliefFilter(bn, p_stay)
        self.last: tuple[str, str | None] = ("noop", None)
        self.acted_at = -10**9                       # tick of the last executed action
        self.history: list[dict] = []

    def _sync_topology(self):
        topo = self.backend.topology()
        if topo.signature() != self.sig:          # new / removed service: rebuild, no retraining
            self.bn.compile(topo)
            self.filter = BeliefFilter(self.bn, self.p_stay)
            self.sig = topo.signature()
            return True
        return False

    def step(self) -> dict:
        onboarded = self._sync_topology()
        topo = self.bn.topology
        obs = self.backend.observe()
        bins = self.bn.bins(obs)
        self.filter.predict(*self.last)
        since = self.tick - self.acted_at
        weights = evidence_weights(self.bn, since)
        b = self.filter.update(bins, weights)
        outcomes = self.planner.observe_outcomes(self.bn, b, self.tick)
        choice = self.planner.decide(self.bn, b, topo, self.tick)
        result = {"ok": True, "detail": "noop"}
        if choice.action != "noop":
            result = ({"ok": True, "detail": "dry-run: not executed"} if self.dry_run
                      else self.backend.act(choice.action, choice.target))
            self.planner.record(choice.action, choice.target, self.tick)
        self.last = (choice.action, choice.target) if (choice.action != "noop" and result.get("ok")
                                                       and not self.dry_run) else ("noop", None)
        if self.last[0] != "noop":
            self.acted_at = self.tick
        marg = self.bn.marginals(b)
        rec = {
            "timestamp": self.backend.now(), "tick": self.tick, "episode": self.episode,
            "topology": {s: {"priority": topo.priority(s), "depends_on": topo.services[s].depends_on}
                         for s in topo.names} if onboarded else None,
            # ticks since the last action while windowed evidence is held back as stale, else None
            "evidence_stale_for": None if weights is None else since,
            "metrics": {k: obs.get(k) for k in KEY_METRICS + [f"{s}_running" for s in topo.names]},
            "evidence": {f: {"value": obs.get(f), "bin": BIN_NAMES[x]}
                         for f, x in zip(self.bn.features, bins) if x != NORMAL},
            "posteriors": {"top": self.bn.top(b, 5),
                           "by_service": {s: {c: round(p, 4) for c, p in sorted(m.items(), key=lambda kv: -kv[1]) if p >= 0.01}
                                          for s, m in marg.items()}},
            "expected_utilities": {f"{r['action']}:{r['target'] or '-'}": r["eu"] for r in choice.table},
            "chosen_action": {"action": choice.action, "target": choice.target, "eu": choice.eu,
                              "executed": choice.action != "noop" and not self.dry_run,
                              "result": result.get("detail")},
            "rationale": choice.rationale + ("; " + "; ".join(outcomes) if outcomes else ""),
            "ground_truth_fault": self.backend.ground_truth(),
        }
        if self.audit:
            self.audit.write(json.dumps(rec, default=str) + "\n")
            self.audit.flush()
        self.history.append(rec)
        self.tick += 1
        return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--prom", default="http://localhost:9090")
    ap.add_argument("--remote", help="user@host: run docker over ssh and read Prometheus on host:9090")
    ap.add_argument("--state-file", default=str(DEFAULT_STATE_FILE),
                    help="inject.py state, read for ground truth in the audit only")
    ap.add_argument("--audit", default=str(ROOT / "runs" / f"agent-{time.strftime('%Y%m%dT%H%M%S')}.jsonl"))
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--ticks", type=int, default=0, help="stop after N ticks (0 = forever)")
    ap.add_argument("--dry-run", action="store_true", help="decide and log, never act")
    ap.add_argument("--policy", default="bn_meu", choices=["bn_meu", "threshold_rules", "random_policy"],
                    help="run a baseline live instead (docker_restart = RESTART_POLICY, no process)")
    ap.add_argument("--seed", type=int, default=0, help="random_policy seed")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    from agent.observers.live import LiveBackend
    prom = a.prom
    if a.remote and a.prom == "http://localhost:9090":
        prom = f"http://{a.remote.split('@')[-1]}:9090"
    backend = LiveBackend(prom=prom, remote=a.remote, state_file=a.state_file)
    Path(a.audit).parent.mkdir(parents=True, exist_ok=True)
    if a.policy == "bn_meu":
        agent = Agent(BNDiagnosis.load(a.model), backend, audit_path=a.audit, dry_run=a.dry_run)
    else:
        from baselines import RandomPolicy, ThresholdPolicy
        if a.dry_run:
            backend.act = lambda action, target: {"ok": True, "detail": "dry-run: not executed"}
        agent = (ThresholdPolicy(backend) if a.policy == "threshold_rules"
                 else RandomPolicy(backend, seed=a.seed))
        agent.audit = open(a.audit, "a")
    print(f"{a.policy}: model={a.model} prom={prom} audit={a.audit} dry_run={a.dry_run}")
    n = 0
    try:
        while not a.ticks or n < a.ticks:
            t0 = time.time()
            rec = agent.step()
            if a.policy != "bn_meu":
                rec["timestamp"] = backend.now()
                agent.audit.write(json.dumps(rec, default=str) + "\n")
                agent.audit.flush()
            if not a.quiet:
                ch = rec["chosen_action"]
                act = "noop" if ch["action"] == "noop" else f"{ch['action']}:{ch['target']}"
                top = rec["posteriors"]["top"][0] if "posteriors" in rec else rec.get("rationale")
                print(f"[{rec['tick']:4d}] top={top} -> {act}"
                      f"{' (dry-run)' if a.dry_run and ch['action'] != 'noop' else ''}"
                      f"  gt={rec['ground_truth_fault']}", flush=True)
            n += 1
            time.sleep(max(0.0, a.interval - (time.time() - t0)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
