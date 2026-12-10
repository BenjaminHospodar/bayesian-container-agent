# COMP 3106 Autonomous Self-Healing Agent (`selfheal`)

Autonomous self-healing infrastructure agent for multi-container self-hosted microservices using **Bayesian Network (BN) root-cause diagnosis** and **Maximum Expected Utility (MEU) action selection**, trained in a **Python cascading-fault simulator** and evaluated via **sim-to-real transfer** on a live Proxmox LXC Docker stack.

- **Course**: COMP 3106 (Introduction to Artificial Intelligence, Fall 2026, Carleton University — Prof. Zinovi Rabinovich)
- **Team**: Benjamin Hospodar (`101268107`), Shamoun Yousuf (`101257000`)
- **GitHub Repository**: [`BenjaminHospodar/bayesian-container-agent`](https://github.com/BenjaminHospodar/bayesian-container-agent) (`main` branch; Compose testbed under `infra/`, agent packages at repo root)
- **Live Testbed Host**: Proxmox Debian 13 LXC (`root@10.0.0.224`), where the whole repo is deployed at `/opt/selfheal`
- **Deadlines**: Live Demo **Dec 7–11, 2026** (20%, 8m demo + 5m Q&A) · GitHub Implementation **Dec 11, 2026** (16%) · Final Report **Dec 11, 2026** (52%, ≤10 pages PDF)

---

## 1. Non-Negotiable Architecture Boundary

1. **Run the Python agent OUTSIDE `infra/docker-compose.yml`** (in a host Python 3.12 `.venv` on the LXC, or an isolated compose file mounting `/var/run/docker.sock`) so restarting, throttling, or rolling back managed containers never terminates the agent.
2. **Never hardcode container names or static topology.** Discover managed services, priorities, and dependency edges dynamically from Docker container labels (`selfheal.*`) so newly added containers are monitored automatically without code or rule edits.
3. **Never target observability or traffic containers.** Only act on containers with `selfheal.managed=true` (`webapp`, `postgres`, `redis`, `jellyfin`, plus any newly added labelled service). Never restart, throttle, or kill `prometheus`, `grafana`, `cadvisor`, `*-exporter`, or `loadgen`.
4. **Keep `RESTART_POLICY=no` during agent runs.** Set `RESTART_POLICY=unless-stopped` **only** when running Baseline 1 (Docker's built-in restart policy), then restore `RESTART_POLICY=no`.

---

## 2. Repository & LXC Deployment Layout

Compose testbed lives under `infra/`; Python agent packages stay at the repo root (no `apps/` — only one custom service). A push to `main` runs `.github/workflows/deploy-infra.yml` on the LXC's self-hosted runner, which rsyncs the whole repo to `/opt/selfheal` (keeping `infra/.env`, `media/`, `faults/{logs,data,state}/`, `.venv` and `runs/`) and runs `docker compose up -d --build` from `infra/`. Pushes that only touch `experiments/results/` or `*.md` files do not deploy. The LaTeX final report lives in a separate private repo: [`BenjaminHospodar/comp3106-report`](https://github.com/BenjaminHospodar/comp3106-report).

```text
bayesian-container-agent/          # = /opt/selfheal on the LXC (10.0.0.224)
├── AGENTS.md, CLAUDE.md           # Project spec for AI agents (Cursor & Claude Code)
├── README.md, HOW-IT-WORKS.md     # Testbed + agent usage; how the testbed works
├── infra/                         # Docker Compose testbed (project dir on the LXC)
│   ├── docker-compose.yml         # Managed services + Prometheus/Grafana/exporters + loadgen
│   ├── .env.example               # Secrets template → infra/.env
│   ├── webapp/                    # FastAPI service (:8080 -> :8000); v2 image = bad deploy
│   ├── prometheus/                # 5s scrape config
│   └── grafana/                   # Provisioned datasource + Self-Healing Testbed dashboard (:3000)
├── faults/                        # inject.py (12 seeded faults + episode runner), collect.py (training CSVs)
├── agent/                         # BN + MEU agent (runs in a host .venv, outside compose)
│   ├── discovery.py               # Topology from Docker `selfheal.*` labels
│   ├── features.py, discretize.py # Evidence features and buckets
│   ├── bn_diagnosis.py            # BN structure, CPT learning, belief filter
│   ├── meu_planner.py             # Utility model and MEU action selection
│   ├── loop.py                    # Tick loop + CLI (python -m agent.loop), JSONL decision log
│   ├── observers/, actuators/     # Live Prometheus/log reader; Docker remediation actions
│   └── artifacts/model.json       # Trained model
├── simulator/                     # Replay simulator (same backend interface as live)
├── baselines/                     # docker_restart, threshold_rules, random_policy
├── experiments/                   # CV, LOFO, policy comparison, live scoring, plots; results/ = committed summaries
├── demo/                          # Live demo driver (demo.sh) + narrative script + onboard.yml
└── tests/                         # pytest suite
```

LaTeX final report: [`BenjaminHospodar/comp3106-report`](https://github.com/BenjaminHospodar/comp3106-report) (not in this tree).

---

## 3. Core AI Methods (From Approved Proposal)

### A. Probabilistic Root-Cause Diagnosis (Bayesian Network)
- **Graph Construction**: Dynamically build the BN DAG from discovered `selfheal.depends_on` edges (upstream faults propagate symptoms to downstream dependents; e.g., `postgres` or `redis` degradation causes `webapp` latency/5xx spikes).
- **Hidden Root-Cause Nodes**: one latent cause node per managed service. States match the `faults/inject.py` labels in `faults/data/steps.csv`:
  - `healthy`, `crash`, `hang` (paused), `cpu` (`cpu_spike`), `mem` (`memory_leak`), `cache` (`cache_full`), `net_delay`, `net_partition`, `config` (`bad_config`), `deploy` (`bad_deploy`), legit load `load` (`traffic_spike`) and `transcode` / `stream_direct` (`jellyfin_stream`), plus a broad `unknown` state so unseen faults still register.
  - Host CPU contention (noisy neighbour on the 2-core LXC) shows up as `cpu`/`transcode` on the offending service, observed through host-sensitive latency and `lxc_cpu_cores` features. `disk_full` exists in the injector but has no training data yet.
- **Observed Evidence Nodes**: Discretized or continuous likelihood features from:
  - **Metrics (Prometheus `/api/v1/query` & `docker stats`)**: container up/health status, CPU % of limit, memory % of limit + temporal slope (leak indicator), HTTP p50/p95/p99 latency, HTTP 5xx error ratio, Postgres active connections/rollbacks, Redis memory/hit ratio, root/faultdisk usage.
  - **Container Logs (`container.logs(since=...)`)**: statistical error-rate bursts, exception/timeout rates, connection-refused/OOM/disk-full signatures (avoid brittle exact-string-only matching so unseen faults still register anomalous log signatures).
- **Sequential Belief Updating**: Maintain and update posterior \(P(C \mid E_{1:t})\) across polling ticks so transient spikes do not trigger knee-jerk restarts and cascading symptoms isolate the **upstream** root cause rather than the loudest downstream service.
- **CPT Parameter Learning & Sim-to-Real**: Estimate Conditional Probability Tables (with Laplace/Dirichlet smoothing so zero-count cells never collapse inference on unseen faults) from thousands of Python simulator episodes + stress/fault-injection traces, then evaluate transfer onto the live Docker stack.

### B. Decision-Theoretic Remediation (Maximum Expected Utility)
- At each decision step, evaluate candidate actions \(a \in \mathcal{A}\) (including `noop` / `wait_and_observe`) via:
  \[
  a^* = \arg\max_{a \in \mathcal{A}} \mathbb{E}[U(a) \mid E_{1:t}] = \sum_{c} P(c \mid E_{1:t}) \, P(\text{resolve} \mid c, a) \, V(\text{service\_priority}) - \text{Cost}(a)
  \]
- **Action Space & Utility Principles**:
  - `noop` (wait/observe): zero disruption cost; preferred when posterior entropy/uncertainty is high.
  - `flush_cache` (`redis-cli FLUSHALL`): low cost (temporary cache-miss latency, zero downtime).
  - `throttle_low_priority` (`docker update --cpus 0.5 selfheal-jellyfin-1` and `unthrottle` once contention clears): low cost to high-priority services; protects `webapp`/`postgres`/`redis` when LXC CPU is saturated.
  - `restart_container` (`docker restart selfheal-<svc>-1`): medium-to-high cost depending on `selfheal.priority` and stateful dependencies (`postgres` > `webapp` > `jellyfin`).
  - `redeploy_known_good` (`docker compose up -d --no-deps <svc>` from the base compose file + `.env`, e.g. `WEBAPP_TAG=v1`): targeted fix for `bad_deploy` and `bad_config` (restarting keeps the bad image/env).
  - `reconnect_network` (`docker network connect --alias <svc> …`): fix for `net_partition` (a restart does not reattach networks).
  - `cleanup_disk`: storage remediation for `disk_full` (no training data yet; untested).
  - `restart_container` unpauses a paused (`hang`) container first.

---

## 4. Testbed & Observability Reference (`infra/` ↔ `/opt/selfheal/infra`)

### Service Endpoints (LXC Host `10.0.0.224` / `localhost`)
- **Webapp**: `http://localhost:8080` (`/`, `/health`, `/metrics`) — `high` priority, `depends_on: postgres,redis`
- **Postgres 17**: internal `:5432` (`postgres-exporter` `:9187`) — `high` priority
- **Redis 7**: internal `:6379` (`redis-exporter` `:9121`, 128 MB `allkeys-lru`) — `high` priority
- **Jellyfin**: `http://localhost:8096` (`/health`) — `low` priority (`cpus: 2.0`, throttled down during contention)
- **Prometheus**: `http://localhost:9090` (5s scrape & evaluation interval)
- **Grafana**: `http://localhost:3000` (provisioned *Self-Healing Testbed* dashboard, `uid: selfheal-testbed`)

### Docker Label Contract
Every managed service declares:
```yaml
labels:
  selfheal.managed: "true"
  selfheal.priority: high              # high | low
  selfheal.depends_on: postgres,redis  # optional comma-separated service names
```
cAdvisor (`v0.57.0`, `--store_container_labels=true`) exports these onto Prometheus series as `container_label_selfheal_managed`, `container_label_selfheal_priority`, and `container_label_com_docker_compose_service`.

---

## 5. Validation Protocol & Rubric Alignment (Critical)

Every experiment script must use **explicit random seeds** and output structured JSON/CSV logs + publication-ready plots for the report and live demo:

1. **Leave-One-Fault-Type-Out (LOFO) Generalization Study**:
   - Train BN parameters on \(K - 1\) fault types, test diagnosis on the held-out fault type, repeat for all \(K\) fault types.
   - Output **per-fault accuracy** and **confusion matrices** (validate on synthetic simulator traces with ground-truth labels first, then real container traces).
2. **Three Required Baselines (Same Seeded Scenarios)**:
   - **Baseline 1 (`docker_restart`)**: Docker native `RESTART_POLICY=unless-stopped` with no external agent.
   - **Baseline 2 (`threshold_rules`)**: Deterministic static threshold script (e.g., if `/health` fails or 5xx > 5% or mem > 90% → `docker restart` the alerting service).
   - **Baseline 3 (`random_policy`)**: Uniformly random action from valid actions whenever an anomaly is detected.
3. **Sim-to-Real Transfer Evaluation**:
   - Compare BN+MEU trained in `simulator/` when evaluated in `simulator/` vs. live Docker (the LXC stack), including single-fault, noisy-neighbor contention, bad-deploy rollback, newly added container onboarding, and compound faults.
4. **Required Quantitative Metrics (Report Mean ± Std Dev across multiple seeds)**:
   - **Mean Time to Recovery (MTTR)** (seconds from fault injection until health + latency/error SLOs stabilize)
   - **Root-Cause Identification Accuracy** (and full confusion matrix)
   - **Unnecessary Actions per Incident** (actions on healthy/downstream symptom containers or redundant restarts)
   - **Total Service Downtime** (plus p95/p99 latency and 5xx error ratio over the incident window)
5. **Required Qualitative Artifacts (For Demo & Report)**:
   - Structured decision audit log per tick: observed symptoms \(E_t\), top posterior beliefs \(P(C \mid E_{1:t})\), expected utilities \(\mathbb{E}[U(a)]\) across candidate actions, chosen action \(a^*\), and rationale.
   - Incident timeline plots pairing metric recovery with BN belief trajectories and action markers.

---

## 6. Workflow, Testing & Git Hygiene

- **Rubric Grades Git Commit History (4/16 Implementation pts)**:
  - Push regular, atomic weekly commits to `main` (`Week 1` infra/lit review → `Weeks 2–3` simulator, BN+MEU, baselines → `Week 4` LOFO & live experiments → `Week 5` demo & report).
  - Both group members (**Benjamin Hospodar** and **Shamoun Yousuf**) must contribute balanced, regular commits.
  - **Never commit `.env`**, `media/`, raw gigabyte fault files, or `.venv/`.
- **Quick Stack Commands (on LXC)**:
  ```bash
  cd /opt/selfheal/infra   # (or repo-root infra/ locally)
  docker compose up -d --build
  docker compose ps
  curl -fsS http://localhost:8080/health && curl -fsS http://localhost:9090/-/healthy
  ```
- **Live Demo Readiness (13 min total: 8 min demo + 5 min Q&A)**:
  - Keep a deterministic demo CLI/runner ready that showcases: (1) upstream DB/Redis fault vs downstream `webapp` symptom isolation, (2) `jellyfin` CPU starvation dynamically throttled without restarting `webapp`, (3) a bad deploy (`inject.py inject bad_deploy`, webapp on the v2 image) automatically rolled back where Docker restart policy fails, and (4) live onboarding of a newly spun-up `selfheal.managed=true` container.
