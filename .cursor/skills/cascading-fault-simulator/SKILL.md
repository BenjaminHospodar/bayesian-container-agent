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

Canonical spec: [`AGENTS.md`](../../../AGENTS.md). Live fault catalog: [`faults/inject.py`](../../../faults/inject.py). Training CSV schema: [`README.md`](../../../README.md) §5. Plan: [`docs/archive/implementation-plan.md`](../../../docs/archive/implementation-plan.md).

## Goals

1. Generate **thousands** of labelled episodes offline (seconds, not hours).
2. Evaluate policies (BN+MEU vs baselines) at scale on seeded scenarios; CPTs come from real data.
3. Share the same observation/action interface as the live Docker backend (`agent/backend.py`).

## Layout (as built)

```text
simulator/
  sim.py            # SimBackend: replays real steps.csv rows per hidden state; SIM_EFFECT action mechanics
  runner.py         # run_episode + scoring (MTTR, downtime, unnecessary actions, RCA)
  run.py            # CLI: replay one scenario with any policy, JSONL audit
experiments/fit_cpts.py   # steps.csv -> agent/artifacts/model.json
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
| mem | `memory_leak` | mem slope ↑ |
| cpu | `cpu_spike` | contention on 2-core LXC |
| cache | `cache_full` | redis OOM / rejected |
| net_delay | `net_delay` | latency / loss |
| net_partition | `net_partition` | exporter gone, conn refused |
| config | `bad_config` | health green, 5xx |
| deploy | `bad_deploy` | webapp:v2 |
| load (legit) | `traffic_spike` | don't fix destructively |
| transcode / stream_direct (legit) | `jellyfin_stream` | split by jellyfin CPU; throttle vs noop |
| (no data) | `disk_full` | needs faultdisk on live |

Default managed topology: `postgres`, `redis` → `webapp`; `jellyfin` low priority independent (contention via host CPU).

## Cascade model (keep simple + seeded)

1. Sample root cause(s) with `np.random.default_rng(seed)` (combo rate ~0.2 to mirror `inject.py run`).
2. Each tick, emit evidence with delay/noise on dependents (e.g. postgres fault → webapp err_ratio/latency rise).
3. Actions change latent state with stochastic resolve probs (used later by MEU `P(resolve|c,a)` tables).
4. Write step rows compatible with `faults/data/steps.csv` column conventions where practical.

## CPT learning

CPTs are fit from the **real** labelled data (`faults/data/steps.csv`), not from the simulator
(that would be circular). The simulator (`simulator/sim.py`) replays real rows per hidden state
and applies action effects (`SIM_EFFECT`) for policy evaluation.

```bash
.venv/bin/python -m experiments.fit_cpts          # -> agent/artifacts/model.json (alpha, temper in experiments/common.py)
.venv/bin/python -m experiments.lofo              # LOFO folds drop every episode containing the held-out type
.venv/bin/python -m experiments.run_policies --seeds 0 1 2 3 4
```

Rules:
- Always smooth: Dirichlet prior = pooled (feature type, relation, state) template, itself Laplace-smoothed; never zero cells.
- `model.json` stores counts + pooled templates + discretizer thresholds; `BNDiagnosis.compile(topology)` rebuilds the network for whatever services discovery finds.

## Verify

```bash
.venv/bin/pytest -q
```

- Known upstream postgres crash → higher posterior mass on postgres than webapp after burn-in ticks.
- CPT JSON loads in `bn_diagnosis` without NaNs.

## Coordination with training data push

Do **not** block on live CSVs: generate sim data first, wire BN, then refit/merge when `faults/data/` arrives. Never commit raw `faults/logs/` or `faults/data/` (gitignored); commit CPT JSON summaries and small fixtures under `tests/fixtures/` if needed.

## Out of scope
Live inject/reset hygiene → `live-docker-fault-hygiene`. LOFO harness → `lofo-baseline-experiments`. Full MEU/actuators → `bn-meu-agent`.
