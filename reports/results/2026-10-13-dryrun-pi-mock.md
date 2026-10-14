# Offline dry run, Pi, 2026-10-13

> **Pipeline validation, not an experiment.** Mock upstream, scripted trajectories (translated to Pi's tools), estimated token counts, priced at Claude Sonnet 4.5 rates (a model Pi 0.73.1 knows). Don't compare dollar figures with the Claude Code dry run, which used Sonnet 5.5 rates. Token counts are comparable as orders of magnitude.

**Setup:** 4 tasks × 5 conditions (C0, C1, C4, C5, C6) × Pi 0.73.1 × 1 rep = 20 runs.

```
prism bench run --mock --harnesses pi --tasks log_triage,data_analysis,repo_qa,bug_fix \
  --conditions C0_baseline,C1_pdout,C4_offload,C5_cache,C6_stack --model claude-sonnet-4-5
```

## Validation

| Check | Result |
|---|---|
| Runs completed / checker passed | 20 / 20 |
| Adapter errors | 0 |
| Bridge overhead per tool event | median 26 ms, p95 221 ms (p95 includes M3 worker calls and Headroom) |
| Failed test run compressed without a wrapper (bug_fix, C1/C4) | yes |
| M3 worker calls priced under the same run (C6) | yes |

## Input tokens per run: Pi vs. Claude Code (same scripted trajectories)

| Task | Pi C0 | Pi C1 (PD-Out) | Pi C4 (offload) | Claude Code C0 | Claude Code C1 | Claude Code C4 |
|---|---|---|---|---|---|---|
| log_triage | 47,537 | 16,455 (−65%) | 13,716 (−71%) | 113,572 | 120,080 (+6%) | 117,346 (+3%) |
| bug_fix | 59,092 | 15,816 (−73%) | 17,783 (−70%) | 149,605 (C0_wrap: 141,377) | 145,469 | 147,200 |
| data_analysis | 25,948 | 5,901 (−77%) | 20,040 (−23%) | 83,017 | 83,010 | 83,013 |
| repo_qa | 9,126 | 9,119 | 9,122 | 112,749 | 112,741 | 112,746 |

## What it shows

1. **The harness's own footprint dominates.** On identical trajectories, Claude Code consumes 2.5–12× more input tokens than Pi. Most of it is Claude Code's fixed prefix (system prompt + 28 tool schemas, ~30K tokens) resent on every call. Prompt caching makes that prefix cheap but not free, so PrismBench should report the harness baseline next to module effects.
2. **Module benefit depends on the harness's native truncation.** Pi truncates large outputs to 50KB / 2,000 lines and sends that much to the model, so Prism's output modules cut 65–77% of input on output-heavy tasks. Claude Code sends a ~2KB preview of large Bash outputs, leaving nothing to save on size there. The same module, with the same config and the same code, is a large win in one harness and neutral in the other. This is the RQ5 question, and the pilot should measure it live.
3. **Delegation moves tokens to the cheap model.** In log_triage C6, M3 sent the full log (~110K tokens) to the worker. Total input went up 2.5×, but total cost stayed at C0's level, because the worker's tokens are priced at Haiku 5.5 rates. Whether this is a win depends on the worker report's quality (recovery debt), which only live runs show.

## Table

See [2026-10-13-dryrun-pi-mock.table.md](2026-10-13-dryrun-pi-mock.table.md).
