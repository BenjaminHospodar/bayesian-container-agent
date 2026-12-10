"""Baseline 3: when an anomaly is detected, take a uniformly random valid action."""

from __future__ import annotations

import numpy as np

from baselines.common import BasePolicy, alerts


def anomalous(obs: dict, services: list[str]) -> bool:
    if alerts(obs, services):
        return True
    if (obs.get("webapp_p95_s") or 0) > 0.5:
        return True
    return any((obs.get(f"{s}_cpu_pct") or 0) > 0.8 for s in services)


class RandomPolicy(BasePolicy):
    name = "random_policy"

    def __init__(self, backend, seed: int = 0, cooldown: int = 2):
        super().__init__(backend, cooldown=cooldown)
        self.rng = np.random.default_rng(seed)
        self.last_any = -10**9

    def valid_actions(self) -> list[tuple[str, str]]:
        topo = self.backend.topology()
        out = []
        for s in topo.names:
            out += [("restart_container", s), ("redeploy_known_good", s), ("reconnect_network", s)]
            if "redis" in s or "redis" in topo.services[s].image:
                out.append(("flush_cache", s))
            if topo.priority(s) == "low":
                out.append(("throttle_low_priority", s))
        return out

    def step(self) -> dict:
        obs = self.backend.observe()
        services = self.backend.topology().names
        if anomalous(obs, services) and self.tick - self.last_any >= self.cooldown:
            acts = self.valid_actions()
            a, s = acts[self.rng.integers(len(acts))]
            self.last_any = self.tick
            rec = self.do(a, s, "anomaly detected; random action")
        else:
            rec = self.do("noop", None)
        self.tick += 1
        return rec
