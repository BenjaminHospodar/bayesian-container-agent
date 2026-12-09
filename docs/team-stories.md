# COMP 3106 — Who does what

**As of:** Mon Dec 7, 2026 (America/Toronto)  
Demo **Dec 7–11**; report **Dec 11**.  
Detail plan: [`docs/archive/implementation-plan.md`](archive/implementation-plan.md). Technical design + status: [`docs/agent-build-plan.md`](agent-build-plan.md).

---

## What we already have

- Docker stack is up (services, labels, Prometheus/Grafana).
- Labeled CSV episodes in `faults/data/` (`steps.csv`, `episodes.csv`).
- Fault inject + collect scripts work (`faults/inject.py`, `faults/collect.py`).

## What we’re building next

The agent from the proposal: watch metrics/logs, figure out which fault is happening, pick a fix (restart, throttle, rollback, etc.), and apply it.

One-line coverage: **bad deploy = software update case; stress = loadgen; contention = jellyfin throttle.**

---

## Ben — agent + simulator

Build the live agent and a simple fault simulator.

1. Scaffold `agent/`, `simulator/`, shared observe/act interface.
2. Simple cascading-fault simulator (same fault names as inject).
3. Live loop: read metrics/logs → update beliefs about the cause → pick the best fix → act; log each tick.
4. Demo polish with Shamoun (rollback, throttle, short script).

## Shamoun — learn from data + score results

Learn probabilities from the CSVs, write the three baselines, and score everything for the report.

1. Fit conditional probabilities (CPTs) from `faults/data/` (+ Ben’s sim dumps); export JSON the agent loads.
2. Three baselines: Docker restart policy, threshold rules, random policy.
3. Leave-one-fault-type-out (LOFO) scoring + confusion matrices; MTTR and related means±SD.
4. Figures/tables for the report; help with demo Q&A.

---

## Tiny checklist

1. Ben: scaffold packages.  
2. Ben: simulator; Shamoun: fit probabilities from CSV (in parallel).  
3. Ben: live detect → diagnose → fix loop.  
4. Shamoun: baselines.  
5. Both: scoring + figures.  
6. Both: demo + report.

**Handoff:** Ben gives Shamoun the JSON schema / sim dump format; Shamoun gives Ben the fitted probabilities so the live agent isn’t cold-start.
