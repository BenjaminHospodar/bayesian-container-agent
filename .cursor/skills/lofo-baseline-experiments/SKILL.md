---
name: lofo-baseline-experiments
description: >-
  Implements Leave-One-Fault-Type-Out (LOFO) evaluation, three required
  baselines, and seeded metric aggregation for COMP 3106 bayesian-container-agent.
  Use when creating baselines/, experiments/, confusion matrices, MTTR tables,
  sim-to-real comparisons, or report/demo quantitative figures.
---

# LOFO + Baseline Experiments

Canonical validation: [`AGENTS.md`](../../../AGENTS.md) §5. Plan: [`docs/archive/implementation-plan.md`](../../../docs/archive/implementation-plan.md). Fault runner: [`faults/inject.py`](../../../faults/inject.py) `run`.

## Layout

```text
baselines/
  docker_restart.py     # Baseline 1 — native restart policy, no agent
  threshold_rules.py    # Baseline 2 — static thresholds → restart
  random_policy.py      # Baseline 3 — uniform random valid action
  common.py             # shared anomaly detect + action types
experiments/
  lofo.py               # leave-one-fault-type-out
  run_benchmarks.py     # seeded BN+MEU vs 3 baselines
  metrics.py            # MTTR, accuracy, unnecessary actions, downtime
  plots.py              # confusion matrices, timelines, sim-vs-real
  __init__.py
```

## Seeds & fairness

- Every script takes `--seed` (and preferably a seed list). Use `random.Random(seed)` / `np.random.default_rng(seed)`.
- Live scenarios: same `faults/inject.py run --seed N --episodes K …` for every agent.
- Report **mean ± std** across seeds. Write JSON/CSV under `artifacts/` (raw gitignored) and commit summary tables/figures under `experiments/results/` if small.

## Baseline 1 — `docker_restart`

```bash
cd /opt/selfheal   # or repo root on LXC
RESTART_POLICY=unless-stopped docker compose up -d
./faults/inject.py run --seed 42 --episodes 30 --duration 120
# ALWAYS restore:
RESTART_POLICY=no docker compose up -d
./faults/inject.py reset
```

No external agent. Parse `faults/logs/episodes.jsonl` for MTTR/downtime.

## Baseline 2 — `threshold_rules`

Deterministic policy examples (tune but keep fixed across seeds once locked):
- `/health` fail **or** 5xx ratio > 5% **or** mem % > 90% → `docker restart` the **alerting** service (not upstream inference).
- This baseline is intentionally myopic (restarts symptoms) — that contrast is the point.

## Baseline 3 — `random_policy`

When anomaly detected, sample uniformly from valid actions for managed targets (include `noop`). Seeded RNG only.

## LOFO protocol

1. Collect labelled steps (sim and/or `faults/data/steps.csv`).
2. For each fault type \(f\) in catalog:
   - Train CPTs on all rows where held-out type ≠ \(f\) (still smooth).
   - Evaluate argmax posterior / diagnosis accuracy on rows with type \(f\).
3. Emit per-fault accuracy + confusion matrix (`experiments/plots.py`).
4. First validate on simulator ground truth; then live traces.

```bash
.venv/bin/python -m experiments.lofo --steps artifacts/sim/steps.csv --alpha 1.0 --out experiments/results/lofo/
```

## Required metrics (`experiments/metrics.py`)

| Metric | Definition |
|---|---|
| MTTR | Seconds from inject → health + latency/error SLO stable |
| Root-cause accuracy | Predicted cause vs `causes` / `label` |
| Unnecessary actions / incident | Acts on healthy or pure-downstream symptom containers; redundant restarts; disruptive acts when `legit_load=1` |
| Total downtime | Plus p95/p99 latency & 5xx over window |

Also produce qualitative timelines: metrics + posterior mass + action markers from agent JSONL.

## Sim-to-real

Same BN+MEU checkpoint:
1. Evaluate in `simulator/` (in-distribution).
2. Evaluate on live LXC via `inject.py run` + agent loop.
3. Table: scenario family (single-fault, contention, bad_deploy, onboard, compound) × environment.

## Verify checklist

- [ ] All three baselines runnable with identical seeds
- [ ] LOFO matrices committed/summarized
- [ ] Mean±std tables for report
- [ ] `RESTART_POLICY` restored to `no`; `inject.py reset` after live runs
- [ ] No `.env` / `media/` / raw `faults/data` committed

## Out of scope
Implementing BN/MEU core → `bn-meu-agent`. Simulator generation → `cascading-fault-simulator`. Stack cleanup details → `live-docker-fault-hygiene`.
