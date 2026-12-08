Simulator, seeds [0, 1, 2, 3, 4], temper 3.0

| policy | mttr_s | recovered_pct | downtime_s | unnecessary_per_incident | actions_per_episode | false_alarm_actions | disrupted_legit | first_action_target_pct | rca_exact_pct | rca_service_pct |
|---|---|---|---|---|---|---|---|---|---|---|
| bn_meu | 13.4 ± 1.5 | 99.5 ± 1.2 | 20.0 ± 2.0 | 0.2 ± 0.2 | 1.0 ± 0.1 | 0.6 ± 1.3 | 0.0 ± 0.0 | 93.9 ± 3.1 | 70.6 ± 3.6 | 77.5 ± 2.3 |
| docker_restart | 166.6 ± 3.0 | 7.7 ± 1.7 | 93.2 ± 10.5 | 0.0 ± 0.0 | 0.1 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 | — | — |
| random_policy | 108.3 ± 7.6 | 67.4 ± 4.8 | 65.0 ± 9.4 | 10.0 ± 1.3 | 8.0 ± 0.6 | 0.0 ± 0.0 | 30.2 ± 8.7 | 34.5 ± 7.3 | — | — |
| threshold_rules | 149.5 ± 3.0 | 18.8 ± 1.9 | 86.5 ± 8.3 | 3.5 ± 0.5 | 2.7 ± 0.2 | 0.0 ± 0.0 | 5.4 ± 5.2 | 61.3 ± 5.0 | — | — |
