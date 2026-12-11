"""Live backend: Docker labels + Prometheus + container logs -> the same features as steps.csv."""

from __future__ import annotations

import json
import shlex
import time

from agent import features as F
from agent.actuators.docker_actuator import DockerActuator
from agent.discovery import Topology, discover
from agent.dockercli import DockerCLI
from agent.paths import DEFAULT_STATE_FILE


class LiveBackend:
    def __init__(self, prom: str = "http://localhost:9090", remote: str | None = None,
                 state_file: str = str(DEFAULT_STATE_FILE),
                 window_s: int = F.WINDOW_S):
        self.prom, self.remote, self.state_file, self.window_s = prom, remote, state_file, window_s
        self.cli = DockerCLI(remote)
        self.actuator = DockerActuator(cli=self.cli)
        self._topo: Topology | None = None

    def topology(self) -> Topology:
        self._topo = discover(self.cli)
        self.actuator.remember_limits(self._topo)
        return self._topo

    def observe(self) -> dict[str, float | None]:
        topo = self._topo or self.topology()
        obs = F.prometheus_features(self.prom, self.window_s)
        obs.update(F.log_features({s: v.container for s, v in topo.services.items()},
                                  self.window_s, self.cli))
        return obs

    def act(self, action: str, target: str | None) -> dict:
        return self.actuator.act(action, target, self._topo or self.topology())

    def ground_truth(self) -> list[str] | None:
        try:
            r = self.cli.shell(f"cat {shlex.quote(self.state_file)} 2>/dev/null || echo []", timeout=10)
            items = json.loads(r.stdout or "[]")
        except Exception:
            return None
        return [f"{i.get('fault')}:{i.get('target')}" for i in items] or ["none"]

    def now(self) -> float:
        return time.time()
