# Planner v5: the matrix as priors (replay), 2026-10-27

The token accounting estimates, from parts, what a module does to a run's bill: tokens kept, the worker's cost, the recovery it provokes. After four versions it still could not separate a $0.14 option from a $0.15 one on the decisions that matter most (F37). The 503 runs measure that quantity directly: for every run in which a module rewrote an output of some class, the paired cost against the baseline. Planner v5 uses that measurement as the price where it exists.

**Setup:**
- **Outcome priors.** `calibrate` pairs every run with its baseline (same task and rep; the same-time baseline for Planner conditions, `conditions.baseline_of`), attributes the cost change to the (module, class) pairs rewritten in the run by their share of the rewritten tokens, and reports it per million tokens rewritten: a ratio of means over runs, with a bootstrap standard error. [priors_v5.json](../../prism/planner/priors_v5.json), from all 503 runs.
- **v5** = v4 (read-back class, pessimism, 5% margin, leave debt, diff class, relative expansion, measured turns) + `outcome_priors`: where a pair was measured on at least 3 runs, the option is priced as leave plus the measured effect times this output's size, at `z` = 1 standard error toward zero saving under pessimism. Unmeasured pairs keep the token accounting. Outcomes are never borrowed across classes.
- **Replay** of the 60 C9, 75 C7 and 28 C8 decisions, in sample and leave-one-task-out (LOTO).

```
prism planner calibrate runs/full-cc runs/pilot-20261013 runs/pilot-20261014-logtriage runs/planner-v3 --out prism/planner/priors_v5.json
prism planner replay runs/planner-v3 --condition C9_planner_v3 --priors priors_v5.json --readback --tie-margin 0.05 --pessimism 1.0 --leave-debt --relative-expand --measured-turn --outcome-priors [--loto --calibrate-from ...]
```

## Findings

### F38: Measured per token rewritten, the matrix's findings are priors

Dollars per million tokens rewritten (negative = saving), with the standard error and the runs behind each:

| Class | M3 delegate | M1b summarize | M4 offload |
|---|---|---|---|
| doc | **−5.69** (0.29, 35) | +1.39 (0.69, 10) | +3.35 (1.29, 10) |
| read-back of a persisted output | **−13.04** (1.43, 10) | — | +0.68 (0.89, 5) |
| test_output | — | **−3.50** (0.42, 24) | +0.65 (0.58, 9) |
| code (the data-heavy test file) | — | **−12.61** (2.54, 20) | — |
| diff | — | −0.41 (1.22, 28) | −1.23 (1.93, 9) |
| log | −5.20 (1.10, 7) | +0.07 (3.18, 8) | +0.05 (2.72, 22) |
| search | −12.85 (5.03, 6) | −6.73 (9.40, 2) | +4.11 (4.45, 2) |

- Each line F18 drew from the full matrix is here as a number with an error bar: delegation wins on documents and on the diff read-back; summarizing wins on test output and the data-heavy test file; summarizing or offloading a document costs money; nothing beats leaving a diff alone.
- The `sla_credit` documents (5.6–8.6K tokens) and the `doc_qa` reads (12–24K) sit in one cell of 35 runs with a standard error a twentieth of the effect. Nothing in the token accounting had that resolution.
- The soft cells are the logs: M4's effect on logs is neutral at ±2.7 because `lock_leak`'s 13K-token logs, where M4 saved nothing significant, outweigh `log_triage`'s 3K logs, where it saved 21%. A per-token effect is linear in size by construction, and the log tasks disagree about size.

### F39: v5 makes every live-verified decision at once; v4 and v3 each miss one

The decisions the live runs have measured, and what each Planner version does with them in replay:

| Decision | Live evidence | v3 (C9) | v4 | v5 |
|---|---|---|---|---|
| M3 on documents (`doc_qa` 12K, `sla_credit` 5.6–8.6K) | −61%, −39% (C9, F35) | ✓ | ✓ | ✓ |
| Leave the natively persisted 25K diff | +38% summarized (C9), −42% left (C7) | ✗ | ✓ | ✓ |
| M3 on the diff's first read-back (14.6K) | −42% (C7), −57% (C3) | not reached | ✗ (tie → leave) | ✓ |
| M1b on test output and the data-heavy test file | −20%, −34% (C9) | ✓ | ✓ | ✓ |
| M4 on 2–3.6K-token logs | −10% n.s. (C9), −21% (C4) | ✓ | ✓ | leave / M3 |

- **In sample**, v5 keeps M3 on both read-backs of the diff, leaves the persisted diff and the `api_changes` diffs alone, delegates every document, summarizes every test output, and on logs delegates the ones M3 is eligible for (≥ 3K tokens) and leaves the rest. Its 39/60 agreement with C9's logged choices and 30/75 with C7's are the changes, not disagreements with evidence.
- **Out of sample (LOTO)**, the document effect transfers: `sla_credit`'s documents go to M3 on `doc_qa`'s measurements and `doc_qa`'s on `sla_credit`'s. The read-back and the persisted diff fall back to the accounting without `diff_review` (the read-back to leave; the diff to M4, which declines a diff and falls through to leave), and the logs to leave: a class measured on one task does not transfer, as before (F26).
- **What the measurement carries that the accounting could not:** the turns an agent adds when a summary sends it paging (the persisted diff), and the turns it saves when a worker's report answers the question (the read-back). Neither is a token count.

## Next

- **Live** ([plans/planner-v5-cc.json](../../plans/planner-v5-cc.json), 100 runs): v5 on all eight tasks against a same-time baseline, with v4 as a cell on the diff and log tasks. What to check: `diff_review` back to C7's −42% or better (v5) against no loss (v4); documents at M3's level; the logs anywhere within noise.
- **Size-aware outcomes** if the logs matter: an effect per class and size band, once the log tasks have enough runs to fill one.
