Simulator, seeds [0, 1, 2, 3, 4], temper 3.0

| policy | mttr_s | recovered_pct | downtime_s | unnecessary_per_incident | actions_per_episode | false_alarm_actions | disrupted_legit | first_action_target_pct | rca_exact_pct | rca_service_pct |
|---|---|---|---|---|---|---|---|---|---|---|
| bn_meu | 18.7 ± 2.0 | 99.5 ± 1.2 | 22.4 ± 2.0 | 0.2 ± 0.1 | 1.0 ± 0.0 | 1.4 ± 2.2 | 0.0 ± 0.0 | 94.1 ± 3.0 | 71.2 ± 2.8 | 77.8 ± 2.0 |
| docker_restart | 166.6 ± 3.0 | 7.7 ± 1.7 | 93.2 ± 10.5 | 0.0 ± 0.0 | 0.1 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 | — | — |
| random_policy | 108.0 ± 7.4 | 67.7 ± 4.9 | 65.9 ± 9.3 | 11.3 ± 1.4 | 8.9 ± 0.6 | 0.0 ± 0.0 | 30.8 ± 9.0 | 34.5 ± 7.3 | — | — |
| threshold_rules | 149.1 ± 3.5 | 19.1 ± 2.3 | 86.7 ± 8.3 | 3.5 ± 0.5 | 2.8 ± 0.2 | 0.0 ± 0.0 | 6.4 ± 5.7 | 61.3 ± 5.0 | — | — |
