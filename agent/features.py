"""Evidence features: which columns the BN uses, which service owns each, and live extraction.

Live features are computed with the *same* PromQL (`queries`) and log regexes (`LOG_PATTERNS`)
that faults/collect.py used to build faults/data/steps.csv, so training and live columns match.
"""

from __future__ import annotations

import json
import shlex
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from agent.paths import INFRA_ROOT, REPO_ROOT

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(INFRA_ROOT) not in sys.path:
    sys.path.insert(0, str(INFRA_ROOT))
from faults import collect  # noqa: E402  (infra/faults/collect.py; stdlib only)

WINDOW_S = 30      # trailing window used by collect.py (--window default)
STEP_S = 5         # tick length = Prometheus scrape interval

# Per-service feature types (column = f"{svc}_{type}").
SERVICE_FTYPES = [
    "running", "cpu_pct", "mem_pct", "mem_slope_pm", "net_tx_bps", "disk_read_bps",
    "log_timeout", "log_conn_refused", "log_error", "log_oom", "log_auth_failed",
    "log_dns_fail", "log_transcode", "log_http_5xx",
]
# Service-specific columns (owner from prefix; kept only if the owner is managed).
EXTRA_FEATURES = [
    "webapp_reachable", "postgres_reachable", "redis_reachable",
    "webapp_req_rate", "webapp_err_ratio", "webapp_p95_s",
    "pg_connections", "pg_xact_rate",
    "redis_used_vs_maxmemory", "redis_ops_rate", "redis_rejected_rate",
]
HOST_FEATURES = ["lxc_cpu_cores"]
# Feature types read as instant gauges (collect.queries). Every other feature is a rate, deriv or
# log count over the trailing WINDOW_S, so right after an action it still mostly describes the
# state *before* the action (see agent.loop.evidence_weights).
INSTANT_FTYPES = {"running", "mem_pct", "reachable", "connections", "used_vs_maxmemory"}
# Feature types that react to host-wide CPU contention, whoever causes it.
HOST_SENSITIVE_FTYPES = {"p95_s", "p50_s", "lxc_cpu_cores"}
PREFIX_ALIASES = {"pg": "postgres"}


def owner(feature: str, services: list[str]) -> tuple[str | None, str]:
    """-> (owning service or None for host-level, feature type)."""
    if feature in HOST_FEATURES or feature.startswith("lxc_"):
        return None, feature
    for s in sorted(services, key=len, reverse=True):
        if feature.startswith(s + "_"):
            return s, feature[len(s) + 1:]
    head, _, rest = feature.partition("_")
    if head in PREFIX_ALIASES and PREFIX_ALIASES[head] in services:
        return PREFIX_ALIASES[head], rest
    return None, feature


def feature_list(services: list[str]) -> list[str]:
    feats = [f"{s}_{t}" for s in sorted(services) for t in SERVICE_FTYPES]
    feats += [f for f in EXTRA_FEATURES if owner(f, services)[0] is not None]
    feats += HOST_FEATURES
    return feats


# ------------------------------------------------------------------------- live extraction
def _prom_instant(prom: str, q: str, timeout: float = 5.0) -> list[dict]:
    url = prom.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": q})
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = json.load(r)
    if body.get("status") != "success":
        raise RuntimeError(f"{q}: {body.get('error')}")
    return body["data"]["result"]


def prometheus_features(prom: str, window_s: int = WINDOW_S) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for name, q in collect.queries(f"{window_s}s").items():
        try:
            res = _prom_instant(prom, q)
        except Exception:
            continue                                   # stays missing, which is evidence too
        for series in res:
            svc = series["metric"].get(collect.S, "")
            feat = name.format(svc=svc) if "{svc}" in name else name
            try:
                v = float(series["value"][1])
            except (TypeError, ValueError, IndexError):
                continue
            out[feat] = None if v != v or v in (float("inf"), float("-inf")) else v
    return out


MARK = "@@selfheal-logs@@"
LOG_TAIL = 6000      # > the busiest 30 s seen in training (~4.1k error lines, cache_full)


def log_features(containers: dict[str, str], window_s: int = WINDOW_S, cli=None) -> dict[str, int]:
    """Count log lines matching each collect.LOG_PATTERNS regex over the trailing window.
    One shell round-trip for all containers (cheap even over ssh)."""
    from agent.dockercli import DockerCLI
    cli = cli or DockerCLI()
    # --tail reads from the end of the json log; --since alone scans the whole file (5.9 s vs
    # 43 ms on a 381 MB webapp log, and the scan itself showed up as host CPU contention).
    line = "; ".join(f"echo {MARK}{shlex.quote(svc)}; docker logs --since {int(window_s)}s --tail {LOG_TAIL} {shlex.quote(c)} 2>&1"
                     for svc, c in containers.items())
    text = cli.shell(line).stdout if containers else ""
    counts = {svc: {k: 0 for k in collect.LOG_PATTERNS} for svc in containers}
    cur = None
    for raw in text.splitlines():
        if raw.startswith(MARK):
            cur = raw[len(MARK):]
            continue
        if cur in counts:
            low = raw.lower()
            for k, rx in collect.LOG_RE.items():
                if rx.search(low):
                    counts[cur][k] += 1
    return {f"{svc}_log_{k}": v for svc, c in counts.items() for k, v in c.items()}
