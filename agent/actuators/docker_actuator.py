"""Safe remediation executors (Docker CLI + Compose). Only ever touches managed services.

Runs locally on the LXC (default) or from another machine with `remote="root@host"`:
docker and compose both run on the host through agent.dockercli (one multiplexed ssh connection).
"""

from __future__ import annotations

import json
import shlex
import subprocess

from agent.discovery import Topology, is_protected
from agent.dockercli import DockerCLI
from agent.paths import INFRA_ROOT

DEFAULT_WORKDIR = str(INFRA_ROOT)


class DockerActuator:
    def __init__(self, cli: DockerCLI | None = None, throttle_cpus: float = 0.5):
        self.cli = cli or DockerCLI()
        self.throttle_cpus = throttle_cpus
        self.original_cpus: dict[str, float] = {}

    # ------------------------------------------------------------------ helpers
    def _docker(self, *args: str) -> subprocess.CompletedProcess:
        return self.cli.run(*args)

    def _compose(self, workdir: str, *args: str) -> subprocess.CompletedProcess:
        """docker compose from the base file only, with .env defaults (WEBAPP_TAG unset)."""
        base = shlex.join(["docker", "compose", "-f", "docker-compose.yml", *args])
        return self.cli.shell(f"env -u WEBAPP_TAG -u BAD_DEPLOY {base}", cwd=workdir, timeout=120)

    def _state(self, cname: str) -> dict:
        r = self._docker("inspect", "-f", "{{json .State}}", cname)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}

    def remember_limits(self, topo: Topology):
        for s, svc in topo.services.items():
            if s not in self.original_cpus and svc.nano_cpus and abs(svc.nano_cpus / 1e9 - self.throttle_cpus) > 1e-6:
                self.original_cpus[s] = svc.nano_cpus / 1e9

    @staticmethod
    def _res(r: subprocess.CompletedProcess, what: str) -> dict:
        ok = r.returncode == 0
        return {"ok": ok, "detail": what if ok else f"{what} failed: {(r.stderr or r.stdout).strip()[:300]}"}

    # ------------------------------------------------------------------ actions
    def act(self, action: str, target: str | None, topo: Topology) -> dict:
        if action == "noop":
            return {"ok": True, "detail": "noop"}
        if target not in topo.services or is_protected(target):
            return {"ok": False, "detail": f"refused: {target!r} is not a managed service"}
        svc = topo.services[target]
        c = svc.container
        workdir = svc.workdir or DEFAULT_WORKDIR
        if action == "restart_container":
            st = self._state(c)
            if st.get("Paused"):                     # a hung (paused) container can't be restarted
                return self._res(self._docker("unpause", c), f"unpaused {c}")
            if not st.get("Running"):
                return self._res(self._docker("start", c), f"started {c}")
            return self._res(self._docker("restart", "-t", "10", c), f"restarted {c}")
        if action == "flush_cache":
            return self._res(self._docker("exec", c, "redis-cli", "FLUSHALL"), f"FLUSHALL on {c}")
        if action == "throttle_low_priority":
            if svc.priority != "low":
                return {"ok": False, "detail": f"refused: {target} is high priority"}
            return self._res(self._docker("update", "--cpus", str(self.throttle_cpus), c),
                             f"throttled {c} to {self.throttle_cpus} CPUs")
        if action == "unthrottle":
            cpus = self.original_cpus.get(target)
            if not cpus:
                return {"ok": False, "detail": f"no recorded CPU limit for {target}"}
            return self._res(self._docker("update", "--cpus", str(cpus), c), f"restored {c} to {cpus} CPUs")
        if action == "reconnect_network":
            return self._reconnect(target, c, workdir)
        if action == "redeploy_known_good":
            return self._res(self._compose(workdir, "up", "-d", "--no-deps", target),
                             f"redeployed {target} from docker-compose.yml + .env")
        return {"ok": False, "detail": f"unknown action {action}"}

    def _reconnect(self, svc: str, cname: str, workdir: str) -> dict:
        r = self._compose(workdir, "config", "--format", "json")
        if r.returncode != 0:
            return self._res(r, "compose config")
        cfg = json.loads(r.stdout)
        nets = cfg.get("services", {}).get(svc, {}).get("networks") or {"default": None}
        want = [cfg.get("networks", {}).get(n, {}).get("name") or f"{cfg.get('name', 'selfheal')}_{n}"
                for n in nets]
        have = json.loads(self._docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", cname).stdout or "{}")
        done = []
        for n in want:
            if n not in have:
                rr = self._docker("network", "connect", "--alias", svc, n, cname)
                if rr.returncode != 0:
                    return self._res(rr, f"network connect {n}")
                done.append(n)
        return {"ok": True, "detail": f"reconnected {cname} to {done}" if done else "already connected"}
