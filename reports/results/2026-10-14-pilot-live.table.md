## Live pilot (Claude Code, Sonnet 4.6, Pro login)

| task | harness | condition | n | success | cost $ | Δcost vs C0 | cache hit | calls | peak ctx | local saved | debt tok | expands | wall s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bug_fix | claude_code | C0_baseline | 1 | 100% | 0.1382 | +0.0% | 95% | 5.0 | 38,068 | 0 | 0 | 0.0 | 28.3 |
| bug_fix | claude_code | C0_wrap | 1 | 100% | 0.1330 | -3.7% | 96% | 5.0 | 35,912 | 0 | 0 | 0.0 | 31.7 |
| bug_fix | claude_code | C1_pdout | 1 | 100% | 0.1060 | -23.3% | 96% | 5.0 | 35,384 | 9,943 | 91 | 0.0 | 18.8 |
| bug_fix | claude_code | C4_offload | 1 | 100% | 0.1411 | +2.1% | 95% | 5.0 | 37,994 | 9,532 | 0 | 0.0 | 32.3 |
| bug_fix | claude_code | C6_stack | 1 | 100% | 0.1011 | -26.9% | 96% | 5.0 | 35,035 | 9,952 | 0 | 0.0 | 18.0 |
| data_analysis | claude_code | C0_baseline | 1 | 100% | 0.1118 | +0.0% | 97% | 6.0 | 33,659 | 0 | 0 | 0.0 | 27.1 |
| data_analysis | claude_code | C1_pdout | 1 | 100% | 0.1051 | -6.0% | 97% | 6.0 | 33,417 | 0 | 0 | 0.0 | 25.7 |
| data_analysis | claude_code | C3_delegate | 1 | 100% | 0.1075 | -3.9% | 97% | 6.0 | 33,474 | 0 | 0 | 0.0 | 35.0 |
| data_analysis | claude_code | C4_offload | 1 | 100% | 0.1065 | -4.7% | 97% | 6.0 | 33,417 | 0 | 0 | 0.0 | 27.4 |
| data_analysis | claude_code | C6_stack | 1 | 100% | 0.1035 | -7.5% | 97% | 6.0 | 33,291 | 0 | 0 | 0.0 | 27.6 |
| log_triage | claude_code | C0_baseline | 2 | 100% | 0.1353 | +0.0% | 94% | 5.0 | 39,214 | 0 | 0 | 0.0 | 26.5 |
| log_triage | claude_code | C3_delegate | 2 | 100% | 0.1191 | -10.7% | 91% | 6.0 | 37,007 | 2,940 | 0 | 0.0 | 31.9 |
| log_triage | claude_code | C4_offload | 1 | 100% | 0.1196 | +2.5% | 96% | 6.0 | 35,526 | 5,707 | 0 | 0.0 | 25.5 |
| many_tool | claude_code | C0_baseline | 1 | 100% | 0.3516 | +0.0% | 75% | 4.0 | 49,775 | 0 | 0 | 0.0 | 13.1 |
| many_tool | claude_code | C1a_router | 1 | 100% | 0.2922 | -16.9% | 82% | 6.0 | 37,157 | 0 | 0 | 0.0 | 22.8 |
| many_tool | claude_code | N_cc_toolsearch | 1 | 100% | 0.1929 | -45.1% | 79% | 5.0 | 25,185 | 0 | 0 | 0.0 | 21.4 |
| repo_qa | claude_code | C0_baseline | 1 | 100% | 0.1660 | +0.0% | 84% | 6.0 | 32,782 | 0 | 0 | 0.0 | 27.5 |
| repo_qa | claude_code | C1_pdout | 1 | 100% | 0.1591 | -4.2% | 94% | 8.0 | 32,771 | 0 | 0 | 0.0 | 49.1 |
| repo_qa | claude_code | C4_offload | 1 | 100% | 0.1167 | -29.7% | 95% | 7.0 | 32,615 | 0 | 0 | 0.0 | 30.2 |
| repo_qa | claude_code | C6_stack | 1 | 100% | 0.0955 | -42.5% | 96% | 5.0 | 34,263 | 0 | 0 | 0.0 | 16.3 |
