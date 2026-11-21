"""Cause vocabulary, action set, and the cause x action tables (docs/agent-build-plan.md §A, §E).

Fault labels come from faults/inject.py (CATALOG) as written into faults/data/steps.csv:
`label` = "+".join(sorted("<fault>:<service>")) or "none".
"""

from __future__ import annotations

HEALTHY = "healthy"
UNKNOWN = "unknown"

# inject.py fault name -> BN cause state
FAULT_TO_STATE = {
    "crash": "crash",
    "hang": "hang",
    "cpu_spike": "cpu",
    "memory_leak": "mem",
    "cache_full": "cache",
    "net_delay": "net_delay",
    "net_partition": "net_partition",
    "bad_config": "config",
    "bad_deploy": "deploy",
    "disk_full": "disk",
    "traffic_spike": "load",
    # jellyfin_stream is split by mode when labelling (see agent.data): transcode | stream_direct
    "jellyfin_stream": "transcode",
}
STATE_TO_FAULT = {
    "crash": "crash", "hang": "hang", "cpu": "cpu_spike", "mem": "memory_leak",
    "cache": "cache_full", "net_delay": "net_delay", "net_partition": "net_partition",
    "config": "bad_config", "deploy": "bad_deploy", "disk": "disk_full",
    "load": "traffic_spike", "transcode": "jellyfin_stream", "stream_direct": "jellyfin_stream",
}

# States any container can be in, whatever it runs (used for newly onboarded services).
GENERIC_STATES = ["crash", "hang", "cpu", "mem", "net_delay"]
# Legitimate load: not a fault. Must not be "fixed" destructively.
LEGIT_STATES = {"load", "transcode", "stream_direct"}

# How bad each state is for the service it affects (0..1), times the impacted value V.
SEVERITY = {
    "crash": 1.0, "hang": 1.0, "net_partition": 1.0, "cache": 1.0, "config": 1.0,
    "deploy": 0.8, "net_delay": 0.8, "mem": 0.6, "cpu": 0.5, "disk": 1.0,
    "transcode": 0.5, "load": 0.0, "stream_direct": 0.0, UNKNOWN: 0.7,
}
# States whose harm lands on the high-priority services through host contention,
# whatever the priority of the service they live on.
CONTENTION_STATES = {"cpu", "transcode"}

ACTIONS = ["noop", "restart_container", "redeploy_known_good", "reconnect_network",
           "flush_cache", "throttle_low_priority", "unthrottle"]

# P(resolve | state of the target service, action on that service). Anything not listed = 0.
# Derived from how each fault is injected/reverted in faults/inject.py.
RESOLVE = {
    "restart_container": {
        "crash": 0.95, "hang": 0.9, "cpu": 0.9, "mem": 0.95, "net_delay": 0.9,
        # redis restarts with --maxmemory-policy allkeys-lru from its command line, so writes
        # succeed again even though AOF keeps the junk keys.
        "cache": 0.85, "transcode": 0.9, UNKNOWN: 0.5,
    },
    "redeploy_known_good": {   # compose up --no-deps from the base file: recreates only if spec differs
        "config": 0.95, "deploy": 0.95, "crash": 0.9, UNKNOWN: 0.2,
    },
    "reconnect_network": {"net_partition": 0.95, UNKNOWN: 0.1},
    "flush_cache": {"cache": 0.95, UNKNOWN: 0.1},
    "throttle_low_priority": {"transcode": 0.85, "cpu": 0.5},
    "unthrottle": {},
    "noop": {},
}

# Which actions make sense on which state family (also gates flush_cache to cache-like services).
STATE_ACTIONS = {
    "cache": {"flush_cache"},
}

# Direct cost of an action, by priority of the target (downtime, cache misses, ...).
COST = {
    "noop": {"high": 0.0, "low": 0.0},
    "flush_cache": {"high": 0.5, "low": 0.3},
    "throttle_low_priority": {"high": 6.0, "low": 0.5},   # never throttle high-priority services
    "unthrottle": {"high": 0.0, "low": 0.1},
    "reconnect_network": {"high": 0.5, "low": 0.3},
    "restart_container": {"high": 3.0, "low": 1.0},
    "redeploy_known_good": {"high": 4.0, "low": 1.5},
}
# Extra cost when the action interrupts legitimate users of the target (expected under belief).
DISRUPT_LEGIT = {"restart_container": 4.0, "redeploy_known_good": 4.0}

VALUE = {"high": 10.0, "low": 3.0}


def parse_label(label: str, jellyfin_mode: str | None = None) -> frozenset[tuple[str, str]]:
    """'crash:postgres+traffic_spike:webapp' -> {('postgres','crash'), ('webapp','load')}."""
    if not label or label == "none":
        return frozenset()
    out = set()
    for part in label.split("+"):
        fault, _, svc = part.partition(":")
        state = FAULT_TO_STATE.get(fault, UNKNOWN)
        if fault == "jellyfin_stream" and jellyfin_mode == "direct":
            state = "stream_direct"
        out.add((svc, state))
    return frozenset(out)


def hyp_str(h) -> str:
    return "healthy" if not h else "+".join(f"{s}:{c}" for s, c in sorted(h))
