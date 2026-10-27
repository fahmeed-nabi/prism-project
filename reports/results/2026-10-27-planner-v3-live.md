# Planner v3 live (C9), and what the cost model still misses, 2026-10-27

**Setup:**
- **C9** = M3 + M1b + M4 under Planner v3: v2's options (read-back class, pessimism 1.0, 5% tie margin) plus `leave_debt`, on [priors_v3.json](../../prism/planner/priors_v3.json) (calibrated on all 423 earlier runs, with the measured re-read rate of outputs left alone; [replay page](2026-10-27-planner-v3-replay.md), F32–F33).
- **C0_recheck3**: the unmodified harness, interleaved with C9 (same task, same rep, minutes apart).
- 8 output-heavy tasks × 2 conditions × 5 reps = **80 live runs**, Claude Code 2.1.274, Sonnet 4.6, claude.ai Pro login, API-equivalent costs. Plan: [plans/planner-v3-cc.json](../../plans/planner-v3-cc.json).
- Δ is the paired ratio of means with a 95% bootstrap CI; **bold** = the CI excludes 0. Full table, now with the decisions behind each cell: [2026-10-27-planner-v3.table.md](2026-10-27-planner-v3.table.md).

```
prism bench run --plan plans/planner-v3-cc.json --out runs/planner-v3 --resume
prism bench report runs/planner-v3 --baseline C0_recheck3 --conditions C9_planner_v3
prism planner replay runs/planner-v3 --condition C9_planner_v3 --priors priors_v4.json --readback --tie-margin 0.05 --pessimism 1.0 --leave-debt --relative-expand --measured-turn
```

**Execution:** 80/80 runs succeeded, all 80 answers correct. $21.26 API-equivalent, 84 minutes of agent time in about two hours of calendar time, no usage-window pause.

## Headline

| Task | C0_recheck3 | C9 | Δ vs. same-time baseline | Planner decisions | Earlier: C7 (v1) | Best single module |
|---|---|---|---|---|---|---|
| `doc_qa` | $0.348 | $0.136 | **−60.9% [−70, −51]** | M3 on both reads, 10/10 | −36% | M3 −62% |
| `sla_credit` | $0.359 | $0.218 | **−39.2% [−59, −22]** | M3 on all three documents, 15/15 | +13% n.s. | M3 −34% |
| `suite_fix` | $0.341 | $0.226 | **−33.8% [−57, −10]** | M1b on the test file, 5/5 | −44% | M1b −43% |
| `api_changes` | $0.369 | $0.252 | **−31.7% [−52, −6]** | M1b on the diffs, 8 in 5 runs | −22% n.s. | M3 −30% |
| `bug_fix` | $0.158 | $0.127 | **−20.0% [−28, −13]** | M1b on the test output, 5/5 | −21% | M1b −38% |
| `lock_leak` | $0.260 | $0.178 | −31.4% [−67, +8] | M3 2, M4 2, leave 1 | +17% n.s. | M4 −27% n.s. |
| `log_triage` | $0.143 | $0.130 | −9.6% [−29, +2] | M4 on the logs, 6 in 4 runs | −16% n.s. | M4 −21% |
| `diff_review` | $0.423 | $0.582 | **+37.6% [+18, +57]** | **M1b on the persisted `git diff`, 5/5**; leave 1 | −42% | M3 −57% |

## Findings

### F35: Pricing the no-op's re-reads fixes the document decisions, live

The two predictions the replay made (F33) hold:
- **`sla_credit`:** every document delegated, −39% against a same-time baseline, 5/5 correct. Both earlier Planners left all three documents alone and saved nothing (F29); M3 alone saved −34%.
- **`doc_qa`:** both reads delegated in every run, −61%: the same as M3 alone (−62%) where v1 reached −36% by leaving the second read in 4 of 5 runs (F25).

Out of sample the Planner now does what the best single module does on documents, and it does so by pricing, not by rule: the same priors leave logs, code and data alone (F32) and summarize test output. Five of eight tasks are significant savings, and no run answered wrong.

### F36: One decision cost `diff_review` 38%, and the cost model priced it as a saving

C9 summarized the natively persisted `git diff` (25.7K tokens, 575 visible) with M1b in all five runs. The agent then paged through the original with **8–13 `prism_expand` calls** of ~2.5K tokens each (11–31K tokens recovered), **11–17 main-model turns per run against 4–7** for the baseline, which reads the persisted file back in one to three large chunks. M1b alone had done the same thing less harmfully in the matrix (C1: −6% n.s., 2–8 expansions), and v1 had left the diff alone (−42%).

The replay had flagged exactly this decision as the one it could not price (F33). Three things in the model were wrong, each now measured:

1. **The class.** `git diff` output was "other", pooled with every extension-less shell output. A `diff` class (by command, so a persisted diff read back from a file keeps its file class) has 36 M1b rows on two tasks: 86% expanded, 3.4 calls each.
2. **The size.** Recovery is an absolute mean per class (9.5K tokens), so a 25K diff and a 3K one are priced alike. `relative_expand` prices the measured share of the output (M1b on diffs: 53%).
3. **The turn.** One more main-model call was priced as a cache read of the context plus 300 output tokens: **$0.0135**. The gateway's telemetry puts a turn in these runs at **$0.035–0.05** (median per run): the formula has no cache writes in it, and every turn writes the last output and the new tool result at the one-hour rate. Every expansion is a turn. `measured_turn` prices a call at the mean of the run's last three.

Replay of C9's 60 decisions under all three (v4, [priors_v4.json](../../prism/planner/priors_v4.json), calibrated on all 503 runs): the five persisted-diff decisions go to **leave**, the ten `api_changes` diffs (10K tokens) to leave or a no-op, and every other decision stands. Without the measured turn price, even the first two changes leave M1b on the diff within a few percent of leave: a near-tie the live data says is a $0.16 loss.

### F37: The priors are at their resolution limit; the next prior is the outcome itself

The same v4 replay on C7's decisions moves M3 off the first read-back of the persisted diff (14.6K tokens), the decision behind C7's −42% and the demo's −41%, to leave. Under measured turn prices the two options are $0.147 and $0.143. The token accounting is faithful: delegated read-backs were re-read 67% of the time (n = 18) against 36% when left alone, and a re-read is a full turn. But the end-to-end runs say delegating this read-back saves 42–57% (C7, C3). The re-read measure counts a continuation read of the next chunk the same as a recovery of the first, on both sides, and with ~5 runs per cell the model cannot separate a $0.14 option from a $0.15 one. Each refinement so far has moved one decision by moving a term the priors measure with that resolution.

What the matrix has that the token accounting does not use is the outcome: 503 runs in which each module acted on each class, with a paired cost against the baseline. A prior calibrated on that (the measured end-to-end effect of "M3 on a document", "M1b on a persisted diff") would have priced both decisions in this page right, and it is the change the project plan held in reserve (§6.4). That is the next Planner version.

## Next

- **v4 live** (C10, [plans/planner-v4-cc.json](../../plans/planner-v4-cc.json)): the replay predicts it leaves `diff_review`'s diff and read-backs alone (no loss, no gain, where C9 lost 38%), delegates `lock_leak`'s 13K log reads and leaves small logs alone. 40 runs on the two diff and two log tasks.
- **Outcome-calibrated priors** (v5): per (module, class), the paired Δcost measured across the single-module and Planner runs, as a prior beside the token accounting.
- **The demo's benchmark view** gets the C9 cells.
