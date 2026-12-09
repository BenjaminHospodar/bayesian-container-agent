"""Run one policy through one simulated episode and score it."""

from __future__ import annotations

from agent.causes import LEGIT_STATES, SEVERITY, hyp_str
from agent.loop import Agent
from agent.meu_planner import MEUPlanner
from baselines import DockerRestartPolicy, RandomPolicy, ThresholdPolicy
from simulator.sim import SimBackend

POLICIES = ["bn_meu", "docker_restart", "threshold_rules", "random_policy"]


def make_policy(name: str, backend: SimBackend, bn=None, seed: int = 0, p_stay: float = 0.9,
                planner_kw: dict | None = None):
    if name == "bn_meu":
        return Agent(bn, backend, planner=MEUPlanner(**(planner_kw or {})), p_stay=p_stay)
    if name == "docker_restart":
        return DockerRestartPolicy(backend)
    if name == "threshold_rules":
        return ThresholdPolicy(backend)
    if name == "random_policy":
        return RandomPolicy(backend, seed=seed)
    raise ValueError(name)


def run_episode(policy_name: str, backend: SimBackend, episode: str, hyp: frozenset,
                bn=None, seed: int = 0, warmup: int = 6, max_ticks: int = 36,
                planner_kw: dict | None = None) -> dict:
    backend.start(episode, hyp, warmup=warmup, max_ticks=max_ticks)
    pol = make_policy(policy_name, backend, bn, seed, planner_kw=planner_kw)
    while not backend.done:
        pol.step()
        backend.advance()
    return score(policy_name, backend, pol, hyp, warmup)


def score(policy_name, backend: SimBackend, pol, hyp: frozenset, warmup: int) -> dict:
    snaps = [x for x in backend.log if "harmful" in x]
    acts = [x["action_record"] for x in backend.log if "action_record" in x
            and x["action_record"]["action"] not in ("noop", "unthrottle")]
    post = [s for s in snaps if s["tick"] >= 0]
    step = backend.STEP_S
    had_fault = any(SEVERITY.get(c, 0) > 0 and c not in ("load", "stream_direct") for _, c in hyp)
    mttr, recovered = None, True
    if had_fault:
        recovered = bool(post) and post[-1]["harmful"] == 0
        if recovered:
            # snapshots are taken after the tick's action: recovered at the end of tick k
            still = [i for i, s in enumerate(post) if s["harmful"] > 0]
            k = (max(still) + 1) if still else 0
            mttr = (post[k]["tick"] + 1) * step
    true_svcs = {s for s, _ in hyp}
    first = next((a for a in acts if a["tick"] >= 0), None)
    unnecessary = sum(1 for a in acts if not a["effective"] or a["disrupted_legit"])
    out = {
        "policy": policy_name, "episode": backend.ep.episode, "label": hyp_str(hyp),
        "fault_types": "+".join(sorted(c for _, c in hyp)) or "none",
        "legit_only": bool(hyp) and all(c in LEGIT_STATES for _, c in hyp),
        "had_fault": had_fault, "recovered": recovered,
        "mttr_s": mttr, "mttr_capped_s": mttr if mttr is not None else (len(post) * step if had_fault else 0.0),
        "downtime_s": round(sum(s["fail_frac"] for s in snaps) * step, 1),
        "actions": len(acts), "unnecessary_actions": unnecessary,
        "false_alarm_actions": sum(1 for a in acts if a["tick"] < 0),
        "disrupted_legit": sum(1 for a in acts if a["disrupted_legit"]),
        "first_action_target_correct": (first["target"] in true_svcs) if first else None,
    }
    if policy_name == "bn_meu":
        hist = pol.history
        decide = next((r["tick"] for r in hist if r["tick"] >= warmup and r["chosen_action"]["action"] != "noop"),
                      min(warmup + 6, len(hist) - 1))
        top = hist[decide]["posteriors"]["top"][0][0]
        out["rca_exact"] = top == hyp_str(hyp)
        out["rca_service"] = {p.split(":")[0] for p in top.split("+")} == (true_svcs or {"healthy"}) \
            if top != "healthy" else not true_svcs
    return out
