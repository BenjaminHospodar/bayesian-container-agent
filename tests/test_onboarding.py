"""A brand-new labelled service (no training data) is watched before it is managed.

Reproduces the Dec 8 demo rehearsal: an idle Redis 'sessions' container appeared, its metrics were
missing on the first tick and below anything seen in training afterwards, so the agent restarted a
healthy container; that 'failed' restart then blocked the fix when it really crashed.
"""

import copy

import numpy as np

from agent.data import TRAIN_TOPOLOGY
from agent.discovery import from_labels
from agent.loop import Agent

SESSIONS = {"name": "sessions", "labels": {"selfheal.managed": "true", "selfheal.priority": "low"}}
IDLE = {"running": 1.0, "cpu_pct": 0.002, "mem_pct": 0.05, "mem_slope_pm": 0.01,
        "net_tx_bps": 4.0, "disk_read_bps": None}


class FakeBackend:
    def __init__(self, healthy_row: dict):
        self.row, self.t, self.actions = healthy_row, 0, []
        self.present, self.scraped, self.crashed = False, False, False

    def topology(self):
        return from_labels(TRAIN_TOPOLOGY + ([SESSIONS] if self.present else []))

    def observe(self):
        obs = dict(self.row)
        for ft, v in IDLE.items():
            idle = v if not self.crashed else None
            obs[f"sessions_{ft}"] = idle if self.scraped else None
        for k in [k for k in obs if k.startswith("sessions_log_")]:
            obs[k] = 0
        if self.present:
            for ft in ("log_timeout", "log_conn_refused", "log_error", "log_oom", "log_auth_failed",
                       "log_dns_fail", "log_transcode", "log_http_5xx"):
                obs[f"sessions_{ft}"] = 0
        return obs

    def act(self, action, target):
        self.actions.append((self.t, action, target))
        if target == "sessions" and action == "restart_container":
            self.crashed = False
        return {"ok": True, "detail": "fake"}

    def ground_truth(self):
        return ["none"]

    def now(self):
        return float(self.t)


def run(agent, backend, ticks):
    recs = []
    for _ in range(ticks):
        recs.append(agent.step())
        backend.t += 1
    return recs


def test_new_service_is_watched_then_managed(bn, df):
    healthy = df[df["phase"] == "pre"].iloc[0].to_dict()
    be = FakeBackend(healthy)
    ag = Agent(copy.deepcopy(bn), be)
    run(ag, be, 6)                                     # settle on the known services
    be.present = True                                  # sessions appears, not scraped yet
    recs = run(ag, be, 1)
    assert "sessions" in recs[-1]["settling"]
    be.scraped = True
    recs = run(ag, be, 14)                             # settling window passes
    assert not [a for a in be.actions if a[2] == "sessions"], be.actions
    assert any("sessions" in (r.get("baseline_learned") or []) for r in recs)
    recs = run(ag, be, 8)                              # healthy and idle once managed
    assert not [a for a in be.actions if a[2] == "sessions"], be.actions
    assert recs[-1]["posteriors"]["by_service"]["sessions"].get("healthy", 0) > 0.5
    be.crashed = True                                  # now it really crashes
    run(ag, be, 6)
    fixes = [a for a in be.actions if a[2] == "sessions"]
    assert fixes and fixes[0][1] == "restart_container", be.actions
