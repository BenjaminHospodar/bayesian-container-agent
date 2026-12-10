# CLAUDE.md

@AGENTS.md

## Claude Code Operational Guide

### Repository & LXC Layout
- **GitHub Repository**: [`BenjaminHospodar/bayesian-container-agent`](https://github.com/BenjaminHospodar/bayesian-container-agent) (`main` branch). Compose testbed under `infra/`; importable packages under `src/` (`agent/`, `simulator/`, `baselines/`, `experiments/`); `faults/`, `demo/`, and `tests/` at the repo root — see AGENTS.md §2. No `apps/` folder (single custom service).
- **Live LXC Deployment (`root@10.0.0.224`)**: the repo is deployed at `/opt/selfheal`; Compose project directory is `/opt/selfheal/infra` (compose project name `selfheal`, so volumes are `selfheal_*`).
- **Python Environment**: Run the agent, simulator, and `pytest` from a host-side Python 3.12 `.venv` (`python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`) **outside** `infra/docker-compose.yml`. Packages resolve via editable install (or `PYTHONPATH=src:.`).
- **Secrets**: Never read, print, or commit `.env`. Reference `infra/.env.example` (or `/opt/selfheal/infra/.env.example`) when checking environment variable names.

### Standard Verification Loop
Before concluding any code change:
1. **Unit & fast simulator checks**:
   ```bash
   .venv/bin/pytest -q
   ```
2. **Testbed health & cleanup verification** (after any Docker, fault-injection, or live-agent run on the LXC):
   ```bash
   cd /opt/selfheal
   ./faults/inject.py reset     # reverts faults, removes fault sidecars, WEBAPP_TAG=v1, restores CPU/mem limits
   ./faults/inject.py status    # no active faults + webapp probe OK
   docker compose -f infra/docker-compose.yml --project-directory infra ps
   ```
   Always leave the live stack clean and unthrottled (`RESTART_POLICY=no`, webapp on `selfheal-webapp:v1`, limits as in `infra/docker-compose.yml`) after fault-injection tests. Don't run `docker compose up -d` for all services at once after a `hang`: start them one by one with `--no-deps` (which is what `reset` does).

### Fault injection & training data
- **`faults/inject.py`** is the only fault tool (stdlib Python, run as root on the LXC): `list`, `inject`, `status`, `revert`, `reset`, and seeded `run` episodes that write ground truth to `faults/logs/episodes.jsonl`. See `README.md` §4 and `HOW-IT-WORKS.md`.
- **`faults/collect.py`** turns episodes + Prometheus + saved container logs into `faults/data/steps.csv` / `episodes.csv` (README §5).
- `faults/logs/`, `faults/data/`, `faults/state/` exist only on the LXC (gitignored, excluded from the deploy rsync). Never delete them; check `pgrep -af 'inject\.py run'` before touching the stack, since collection runs take hours.
- A bad deploy is the `selfheal-webapp:v2` image (regression baked in at build time), not an env var; roll back with `(cd infra && WEBAPP_TAG=v1 docker compose up -d --no-deps webapp)`.
- Pushing to `main` redeploys the LXC via `.github/workflows/deploy-infra.yml` (self-hosted runner, user `ghrunner`, which must own `/opt/selfheal`), except pushes that only touch `src/experiments/results/` or `*.md`. The LaTeX report is in [`BenjaminHospodar/comp3106-report`](https://github.com/BenjaminHospodar/comp3106-report), not this repo.

### Implementation Priorities for Claude Code
- Keep simulator (`src/simulator/`) and live Docker (`src/agent/observers/`, `src/agent/actuators/`) behind a shared environment/adapter interface so the **exact same `BNDiagnosis` and `MEUPlanner` code** runs in thousands of offline episodes and on live containers (enabling clean sim-to-real evaluation).
- Always apply Laplace/Dirichlet smoothing to Bayesian Network CPTs so Leave-One-Fault-Type-Out (LOFO) evaluation handles zero-count symptom combinations gracefully instead of producing `NaN` or zero posteriors.
- Emit structured JSONL decision traces (`timestamp`, `evidence`, `posteriors`, `expected_utilities`, `chosen_action`, `ground_truth_fault`) on every step so quantitative metrics (MTTR, accuracy, unnecessary actions, downtime) and qualitative incident timeline plots are generated from the same run artifacts.
