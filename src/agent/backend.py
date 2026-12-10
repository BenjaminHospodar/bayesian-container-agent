"""The one interface both worlds implement, so the same agent code runs in sim and live."""

from __future__ import annotations

from typing import Protocol

from agent.discovery import Topology


class EnvironmentBackend(Protocol):
    def topology(self) -> Topology:
        """Managed services discovered right now (labels -> priorities + dependency edges)."""

    def observe(self) -> dict[str, float | None]:
        """Current raw feature values, keyed like faults/data/steps.csv columns (None = missing)."""

    def act(self, action: str, target: str | None) -> dict:
        """Carry out a remediation action. Returns {'ok': bool, 'detail': str}."""

    def ground_truth(self) -> list[str] | None:
        """Injected faults as 'fault:service' strings, for grading/audit only (never for decisions)."""

    def now(self) -> float:
        """Timestamp for the audit log."""
