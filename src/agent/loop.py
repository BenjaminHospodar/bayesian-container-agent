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

from agent import features as F
from agent.bn_diagnosis import BeliefFilter, BNDiagnosis
from agent.discretize import BIN_NAMES, NORMAL
from agent.meu_planner import MEUPlanner

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = Path(__file__).resolve().parent / "artifacts" / "model.json"
KEY_METRICS = ["webapp_err_ratio", "webapp_p95_s", "webapp_req_rate", "lxc_cpu_cores"]


class Agent:
    def __init__(self, bn: BNDiagnosis, backend, planner: MEUPlanner | None = None,
                 audit_path: Path | str | None = None, dry_run: bool = False, p_stay: float = 0.9,
                 episode: str | None = None, settle_ticks: int = 12):
        self.bn, self.backend = bn, backend
        # A newly discovered service has no data of its own, so for settle_ticks (60 s) the agent
        # only watches it: it learns what normal looks like for that service before judging it.
        # Without this, a new idle container looked faulty (no metrics yet on its first tick, then
        # values below anything seen in training), got restarted, and that "failed" restart
        # discounted the fix it needed when it really crashed (demo rehearsal, Dec 8).
        self.settle_ticks = settle_ticks
        self.settle_until: dict[str, int] = {}
        self.samples: dict[str, dict[str, list]] = {}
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
        self.history: list[dict] = []

    def _own_features(self, svc: str) -> list[str]:
        names = self.bn.topology.names
        return [f for f in self.bn.features if F.owner(f, names)[0] == svc]

    def _sync_topology(self):
        topo = self.backend.topology()
        if topo.signature() != self.sig:          # new / removed service: rebuild, no retraining
            self.bn.compile(topo)
            self.filter = BeliefFilter(self.bn, self.p_stay)
            self.sig = topo.signature()
            disc = self.bn.disc
            for s in topo.names:
                own = self._own_features(s)
                unseen = own and not any(f in disc.th or f in disc.absent_ok for f in own)
                if unseen and s not in self.settle_until:
                    self.settle_until[s] = self.tick + self.settle_ticks
                    self.samples[s] = {f: [] for f in own}
            for s in [s for s in self.settle_until if s not in topo.names]:
                self.settle_until.pop(s)
                self.samples.pop(s, None)
            self.planner.settling = set(self.settle_until)
            return True
        return False

    def _settle(self, obs: dict, bins) -> list[str]:
        """Record settling services' raw values, keep their evidence neutral, and learn their
        baseline once the window is over. Returns the services that finished this tick."""
        done = []
        for s, until in list(self.settle_until.items()):
            for f, vals in self.samples[s].items():
                vals.append(obs.get(f))
                bins[self.bn.features.index(f)] = NORMAL
            if self.tick >= until:
                self.bn.disc.fit_online(self.samples.pop(s))
                self.settle_until.pop(s)
                done.append(s)
        self.planner.settling = set(self.settle_until)
        return done

    def step(self) -> dict:
        onboarded = self._sync_topology()
        topo = self.bn.topology
        obs = self.backend.observe()
        bins = self.bn.bins(obs)
        settled = self._settle(obs, bins)
        self.filter.predict(*self.last)
        b = self.filter.update(bins)
        outcomes = self.planner.observe_outcomes(self.bn, b, self.tick)
        choice = self.planner.decide(self.bn, b, topo, self.tick)
        result = {"ok": True, "detail": "noop"}
        if choice.action != "noop":
            result = ({"ok": True, "detail": "dry-run: not executed"} if self.dry_run
                      else self.backend.act(choice.action, choice.target))
            self.planner.record(choice.action, choice.target, self.tick)
        self.last = (choice.action, choice.target) if (choice.action != "noop" and result.get("ok")
                                                       and not self.dry_run) else ("noop", None)
        marg = self.bn.marginals(b)
        rec = {
            "timestamp": self.backend.now(), "tick": self.tick, "episode": self.episode,
            "topology": {s: {"priority": topo.priority(s), "depends_on": topo.services[s].depends_on}
                         for s in topo.names} if onboarded else None,
            "settling": sorted(self.settle_until), "baseline_learned": settled,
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
    ap.add_argument("--state-file", default="/opt/selfheal/faults/state/active.json",
                    help="inject.py state, read for ground truth in the audit only")
    ap.add_argument("--audit", default=str(REPO_ROOT / "runs" / f"agent-{time.strftime('%Y%m%dT%H%M%S')}.jsonl"))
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
                if rec.get("topology"):                # a service appeared or left: show the new graph
                    svcs = ", ".join(f"{s}[{v['priority']}]" + (f"<-{'+'.join(v['depends_on'])}" if v["depends_on"] else "")
                                     for s, v in rec["topology"].items())
                    print(f"[{rec['tick']:4d}] topology changed: {svcs} -> network rebuilt, no retraining", flush=True)
                    if rec.get("settling"):
                        print(f"       new, watching for 60 s to learn its normal range: {', '.join(rec['settling'])}", flush=True)
                for s in rec.get("baseline_learned") or []:
                    print(f"[{rec['tick']:4d}] learned what normal looks like for {s}; it is now managed", flush=True)
                print(f"[{rec['tick']:4d}] top={top} -> {act}"
                      f"{' (dry-run)' if a.dry_run and ch['action'] != 'noop' else ''}"
                      f"  gt={rec['ground_truth_fault']}", flush=True)
                if ch["action"] != "noop":             # say why, so a live audience can follow
                    print(f"       why: {rec['rationale']}", flush=True)
            n += 1
            time.sleep(max(0.0, a.interval - (time.time() - t0)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
