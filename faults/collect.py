#!/usr/bin/env python3
"""Turn fault-injection episodes into labelled training data.

Reads faults/logs/episodes.jsonl (written by `inject.py run`) and, for every episode,
pulls the matching Prometheus metrics and the container logs saved by the runner. Writes:

  faults/data/steps.csv     one row every --step seconds: the features the agent would see
                            at that moment (trailing --window), plus the ground-truth label
  faults/data/episodes.csv  one row per episode: mean/max of each feature over the fault

    collect.py                 build both CSVs from every episode in the log
    collect.py --report        also print each cause's symptom signature vs. normal
    collect.py --prom URL      Prometheus to read from (default http://localhost:9090)

Phases (steps.csv `phase`), so trailing windows never mix states unless you want them to:
  pre    window lies entirely in the healthy warm-up      -> label "none"
  onset  window straddles the injection                   -> label = the cause (early detection)
  fault  window lies entirely after the injection         -> label = the cause
Steps whose window reaches back into the reset before warm-up are skipped.

Standard library only. Run on the LXC (the raw container logs live there).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

FAULTS_DIR = Path(__file__).resolve().parent
LOG_DIR = FAULTS_DIR / "logs"
OUT_DIR = FAULTS_DIR / "data"
SERVICES = ["webapp", "postgres", "redis", "jellyfin"]
S = "container_label_com_docker_compose_service"
M = 'container_label_selfheal_managed="true"'
LXC_MEM_BYTES = 4 * 2**30          # set by Proxmox, invisible from inside the LXC

# Log patterns, counted per service over the trailing window. Lower-cased match.
LOG_PATTERNS = {
    "conn_refused": r"connection refused|econnrefused",
    "timeout": r"timeout|timed out",
    "auth_failed": r"authentication failed|password authentication",
    "dns_fail": r"name or service not known|could not translate host|temporary failure in name resolution|name does not resolve|nodename nor servname",
    "oom": r"out of memory|\boom\b|cannot allocate memory|command not allowed when used memory",
    "disk_full": r"no space left on device|could not extend file|disk full",
    "http_5xx": r'" 5\d\d ',
    "transcode": r"ffmpeg|transcod",
    "error": r"\berror\b|exception|traceback|fatal|panic",
}
LOG_RE = {k: re.compile(v) for k, v in LOG_PATTERNS.items()}
LEGIT = {"traffic_spike", "jellyfin_stream"}   # for episodes logged before the `legit` field


def queries(w: str) -> dict[str, str]:
    """name -> PromQL. Names containing {svc} are per-service (grouped by the compose
    service label); the rest are single series."""
    lim_cpu = f"max by ({S}) (container_spec_cpu_quota{{{M}}} / container_spec_cpu_period{{{M}}})"
    lim_mem = f"max by ({S}) (container_spec_memory_limit_bytes{{{M}}})"
    req = f'sum(rate(http_requests_total{{path="/"}}[{w}]))'
    return {
        # ---- per container (cAdvisor)
        "{svc}_running": f"(time() - max by ({S}) (container_last_seen{{{M}}})) < bool 15",
        "{svc}_cpu_pct": f"sum by ({S}) (rate(container_cpu_usage_seconds_total{{{M}}}[{w}])) / on ({S}) {lim_cpu}",
        "{svc}_cpu_throttled": f"sum by ({S}) (rate(container_cpu_cfs_throttled_periods_total{{{M}}}[{w}]))"
                               f" / on ({S}) clamp_min(sum by ({S}) (rate(container_cpu_cfs_periods_total{{{M}}}[{w}])), 0.001)",
        "{svc}_mem_pct": f"max by ({S}) (container_memory_working_set_bytes{{{M}}}) / on ({S}) {lim_mem}",
        "{svc}_mem_slope_pm": f"60 * max by ({S}) (deriv(container_memory_working_set_bytes{{{M}}}[{w}])) / on ({S}) {lim_mem}",
        "{svc}_restarts": f"sum by ({S}) (changes(container_start_time_seconds{{{M}}}[60s]))",
        "{svc}_net_rx_bps": f"sum by ({S}) (rate(container_network_receive_bytes_total{{{M}}}[{w}]))",
        "{svc}_net_tx_bps": f"sum by ({S}) (rate(container_network_transmit_bytes_total{{{M}}}[{w}]))",
        "{svc}_disk_read_bps": f"sum by ({S}) (rate(container_fs_reads_bytes_total{{{M}}}[{w}]))",
        "{svc}_disk_write_bps": f"sum by ({S}) (rate(container_fs_writes_bytes_total{{{M}}}[{w}]))",
        # ---- reachability as seen by Prometheus / the exporters
        "webapp_reachable": 'up{job="webapp"}',
        "postgres_reachable": "pg_up",
        "redis_reachable": "redis_up",
        # ---- webapp symptoms
        "webapp_req_rate": req,
        "webapp_err_ratio": f'(sum(rate(http_requests_total{{path="/",status=~"5.."}}[{w}])) or vector(0)) / clamp_min({req}, 0.001)',
        "webapp_p50_s": f'histogram_quantile(0.5, sum by (le) (rate(http_request_duration_seconds_bucket{{path="/"}}[{w}])))',
        "webapp_p95_s": f'histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{path="/"}}[{w}])))',
        # ---- dependency internals
        "pg_connections": 'sum(pg_stat_database_numbackends{datname="app"})',
        "pg_xact_rate": f'sum(rate(pg_stat_database_xact_commit{{datname="app"}}[{w}]))',
        "redis_used_vs_maxmemory": "redis_memory_used_bytes / redis_config_maxmemory",  # != redis_mem_pct (container)
        "redis_ops_rate": f"rate(redis_commands_processed_total[{w}])",
        "redis_evicted_rate": f"rate(redis_evicted_keys_total[{w}])",
        "redis_rejected_rate": f'(sum(rate(redis_errors_total{{err="OOM"}}[{w}])) or vector(0))',
        # ---- the LXC as a whole
        "lxc_cpu_cores": f'rate(container_cpu_usage_seconds_total{{id="/"}}[{w}])',
        "lxc_mem_pct": f'container_memory_working_set_bytes{{id="/"}} / {LXC_MEM_BYTES}',
        "lxc_disk_pct": '1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}',
    }


def feature_names(w: str) -> list[str]:
    names = []
    for q in queries(w):
        names += [q.format(svc=s) for s in SERVICES] if "{svc}" in q else [q]
    names += [f"{s}_log_{k}" for s in SERVICES for k in LOG_PATTERNS]
    names += ["probe_ok_ratio", "probe_lat_mean_s"]
    return names


# ------------------------------------------------------------------------ prometheus
def query_range(prom: str, q: str, start: float, end: float, step: int) -> list[dict]:
    url = prom + "/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": q, "start": start, "end": end, "step": step})
    with urllib.request.urlopen(url, timeout=30) as r:
        body = json.load(r)
    if body["status"] != "success":
        raise RuntimeError(f"{q}: {body.get('error')}")
    return body["data"]["result"]


def metric_rows(prom: str, grid: list[float], window: int, step: int) -> dict[float, dict]:
    rows = {t: {} for t in grid}
    for name, q in queries(f"{window}s").items():
        for series in query_range(prom, q, grid[0], grid[-1], step):
            feat = name.format(svc=series["metric"].get(S, "")) if "{svc}" in name else name
            for t, v in series["values"]:
                t = float(t)
                if t in rows:
                    x = float(v)
                    rows[t][feat] = None if math.isnan(x) or math.isinf(x) else round(x, 5)
    # A container that vanished (crashed, not restarted) has no cAdvisor series at all:
    # that's "not running", not "unknown".
    for r in rows.values():
        for s in SERVICES:
            r.setdefault(f"{s}_running", 0.0)
            r.setdefault(f"{s}_restarts", 0.0)
    return rows


# ------------------------------------------------------------------------------ logs
def parse_ts(s: str) -> float | None:
    # Docker: 2026-11-26T19:00:40.123456789Z  (trim nanoseconds for fromisoformat)
    try:
        base, frac = s.rstrip("Z").split(".")
        return datetime.fromisoformat(base + "." + frac[:6] + "+00:00").timestamp()
    except ValueError:
        return None


def log_events(episode: str) -> dict[str, list[tuple[float, set[str]]]]:
    out = {}
    for s in SERVICES:
        p = LOG_DIR / "raw" / episode / f"{s}.log"
        ev = []
        if p.exists():
            # Stream: a dependency failure under traffic_spike logs a traceback per request,
            # which can make one webapp log 200 MB+.
            for line in open(p, errors="replace"):
                line = line.rstrip("\n")
                ts, _, msg = line.partition(" ")
                t = parse_ts(ts)
                if t is None:
                    continue
                low = msg.lower()
                hits = {k for k, rx in LOG_RE.items() if rx.search(low)}
                if hits:
                    ev.append((t, hits))
        out[s] = ev
    return out


def log_counts(events, t: float, window: int) -> dict[str, int]:
    row = {}
    for s, ev in events.items():
        counts = defaultdict(int)
        for te, hits in ev:
            if t - window < te <= t:
                for h in hits:
                    counts[h] += 1
        for k in LOG_PATTERNS:
            row[f"{s}_log_{k}"] = counts[k]
    return row


# --------------------------------------------------------------------------- episodes
def episode_rows(ep: dict, prom: str, window: int, step: int) -> list[dict]:
    t_warm = ep.get("t_warmup")
    t0 = ep["t_start"]
    samples = ep.get("samples") or []
    t_last = samples[-1]["t"] if samples else t0
    if t_warm is None:                       # episodes from before t_warmup was logged
        t_warm = t0 - 15
    first = math.ceil((t_warm + window) / step) * step
    first = min(first, math.ceil(t0 / step) * step)
    grid = [float(t) for t in range(int(first), int(t_last) + 1, step)]
    if len(grid) < 2:
        return []
    mrows = metric_rows(prom, grid, window, step)
    events = log_events(ep["episode"])
    causes = ep["causes"]
    faults = ep.get("faults", [])
    rows = []
    for t in grid:
        if t - window < t_warm:
            continue                         # window reaches into the reset
        phase = "pre" if t < t0 else ("onset" if t - window < t0 else "fault")
        label = "none" if phase == "pre" else "+".join(sorted(causes))
        win = [s for s in samples if t - window < s["t"] <= t]
        row = {
            "episode": ep["episode"], "seed": ep.get("seed"), "t": t,
            "t_since_inject": round(t - t0, 1), "phase": phase,
            "label": label,
            "fault_types": "none" if phase == "pre" else "+".join(sorted({c.split(":")[0] for c in causes})),
            "fault_targets": "none" if phase == "pre" else "+".join(sorted({c.split(":")[-1] for c in causes if ":" in c})) or "none",
            "n_faults": 0 if phase == "pre" else len(faults),
            # 1 = legitimate load (traffic_spike, jellyfin_stream): don't "fix" it destructively
            "legit_load": 0 if phase == "pre" else int(any(f.get("legit") or f.get("fault") in LEGIT for f in faults)),
            **mrows[t], **log_counts(events, t, window),
            "probe_ok_ratio": round(sum(s["ok"] for s in win) / len(win), 3) if win else None,
            "probe_lat_mean_s": round(statistics.fmean(s["lat"] for s in win), 4) if win else None,
        }
        rows.append(row)
    return rows


def summarise(ep_rows: list[dict], feats: list[str]) -> dict | None:
    fault = [r for r in ep_rows if r["phase"] == "fault"]
    if not fault:
        return None
    out = {k: fault[0][k] for k in ("episode", "seed", "label", "fault_types", "fault_targets", "n_faults", "legit_load")}
    out["n_steps"] = len(fault)
    for f in feats:
        vals = [r[f] for r in fault if r.get(f) is not None]
        out[f"{f}_mean"] = round(statistics.fmean(vals), 5) if vals else None
        out[f"{f}_max"] = round(max(vals), 5) if vals else None
    return out


def write_csv(path: Path, rows: list[dict], cols: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# ----------------------------------------------------------------------------- report
def report(steps: list[dict], feats: list[str]) -> None:
    """For each cause: the features that deviate most from normal ('none') behaviour,
    as a z-score against the normal distribution. A quick check that faults are
    distinguishable before you build the Bayesian network."""
    normal = [r for r in steps if r["label"] == "none"]
    if len(normal) < 5:
        print("report: need at least 5 normal ('pre' or null-episode) steps")
        return
    base = {}
    for f in feats:
        v = [r[f] for r in normal if r.get(f) is not None]
        if len(v) >= 2:
            base[f] = (statistics.fmean(v), statistics.pstdev(v))
    by_label = defaultdict(list)
    for r in steps:
        if r["phase"] == "fault" and r["label"] != "none":
            by_label[r["label"]].append(r)
    print(f"\nnormal steps: {len(normal)}")
    for label, rows in sorted(by_label.items()):
        scores = []
        for f, (mu, sd) in base.items():
            v = [r[f] for r in rows if r.get(f) is not None]
            if not v:
                scores.append((float("inf"), f, "missing", mu))   # signal vanished entirely
                continue
            m = statistics.fmean(v)
            if sd < 1e-9:                       # never varies when healthy (e.g. error logs = 0)
                z = 1e6 if abs(m - mu) > 1e-6 else 0.0
            else:
                z = (m - mu) / sd
            scores.append((abs(z), f, round(m, 4), round(mu, 4)))
        scores.sort(reverse=True)
        print(f"\n{label}  ({len(rows)} fault steps)")
        for z, f, m, mu in scores[:6]:
            zs = "  gone" if z == float("inf") else ("   new" if z == 1e6 else f"{z:6.1f}")
            print(f"   z={zs}  {f:28} fault={m}  normal={mu}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prom", default="http://localhost:9090")
    ap.add_argument("--window", type=int, default=30, help="trailing window in seconds (match the agent)")
    ap.add_argument("--step", type=int, default=5, help="seconds between rows (= scrape interval)")
    ap.add_argument("--episodes", type=Path, default=LOG_DIR / "episodes.jsonl")
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()

    eps = [json.loads(l) for l in a.episodes.read_text().splitlines() if l.strip()]
    feats = feature_names(f"{a.window}s")
    label_cols = ["episode", "seed", "t", "t_since_inject", "phase", "label",
                  "fault_types", "fault_targets", "n_faults", "legit_load"]
    steps, summaries = [], []
    for i, ep in enumerate(eps, 1):
        try:
            rows = episode_rows(ep, a.prom, a.window, a.step)
        except Exception as e:                     # e.g. data older than retention
            print(f"[{i}/{len(eps)}] {ep['episode']}: skipped ({e})", file=sys.stderr)
            continue
        steps += rows
        s = summarise(rows, feats)
        if s:
            summaries.append(s)
        print(f"[{i}/{len(eps)}] {ep['episode']}: {ep['causes']} -> {len(rows)} rows", file=sys.stderr)

    write_csv(a.out / "steps.csv", steps, label_cols + feats)
    sum_cols = ["episode", "seed", "label", "fault_types", "fault_targets", "n_faults", "legit_load", "n_steps"] + \
               [f"{f}_{k}" for f in feats for k in ("mean", "max")]
    write_csv(a.out / "episodes.csv", summaries, sum_cols)
    by_phase = defaultdict(int)
    for r in steps:
        by_phase[r["phase"]] += 1
    print(f"\nwrote {a.out / 'steps.csv'} ({len(steps)} rows, {len(feats)} features; {dict(by_phase)})")
    print(f"wrote {a.out / 'episodes.csv'} ({len(summaries)} episodes)")
    if a.report:
        report(steps, feats)


if __name__ == "__main__":
    main()
