from agent import features as F
from agent.actuators.docker_actuator import DockerActuator
from agent.discovery import from_labels
from faults import collect
from simulator.runner import run_episode
from simulator.sim import Pools, SimBackend


def test_live_and_training_features_share_names(df, topo):
    feats = F.feature_list(topo.names)
    assert set(feats) <= set(collect.feature_names(f"{F.WINDOW_S}s"))
    assert set(feats) <= set(df.columns)


def test_sim_observation_has_the_training_columns(df, topo):
    sim = SimBackend(Pools(df.head(400)), fallback=Pools(df), seed=0)
    ep = df.loc[df["label"] == "cache_full:redis", "episode"].iloc[0]
    sim.start(ep, df.loc[(df.episode == ep) & (df.phase == "fault"), "hyp"].iloc[0])
    obs = sim.observe()
    assert set(F.feature_list(topo.names)) <= set(obs)


def _scenario(df, label):
    ep = df.loc[(df["label"] == label) & (df["phase"] == "fault"), "episode"].iloc[0]
    return ep, df.loc[(df.episode == ep) & (df.phase == "fault"), "hyp"].iloc[0]


def test_agent_recovers_where_restart_policy_cannot(df, bn):
    pools = Pools(df)
    for label in ["cache_full:redis", "bad_deploy:webapp", "hang:postgres"]:
        ep, h = _scenario(df, label)
        agent = run_episode("bn_meu", SimBackend(pools, seed=1), ep, h, bn=bn)
        docker = run_episode("docker_restart", SimBackend(pools, seed=1), ep, h)
        assert agent["recovered"], (label, agent)
        assert not docker["recovered"], label
        assert agent["downtime_s"] < docker["downtime_s"]


def test_transcode_is_throttled_not_restarted(df, bn):
    ep = next(e for e, g in df[df.label == "jellyfin_stream:jellyfin"].groupby("episode")
              if g.loc[g.phase == "fault", "jellyfin_cpu_pct"].mean() > 0.3)
    h = df.loc[(df.episode == ep) & (df.phase == "fault"), "hyp"].iloc[0]
    r = run_episode("bn_meu", SimBackend(Pools(df), seed=2), ep, h, bn=bn)
    assert r["disrupted_legit"] == 0
    assert r["recovered"]


def test_actuator_refuses_unmanaged_targets_without_calling_docker():
    topo = from_labels([{"name": "webapp", "labels": {"selfheal.managed": "true"}}])
    act = DockerActuator()
    act._docker = lambda *a: (_ for _ in ()).throw(AssertionError("docker must not be called"))
    assert not act.act("restart_container", "prometheus", topo)["ok"]
    assert not act.act("restart_container", "grafana", topo)["ok"]
    assert act.act("noop", None, topo)["ok"]
