from agent.discovery import from_labels


def entry(name, prio="high", deps="", managed="true"):
    return {"name": name, "labels": {"selfheal.managed": managed, "selfheal.priority": prio,
                                      "selfheal.depends_on": deps, "com.docker.compose.service": name}}


def test_only_managed_and_never_observability():
    t = from_labels([entry("webapp", deps="postgres"), entry("postgres"),
                     entry("prometheus"), entry("redis-exporter"), entry("loadgen", managed="false")])
    assert t.names == ["postgres", "webapp"]


def test_new_labelled_service_is_picked_up_without_code_changes():
    base = [entry("webapp", deps="postgres,redis"), entry("postgres"), entry("redis"), entry("jellyfin", "low")]
    t = from_labels(base + [entry("api", "high", "postgres")])
    assert "api" in t.names
    assert t.upstream("api") == ["postgres"]
    assert set(t.dependents("postgres")) == {"webapp", "api"}


def test_edges_to_unmanaged_services_are_dropped_and_upstream_is_transitive():
    t = from_labels([entry("a", deps="b,ghost"), entry("b", deps="c"), entry("c", "low")])
    assert t.services["a"].depends_on == ["b"]
    assert t.upstream("a") == ["b", "c"]
    assert t.impacted_value_priority("c") == "high"      # c is low but feeds high-priority a
