import numpy as np
import pytest

from agent.causes import parse_label
from agent.meu_planner import MEUPlanner


def belief_on(bn, mass: dict[str, float]):
    b = np.full(len(bn.hyps), 1e-9)
    rest = 1 - sum(mass.values())
    b[0] += rest
    for label, p in mass.items():
        b[bn.index[parse_label(label)]] += p
    return b / b.sum()


@pytest.mark.parametrize("label,expected", [
    ("cache_full:redis", ("flush_cache", "redis")),
    ("bad_deploy:webapp", ("redeploy_known_good", "webapp")),
    ("bad_config:webapp", ("redeploy_known_good", "webapp")),
    ("net_partition:postgres", ("reconnect_network", "postgres")),
    ("hang:postgres", ("restart_container", "postgres")),
    ("crash:redis", ("restart_container", "redis")),
    ("jellyfin_stream:jellyfin", ("throttle_low_priority", "jellyfin")),   # legit transcode: throttle, never restart
    ("traffic_spike:webapp", ("noop", None)),                              # legit load: leave it alone
])
def test_confident_belief_picks_the_targeted_fix(bn, label, expected):
    ch = MEUPlanner().decide(bn, belief_on(bn, {label: 0.97}), bn.topology, tick=100)
    assert (ch.action, ch.target) == expected, ch.rationale


def test_healthy_or_uncertain_belief_waits(bn):
    assert MEUPlanner().decide(bn, belief_on(bn, {}), bn.topology, 100).action == "noop"
    # 20% on a postgres hang is not worth a high-priority restart yet
    assert MEUPlanner().decide(bn, belief_on(bn, {"hang:postgres": 0.2}), bn.topology, 100).action == "noop"


def test_cooldown_blocks_repeating_an_action_on_the_same_target(bn):
    pl = MEUPlanner()
    b = belief_on(bn, {"crash:redis": 0.97})
    ch = pl.decide(bn, b, bn.topology, 10)
    pl.record(ch.action, ch.target, 10)
    assert pl.decide(bn, b, bn.topology, 11).action == "noop"
    assert pl.decide(bn, b, bn.topology, 10 + pl.target_cooldown).action == "noop"
    assert pl.decide(bn, b, bn.topology, 11 + pl.target_cooldown).action == "restart_container"


def test_never_throttles_or_restarts_observability(bn):
    targets = {t for _, t in MEUPlanner().candidates(bn.topology, bn.svc_states) if t}
    assert targets == {"webapp", "postgres", "redis", "jellyfin"}


def test_failed_action_is_discounted_so_the_next_best_fix_gets_tried(bn):
    """An unseen fault looks like `unknown` on redis: restart first; if redis is still faulty
    after the evidence window, the planner stops repeating the restart and tries something else."""
    pl = MEUPlanner()
    b = np.full(len(bn.hyps), 1e-9)
    b[bn.index[frozenset({("redis", "unknown")})]] = 1.0
    b /= b.sum()
    first = pl.decide(bn, b, bn.topology, 0)
    assert (first.action, first.target) == ("restart_container", "redis")
    pl.record(first.action, first.target, 0)
    t = pl.target_cooldown + 1
    assert pl.observe_outcomes(bn, b, t)            # still faulty -> logged as a failure
    second = pl.decide(bn, b, bn.topology, t)
    assert second.action not in ("noop", "restart_container"), second.rationale
