"""One way to run docker: locally (on the LXC, the normal deployment) or over ONE multiplexed
ssh connection (from a laptop), so remote polling doesn't pay an ssh handshake per call — that
overhead alone pushed the 2-core LXC's CPU into the 'high' bin during a dry run."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile


class DockerCLI:
    def __init__(self, remote: str | None = None, timeout: float = 60):
        self.remote, self.timeout = remote, timeout
        ctl = os.path.join(tempfile.gettempdir(), "selfheal-ssh-%r@%h:%p")
        self.ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ControlMaster=auto",
                    "-o", f"ControlPath={ctl}", "-o", "ControlPersist=120"]

    def run(self, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess:
        return self.shell(shlex.join(["docker", *args]), timeout=timeout) if self.remote else \
            subprocess.run(["docker", *args], capture_output=True, text=True, errors="replace",
                           timeout=timeout or self.timeout)

    def shell(self, line: str, timeout: float | None = None, env: dict | None = None,
              cwd: str | None = None) -> subprocess.CompletedProcess:
        """Run a shell line on the docker host (remote via ssh, else locally)."""
        if self.remote:
            if cwd:
                line = f"cd {shlex.quote(cwd)} && {line}"
            return subprocess.run([*self.ssh, self.remote, line], capture_output=True, text=True,
                                  errors="replace", timeout=timeout or self.timeout)
        return subprocess.run(line, shell=True, capture_output=True, text=True, errors="replace",
                              timeout=timeout or self.timeout, env=env, cwd=cwd)
