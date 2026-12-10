#!/usr/bin/env python3
"""Fault injector for the self-healing testbed.

Runs on the Docker host (the LXC) from the repo root; Compose lives under infra/.
Standard library only.

    inject.py prepare                      build helper images (faulttools, webapp:v2)
    inject.py list                         show the fault catalog
    inject.py inject FAULT [-t SVC] [-d SECONDS] [-p key=val ...]
    inject.py status                       active faults + whether each is still in effect
    inject.py revert [ID ...]              undo active faults (all if no ID)
    inject.py reset                        force the whole stack back to baseline
    inject.py run --seed N --episodes K    seeded scenario runner (ground-truth log)

Every injection is appended to faults/logs/injections.jsonl and drawn on the Grafana
dashboard as an annotation. `run` additionally writes one line per episode to
faults/logs/episodes.jsonl with the true cause(s), recovery time and downtime.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # /opt/selfheal
INFRA = ROOT / "infra"                                 # compose project dir
COMPOSE_FILE = INFRA / "docker-compose.yml"
FAULTS_DIR = ROOT / "faults"
STATE_FILE = FAULTS_DIR / "state" / "active.json"
LOG_DIR = FAULTS_DIR / "logs"
PROJECT = "selfheal"
TOOLS_IMAGE = "selfheal-faulttools:latest"
APP_NET = f"{PROJECT}_app"
MON_NET = f"{PROJECT}_monitoring"
WEBAPP_URL = os.environ.get("WEBAPP_URL", "http://localhost:8080/")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://localhost:3000")
FAULT_DISK = Path(os.environ.get("FAULT_DISK", "/srv/faultdisk"))
MANAGED = ["webapp", "postgres", "redis", "jellyfin"]
MARK = "/tmp/.selfheal_fault"                           # pid files inside containers


# --------------------------------------------------------------------------- helpers
def sh(cmd: list[str], check=True, capture=True, stdin: str | None = None, env=None,
       cwd: Path | None = None) -> str:
    r = subprocess.run(cmd, input=stdin, text=True, capture_output=capture, env=env,
                       cwd=str(cwd or ROOT))
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{(r.stderr or '').strip()}")
    return (r.stdout or "").strip()


def baseline_env() -> dict:
    """Env for compose calls that must use the .env defaults (e.g. WEBAPP_TAG=v1)."""
    env = dict(os.environ)
    for k in ("WEBAPP_TAG", "BAD_DEPLOY"):   # RESTART_POLICY stays: it picks the baseline
        env.pop(k, None)
    return env


def compose(*args: str, env=None, files: list[str | Path] | None = None) -> str:
    f: list[str] = []
    for x in files or [COMPOSE_FILE]:
        f += ["-f", str(x)]
    return sh(["docker", "compose", *f, *args], env=env or baseline_env(), cwd=INFRA)


def cname(svc: str) -> str:
    return f"{PROJECT}-{svc}-1"


def inspect(svc: str, fmt: str) -> str:
    return sh(["docker", "inspect", "-f", fmt, cname(svc)], check=False)


def started_at(svc: str) -> str:
    return inspect(svc, "{{.State.StartedAt}}")


def running(svc: str) -> bool:
    return inspect(svc, "{{.State.Running}}") == "true"


def dexec(svc: str, script: str, detach=False, check=True) -> str:
    """Run a /bin/sh script inside the service container."""
    if detach:
        # Write the script into the container, then start it detached.
        path = f"{MARK}_{uuid.uuid4().hex[:8]}.sh"
        sh(["docker", "exec", "-i", cname(svc), "sh", "-c", f"cat > {path}"], stdin=script)
        return sh(["docker", "exec", "-d", cname(svc), "sh", path], check=check)
    return sh(["docker", "exec", "-i", cname(svc), "sh", "-s"], stdin=script, check=check)


def env_file() -> dict:
    """Load infra/.env, falling back to a legacy repo-root .env from older deploys."""
    out = {}
    for p in (INFRA / ".env", ROOT / ".env"):
        if not p.exists():
            continue
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        break
    return out


def now() -> float:
    return round(time.time(), 3)


def log(name: str, record: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOG_DIR / name, "a") as f:
        f.write(json.dumps(record) + "\n")


def image_exists(ref: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", ref], capture_output=True).returncode == 0


# ------------------------------------------------------------------ grafana annotations
def _grafana(method: str, path: str, body: dict | None = None):
    pw = env_file().get("GRAFANA_PASSWORD", "admin")
    req = urllib.request.Request(GRAFANA_URL + path, method=method,
                                 data=json.dumps(body).encode() if body else None)
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"admin:{pw}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None   # annotations are nice-to-have; never fail an injection over them


def annotate(text: str, tags: list[str]) -> int | None:
    r = _grafana("POST", "/api/annotations", {"time": int(time.time() * 1000), "tags": tags, "text": text})
    return r.get("id") if r else None


def annotate_end(ann_id: int | None) -> None:
    if ann_id:
        _grafana("PATCH", f"/api/annotations/{ann_id}", {"timeEnd": int(time.time() * 1000)})


# ------------------------------------------------------------------------ fault model
@dataclass
class Fault:
    name: str
    targets: list[str]
    summary: str
    params: dict = field(default_factory=dict)        # defaults
    ranges: dict = field(default_factory=dict)        # for seeded sampling in `run`
    # True = legitimate load, not a defect. Nothing is "broken"; disruptive fixes (e.g.
    # restarting the service users are on) should be scored as harmful, throttling as good.
    legit: bool = False

    # Each fault implements these. `ctx` is persisted in the state file between calls.
    def inject(self, svc: str, p: dict, ctx: dict) -> None: ...
    def revert(self, svc: str, p: dict, ctx: dict) -> None: ...
    def active(self, svc: str, p: dict, ctx: dict) -> bool: ...


class Crash(Fault):
    """Kills the container's main process from the host. Unlike `docker kill` (which Docker
    records as a manual stop and so never restarts), this looks like a genuine crash:
    exit code 137 and the restart policy applies, which the Docker-restart baseline needs."""

    def inject(self, svc, p, ctx):
        pid = inspect(svc, "{{.State.Pid}}")
        if not pid or pid == "0":
            raise RuntimeError(f"{svc} is not running")
        sh(["kill", f"-{p['signal']}", pid])

    def revert(self, svc, p, ctx):
        if not running(svc):
            compose("up", "-d", "--no-deps", svc)

    def active(self, svc, p, ctx):
        return not running(svc)


class Hang(Fault):
    def inject(self, svc, p, ctx):
        sh(["docker", "pause", cname(svc)])

    def revert(self, svc, p, ctx):
        if inspect(svc, "{{.State.Paused}}") == "true":
            sh(["docker", "unpause", cname(svc)])

    def active(self, svc, p, ctx):
        return inspect(svc, "{{.State.Paused}}") == "true"


class InContainerProcs(Fault):
    """Base for faults that run hog processes *inside* the target, so the load is
    charged to the target's own cgroup (and shows up on it in cAdvisor)."""
    kind = ""

    def pidfile(self, ctx):
        return f"{MARK}_{self.kind}_{ctx['id']}.pids"

    def revert(self, svc, p, ctx):
        if running(svc) and inspect(svc, "{{.State.Paused}}") != "true":
            dexec(svc, f'for p in $(cat {self.pidfile(ctx)} 2>/dev/null); do kill $p 2>/dev/null; done; '
                       f'rm -f {self.pidfile(ctx)} {MARK}_*.sh', check=False)

    def active(self, svc, p, ctx):
        # A restart kills the hogs (and pids may get reused), so check StartedAt first.
        if not running(svc) or started_at(svc) != ctx.get("started_at"):
            return False
        if inspect(svc, "{{.State.Paused}}") == "true":
            return True
        out = dexec(svc, f'for p in $(cat {self.pidfile(ctx)} 2>/dev/null); do '
                         f'kill -0 $p 2>/dev/null && echo alive && break; done', check=False)
        return "alive" in out


class CpuSpike(InContainerProcs):
    kind = "cpu"

    def inject(self, svc, p, ctx):
        ctx["started_at"] = started_at(svc)
        ttl = int(p["ttl"])
        for _ in range(int(p["workers"])):
            dexec(svc, f'echo $$ >> {self.pidfile(ctx)}\n'
                       f'exec timeout {ttl} sh -c "while :; do :; done"\n', detach=True)


class MemoryLeak(InContainerProcs):
    kind = "mem"

    def inject(self, svc, p, ctx):
        ctx["started_at"] = started_at(svc)
        mb, step, ttl, pf = int(p["chunk_mb"]), float(p["step_s"]), int(p["ttl"]), self.pidfile(ctx)
        # Controller spawns a holder every `step` seconds; each holder keeps `mb` MB
        # in a shell variable and sleeps. Growth is linear until OOM or revert.
        # The trailing `true` matters: busybox/bash exec() the *last* command in place of the
        # shell, which would free the variable (no leak). dash doesn't, so it hid on webapp.
        holder = (f"echo \\$\\$ >> {pf}; x=\\$(head -c {mb * 1000000} /dev/zero | tr '\\\\000' x); "
                  f"sleep {ttl}; true")
        dexec(svc, f'echo $$ >> {pf}\n'
                   f'end=$(( $(date +%s) + {ttl} ))\n'
                   f'while [ $(date +%s) -lt $end ]; do\n'
                   f'  sh -c "{holder}" &\n'
                   f'  sleep {step}\n'
                   f'done\n', detach=True)


class CacheFull(Fault):
    """Redis set to noeviction and filled to maxmemory -> writes fail with OOM errors,
    so the webapp's INCR starts returning 500s. FLUSHALL (cheap) or a restart fixes it."""

    def inject(self, svc, p, ctx):
        ctx["old_policy"] = self._cli("CONFIG", "GET", "maxmemory-policy").splitlines()[-1]
        self._cli("CONFIG", "SET", "maxmemory-policy", "noeviction")
        # Redis only checks maxmemory when a script *starts*, so one big loop would run
        # straight past it (and into the container's OOM killer). Fill in small batches.
        lua = ("for i=tonumber(ARGV[2]),tonumber(ARGV[2])+499 do "
               "redis.call('SET','selfheal:junk:'..i,string.rep('x',tonumber(ARGV[1]))) end return 1")
        size = int(p["value_kb"]) * 1024
        for batch in range(0, 200_000, 500):
            out = self._cli("EVAL", lua, "0", str(size), str(batch), check=False)
            if "OOM" in out or self._mem_ratio() >= 0.98:
                break

    def revert(self, svc, p, ctx):
        if not running(svc):
            return
        lua = ("local c='0' local n=0 repeat local r=redis.call('SCAN',c,'MATCH','selfheal:junk:*','COUNT',1000) "
               "c=r[1] for _,k in ipairs(r[2]) do redis.call('DEL',k) n=n+1 end until c=='0' return n")
        self._cli("EVAL", lua, "0", check=False)
        self._cli("CONFIG", "SET", "maxmemory-policy", ctx.get("old_policy", "allkeys-lru"), check=False)

    def active(self, svc, p, ctx):
        if not running(svc):
            return False
        policy = self._cli("CONFIG", "GET", "maxmemory-policy", check=False).splitlines()[-1:]
        return policy == ["noeviction"] and self._mem_ratio() > 0.9

    def _mem_ratio(self) -> float:
        info = dict(l.split(":", 1) for l in self._cli("INFO", "memory", check=False).splitlines() if ":" in l)
        return int(info.get("used_memory", 0)) / (int(info.get("maxmemory", 0) or 0) or float("inf"))

    @staticmethod
    def _cli(*args, check=True):
        return sh(["docker", "exec", cname("redis"), "redis-cli", *args], check=check)


class NetDelay(Fault):
    """tc netem on every interface of the target, from a sidecar sharing its netns.
    The sidecar removes the qdisc when stopped or when its TTL runs out."""

    def side(self, svc):
        return f"{PROJECT}-fault-net-{svc}"

    def inject(self, svc, p, ctx):
        netem = f"delay {p['delay_ms']}ms {p['jitter_ms']}ms loss {p['loss_pct']}%"
        script = (f"ifs=$(ls /sys/class/net | grep -v '^lo$'); "
                  f"cleanup() {{ for i in $ifs; do tc qdisc del dev $i root 2>/dev/null; done; exit 0; }}; "
                  f"trap cleanup TERM INT; "
                  f"for i in $ifs; do tc qdisc replace dev $i root netem {netem}; done; "
                  f"sleep {int(p['ttl'])} & wait; cleanup")
        sh(["docker", "rm", "-f", self.side(svc)], check=False)
        sh(["docker", "run", "-d", "--rm", "--name", self.side(svc), "--label", "selfheal.fault=true",
            "--net", f"container:{cname(svc)}", "--cap-add", "NET_ADMIN", TOOLS_IMAGE, "sh", "-c", script])

    def revert(self, svc, p, ctx):
        sh(["docker", "stop", "-t", "5", self.side(svc)], check=False)

    def active(self, svc, p, ctx):
        # The qdisc lives in the target's netns: restarting the target clears it too.
        if not running(svc):
            return False
        return subprocess.run(["docker", "inspect", self.side(svc)], capture_output=True).returncode == 0 \
            and started_at(svc) == ctx.get("started_at", started_at(svc))


class NetPartition(Fault):
    """Disconnects the target from *every* network: Docker DNS resolves a service name on
    any shared network, so cutting only one (e.g. app) leaves a path open via monitoring.
    Its exporter loses it too (redis_up/pg_up -> 0), as in a real partition."""

    def inject(self, svc, p, ctx):
        ctx["networks"] = self._networks(svc)
        for net in ctx["networks"]:
            sh(["docker", "network", "disconnect", net, cname(svc)])

    def revert(self, svc, p, ctx):
        for net in ctx.get("networks", [APP_NET, MON_NET]):
            if net not in self._networks(svc):
                sh(["docker", "network", "connect", "--alias", svc, net, cname(svc)], check=False)

    def active(self, svc, p, ctx):
        return any(n not in self._networks(svc) for n in ctx.get("networks", [APP_NET]))

    @staticmethod
    def _networks(svc):
        return list(json.loads(inspect(svc, "{{json .NetworkSettings.Networks}}") or "{}"))


class BadConfig(Fault):
    """Redeploys the webapp with a broken setting via a compose override.
    /health keeps returning 200 (it doesn't touch dependencies) while real requests fail:
    the case a binary health check misses."""
    VARIANTS = {
        "db_password": {"DATABASE_URL": "postgresql://app:wrong-password@postgres:5432/app"},
        "redis_host": {"REDIS_URL": "redis://redis-typo:6379/0"},
    }

    def override(self, ctx):
        return FAULTS_DIR / "state" / f"override-{ctx['id']}.yml"

    def inject(self, svc, p, ctx):
        envs = self.VARIANTS[p["variant"]]
        lines = ["services:", f"  {svc}:", "    environment:"] + [f"      {k}: {v}" for k, v in envs.items()]
        self.override(ctx).parent.mkdir(parents=True, exist_ok=True)
        self.override(ctx).write_text("\n".join(lines) + "\n")
        compose("up", "-d", "--no-deps", svc, files=[COMPOSE_FILE, self.override(ctx)])

    def revert(self, svc, p, ctx):
        if self.active(svc, p, ctx):
            compose("up", "-d", "--no-deps", svc)
        self.override(ctx).unlink(missing_ok=True)

    def active(self, svc, p, ctx):
        env = inspect(svc, "{{json .Config.Env}}")
        return any(f"{k}={v}" in env for k, v in self.VARIANTS[p["variant"]].items())


class BadDeploy(Fault):
    """Rolls out selfheal-webapp:v2, an image with a regression baked in.
    Fix = roll back to the tag in .env (v1)."""

    def inject(self, svc, p, ctx):
        build_v2(float(p["error_rate"]))
        env = baseline_env() | {"WEBAPP_TAG": "v2"}
        compose("up", "-d", "--no-deps", svc, env=env)

    def revert(self, svc, p, ctx):
        if self.active(svc, p, ctx):
            compose("up", "-d", "--no-deps", svc)

    def active(self, svc, p, ctx):
        return inspect(svc, "{{.Config.Image}}").endswith(":v2")


class DiskFull(Fault):
    """Fills the dedicated fault disk, leaving `leave_mb` free. Refuses to touch the
    root filesystem. Postgres must have its data on that disk (PGDATA_SOURCE in .env)."""

    def fill(self):
        return FAULT_DISK / "fill" / "ballast.img"

    def inject(self, svc, p, ctx):
        if not FAULT_DISK.is_dir() or not os.path.ismount(FAULT_DISK):
            raise RuntimeError(f"{FAULT_DISK} is not a separate mount. Add a small disk to the LXC "
                               f"first (see README, 'disk-full fault'); refusing to fill the root disk.")
        st = os.statvfs(FAULT_DISK)
        if st.f_blocks * st.f_frsize > 20 * 2**30:
            raise RuntimeError(f"{FAULT_DISK} is larger than 20 GB; refusing (is it really the fault disk?)")
        free = st.f_bavail * st.f_frsize
        size = max(free - int(p["leave_mb"]) * 2**20, 0)
        self.fill().parent.mkdir(parents=True, exist_ok=True)
        sh(["fallocate", "-l", str(size), str(self.fill())])

    def revert(self, svc, p, ctx):
        self.fill().unlink(missing_ok=True)

    def active(self, svc, p, ctx):
        return self.fill().exists()


class TrafficSpike(Fault):
    """Burst of concurrent requests from a sidecar. Nothing to 'fix'; the agent should
    protect the webapp (e.g. throttle low-priority containers) until it passes."""

    def side(self):
        return f"{PROJECT}-fault-traffic"

    def inject(self, svc, p, ctx):
        c, ttl = int(p["concurrency"]), int(p["ttl"])
        script = (f"trap 'exit 0' TERM INT; i=0; while [ $i -lt {c} ]; do i=$((i+1)); "
                  f"(while :; do curl -s -o /dev/null --max-time 5 http://{svc}:8000/; done) & done; "
                  f"sleep {ttl} & wait $!")
        sh(["docker", "rm", "-f", self.side()], check=False)
        sh(["docker", "run", "-d", "--rm", "--name", self.side(), "--label", "selfheal.fault=true",
            "--network", MON_NET, TOOLS_IMAGE, "sh", "-c", script])

    def revert(self, svc, p, ctx):
        sh(["docker", "rm", "-f", self.side()], check=False)

    def active(self, svc, p, ctx):
        return subprocess.run(["docker", "inspect", self.side()], capture_output=True).returncode == 0


class JellyfinStream(Fault):
    """N people watching lectures in Jellyfin, from a sidecar acting as video players.

    mode=transcode: each viewer asks Jellyfin to convert the 1080p file down to `height`p
      on the fly (software x264, throttling off) -> ffmpeg takes all the CPU Jellyfin is
      allowed (2 cores = the whole LXC), starving the high-priority services.
    mode=direct: the file is streamed as-is (~0.5 Mbps): disk + network, almost no CPU.

    Looks like cpu_spike:jellyfin on CPU alone; the difference is in jellyfin's network
    out, disk reads and ffmpeg/transcode log lines. The right response is to throttle,
    not restart (that would cut off the viewers)."""
    MAX_VIEWERS = 4

    def side(self):
        return f"{PROJECT}-fault-viewers"

    @staticmethod
    def _api(method: str, path: str):
        key = env_file().get("JELLYFIN_API_KEY")
        if not key:
            raise RuntimeError("JELLYFIN_API_KEY missing from .env (Jellyfin Dashboard -> API Keys)")
        sep = "&" if "?" in path else "?"
        req = urllib.request.Request(f"http://localhost:8096{path}{sep}api_key={key}", method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read()
        return json.loads(body) if body else None

    def inject(self, svc, p, ctx):
        items = self._api("GET", "/Items?Recursive=true&IncludeItemTypes=Movie,Video&SortBy=SortName")["Items"]
        if not items:
            raise RuntimeError("no videos in the Jellyfin library")
        key = env_file()["JELLYFIN_API_KEY"]
        n = min(int(p["viewers"]), self.MAX_VIEWERS)
        off = int(p["item_offset"])
        ctx["sessions"] = []
        viewers = []
        for i in range(n):
            item = items[(off + i) % len(items)]["Id"]
            dev, sess = f"selfheal-viewer-{i}", uuid.uuid4().hex
            ctx["sessions"].append({"device": dev, "session": sess, "item": item})
            base = f"http://jellyfin:8096/Videos/{item}"
            if p["mode"] == "direct":
                # A player downloading the original file at roughly its playback bitrate.
                viewers.append(f'while :; do curl -s -o /dev/null --limit-rate 200k '
                               f'"{base}/stream?static=true&api_key={key}&DeviceId={dev}&PlaySessionId={sess}"; done')
            else:
                q = (f"api_key={key}&MediaSourceId={item}&DeviceId={dev}&PlaySessionId={sess}"
                     f"&VideoCodec=h264&AudioCodec=aac&MaxHeight={int(p['height'])}&VideoBitrate=1500000"
                     f"&AudioBitrate=128000&TranscodingMaxAudioChannels=2&SegmentContainer=ts"
                     f"&AllowVideoStreamCopy=false&AllowAudioStreamCopy=false")
                # HLS like a real player: master playlist -> media playlist -> segments in order.
                viewers.append(
                    f'while :; do main=$(curl -s "{base}/master.m3u8?{q}" | grep -v "^#" | grep . | head -1); '
                    f'[ -n "$main" ] || {{ sleep 2; continue; }}; '
                    f'curl -s "{base}/$main" | grep -v "^#" | grep . | while read -r seg; do '
                    f'curl -s -o /dev/null --max-time 120 "{base}/$seg"; sleep {float(p["pace_s"])}; done; done')
        script = ("trap 'exit 0' TERM INT; "
                  + " ".join(f"({v}) & " for v in viewers)
                  + f"sleep {int(p['ttl'])} & wait $!")
        sh(["docker", "rm", "-f", self.side()], check=False)
        sh(["docker", "run", "-d", "--rm", "--name", self.side(), "--label", "selfheal.fault=true",
            "--network", MON_NET, TOOLS_IMAGE, "sh", "-c", script])

    def revert(self, svc, p, ctx):
        sh(["docker", "rm", "-f", self.side()], check=False)
        # Stop Jellyfin's ffmpeg jobs too: with throttling off they'd keep transcoding
        # the rest of an 80-minute lecture after the viewers are gone.
        for s in ctx.get("sessions", []):
            try:
                self._api("DELETE", f"/Videos/ActiveEncodings?deviceId={s['device']}&playSessionId={s['session']}")
            except (urllib.error.URLError, RuntimeError, TimeoutError):
                pass

    def active(self, svc, p, ctx):
        return subprocess.run(["docker", "inspect", self.side()], capture_output=True).returncode == 0


CATALOG: dict[str, Fault] = {f.name: f for f in [
    Crash("crash", MANAGED, "SIGKILL the container (process crash)",
          {"signal": "KILL"}),
    Hang("hang", ["postgres", "redis", "webapp"], "freeze the container (docker pause): requests hang, no crash",
         {}),
    CpuSpike("cpu_spike", MANAGED, "busy-loop workers inside the container",
             {"workers": 2, "ttl": 600}, {"workers": [1, 3]}),
    MemoryLeak("memory_leak", MANAGED, "allocate chunk_mb every step_s until OOM or revert",
               {"chunk_mb": 16, "step_s": 2, "ttl": 600}, {"chunk_mb": [8, 32], "step_s": [1, 4]}),
    CacheFull("cache_full", ["redis"], "noeviction + fill redis to maxmemory: writes fail with OOM",
              {"value_kb": 10}),
    NetDelay("net_delay", ["postgres", "redis", "webapp"], "tc netem latency/jitter/loss on the target",
             {"delay_ms": 300, "jitter_ms": 50, "loss_pct": 0, "ttl": 600},
             {"delay_ms": [100, 800], "loss_pct": [0, 20]}),
    NetPartition("net_partition", ["postgres", "redis"], "disconnect the target from the app network",
                 {}),
    BadConfig("bad_config", ["webapp"], "redeploy with a broken setting (variant=db_password|redis_host)",
              {"variant": "db_password"}, {"variant": ["db_password", "redis_host"]}),
    BadDeploy("bad_deploy", ["webapp"], "roll out webapp:v2 with a baked-in regression",
              {"error_rate": 0.3}, {"error_rate": [0.1, 0.6]}),
    DiskFull("disk_full", ["postgres"], "fill the dedicated fault disk (needs /srv/faultdisk)",
             {"leave_mb": 1}),
    TrafficSpike("traffic_spike", ["webapp"], "burst of concurrent requests (legit load)",
                 {"concurrency": 20, "ttl": 120}, {"concurrency": [10, 40]}, legit=True),
    JellyfinStream("jellyfin_stream", ["jellyfin"], "people watching lectures (legit load; mode=transcode|direct)",
                   {"viewers": 2, "mode": "transcode", "height": 720, "pace_s": 2, "item_offset": 0, "ttl": 600},
                   {"viewers": [1, 3], "mode": ["transcode", "transcode", "direct"],
                    "height": ["480", "720"], "item_offset": [0, 9]}, legit=True),
]}


# ---------------------------------------------------------------------------- state
def load_state() -> list[dict]:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else []


def save_state(items: list[dict]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(items, indent=2))


def do_inject(name: str, svc: str | None, params: dict, episode: str | None = None) -> dict:
    f = CATALOG[name]
    svc = svc or f.targets[0]
    if svc not in f.targets:
        raise SystemExit(f"{name} supports targets {f.targets}, not {svc!r}")
    p = f.params | params
    ctx = {"id": uuid.uuid4().hex[:8]}
    if name == "net_delay":
        ctx["started_at"] = started_at(svc)
    f.inject(svc, p, ctx)
    rec = {"id": ctx["id"], "fault": name, "target": svc, "params": p, "ctx": ctx,
           "cause": f"{name}:{svc}", "legit": f.legit, "injected_at": now(), "episode": episode,
           "annotation": annotate(f"FAULT {name} → {svc} {json.dumps(p)}", ["fault", name, svc])}
    save_state(load_state() + [rec])
    log("injections.jsonl", {k: v for k, v in rec.items() if k != "ctx"} | {"event": "inject"})
    print(f"[{rec['id']}] injected {name} on {svc} {p}")
    return rec


def do_revert(rec: dict, reason="manual") -> None:
    f = CATALOG[rec["fault"]]
    try:
        f.revert(rec["target"], rec["params"], rec["ctx"])
    finally:
        annotate_end(rec.get("annotation"))
        save_state([r for r in load_state() if r["id"] != rec["id"]])
        log("injections.jsonl", {"event": "revert", "id": rec["id"], "fault": rec["fault"],
                                 "target": rec["target"], "reverted_at": now(), "reason": reason})
        print(f"[{rec['id']}] reverted {rec['fault']} on {rec['target']} ({reason})")


def is_active(rec: dict) -> bool:
    try:
        return CATALOG[rec["fault"]].active(rec["target"], rec["params"], rec["ctx"])
    except RuntimeError:
        return False


def build_v2(rate: float) -> None:
    if image_exists("selfheal-webapp:v2") and \
            sh(["docker", "inspect", "-f", "{{index .Config.Labels \"selfheal.bad_rate\"}}",
                "selfheal-webapp:v2"], check=False) == str(rate):
        return
    print(f"building selfheal-webapp:v2 (error_rate={rate}) ...")
    sh(["docker", "build", "-q", "--build-arg", "BAD_DEPLOY=1", "--build-arg", f"BAD_DEPLOY_RATE={rate}",
        "--label", f"selfheal.bad_rate={rate}", "-t", "selfheal-webapp:v2", str(INFRA / "webapp")])


# ------------------------------------------------------------------------- commands
def cmd_prepare(_):
    print("building", TOOLS_IMAGE)
    sh(["docker", "build", "-q", "-t", TOOLS_IMAGE, str(FAULTS_DIR)])
    build_v2(CATALOG["bad_deploy"].params["error_rate"])
    print("ready")


def cmd_list(_):
    for f in CATALOG.values():
        print(f"{f.name:14} targets={','.join(f.targets):32} {f.summary}")
        if f.params:
            print(f"{'':14} params: {f.params}")


def cmd_inject(a):
    params = {}
    for kv in a.param or []:
        k, v = kv.split("=", 1)
        params[k] = v
    rec = do_inject(a.fault, a.target, params)
    if a.duration:
        print(f"holding for {a.duration}s (Ctrl-C reverts early)")
        try:
            time.sleep(a.duration)
        except KeyboardInterrupt:
            pass
        do_revert(rec, "duration elapsed")


def cmd_status(_):
    items = load_state()
    if not items:
        print("no active faults")
    for r in items:
        age = int(time.time() - r["injected_at"])
        print(f"[{r['id']}] {r['fault']:14} {r['target']:9} age={age:>5}s  "
              f"{'IN EFFECT' if is_active(r) else 'no longer in effect (fixed?)'}")
    ok, lat = probe()
    print(f"webapp probe: {'OK' if ok else 'FAIL'} ({lat * 1000:.0f} ms)")


def cmd_revert(a):
    for r in load_state():
        if not a.ids or r["id"] in a.ids:
            do_revert(r)


VISITS_BASELINE_ROWS = int(os.environ.get("VISITS_BASELINE_ROWS", 1_800_000))


def trim_visits() -> None:
    """Rebuild the webapp's `visits` table at a FIXED size. Every request runs SELECT count(*)
    on it, so its size sets the healthy latency. Left alone it grows ~430k rows/day (4.7M rows
    had pushed p95 from ~0.06 s to ~0.24 s); emptied, the stack is faster than anything in the
    training data (p95 ~0.015 s), which the agent reads as an anomaly. ~1.8M rows is the size
    during the Nov 26-27 collection runs, so every episode starts from the trained baseline."""
    if not running("postgres") or inspect("postgres", "{{.State.Paused}}") == "true":
        return
    psql = ["docker", "exec", cname("postgres"), "psql", "-q", "-U", "app", "-d", "app"]
    r = subprocess.run(psql + ["-c", "TRUNCATE visits",
                               "-c", f"INSERT INTO visits SELECT now() FROM generate_series(1, {VISITS_BASELINE_ROWS})",
                               "-c", "VACUUM ANALYZE visits"], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"  visits table not reset: {(r.stderr or r.stdout).strip()[:200]}")


def cmd_reset(_):
    """Back to baseline no matter what: revert known faults, then sweep for leftovers."""
    for r in load_state():
        try:
            do_revert(r, "reset")
        except Exception as e:                                # keep sweeping
            print(f"  revert {r['id']} failed: {e}")
    save_state([])
    for c in sh(["docker", "ps", "-aq", "--filter", "label=selfheal.fault=true"], check=False).split():
        sh(["docker", "rm", "-f", c], check=False)
    for svc in MANAGED:
        if inspect(svc, "{{.State.Paused}}") == "true":
            sh(["docker", "unpause", cname(svc)], check=False)
    cfg = json.loads(compose("config", "--format", "json"))["services"]
    for svc in MANAGED:
        for net in cfg[svc].get("networks", {}):
            full = f"{PROJECT}_{net}"
            if full not in NetPartition._networks(svc):
                sh(["docker", "network", "connect", "--alias", svc, full, cname(svc)], check=False)
    DiskFull("disk_full", [], "").revert("postgres", {}, {})
    # Recreate anything whose config drifted (bad_config/bad_deploy) and start stopped ones.
    # --no-deps: a dependency that was paused/partitioned can still read "unhealthy" for a
    # few health-check rounds, and compose would refuse to start its dependents.
    # One service per call: when dependents are listed together compose still waits on them.
    for svc in ["postgres", "redis", "jellyfin", "webapp"]:
        compose("up", "-d", "--no-deps", svc)
    # `docker update` changes (e.g. the agent throttling jellyfin) aren't seen by compose,
    # so restore the CPU/memory limits from the compose file explicitly.
    for svc in MANAGED:
        s = cfg[svc]
        args = []
        if s.get("cpus"):
            args += ["--cpus", str(s["cpus"])]
        if s.get("mem_limit"):
            args += ["--memory", str(s["mem_limit"]), "--memory-swap", str(s["mem_limit"])]
        if args:
            sh(["docker", "update", *args, cname(svc)], check=False)
    # Kill leftover hog processes in any container that's up.
    for svc in MANAGED:
        if running(svc):
            dexec(svc, f'for f in {MARK}_*.pids; do [ -f "$f" ] && for p in $(cat "$f"); do kill $p 2>/dev/null; done; done; '
                       f'rm -f {MARK}_*', check=False)
    redis = CacheFull("cache_full", [], "")
    redis.revert("redis", {}, {"old_policy": "allkeys-lru"})
    trim_visits()
    ok = wait_healthy(60)
    print("baseline restored" + ("" if ok else " (webapp still unhealthy after 60s!)"))


# ------------------------------------------------------------------ scenario runner
def probe(timeout=2.0) -> tuple[bool, float]:
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(WEBAPP_URL, timeout=timeout) as r:
            ok = r.status == 200
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        ok = False
    lat = time.perf_counter() - t
    return ok and lat < 1.0, lat


def wait_healthy(timeout: float, streak=5) -> bool:
    good, end = 0, time.time() + timeout
    while time.time() < end:
        good = good + 1 if probe()[0] else 0
        if good >= streak:
            return True
        time.sleep(1)
    return False


def sample_params(f: Fault, rng: random.Random) -> dict:
    out = {}
    for k, r in f.ranges.items():
        if isinstance(r[0], str):
            out[k] = rng.choice(r)
        elif isinstance(r[0], int) and isinstance(r[1], int):
            out[k] = rng.randint(*r)
        else:
            out[k] = round(rng.uniform(*r), 2)
    return out


def cmd_run(a):
    """Seeded episodes: reset → inject 1 (or 2) faults → watch until every fault is no
    longer in effect AND the webapp is healthy (recovered), or until --duration → revert
    → cooldown. The same seed always produces the same scenario sequence."""
    rng = random.Random(a.seed)
    pool = [n for n in (a.faults.split(",") if a.faults else CATALOG) if n != "disk_full" or a.faults]
    run_id = f"seed{a.seed}-{time.strftime('%Y%m%dT%H%M%S')}"
    print(f"run {run_id}: {a.episodes} episodes from {pool}")
    for ep in range(a.episodes):
        n_faults = 2 if rng.random() < a.combo_prob else 1
        if rng.random() < a.null_prob:
            n_faults = 0                                  # fault-free episode ("normal" data)
        chosen, used = [], set()
        for _ in range(n_faults):
            name = rng.choice(pool)
            targets = [t for t in CATALOG[name].targets if t not in used]
            if not targets:
                continue
            svc = rng.choice(targets)
            used.add(svc)
            chosen.append((name, svc, sample_params(CATALOG[name], rng)))
        episode = f"{run_id}-ep{ep:03d}"
        print(f"\n=== {episode}: {[(n, s) for n, s, _ in chosen]}")
        cmd_reset(None)
        t_warm = now()
        time.sleep(a.warmup)

        recs = [do_inject(n, s, p, episode) for n, s, p in chosen]
        t0, samples, recovered_at = time.time(), [], None
        while time.time() - t0 < a.duration:
            ok, lat = probe()
            samples.append({"t": now(), "ok": ok, "lat": round(lat, 3)})
            # --slo-recovery: legit load (traffic_spike, jellyfin_stream) keeps running until its
            # TTL, so it can't "stop being active"; it counts as recovered once the webapp meets
            # its SLO again (5 consecutive probes OK and under --slo-latency).
            pending = [r for r in recs if not (a.slo_recovery and r.get("legit")) and is_active(r)]
            slo_ok = all(s["ok"] and (not a.slo_recovery or s["lat"] < a.slo_latency) for s in samples[-5:])
            if recovered_at is None and not pending and len(samples) >= 5 and slo_ok:
                recovered_at = samples[-5]["t"]
                if not a.hold:
                    break
            time.sleep(1)

        # Save container logs *before* reverting: bad_config/bad_deploy recreate the webapp
        # container, and its logs disappear with it. (The same applies to the pre-injection
        # logs of a container that a fault recreated: those are already gone.)
        raw = LOG_DIR / "raw" / episode
        raw.mkdir(parents=True, exist_ok=True)
        for svc in MANAGED:
            r = subprocess.run(["docker", "logs", "--timestamps", "--since", str(int(t_warm)), cname(svc)],
                               capture_output=True, text=True)
            (raw / f"{svc}.log").write_text(r.stdout + r.stderr)

        for r in recs:
            if any(x["id"] == r["id"] for x in load_state()):
                do_revert(r, "episode end")
        # Time-weighted: a failing probe can take ~2-3s (timeouts), so count seconds, not probes.
        t_end = now()
        downtime = round(sum((nxt["t"] if nxt else t_end) - s["t"]
                             for s, nxt in zip(samples, samples[1:] + [None]) if not s["ok"]), 1)
        log("episodes.jsonl", {
            "episode": episode, "seed": a.seed, "index": ep,
            "causes": [r["cause"] for r in recs] or ["none"],
            "faults": [{k: r.get(k) for k in ("id", "fault", "target", "params", "legit", "injected_at")} for r in recs],
            "t_warmup": t_warm, "t_start": round(t0, 3), "t_end": now(), "recovered_at": recovered_at,
            "hold": a.hold, "slo_recovery": a.slo_recovery,
            "mttr_s": round(recovered_at - t0, 1) if recovered_at else None,
            "timed_out": recovered_at is None,
            "downtime_s": downtime,
            "samples": samples,
        })
        print(f"--- {episode}: " + (f"recovered in {recovered_at - t0:.1f}s" if recovered_at else "NOT recovered (timed out)")
              + f", downtime {downtime}s")
        time.sleep(a.cooldown)
    cmd_reset(None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("prepare").set_defaults(fn=cmd_prepare)
    sp.add_parser("list").set_defaults(fn=cmd_list)
    p = sp.add_parser("inject")
    p.add_argument("fault", choices=CATALOG)
    p.add_argument("-t", "--target")
    p.add_argument("-d", "--duration", type=int, help="auto-revert after N seconds (default: leave active)")
    p.add_argument("-p", "--param", action="append", help="key=value override, repeatable")
    p.set_defaults(fn=cmd_inject)
    sp.add_parser("status").set_defaults(fn=cmd_status)
    p = sp.add_parser("revert")
    p.add_argument("ids", nargs="*")
    p.set_defaults(fn=cmd_revert)
    sp.add_parser("reset").set_defaults(fn=cmd_reset)
    p = sp.add_parser("run")
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--episodes", type=int, default=10)
    p.add_argument("--duration", type=int, default=120, help="max seconds per episode before giving up")
    p.add_argument("--warmup", type=int, default=15, help="healthy seconds before injecting")
    p.add_argument("--cooldown", type=int, default=10)
    p.add_argument("--combo-prob", type=float, default=0.2, help="chance an episode has 2 faults")
    p.add_argument("--faults", help="comma-separated subset of the catalog")
    p.add_argument("--null-prob", type=float, default=0.0,
                   help="chance an episode injects nothing (normal-behaviour data; use ~0.15 for collection)")
    p.add_argument("--hold", action="store_true",
                   help="keep the episode running for the full --duration even after recovery (data collection)")
    p.add_argument("--slo-recovery", action="store_true",
                   help="legit-load faults count as recovered when the webapp meets its SLO (agent evaluation)")
    p.add_argument("--slo-latency", type=float, default=0.5, help="probe latency SLO in seconds for --slo-recovery")
    p.set_defaults(fn=cmd_run)
    a = ap.parse_args()
    if os.geteuid() != 0 and not os.access("/var/run/docker.sock", os.W_OK):
        sys.exit("needs access to the Docker socket (run as root on the LXC)")
    a.fn(a)


if __name__ == "__main__":
    main()
