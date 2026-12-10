# How the self-healing testbed works (a beginner's guide)

This document explains everything built so far for the COMP 3106 final project, from the
ground up. It assumes you know some programming but not Docker, monitoring or fault injection.

**The project in one paragraph:** we're building an AI agent that watches a group of running
services, notices when something breaks, works out the *root cause* (not just the loudest
symptom), and picks the cheapest fix that's likely to work. To build and test that agent we
need three things: (1) a realistic system that can break, (2) a way to *see* what the system
is doing, and (3) a way to break it *on purpose* in controlled ways and record what happened.
That's what this testbed is. The agent itself hasn't been built yet. Everything here is the
environment it will live in, plus the training data it will learn from.

```
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ 1. THE SYSTEM        webapp, postgres, redis, jellyfin   (things that break)│
 │ 2. OBSERVABILITY     cAdvisor, exporters → Prometheus → Grafana  (seeing)  │
 │ 3. FAULT INJECTION   faults/inject.py                    (breaking it)     │
 │ 4. TRAINING DATA     faults/collect.py → CSV files       (learning from it)│
 │ 5. THE AGENT         (next step)  reads (2), fixes (1), trained on (4)     │
 └──────────────────────────────────────────────────────────────────────────┘
```

---

## Contents

1. [The building blocks: LXC, Docker, containers, Compose](#1-the-building-blocks)
2. [The services we run (the "system")](#2-the-services-the-system)
3. [Observability: how we see what's happening](#3-observability-how-we-see-whats-happening)
4. [Grafana dashboards](#4-grafana-dashboards)
5. [Fault injection: breaking things on purpose](#5-fault-injection-breaking-things-on-purpose)
6. [Scenario runs and ground truth](#6-scenario-runs-and-ground-truth)
7. [Turning runs into training data](#7-turning-runs-into-training-data)
8. [How this feeds the AI agent](#8-how-this-feeds-the-ai-agent)
9. [Bugs we hit and what they taught us](#9-bugs-we-hit-and-what-they-taught-us)
10. [File map and command cheat sheet](#10-file-map-and-command-cheat-sheet)
11. [Glossary](#11-glossary)

---

## 1. The building blocks

### The machine: an LXC container on Proxmox

There's a physical server running **Proxmox**, a *hypervisor*: software that splits one
machine into many isolated machines. One of those is an **LXC container** at `10.0.0.224`.
An LXC container behaves like its own small Linux computer (Debian 13 here) with its own
filesystem, users and network address, but it shares the physical server's Linux kernel, which
makes it much lighter than a full virtual machine.

Ours is **unprivileged** (its "root" user is mapped to an ordinary, powerless user on the real
server, a safety feature) and has **2 CPU cores and 4 GB of RAM**. Those limits come from
Proxmox, one level *above* the LXC, which is why some tools inside it see the real server's
12 cores and 32 GB instead (more on that in [section 9](#9-bugs-we-hit-and-what-they-taught-us)).

### Docker and containers

Inside the LXC we run **Docker**. Docker packages a program together with everything it needs
(libraries, config, runtime) into an **image**, and runs that image as a **container**.

- **Image** = a frozen template, like a class in programming. `postgres:17-alpine` is an image.
- **Container** = a running instance of an image, like an object. `selfheal-postgres-1` is a container.
- **Tag** = the version label after the colon (`:17-alpine`, `:v1`, `:v2`).

Each container is isolated: its own processes, filesystem and network address. Two Linux kernel
features make this work, and both matter later:

- **Namespaces** give each container its own view of processes and networking (container A
  can't see container B's processes).
- **cgroups** ("control groups") *limit and count* resources. When we say "the webapp may use
  at most 1 CPU and 512 MB", the kernel enforces that through the webapp's cgroup, and it
  keeps per-cgroup counters of CPU time and memory used. **cAdvisor reads exactly these
  counters** to report per-container usage.

So yes, it's containers inside a container: Docker containers running inside the LXC. That's
called *nesting*, and it's why the LXC needs `nesting=1` turned on in Proxmox.

### Docker Compose: the whole stack in one file

Starting 11 containers by hand with the right settings would be painful. **Docker Compose**
lets you describe them all in one YAML file, `infra/docker-compose.yml`, and manage them together:

```bash
cd /opt/selfheal/infra
docker compose up -d     # create/start everything described in the file (-d = in background)
docker compose ps        # list the containers and their status
docker compose down      # stop and remove the containers (data in volumes is kept)
```

For each **service** the file says which image to run, its environment variables, which
**networks** it joins, which **volumes** (persistent storage) it mounts, its resource limits,
and a **health check**. Compose names containers `<project>-<service>-1`, so the `webapp`
service becomes the container `selfheal-webapp-1`.

A few Compose ideas used throughout:

| Concept | What it means here |
|---|---|
| **Volume** | Storage that outlives the container. Postgres's database lives in the `pgdata` volume, so deleting and recreating the container doesn't lose data. |
| **Network** | A private virtual network. Containers on the same network can reach each other *by service name* (`postgres`, `redis`) thanks to Docker's built-in DNS. We have two: `app` and `monitoring`. |
| **Port mapping** | `8080:8000` means "port 8080 on the LXC forwards to port 8000 in the container", which is how you reach the webapp from your laptop. |
| **Health check** | A command Docker runs every few seconds (e.g. `pg_isready`) to mark a container `healthy` or `unhealthy`. |
| **Restart policy** | What Docker does when a container's process dies: `no` (leave it dead) or `unless-stopped` (restart it automatically). |
| **Labels** | Arbitrary key=value tags attached to a container. We use them to tell the agent about each service (section 2). |
| **`.env` file** | Variables Compose substitutes into the YAML, e.g. passwords and `RESTART_POLICY`. It's kept out of git because it holds secrets. |

---

## 2. The services (the "system")

These are the four **managed** services: the things the agent will watch and fix.

```
         users / loadgen
               │  HTTP :8080
               ▼
          ┌─────────┐   SQL    ┌──────────┐
          │ webapp  │────────▶ │ postgres │   database: stores data permanently
          │ (high)  │          │ (high)   │
          └────┬────┘          └──────────┘
               │ cache
               ▼
          ┌─────────┐                         ┌──────────┐
          │  redis  │  in-memory cache        │ jellyfin │  media server, independent,
          │ (high)  │                         │  (low)   │  "background" work
          └─────────┘                         └──────────┘
```

| Service | What it is | Why it's in the testbed |
|---|---|---|
| **webapp** | A tiny Python web server (FastAPI). Every request to `/` increments a counter in Redis and inserts a row in Postgres. | The user-facing service. It *depends on* Postgres and Redis, so their failures show up here as symptoms. That's the "trace the failure to its source" problem. |
| **postgres** | A real SQL database. | A dependency that can crash, hang, slow down or run out of disk. |
| **redis** | An in-memory key-value store used as a cache, limited to 128 MB. | A second dependency, with its own failure modes (full memory). |
| **jellyfin** | A self-hosted media server (like a personal Netflix). | A realistic **low-priority** "noisy neighbour". When it hogs CPU, the agent should throttle *it* to protect the high-priority webapp. |

The webapp also has a `/health` endpoint that just answers "ok" *without* touching Postgres or
Redis. That's deliberate: it's how most real health checks work, and it lets us show a case
where Docker says "healthy" while every real request fails (the `bad_config` fault).

### Resource limits

Every managed service has a CPU and memory cap in the Compose file (e.g. webapp: 1 CPU, 512 MB;
redis: 0.5 CPU, 192 MB; jellyfin: 2 CPUs, 1 GB). Limits make failures **reproducible**: a memory
leak always hits the same ceiling, and CPU starvation always looks the same. They're also what
the agent changes when it **throttles** a container (`docker update --cpus 0.5 selfheal-jellyfin-1`).

### Labels: describing the system to the agent

Each managed container carries labels the agent will read:

```yaml
labels:
  selfheal.managed: "true"           # watch me
  selfheal.priority: high            # protect me (jellyfin is "low": throttle me first)
  selfheal.depends_on: postgres,redis   # my dependencies → edges in the Bayesian network
```

Because the agent will *discover* services through these labels instead of a hard-coded list,
adding a new container with the right labels gets it monitored automatically. That's one
of the novelty points in the project proposal.

### Rollback via image tags

The webapp image is tagged `selfheal-webapp:v1`. A "release" with a bug is built as
`selfheal-webapp:v2`. Which one runs is set by `WEBAPP_TAG` (default `v1` in `.env`), so a
**rollback** is simply redeploying the previous tag: `docker compose up -d webapp`.

### loadgen: fake users

`loadgen` is a tiny container that requests the webapp's `/` about 5 times per second, forever.
Without traffic there would be no latency or error rate to measure: a broken webapp with no
users looks exactly like a healthy one with no users. The agent ignores it (it has no
`selfheal` labels).

---

## 3. Observability: how we see what's happening

"Observability" means being able to answer *what is the system doing right now, and what was it
doing 10 minutes ago?* We use the most common open-source stack for this.

### The core idea: metrics

A **metric** is a named number that changes over time, optionally with labels:

```
container_memory_working_set_bytes{name="selfheal-webapp-1"}  =  43,124,736
http_requests_total{path="/", status="200"}                    =  18,532
```

Many programs expose their metrics on a web page (usually `/metrics`) in a simple text
format. A **time series** is one metric+label combination recorded over time.

Two kinds matter:

- **Gauges** go up and down: memory in use, number of connections.
- **Counters** only go up: total requests served, total CPU-seconds used. You almost never care
  about a counter's raw value, only how fast it's growing. That's what `rate()` computes.

### Who produces the metrics

| Component | What it measures | How |
|---|---|---|
| **cAdvisor** | Every container's CPU, memory, network, limits, and its labels | Reads the kernel's cgroup counters (section 1) |
| **webapp `/metrics`** | Requests by status code, and how long each one took (a *histogram*) | The app counts its own requests with the `prometheus_client` library |
| **postgres-exporter** | Database internals: connections, transactions, "is it up" (`pg_up`) | Logs into Postgres and runs status queries |
| **redis-exporter** | Redis memory, commands per second, cache hits/misses, `redis_up` | Runs Redis's `INFO` command |
| **node-exporter** | The LXC's disk and memory | Reads `/proc` and `/sys` |

An **exporter** is just a small translator: it speaks the service's own language (SQL, the Redis
protocol) on one side and serves Prometheus-format metrics on the other.

### Prometheus: the collector and database

**Prometheus** visits every one of those `/metrics` pages every **5 seconds** (a *scrape*) and
stores each value with a timestamp, keeping 15 days of history. This is a **pull** model:
the services don't send anything, Prometheus goes and gets it. If a scrape fails, Prometheus
records `up = 0` for that target, which is itself a useful signal ("I can't reach the webapp").

You ask Prometheus questions in **PromQL**, its query language. The patterns we use most:

```promql
# CPU cores the webapp is using (rate of a CPU-seconds counter, averaged over 30 s)
rate(container_cpu_usage_seconds_total{name="selfheal-webapp-1"}[30s])

# ... as a fraction of its 1-CPU limit: divide usage by the limit
rate(container_cpu_usage_seconds_total[30s]) / (container_spec_cpu_quota / container_spec_cpu_period)

# fraction of requests that failed with a 5xx error
sum(rate(http_requests_total{status=~"5.."}[1m])) / sum(rate(http_requests_total[1m]))

# 95th-percentile latency: "95% of requests were faster than this"
histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket[1m])))
```

`[30s]` means "look at the last 30 seconds of samples". `sum by (x)` groups series by a label.
`{label="value"}` filters. That's most of PromQL.

**The agent will ask Prometheus the same kinds of questions** through its HTTP API
(`http://10.0.0.224:9090/api/v1/query?query=...`). Prometheus is the agent's eyes.

### Why the 5-second detail matters

The project measures **MTTR** (mean time to recovery). If data only arrived every 30 s, a
recovery couldn't be timed more precisely than ±30 s, and the agent couldn't react faster than
that either. So everything is tuned for 5 s: the scrape interval, cAdvisor's sampling, and the
30 s windows used in queries. (Getting cAdvisor to actually deliver a fresh value every 5 s
took some fixing; see [section 9](#9-bugs-we-hit-and-what-they-taught-us).)

---

## 4. Grafana dashboards

**Grafana** is the visual layer. It stores **no data of its own**. Each chart (a *panel*) holds
a PromQL query, and every 5 seconds Grafana sends those queries to Prometheus and draws the
answers. Open it at `http://10.0.0.224:3000` (user `admin`, password in `/opt/selfheal/infra/.env`).

The dashboards are **provisioned**: defined as JSON files in `infra/grafana/dashboards/` that Grafana
loads on startup. That means they live in git and come back on any fresh deploy. (If you change
a dashboard in the browser, export its JSON back into that folder or the change is lost on the
next rebuild.) The main dashboard's JSON is generated by `infra/grafana/gen_dashboard.py`.

### "Self-Healing Testbed" (the main one)

It's laid out top-to-bottom the same way the agent reasons: *is something wrong? → what do
users feel? → which container? → is it really a dependency? → is it the whole machine?*

| Row | Shows | Example of what you'd spot |
|---|---|---|
| **Overview** | Green/red UP tiles per service, requests/s, error %, p95 latency, restarts in the last hour | "Postgres is DOWN" at a glance |
| **Webapp symptoms** | Latency percentiles, requests split by status code, 5xx ratio | A bad deploy (errors jump to ~30%) |
| **Containers vs limits** | CPU and memory as **% of each container's limit**, plus raw values and network | CPU stuck at 100% = starvation; memory sloping upward = a leak heading for an OOM kill |
| **Dependencies** | Postgres connections and transactions; Redis memory vs its max, hit ratio | Proving a webapp error actually comes from Redis being full |
| **Host (LXC)** | Whole-LXC CPU (of 2 cores), memory (of 4 GiB), disk | The whole box is saturated |

Two kinds of markers are drawn across all charts:
- **Red lines** = a container (re)started.
- **Orange shaded regions** = a fault was injected, from injection until it was reverted. The
  fault injector writes these into Grafana automatically, so you can see cause and effect.

### "Node Exporter Full"

A popular community dashboard with deep OS-level detail for one machine (CPU modes, disk I/O,
filesystems, network interfaces). Useful for digging, not for day-to-day use. Caveat: inside an
LXC it reports the *Proxmox server's* totals (12 cores, 32 GB), not the LXC's limits.

---

## 5. Fault injection: breaking things on purpose

To train and test a self-healing agent you need failures, lots of them, of known types, on
demand. Waiting for real failures would take years and you'd never be sure what actually went
wrong. **Fault injection** means deliberately causing a specific failure so you know the true
cause for certain.

Everything lives in one script, `faults/inject.py`, run as root on the LXC. It uses only
Python's standard library and drives Docker through the `docker` command.

```bash
cd /opt/selfheal
./faults/inject.py list                              # the fault catalog
./faults/inject.py inject memory_leak -t webapp      # start a fault on a target
./faults/inject.py status                            # is it still in effect? is the webapp OK?
./faults/inject.py revert                            # undo all active faults
./faults/inject.py reset                             # force everything back to normal
```

### The fault catalog, and how each one works

Each fault has three operations: **inject** (cause it), **revert** (undo it), and **active**
(check whether it's still in effect, which is used to detect when the agent fixed it).

| Fault | What it simulates | How it's done | What you'd observe |
|---|---|---|---|
| `crash` | The program dies unexpectedly | Send `SIGKILL` to the container's main process from the LXC | Container gone, `up=0`, connection refused |
| `hang` | A frozen process (deadlock, stuck I/O) | `docker pause` freezes every process in the container | Requests time out; CPU drops to 0; no crash, so restart policies don't notice |
| `cpu_spike` | A runaway computation | Start busy loops (`while :; do :; done`) **inside** the container | Target's CPU pinned at its limit; on Jellyfin, the whole LXC is starved |
| `memory_leak` | A program slowly eating memory | Inside the container, start a process holding N MB every few seconds | Memory % climbs steadily → eventually an OOM (out of memory) kill |
| `cache_full` | A cache that filled up and can't evict | Tell Redis `noeviction`, then fill it to its 128 MB max | Redis rejects writes → webapp 500s. A cheap fix (`FLUSHALL`) exists |
| `net_delay` | A slow or lossy network | Linux traffic control (`tc netem`) adds delay/jitter/loss on the target's network interface | Latency rises, some requests time out |
| `net_partition` | A network split | Disconnect the target from all its Docker networks | Container looks perfectly healthy, but nobody can reach it |
| `bad_config` | A misconfiguration | Redeploy the webapp with a wrong DB password or Redis hostname | Every request fails while `/health` and Docker's health check stay **green** |
| `bad_deploy` | A buggy new release | Roll out `selfheal-webapp:v2`, which has a bug baked in that fails ~30% of requests | Partial errors; the running image tag changed to `v2` |
| `traffic_spike` | A sudden burst of users | A temporary container firing ~20 parallel request loops | Requests/s and latency jump; nothing is "broken" |
| `jellyfin_stream` | People watching lectures in Jellyfin | A temporary container acting as 1–3 video players; with `transcode`, Jellyfin re-encodes each video live using ffmpeg | Jellyfin uses all the CPU it's allowed (the whole LXC), the webapp slows. The fix is to **throttle** Jellyfin, not restart it (that would cut off the viewers) |
| `disk_full` | A full disk | Fill a small dedicated disk with a big file | Postgres write errors. **Disabled** until a small extra disk is added in Proxmox |

Some design details worth understanding:

- **Hogs run *inside* the target.** If the CPU hog ran in a separate container, the kernel would
  charge the CPU to *that* container's cgroup, and cAdvisor would blame the wrong thing.
  Running it via `docker exec` inside the target means the load counts against the target's own
  limits, exactly like a real bug in that program.
- **Network faults use a "sidecar".** `tc` needs network-admin rights, which the real service
  containers don't have. So the injector starts a tiny helper container (`selfheal-faulttools`)
  that *shares the target's network namespace* (`--net container:<target>`) and has the right
  permission. It changes the target's network from the side, and removes the change when stopped.
- **Every fault cleans up after itself**, even if forgotten: hogs and sidecars have a time limit
  (TTL), and `reset` sweeps for anything left over: paused containers, disconnected networks,
  leftover hog processes, a v2 image still running, throttled CPU limits, a misconfigured Redis.
- **Everything is logged.** Each injection and revert is appended to
  `faults/logs/injections.jsonl` and drawn on the Grafana dashboard.

---

## 6. Scenario runs and ground truth

Injecting faults by hand is good for testing. For data and for evaluation we need *many*
episodes, run identically for every agent. That's the `run` command:

```bash
./faults/inject.py run --seed 200 --episodes 300 --duration 60 --warmup 40 --hold --null-prob 0.15
```

### What one episode looks like

```
 reset ──▶ warm-up (healthy) ──▶ INJECT fault(s) ──▶ watch every second ──▶ save logs ──▶ revert ──▶ cooldown
           40 s                  e.g. hang:postgres   up to 60 s                                    5 s
```

1. **reset** puts the whole stack back to a known-good state.
2. **warm-up**: a stretch of healthy time, which gives us "normal" data before each fault.
3. **inject** 1 fault (or 2 at once, 20% of the time, to create combinations), on a random target,
   with random parameters (e.g. a 100–800 ms network delay).
4. **watch**: every second it requests the webapp and records success and latency (a *probe*).
   It also checks each fault's "active" test. If every fault is no longer in effect *and* the
   webapp has answered healthily 5 times in a row, the episode counts as **recovered**, and
   the time from injection to that point is the **MTTR**.
5. **save logs** of each container (before reverting, because some faults replace the webapp
   container, and its logs would disappear with it).
6. **revert** anything still active, then **cooldown**.

### Seeds: making it fair and repeatable

All the random choices come from a random number generator started with a **seed**. The same
seed always produces the *same* sequence of episodes: same faults, same targets, same
parameters, same order. That's how we compare approaches fairly: the agent, Docker's restart
policy, a threshold script and random actions all face identical scenarios.

### Ground truth

Because *we* caused each fault, we know the true answer for every episode. That's called
**ground truth**. Each episode becomes one line in `faults/logs/episodes.jsonl`:

```json
{"episode": "seed200-...-ep003", "causes": ["net_partition:redis"],
 "t_start": 1795301234.5, "recovered_at": 1795301241.9, "mttr_s": 7.4,
 "timed_out": false, "downtime_s": 6.1, "samples": [{"t": ..., "ok": false, "lat": 0.012}, ...]}
```

`causes` is the label a diagnosis model should predict. `mttr_s` and `downtime_s` are the
scores an agent is judged on.

### Two kinds of runs

- **Collection runs (no agent):** `--hold` keeps every fault active for the full window, so the
  data shows the fault's symptoms clearly. `--null-prob 0.15` makes ~15% of episodes fault-free
  for extra "normal" examples. Nobody fixes anything, so every episode "times out", and that's
  expected. **This is the overnight run (seed 200, 300 episodes).**
- **Evaluation runs (later):** the same command without `--hold`, with the agent (or a baseline)
  running. Then MTTR and downtime measure how good the fixer is. For the Docker restart
  baseline: `RESTART_POLICY=unless-stopped ./faults/inject.py run --seed 42 ...`

---

## 7. Turning runs into training data

The episode log knows *what* broke and *when*. The model needs *what the system looked like*
at those moments. `faults/collect.py` joins the two:

```
 episodes.jsonl (labels + times) ─┐
 Prometheus history (metrics)  ───┼──▶ collect.py ──▶ data/steps.csv     (one row per 5 s)
 raw container logs            ───┘                   data/episodes.csv  (one row per episode)
```

For every episode it walks through time in **5-second steps**. At each step it computes the
**features** the agent would have seen at that moment, looking back over the previous
**30 seconds** (the *trailing window*), and attaches the label.

### The features (82 columns)

| Group | Examples | Plain meaning |
|---|---|---|
| Per container | `postgres_cpu_pct`, `webapp_mem_pct`, `redis_mem_slope_pm`, `jellyfin_cpu_throttled`, `postgres_running`, `webapp_restarts`, `postgres_net_rx_bps` | How hard each container is working, relative to its limits; is memory *growing*; is the kernel holding back its CPU; is it alive; did it restart; is network traffic flowing |
| Reachability | `postgres_reachable`, `redis_reachable`, `webapp_reachable` | Can the exporter/Prometheus actually talk to it? |
| User symptoms | `webapp_err_ratio`, `webapp_p95_s`, `webapp_req_rate` | What users experience |
| Dependency internals | `pg_connections`, `redis_used_vs_maxmemory`, `redis_rejected_rate` | Inside the database and cache |
| Whole LXC | `lxc_cpu_cores`, `lxc_mem_pct`, `lxc_disk_pct` | Is the entire machine struggling? |
| Logs | `webapp_log_timeout`, `webapp_log_oom`, `webapp_log_conn_refused`, … | How many log lines in the window matched each error pattern |
| Probes | `probe_ok_ratio`, `probe_lat_mean_s` | The runner's own per-second checks |

An **empty cell** means the signal *disappeared*: a crashed container produces no metrics at all,
and a frozen webapp reports no latency. That absence is information ("I can't see Postgres
at all"), so it should be treated as its own value, not thrown away.

### Phases

Each row is tagged with a **phase**, so you can choose what to train on:

```
 time ──▶      warm-up            │ injection            fault in effect
               ─────────────────────┼──────────────────────────────────────────
 phase:        pre (label "none")   │ onset (window spans  │ fault (window fully
                                    │  the injection)      │  after injection)
```

- `pre`: healthy behaviour, labelled `none`.
- `onset`: the 30 s window covers both before and after the injection, i.e. the early-warning
  moment. Useful for testing how *quickly* a fault can be recognised.
- `fault`: clean symptoms of the fault.

### Checking the data: `--report`

`collect.py --report` prints, for every fault, which features moved the most compared with normal
(as a **z-score**: how many "normal wobbles" away from normal the value is; `new` means a
signal that's always zero when healthy suddenly appeared; `gone` means a signal disappeared).
From the pilot run:

```
hang:postgres            postgres_reachable gone, webapp_log_timeout new      ← frozen: requests time out
net_partition:postgres   postgres_reachable gone, postgres_net_rx_bps gone    ← unplugged: traffic vanishes
cpu_spike:postgres       postgres_cpu_throttled 0.86 (normal 0.006)           ← CPU starvation
traffic_spike:webapp     webapp_p95_s 2.26 s (normal 0.07 s), containers fine ← overload, not a fault
```

Notice `hang:postgres` and `net_partition:postgres` both make Postgres unreachable, which is the
same top-level symptom, but they differ in the details (timeouts vs. vanished network traffic).
Telling look-alike failures apart is exactly the job of the Bayesian network, and this shows
the data contains enough information to do it.

---

## 8. How this feeds the AI agent

The proposal's agent has two parts: **diagnose** (what's the root cause?) and **decide** (which
fix?). The data built so far feeds the first part.

### Diagnosis: a Bayesian network

A **Bayesian network** is a graph of random variables with arrows for "influences", where each
node stores a table of probabilities. For us:

```
   hidden causes            ┌─────────────┐    ┌────────────────┐
  (what we want to know)    │ postgres    │    │ redis          │   e.g. {ok, crashed, hung,
                            │ state       │    │ state          │         partitioned, cpu-starved}
                            └──────┬──────┘    └───────┬────────┘
                                   ▼                   ▼
   observed symptoms        postgres_reachable   redis_used_vs_maxmemory ...
  (what Prometheus shows)          └──────┬────────────┘
                                          ▼
                                 webapp_err_ratio, webapp_log_timeout ...
```

- The **arrows** come from the dependency graph (the `selfheal.depends_on` labels): problems in
  Postgres or Redis cause symptoms in the webapp.
- The **probability tables** come from the training data, by counting. For example:
  P(`webapp_log_timeout` = high | postgres = hung) = (fault rows labelled `hang:postgres` where
  timeouts were high) ÷ (all `hang:postgres` fault rows).
- At run time the agent plugs in the current symptoms, and the network computes the **probability of
  each root cause given what it sees** (Bayes' rule). It keeps updating as new 5-second data arrives.

To make counting possible, each feature is first **discretized** into a few states (e.g.
`cpu_pct ∈ {low, normal, high, missing}`). That's the next step to build.

### Deciding: maximum expected utility

Knowing "80% likely Redis is full, 15% Redis is hung" isn't enough. The agent must choose an
action. For each possible action (restart, roll back, flush cache, throttle, unpause…) it
estimates:

```
 expected utility(action) =  Σ over causes  P(cause | symptoms) × [ benefit if this action fixes that cause − cost of the action ]
```

A `FLUSHALL` is nearly free and fixes `cache_full`. A restart also fixes it but causes a few
seconds of downtime. With good probabilities the agent prefers the cheap, targeted fix. The
numbers "how often does action A fix cause C, and what does it cost" will come from
**action trials** (inject a fault, apply one fixed action, record the outcome), which is planned
but not built yet.

### Scale: the simulator

Real Docker produces ~30 episodes per hour. For thousands of training episodes, the proposal
adds a lightweight Python **simulator** that generates fake symptom traces. It's calibrated
from the real data (it samples symptoms from the distributions we actually measured) and
spreads failures along the dependency graph. Comparing "trained in the simulator, tested on
real Docker" is one of the planned evaluations.

### Validation plan (from the proposal)

- **Leave-one-fault-type-out**: train on every fault type except one (say, all except
  `net_partition`), test on the missing one. Because the network reasons from symptoms
  ("Postgres unreachable but its container is running"), it can partly handle faults it never saw.
  `episodes.csv` has a `fault_types` column to make these splits easy.
- **Agent vs. baselines** on identical seeds: Docker's restart policy, a threshold script and
  random actions, compared on MTTR, correct-root-cause rate, unnecessary actions and downtime.

---

## 9. Bugs we hit and what they taught us

These are worth knowing because several are good material for the report (they show *why*
naive monitoring and naive self-healing fall short).

| Problem | Cause | Fix | Lesson |
|---|---|---|---|
| cAdvisor showed **no per-container metrics** | The cAdvisor version first used couldn't read Docker 29's newer image storage (the "containerd snapshotter"), and it failed silently | Upgraded cAdvisor to v0.57.0 | Check the data, not just that the tool is "up" |
| Inside the LXC, node-exporter reported **12 cores / 32 GB** | LXC limits are set by Proxmox one level up and are invisible inside | Use cAdvisor's root cgroup for LXC CPU/memory, with fixed 2-core / 4 GiB lines | Containers can't always see their own limits |
| cAdvisor data only every **~10 s** despite 5 s scrapes | cAdvisor slows its sampling when idle and adds up to 100% random jitter | `--allow_dynamic_housekeeping=false`, 2 s interval, Prometheus uses its own scrape timestamps | Sampling rate limits how fast an agent can react |
| The `docker kill` "crash" was **never restarted** by Docker | Docker treats `docker kill` as a *manual* stop, which disables the restart policy | Kill the main process from the LXC instead: a genuine crash (exit 137) | Make injected faults look like real ones, or the baselines are unfair |
| Partitioning Redis **had no effect** | Redis and the webapp also share the monitoring network, and Docker DNS found Redis there | Disconnect the target from *every* network | Real systems have hidden alternative paths |
| `reset` **crashed** after a long Redis pause | Redis read "unhealthy" for a few checks afterwards, and Compose refused to start dependents | Bring services up one at a time without dependency waits | Recovery logic must tolerate lingering bad state |
| The memory leak **didn't leak** on Alpine containers | Their shell (busybox) replaces itself with the last command in a script, which freed the memory | Add a trailing `; true` so the shell stays alive | Test faults on *every* target. It worked on the webapp, which hid the bug |
| Two features **overwrote each other** | `redis_mem_pct` meant both "container memory" and "Redis's own memory" | Renamed one to `redis_used_vs_maxmemory` | — |
| A fault where Docker says **healthy but everything fails** | `/health` doesn't check dependencies | *Kept on purpose* as the `bad_config` fault | Binary health checks miss real failures. Supports the project's main argument |

---

## 10. File map and command cheat sheet

### Where things live

Code is deployed to `/opt/selfheal/` on the LXC. Compose runs from `infra/`.
Importable Python packages live under `src/`; fault tooling and demo scripts stay at the repo root.

```
bayesian-container-agent/       (= /opt/selfheal on the LXC)
├── README.md                   setup + reference
├── HOW-IT-WORKS.md             this file
├── infra/
│   ├── docker-compose.yml      the whole stack: 4 managed services + monitoring + loadgen
│   ├── .env.example            template for infra/.env (passwords, RESTART_POLICY, WEBAPP_TAG)
│   ├── webapp/                 the FastAPI app (app.py), its Dockerfile, requirements
│   ├── prometheus/prometheus.yml   what to scrape, every 5 s
│   └── grafana/
│       ├── provisioning/       auto-connects Prometheus + loads dashboards on startup
│       ├── dashboards/         the dashboard JSON files
│       └── gen_dashboard.py    generates the Self-Healing Testbed dashboard JSON
├── src/
│   ├── agent/, simulator/, baselines/
│   └── experiments/            (+ results/ committed summaries)
├── faults/
│   ├── inject.py               fault injector + scenario runner
│   ├── collect.py              episodes → training CSVs
│   ├── Dockerfile              helper image (tc + curl) for sidecar faults
│   ├── logs/                   (on the LXC) injections.jsonl, episodes.jsonl, raw/<episode>/*.log
│   └── data/                   steps.csv, episodes.csv (committed sample + LXC refreshes)
├── tests/                      pytest (pythonpath = src + .)
└── demo/                       live demo driver + narrative script
```

### Commands (run on the LXC)

```bash
# stack (compose project dir)
cd /opt/selfheal/infra
docker compose ps                         # what's running
docker compose up -d                      # start / apply changes
docker compose down                       # stop (keeps data); add -v to also wipe all data
docker compose logs -f webapp             # follow a service's logs

# faults (from repo root)
cd /opt/selfheal
./faults/inject.py list | inject <fault> -t <svc> | status | revert | reset

# data
./faults/inject.py run --seed 200 --episodes 300 --duration 60 --warmup 40 --hold --null-prob 0.15
./faults/collect.py --report

# overnight run progress / stop it
wc -l faults/logs/episodes.jsonl
pkill -f "^python3 ./faults/inject.py run"; ./faults/inject.py reset
```

### URLs

| What | URL |
|---|---|
| Webapp | http://10.0.0.224:8080 |
| Grafana | http://10.0.0.224:3000 |
| Prometheus | http://10.0.0.224:9090 |
| Jellyfin | http://10.0.0.224:8096 |

---

## 11. Glossary

| Term | Meaning |
|---|---|
| **cgroup** | Linux feature that limits and measures a group of processes' CPU/memory; one per container |
| **Counter / gauge** | Metric that only increases / metric that goes up and down |
| **Discretize** | Turn a continuous number into a few categories (low/normal/high) |
| **Downtime** | Seconds during an episode when the webapp probe failed |
| **Episode** | One reset → inject → observe → revert cycle |
| **Exporter** | Small program that translates a service's stats into Prometheus metrics |
| **Ground truth** | The known-correct answer (here: which fault we injected) |
| **Health check** | Periodic command Docker runs to decide if a container is healthy |
| **Histogram / p95** | Latency stored in buckets; p95 = the latency 95% of requests beat |
| **MTTR** | Mean Time To Recovery: injection → system healthy again |
| **Namespace** | Linux feature giving a container its own isolated view (processes, network) |
| **OOM kill** | The kernel killing a process that exceeded its memory limit |
| **PromQL** | Prometheus's query language |
| **Provisioning** | Configuring Grafana from files instead of clicking in the UI |
| **Restart policy** | Whether Docker automatically restarts a dead container |
| **Scrape** | Prometheus fetching a `/metrics` page |
| **Seed** | Starting value for the random generator; same seed → same scenarios |
| **Sidecar** | Helper container attached to another container (e.g. sharing its network) |
| **Throttling** | The kernel holding back a container's CPU because it hit its limit; also the agent *lowering* a limit on purpose |
| **Trailing window** | "The last 30 seconds" looking back from a given moment |
| **z-score** | How many standard deviations a value is from the normal average |
