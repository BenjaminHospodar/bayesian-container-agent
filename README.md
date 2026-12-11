# Self-healing Docker testbed (COMP 3106)

Probabilistic root-cause diagnosis and utility-based remediation for a small
multi-container stack. Python code lives at the **repo root**; the **Docker
testbed** lives under `infra/`. On the course LXC the whole repo is deployed to
`/opt/selfheal`.

## Repository layout

```text
.
├── README.md
├── requirements.txt       # agent, simulator, experiments, pytest
├── infra/                 # Docker Compose stack (also the compose project root)
│   ├── docker-compose.yml
│   ├── .env.example       # copy to infra/.env on the host
│   ├── webapp/
│   ├── prometheus/
│   ├── grafana/
│   └── faults/
│       ├── inject.py      # fault injection + seeded episode runner
│       ├── collect.py     # Prometheus/logs → training CSVs
│       └── data/          # committed steps.csv / episodes.csv (gitignored on LXC regen)
├── agent/                 # BN diagnosis, MEU planner, live loop
├── simulator/             # fast replay simulator (same backend interface as live)
├── baselines/             # docker_restart, threshold_rules, random_policy
├── experiments/           # fit CPTs, LOFO, policy benchmarks, live_report
└── tests/
```

```
            ┌──────────── LXC (Docker host) ─────────────┐
  agent     │  /opt/selfheal  (.venv, runs/)            │
  (venv) ──▶│  /opt/selfheal/infra  (compose + faults)  │
            │                                            │
            │  webapp ──▶ postgres     jellyfin (low)    │
            │     └─────▶ redis                          │
            │  prometheus / grafana / exporters / loadgen  │
            └────────────────────────────────────────────┘
```

## 1. LXC prerequisites

Docker in an LXC needs nesting on the Proxmox host:

```bash
pct set <CTID> --features nesting=1,keyctl=1
pct reboot <CTID>
```

Optional second disk for the `disk_full` fault:

```bash
pct set <CTID> --mp0 local-lvm:2,mp=/srv/faultdisk
```

Then set `PGDATA_SOURCE=/srv/faultdisk/pgdata` in `infra/.env`.

## 2. Bring up the stack

Live host: `root@10.0.0.224`, repo at `/opt/selfheal`, compose in `infra/`.

```bash
cd /opt/selfheal/infra
cp .env.example .env    # set passwords, Jellyfin API key if needed
mkdir -p ../media
docker compose up -d --build
docker compose ps
```

| Service    | URL                |
|------------|--------------------|
| webapp     | http://LXC_IP:8080 |
| Jellyfin   | http://LXC_IP:8096 |
| Prometheus | http://LXC_IP:9090 |
| Grafana    | http://LXC_IP:3000 |

Grafana loads dashboards from `infra/grafana/dashboards/`. Regenerate the main
testbed dashboard with:

```bash
python3 infra/grafana/gen_dashboard.py infra/grafana/dashboards/selfheal-testbed.json
```

`loadgen` keeps steady traffic on the webapp (`LOADGEN_SLEEP` in `.env`).

## 3. Signals the agent uses

Containers are `selfheal-<service>-1`. Managed services carry `selfheal.managed`,
`selfheal.priority`, and `selfheal.depends_on` labels (see `infra/docker-compose.yml`).

- **Metrics:** Prometheus `/api/v1/query` (5s scrape), plus cAdvisor / exporters.
- **Logs:** Docker API `container.logs(since=...)`.
- **Actions:** restart, throttle, `redis-cli FLUSHALL`, compose redeploy with `WEBAPP_TAG=v1`, etc.

Run the agent **outside** the compose file (host `.venv` at `/opt/selfheal`) so
remediation never kills the Python process.

## 4. Fault injection (`infra/faults/inject.py`)

Run on the LXC as root, from the compose directory:

```bash
cd /opt/selfheal/infra
./faults/inject.py prepare
./faults/inject.py list
./faults/inject.py inject memory_leak -t webapp -p chunk_mb=32
./faults/inject.py status
./faults/inject.py revert
./faults/inject.py reset
```

| Fault | Idea | Typical fix |
|-------|------|-------------|
| `crash` / `hang` | kill or pause process | restart / unpause |
| `cpu_spike` / `memory_leak` | resource pressure | restart, throttle neighbour |
| `cache_full` | Redis at maxmemory | `FLUSHALL` |
| `net_delay` / `net_partition` | tc netem / disconnect nets | restart / reconnect |
| `bad_config` / `bad_deploy` | bad env or `webapp:v2` image | redeploy good config / `WEBAPP_TAG=v1` |
| `traffic_spike` / `jellyfin_stream` | legit load (`legit_load=1`) | protect, throttle jellyfin, often `noop` |

Seeded evaluation episodes:

```bash
./faults/inject.py run --seed 42 --episodes 30 --duration 120
./faults/inject.py run --slo-recovery --seed 42 --episodes 30   # legit load recovers on webapp SLO
```

Ground truth: `infra/faults/logs/episodes.jsonl`. `reset` rebuilds the webapp
`visits` table at the training baseline size (`VISITS_BASELINE_ROWS`).

Deploy rsync (GitHub Action) skips `infra/faults/data/`, logs, state, `.venv`, and `runs/`.

## 5. Training data (`infra/faults/collect.py`)

```bash
cd /opt/selfheal/infra
nohup ./faults/inject.py run --seed 100 --episodes 300 --duration 60 --warmup 40 \
      --hold --null-prob 0.15 > faults/logs/collect-run.out 2>&1 &

./faults/collect.py --report    # → faults/data/steps.csv, episodes.csv
```

Committed copies for offline work: `infra/faults/data/steps.csv` and
`episodes.csv`. Feature columns match live observation code in `agent/features.py`.

## 6. Agent, simulator, and experiments

From the **repo root** (`/opt/selfheal`):

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/pytest -q

.venv/bin/python -m experiments.fit_cpts
.venv/bin/python -m experiments.diagnosis_cv
.venv/bin/python -m experiments.lofo
.venv/bin/python -m experiments.run_policies --seeds 0 1 2 3 4
.venv/bin/python -m simulator.run --fault hang:postgres --audit runs/sim.jsonl
```

Summaries and figures: `experiments/results/<experiment>/`.

**Live control loop** (`RESTART_POLICY=no` on managed services):

```bash
cd /opt/selfheal
.venv/bin/python -m agent.loop --dry-run
.venv/bin/python -m agent.loop --audit runs/agent.jsonl
.venv/bin/python -m agent.loop --remote root@10.0.0.224 --dry-run   # from a laptop
```

Compose rollbacks use `infra/` as the working directory (`SELFHEAL_INFRA` overrides the path).

## 7. Live demo walkthrough

Grafana: **Self-Healing Testbed** on `http://10.0.0.224:3000`.

1. **Upstream fault** — `./faults/inject.py inject memory_leak -t postgres` (from `infra/`). Show webapp symptoms, posterior on postgres, fix without restarting webapp.
2. **Contention** — `jellyfin_stream` with `mode=transcode`; throttle jellyfin.
3. **Bad deploy** — `bad_deploy`; roll back with `WEBAPP_TAG=v1 docker compose up -d --no-deps webapp`.
4. **Legit load** (optional) — `traffic_spike`; policy should mostly wait.

Before starting: `RESTART_POLICY=no`, `./faults/inject.py reset`, `agent.loop --dry-run` then live.
Audit JSONL in `runs/`; timelines via `.venv/bin/python -m experiments.live_report`.