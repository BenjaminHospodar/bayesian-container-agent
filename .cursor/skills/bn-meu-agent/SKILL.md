---
name: bn-meu-agent
description: >-
  Builds the host-side Bayesian Network diagnosis and Maximum Expected Utility
  remediation agent for bayesian-container-agent (COMP 3106 selfheal). Use when
  implementing or debugging agent/discovery.py, bn_diagnosis.py, meu_planner.py,
  observers, actuators, the live control loop, or sequential posteriors / MEU
  action selection against Docker selfheal.* labels.
---

# BN + MEU Agent Build

Canonical spec: repo-root [`AGENTS.md`](../../../AGENTS.md). Plan: [`docs/archive/implementation-plan.md`](../../../docs/archive/implementation-plan.md). Do **not** put the agent inside `docker-compose.yml`.

## Layout (create if missing)

```text
agent/
  discovery.py       # Docker labels → topology DAG
  bn_diagnosis.py    # BN structure, CPT load, sequential P(C|E_1:t)
  meu_planner.py     # Cost/utility + argmax E[U(a)]
  observers/         # Prometheus PromQL + docker stats/logs → evidence
  actuators/         # Safe Docker/Compose remediation
  loop.py            # tick: observe → update → select → act → JSONL audit
  __init__.py
```

## Non-negotiables

1. Discover only containers with `selfheal.managed=true`. Read `selfheal.priority` and `selfheal.depends_on`.
2. Never restart/throttle/kill: `prometheus`, `grafana`, `cadvisor`, `*-exporter`, `loadgen`.
3. Keep `RESTART_POLICY=no` during agent runs.
4. Same `BNDiagnosis` + `MEUPlanner` must run against sim and live via a shared backend protocol (see `cascading-fault-simulator` skill).
5. CPT inference always uses Laplace/Dirichlet smoothing (`alpha > 0`); normalize in log-space.

## Build steps

### 1. Discovery
- Use Docker SDK / API; filter `selfheal.managed=true`.
- Build DAG edges from `selfheal.depends_on` (comma-separated service names).
- Map compose service → container name `selfheal-<svc>-1`.
- Unit test: adding a new labelled container appears without code edits.

### 2. Evidence nodes
Discretize (include explicit `missing` bin — empty Prom cells are informative):
- CPU/mem % of limit, mem slope (leak), up/health
- HTTP p50/p95, 5xx ratio (webapp)
- Postgres connections/rollbacks; Redis mem/hit/rejected
- Log burst rates: `conn_refused`, `timeout`, `oom`, `disk_full`, `http_5xx`, …
Align column names with `faults/collect.py` / `faults/data/steps.csv` when present.

### 3. BN diagnosis
- Hidden cause per managed service: `healthy`, `crash`, `hang`, `cpu`, `mem`, `cache`, `net_delay`, `net_partition`, `config`, `deploy`, legit `load` / `transcode` / `stream_direct`, plus `unknown` (see `agent/causes.py`)
- Structure mirrors dependency DAG: upstream cause → downstream symptoms.
- Maintain belief state across ticks (no single-spike knee-jerk).
- Load CPTs from artifact produced by simulator/CPT learner.

### 4. MEU planner
For each tick evaluate \(a \in \mathcal{A}\):

\[
a^* = \arg\max_a \sum_c P(c \mid E_{1:t})\, P(\mathrm{resolve}\mid c,a)\, V(\mathrm{priority}) - \mathrm{Cost}(a)
\]

Action set (names stable for experiments/logs):
| Action | Typical use | Cost hint |
|---|---|---|
| `noop` | High entropy / transient | 0 |
| `flush_cache` | Redis `cache_full` | low |
| `throttle_low_priority` | jellyfin CPU starvation | low to high-pri |
| `restart_container` | crash/hang/leak | med–high by priority |
| `redeploy_known_good` | `bad_deploy`, `bad_config` (base compose + .env) | targeted |
| `reconnect_network` | `net_partition` | low |
| `cleanup_disk` / remount | `disk_full` | admin |

Prefer soft fixes when EU is close.

### 5. Actuators
- `docker restart selfheal-<svc>-1`
- `docker update --cpus 0.5 selfheal-jellyfin-1` (+ unthrottle later)
- `docker exec … redis-cli FLUSHALL`
- `WEBAPP_TAG=v1 docker compose up -d --no-deps webapp`
- Always resolve target via discovery, never hardcode except as test fixtures.

### 6. Audit log (required for demo/report)
Every tick append JSONL: `timestamp`, `evidence`, `posteriors`, `expected_utilities`, `chosen_action`, optional `ground_truth_fault`.

## Verify

```bash
.venv/bin/pytest -q tests/
# on LXC after live smoke:
cd /opt/selfheal && ./faults/inject.py reset && ./faults/inject.py status
```

## Out of scope for this skill
Simulator CPT generation → `cascading-fault-simulator`. LOFO/baselines → `lofo-baseline-experiments`. Stack cleanup → `live-docker-fault-hygiene`.
