# COMP 3106 — Remaining Implementation Plan

**As of:** Mon Dec 7, 2026 (America/Toronto)  
**Urgency:** Live demo window is **Dec 7–11**; implementation + report due **Dec 11**. Infra/testbed is done; **all AI + evaluation packages are still missing**. Training CSVs **already on `main`** (`faults/data/{steps,episodes}.csv` + `collect-report.txt`, commit `cdc70e2`) — CPT learning can start immediately.

**Source of truth:** `AGENTS.md` (repo root). Proposal PDF: Project store `uploads/COMP 3106 - Project Proposal (2).pdf`.  
**Team stories (by person):** [`docs/team-stories.md`](team-stories.md).  
**Repo:** [`BenjaminHospodar/bayesian-container-agent`](https://github.com/BenjaminHospodar/bayesian-container-agent) (infra currently at repo root; create `agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/` as siblings).

**Skills to drive implementation:** `.cursor/skills/{bn-meu-agent,cascading-fault-simulator,lofo-baseline-experiments,live-docker-fault-hygiene}/SKILL.md`

**Coverage:** Proposal gaps are folded into existing Ben/Shamoun stories (not new workstreams): software updates → `bad_deploy`+rollback; stress → `loadgen`/`traffic_spike`; host contention → docker stats/cAdvisor + jellyfin throttle; observations → latency/error rate/docker stats; multi-fault → compound cases already in `faults/`. See [`docs/team-stories.md`](team-stories.md) coverage table.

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
| **2** | Cascading-fault simulator + CPT learning (Laplace/Dirichlet) from sim + CSV | **Ben** (sim) / **Shamoun** (CPT fit on data) | Slice 1; live CSVs ready (`faults/data/`) | Thousands of offline episodes; fitted CPTs artifact | **Dec 8** |
| **3** | BN sequential inference + MEU planner + live observers/actuators | **Ben** | Slice 1–2 | Agent loop: evidence → posterior → \(a^*\) → act; JSONL audit log | **Dec 8–9** |
| **4** | Three baselines + shared seeded experiment harness | **Shamoun** | Slice 1; thrash/restart policy from infra | Same seeds as `inject.py run` for fair compare | **Dec 9** |
| **5** | LOFO + full metrics + sim-to-real plots | **Both** | Slices 2–4 | Tables/figures for report §results | **Dec 9–10** |
| **6** | Live demo hardening + 8m script + report draft | **Both** | Slice 3–5 | Demo-ready LXC; PDF ≤10 pages | **Dec 10–11** |

### Parallelism note
Live CSVs are on main — fit CPTs from `faults/data/steps.csv` in parallel with building the simulator; still generate synthetic episodes for volume/LOFO stress.

---

## Slice checklists (implementation detail)

### Slice 1 — Scaffold (skill: `bn-meu-agent` + `cascading-fault-simulator`)
- [ ] Create `agent/`, `simulator/`, `baselines/`, `experiments/`, `tests/`
- [ ] Shared protocol: `observe() / step(action) / topology()` used by sim + live
- [ ] `discovery.py`: list containers with `selfheal.managed=true`; parse priority + `depends_on`
- [ ] Never target prometheus/grafana/cadvisor/exporters/loadgen
- [ ] `requirements.txt` + Python 3.12 `.venv` (host-side, outside compose)

### Slice 2 — Simulator + CPTs (skill: `cascading-fault-simulator`)
- [ ] Fast discrete-time cascade: upstream fault → downstream symptom delay/noise
- [ ] Fault vocab aligned with `inject.py` catalog (`crash`, `hang`, `memory_leak`, `cpu_spike`, `cache_full`, `net_*`, `bad_config`, `bad_deploy`, `disk_full`, legit load, …)
- [ ] CPT estimation with smoothing; export JSON for BN load
- [ ] Unit tests: known cascade yields higher posterior on upstream cause

### Slice 3 — BN + MEU live agent (skill: `bn-meu-agent`)
- [ ] Evidence from Prometheus PromQL + Docker logs (discretize; treat missing as state)
- [ ] Sequential \(P(C \mid E_{1:t})\) across ticks
- [ ] MEU over `{noop, flush_cache, throttle_low_priority, restart_container, rollback_deploy, cleanup_disk}`
- [ ] Actuators via Docker SDK / compose; keep agent **outside** `docker-compose.yml`
- [ ] JSONL decision audit every tick

### Slice 4 — Baselines (skill: `lofo-baseline-experiments`)
- [ ] Baseline 1: `RESTART_POLICY=unless-stopped`, no agent; restore `no` after
- [ ] Baseline 2: static thresholds → restart alerting service
- [ ] Baseline 3: uniform random valid action on anomaly
- [ ] Shared seeded scenarios (`inject.py run --seed …`)

### Slice 5 — LOFO + metrics (skill: `lofo-baseline-experiments`)
- [ ] Train on \(K-1\) fault types, test held-out; accuracy + confusion matrix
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
| Training data late | Build sim + BN on synthetic first; refit CPTs when CSVs land |
| Demo day LXC dirty | Hygiene skill + `inject.py reset`; never leave `RESTART_POLICY=unless-stopped` or `WEBAPP_TAG=v2` |
| Scope creep (extra services/models) | Stick to AGENTS.md action/fault set; no new ML frameworks |
| Path confusion (`final-project/infra` vs this repo root) | This repo **is** the infra root; new packages are siblings of `faults/`, not nested under a second `infra/` |

---

## Definition of “implementation complete”

1. Agent diagnoses + remediates on live LXC under seeded faults without touching observability containers.  
2. LOFO + 3 baselines + metrics tables/plots committed under `experiments/` (summaries) with raw under gitignored paths.  
3. Demo script runnable in ≤8 minutes; report draft has numbers from those runs.  
4. Skills + this plan remain the playbook; `AGENTS.md` stays canonical.
