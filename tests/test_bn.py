import numpy as np

from agent.bn_diagnosis import BeliefFilter, BNDiagnosis
from agent.causes import hyp_str
from agent.data import TRAIN_TOPOLOGY
from agent.discovery import from_labels
from agent.discretize import MISSING, NBINS, VHIGH


def episode_bins(bn, df, label):
    ep = df.loc[(df["label"] == label) & (df["phase"] == "fault"), "episode"].iloc[0]
    g = df[df["episode"] == ep].sort_values("t")
    return g, bn.disc.transform_frame(g, bn.features)


def test_smoothing_gives_finite_normalised_posteriors_for_any_evidence(bn):
    rng = np.random.default_rng(0)
    for _ in range(20):
        p = bn.posterior(rng.integers(0, NBINS, len(bn.features)))
        assert np.all(np.isfinite(p)) and abs(p.sum() - 1) < 1e-9
    # every feature missing / every feature extreme: still finite
    for v in (MISSING, VHIGH):
        p = bn.posterior(np.full(len(bn.features), v))
        assert np.all(np.isfinite(p))


def test_upstream_cause_beats_loudest_downstream_symptom(bn, df):
    """postgres hang: the webapp is the one erroring, but the belief lands on postgres."""
    g, B = episode_bins(bn, df, "hang:postgres")
    f = BeliefFilter(bn)
    for i, ph in enumerate(g["phase"]):
        f.predict()
        f.update(B[i])
    m = bn.marginals(f.b)
    assert m["postgres"].get("hang", 0) > 0.9
    assert m["webapp"].get("healthy", 0) > 0.9


def test_filter_returns_to_healthy_after_the_fault_clears(bn, df):
    g, B = episode_bins(bn, df, "cache_full:redis")
    healthy = bn.disc.transform_frame(df[df["phase"] == "pre"].head(8), bn.features)
    f = BeliefFilter(bn)
    for row in B[-4:]:
        f.predict()
        f.update(row)
    assert hyp_str(bn.hyps[int(f.b.argmax())]) == "redis:cache"
    f.predict("flush_cache", "redis")
    for row in healthy[:4]:
        f.update(row)
        f.predict()
    assert bn.hyps[int(f.b.argmax())] == frozenset()


def test_new_service_gets_cause_node_from_pooled_templates(bn, df):
    entries = TRAIN_TOPOLOGY + [{"name": "api", "labels": {"selfheal.managed": "true",
                                 "selfheal.priority": "high", "selfheal.depends_on": "postgres"}}]
    topo = from_labels(entries)
    bn.compile(topo)
    try:
        assert "api" in bn.svc_states and "crash" in bn.svc_states["api"]
        assert any(f.startswith("api_") for f in bn.features)
        healthy = df[df["phase"] == "pre"].iloc[0].to_dict()
        obs = {f: healthy.get(f) for f in bn.features}
        for f in bn.features:                  # api's container vanished: its metrics are gone
            if f.startswith("api_"):
                obs[f] = 0 if "_log_" in f else None
        p = bn.posterior(bn.bins(obs))
        assert np.all(np.isfinite(p))
        top = hyp_str(bn.hyps[int(p.argmax())])
        assert top.startswith("api:"), top
    finally:
        bn.compile(from_labels(TRAIN_TOPOLOGY))


def test_save_load_roundtrip(bn, tmp_path, topo):
    path = tmp_path / "m.json"
    bn.save(path)
    bn2 = BNDiagnosis.load(path).compile(topo)
    x = np.full(len(bn.features), 2)
    assert np.allclose(bn.loglik(x), bn2.loglik(x))
