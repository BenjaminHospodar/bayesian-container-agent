"""Dynamic topology from Docker labels (selfheal.managed / priority / depends_on).

No container names or edges are hard-coded: a newly started container labelled
selfheal.managed=true shows up on the next discovery pass.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from agent.dockercli import DockerCLI

# Never act on these, even if someone labels them managed by mistake.
PROTECTED_SUBSTRINGS = ("prometheus", "grafana", "cadvisor", "exporter", "loadgen")


@dataclass
class Service:
    name: str                       # compose service name
    container: str = ""             # container name (selfheal-<svc>-1)
    priority: str = "high"          # high | low
    depends_on: list[str] = field(default_factory=list)
    image: str = ""
    nano_cpus: int = 0              # CPU limit at first sight (restored by unthrottle)
    project: str = ""
    workdir: str = ""
    running: bool = True
    paused: bool = False


@dataclass
class Topology:
    services: dict[str, Service]

    @property
    def names(self) -> list[str]:
        return sorted(self.services)

    def priority(self, svc: str) -> str:
        s = self.services.get(svc)
        return s.priority if s else "low"

    def upstream(self, svc: str) -> list[str]:
        """Transitive dependencies of svc (direct first), restricted to managed services."""
        out, todo = [], list(self.services[svc].depends_on) if svc in self.services else []
        while todo:
            u = todo.pop(0)
            if u in self.services and u not in out and u != svc:
                out.append(u)
                todo += self.services[u].depends_on
        return out

    def dependents(self, svc: str) -> list[str]:
        return [s for s in self.services if svc in self.upstream(s)]

    def impacted_value_priority(self, svc: str) -> str:
        """Highest priority among svc and everything that depends on it."""
        pr = [self.priority(svc)] + [self.priority(d) for d in self.dependents(svc)]
        return "high" if "high" in pr else "low"

    def signature(self) -> tuple:
        return tuple((n, s.priority, tuple(s.depends_on)) for n, s in sorted(self.services.items()))


def is_protected(name: str) -> bool:
    n = name.lower()
    return any(p in n for p in PROTECTED_SUBSTRINGS)


def from_labels(entries: list[dict]) -> Topology:
    """entries: [{'name': svc, 'labels': {...}, ...optional Service fields}] -> Topology."""
    services = {}
    for e in entries:
        labels = e.get("labels", {})
        if str(labels.get("selfheal.managed", "")).lower() != "true":
            continue
        name = labels.get("com.docker.compose.service") or e["name"]
        if is_protected(name):
            continue
        deps = [d.strip() for d in labels.get("selfheal.depends_on", "").split(",") if d.strip()]
        services[name] = Service(
            name=name, container=e.get("container", f"selfheal-{name}-1"),
            priority=labels.get("selfheal.priority", "high").strip().lower() or "high",
            depends_on=deps, image=e.get("image", ""), nano_cpus=int(e.get("nano_cpus", 0) or 0),
            project=labels.get("com.docker.compose.project", ""),
            workdir=labels.get("com.docker.compose.project.working_dir", ""),
            running=e.get("running", True), paused=e.get("paused", False))
    for s in services.values():                      # drop edges to unmanaged services
        s.depends_on = [d for d in s.depends_on if d in services]
    return Topology(services)


def docker_entries(cli: DockerCLI | None = None) -> list[dict]:
    cli = cli or DockerCLI()
    # one round-trip: list managed containers and inspect them
    r = cli.shell("ids=$(docker ps -a -q --filter label=selfheal.managed=true); "
                  "[ -n \"$ids\" ] && docker inspect $ids || echo []")
    if r.returncode != 0:
        raise RuntimeError(f"docker discovery failed: {r.stderr.strip()[:300]}")
    info = json.loads(r.stdout or "[]")
    out = []
    for c in info:
        labels = c["Config"].get("Labels") or {}
        if labels.get("selfheal.fault") == "true":    # fault sidecars are never managed
            continue
        out.append({"name": labels.get("com.docker.compose.service", c["Name"].lstrip("/")),
                    "container": c["Name"].lstrip("/"), "labels": labels,
                    "image": c["Config"].get("Image", ""),
                    "nano_cpus": c["HostConfig"].get("NanoCpus", 0),
                    "running": c["State"].get("Running", False),
                    "paused": c["State"].get("Paused", False)})
    return out


def discover(cli: DockerCLI | None = None) -> Topology:
    return from_labels(docker_entries(cli))
