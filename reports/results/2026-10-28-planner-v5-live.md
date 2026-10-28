# Planner v5 (C11) and v4 (C10) live, 2026-10-27 to 10-28

**Setup:**
- **C11** = M3 + M1b + M4 under Planner v5: v4's options plus outcome priors on [priors_v5.json](../../prism/planner/priors_v5.json) ([replay page](2026-10-27-planner-v5-replay.md), F38–F39). **C10** = Planner v4 (the token accounting with a diff class, size-aware recovery and turns priced from telemetry; [F36](2026-10-27-planner-v3-live.md)), as a control on the two diff and two log tasks.
- **C0_recheck5**: the unmodified harness, interleaved with both (same task, same rep, minutes apart).
- 8 tasks × (baseline + v5) + 4 tasks × v4 = **100 live runs**, Claude Code 2.1.274, Sonnet 4.6, claude.ai Pro login, API-equivalent costs. Plan: [plans/planner-v5-cc.json](../../plans/planner-v5-cc.json).
- Δ is the paired ratio of means with a 95% bootstrap CI; **bold** = the CI excludes 0. Full table with the decisions behind each cell: [2026-10-28-planner-v5.table.md](2026-10-28-planner-v5.table.md).

```
prism bench run --plan plans/planner-v5-cc.json --out runs/planner-v5 --resume
prism bench report runs/planner-v5 --baseline C0_recheck5 --conditions C11_planner_v5,C10_planner_v4
```

**Execution:** 100/100 runs succeeded. Every Prism run answered correctly; the one wrong answer of the batch is a baseline run (`sla_credit` r0). $24.99 API-equivalent, 113 minutes of agent time in about two hours, no usage-window pause.

## Headline

| Task | C0_recheck5 | v5 (C11) | Δ vs. same-time baseline | v5's decisions | v3 (C9, last batch) | v4 (C10, this batch) |
|---|---|---|---|---|---|---|
| `doc_qa` | $0.374 | $0.135 | **−64.0% [−79, −51]** | M3 on both reads, 10/10 | −61% | — |
| `lock_leak` | $0.283 | $0.132 | **−53.3% [−76, −21]** | M3 on the 13K logs and the grep, leave 1 | −31% n.s. | **−38%** |
| `diff_review` | $0.469 | $0.293 | **−37.4% [−62, −10]** | **left the persisted diff 5/5, M3 on 8 of 11 read-backs** | **+38%** | −0.5% n.s. |
| `sla_credit` | $0.321 | $0.201 | **−37.3% [−43, −30]** | M3 on all three documents, 15/15 | −39% | — |
| `api_changes` | $0.334 | $0.257 | **−23.0% [−38, −11]** | left the diffs, M3 twice | −32% | −28% n.s. |
| `bug_fix` | $0.148 | $0.126 | **−15.4% [−22, −11]** | M1b on the test output, 5/5 | −20% | — |
| `log_triage` | $0.239 | $0.147 | −38.7% [−116, +1] | left the small logs, M3 on two | −10% n.s. | **−43%** |
| `suite_fix` | $0.286 | $0.236 | −17.5% [−38, +12] | M1b on the test file, 7 in 5 runs | −34% | — |

## Findings

### F40: Priced by measured outcomes, the Planner saves on every task, and the `diff_review` regression is gone

Six of eight tasks are significant savings and the other two point the same way. The replay's three predictions (F39) hold live:
- **`diff_review`:** v5 leaves the natively persisted diff alone in every run and delegates the read-backs (8 of 11; on the other three M3 declined its turn and the output stayed). −37% against the same-time baseline, where v3 lost 38% by summarizing the diff and v4 broke even by leaving the read-backs too. This is C7's −42% (F24) recovered by measurement rather than by v1's borrowed belief. Replaying C11's 72 logged decisions under its own priors reproduces 70 of them; the two exceptions are those declined turns.
- **Documents:** `doc_qa` −64% and `sla_credit` −37%, M3 in every decision, matching M3 alone (−62%, −34%) as in C9.
- **`lock_leak`:** −53%, the first significant result on this task by any configuration. v5 delegates the 13K-token log reads and the 9K grep, where v3 offloaded some and left others.

The three n.s. cells are the three cheapest baselines, where run-to-run noise is the size of the effect: `log_triage`'s baseline had one $0.46 run (a cold cache, F27), and `suite_fix`'s saving is −17% at n = 5 against −34% last batch.

The hindsight-best single module (F24) averaged −44% on the five original tasks against the original baseline. v5 averages **−35%** on those five and **−36%** on all eight against its same-time baseline, with one Planner and one set of priors, where v3 averaged −17% on the five (the `diff_review` loss included) and v1 −33%. The gap to hindsight is now the size of one noisy cell (`suite_fix`, −17% this batch, −34% last).

### F41: v4 is the fail-safe control it was predicted to be

v4 prices every option from parts, with turns at their measured cost. On `diff_review` it leaves everything alone (15 of 15 decisions) and lands at −0.5%: no loss where v3 lost 38%, no gain where v5 gains 37%. The parts cannot price the read-back delegation, because its benefit (the turns the agent does not take when a worker's report answers the question) is not a token count (F37). On the log tasks v4 and v5 are within each other's intervals (−38%/−53% on `lock_leak`, −43%/−39% on `log_triage`), v4 by offloading, v5 by delegating.

## Where this leaves the Planner

| Version | What it prices | Five original tasks, mean Δ | What it missed |
|---|---|---|---|
| v1 (C7) | token accounting, priors from 237 runs | −33% | delegation overcharged (F25); borrowed beliefs out of sample (F26) |
| v3 (C9) | + the no-op's own re-reads | −17% (the +38% loss included) | one class pooled, turns priced at a third (F36) |
| v4 (C10) | + diff class, size, measured turns | fail-safe on diffs | the read-back's benefit is not a token count (F37) |
| **v5 (C11)** | **+ measured outcomes per (module, class)** | **−35%** | logs: effect per class is size-blind (F38) |
| hindsight best single module | — | −44% | known only after running every module |

(v1 and the hindsight best are against the original C0; v3 and v5 against their same-time baselines.)

## Next

- **Real benchmarks.** Every number above is on PrismBench's synthetic tasks, and v5's priors come from them. The outcome priors need real workloads to be calibrated and tested on: a SWE-bench Verified slice (plan §7.1) and real repositories' documents, logs and diffs.
- **Size-aware outcome priors**, once a class has enough runs across sizes (the logs, F38).
- **Reference runs** (Headroom `wrap`, RTK, context-mode) for RQ1, now that the Planner is stable.
- **The demo's benchmark view** shows a chosen Planner version from its own batch (`prism demo --results runs/full-cc runs/planner-v5 --planner C11_planner_v5`).
