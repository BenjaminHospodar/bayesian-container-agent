# COMP 3106 — Stories by person

**As of:** Mon Dec 7, 2026 (America/Toronto)  
**Shared SoT:** [/cursor/stores/self/docs/implementation-plan.md](/cursor/stores/self/docs/implementation-plan.md), repo `AGENTS.md`, skills under `.cursor/skills/`.

Demo window **Dec 7–11**; report **Dec 11**.

---

## Ben — BN + MEU agent stack

**Goal:** Runnable live agent that discovers the label DAG, updates posteriors, picks MEU actions, and remediates on the LXC.

| Story | Outcome | Depends on | Target |
|---|---|---|---|
| **B1 — Scaffold** | Create `agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/`; shared `EnvironmentBackend` (`observe` / `step` / `topology`); `discovery.py` from `selfheal.*` labels; host `.venv` + `requirements.txt` | — | Dec 7–8 |
| **B2 — Cascading simulator** | Discrete-time cascade aligned with `faults/inject.py` vocab; generate thousands of labeled episodes | B1 | Dec 8 |
| **B3 — BN + MEU live loop** | Evidence: latency, error rate, docker stats / cAdvisor CPU-mem (via PromQL + logs); sequential \(P(C\mid E_{1:t})\); MEU over noop / flush / throttle / restart / rollback / cleanup; actuators via Docker SDK; JSONL audit every tick. Host contention → observe CPU/mem; jellyfin throttle is the action. | B1–B2 + Shamoun CPT artifact (or interim smoothed priors) | Dec 8–9 |
| **B4 — Live demo hardening** | Upstream isolation; jellyfin throttle (host contention); `bad_deploy` rollback (covers software-update regressions—no separate update platform); new-container onboard; 8m demo script with Shamoun | B3 + S3–S4 | Dec 10–11 |

**Skills:** `bn-meu-agent`, `cascading-fault-simulator`, `live-docker-fault-hygiene`

**Does not own:** baseline scripts, LOFO tables, CPT CSV fit (Shamoun), report metrics sections (shared polish).

---

## Shamoun — CPTs, baselines, LOFO

**Goal:** Learned CPTs from collected + sim data; three required baselines; LOFO + mean±SD metrics for the report.

| Story | Outcome | Depends on | Target |
|---|---|---|---|
| **S1 — CPT learning** | Fit Laplace/Dirichlet CPTs from `faults/data/steps.csv` + `episodes.csv` (and Ben’s sim dumps); export JSON artifact the BN loads | CSVs on main (`cdc70e2`); Ben’s BN schema stub helpful | Dec 8 |
| **S2 — Three baselines** | `baselines/docker_restart.py` (`RESTART_POLICY=unless-stopped`), `threshold_rules.py`, `random_policy.py` + shared seeded runner matching `inject.py run` | B1 scaffold paths | Dec 9 |
| **S3 — LOFO + metrics** | Leave-one-fault-type-out accuracy + confusion matrices; MTTR, RCA accuracy, unnecessary actions, downtime (mean±SD); sim-vs-live plots. Eval includes compound/cascade cases already in `faults/`. Use `loadgen` + `faults` traffic (`traffic_spike` / legit load) as stress load for training/eval. | B3 agent + S1–S2 | Dec 9–10 |
| **S4 — Report numbers + demo support** | Figures/tables for ≤10p report; help Ben with demo Q&A traces | S3 | Dec 10–11 |

**Skills:** `lofo-baseline-experiments` (plus read AGENTS validation section)

**Does not own:** live Docker actuators, MEU planner, simulator engine (Ben).

---

## Handoffs

1. **Ben → Shamoun:** package layout + BN CPT JSON schema; sim episode dump format.  
2. **Shamoun → Ben:** fitted CPT JSON so live BN is not cold-start.  
3. **Both:** LOFO/metrics use the same seeds and fault catalog; demo uses Shamoun’s figures + Ben’s live agent.

## Already done (neither story)

Testbed, deploy runner, fault inject/collect, training CSVs on main, Cursor skills + implementation plan.

## Proposal coverage (folded in, not new stories)

| Proposal topic | Where it lands |
|---|---|
| Software updates | **B4** — `bad_deploy` + rollback only |
| Stress / high traffic | **S3** — `loadgen` + `traffic_spike` / legit load |
| Host contention | **B3/B4** — docker stats / cAdvisor; jellyfin throttle |
| Observation signals | **B3** — latency, error rate, docker stats (not PromQL+logs alone) |
| Multi-fault / cascade | **S3** — compound cases already in `faults/` |
| Out of scope | No stale NFS or extra fault platforms |
