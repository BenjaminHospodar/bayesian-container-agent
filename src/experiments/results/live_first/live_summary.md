| fault | target | params | recovered | mttr_s | downtime_s | first_action | first_top_belief | actions | fixing_action_taken | unnecessary | disrupted_legit | warmup_false_alarms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| crash | redis |  | True | 8.3 | 6.3 | restart_container:redis @5s | redis:crash | 2 | True | 1 | 0 | 0 |
| hang | webapp |  | True | 16.9 | 13.9 | restart_container:webapp @16s | webapp:hang | 2 | True | 1 | 0 | 0 |
| cpu_spike | jellyfin |  | True | 9.6 | 0.0 | restart_container:jellyfin @15s | jellyfin:mem | 1 | True | 0 | 0 | 2 |
| memory_leak | postgres |  | True | 16.7 | 0.0 | redeploy_known_good:webapp @0s | postgres:cpu+webapp:config | 3 | True | 2 | 0 | 0 |
| cache_full | redis |  | True | 4.5 | 4.5 | flush_cache:redis @4s | redis:cache+webapp:cpu | 2 | True | 1 | 0 | 1 |
| net_delay | webapp | delay_ms=524 | False |  | 126.1 | restart_container:postgres @38s | postgres:hang+webapp:net_delay | 2 | False | 2 | 0 | 1 |
| net_partition | redis |  | True | 4.1 | 2.1 | reconnect_network:redis @4s | postgres:cpu+webapp:config | 1 | True | 0 | 0 | 0 |
| bad_config | webapp | variant=db_password | False |  | 122.5 | none | postgres:net_delay+webapp:config | 0 | False | 0 | 0 | 0 |
| bad_deploy | webapp | error_rate=0.45 | False |  | 55.2 | flush_cache:redis @89s | postgres:cpu+webapp:config | 2 | False | 2 | 0 | 0 |
| traffic_spike | webapp |  | True | 0.0 | 0.0 | none | postgres:cpu+webapp:config | 0 |  | 0 | 0 | 0 |
| jellyfin_stream | jellyfin | viewers=3,mode=direct | True | 0.0 | 0.0 | none |  | 0 | False | 0 | 0 | 0 |
