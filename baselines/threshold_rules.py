"""Baseline 2: static thresholds -> restart the alerting service.

if /health fails or 5xx > 5%  -> restart webapp
if a container is down        -> restart it
if memory > 90% of its limit  -> restart it
(one action per tick, 30 s cooldown per service, like a typical cron/alertmanager script)
"""

from __future__ import annotations

from baselines.common import BasePolicy, alerts


class ThresholdPolicy(BasePolicy):
    name = "threshold_rules"

    def step(self) -> dict:
        obs = self.backend.observe()
        services = self.backend.topology().names
        fired = alerts(obs, services)
        for svc, why in sorted(fired.items()):
            if self.ready(svc):
                rec = self.do("restart_container", svc, why)
                break
        else:
            rec = self.do("noop", None, "no threshold crossed" if not fired else "cooldown")
        self.tick += 1
        return rec
