# Agent Build Plan: BN diagnosis + MEU remediation

**As of:** Mon Dec 7, 2026. **Tracker (owners, dates):** [`archive/implementation-plan.md`](archive/implementation-plan.md). **Spec:** repo-root `AGENTS.md`.
**Beginner explainer:** [How the Self-Healing Agent Works (Beginner's Guide)](https://claude.ai/artifact/3hJG9XCP3Wr1vnT1VvTLYK).

This is the technical design: what to build, the decisions already made, and how it is evaluated. The tracker says who does what and when.

**Starting point:** `faults/data/steps.csv` has 4,787 rows × 94 features from 340 labelled episodes (seeds 200 and 201). `faults/data/episodes.csv` has one row per episode. CPTs are fit from this real data. The simulator does not produce training data.

## Status (Dec 7): built and tested in the simulator; live dry-run done

Everything in §A–K is implemented (`agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/`, 25 tests passing). Three additions came out of testing:

- **`downstream` relation.** A service's evidence is also a child of its *dependents'* causes, because demand flows upstream: a traffic spike on webapp busies Postgres. Traffic-spike diagnosis went from 18.5% to 96.8%.
- **Failed fixes are evidence.** If the target still looks faulty after the 30 s evidence window, two things happen. That (action, target) is discounted for the rest of the incident. And P(action failed | state) moves belief from the refuted state to that service's `unknown` state, an open-world fallback. This took LOFO `net_partition` remediation from 0% to 100%.
- **Training includes the `onset` rows.** Without them, the first half-faulty window produced confident wrong diagnoses and knee-jerk actions. Settings: temper = 3, p_stay = 0.9 (chosen by sweep).

Results (`experiments/results/`, regenerate with the commands in README §6):

| | value |
|---|---|
| Diagnosis, 5-fold by episode, filtered, fault rows | **90.6 ± 2.8%** exact, **92.6 ± 2.1%** right service; healthy rows called healthy 99.6% |
| Weakest class | `net_delay` 53% (confused with hang and cpu) |
| Sim, held-out episodes, 5 seeds: MTTR | BN+MEU **13.4 ± 1.5 s** · threshold 149.5 · Docker restart 166.6 · random 108.3 |
| Recovered within 3 min | BN+MEU **99.5%** · threshold 18.8% · Docker restart 7.7% · random 67.4% |
| Unnecessary actions / incident | BN+MEU **0.2** · threshold 3.5 · random 10.0 |
| LOFO remediation (never-seen type fixed in sim) | 100% for hang, cpu_spike, cache_full, net_delay, net_partition, bad_config, bad_deploy; memory_leak 95%; crash 82% |
| LOFO legit load (traffic_spike, jellyfin_stream) | 0% "no disruption": without having seen legit load, the agent treats it as a fault. This is why legit-load training data matters. |

**Live dry-run findings (sim-to-real):**
- `docker logs --since` scanned the whole 381 MB webapp log on every tick: 5.9 s per call and +0.9 cores of host CPU. That alone looked like CPU contention. Fixed with `--tail` (43 ms).
- The live healthy baseline has drifted. The webapp runs `SELECT count(*) FROM visits` on every request, and the table now holds 4.7 M rows. Postgres sits at about 47% CPU and webapp p95 at about 0.24 s, against 0.06 s in training. The agent reads this, correctly, as Postgres CPU trouble. **Resolved Dec 7:** the table was emptied (4.73 M rows → 0; p95 back to 0.048 s, Postgres 2.5% CPU, the dry-run reads healthy with p > 0.99), and `inject.py reset` now runs `TRUNCATE visits` so the baseline can't drift again.

**First live test, agent acting (Dec 7, `experiments/results/live_first/`):** 11 episodes, one per fault type.
- Recovered 6 of 9 real faults, mean MTTR 10 s: crash 8.3 s, hang 16.9 s, cpu 9.6 s, mem 16.7 s, cache 4.5 s, partition 4.1 s. Legit load was left alone.
- Not recovered: net_delay, bad_config, bad_deploy, with 9 unnecessary actions in total.

Root causes and fixes, made after the run and not yet tested live:
- **Stale evidence.** The agent acted on another service 2 ticks after a fix, while the 30 s window still showed the old symptoms. Now it waits 6 ticks after any action, judges outcomes at 7, and the simulator models 6 lag ticks, not 2.
- **Emptied `visits` table.** It made the healthy stack faster than anything in training (p95 0.015 s). That read as `webapp:config`, causing spurious redeploys, and those "failures" then discounted the real fix for later episodes. `reset` now rebuilds the table at the training-time size (1.8 M rows, which gives p95 0.067 s and zero abnormal features), and failure memory expires after 5 min.

With the fixes, simulator MTTR is 18.7 s (realistic lag). LOFO is measured over 5-min episodes.

**Second live pass, same seeds 501–511, after the fixes (`experiments/results/live_second/`):**

| | Pass 1 | Pass 2 |
|---|---|---|
| Real faults recovered | 6 / 9 | **9 / 9** |
| Mean MTTR (recovered) | 10.0 s | 12.8 s |
| Total downtime | 331 s | **124 s** |
| Unnecessary actions | 9 | **1** |
| Actions during healthy warm-up | 4 | 1 |

Notes on pass 2:
- bad_config and bad_deploy were fixed by `redeploy_known_good` in 7.2 s and 10.4 s.
- net_delay took 47.4 s: a redeploy first, judged failed, then a restart.
- The traffic spike was correctly diagnosed as `webapp:load` and left alone. It counts as not recovered only because the load itself breaks the 0.5 s latency SLO.

---

## A. Cause vocabulary and correct actions

These labels come from `CATALOG` in `faults/inject.py:516`. The correct actions follow from how each fault is injected and reverted.

| Cause (data label) | Targets | Correct action | Why |
|---|---|---|---|
| `none` | — | `noop` | — |
| `crash` | all managed | `restart_container` (start) | `Crash` kills the PID; the container just needs starting |
| `hang` | postgres, redis, webapp | `restart_container`, **unpause first** | `Hang` = `docker pause` |
| `cpu_spike` | all managed | `restart_container`; `throttle_low_priority` is a partial fix on jellyfin | hog processes live in the container and die on restart |
| `memory_leak` | all managed | `restart_container` | holder processes die on restart |
| `cache_full` | redis | `flush_cache` | `CacheFull` docstring: FLUSHALL fixes it |
| `net_delay` | postgres, redis, webapp | `restart_container` | the qdisc lives in the target's netns (`NetDelay.active`) |
| `net_partition` | postgres, redis | **`reconnect_network`** (new) | restart does not reattach networks |
| `bad_config` | webapp | **`redeploy_known_good`** | compose up without the override; restart keeps the bad env |
| `bad_deploy` | webapp | **`redeploy_known_good`** (`WEBAPP_TAG=v1`) | same actuator as `bad_config` |
| `traffic_spike` (legit) | webapp | `noop` / throttle jellyfin | legit load |
| `jellyfin_stream` transcode (legit) | jellyfin | `throttle_low_priority` | restarting cuts viewers off |
| `jellyfin_stream` direct (legit) | jellyfin | `noop` | harmless |
| `disk_full` | postgres | `cleanup_disk` | **no data collected**: keep the action, mark it untested |

Decisions:
- `rollback_deploy` becomes **`redeploy_known_good`**, because one actuator fixes both bad_config and bad_deploy.
- Add a **`reconnect_network`** action.

## B. BN structure (generic over discovered topology)

- **One latent cause node per managed service**, `C_s` ∈ {healthy, crash, hang, cpu, mem, cache, net_delay, net_partition, config, deploy, legit_load}. Which states a service allows comes from the catalog's targets.
- **Evidence nodes are grouped per service.** Each is a child of `C_s` and of `C_u` for every upstream `u` in `selfheal.depends_on`. That models the cascade.
- **Multi-parent CPTs use a noisy-max / dominant-cause factorization.** P(e | parents) is built from per-parent *effect templates* keyed by `(cause_type, relation ∈ {self, upstream})`, not by service name. A newly labelled container then reuses those templates with no retraining, which gives the onboarding demo.
- **Inference:** exact enumeration over joint hypotheses with ≤2 non-healthy services. That's a few hundred hypotheses, which is cheap.
- **Implementation:** hand-rolled numpy/pandas, no pgmpy, so it's inspectable and has few dependencies.

## C. Evidence features and discretization

- About 20–25 features, chosen from the signatures in `faults/data/collect-report.txt`:
  - per service: `*_running`, `*_reachable`, `*_cpu_pct`, `*_mem_pct`, `*_mem_slope_pm`, `*_net_tx_bps`
  - webapp: `webapp_err_ratio`, `webapp_p95_s`
  - redis: `redis_used_vs_maxmemory`, `redis_rejected_rate`
  - jellyfin: `jellyfin_disk_read_bps`, `jellyfin_log_transcode`
  - log bursts: `*_log_{timeout,conn_refused,auth_failed,dns_fail,oom,http_5xx}`
- **Bins:** quantile thresholds fit on healthy rows (`phase=pre` or `label=none`), giving {normal, high, very_high}, plus an explicit **`missing`** state. A crash or partition makes signals disappear, so missing is informative.
- **Smoothing:** Laplace/Dirichlet α=1 on every CPT, so LOFO never sees zero or NaN posteriors.
- **Tempering:** raise the likelihood product to the power 1/k to correct for correlated features. Tune k on a validation split.

## D. Sequential belief (forward filter)

`b_t(h) ∝ P(E_t | h) · Σ_h' T(h | h') · b_{t-1}(h')`

- `T` is a persistence matrix: p_stay ≈ 0.9, plus a small onset hazard for new faults.
- After an action, probability mass moves toward healthy in proportion to P(resolve | h, a).
- A plain running product never returns to healthy after a fix. The filter does, and it also damps single-tick spikes.

## E. MEU planner

`EU(a, target) = Σ_h b(h) · P(resolve | h, a) · V(priority) − Cost(a) − DowntimeCost(a, target)`

- P(resolve | h, a) comes from table A: 0.9 for the correct action, partial values where noted, 0.05 otherwise.
- `DowntimeCost` covers restarting high-priority services and cutting off jellyfin viewers during legit load.
- Candidates are (action, target) pairs from discovery. Never prometheus, grafana, cadvisor, `*-exporter` or loadgen.
- Cooldown: after acting on a target, wait 2–3 ticks before acting on it again.

## F. Package layout and interfaces

Packages sit at the repo root, siblings of `faults/`:

```text
agent/
  discovery.py        # selfheal.* labels → topology DAG + priorities
  features.py         # imports queries(), LOG_PATTERNS, feature_names() from faults/collect.py
  discretize.py       # fit/apply bins; missing state
  bn_diagnosis.py     # CPT fit, effect templates, enumeration, forward filter
  meu_planner.py      # cost table, resolve table, argmax EU
  loop.py             # tick: observe → filter → select → act → JSONL audit
  observers/live.py   # Prometheus + docker logs → feature dict (same columns as steps.csv)
  actuators/docker_actuator.py  # restart(+unpause), flush, throttle/unthrottle, reconnect, redeploy
simulator/
  backend.py          # EnvironmentBackend protocol
  sim.py              # bootstraps real steps.csv rows; applies table A
baselines/            # docker_restart.py, threshold_rules.py, random_policy.py
experiments/          # fit_cpts.py, diagnosis_cv.py, lofo.py, run_policies.py, plots.py
tests/
```

`EnvironmentBackend` protocol: `topology()`, `observe() -> dict[str, float | None]`, `act(action, target)`, `ground_truth()` (used for grading only, never for decisions).

**Feature parity:** the live observer reuses `faults/collect.py` (`LOG_PATTERNS` at line 48, `queries()` at 63, `feature_names()` at 105), so live features match the training columns exactly.

Audit log: JSONL per tick with `timestamp`, `evidence`, `posteriors`, `expected_utilities`, `chosen_action`, `ground_truth_fault`.

## G. Simulator (for evaluation only)

- Sample scenarios with the same distribution as `inject.py run`, seeded.
- Each tick, emit a real `steps.csv` row matching (fault set, phase).
- Apply actions through table A. Once the fault is resolved, emit `none` rows.
- Thousands of episodes run in seconds. The same `BNDiagnosis` and `MEUPlanner` run here and live.

## H. Evaluation definitions

- **In-distribution diagnosis:** grouped k-fold *by episode*, giving accuracy and a confusion matrix.
- **LOFO:** hold out one fault type entirely. Plain accuracy on it is 0 by construction, so it is scored three ways:
  1. **localization**: the top service is the true target
  2. **remediation success**: the chosen action is in the correct set from table A
  3. **anomaly detection**: P(all healthy) drops below a threshold

  Plus a confusion row showing which known cause it gets mapped to.
- **Policy metrics** (sim, then live), mean ± std over seeds: MTTR, downtime, unnecessary actions per incident, RCA accuracy.
- **Recovery for legit load:** the sidecar stays up for its TTL, so `is_active()` never clears. Add `--slo-recovery` to `cmd_run` (`faults/inject.py:735`): recovered = webapp p95 < 2× baseline and err_ratio < 1% for 5 consecutive seconds.
- **Baselines:**
  - `docker_restart`: `RESTART_POLICY=unless-stopped`, no agent. Restore `no` afterwards.
  - `threshold_rules`: restart the alerting service if /health fails, 5xx > 5% or mem > 90%.
  - `random_policy`: a uniform valid action when an anomaly is detected.

## I. LXC time budget

- Live eval ≈ 4 policies × 8 single-fault types × 3 seeds ≈ 96 episodes × ~2 min ≈ **3.5 h**. Run it overnight Dec 8→9.
- Demo scenarios get a separate short scripted run.
- Always `./faults/inject.py reset && ./faults/inject.py status` afterwards.

## J. Build order with checkpoints

| # | Build | Checkpoint | Target |
|---|---|---|---|
| 1 | `features.py`, discretizer, BN fit, `diagnosis_cv.py` + `lofo.py` offline on `steps.csv` | go/no-go on features: accuracy and LOFO look sensible | Dec 7–8 |
| 2 | Forward filter, MEU, simulator, 3 baselines in sim; pytest | BN+MEU beats baselines in sim | Dec 8 |
| 3 | Live observer + actuators; `--dry-run` (log decisions, don't act); one live smoke test per fault | each fault handled live | Dec 8–9 |
| 4 | Overnight live eval + `docker_restart` baseline | results JSONL on the LXC | Dec 9 |
| 5 | Plots (confusion, LOFO, metrics, incident timelines), report, demo script | report PDF + rehearsed demo | Dec 10–11 |

## K. Tests

- Discovery onboarding: a fake label set with a new service gets a cause node and candidate actions.
- Upstream isolation: postgres-hang evidence puts most of the posterior on `C_postgres`, not `C_webapp`.
- Smoothing: an unseen bin combination gives finite posteriors that sum to 1.
- Filter recovery: healthy evidence after a fix returns the belief to healthy within a few ticks.
- MEU:
  - cache_full → `flush_cache`
  - bad_deploy → `redeploy_known_good`
  - transcode → throttle, not restart
  - high entropy → `noop`
- Backend parity: the sim and live observers emit the same feature names as `steps.csv`.
