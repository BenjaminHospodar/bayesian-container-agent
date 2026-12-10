# Bayesian Container Agent (`selfheal`)

COMP 3106 (Carleton, Fall 2026) — autonomous self-healing for a multi-container stack using
**Bayesian Network (BN) root-cause diagnosis** and **Maximum Expected Utility (MEU)** remediation.
Trained offline (simulator + fault traces), evaluated on a live Proxmox LXC Docker testbed.

| | |
|---|---|
| **Repo** | [`BenjaminHospodar/bayesian-container-agent`](https://github.com/BenjaminHospodar/bayesian-container-agent) |
| **Live host** | `root@10.0.0.224` → `/opt/selfheal` (Debian 13 LXC, 2 cores / 4 GB) |
| **Report** | [`BenjaminHospodar/comp3106-report`](https://github.com/BenjaminHospodar/comp3106-report) (separate repo) |
| **Team** | Benjamin Hospodar, Shamoun Yousuf |

```
            ┌──────────── LXC (Docker host) ─────────────┐
 agent ───▶ │ Docker API (/var/run/docker.sock)          │
   │        │                                            │
   │        │  webapp ──▶ postgres     jellyfin (low pri)│
   │        │     └─────▶ redis                          │
   │        │                                            │
   └──────▶ │  prometheus ◀── cadvisor, node-exporter,   │
  PromQL    │                 postgres/redis exporters,  │
            │                 webapp /metrics            │
            │  grafana (dashboards for the demo)         │
            └────────────────────────────────────────────┘
```

**Guardrails:** run the agent in a host `.venv` (never inside Compose); discover topology from
`selfheal.*` labels (no hardcoded service lists); never remediate observability/traffic containers
(`prometheus`, `grafana`, `cadvisor`, `*-exporter`, `loadgen`); keep `RESTART_POLICY=no` during
agent runs (use `unless-stopped` only for the Docker-restart baseline).

---

## Layout

```text
bayesian-container-agent/          # = /opt/selfheal on the LXC
├── infra/                         # Compose testbed (project directory)
│   ├── docker-compose.yml
│   ├── .env.example               # → infra/.env on the host
│   ├── webapp/                    # FastAPI (:8080→:8000); :v2 = bad deploy
│   ├── prometheus/                # 5s scrape
│   └── grafana/                   # provisioned Self-Healing Testbed dashboard
├── src/                           # importable packages (pip install -e ".[dev]")
│   ├── agent/                     # BN + MEU, discovery, observers, actuators
│   ├── simulator/
│   ├── baselines/                 # docker_restart, threshold_rules, random_policy
│   └── experiments/               # CV, LOFO, policies, plots; results/ summaries
├── faults/                        # inject.py + collect.py (+ LXC logs/data/state)
├── demo/                          # demo.sh + demo-script.md + onboard.yml
├── tests/                         # pytest (pythonpath = src + .)
├── pyproject.toml
└── requirements.txt
```

No `apps/` tree — one custom service lives under `infra/webapp/`.

---

## Install (host Python)

Python **3.12+**, outside Compose:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"   # packages resolve from src/
.venv/bin/pytest                    # unit + simulator checks
```

`requirements.txt` mirrors the same deps if you prefer a plain `pip install -r`.
`demo/demo.sh` also exports `PYTHONPATH=src:.` for the agent pane.

---

## Bring up the stack

Compose project directory is **`infra/`** (`/opt/selfheal/infra` on the LXC).

### LXC prerequisites (Proxmox)

```bash
pct set <CTID> --features nesting=1,keyctl=1
pct reboot <CTID>
```

Optional second disk for the `disk_full` fault:

```bash
pct set <CTID> --mp0 local-lvm:2,mp=/srv/faultdisk
# then PGDATA_SOURCE=/srv/faultdisk/pgdata in infra/.env
```

### Start

```bash
cd infra
cp .env.example .env    # passwords, RESTART_POLICY, WEBAPP_TAG, MEDIA_DIR
mkdir -p ../media
docker compose up -d --build
docker compose ps
```

| Service    | URL                    |
|------------|------------------------|
| webapp     | http://LXC_IP:8080     |
| Jellyfin   | http://LXC_IP:8096     |
| Prometheus | http://LXC_IP:9090     |
| Grafana    | http://LXC_IP:3000     |

Grafana dashboards load from `infra/grafana/dashboards/` (folder **Self-Healing**):

- **Self-Healing Testbed** — main dashboard; regenerate with
  `python3 infra/grafana/gen_dashboard.py infra/grafana/dashboards/selfheal-testbed.json`
- **Node Exporter Full** (grafana.com #1860) — inside the LXC, node-exporter sees the
  Proxmox host's cores/RAM, not the LXC limits

`loadgen` sends ~5 req/s to the webapp (`LOADGEN_SLEEP` in `infra/.env`).

Containers are named `selfheal-<service>-1`. Managed services carry
`selfheal.managed`, `selfheal.priority`, and optional `selfheal.depends_on` labels
(exported by cAdvisor for PromQL).

---

## Agent (BN + MEU)

Code under `src/agent/` (discovery, features, discretizer, BN forward filter, MEU planner,
live observers/actuators, control loop). Same diagnosis/planning code runs in `src/simulator/`
and on live Docker.

```bash
.venv/bin/python -m experiments.fit_cpts              # steps.csv → src/agent/artifacts/model.json
.venv/bin/python -m experiments.diagnosis_cv
.venv/bin/python -m experiments.lofo
.venv/bin/python -m experiments.run_policies --seeds 0 1 2 3 4
.venv/bin/python -m simulator.run --fault hang:postgres --audit runs/sim.jsonl
.venv/bin/python -m experiments.plots timeline runs/sim.jsonl --out timeline.png
```

Results land in `src/experiments/results/<experiment>/`.

**Live** (on the LXC, `RESTART_POLICY=no`):

```bash
.venv/bin/python -m agent.loop --dry-run              # decide + audit, never act
.venv/bin/python -m agent.loop                        # act; JSONL in runs/agent-<ts>.jsonl
.venv/bin/python -m agent.loop --remote root@10.0.0.224 --dry-run   # from a laptop
```

Each tick logs `evidence`, `posteriors`, `expected_utilities`, `chosen_action`, `rationale`,
and (for audit) `ground_truth_fault` from `faults/state`.

Actions only target `selfheal.managed=true` services:
`noop`, `flush_cache`, `throttle_low_priority` / `unthrottle`, `restart_container` (unpauses
`hang` first), `redeploy_known_good` (`WEBAPP_TAG=v1` via Compose), `reconnect_network`.

### What the agent observes / does

- **Metrics:** Prometheus `/api/v1/query` (CPU/mem % of limit, HTTP p50/p95, 5xx ratio,
  Postgres/Redis exporters, LXC usage) plus container logs via Docker.
- **Topology:** `selfheal.*` labels via the Docker API — new labelled containers onboard automatically.
- **Remediation examples:**
  - `docker restart selfheal-<svc>-1`
  - `docker update --cpus 0.5 selfheal-jellyfin-1`
  - `docker exec selfheal-redis-1 redis-cli FLUSHALL`
  - `(cd infra && WEBAPP_TAG=v1 docker compose up -d --no-deps webapp)`

---

## Live demo

On the LXC from `/opt/selfheal` (full narrative: `demo/demo-script.md`):

```bash
demo/demo.sh preflight   # clean stack, build webapp:v2, sanity checks
demo/demo.sh agent       # pane A: BN+MEU loop
demo/demo.sh upstream    # hang redis
demo/demo.sh stream      # jellyfin transcode contention
demo/demo.sh deploy      # bad_deploy (webapp:v2)
demo/demo.sh onboard     # new labelled service
demo/demo.sh kill-new    # crash that service
demo/demo.sh clear       # between scenarios
demo/demo.sh cleanup     # after the demo
```

Grafana: `http://10.0.0.224:3000/d/selfheal-testbed` (last 15 min, 5 s refresh).

---

## Deploy

Push to `main` runs [`.github/workflows/deploy-infra.yml`](.github/workflows/deploy-infra.yml)
on the LXC self-hosted runner (`ghrunner`): rsyncs the repo to `/opt/selfheal` (keeps
`infra/.env`, `media/`, `faults/{logs,data,state}/`, `.venv`, `runs/`), then
`cd /opt/selfheal/infra && docker compose up -d --build`.

Pushes that only touch `src/experiments/results/**` or `*.md` do **not** redeploy.
Deploy refuses if a fault/collection run is active. Markdown-only doc changes are safe mid-demo.

---

## Fault injection (`faults/inject.py`)

Stdlib Python, run as root on the LXC. Injections log to `faults/logs/injections.jsonl` and
appear on Grafana as orange regions.

```bash
cd /opt/selfheal
./faults/inject.py prepare                 # once: builds selfheal-faulttools + webapp:v2
./faults/inject.py list
./faults/inject.py inject memory_leak -t webapp -p chunk_mb=32
./faults/inject.py status
./faults/inject.py revert
./faults/inject.py reset                   # baseline: RESTART_POLICY=no, webapp:v1, limits restored
./faults/inject.py inject net_delay -t postgres -d 60
```

| Fault | How | Typical symptom | Fixed by |
|---|---|---|---|
| `crash` | SIGKILL main process from host | `up=0`, connection refused | start/restart |
| `hang` | `docker pause` | timeouts, CPU→0 | unpause / restart |
| `cpu_spike` | busy loops inside target | CPU at limit; jellyfin → LXC contention | kill hogs, restart, or throttle |
| `memory_leak` | holder processes +`chunk_mb` / `step_s` | mem % climbs → OOM | restart before OOM |
| `cache_full` | redis `noeviction` + fill maxmemory | webapp 500s | `FLUSHALL` or restart |
| `net_delay` | `tc netem` in target netns | latency ↑ | restart (clears qdisc) |
| `net_partition` | disconnect all networks | 500s, exporters down | reconnect / restart |
| `bad_config` | wrong DB password / redis host | 500s while Docker health stays green | redeploy good config |
| `bad_deploy` | roll out `selfheal-webapp:v2` | ~error_rate 500s | roll back to v1 |
| `traffic_spike` | concurrent curl sidecar | req/s ↑, latency ↑ | protect webapp (legit load) |
| `jellyfin_stream` | 1–3 viewers; `transcode` or `direct` | transcode saturates LXC | **throttle jellyfin** |
| `disk_full` | fill `/srv/faultdisk` | postgres write errors | free space |

`traffic_spike` and `jellyfin_stream` are **legitimate load** (`legit_load=1`): disruptive actions
score as harmful. `jellyfin_stream` needs `JELLYFIN_API_KEY` in `infra/.env`.

`reset` rebuilds the webapp `visits` table to `VISITS_BASELINE_ROWS` (1.8M) so latency matches
training. After a `hang`, start services one-by-one with `--no-deps` (what `reset` does) — do not
`docker compose up -d` all at once.

### Seeded episodes

```bash
./faults/inject.py run --seed 42 --episodes 30 --duration 120
RESTART_POLICY=unless-stopped ./faults/inject.py run --seed 42 --episodes 30
```

Each episode: `reset` → warm-up → inject (combo with `--combo-prob`) → probe until recovered or
timeout → revert. Ground truth goes to `faults/logs/episodes.jsonl`. Same seed → same scenarios
for every agent/baseline. `disk_full` is excluded unless named in `--faults`.

---

## Training data (`faults/collect.py`)

Collect with **no agent** so faults stay in effect, then pair episodes with Prometheus + logs:

```bash
nohup ./faults/inject.py run --seed 100 --episodes 300 --duration 60 --warmup 40 \
      --cooldown 5 --hold --null-prob 0.15 > faults/logs/collect-run.out 2>&1 &

./faults/collect.py --report      # → faults/data/steps.csv, faults/data/episodes.csv
```

- `--hold` keeps every episode the full duration; `--null-prob` adds healthy episodes;
  `--warmup 40` gives clean pre-fault rows (collector uses 30 s windows).
- Container logs are saved under `faults/logs/raw/<episode>/` before revert (`bad_config` /
  `bad_deploy` recreate the webapp and would otherwise lose logs).
- `faults/logs/`, `faults/data/`, `faults/state/` live on the LXC (gitignored; sample CSVs may be
  committed). Check `pgrep -af 'inject\.py run'` before touching the stack.

**`steps.csv`**: one row / 5 s with trailing-window features + label (`phase`: `pre` / `onset` /
`fault`). Empty cells mean a vanished signal — treat as `missing` when discretizing.

**`episodes.csv`**: per-episode `<feature>_mean` / `_max` over `fault` rows — handy for LOFO splits
(`fault_types`). `--report` prints per-cause z-scores vs healthy rows.

---

## Methods (short)

- **Diagnosis:** BN DAG from `selfheal.depends_on`; latent cause per managed service; sequential
  posteriors \(P(C \mid E_{1:t})\) from Prometheus + log features; CPTs with Laplace/Dirichlet
  smoothing from simulator + `faults/data`.
- **Remediation:** MEU over actions weighing \(P(\text{resolve} \mid c, a) \cdot V(\text{priority})\)
  against `Cost(a)` — prefer soft fixes (`noop`, `flush_cache`, throttle low-priority jellyfin)
  over restarts/rollbacks unless justified.
- **Validation:** LOFO accuracy + confusion matrices; seeded benchmarks vs three baselines;
  sim-to-real; MTTR, root-cause accuracy, unnecessary actions, downtime (mean ± std across seeds).
