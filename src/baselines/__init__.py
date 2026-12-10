"""The three required baselines. Each exposes .step() against an EnvironmentBackend, like agent.loop.Agent."""

from baselines.docker_restart import DockerRestartPolicy
from baselines.random_policy import RandomPolicy
from baselines.threshold_rules import ThresholdPolicy

__all__ = ["DockerRestartPolicy", "ThresholdPolicy", "RandomPolicy"]
