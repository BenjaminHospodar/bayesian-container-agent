MTTR counts unrecovered episodes as 120 s. Downtime = seconds of failing probes per round (11 episodes).

| policy | rounds | recovered_pct | mttr_s | downtime_s | unnecessary_per_incident | disrupted_legit | warmup_false_alarms |
|---|---|---|---|---|---|---|---|
| bn_meu | 3 | 100.0 ± 0.0 | 19.3 ± 3.2 | 206.0 ± 29.4 | 0.3 ± 0.1 | 0.0 ± 0.0 | 3.7 ± 1.5 |
| threshold_rules | 3 | 29.6 ± 6.4 | 95.0 ± 2.6 | 663.7 ± 31.4 | 2.4 ± 0.2 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| docker_restart | 3 | 22.2 ± 0.0 | 100.6 ± 3.6 | 712.7 ± 29.9 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| random_policy | 3 | 55.6 ± 19.2 | 80.0 ± 17.4 | 567.4 ± 184.1 | 7.1 ± 1.8 | 1.3 ± 1.5 | 0.7 ± 0.6 |

Recovered % by fault:

| fault | bn_meu | docker_restart | random_policy | threshold_rules |
|---|---|---|---|---|
| bad_config | 100.0 | 0.0 | 67.0 | 0.0 |
| bad_deploy | 100.0 | 0.0 | 100.0 | 0.0 |
| cache_full | 100.0 | 0.0 | 67.0 | 0.0 |
| cpu_spike | 100.0 | 0.0 | 0.0 | 0.0 |
| crash | 100.0 | 100.0 | 100.0 | 100.0 |
| hang | 100.0 | 0.0 | 0.0 | 0.0 |
| jellyfin_stream | 100.0 | 100.0 | 100.0 | 100.0 |
| memory_leak | 100.0 | 100.0 | 67.0 | 100.0 |
| net_delay | 100.0 | 0.0 | 0.0 | 67.0 |
| net_partition | 100.0 | 0.0 | 100.0 | 0.0 |
| traffic_spike | 0.0 | 0.0 | 0.0 | 0.0 |

Mean MTTR (s, recovered only) by fault:

| fault | bn_meu | docker_restart | random_policy | threshold_rules |
|---|---|---|---|---|
| bad_config | 6.3 |  | 20.1 |  |
| bad_deploy | 19.5 |  | 55.8 |  |
| cache_full | 9.4 |  | 60.6 |  |
| cpu_spike | 16.5 |  |  |  |
| crash | 5.7 | 1.2 | 41.8 | 14.9 |
| hang | 20.9 |  |  |  |
| jellyfin_stream | 0.1 | 0.1 | 0.1 | 0.1 |
| memory_leak | 12.6 | 63.9 | 54.0 | 66.3 |
| net_delay | 55.8 |  |  | 20.0 |
| net_partition | 26.8 |  | 52.6 |  |
