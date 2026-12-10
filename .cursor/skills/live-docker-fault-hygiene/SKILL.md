---
name: live-docker-fault-hygiene
description: >-
  Safe live Docker / LXC fault-injection and experiment hygiene for the COMP
  3106 selfheal testbed. Use when running faults/inject.py, collect.py, live
  agent smoke tests, baseline RESTART_POLICY toggles, bad_deploy rollbacks,
  CPU throttling, demo prep, or cleaning the stack on 10.0.0.224 /opt/selfheal.
---

# Live Docker Fault & Experiment Hygiene

Canonical ops: [`AGENTS.md`](../../../AGENTS.md), [`CLAUDE.md`](../../../CLAUDE.md), [`README.md`](../../../README.md) §4–5. Never commit `.env` or `media/`.

## Where this runs

- Host: Proxmox Debian 13 LXC `root@10.0.0.224`
- Stack: `/opt/selfheal` (repo root); Compose project dir `/opt/selfheal/infra` (project name `selfheal`)
- Agent/simulator/pytest: host Python 3.12 `.venv` **outside** compose

## Hard rules

1. Only remediate `selfheal.managed=true` targets. Never touch prometheus, grafana, cadvisor, exporters, loadgen.
2. Default `RESTART_POLICY=no`. Set `unless-stopped` **only** for Baseline 1, then restore `no`.
3. After every fault/agent/baseline session: leave stack clean (`WEBAPP_TAG=v1`, limits restored, no active faults).
4. Never delete `faults/logs/`, `faults/data/`, or `faults/state/` on the LXC (training data).
5. Check for long collectors before disruptive ops: `pgrep -af 'inject\.py run'`.

## Pre-flight

```bash
cd /opt/selfheal
docker compose --project-directory infra -f infra/docker-compose.yml ps
curl -fsS http://localhost:8080/health
curl -fsS http://localhost:9090/-/healthy
./faults/inject.py status
```

If status shows leftovers → `./faults/inject.py reset` before starting.

## Fault injection cheatsheet

```bash
./faults/inject.py prepare                 # once: faulttools + webapp:v2
./faults/inject.py list
./faults/inject.py inject <fault> -t <svc> [-d SECONDS] [-p k=v]
./faults/inject.py revert                  # undo active
./faults/inject.py reset                   # force baseline (incl. unpause, v1, CPU limits)
./faults/inject.py status
```

Demo-critical faults:
| Goal | Command sketch |
|---|---|
| Upstream DB vs webapp symptom | `inject net_partition -t postgres` or `crash -t postgres` |
| Cache soft-fix | `inject cache_full -t redis` → agent should `FLUSHALL` |
| CPU contention | `inject jellyfin_stream` or `cpu_spike -t jellyfin` → throttle jellyfin |
| Bad deploy | `inject bad_deploy` → rollback `WEBAPP_TAG=v1 … --no-deps webapp` |
| Seeded eval | `inject.py run --seed 42 --episodes 30 --duration 120` |

## Training collection (teammate push)

```bash
# long-running — use nohup; don't kill without checking pgrep
nohup ./faults/inject.py run --seed 100 --episodes 300 --duration 60 \
  --warmup 40 --cooldown 5 --hold --null-prob 0.15 \
  > faults/logs/collect-run.out 2>&1 &
./faults/collect.py --report   # → faults/data/steps.csv, episodes.csv
```

CSV stays on LXC (gitignored). Copy schema notes / small fixtures into repo if needed; do not commit gigabyte logs.

## Baseline 1 toggle

```bash
cd /opt/selfheal/infra
RESTART_POLICY=unless-stopped docker compose up -d
# … run episodes …
RESTART_POLICY=no docker compose up -d
cd /opt/selfheal && ./faults/inject.py reset
```

## Post-run cleanup (mandatory)

```bash
cd /opt/selfheal
./faults/inject.py reset
./faults/inject.py status          # expect: no active faults, webapp probe OK
docker compose --project-directory infra -f infra/docker-compose.yml ps
# Confirm webapp image tag v1, jellyfin cpus restored, RESTART_POLICY=no
```

Notes:
- After `hang`, prefer `reset` (starts services one-by-one with `--no-deps`) over blind `compose up -d` for everything.
- Throttles from `docker update --cpus` are cleared by `reset`.
- `bad_deploy` / `bad_config` recreate webapp — logs may vanish; collector saves raw logs under `faults/logs/raw/` before revert.

## Demo window checklist (Dec 7–11)

- [ ] Stack healthy; Grafana Self-Healing Testbed up
- [ ] Deterministic demo runner ready (4 beats: upstream isolation, throttle, rollback, new-container onboard)
- [ ] Agent JSONL audit visible for Q&A
- [ ] Final `reset` + `status` before graders arrive
- [ ] No secrets in shell history pasted into chat/commits

## Out of scope
BN/MEU code → `bn-meu-agent`. Simulator → `cascading-fault-simulator`. LOFO math → `lofo-baseline-experiments`.
