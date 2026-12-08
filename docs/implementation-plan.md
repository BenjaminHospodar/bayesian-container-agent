# COMP 3106 — Remaining Implementation Plan

## Start here

1. Stack + labeled CSVs are done — next is the fault-detecting agent.
2. Read the short who-does-what: [`docs/team-stories.md`](team-stories.md).
3. **Ben** builds the agent + simple simulator; **Shamoun** learns probabilities from CSV + baselines + scoring.
4. Demo **Dec 7–11**; report **Dec 11**.
5. Below is the detailed plan (skills, slices, checklists) — skim only what you need.

**As of:** Mon Dec 7, 2026 (America/Toronto)  
**Source of truth:** `AGENTS.md` (repo root). Proposal: *COMP 3106 - Project Proposal* (shared Google Doc).  
**Technical design + status:** [`docs/agent-build-plan.md`](agent-build-plan.md) (agent, simulator, baselines and experiments are built; see its Status section).  
**Repo:** [`BenjaminHospodar/bayesian-container-agent`](https://github.com/BenjaminHospodar/bayesian-container-agent).  
**Skills:** `.cursor/skills/{bn-meu-agent,cascading-fault-simulator,lofo-baseline-experiments,live-docker-fault-hygiene}/SKILL.md`  
**Coverage one-liner:** bad deploy = software update; stress = loadgen; contention = jellyfin throttle.

---

## Done vs Left (mapped to proposal)

| Proposal section | Status | What’s in repo today | What’s left |
|---|---|---|---|
| **§1 Background / objectives** | Done (scope locked) | Live multi-container stack, dynamic `selfheal.*` labels, rollback/throttle targets documented | Agent that actually monitors + remediates |
| **§2 BN diagnosis** | **Left** | Label DAG documented; no Python BN | `agent/discovery.py`, `agent/bn_diagnosis.py`, observers, smoothed CPTs, sequential posteriors |
| **§2 MEU actions** | **Left** | Action catalog in README/AGENTS | `agent/meu_planner.py` + `agent/actuators/` (`noop`, flush, throttle, restart, rollback, cleanup) |
| **§3 Dataset / environment** | **Infra + live CSVs done; sim + CPT learn Left** | Compose testbed, Prometheus/Grafana, `faults/inject.py` (12 faults + seeded `run`), `faults/collect.py`; **`faults/data/steps.csv` + `episodes.csv` on main (`cdc70e2`)** | `simulator/` cascading-fault engine; CPT fit from sim + live CSVs; sim↔real adapter |
| **§4 LOFO validation** | **Left** | Episode ground truth in `episodes.jsonl` / CSV labels | `experiments/lofo.py` + confusion matrices |
| **§4 Three baselines** | **Left** | `RESTART_POLICY` toggle exists for Baseline 1 | `baselines/{docker_restart,threshold_rules,random_policy}.py` + shared seeded runner |
| **§4 Metrics + sim-to-real** | **Left** | Runner already logs MTTR/downtime per episode | Aggregate mean±std: MTTR, RCA accuracy, unnecessary actions, downtime; sim-vs-live comparison plots |
| **§5 Novelty (demo proof points)** | Partial | Infra can show faults + Grafana | Live agent demo: upstream isolation, jellyfin throttle, bad_deploy rollback, new-container onboard |
| **§6 Week 5 demo/report** | **Left / urgent** | Docs + rules + HOW-IT-WORKS | 8m demo script, ≤10p report with figures from experiment artifacts |

### Explicit absences (must create)
`agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/` — **none exist yet**.

---

## Concrete next slices (order + owners)

Priority order is critical path to a runnable demo, then rubric numbers for the report.

| # | Slice | Owner | Depends on | Outcome | Target |
|---|---|---|---|---|---|
| **0** | Land training data; confirm CSV schema | **Done (`cdc70e2`)** — Shamoun pushed; Ben/agent verify columns vs README §5 | — | `faults/data/steps.csv`, `episodes.csv`, `collect-report.txt` on main | **Done Dec 7** |
| **1** | Scaffold packages + `EnvironmentBackend` protocol + discovery from Docker labels | **Ben** | — | Importable `agent/`, `simulator/`, stubs; `pytest` green for discovery | **Dec 7–8** |
| **2** | CPT learning (Laplace/Dirichlet) from live `steps.csv` + offline accuracy/LOFO; simulator for policy eval (bootstraps real rows) | **Shamoun** (CPT fit) / **Ben** (sim) | Slice 1; live CSVs ready (`faults/data/`) | Fitted CPT artifact; thousands of offline policy episodes | **Dec 8** |
| **3** | BN sequential inference + MEU planner + live observers/actuators | **Ben** | Slice 1–2 | Agent loop: evidence → posterior → \(a^*\) → act; JSONL audit log | **Dec 8–9** |
| **4** | Three baselines + shared seeded experiment harness | **Shamoun** | Slice 1; thrash/restart policy from infra | Same seeds as `inject.py run` for fair compare | **Dec 9** |
| **5** | LOFO + full metrics + sim-to-real plots | **Both** | Slices 2–4 | Tables/figures for report §results | **Dec 9–10** |
| **6** | Live demo hardening + 8m script + report draft | **Both** | Slice 3–5 | Demo-ready LXC; PDF ≤10 pages | **Dec 10–11** |

### Parallelism note
Live CSVs are on main — fit CPTs from `faults/data/steps.csv` directly (not from the simulator, which would be circular). Build the simulator in parallel; it bootstraps real rows to evaluate MEU and baselines at scale.

---

## Slice checklists (implementation detail)

### Slice 1 — Scaffold (skill: `bn-meu-agent` + `cascading-fault-simulator`)
- [ ] Create `agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/`
- [ ] Shared protocol: `observe() / step(action) / topology()` used by sim + live
- [ ] `discovery.py`: list containers with `selfheal.managed=true`; parse priority + `depends_on`
- [ ] Never target prometheus/grafana/cadvisor/exporters/loadgen
- [ ] `requirements.txt` + Python 3.12 `.venv` (host-side, outside compose)

### Slice 2 — CPTs + simulator (skill: `cascading-fault-simulator`; design: `agent-build-plan.md` §B–C, §G)
- [ ] Fault vocab = data labels: `crash`, `hang`, `cpu_spike`, `memory_leak`, `cache_full`, `net_delay`, `net_partition`, `bad_config`, `bad_deploy`, legit `traffic_spike`, legit `jellyfin_stream` (transcode/direct). `disk_full`: no data collected
- [ ] Discretize ~20–25 features (normal/high/very_high + `missing`); CPT estimation with smoothing from `steps.csv`; export JSON for BN load
- [ ] Offline grouped-by-episode CV + LOFO (go/no-go on features)
- [ ] Simulator bootstraps real `steps.csv` rows per (fault, phase); actions resolve via the cause→action table
- [ ] Unit tests: known cascade yields higher posterior on upstream cause

### Slice 3 — BN + MEU live agent (skill: `bn-meu-agent`)
- [ ] Evidence from Prometheus PromQL + Docker logs (discretize; treat missing as state)
- [ ] Live observer reuses `faults/collect.py` queries + `LOG_PATTERNS` so features match training columns
- [ ] Sequential \(P(C \mid E_{1:t})\) via forward filter (persistence + action effects) so beliefs recover after a fix
- [ ] MEU over `{noop, flush_cache, throttle_low_priority, restart_container, redeploy_known_good, reconnect_network, cleanup_disk}` (restart unpauses a paused container first; restart does **not** fix `bad_config`, `bad_deploy`, `net_partition`)
- [ ] Actuators via Docker SDK / compose; keep agent **outside** `docker-compose.yml`
- [ ] JSONL decision audit every tick

### Slice 4 — Baselines (skill: `lofo-baseline-experiments`)
- [ ] Baseline 1: `RESTART_POLICY=unless-stopped`, no agent; restore `no` after
- [ ] Baseline 2: static thresholds → restart alerting service
- [ ] Baseline 3: uniform random valid action on anomaly
- [ ] Shared seeded scenarios (`inject.py run --seed …`); add `--slo-recovery` so legit-load episodes count as recovered on webapp SLOs, not sidecar exit
- [ ] LXC budget: ~96 live episodes (4 policies × 8 faults × 3 seeds) ≈ 3.5 h, overnight Dec 8→9

### Slice 5 — LOFO + metrics (skill: `lofo-baseline-experiments`)
- [ ] Train on \(K-1\) fault types, test held-out; score localization, remediation success, anomaly detection (plain accuracy on an unseen label is 0 by construction) + confusion row
- [ ] Report mean±std: MTTR, RCA accuracy, unnecessary actions/incident, downtime
- [ ] Sim-trained vs live-eval transfer table
- [ ] Incident timeline plots (metrics + beliefs + actions)

### Slice 6 — Demo / report (skill: `live-docker-fault-hygiene`)
- [ ] Scripted demo path: DB/Redis upstream vs webapp symptom; jellyfin throttle; `bad_deploy` rollback; new labelled container onboard
- [ ] Always `./faults/inject.py reset` + `status` after runs
- [ ] Report ≤10 pages PDF; cite experiment artifacts; both members’ git history

---

## Risk / blockers

| Risk | Mitigation |
|---|---|
| Live features differ from training features | Live observer imports `faults/collect.py` queries/patterns; parity test |
| Overconfident posteriors (correlated features) | Likelihood tempering + forward filter; tune on held-out episodes |
| Demo day LXC dirty | Hygiene skill + `inject.py reset`; never leave `RESTART_POLICY=unless-stopped` or `WEBAPP_TAG=v2` |
| Scope creep (extra services/models) | Stick to AGENTS.md action/fault set; no new ML frameworks |
| Path confusion (`final-project/infra` vs this repo root) | This repo **is** the infra root; new packages are siblings of `faults/`, not nested under a second `infra/` |

---

## Definition of “implementation complete”

1. Agent diagnoses + remediates on live LXC under seeded faults without touching observability containers.  
2. LOFO + 3 baselines + metrics tables/plots committed under `experiments/` (summaries) with raw under gitignored paths.  
3. Demo script runnable in ≤8 minutes; report draft has numbers from those runs.  
4. Skills + this plan remain the playbook; `AGENTS.md` stays canonical.
