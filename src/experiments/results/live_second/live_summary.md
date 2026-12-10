| fault | target | params | recovered | mttr_s | downtime_s | first_action | first_top_belief | actions | fixing_action_taken | unnecessary | disrupted_legit | warmup_false_alarms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| crash | redis |  | True | 4.4 | 4.4 | restart_container:redis @3s | redis:crash+webapp:deploy | 1 | True | 0 | 0 | 0 |
| hang | webapp |  | True | 15.4 | 13.4 | restart_container:webapp @15s | healthy | 1 | True | 0 | 0 | 0 |
| cpu_spike | jellyfin |  | True | 5.5 | 0.0 | restart_container:jellyfin @11s | jellyfin:cpu | 1 | True | 0 | 0 | 0 |
| memory_leak | postgres |  | True | 21.1 | 0.0 | restart_container:postgres @25s | postgres:mem | 1 | True | 0 | 0 | 0 |
| cache_full | redis |  | True | 1.3 | 1.3 | flush_cache:redis @0s | healthy | 1 | True | 0 | 0 | 1 |
| net_delay | webapp | delay_ms=524 | True | 47.4 | 45.4 | redeploy_known_good:webapp @9s | redis:net_delay+webapp:deploy | 2 | True | 1 | 0 | 0 |
| net_partition | redis |  | True | 2.2 | 2.2 | reconnect_network:redis @2s | redis:net_partition | 1 | True | 0 | 0 | 0 |
| bad_config | webapp | variant=db_password | True | 7.2 | 7.2 | redeploy_known_good:webapp @6s | webapp:config | 1 | True | 0 | 0 | 0 |
| bad_deploy | webapp | error_rate=0.45 | True | 10.4 | 7.3 | redeploy_known_good:webapp @9s | webapp:deploy | 1 | True | 0 | 0 | 0 |
| traffic_spike | webapp |  | False |  | 43.2 | none | webapp:load | 0 |  | 0 | 0 | 0 |
| jellyfin_stream | jellyfin | viewers=3,mode=direct | True | 0.1 | 0.0 | none | healthy | 0 | False | 0 | 0 | 0 |
