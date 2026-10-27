# Planner v3: pricing the no-op's own re-reads (replay), 2026-10-27

The F25 fix, before its live test. The Planner's debt term charged a module for every later read of an output it rewrote, and charged leaving the output alone nothing. This page measures what leaving actually costs, re-prices every logged Planner decision with that term, and sets up the live run (C9).

**Setup:**
- **Backfill.** Runs before 2026-10-21 logged a tool call's name and id but not its arguments. Claude Code keeps every run's transcript, so `prism bench backfill-targets` filled the target and source key of all 2,892 tool calls in the 423 runs (full matrix, both pilots), including the subagents' calls, with none unmatched.
- **Calibration.** `prism planner calibrate` now also measures `leave`: for every large output no module rewrote (≥ 2,000 tokens, not failed, not natively persisted), how often the agent later called the same source again, and how much it read. Same source-key rule as a module's `reread`, so the two sides are comparable. Priors: [priors_v3.json](../../prism/planner/priors_v3.json), from the full matrix (397 runs, the new tasks included) and both pilots.
- **Replay.** `prism planner replay` prices the 75 logged C7 decisions and the 28 C8 decisions again, with and without the leave term, in sample and leave-one-task-out (LOTO).

```
prism bench backfill-targets runs/full-cc runs/pilot-20261013 runs/pilot-20261014-logtriage
prism planner calibrate runs/full-cc runs/pilot-20261013 runs/pilot-20261014-logtriage --out prism/planner/priors_v3.json
prism planner replay runs/full-cc --condition C7_planner --priors priors_v3.json --readback --tie-margin 0.05 --pessimism 1.0 --leave-debt [--loto --calibrate-from ...]
```

## Findings

### F32: A document left alone is re-read more often than a delegated one

Share of outputs the agent came back for (`p_expand`), per content class, with the number of outputs measured:

| Class | Left alone | M3 delegate | M1b summarize | M4 offload |
|---|---|---|---|---|
| doc | **0.40** (103) | **0.29** (56) | 0.77 (26) | 0.63 (19) |
| read-back of a persisted output | 0.35 (52) | 0.67 (18) | — | 1.00 (5) |
| log | 0.00 (34) | 0.00 (14) | 0.08 (13) | 0.03 (29) |
| search | 0.00 (10) | 0.00 (6) | 0.50 (2) | 0.25 (8) |
| code | 0.00 (32) | — | 0.31 (26) | 0.00 (1) |
| data | 0.00 (18) | — | — | — |

- **Documents:** the agent re-reads 40% of the documents it kept in full, mostly by continuing a chunked read of a long file (the source-key rule ignores line windows, on both sides). After delegation it comes back for 29%: the worker's report answers more of what the agent wanted than a raw chunk does. The old model charged M3 that 29% in full and leave nothing, so on a 7K-token document it priced M3's recovery at about $0.06 and leave's at $0. That is the whole of F25 and F29.
- **Read-backs of persisted outputs:** here delegation does add recovery (67% vs. 35%), which is what v2's read-back class was built on. It stands.
- **Logs, search output, code, data:** no re-reads either way. The old model was right there, and nothing changes.
- M1b's and M4's rates on documents (77%, 63%) are well above leave's: lossy rewriting of prose makes the agent go back, and in `sla_credit` three such runs answered wrong (F30). The model now sees the difference.

### F33: With the leave term, the Planner delegates every `sla_credit` document, in sample and out of sample

Replay of the 75 C7 decisions (8 tasks). "Agree" counts decisions that match what v1 chose live; since v1's debt term is the thing being fixed, the column to read is what changes and in which direction.

| Priors and options | Agree | Changes to "leave" | `sla_credit` (15 reads) | `doc_qa` 12.1K read (4 left) | `diff_review` first read-back (5 delegated) |
|---|---|---|---|---|---|
| v2 priors, v2 options (reference, F26) | 56/75 | 14 | left (unchanged) | 1 → leave | 5 → leave |
| v3 priors, v2 options (recalibration only) | 48/75 | 8 | 5 → M3 (the 8.6K document) | 4 → M3 | 5 → leave |
| **v3 priors + leave term (C9)** | 43/75 | 3 | **15 → M3** | **4 → M3** | **kept** |
| LOTO, v3 + leave term | 34/75 | 16 | **15 → M3** | 4 → M3 | 5 → leave |
| LOTO, v2 options (reference) | 49/75 | 16 | left | 4 → M3 | 5 → leave |

- **`sla_credit`:** all three documents (5.6K, 7.2K, 8.6K tokens) go to M3 in all 15 decisions, and still do when the priors are calibrated without any `sla_credit` run. M3 alone saved **−34% [−41, −27]** there with 5/5 correct answers (F29); both Planners saved nothing.
- **`doc_qa`:** the second read (12.1K tokens) goes to M3 in the four runs that left it. The one C7 run that delegated both reads cost $0.122 against $0.24 for the others (F25).
- **`diff_review`:** C9 keeps M3 on the first read-back of the persisted diff, the decision behind the demo's −41%. v2's options alone abandon it (the read-back class plus pessimism), and so does LOTO, because M3 on read-backs was measured only on `diff_review`.
- **`lock_leak`:** in sample, the grep outputs move from M4 to M3 (M3 on search output: 0 of 6 re-read; M4: 2 of 8); out of sample they go to leave. On the 28 C8 decisions, v3 also delegates the 107K-token grep that C8's one wrong answer was given with in context.
- **One change the matrix argues against:** the natively persisted `git diff` (25.7K tokens, 575 visible) goes to M1b under every variant, the v2 reference included. Leaving it is now measured at a 61% read-back of 24K tokens (n = 59); M1b on "other" at 80% of 11.9K (n = 15). On paper M1b is cheaper. The stack's +3% on this task came from M1b preempting M3 on the read-backs (F20); under the Planner each read-back is still priced on its own, so the outcome is open. Replay prices decisions, not dollars; this one needs the live run.

Why C9 keeps v2's pessimism: without it (v3 priors, leave term only) M3 also takes the second diff read-back and `lock_leak`'s 13K-token log reads on 0 of 14 measured re-reads; the fail-safe rule leaves those until they are measured.

### F34: Priced at a run's cost, measured failure rates are a tie-breaker, not a driver

The cost model now has the term F30 asked for. `calibrate` measures, per (module, class) and for leave, the share of runs that answered wrong among the runs the option acted in; a wrong answer is a run-level outcome, so it is charged to every option that acted in that run. The `failure_usd` option prices it; the suggested price is the mean cost of a run ($0.24), since a wrong answer wastes the run. It is off in C9, so C9 stays the clean test of the leave term.

What the 395 runs measure (runs, not outputs):

| | M1b summarize | M3 delegate | M4 offload | Left alone |
|---|---|---|---|---|
| doc | 0.10 (10) | 0.05 (20) | 0.10 (10) | 0.02 (50) |
| search | 0.00 (small) | 0.00 (6) | 0.20 (5) | 0.17 (6) |
| log, code, data, read-back | 0.00 | 0.00 | 0.00 | 0.00 |

- **On documents it changes nothing.** M1b and M4 each add $0.024 to a decision, M3 $0.012, leave $0.005: recovery debt already ranks the lossy modules below M3 there (F32), and the replay with `failure_usd` 0.24 makes the same 43/75 in-sample choices as C9 on every document. The term records F30 without having to decide anything by it.
- **Where it does act, the evidence is one run.** M4's 0.20 on search output and leave's 0.17 are one wrong answer each in a cell of 5–6 runs; they move four small search outputs (2.2–3.0K tokens) between M4, M1b and leave. Those are the term's only in-sample effects.
- **Why it prices measured means, even under `pessimism`.** An upper bound on 0 of 20 runs is 4.5% at z = 1, which at $0.24 is $0.011, more than the entire saving on a 3K-token output. With it, the replay abandoned M4 on five of `log_triage`'s eight logs and M3 on the diff read-back, both measured-good decisions, for a risk the data cannot distinguish from zero. A rare-event rate measured on 10–20 runs per cell cannot carry an upper bound at this price; the term charges what was observed and says so.

The term earns its place when failures are measured at scale, or when a wrong answer is priced at what it costs the user rather than what it cost the benchmark. Both are policy inputs the model now takes.

## Next

- **C9 live** against a same-time baseline on the eight output-heavy tasks: [plans/planner-v3-cc.json](../../plans/planner-v3-cc.json), 80 runs. The predictions above are what to check: `sla_credit` close to M3 alone (−34%), `doc_qa` close to M3 alone (−62%), `diff_review` at least C7's −36%, and whether M1b on the persisted diff costs more than leaving it.
- **Priors from end-to-end outcomes:** the single-module conditions now cover eleven tasks; a module's measured effect per content class is a candidate prior beside the token accounting.
