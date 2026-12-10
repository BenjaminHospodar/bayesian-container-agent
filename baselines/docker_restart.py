"""Baseline 1: Docker's own restart policy (RESTART_POLICY=unless-stopped), no agent.

Live: set RESTART_POLICY=unless-stopped in /opt/selfheal/infra/.env, `cd infra && docker compose up -d`,
run the seeded faults, then restore RESTART_POLICY=no. There is no process to run.
Sim: Docker restarts a container the moment its process exits (it sees the exit, not metrics),
and does nothing for paused, misconfigured, partitioned or overloaded containers.
"""

from __future__ import annotations

from baselines.common import BasePolicy


class DockerRestartPolicy(BasePolicy):
    name = "docker_restart"

    def __init__(self, backend):
        super().__init__(backend, cooldown=0)

    def step(self) -> dict:
        crashed = [g.split(":")[1] for g in (self.backend.ground_truth() or [])
                   if g.startswith("crash:")]
        rec = self.do("restart_container", crashed[0], "container exited") if crashed else self.do("noop", None)
        self.tick += 1
        return rec
