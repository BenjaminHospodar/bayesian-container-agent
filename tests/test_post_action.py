"""After a fix, the 30 s trailing windows still show the old symptoms. The agent must not read
them as a new fault and act again once the cooldown lifts (seen live, Dec 8 and Dec 10)."""

import copy
import json
from pathlib import Path

import numpy as np

from agent.bn_diagnosis import BeliefFilter
from agent.loop import WINDOW_TICKS, evidence_weights
from agent.meu_planner import MEUPlanner


def test_windowed_evidence_is_held_back_until_the_window_turns_over(bn):
    instant = np.array([t in ("running", "mem_pct", "reachable", "connections", "used_vs_maxmemory")
                        for t in bn.ftypes])
    assert instant.any() and not instant.all()
    assert evidence_weights(bn, 0) is None                  # the action's own tick
    assert evidence_weights(bn, WINDOW_TICKS + 1) is None   # first fully post-action window
    assert evidence_weights(bn, 10**9) is None              # never acted
    for k in range(1, WINDOW_TICKS + 1):
        w = evidence_weights(bn, k)
        assert np.all(w[instant] == 1) and np.all(w[~instant] == 0)


def test_fixing_upstream_also_clears_its_cascade_component(bn):
    f = BeliefFilter(bn)
    f.b = np.zeros_like(f.b)
    f.b[bn.index[frozenset({("redis", "hang"), ("webapp", "cpu")})]] = 1.0
    f.apply_action("restart_container", "redis")
    m = bn.marginals(f.b)
    assert abs(m["webapp"]["healthy"] - 0.9) < 1e-9       # webapp:cpu went with the redis fix
    assert abs(m["redis"]["healthy"] - 0.9) < 1e-9
    # ...but fixing the downstream service leaves an upstream fault alone
    f.b = np.zeros_like(f.b)
    f.b[bn.index[frozenset({("redis", "hang"), ("webapp", "deploy")})]] = 1.0
    f.apply_action("redeploy_known_good", "webapp")
    assert bn.marginals(f.b)["redis"]["hang"] > 0.99


def test_live_post_fix_logs_no_longer_trigger_a_second_action(bn):
    """Replay recorded live evidence through the filter + planner, with the actions that really
    ran as history. The first fix must still be chosen; the needless follow-ups must not be."""
    from agent.discovery import Service, Topology
    from agent.discretize import BIN_NAMES, NORMAL
    bn = copy.deepcopy(bn)
    for seg in json.loads((Path(__file__).parent / "data" / "post_fix_live.json").read_text()):
        topo = Topology({s: Service(s, f"selfheal-{s}-1", v["priority"], v["depends_on"])
                         for s, v in seg["topology"].items()})
        bn.compile(topo)
        f, planner = BeliefFilter(bn), MEUPlanner()
        logged = {t: (a, tg) for t, a, tg in seg["logged_actions"]}
        last, acted_at = ("noop", None), -10**9
        for row in seg["ticks"]:
            t = row["tick"]
            bins = np.full(len(bn.features), NORMAL)
            for feat, name in row["evidence"].items():
                if feat in bn.features:
                    bins[bn.features.index(feat)] = BIN_NAMES.index(name)
            f.predict(*last)
            f.update(bins, evidence_weights(bn, t - acted_at))
            planner.observe_outcomes(bn, f.b, t)
            ch = planner.decide(bn, f.b, topo, t)
            want = ("noop", None) if t in seg["unnecessary_ticks"] else logged.get(t, ("noop", None))
            assert (ch.action, ch.target) == want, (seg["name"], t, ch.rationale)
            last = ("noop", None)
            if t in logged:                                  # history = what really ran
                planner.record(*logged[t], t)
                last, acted_at = logged[t], t
