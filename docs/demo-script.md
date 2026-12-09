# Live demo script (8 min demo + 5 min Q&A)

The demo is the agent fixing four live incidents on the LXC, one per AGENTS.md demo target. Every
step is one command from `demo/demo.sh`, run on the LXC from `/opt/selfheal`.

## Screen layout

| Pane | What | Command |
|---|---|---|
| A (largest, left) | Agent console: one line per 5 s tick, plus a `why:` line on every action | `demo/demo.sh agent` |
| B (small, bottom right) | Commands | `demo/demo.sh <step>` |
| C (browser, top right) | Grafana *Self-Healing Testbed*, last 15 min, refresh 5 s | `http://10.0.0.224:3000/d/selfheal-testbed` |

Terminal font at least 16 pt. Pane A shows lines like:

```text
[  52] top=['redis:hang', 0.93] -> restart_container:redis  gt=['hang:redis']
       why: restart_container on redis: EU=… (benefit … − cost … − disruption …); top belief redis:hang p=0.93
```

`gt=` is what was injected. The agent never reads it; it is printed only so the audience can check
the diagnosis.

## Before the demo

- [ ] Day before: full rehearsal of all four scenarios, timed (scenarios 2 and 4 have not been run live with these exact settings).
- [ ] 30 min before: `demo/demo.sh preflight` → no active faults, probe OK, all four services `restart=no`, webapp on `selfheal-webapp:v1`.
- [ ] 5 min before: `demo/demo.sh agent` in pane A. Wait at least 1 minute so its belief settles on `healthy` (`-> noop` every tick).
- [ ] Grafana open, time range "Last 15 minutes", 5 s refresh.

Between scenarios, wait about 40 s after a fix before the next injection. The agent's evidence
covers the last 30 s, so old symptoms linger, and it waits 30 s after any action. Talk during the gap.

## Script

### 0:00–1:00 Setup (1 min)

> "Four services run here: a webapp that depends on Postgres and Redis, and Jellyfin, a
> lower-priority media server. Our agent runs outside Docker so it can never kill itself. Every
> 5 seconds it reads Prometheus metrics and container logs, uses a Bayesian network to work out
> the most likely cause, and takes the action with the highest expected utility, including doing
> nothing. Right now everything is healthy, so it chooses noop every tick."

Point at the `selfheal.*` labels in `docker-compose.yml`: the agent learns the services and their
dependencies from these labels, not from code.

### 1:00–2:45 Scenario 1: symptom downstream, cause upstream (1 min 45 s)

`demo/demo.sh upstream` freezes Redis (`docker pause`).

- Grafana: the **webapp's** latency and errors spike. Redis still looks up.
- Pane A, within about 10 s: top belief `redis:hang`, then `restart_container:redis` (it unpauses first).

> "All the visible errors are on the webapp, and a threshold rule would restart the webapp. The
> network has an arrow from Redis's cause to the webapp's symptoms, so it blames the upstream
> service. Docker's restart policy can't help either: a paused container hasn't exited."

`demo/demo.sh status` shows `no longer in effect (fixed?)`, then `demo/demo.sh clear`.

Live record: hang on Redis fixed in 9–11 s (overnight rounds 2–3).

### 2:45–4:30 Scenario 2: legit load, throttle don't restart (1 min 45 s)

`demo/demo.sh stream` starts two viewers transcoding on Jellyfin. This is real usage, not a fault.

- Grafana: host CPU goes to about 2 cores, and webapp p95 latency rises.
- Pane A: `throttle_low_priority:jellyfin` with a `why:` line that includes the disruption cost of a restart.

> "Restarting Jellyfin would also free the CPU, but it would cut off the viewers, and the utility
> model charges for that. Throttling Jellyfin to half a CPU protects the high-priority webapp, and
> the viewers keep watching."

`demo/demo.sh clear` stops the stream. Within about a minute pane A shows `unthrottle:jellyfin`.
Let the audience see that line if time allows; otherwise move on.

### 4:30–6:00 Scenario 3: a bad deploy that restarts can't fix (1 min 30 s)

`demo/demo.sh deploy` rolls the webapp onto `selfheal-webapp:v2`, which fails about 30% of requests.

- Grafana: 5xx rate jumps; `/health` keeps returning 200.
- Pane A: top belief `webapp:deploy`, then `redeploy_known_good:webapp`. The `why:` line shows
  the redeploy is the best choice; the audit log shows a restart scoring negative.

> "A restart keeps the bad image, so Docker's restart policy fixed this 0 times out of 3 in our
> overnight runs. The agent redeploys the known-good version and recovered all 3 in about 10 s."

`demo/demo.sh status`, then `demo/demo.sh clear`.

### 6:00–7:30 Scenario 4: a new service, no retraining (1 min 30 s)

`demo/demo.sh onboard` starts `sessions`, a Redis container that exists only in
`demo/onboard.yml`. It has the labels `selfheal.managed=true` and `selfheal.priority=low`.

- Pane A, next tick: `topology changed: … sessions[low] … -> network rebuilt, no retraining`.

> "The agent has never seen this service and has no training data for it. It gives it a cause node
> and uses tables pooled by feature type, such as 'CPU of a service whose own cause is crash'."

After about 20 s, `demo/demo.sh kill-new` crashes it. Pane A: top belief `sessions:crash`, then
`restart_container:sessions`.

### 7:30–8:00 Wrap-up (30 s)

> "Every tick goes to a JSON log with the evidence, the beliefs, the utility of every action and
> the reason. Over three overnight rounds of the same 11 seeded faults, the agent recovered every
> real fault, in 19.3 seconds on average. The best baseline recovered 56%, and Docker's restart
> policy 22%."

After the demo, in pane B: `demo/demo.sh cleanup`.

## If something goes wrong

| Situation | What to do |
|---|---|
| No action within about 40 s | Read the `top=` line aloud. That shows what the agent believes, which is still the point. Then `demo/demo.sh clear` and move on. |
| A wrong action (e.g. restarts the webapp first) | Say it: the agent judges a fix 30 s later and stops trusting a failed action. Let it continue if time allows. |
| The stack is in a bad state | Stop the agent (Ctrl-C), `demo/demo.sh cleanup`, restart the agent, skip to the next scenario. |
| No network access to the LXC | Run the simulator on the laptop: `.venv/bin/python -m simulator.run --fault hang:redis`, and show the live timelines in `report/figures/`. |

## Q&A prep

| Likely question | Answer |
|---|---|
| Why a Bayesian network, not a neural network? | 340 labelled episodes is small; every decision can be explained by its posterior and utilities; new services slot in without retraining. |
| Where do the probabilities come from? | Counted from 340 real injected episodes (`faults/data/steps.csv`), Laplace-smoothed so nothing is ever impossible, and pooled by feature type for new services. |
| What about a fault it has never seen? | Leave-one-fault-type-out: it noticed 98–100% of held-out real faults and fixed 8 of 9 types in the simulator. Weak spot: bad_config at 37.5%, because the 30 s cooldown blocks the right fix after a wrong first guess (report §8.1). |
| Why wait 30 s between actions? | The evidence covers the last 30 s, so symptoms linger after a fix. Acting inside that window chased stale symptoms in the first live run. |
| How close is the simulator to reality? | Agent MTTR was 18.7 s in the simulator and 19.3 s live. |
| Does it ever act when nothing is wrong? | Yes: 11 actions in 3 overnight rounds of healthy warm-up (3.7 per round). 3 were unthrottling Jellyfin after the previous episode; 4 were restarts or redeploys. Reducing these is future work. |
| What stops it from breaking monitoring? | It only acts on `selfheal.managed=true` containers, and the actuator independently refuses anything named prometheus, grafana, cadvisor, exporter or loadgen. |
