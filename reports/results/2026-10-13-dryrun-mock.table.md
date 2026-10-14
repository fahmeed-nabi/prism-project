## Offline dry run, 2026-10-13 (mock upstream, scripted trajectories)

| task | harness | condition | n | success | cost $ | Δcost vs C0 | cache hit | calls | peak ctx | local saved | debt tok | expands | wall s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bug_fix | claude_code | C0_baseline | 1 | 100% | 0.1032 | +0.0% | 79% | 5.0 | 30,829 | 0 | 0 | 0.0 | 4.8 |
| bug_fix | claude_code | C0_wrap | 1 | 100% | 0.0968 | -6.2% | 80% | 5.0 | 28,774 | 0 | 0 | 0.0 | 4.4 |
| bug_fix | claude_code | C1_pdout | 1 | 100% | 0.1000 | -3.1% | 80% | 5.0 | 29,797 | 10,010 | 91 | 0.0 | 4.6 |
| bug_fix | claude_code | C2_masking | 1 | 100% | 0.1032 | +0.0% | 79% | 5.0 | 30,829 | 0 | 0 | 0.0 | 5.0 |
| bug_fix | claude_code | C4_offload | 1 | 100% | 0.1013 | -1.8% | 79% | 5.0 | 30,230 | 9,595 | 91 | 0.0 | 7.8 |
| bug_fix | claude_code | C5_cache | 1 | 100% | 0.0968 | -6.2% | 80% | 5.0 | 28,775 | 0 | 0 | 0.0 | 5.3 |
| bug_fix | claude_code | C6_stack | 1 | 100% | 0.1000 | -3.1% | 80% | 5.0 | 29,797 | 10,010 | 91 | 0.0 | 4.6 |
| data_analysis | claude_code | C0_baseline | 1 | 100% | 0.0820 | +0.0% | 66% | 3.0 | 27,847 | 0 | 0 | 0.0 | 2.1 |
| data_analysis | claude_code | C0_wrap | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,843 | 0 | 0 | 0.0 | 1.8 |
| data_analysis | claude_code | C1_pdout | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,843 | 0 | 0 | 0.0 | 2.1 |
| data_analysis | claude_code | C2_masking | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,845 | 0 | 0 | 0.0 | 2.1 |
| data_analysis | claude_code | C4_offload | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,845 | 0 | 0 | 0.0 | 2.1 |
| data_analysis | claude_code | C5_cache | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,843 | 0 | 0 | 0.0 | 2.3 |
| data_analysis | claude_code | C6_stack | 1 | 100% | 0.0820 | -0.0% | 66% | 3.0 | 27,843 | 0 | 0 | 0.0 | 2.1 |
| log_triage | claude_code | C0_baseline | 1 | 100% | 0.0910 | +0.0% | 74% | 4.0 | 29,056 | 0 | 0 | 0.0 | 4.8 |
| log_triage | claude_code | C0_wrap | 1 | 100% | 0.0910 | -0.0% | 74% | 4.0 | 29,052 | 0 | 0 | 0.0 | 3.7 |
| log_triage | claude_code | C1_pdout | 1 | 100% | 0.0973 | +6.9% | 74% | 4.0 | 31,225 | 102,022 | 0 | 0.0 | 5.5 |
| log_triage | claude_code | C2_masking | 1 | 100% | 0.0910 | +0.0% | 74% | 4.0 | 29,056 | 0 | 0 | 0.0 | 4.0 |
| log_triage | claude_code | C4_offload | 1 | 100% | 0.0947 | +4.0% | 74% | 4.0 | 30,314 | 102,916 | 0 | 0.0 | 4.8 |
| log_triage | claude_code | C5_cache | 1 | 100% | 0.0910 | -0.0% | 74% | 4.0 | 29,053 | 0 | 0 | 0.0 | 3.9 |
| log_triage | claude_code | C6_stack | 1 | 100% | 0.0944 | +3.6% | 74% | 4.0 | 30,202 | 103,036 | 0 | 0.0 | 5.4 |
| repo_qa | claude_code | C0_baseline | 1 | 100% | 0.0906 | +0.0% | 75% | 4.0 | 28,664 | 0 | 0 | 0.0 | 2.8 |
| repo_qa | claude_code | C0_wrap | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,660 | 0 | 0 | 0.0 | 2.7 |
| repo_qa | claude_code | C1_pdout | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,660 | 0 | 0 | 0.0 | 3.0 |
| repo_qa | claude_code | C2_masking | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,662 | 0 | 0 | 0.0 | 2.8 |
| repo_qa | claude_code | C4_offload | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,662 | 0 | 0 | 0.0 | 2.6 |
| repo_qa | claude_code | C5_cache | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,660 | 0 | 0 | 0.0 | 2.7 |
| repo_qa | claude_code | C6_stack | 1 | 100% | 0.0906 | -0.0% | 75% | 4.0 | 28,660 | 0 | 0 | 0.0 | 2.6 |
