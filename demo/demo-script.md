# Live demo script (8 min demo + 5 min Q&A)

The demo opens with a short project overview, then shows the agent fixing four live incidents on
the LXC, covering the four live demo scenarios. Every live step is one command from `demo/demo.sh`, run on
the LXC from `/opt/selfheal`. Rehearsed Dec 8, 2026; timings below are from that run.

## Screen layout

| Pane | What | Command |
|---|---|---|
| Overview (first 1 min 30 s) | One architecture slide, or the "At a glance" diagram in the design doc | — |
| A (largest, left) | Agent console: one line per 5 s tick, plus a `why:` line on every action | `demo/demo.sh agent` |
| B (small, bottom right) | Commands | `demo/demo.sh <step>` |
| C (browser, top right) | Grafana *Self-Healing Testbed*, last 15 min, refresh 5 s | `http://10.0.0.224:3000/d/selfheal-testbed` |

Terminal font at least 16 pt. Pane A shows lines like these (from the rehearsal):

```text
[  16] top=('redis:net_delay+webapp:deploy', 0.46) -> restart_container:redis  gt=['hang:redis']
       why: restart_container on redis: EU=4.25 (benefit 7.25 − cost 3.00 − disruption 0.00); …
```

`top=` is the single most likely explanation of everything the agent sees. It often names two
things at once, because one fault causes symptoms in several places, so read the **action** and
the `why:` line aloud rather than `top=`. `gt=` is what was injected; the agent never reads it,
it is printed only so the audience can check the result.

## Before the demo

- [ ] At least 15 min before: `demo/demo.sh preflight` → no active faults, probe OK, all four services `restart=no`, webapp on `selfheal-webapp:v1`. Not later: preflight rebuilds the database table, which keeps Postgres busy for a few minutes. In the first rehearsal that made scenario 1 take two extra, unnecessary actions.
- [ ] 3 min before: `demo/demo.sh agent` in pane A. Wait at least 1 minute so it settles on `healthy … -> noop`.
- [ ] Grafana open, time range "Last 15 minutes", 5 s refresh.
- [ ] Overview slide ready in another window.

Between scenarios, wait about 30–40 s after a fix before the next injection. The agent's evidence
covers the last 30 s, so old symptoms linger, and it waits 30 s after any action. Talk during the gap.

## Script

### 0:00–1:30 Project overview (1 min 30 s)

> **The problem.** "Self-hosted services break in ways that are hard to fix automatically. When a
> database freezes, the errors show up in the web app that uses it. A restart, the usual automatic
> fix, can't undo a bad release or a wrong setting. And some alarms aren't faults at all: people
> streaming video use a lot of CPU, and restarting the server would cut them off."
>
> **Our approach.** "We built an agent that does what an engineer on call would do. Every 5
> seconds it reads metrics from Prometheus and the containers' logs. A **Bayesian network**
> reasons backwards from those symptoms to the most likely cause, and it keeps its belief across
> ticks so one odd reading doesn't trigger anything. Then it picks the action with the **highest
> expected utility**: how likely the action is to fix each possible cause, times how much the
> service matters, minus what the action costs. Doing nothing is always an option."
>
> **The data.** "We wrote a fault injector with 12 fault types and ran 340 labelled episodes on
> this testbed. That gave about 4,800 five-second snapshots with 68 measurements each. The
> network's probabilities are counted from that real data and smoothed, so nothing is ever
> impossible."
>
> **The testbed.** "Four services on a Proxmox container: a web app that depends on Postgres and
> Redis, and Jellyfin, a lower-priority media server. The agent learns them and their
> dependencies from Docker labels, not from code, and it runs outside Docker so it can never
> restart itself."
>
> "We tested it in a simulator that replays real snapshots, and live overnight against three
> baselines. Here it is live."

### 1:30–3:00 Scenario 1: symptom downstream, cause upstream (1 min 30 s)

Switch to the panes. Pane A shows `healthy … -> noop`.

`demo/demo.sh upstream` freezes Redis (`docker pause`).

- Grafana: the **webapp's** latency and errors spike. Redis still looks up.
- Pane A, about 15 s later (rehearsal: 13 s): `restart_container:redis`. Restart unpauses it first.

> "All the visible errors are on the web app, and a simple rule would restart the web app. The
> network links Redis's cause to the web app's symptoms, so the restart goes to Redis. Docker's
> own restart policy can't help: a frozen container hasn't exited."

`demo/demo.sh status` shows `no longer in effect (fixed?)`, then `demo/demo.sh clear`.

### 3:00–4:30 Scenario 2: legit load, throttle don't restart (1 min 30 s)

`demo/demo.sh stream` starts two viewers transcoding video on Jellyfin. This is real use, not a fault.

- Grafana: host CPU climbs toward 2 cores; webapp p95 latency rises.
- Pane A, about 10 s later: top belief `jellyfin:transcode`, then `throttle_low_priority:jellyfin`.

> "Restarting Jellyfin would also free the CPU, but it would cut the viewers off, and the utility
> model charges for that. Throttling Jellyfin to half a CPU protects the web app, and the viewers
> keep watching."

`demo/demo.sh clear` stops the stream. About 1 min later pane A shows `unthrottle:jellyfin`
(rehearsal: 65 s). Mention it during scenario 3 when it appears.

### 4:30–5:45 Scenario 3: a bad deploy that restarts can't fix (1 min 15 s)

`demo/demo.sh deploy` rolls the web app onto `selfheal-webapp:v2`, which fails 30% of requests.

- Grafana: 5xx rate jumps, while `/health` keeps returning 200.
- Pane A, about 10 s later: top belief `webapp:deploy` (rehearsal: p = 0.91), then `redeploy_known_good:webapp`.

> "A restart keeps the bad image. In our overnight runs, Docker's restart policy fixed this 0 times
> out of 3. The agent redeploys the known-good version; it recovered all 3 in about 10 seconds."

`demo/demo.sh status`, then `demo/demo.sh clear`.

### 5:45–7:30 Scenario 4: a service it has never seen (1 min 45 s)

`demo/demo.sh onboard` starts `sessions`, a new Redis container that exists only in
`demo/onboard.yml`, labelled `selfheal.managed=true` and `selfheal.priority=low`.

- Pane A, next tick: `topology changed: … sessions[low] … -> network rebuilt, no retraining`
  and `new, watching for 60 s to learn its normal range: sessions`.

> "The agent has no training data for this service. It adds a cause node for it and borrows
> probability tables learned across all services, by measurement type. It doesn't know what normal
> looks like for this container yet, so for one minute it only watches."

Talk through the minute (what borrowed tables mean, why not to act on a service you don't know yet).
Pane A: `learned what normal looks like for sessions; it is now managed`, then `healthy -> noop`.

`demo/demo.sh kill-new` crashes it. Pane A about 10 s later: top belief `sessions:crash`, then
`restart_container:sessions` (rehearsal: p = 0.81, one action).

If the minute runs long, crash it as soon as the `learned` line appears.

### 7:30–8:00 Wrap-up (30 s)

> "Every tick goes to a JSON log with the evidence, the beliefs, the utility of every action and
> the reason, and our figures and metrics are computed from those logs. Over three overnight
> rounds of the same 11 seeded faults, the agent recovered every real fault, in 19.3 seconds on
> average. The best baseline recovered 56%, and Docker's restart policy 22%."

After the demo, in pane B: `demo/demo.sh cleanup`. Stop the agent with Ctrl-C in pane A.

## If something goes wrong

| Situation | What to do |
|---|---|
| No action within about 40 s | Read the `top=` line aloud: it shows what the agent believes. Then `demo/demo.sh clear` and move on. |
| An extra action after a fix | Say what it is: the agent judges each fix 30 s later, and lingering symptoms can make a fix look failed. It is the trade-off we discuss in the report. |
| Scenario 4: no `watching for 60 s` line, or it restarts `sessions` before the crash | Present onboarding as detection only: point at the `topology changed … no retraining` line, explain that the agent needs a minute to learn a new service's normal range, and skip `kill-new`. |
| The stack is in a bad state | Ctrl-C the agent, `demo/demo.sh cleanup`, restart the agent, skip to the next scenario. |
| No network access to the LXC | Run the simulator on the laptop: `.venv/bin/python -m simulator.run --fault hang:redis`, and show the live timelines from the report repo (`BenjaminHospodar/comp3106-report`, `figures/`). |

## Rehearsal log (Dec 8, 2026)

| Scenario | Run 1 | Run 2 |
|---|---|---|
| 1. Freeze Redis | Fixed in about 13 s, then 2 unnecessary actions (Postgres restart, webapp redeploy); preflight had run 2 min earlier | Fixed in about 15 s, one action, back to healthy |
| 2. Jellyfin transcoding | Throttled about 10 s in, unthrottled 65 s after the stream stopped | — |
| 3. Bad deploy | Redeployed v1 about 10 s in, one action | — |
| 4. New service | Restarted the healthy new container, then never fixed the real crash | After the 60 s settling-in fix: no action while healthy, crash fixed about 10 s after `kill-new`, one action |

## Q&A prep

| Likely question | Answer |
|---|---|
| Why a Bayesian network, not a neural network? | 340 labelled episodes is small; every decision can be explained by its posterior and utilities; new services slot in without retraining. |
| Where do the probabilities come from? | Counted from 340 real injected episodes (`faults/data/steps.csv`), Laplace-smoothed so nothing is ever impossible, and pooled by measurement type for new services. |
| How does it handle a new service? | It adds a cause node, uses the pooled tables, and watches the service for 60 s to learn its normal range before it will act on it. Without that minute, an idle new container looked faulty and got restarted (found in rehearsal). |
| What about a fault it has never seen? | Leave-one-fault-type-out: it noticed 98–100% of held-out real faults and fixed 8 of 9 types in the simulator. Weak spot: bad_config at 37.5%, because the 30 s cooldown blocks the right fix after a wrong first guess (report §8.1). |
| Why wait 30 s between actions? | The evidence covers the last 30 s, so symptoms linger after a fix. Acting inside that window chased stale symptoms in the first live run. |
| How close is the simulator to reality? | Agent MTTR was 18.7 s in the simulator and 19.3 s live. |
| Does it ever act when nothing is wrong? | Yes: 11 actions in 3 overnight rounds of healthy warm-up (3.7 per round). 3 were unthrottling Jellyfin after the previous episode; 4 were restarts or redeploys. Reducing these is future work. |
| What stops it from breaking monitoring? | It only acts on `selfheal.managed=true` containers, and the actuator independently refuses anything named prometheus, grafana, cadvisor, exporter or loadgen. |
