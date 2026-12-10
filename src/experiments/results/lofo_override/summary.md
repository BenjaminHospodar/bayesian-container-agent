LOFO (temper 3.0, seed 0, cooldown_override 2.0)

| held_out | test_episodes | fault_rows | localization_pct | anomaly_pct | remediation_pct | sim_mttr_s | mapped_to |
|---|---|---|---|---|---|---|---|
| crash | 17 | 102 | 41.2 | 100.0 | 82.4 | 58.8 | multi 59%, unknown 24%, mem 18% |
| hang | 28 | 166 | 24.7 | 100.0 | 100.0 | 15.9 | multi 75%, net_delay 25% |
| cpu_spike | 31 | 182 | 80.2 | 100.0 | 100.0 | 16.8 | mem 45%, transcode 35%, multi 20% |
| memory_leak | 19 | 114 | 17.5 | 98.2 | 94.7 | 67.4 | multi 81%, crash 12%, unknown 3%, transcode 3% |
| cache_full | 17 | 100 | 0.0 | 100.0 | 100.0 | 5.0 | multi 100% |
| net_delay | 13 | 77 | 39.0 | 100.0 | 100.0 | 32.3 | multi 45%, hang 39%, cpu 16% |
| net_partition | 23 | 137 | 0.0 | 100.0 | 100.0 | 80.4 | multi 100% |
| bad_config | 24 | 142 | 0.0 | 100.0 | 95.8 | 24.8 | multi 100% |
| bad_deploy | 22 | 129 | 84.5 | 100.0 | 100.0 | 40.7 | config 84%, multi 16% |
| traffic_spike | 26 | 157 | 0.0 | 100.0 | 0.0 |  | multi 100% |
| jellyfin_stream | 20 | 117 | 58.1 | 78.6 | 0.0 | 10.0 | unknown 39%, healthy 21%, multi 21%, cpu 19% |
