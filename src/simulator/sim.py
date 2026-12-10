"""Seeded simulator that replays *real* evidence (see README Methods; simulator/).

Each episode:
  1. picks a real episode's fault set (same mix as `inject.py run`), with a seeded RNG
  2. warm-up: healthy rows; then that episode's own onset rows; then rows from the pool of
     real `fault` rows with the same hidden state
  3. actions change the hidden state through SIM_EFFECT (the injector's actual mechanics);
     the next rows come from the pool matching the new state (healthy once everything is fixed).
     Evidence lags a fix by `lag_ticks` (collect.py uses a 30 s trailing window).

It implements the EnvironmentBackend protocol, so agent.loop.Agent and the baselines run on
it unchanged.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from agent import features as F
from agent.causes import LEGIT_STATES, SEVERITY, STATE_TO_FAULT
from agent.data import TRAIN_TOPOLOGY
from agent.discovery import Topology, from_labels

# What each action really does to each hidden state (crisp, from faults/inject.py).
SIM_EFFECT = {
    "restart_container": {"crash": 1, "hang": 1, "cpu": 1, "mem": 1, "net_delay": 1, "cache": 1,
                          "transcode": 1},
    "redeploy_known_good": {"config": 1, "deploy": 1, "crash": 1},
    "reconnect_network": {"net_partition": 1},
    "flush_cache": {"cache": 1},
    "throttle_low_priority": {"transcode": 1, "cpu": 1},     # mitigates contention, doesn't fix
}
# Fraction of webapp requests failing while a state is active on a high-priority path.
OUTAGE_FRAC = {"crash": 1.0, "hang": 1.0, "net_partition": 1.0, "cache": 1.0, "config": 1.0,
               "net_delay": 0.7, "deploy": 0.36}
META_COLS = ["episode", "seed", "t", "t_since_inject", "phase", "label", "fault_types",
             "fault_targets", "n_faults", "legit_load", "hyp", "fault_set"]


class Pools:
    """Real rows indexed by hidden state, for building observations."""

    def __init__(self, df: pd.DataFrame):
        self.cols = [c for c in df.columns if c not in META_COLS]
        rec = df[self.cols].to_dict("records")
        self.healthy = [r for r, h, ph in zip(rec, df["hyp"], df["phase"]) if not h]
        self.by_hyp: dict[frozenset, list[dict]] = defaultdict(list)
        for r, h, ph in zip(rec, df["hyp"], df["phase"]):
            if h and ph == "fault":
                self.by_hyp[h].append(r)
        self.onset: dict[str, list[dict]] = defaultdict(list)
        for r, ep, ph in zip(rec, df["episode"], df["phase"]):
            if ph == "onset":
                self.onset[ep].append(r)


@dataclass
class Comp:
    svc: str
    state: str
    status: str = "active"           # active | mitigated | fixed
    changed_tick: int = -999


@dataclass
class SimEpisode:
    episode: str
    hyp: frozenset
    warmup: int = 6
    max_ticks: int = 36             # ticks after injection (36 × 5 s = 3 min)
    lag_ticks: int = 6             # = 30 s trailing window / 5 s tick (seen live)
    comps: dict[str, Comp] = field(default_factory=dict)


class SimBackend:
    STEP_S = 5.0

    def __init__(self, pools: Pools, fallback: Pools | None = None, seed: int = 0,
                 topology_entries: list[dict] | None = None):
        self.pools, self.fallback = pools, fallback or pools
        self.rng = np.random.default_rng(seed)
        self.topo = from_labels(topology_entries or TRAIN_TOPOLOGY)
        self._svc_cols = {s: [c for c in self.pools.cols if F.owner(c, self.topo.names)[0] == s]
                          for s in self.topo.names}
        self.ep: SimEpisode | None = None
        self.t = 0
        self.log: list[dict] = []
        self.transient: dict[str, int] = {}
        self.throttled: set[str] = set()

    # ------------------------------------------------------------------ episode control
    def start(self, episode: str, hyp: frozenset, warmup: int = 6, max_ticks: int = 36):
        self.ep = SimEpisode(episode, hyp, warmup, max_ticks)
        self.ep.comps = {s: Comp(s, c) for s, c in hyp}
        self.t = -warmup
        self.log = []
        self.transient = {}
        self.throttled = set()

    def advance(self):
        self.log.append(self._snapshot())
        self.transient = {s: n - 1 for s, n in self.transient.items() if n > 1}
        self.t += 1

    @property
    def done(self) -> bool:
        return self.t >= self.ep.max_ticks

    # ------------------------------------------------------------------ backend protocol
    def topology(self) -> Topology:
        return self.topo

    def now(self) -> float:
        return self.t * self.STEP_S

    def ground_truth(self) -> list[str]:
        if self.t < 0:
            return ["none"]
        live = [c for c in self.ep.comps.values() if c.status != "fixed"]
        return [f"{STATE_TO_FAULT.get(c.state, c.state)}:{c.svc}" for c in live] or ["none"]

    def _pick(self, rows: list[dict]) -> dict:
        return dict(rows[self.rng.integers(len(rows))])

    def _state_rows(self, hyp: frozenset) -> list[dict] | None:
        return self.pools.by_hyp.get(hyp) or self.fallback.by_hyp.get(hyp)

    def observe(self) -> dict:
        ep = self.ep
        if self.t < 0:
            row = self._pick(self.pools.healthy)
        else:
            # evidence still shows a component for lag_ticks after it was fixed
            shown = [c for c in ep.comps.values() if c.status == "active"
                     or (c.status == "fixed" and self.t - c.changed_tick < ep.lag_ticks)]
            untouched = all(c.status == "active" and c.changed_tick < 0 for c in ep.comps.values())
            onset = self.pools.onset.get(ep.episode) or self.fallback.onset.get(ep.episode) or []
            hyp = frozenset((c.svc, c.state) for c in shown)
            if untouched and self.t < len(onset):
                row = dict(onset[self.t])
            elif not hyp:
                row = self._pick(self.pools.healthy)
            elif self._state_rows(hyp):
                row = self._pick(self._state_rows(hyp))
            else:                                   # composite: healthy base + each faulty service's columns
                row = self._pick(self.pools.healthy)
                for c in shown:
                    single = self._state_rows(frozenset({(c.svc, c.state)}))
                    if single:
                        src = self._pick(single)
                        for col in self._svc_cols[c.svc] + ["webapp_err_ratio", "webapp_p95_s", "webapp_req_rate"]:
                            row[col] = src.get(col)
            for c in ep.comps.values():
                # Throttled contention: the hog keeps its own signature (logs, disk, network) but
                # is capped. Its usage relative to the *new* 0.5-CPU limit pins near 100%, while
                # the host and the high-priority services get their CPU back (healthy base row).
                if c.status == "mitigated" and c.svc in self.throttled:
                    single = self._state_rows(frozenset({(c.svc, c.state)}))
                    if single:
                        src = self._pick(single)
                        for col in self._svc_cols[c.svc]:
                            row[col] = src.get(col)
                        row[f"{c.svc}_cpu_pct"] = 0.95
                        row[f"{c.svc}_cpu_throttled"] = 0.8
                        if row.get("lxc_cpu_cores") is not None:
                            row["lxc_cpu_cores"] = row["lxc_cpu_cores"] + 0.5
        for s in self.transient:                    # a restart blinks the container out briefly
            crash = self._state_rows(frozenset({(s, "crash")}))
            if crash:
                src = self._pick(crash)
                for col in self._svc_cols[s]:
                    row[col] = src.get(col)
        return {k: (None if (isinstance(v, float) and v != v) else v) for k, v in row.items()}

    def act(self, action: str, target: str | None) -> dict:
        rec = {"tick": self.t, "action": action, "target": target, "effective": False,
               "fixed": [], "disrupted_legit": False}
        if action == "noop" or target is None:
            return {"ok": True, "detail": "noop"}
        comp = self.ep.comps.get(target) if self.ep else None
        active = comp if comp and comp.status != "fixed" else None
        eff = SIM_EFFECT.get(action, {})
        if action in ("restart_container", "redeploy_known_good"):
            if active and active.state in LEGIT_STATES:
                rec["disrupted_legit"] = True
            recreated = action == "restart_container" or (active and active.state in ("config", "deploy", "crash"))
            if recreated and not (active and active.state == "hang" and action == "restart_container"):
                self.transient[target] = 1
        if action == "throttle_low_priority":
            self.throttled.add(target)
            if active and eff.get(active.state):
                active.status, active.changed_tick = "mitigated", self.t
                rec["effective"] = True
        elif action == "unthrottle":
            self.throttled.discard(target)
            if comp and comp.status == "mitigated":
                comp.status, comp.changed_tick = "active", self.t
        elif active and self.rng.random() < eff.get(active.state, 0):
            active.status, active.changed_tick = "fixed", self.t
            rec["effective"] = True
            rec["fixed"].append(f"{active.state}:{target}")
        self.log.append({"action_record": rec})
        return {"ok": True, "detail": f"{action}:{target} effective={rec['effective']}"}

    # ------------------------------------------------------------------ state for metrics
    def _snapshot(self) -> dict:
        harmful = [c for c in self.ep.comps.values()
                   if c.status == "active" and SEVERITY.get(c.state, 0) > 0 and c.state not in ("load", "stream_direct")]
        fail = 0.0
        for c in self.ep.comps.values():
            if c.status == "active" and self.topo.impacted_value_priority(c.svc) == "high":
                fail = max(fail, OUTAGE_FRAC.get(c.state, 0.0))
        for s in self.transient:
            if self.topo.priority(s) == "high" or self.topo.impacted_value_priority(s) == "high":
                fail = 1.0
        return {"tick": self.t, "harmful": len(harmful), "fail_frac": fail}
