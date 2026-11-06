# Testbed infrastructure

One Docker Compose project (`selfheal`) running the managed services plus the
observability stack, inside the existing LXC container.

```
            ┌──────────── LXC (Docker host) ─────────────┐
 agent ───▶ │ Docker API (/var/run/docker.sock)          │
   │        │                                            │
   │        │  webapp ──▶ postgres     jellyfin (low pri)│
   │        │     └─────▶ redis                          │
   │        │                                            │
   └──────▶ │  prometheus ◀── cadvisor, node-exporter,   │
  PromQL    │                 postgres/redis exporters,  │
            │                 webapp /metrics            │
            │  grafana (dashboards for the demo)         │
            └────────────────────────────────────────────┘
```

## 1. LXC prerequisites (Proxmox)

Docker in an LXC needs nesting. On the Proxmox host:

```bash
pct set <CTID> --features nesting=1,keyctl=1
pct reboot <CTID>
```

cAdvisor reads cgroups. In an **unprivileged** LXC it usually works but some
metrics (disk I/O, `/dev/kmsg`) may be missing. If per-container CPU/mem show up
in Prometheus (`container_cpu_usage_seconds_total{name="selfheal-webapp-1"}`), you're fine.

Optional, for the **disk-full** fault: give the LXC a small second disk so filling
it can't take down the whole container:

```bash
pct set <CTID> --mp0 local-lvm:2,mp=/srv/faultdisk   # 2 GB
```

then set `PGDATA_SOURCE=/srv/faultdisk/pgdata` in `.env` and `docker compose up -d postgres`
(this starts Postgres with a fresh, empty database on that disk).
