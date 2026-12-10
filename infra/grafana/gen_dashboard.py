"""Generates infra/grafana/dashboards/selfheal-testbed.json (run once; output is committed)."""
import json
import sys

DS = {"type": "prometheus", "uid": "prometheus"}
M = 'container_label_selfheal_managed="true"'
SVC = "{{container_label_com_docker_compose_service}}"
panels, y, pid = [], 0, 0


def nid():
    global pid
    pid += 1
    return pid


def row(title):
    global y
    panels.append({"type": "row", "title": title, "id": nid(), "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
    y += 1


def ts(title, targets, x, w, h=8, unit="short", desc="", maxv=None, stack=False, thresholds=None):
    p = {
        "type": "timeseries", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": l}
                    for i, (e, l) in enumerate(targets)],
        "fieldConfig": {"defaults": {"unit": unit, "custom": {
            "lineWidth": 2, "fillOpacity": 10, "showPoints": "never",
            "stacking": {"mode": "normal" if stack else "none"},
            **({"thresholdsStyle": {"mode": "dashed"}} if thresholds else {})}}, "overrides": []},
        "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull", "max"]},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }
    if maxv is not None:
        p["fieldConfig"]["defaults"]["max"] = maxv
        p["fieldConfig"]["defaults"]["min"] = 0
    if thresholds:
        p["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": thresholds}
    panels.append(p)


def stat(title, expr, x, w=3, unit="short", steps=None, mappings=None, desc=""):
    panels.append({
        "type": "stat", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": 4, "w": w, "x": x, "y": y},
        "targets": [{"refId": "A", "datasource": DS, "expr": expr, "instant": True}],
        "fieldConfig": {"defaults": {
            "unit": unit, "mappings": mappings or [],
            "thresholds": {"mode": "absolute", "steps": steps or [{"color": "green", "value": None}]}},
            "overrides": []},
        "options": {"colorMode": "background", "graphMode": "none", "textMode": "value",
                    "reduceOptions": {"calcs": ["lastNotNull"]}},
    })


UPDOWN = [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                         "1": {"text": "UP", "color": "green"}}}]
RED_GREEN = [{"color": "red", "value": None}, {"color": "green", "value": 1}]

# ------------------------------------------------------------------ overview
row("Overview: is anything broken right now?")
for i, (name, expr) in enumerate([
    ("Webapp", 'up{job="webapp"}'),
    ("Postgres", "pg_up"),
    ("Redis", "redis_up"),
    ("Jellyfin", 'max(time() - container_last_seen{container_label_com_docker_compose_service="jellyfin"} < bool 15) or vector(0)'),
]):
    stat(name, expr, x=i * 3, mappings=UPDOWN, steps=RED_GREEN,
         desc="1 = Prometheus can scrape it / cAdvisor saw the container in the last 15s.")
stat("Requests/s", 'sum(rate(http_requests_total{path!="/health"}[1m]))', x=12, unit="reqps")
stat("Error rate", '(sum(rate(http_requests_total{status=~"5.."}[1m])) or vector(0)) / clamp_min(sum(rate(http_requests_total{path!="/health"}[1m])), 0.001)',
     x=15, unit="percentunit",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.01}, {"color": "red", "value": 0.05}])
stat("p95 latency", 'histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{path="/"}[1m])))',
     x=18, unit="s",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.25}, {"color": "red", "value": 1}])
stat("Restarts (1h)", f'sum(changes(container_start_time_seconds{{{M}}}[1h]))', x=21,
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}],
     desc="How many times managed containers (re)started in the last hour.")
y += 4

# ------------------------------------------------------------ user-facing
row("Webapp symptoms (what users feel)")
ts("Latency percentiles", [
    (f'histogram_quantile({q}, sum by (le) (rate(http_request_duration_seconds_bucket{{path="/"}}[1m])))', f"p{int(q*100)}")
    for q in (0.5, 0.95, 0.99)], x=0, w=8, unit="s")
ts("Requests/s by status", [('sum by (status) (rate(http_requests_total{path!="/health"}[1m]))', "{{status}}")],
   x=8, w=8, unit="reqps", stack=True)
ts("Error ratio (5xx / all)", [(
    '(sum(rate(http_requests_total{status=~"5.."}[1m])) or vector(0)) / clamp_min(sum(rate(http_requests_total{path!="/health"}[1m])), 0.001)',
    "5xx ratio")], x=16, w=8, unit="percentunit", maxv=1,
   thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 0.05}])
y += 8

# ------------------------------------------------------------- containers
row("Containers: resource usage vs. their limits")
ts("CPU % of limit", [(
    f'sum by (container_label_com_docker_compose_service) (rate(container_cpu_usage_seconds_total{{{M}}}[30s]))'
    f' / on (container_label_com_docker_compose_service) group_left max by (container_label_com_docker_compose_service)'
    f' (container_spec_cpu_quota{{{M}}} / container_spec_cpu_period{{{M}}})', SVC)],
   x=0, w=12, unit="percentunit", maxv=1,
   thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 0.9}],
   desc="100% = the container is pinned at its cpus: limit (CPU starvation). Throttling Jellyfin lowers its limit.")
ts("Memory % of limit", [(
    f'max by (container_label_com_docker_compose_service) (container_memory_working_set_bytes{{{M}}}'
    f' / container_spec_memory_limit_bytes{{{M}}})', SVC)],
   x=12, w=12, unit="percentunit", maxv=1,
   thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 0.9}],
   desc="Approaching 100% means the kernel will OOM-kill it. A steady upward slope = memory leak.")
y += 8
ts("CPU cores used", [(f'sum by (container_label_com_docker_compose_service) (rate(container_cpu_usage_seconds_total{{{M}}}[30s]))', SVC)],
   x=0, w=8, unit="short", stack=True)
ts("Memory (working set)", [(f'max by (container_label_com_docker_compose_service) (container_memory_working_set_bytes{{{M}}})', SVC)],
   x=8, w=8, unit="bytes", stack=True)
ts("Network rx / tx", [
    (f'sum by (container_label_com_docker_compose_service) (rate(container_network_receive_bytes_total{{{M}}}[30s]))', f"{SVC} rx"),
    (f'-sum by (container_label_com_docker_compose_service) (rate(container_network_transmit_bytes_total{{{M}}}[30s]))', f"{SVC} tx"),
], x=16, w=8, unit="Bps", desc="tx drawn below zero.")
y += 8

# ----------------------------------------------------------- dependencies
row("Dependencies: Postgres & Redis internals")
ts("Postgres connections", [('sum(pg_stat_database_numbackends{datname="app"})', "active backends")], x=0, w=6)
ts("Postgres transactions/s", [
    ('sum(rate(pg_stat_database_xact_commit{datname="app"}[1m]))', "commits"),
    ('sum(rate(pg_stat_database_xact_rollback{datname="app"}[1m]))', "rollbacks")], x=6, w=6, unit="ops")
ts("Redis memory vs maxmemory", [
    ("redis_memory_used_bytes", "used"), ("redis_config_maxmemory", "maxmemory")], x=12, w=6, unit="bytes")
ts("Redis ops/s & hit ratio", [
    ("rate(redis_commands_processed_total[1m])", "ops/s"),
    ("rate(redis_keyspace_hits_total[1m]) / clamp_min(rate(redis_keyspace_hits_total[1m]) + rate(redis_keyspace_misses_total[1m]), 0.001)", "hit ratio")],
   x=18, w=6)
y += 8

# ------------------------------------------------------------------- host
row("Host (the LXC itself)")
ts("LXC CPU cores used (limit 2)", [('rate(container_cpu_usage_seconds_total{id="/"}[30s])', "LXC total")],
   x=0, w=8, maxv=2, desc="From cAdvisor's root cgroup = the whole LXC. node-exporter would show the Proxmox host's 12 cores instead.")
ts("LXC memory (limit 4 GiB)", [('container_memory_working_set_bytes{id="/"}', "LXC working set"),
                  ("vector(4294967296)", "LXC limit")], x=8, w=8, unit="bytes",
   desc="cAdvisor root cgroup. The 4 GiB limit is set by Proxmox and invisible from inside, so it's a constant here.")
ts("Root disk used", [('1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}', "/")],
   x=16, w=8, unit="percentunit", maxv=1,
   thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 0.9}])
y += 8

dashboard = {
    "uid": "selfheal-testbed", "title": "Self-Healing Testbed", "tags": ["selfheal"],
    "timezone": "browser", "refresh": "5s", "time": {"from": "now-30m", "to": "now"},
    "schemaVersion": 39, "editable": True, "panels": panels,
    "annotations": {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
         "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
        {"name": "Container (re)starts", "datasource": DS, "enable": True, "iconColor": "red",
         "expr": f'changes(container_start_time_seconds{{{M}}}[15s]) > 0', "step": "15s",
         "titleFormat": "restart", "textFormat": SVC},
        # Written by faults/inject.py: shaded region from injection until revert.
        {"name": "Injected faults", "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True,
         "iconColor": "orange", "target": {"type": "tags", "tags": ["fault"], "matchAny": True, "limit": 100}},
    ]},
}
json.dump(dashboard, open(sys.argv[1], "w"), indent=2)
print(len(panels), "panels")
