---
name: cascading-fault-simulator
description: >-
  Implements the fast Python cascading-fault simulator and CPT parameter
  learning for COMP 3106 bayesian-container-agent. Use when creating simulator/,
  fitting Conditional Probability Tables from synthetic episodes or
  faults/data/*.csv, aligning fault vocab with faults/inject.py, or enabling
  sim-to-real parity with the BN agent.
---

# Cascading-Fault Simulator + CPT Learning

Canonical spec: [`AGENTS.md`](../../../AGENTS.md). Live fault catalog: [`faults/inject.py`](../../../faults/inject.py). Training CSV schema: [`README.md`](../../../README.md) §5. Plan: [`docs/implementation-plan.md`](../../../docs/implementation-plan.md).

## Goals

1. Generate **thousands** of labelled episodes offline (seconds, not hours).
2. Fit smoothed CPTs the BN loads for live inference.
3. Share the same observation/action interface as the live Docker backend.

## Layout

```text
simulator/
  env.py            # CascadingFaultSim implementing EnvironmentBackend
  cascade.py        # Upstream → downstream symptom propagation + noise
  faults.py         # Fault types aligned with inject.py catalog
  cpt_learn.py      # Count → Dirichlet/Laplace smoothed CPTs → JSON
  generate.py       # CLI: --seed --episodes → episodes/steps artifacts
  __init__.py
```

## EnvironmentBackend (shared with live agent)

Minimal protocol both backends must satisfy:

```python
class EnvironmentBackend(Protocol):
    def topology(self) -> Topology: ...
    def observe(self) -> Evidence: ...
    def step(self, action: Action) -> None: ...
    def ground_truth(self) -> Cause | None: ...  # sim / eval only
```

Live adapter later wraps Prometheus + Docker; sim implements the same methods so `BNDiagnosis` / `MEUPlanner` stay backend-agnostic.

## Fault vocabulary (keep in sync with inject.py)

Map sim causes to injector names used in `causes` / CSV `fault_types`:

| Sim / BN cause | inject.py id | Notes |
|---|---|---|
| crash | `crash` | up=0 |
| hang | `hang` | pause |
| memory_leak | `memory_leak` | mem slope ↑ |
| cpu_starvation | `cpu_spike` / `jellyfin_stream` | contention on 2-core LXC |
| cache_pressure | `cache_full` | redis OOM / rejected |
| network_degradation | `net_delay`, `net_partition` | latency / partition |
| bad_config | `bad_config` | health green, 5xx |
| bad_deploy | `bad_deploy` | webapp:v2 |
| disk_full | `disk_full` | needs faultdisk on live |
| none / legit_load | null / `traffic_spike` | `legit_load=1` → punish disruptive acts |

Default managed topology: `postgres`, `redis` → `webapp`; `jellyfin` low priority independent (contention via host CPU).

## Cascade model (keep simple + seeded)

1. Sample root cause(s) with `np.random.default_rng(seed)` (combo rate ~0.2 to mirror `inject.py run`).
2. Each tick, emit evidence with delay/noise on dependents (e.g. postgres fault → webapp err_ratio/latency rise).
3. Actions change latent state with stochastic resolve probs (used later by MEU `P(resolve|c,a)` tables).
4. Write step rows compatible with `faults/data/steps.csv` column conventions where practical.

## CPT learning

```bash
.venv/bin/python -m simulator.generate --seed 0 --episodes 5000 --out artifacts/sim/
.venv/bin/python -m simulator.cpt_learn --steps artifacts/sim/steps.csv --out agent/artifacts/cpts.json --alpha 1.0
# When teammate CSVs land on LXC / are copied in:
.venv/bin/python -m simulator.cpt_learn --steps faults/data/steps.csv --out agent/artifacts/cpts_live.json --alpha 1.0
```

Rules:
- Always smooth (`alpha > 0`); never leave zero-probability cells (LOFO will hold out fault types).
- Persist both structure metadata (node names, parent order) and tables.
- Support filtering by `fault_types` for LOFO training folds (exclude held-out type before counting).

## Verify

```bash
.venv/bin/pytest -q tests/test_simulator.py tests/test_cpt_learn.py
```

- Known upstream postgres crash → higher posterior mass on postgres than webapp after burn-in ticks.
- CPT JSON loads in `bn_diagnosis` without NaNs.

## Coordination with training data push

Do **not** block on live CSVs: generate sim data first, wire BN, then refit/merge when `faults/data/` arrives. Never commit raw `faults/logs/` or `faults/data/` (gitignored); commit CPT JSON summaries and small fixtures under `tests/fixtures/` if needed.

## Out of scope
Live inject/reset hygiene → `live-docker-fault-hygiene`. LOFO harness → `lofo-baseline-experiments`. Full MEU/actuators → `bn-meu-agent`.
