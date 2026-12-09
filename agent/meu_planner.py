"""Maximum-expected-utility action selection (docs/agent-build-plan.md §E).

EU(a, s) = Σ_h b(h) Σ_{(s,c) ∈ h} P(resolve | c, a) · Harm(s, c)        (benefit)
           − Cost(a, priority(s))                                          (direct cost)
           − Σ_h b(h) [s is serving legit load in h] · Disrupt(a)          (collateral)
EU(noop) = 0, so the agent only acts when the expected fix outweighs what the action costs.

A failed action is evidence too: if the target still looks faulty once the evidence window has
caught up (target_cooldown ticks), P(resolve) for that (action, target) is discounted by
`fail_discount` for the rest of the incident, so the next-best action gets its turn instead of
the same restart forever (this is what rescues fault types the model has never seen).
The failure is also evidence about the *cause*: P(action failed | state c) = 1 − P(resolve | c, a),
kept per incident as `refuted[(service, state)]`. The planner moves the refuted share of each
state's belief to that service's `unknown` state (see `corrected`): "it looks like a crash, but
restart and redeploy both failed" means "something unseen that looks like a crash", whose
remaining fixes (e.g. reconnecting the network) then get their turn.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from agent.causes import (CONTENTION_STATES, COST, DISRUPT_LEGIT, LEGIT_STATES, RESOLVE,
                          SEVERITY, STATE_ACTIONS, UNKNOWN, VALUE)
from agent.discovery import Topology


@dataclass
class Choice:
    action: str
    target: str | None
    eu: float
    table: list[dict] = field(default_factory=list)
    rationale: str = ""


class MEUPlanner:
    def __init__(self, target_cooldown: int = 6, global_cooldown: int = 6,
                 throttle_cpus: float = 0.5, mitigated_factor: float = 0.2, fail_discount: float = 0.3,
                 failure_memory: int = 60, cooldown_override: float | None = None):
        # Evidence is a 30 s trailing window (6 ticks), so for ~6 ticks after ANY action the
        # symptoms still look broken. Acting again inside that window (on any service) chases
        # stale evidence: the first live run restarted the webapp 10 s after fixing a redis crash.
        # Outcomes are judged one tick after the window has fully refreshed.
        self.target_cooldown, self.global_cooldown = target_cooldown, global_cooldown
        # Experimental, off by default (None): inside the global cooldown, still allow an action on a
        # *different* service whose EU is at least this high. The global wait stops the agent chasing
        # stale symptoms, but it also blocks a clearly better fix elsewhere after a wrong first guess
        # (never-seen bad_config: restart postgres on p=0.15, then redeploy webapp at EU 3.3 sits blocked).
        self.cooldown_override = cooldown_override
        self.last_target: str | None = None
        self.settling: set[str] = set()                # newly discovered services: observe only
        self.throttle_cpus, self.mitigated_factor = throttle_cpus, mitigated_factor
        self.fail_discount = fail_discount
        # Failure evidence expires (60 ticks = 5 min, long enough to try ~4 fixes in turn): otherwise a misjudged outcome keeps the
        # right fix discounted for good if the service never reads fully healthy again (seen live).
        self.failure_memory = failure_memory
        self.failed_at: dict[str, int] = {}             # service -> tick of its latest failure
        self.failed: dict[tuple[str, str], int] = {}   # (action, target) -> failures this incident
        self.refuted: dict[tuple[str, str], float] = {}  # (service, state) -> P(observed failures | state)
        self.pending: list[tuple[str, str, int]] = []  # actions awaiting their outcome
        self.last_action_tick: dict[str, int] = {}
        self.last_any = -10**9
        self.throttled: dict[str, int] = {}           # service -> tick throttled

    def reset(self):
        self.last_action_tick.clear()
        self.throttled.clear()
        self.failed.clear()
        self.failed_at.clear()
        self.refuted.clear()
        self.pending.clear()
        self.last_any = -10**9
        self.last_target = None

    def observe_outcomes(self, bn, b: np.ndarray, tick: int) -> list[str]:
        """Score earlier actions once their evidence window has passed. Returns notes for the audit."""
        marg = bn.marginals(b)
        notes, keep = [], []
        for a, s, t in self.pending:
            if tick - t <= self.target_cooldown:
                keep.append((a, s, t))
                continue
            if marg.get(s, {}).get("healthy", 1.0) < 0.5:
                self.failed[(a, s)] = self.failed.get((a, s), 0) + 1
                self.failed_at[s] = tick
                for c in bn.svc_states.get(s, []):
                    r = RESOLVE.get(a, {}).get(c, 0.0)
                    if r:
                        self.refuted[(s, c)] = max(0.02, self.refuted.get((s, c), 1.0) * (1 - r))
                notes.append(f"{a}:{s} did not resolve it (failure #{self.failed[(a, s)]})")
        self.pending = keep
        for s, m in marg.items():   # incident over, or failures too old: forget them for s
            stale = tick - self.failed_at.get(s, tick) > self.failure_memory
            if (m.get("healthy", 0) > 0.8 or stale) and not any(p[1] == s for p in self.pending):
                self.failed_at.pop(s, None)
                for k in [k for k in self.failed if k[1] == s]:
                    del self.failed[k]
                for k in [k for k in self.refuted if k[0] == s]:
                    del self.refuted[k]
        return notes

    def corrected(self, bn, b: np.ndarray) -> np.ndarray:
        """Open-world correction of the filtered belief for remediation failures this incident.

        If the fixes for (s, c) failed, the evidence may still look exactly like c (an unseen
        fault that resembles a crash, say). So the refuted share (1 − refuted[(s, c)]) of that
        mass moves to (s, unknown) rather than being renormalised onto other known states."""
        if not self.refuted:
            return b
        out = np.zeros_like(b)
        for i, (p, h) in enumerate(zip(b, bn.hyps)):
            if p == 0:
                continue
            parts = [(h, p)]
            for sc in sorted(h):        # fixed order: frozenset order varies with PYTHONHASHSEED
                f = self.refuted.get(sc, 1.0)
                if f >= 1.0 or sc[1] == UNKNOWN:
                    continue
                nxt = []
                for hh, pp in parts:
                    alt = (hh - {sc}) | {(sc[0], UNKNOWN)}
                    j = bn.index.get(frozenset(alt))
                    if j is None:
                        nxt.append((hh, pp))
                    else:
                        nxt += [(hh, pp * f), (frozenset(alt), pp * (1 - f))]
                parts = nxt
            for hh, pp in parts:
                out[bn.index[hh]] += pp
        return out / out.sum()

    # ------------------------------------------------------------------
    def harm(self, topo: Topology, svc: str, state: str) -> float:
        sev = SEVERITY.get(state, SEVERITY[UNKNOWN])
        if state in CONTENTION_STATES:
            v = VALUE["high"] * (self.mitigated_factor if svc in self.throttled else 1.0)
        else:
            v = VALUE[topo.impacted_value_priority(svc)]
        return sev * v

    def candidates(self, topo: Topology, svc_states: dict[str, list[str]]) -> list[tuple[str, str | None]]:
        out: list[tuple[str, str | None]] = [("noop", None)]
        for s in topo.names:
            out += [("restart_container", s), ("redeploy_known_good", s), ("reconnect_network", s)]
            # ordered, not a set: candidate order breaks EU ties, and set order changes with
            # PYTHONHASHSEED, which made LOFO results differ from one process to the next
            for c in dict.fromkeys(svc_states.get(s, [])):
                for a in STATE_ACTIONS.get(c, ()):
                    out.append((a, s))
            if topo.priority(s) == "low":
                out.append(("unthrottle", s) if s in self.throttled else ("throttle_low_priority", s))
        return out

    def evaluate(self, bn, b: np.ndarray, topo: Topology) -> list[dict]:
        b = self.corrected(bn, b)
        rows = []
        comps = [dict(h) for h in bn.hyps]
        marg = bn.marginals(b)
        for a, s in self.candidates(topo, bn.svc_states):
            if a == "noop":
                rows.append({"action": a, "target": None, "eu": 0.0, "benefit": 0.0, "cost": 0.0, "disrupt": 0.0})
                continue
            pr = topo.priority(s)
            if a == "unthrottle":
                contended = sum(p for c, p in marg[s].items() if c in CONTENTION_STATES)
                ben = (1 - contended) * VALUE[pr] * 0.2        # give the low-priority service its CPU back
                cost = COST[a][pr] + contended * VALUE["high"] * 0.5
                rows.append({"action": a, "target": s, "eu": round(ben - cost, 4),
                             "benefit": round(ben, 4), "cost": round(cost, 4), "disrupt": 0.0})
                continue
            table = RESOLVE.get(a, {})
            discount = self.fail_discount ** self.failed.get((a, s), 0)
            ben = 0.0
            disrupt = 0.0
            for p, h in zip(b, comps):
                c = h.get(s)
                if c is None:
                    continue
                ben += p * table.get(c, 0.0) * discount * self.harm(topo, s, c)
                if c in LEGIT_STATES:
                    disrupt += p * DISRUPT_LEGIT.get(a, 0.0)
            cost = COST[a][pr]
            rows.append({"action": a, "target": s, "eu": round(ben - cost - disrupt, 4),
                         "benefit": round(ben, 4), "cost": cost, "disrupt": round(disrupt, 4)})
        rows.sort(key=lambda r: -r["eu"])
        return rows

    def allowed(self, action: str, target: str | None, tick: int, eu: float | None = None) -> bool:
        if action == "noop":
            return True
        if target in self.settling:
            return False
        # strictly longer than the evidence window: an action is never repeated before its
        # outcome has been judged (observe_outcomes judges at target_cooldown + 1 ticks)
        if tick - self.last_any <= self.global_cooldown:
            override = (self.cooldown_override is not None and eu is not None and target is not None
                        and target != self.last_target and eu >= self.cooldown_override)
            if not override:
                return False
        if action == "unthrottle":
            return tick - self.throttled.get(target, tick) > self.target_cooldown
        return tick - self.last_action_tick.get(target, -10**9) > self.target_cooldown

    def decide(self, bn, b: np.ndarray, topo: Topology, tick: int) -> Choice:
        rows = self.evaluate(bn, b, topo)
        best = next(r for r in rows if self.allowed(r["action"], r["target"], tick, r["eu"]))
        top = bn.top(self.corrected(bn, b), 3)
        if best["action"] == "noop":
            why = (f"no action has positive expected utility (best: {rows[0]['action']}:{rows[0]['target']}"
                   f" EU={rows[0]['eu']:.2f}{', in cooldown' if rows[0]['action'] != 'noop' else ''}); "
                   f"top belief {top[0][0]} p={top[0][1]:.2f}")
        else:
            why = (f"{best['action']} on {best['target']}: EU={best['eu']:.2f} "
                   f"(benefit {best['benefit']:.2f} − cost {best['cost']:.2f} − disruption {best['disrupt']:.2f}); "
                   f"top belief {top[0][0]} p={top[0][1]:.2f}")
        return Choice(best["action"], best["target"], best["eu"], rows, why)

    def record(self, action: str, target: str | None, tick: int):
        if action == "noop" or target is None:
            return
        self.last_any = tick
        self.last_target = target
        self.last_action_tick[target] = tick
        if action not in ("throttle_low_priority", "unthrottle"):
            self.pending.append((action, target, tick))
        if action == "throttle_low_priority":
            self.throttled[target] = tick
        elif action == "unthrottle":
            self.throttled.pop(target, None)
        # restart / redeploy keep a `docker update` CPU limit (compose's config hash is unchanged),
        # so a throttle survives both until we unthrottle explicitly.
