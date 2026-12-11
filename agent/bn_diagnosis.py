"""Bayesian-network root-cause diagnosis (docs/agent-build-plan.md §B–D).

Structure
  * one hidden cause node C_s per managed service (states from the training labels + `unknown`)
  * evidence node X_f per feature; parents = C_owner(f)  (relation "self")
                                          + C_u for every upstream u of owner (relation "upstream")
                                          + C_d for every dependent d of owner (relation "downstream")
                                          + every C_s if f reacts to host contention (relation "host")
  * multi-parent CPTs use a dominant-cause approximation: P(x | two faulty parents) is the
    renormalised elementwise max of the single-parent CPTs (noisy-max style), so we only ever
    learn P(x | all parents healthy) and P(x | exactly one parent in state c).

Parameters
  * counts from faults/data/steps.csv, Laplace/Dirichlet smoothed (alpha) towards a pooled
    template keyed by (feature type, relation, state) — not by service name — so a newly
    labelled service reuses what was learned on the others (pool_alpha pseudo-counts).
  * `unknown` = a broad outlier model (healthy CPT mixed with uniform) so unseen fault types
    still pull belief away from healthy and onto the right service.

Inference
  exact enumeration over hypotheses with at most `max_faults` faulty services (a few hundred),
  likelihood tempered by 1/temper because many features are correlated.
"""

from __future__ import annotations

import itertools
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from agent import features as F
from agent.causes import GENERIC_STATES, HEALTHY, RESOLVE, UNKNOWN, hyp_str
from agent.discovery import Topology
from agent.discretize import NBINS, Discretizer

Hyp = frozenset  # frozenset[(service, state)]


class BNDiagnosis:
    def __init__(self, alpha: float = 1.0, pool_alpha: float = 5.0, temper: float = 4.0,
                 prior_healthy: float = 0.9, max_faults: int = 2,
                 unknown_mix: dict | None = None, unknown_prior: float = 0.3):
        self.alpha, self.pool_alpha, self.temper = alpha, pool_alpha, temper
        self.prior_healthy, self.max_faults = prior_healthy, max_faults
        self.unknown_mix = unknown_mix or {"self": 0.5, "upstream": 0.7, "downstream": 0.8, "host": 0.85}
        self.unknown_prior = unknown_prior          # relative weight of an `unknown` single
        self.spec: dict[tuple, np.ndarray] = {}     # (feature,'H') | (feature, parent, state)
        self.pool: dict[tuple, np.ndarray] = {}     # (ftype,'H') | (ftype, relation, state)
        self.states_by_svc: dict[str, list[str]] = {}
        self.disc: Discretizer | None = None
        # set by compile()
        self.topology: Topology | None = None
        self.features: list[str] = []
        self.ftypes: list[str] = []
        self.hyps: list[Hyp] = []
        self.index: dict[Hyp, int] = {}
        self.prior = np.array([])
        self.L = np.zeros((0, 0, NBINS))

    # ------------------------------------------------------------------ structure
    @staticmethod
    def parents(feature: str, topo: Topology) -> list[tuple[str, str]]:
        own, ftype = F.owner(feature, topo.names)
        out: dict[str, str] = {}
        if own is not None:
            out[own] = "self"
            for u in topo.upstream(own):
                out[u] = "upstream"
            # demand flows the other way: load or an outage on a dependent changes this
            # service's own traffic/CPU (a traffic spike on webapp busies postgres)
            for d in topo.dependents(own):
                out.setdefault(d, "downstream")
        if ftype in F.HOST_SENSITIVE_FTYPES or own is None:
            for s in topo.names:
                out.setdefault(s, "host")
        return list(out.items())

    # ------------------------------------------------------------------ learning
    def fit(self, df: pd.DataFrame, topo: Topology, disc: Discretizer | None = None) -> "BNDiagnosis":
        feats = [f for f in F.feature_list(topo.names) if f in df.columns]
        if disc is None:
            healthy = df[df["hyp"].map(len) == 0]
            disc = Discretizer().fit(healthy, df[df["hyp"].map(len) > 0], feats)
        self.disc = disc
        bins = disc.transform_frame(df, feats)
        hyps = [dict(h) for h in df["hyp"]]
        spec = defaultdict(lambda: np.zeros(NBINS))
        pool = defaultdict(lambda: np.zeros(NBINS))
        states = defaultdict(set)
        for h in hyps:
            for s, c in h.items():
                states[s].add(c)
        for j, f in enumerate(feats):
            ftype = F.owner(f, topo.names)[1]
            par = self.parents(f, topo)
            col = bins[:, j]
            for i, h in enumerate(hyps):
                act = [(p, rel, h[p]) for p, rel in par if p in h]
                b = col[i]
                if not act:
                    spec[(f, HEALTHY)][b] += 1
                    pool[(ftype, HEALTHY)][b] += 1
                elif len(act) == 1:
                    p, rel, c = act[0]
                    spec[(f, p, c)][b] += 1
                    pool[(ftype, rel, c)][b] += 1
        self.spec, self.pool = dict(spec), dict(pool)
        self.states_by_svc = {s: sorted(v) for s, v in states.items()}
        return self

    # ------------------------------------------------------------------ CPTs
    def _norm(self, v: np.ndarray) -> np.ndarray:
        return v / v.sum()

    def _pooled(self, key) -> np.ndarray | None:
        c = self.pool.get(key)
        return None if c is None else self._norm(c + self.alpha)

    # Dirichlet prior = pool_alpha pseudo-counts spread like the pooled template (itself
    # Laplace-smoothed, so never zero). With no template it is uniform, i.e. plain Laplace.
    def healthy_dist(self, f: str, ftype: str) -> np.ndarray:
        base = self._pooled((ftype, HEALTHY))
        base = np.full(NBINS, 1 / NBINS) if base is None else base
        counts = self.spec.get((f, HEALTHY), np.zeros(NBINS))
        return self._norm(counts + self.pool_alpha * base)

    def cpt(self, f: str, ftype: str, parent: str, rel: str, state: str) -> np.ndarray:
        h = self.healthy_dist(f, ftype)
        if state == UNKNOWN:
            w = self.unknown_mix.get(rel, 0.5)
            return w * h + (1 - w) / NBINS
        base = self._pooled((ftype, rel, state))
        base = h if base is None else base
        counts = self.spec.get((f, parent, state), np.zeros(NBINS))
        return self._norm(counts + self.pool_alpha * base)

    # ------------------------------------------------------------------ compile for a topology
    def compile(self, topo: Topology) -> "BNDiagnosis":
        self.topology = topo
        self.features = F.feature_list(topo.names)
        self.ftypes = [F.owner(f, topo.names)[1] for f in self.features]
        states = {}
        for s in topo.names:
            known = self.states_by_svc.get(s)
            base = list(known) if known else [c for c in GENERIC_STATES
                                              if any(k[0] != HEALTHY and len(k) == 3 and k[2] == c
                                                     for k in self.pool)]
            states[s] = base + [UNKNOWN]
        self.svc_states = states
        singles = [frozenset({(s, c)}) for s in topo.names for c in states[s]]
        hyps = [frozenset()] + singles
        if self.max_faults >= 2:
            for a, b in itertools.combinations(singles, 2):
                (sa, ca), = a
                (sb, cb), = b
                if sa != sb and not (ca == UNKNOWN and cb == UNKNOWN):
                    hyps.append(a | b)
        self.hyps = hyps
        self.index = {h: i for i, h in enumerate(hyps)}
        w = np.array([0.0 if not h else
                      (1.0 if len(h) == 1 else 0.15) *
                      np.prod([self.unknown_prior if c == UNKNOWN else 1.0 for _, c in h])
                      for h in hyps])
        w[1:] = w[1:] / w[1:].sum() * (1 - self.prior_healthy)
        w[0] = self.prior_healthy
        self.prior = w
        # likelihood tensor L[h, f, bin] (log)
        H, Fn = len(hyps), len(self.features)
        L = np.zeros((H, Fn, NBINS))
        for j, (f, t) in enumerate(zip(self.features, self.ftypes)):
            par = dict(self.parents(f, topo))
            hd = self.healthy_dist(f, t)
            cache = {}
            for i, h in enumerate(hyps):
                act = [(p, c) for p, c in h if p in par]
                if not act:
                    d = hd
                else:
                    ds = []
                    for p, c in act:
                        if (p, c) not in cache:
                            cache[(p, c)] = self.cpt(f, t, p, par[p], c)
                        ds.append(cache[(p, c)])
                    d = ds[0] if len(ds) == 1 else self._norm(np.max(ds, axis=0))
                L[i, j] = np.log(d)
        self.L = L
        return self

    # ------------------------------------------------------------------ inference
    def bins(self, obs: dict) -> np.ndarray:
        return self.disc.transform_row(obs, self.features, self.ftypes)

    def loglik(self, bins: np.ndarray, weights: np.ndarray | None = None) -> np.ndarray:
        """Tempered log-likelihood per hypothesis. `weights` (one per feature, in [0, 1]) scale
        each feature's contribution: a power likelihood for partly stale evidence."""
        per = self.L[:, np.arange(len(self.features)), bins]
        if weights is not None:
            per = per * weights
        return per.sum(axis=1) / self.temper

    def loglik_batch(self, B: np.ndarray) -> np.ndarray:
        """B: (N, F) bins -> (N, H) tempered log-likelihoods."""
        cols = np.arange(B.shape[1])
        return np.stack([self.L[:, cols, b].sum(axis=1) for b in B]) / self.temper

    def posterior(self, bins: np.ndarray, prior: np.ndarray | None = None) -> np.ndarray:
        lp = np.log(self.prior if prior is None else prior) + self.loglik(bins)
        lp -= lp.max()
        p = np.exp(lp)
        return p / p.sum()

    def marginals(self, b: np.ndarray) -> dict[str, dict[str, float]]:
        out = {s: defaultdict(float) for s in self.topology.names}
        for p, h in zip(b, self.hyps):
            faulty = dict(h)
            for s in out:
                out[s][faulty.get(s, HEALTHY)] += p
        return {s: dict(v) for s, v in out.items()}

    def top(self, b: np.ndarray, k: int = 5) -> list[tuple[str, float]]:
        idx = np.argsort(-b)[:k]
        return [(hyp_str(self.hyps[i]), round(float(b[i]), 4)) for i in idx]

    # ------------------------------------------------------------------ persistence
    def to_json(self) -> dict:
        enc = lambda d: [[list(k), v.tolist()] for k, v in d.items()]
        return {"params": {"alpha": self.alpha, "pool_alpha": self.pool_alpha, "temper": self.temper,
                           "prior_healthy": self.prior_healthy, "max_faults": self.max_faults,
                           "unknown_mix": self.unknown_mix, "unknown_prior": self.unknown_prior},
                "spec": enc(self.spec), "pool": enc(self.pool),
                "states_by_svc": self.states_by_svc,
                "discretizer": self.disc.to_json() if self.disc else {}}

    def save(self, path: Path | str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.to_json()))

    @classmethod
    def load(cls, path: Path | str) -> "BNDiagnosis":
        d = json.loads(Path(path).read_text())
        bn = cls(**d["params"])
        bn.spec = {tuple(k): np.array(v) for k, v in d["spec"]}
        bn.pool = {tuple(k): np.array(v) for k, v in d["pool"]}
        bn.states_by_svc = d["states_by_svc"]
        bn.disc = Discretizer.from_json(d["discretizer"])
        return bn


class BeliefFilter:
    """Forward filter over BN hypotheses:  b_t ∝ P(E_t|h) · Σ T(h|h') b_{t-1}(h').

    T = persistence (p_stay) mixed with the prior (onset of new faults / recovery), plus the
    expected effect of the action just taken (mass moves to the hypothesis without the fixed
    component in proportion to P(resolve | state, action))."""

    def __init__(self, bn: BNDiagnosis, p_stay: float = 0.9):
        self.bn, self.p_stay = bn, p_stay
        self.b = bn.prior.copy()

    def reset(self):
        self.b = self.bn.prior.copy()

    def predict(self, action: str | None = None, target: str | None = None):
        self.b = self.p_stay * self.b + (1 - self.p_stay) * self.bn.prior
        if action and action != "noop" and target:
            self.apply_action(action, target)

    def apply_action(self, action: str, target: str):
        """Fixing `target` also clears components on its dependents in the same hypothesis:
        downstream symptoms of an upstream fault get absorbed into compound hypotheses such as
        redis:hang+webapp:cpu, and once redis is fixed the leftover webapp:cpu is a cascade
        artefact, not a second fault (demo rehearsal: it led to two needless restarts). A
        genuine second fault there shows up again in fresh evidence once the window turns over.
        Clearing only half of it (q = 0.5) brought the needless restart back in log replays,
        and q made no difference in the simulator, so it is cleared fully."""
        table = RESOLVE.get(action, {})
        topo = self.bn.topology
        down = set(topo.dependents(target)) if topo is not None and target in topo.services else set()
        nb = np.zeros_like(self.b)
        for i, h in enumerate(self.bn.hyps):
            comp = next(((p, c) for p, c in h if p == target), None)
            r = table.get(comp[1], 0.0) if comp else 0.0
            nb[i] += self.b[i] * (1 - r)
            if r:
                rest = frozenset(x for x in h if x != comp and x[0] not in down)
                nb[self.bn.index[rest]] += self.b[i] * r
        self.b = nb / nb.sum()

    def update(self, bins: np.ndarray, weights: np.ndarray | None = None):
        lp = np.log(np.maximum(self.b, 1e-300)) + self.bn.loglik(bins, weights)
        lp -= lp.max()
        p = np.exp(lp)
        self.b = p / p.sum()
        return self.b
