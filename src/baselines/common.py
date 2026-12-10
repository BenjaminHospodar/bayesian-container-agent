from __future__ import annotations


def down(obs: dict, svc: str) -> bool:
    v = obs.get(f"{svc}_running")
    return v is None or v < 0.5


def alerts(obs: dict, services: list[str]) -> dict[str, str]:
    """Static threshold alerts -> {service: reason}. The 'alerting service' is where the symptom is."""
    out = {}
    if "webapp" in services:
        if obs.get("webapp_reachable") == 0 or down(obs, "webapp"):
            out["webapp"] = "health check failing"
        elif (obs.get("webapp_err_ratio") or 0) > 0.05:
            out["webapp"] = "5xx > 5%"
    for s in services:
        if down(obs, s):
            out[s] = "container down"
        elif (obs.get(f"{s}_mem_pct") or 0) > 0.9:
            out[s] = "memory > 90%"
    return out


class BasePolicy:
    name = "base"

    def __init__(self, backend, cooldown: int = 6):
        self.backend, self.cooldown = backend, cooldown
        self.tick = 0
        self.last: dict[str, int] = {}
        self.history: list[dict] = []

    def ready(self, target: str) -> bool:
        return self.tick - self.last.get(target, -10**9) >= self.cooldown

    def do(self, action: str, target: str | None, reason: str = "") -> dict:
        res = self.backend.act(action, target) if action != "noop" else {"ok": True, "detail": "noop"}
        if action != "noop":
            self.last[target] = self.tick
        rec = {"tick": self.tick, "chosen_action": {"action": action, "target": target},
               "rationale": reason, "result": res.get("detail"),
               "ground_truth_fault": self.backend.ground_truth()}
        self.history.append(rec)
        return rec
