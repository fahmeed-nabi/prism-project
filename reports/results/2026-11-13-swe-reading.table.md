## Reading tasks on SWE-bench repositories: 10 instances x locate/review x 3 conditions x 2 reps (Nov 12-13, 2026)

Δ is the paired ratio of means; **bold** when the CI excludes 0. "Planner decisions" are the choices behind a Planner cell's effect (**none**: the cell is a baseline in disguise). "Δ w/o subagents" compares only runs where the agent spawned no subagent (unpaired, no CI).

| task | harness | condition | n | success | cost $ | Δcost vs C0_recheck7 [95% CI] | Planner decisions | subagent runs | Δ w/o subagents | cache hit | calls | peak ctx | transforms | local saved | saved vs native | debt tok | expands | wall s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| swe_locate_pallets__flask-5014 | claude_code | C0_recheck7 | 2 | 100% | 0.1913 | — | — | 0/2 | — | 87% | 5.5 | 33,384 | 0.0 | 0 | 0 | 0 | 0.0 | 25.5 |
| swe_locate_pallets__flask-5014 | claude_code | C11_planner_idle | 2 | 100% | 0.2366 | +23.7% [-17, +64] | **none** | 2/2 | — | 86% | 9.5 | 34,056 | 0.0 | 0 | 0 | 0 | 0.0 | 41.8 |
| swe_locate_pallets__flask-5014 | claude_code | C11_planner_v5 | 2 | 100% | 0.1672 | -12.6% [-62, +36] | **none** | 1/2 | -30.6% | 88% | 6.0 | 33,824 | 0.0 | 0 | 0 | 0 | 0.0 | 33.5 |
| swe_locate_psf__requests-5414 | claude_code | C0_recheck7 | 2 | 100% | 0.1493 | — | — | 0/2 | — | 93% | 5.5 | 34,486 | 0.0 | 0 | 0 | 0 | 0.0 | 40.5 |
| swe_locate_psf__requests-5414 | claude_code | C11_planner_idle | 2 | 100% | 0.1308 | -12.4% [-26, +1] | **none** | 0/2 | -12.4% | 92% | 4.5 | 34,062 | 0.0 | 0 | 0 | 0 | 0.0 | 32.8 |
| swe_locate_psf__requests-5414 | claude_code | C11_planner_v5 | 2 | 100% | 0.1328 | **-11.1% [-18, -4]** | **none** | 0/2 | -11.1% | 92% | 4.5 | 34,330 | 0.0 | 0 | 0 | 0 | 0.0 | 33.4 |
| swe_locate_pylint-dev__pylint-4970 | claude_code | C0_recheck7 | 2 | 100% | 0.3496 | — | — | 2/2 | — | 86% | 11.0 | 39,639 | 0.0 | 0 | 0 | 0 | 0.0 | 109.9 |
| swe_locate_pylint-dev__pylint-4970 | claude_code | C11_planner_idle | 2 | 100% | 0.2485 | **-28.9% [-39, -18]** | would m1b_pd_out 2 (2/2 runs) | 2/2 | — | 81% | 6.5 | 34,315 | 0.0 | 0 | 0 | 0 | 0.0 | 108.1 |
| swe_locate_pylint-dev__pylint-4970 | claude_code | C11_planner_v5 | 2 | 100% | 0.3088 | -11.7% [-29, +6] | m1b_pd_out 2 (2/2 runs) | 2/2 | — | 93% | 13.5 | 36,676 | 1.0 | 7,300 | 7,300 | 5,261 | 2.0 | 136.5 |
| swe_locate_pylint-dev__pylint-6903 | claude_code | C0_recheck7 | 2 | 100% | 0.1065 | — | — | 0/2 | — | 88% | 3.0 | 34,130 | 0.0 | 0 | 0 | 0 | 0.0 | 34.4 |
| swe_locate_pylint-dev__pylint-6903 | claude_code | C11_planner_idle | 2 | 100% | 0.1065 | +0.0% [-1, +1] | **none** | 0/2 | +0.0% | 88% | 3.0 | 34,116 | 0.0 | 0 | 0 | 0 | 0.0 | 26.2 |
| swe_locate_pylint-dev__pylint-6903 | claude_code | C11_planner_v5 | 2 | 100% | 0.1076 | +1.0% [-1, +3] | **none** | 0/2 | +1.0% | 88% | 3.0 | 34,180 | 0.0 | 0 | 0 | 0 | 0.0 | 29.4 |
| swe_locate_pytest-dev__pytest-10081 | claude_code | C0_recheck7 | 2 | 100% | 0.3414 | — | — | 2/2 | — | 81% | 7.5 | 35,800 | 0.0 | 0 | 0 | 0 | 0.0 | 124.8 |
| swe_locate_pytest-dev__pytest-10081 | claude_code | C11_planner_idle | 2 | 100% | 0.3300 | -3.3% [-37, +31] | would m1b_pd_out 3 (2/2 runs) | 2/2 | — | 85% | 8.5 | 36,774 | 0.0 | 0 | 0 | 0 | 0.0 | 122.3 |
| swe_locate_pytest-dev__pytest-10081 | claude_code | C11_planner_v5 | 2 | 100% | 0.3097 | -9.3% [-34, +16] | m1b_pd_out 5 (2/2 runs) | 2/2 | — | 87% | 9.0 | 37,552 | 2.5 | 6,054 | 6,054 | 5,418 | 3.5 | 92.2 |
| swe_locate_pytest-dev__pytest-7432 | claude_code | C0_recheck7 | 2 | 100% | 0.1177 | — | — | 0/2 | — | 91% | 4.0 | 33,822 | 0.0 | 0 | 0 | 0 | 0.0 | 21.4 |
| swe_locate_pytest-dev__pytest-7432 | claude_code | C11_planner_idle | 2 | 100% | 0.1158 | **-1.7% [-3, -0]** | **none** | 0/2 | -1.7% | 91% | 4.0 | 33,793 | 0.0 | 0 | 0 | 0 | 0.0 | 20.0 |
| swe_locate_pytest-dev__pytest-7432 | claude_code | C11_planner_v5 | 2 | 100% | 0.1186 | **+0.8% [+0, +1]** | **none** | 0/2 | +0.8% | 91% | 4.0 | 33,868 | 0.0 | 0 | 0 | 0 | 0.0 | 22.2 |
| swe_locate_pytest-dev__pytest-7521 | claude_code | C0_recheck7 | 2 | 100% | 0.2099 | — | — | 0/2 | — | 94% | 8.0 | 38,268 | 0.0 | 0 | 0 | 0 | 0.0 | 49.1 |
| swe_locate_pytest-dev__pytest-7521 | claude_code | C11_planner_idle | 2 | 100% | 0.2525 | **+20.3% [+15, +26]** | would m1b_pd_out 1, would leave 1 (2/2 runs) | 1/2 | -11.0% | 90% | 7.5 | 38,608 | 0.0 | 0 | 0 | 0 | 0.0 | 75.8 |
| swe_locate_pytest-dev__pytest-7521 | claude_code | C11_planner_v5 | 2 | 100% | 0.3406 | **+62.2% [+30, +94]** | m1b_pd_out 2 (2/2 runs) | 2/2 | — | 87% | 10.5 | 37,973 | 1.0 | 6,222 | 6,222 | 5,914 | 2.0 | 81.6 |
| swe_locate_sphinx-doc__sphinx-8721 | claude_code | C0_recheck7 | 2 | 100% | 0.1374 | — | — | 0/2 | — | 89% | 4.0 | 36,570 | 0.0 | 0 | 0 | 0 | 0.0 | 28.3 |
| swe_locate_sphinx-doc__sphinx-8721 | claude_code | C11_planner_idle | 2 | 100% | 0.2523 | **+83.6% [+61, +106]** | would m1b_pd_out 2 (2/2 runs) | 2/2 | — | 79% | 6.0 | 35,616 | 0.0 | 0 | 0 | 0 | 0.0 | 67.0 |
| swe_locate_sphinx-doc__sphinx-8721 | claude_code | C11_planner_v5 | 2 | 100% | 0.1530 | **+11.4% [+4, +19]** | m1b_pd_out 2 (2/2 runs) | 0/2 | +11.4% | 91% | 5.0 | 36,810 | 1.0 | 1,833 | 1,833 | 2,012 | 1.0 | 33.9 |
| swe_locate_sphinx-doc__sphinx-9258 | claude_code | C0_recheck7 | 2 | 100% | 0.3154 | — | — | 2/2 | — | 89% | 11.0 | 34,788 | 0.0 | 0 | 0 | 0 | 0.0 | 102.1 |
| swe_locate_sphinx-doc__sphinx-9258 | claude_code | C11_planner_idle | 2 | 0% | 0.4436 | **+40.7% [+10, +71]** | **none** | 2/2 | — | 93% | 16.5 | 38,783 | 0.0 | 0 | 0 | 0 | 0.0 | 172.1 |
| swe_locate_sphinx-doc__sphinx-9258 | claude_code | C11_planner_v5 | 2 | 100% | 0.4732 | **+50.0% [+20, +80]** | m1b_pd_out 3 (2/2 runs) | 2/2 | — | 94% | 17.0 | 42,664 | 1.5 | 2,994 | 2,994 | 3,577 | 2.5 | 192.1 |
| swe_locate_sphinx-doc__sphinx-9591 | claude_code | C0_recheck7 | 2 | 50% | 0.2908 | — | — | 2/2 | — | 90% | 10.5 | 34,515 | 0.0 | 0 | 0 | 0 | 0.0 | 84.1 |
| swe_locate_sphinx-doc__sphinx-9591 | claude_code | C11_planner_idle | 2 | 100% | 0.3485 | **+19.8% [+14, +26]** | **none** | 2/2 | — | 93% | 15.0 | 35,432 | 0.0 | 0 | 0 | 0 | 0.0 | 109.8 |
| swe_locate_sphinx-doc__sphinx-9591 | claude_code | C11_planner_v5 | 2 | 100% | 0.3342 | +14.9% [-23, +53] | **none** | 2/2 | — | 94% | 16.0 | 33,723 | 0.0 | 0 | 0 | 0 | 0.0 | 103.1 |
| swe_review_pallets__flask-5014 | claude_code | C0_recheck7 | 2 | 100% | 0.1284 | — | — | 0/2 | — | 89% | 4.0 | 36,004 | 0.0 | 0 | 0 | 0 | 0.0 | 25.0 |
| swe_review_pallets__flask-5014 | claude_code | C11_planner_idle | 2 | 100% | 0.1285 | +0.1% [-17, +18] | would leave 1 (1/2 runs) | 0/2 | +0.1% | 88% | 3.5 | 36,722 | 0.0 | 0 | 0 | 0 | 0.0 | 26.6 |
| swe_review_pallets__flask-5014 | claude_code | C11_planner_v5 | 2 | 100% | 0.1306 | +1.7% [-1, +5] | leave 1 (1/2 runs) | 0/2 | +1.7% | 90% | 4.0 | 36,190 | 0.0 | 0 | 0 | 0 | 0.0 | 25.7 |
| swe_review_psf__requests-5414 | claude_code | C0_recheck7 | 2 | 100% | 0.1220 | — | — | 0/2 | — | 92% | 4.5 | 34,089 | 0.0 | 0 | 0 | 0 | 0.0 | 24.8 |
| swe_review_psf__requests-5414 | claude_code | C11_planner_idle | 2 | 100% | 0.1169 | -4.2% [-8, +0] | **none** | 0/2 | -4.2% | 91% | 4.0 | 33,894 | 0.0 | 0 | 0 | 0 | 0.0 | 22.7 |
| swe_review_psf__requests-5414 | claude_code | C11_planner_v5 | 2 | 100% | 0.1155 | **-5.4% [-9, -1]** | **none** | 0/2 | -5.4% | 91% | 4.0 | 34,026 | 0.0 | 0 | 0 | 0 | 0.0 | 23.5 |
| swe_review_pylint-dev__pylint-4970 | claude_code | C0_recheck7 | 2 | 100% | 0.1242 | — | — | 0/2 | — | 88% | 3.5 | 35,616 | 0.0 | 0 | 0 | 0 | 0.0 | 60.4 |
| swe_review_pylint-dev__pylint-4970 | claude_code | C11_planner_idle | 2 | 100% | 0.1304 | **+5.0% [+2, +8]** | would leave 2 (2/2 runs) | 0/2 | +5.0% | 90% | 4.0 | 35,988 | 0.0 | 0 | 0 | 0 | 0.0 | 51.9 |
| swe_review_pylint-dev__pylint-4970 | claude_code | C11_planner_v5 | 2 | 100% | 0.1427 | **+14.9% [+6, +24]** | leave 1 (1/2 runs) | 0/2 | +14.9% | 87% | 3.5 | 38,670 | 0.0 | 0 | 0 | 0 | 0.0 | 78.8 |
| swe_review_pylint-dev__pylint-6903 | claude_code | C0_recheck7 | 2 | 100% | 0.0966 | — | — | 0/2 | — | 89% | 3.0 | 33,068 | 0.0 | 0 | 0 | 0 | 0.0 | 31.8 |
| swe_review_pylint-dev__pylint-6903 | claude_code | C11_planner_idle | 2 | 100% | 0.0961 | -0.5% [-1, +0] | **none** | 0/2 | -0.5% | 89% | 3.0 | 33,040 | 0.0 | 0 | 0 | 0 | 0.0 | 21.1 |
| swe_review_pylint-dev__pylint-6903 | claude_code | C11_planner_v5 | 2 | 100% | 0.0991 | **+2.6% [+2, +3]** | **none** | 0/2 | +2.6% | 89% | 3.0 | 33,162 | 0.0 | 0 | 0 | 0 | 0.0 | 47.8 |
| swe_review_pytest-dev__pytest-10081 | claude_code | C0_recheck7 | 2 | 100% | 0.1249 | — | — | 0/2 | — | 92% | 4.5 | 34,411 | 0.0 | 0 | 0 | 0 | 0.0 | 23.6 |
| swe_review_pytest-dev__pytest-10081 | claude_code | C11_planner_idle | 2 | 100% | 0.1293 | +3.5% [-5, +12] | **none** | 0/2 | +3.5% | 93% | 5.0 | 33,986 | 0.0 | 0 | 0 | 0 | 0.0 | 25.7 |
| swe_review_pytest-dev__pytest-10081 | claude_code | C11_planner_v5 | 2 | 100% | 0.1183 | **-5.3% [-8, -3]** | **none** | 0/2 | -5.3% | 91% | 4.0 | 34,094 | 0.0 | 0 | 0 | 0 | 0.0 | 23.5 |
| swe_review_pytest-dev__pytest-7432 | claude_code | C0_recheck7 | 2 | 100% | 0.1241 | — | — | 0/2 | — | 86% | 3.0 | 36,604 | 0.0 | 0 | 0 | 0 | 0.0 | 20.4 |
| swe_review_pytest-dev__pytest-7432 | claude_code | C11_planner_idle | 2 | 100% | 0.1231 | -0.8% [-2, +0] | would leave 2 (2/2 runs) | 0/2 | -0.8% | 86% | 3.0 | 36,598 | 0.0 | 0 | 0 | 0 | 0.0 | 19.8 |
| swe_review_pytest-dev__pytest-7432 | claude_code | C11_planner_v5 | 2 | 100% | 0.1237 | -0.3% [-1, +1] | leave 2 (2/2 runs) | 0/2 | -0.3% | 86% | 3.0 | 36,586 | 0.0 | 0 | 0 | 0 | 0.0 | 20.7 |
| swe_review_pytest-dev__pytest-7521 | claude_code | C0_recheck7 | 2 | 100% | 0.1665 | — | — | 0/2 | — | 94% | 6.5 | 36,590 | 0.0 | 0 | 0 | 0 | 0.0 | 33.3 |
| swe_review_pytest-dev__pytest-7521 | claude_code | C11_planner_idle | 2 | 100% | 0.1508 | -9.5% [-19, +0] | **none** | 0/2 | -9.5% | 93% | 5.5 | 36,031 | 0.0 | 0 | 0 | 0 | 0.0 | 32.5 |
| swe_review_pytest-dev__pytest-7521 | claude_code | C11_planner_v5 | 2 | 100% | 0.1492 | **-10.4% [-12, -8]** | leave 1 (1/2 runs) | 0/2 | -10.4% | 93% | 5.5 | 35,776 | 0.0 | 0 | 0 | 0 | 0.0 | 30.5 |
| swe_review_sphinx-doc__sphinx-8721 | claude_code | C0_recheck7 | 2 | 100% | 0.1036 | — | — | 0/2 | — | 88% | 3.0 | 34,166 | 0.0 | 0 | 0 | 0 | 0.0 | 17.1 |
| swe_review_sphinx-doc__sphinx-8721 | claude_code | C11_planner_idle | 2 | 100% | 0.1035 | -0.1% [-1, +1] | **none** | 0/2 | -0.1% | 88% | 3.0 | 34,173 | 0.0 | 0 | 0 | 0 | 0.0 | 16.8 |
| swe_review_sphinx-doc__sphinx-8721 | claude_code | C11_planner_v5 | 2 | 100% | 0.1042 | +0.6% [-0, +1] | **none** | 0/2 | +0.6% | 88% | 3.0 | 34,183 | 0.0 | 0 | 0 | 0 | 0.0 | 18.5 |
| swe_review_sphinx-doc__sphinx-9258 | claude_code | C0_recheck7 | 2 | 100% | 0.1272 | — | — | 0/2 | — | 92% | 4.5 | 34,480 | 0.0 | 0 | 0 | 0 | 0.0 | 30.3 |
| swe_review_sphinx-doc__sphinx-9258 | claude_code | C11_planner_idle | 2 | 50% | 0.1608 | +26.4% [-13, +66] | **none** | 0/2 | +26.4% | 93% | 6.0 | 35,865 | 0.0 | 0 | 0 | 0 | 0.0 | 39.5 |
| swe_review_sphinx-doc__sphinx-9258 | claude_code | C11_planner_v5 | 2 | 100% | 0.1216 | -4.4% [-13, +4] | **none** | 0/2 | -4.4% | 92% | 4.5 | 33,804 | 0.0 | 0 | 0 | 0 | 0.0 | 28.6 |
| swe_review_sphinx-doc__sphinx-9591 | claude_code | C0_recheck7 | 2 | 100% | 0.1409 | — | — | 0/2 | — | 93% | 5.5 | 34,849 | 0.0 | 0 | 0 | 0 | 0.0 | 29.1 |
| swe_review_sphinx-doc__sphinx-9591 | claude_code | C11_planner_idle | 2 | 100% | 0.2071 | **+46.9% [+40, +54]** | **none** | 0/2 | +46.9% | 94% | 8.0 | 39,429 | 0.0 | 0 | 0 | 0 | 0.0 | 45.7 |
| swe_review_sphinx-doc__sphinx-9591 | claude_code | C11_planner_v5 | 2 | 100% | 0.1465 | +4.0% [-2, +10] | leave 1 (1/2 runs) | 0/2 | +4.0% | 92% | 5.0 | 36,576 | 0.0 | 0 | 0 | 0 | 0.0 | 27.7 |
