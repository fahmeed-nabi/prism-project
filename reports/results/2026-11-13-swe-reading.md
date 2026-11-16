# Reading tasks on SWE-bench repositories: the batch

**Date:** 2026-11-13. **Runs:** 120 valid (10 instances × {`swe_locate`, `swe_review`} × {`C0_recheck7`, `C11_planner_v5`, `C11_planner_idle`} × 2 reps) plus one stalled and redone, Claude Code 2.1.274, Sonnet 4.6, subscription login, **$21.95** API-equivalent, Nov 12 20:22 to Nov 13 10:54 (with a 10.6-hour machine sleep). **Raw results:** `runs/read/`. **Full per-cell table:** [2026-11-13-swe-reading.table.md](2026-11-13-swe-reading.table.md). **Plan:** [plans/swe-reading-cc.json](../../plans/swe-reading-cc.json). **The tasks:** [2026-10-31-swe-reading-tasks.md](2026-10-31-swe-reading-tasks.md).

The synthetic matrix's savings came from reading: documents, diffs, repository search. The fix pilot (F43) found that a real bug fix reads little. These tasks put a real reading workload on the same repositories, with the maintainers' patch as the ground truth: *locate* (the issue text; name the source files that must change, `repo_qa`) and *review* (the issue text and a two-commit repository whose HEAD squashes 5–80 real upstream commits plus the fix into one 3–27K-line catch-up commit; name the function the fix changed, `diff`). Seven of the ten instances are in the fix slice ([2026-11-15-swe-slice.md](2026-11-15-swe-slice.md)), so the three task kinds can be read side by side.

## Results

Paired ratio of means with bootstrap 95% CIs over (instance, rep) pairs, 20 per task kind.

| task | comparison | cost | input tokens | output tokens | pairs cheaper |
|---|---|---|---|---|---|
| locate | v5 vs C0 (total) | **+10.7% [−7, +31]** | +25.1% [+5, +49] | +18.4% [−9, +58] | 7/20 |
| locate | idle vs C0 (presence) | **+11.6% [−5, +30]** | +13.4% [−8, +36] | +25.8% [−10, +70] | 8/20 |
| locate | v5 vs idle (decisions) | **−0.8% [−16, +16]** | +10.4% [−8, +34] | −5.9% [−32, +33] | |
| review | v5 vs C0 (total) | **−0.6% [−4, +3]** | −5.3% [−10, +1] | −2.5% [−10, +7] | 11/20 |
| review | idle vs C0 (presence) | **+7.0% [−2, +18]** | +9.3% [−6, +27] | +14.3% [−5, +38] | 8/20 |
| review | v5 vs idle (decisions) | **−7.1% [−15, +1]** | −13.3% [−23, −1] | −14.7% [−28, +1] | |
| both | v5 vs C0 (total) | **+6.6% [−5, +19]** | | | 18/40 |
| both | idle vs C0 (presence) | **+9.9% [−1, +23]** | | | 16/40 |

| cell | n | correct | mean $ | median $ | API calls | peak context | subagent runs | wall s |
|---|---|---|---|---|---|---|---|---|
| locate `C0_recheck7` | 20 | 19 | 0.221 | 0.179 | 7.0 | 35,540 | 8 | 62 |
| locate `C11_planner_v5` | 20 | 20 | 0.245 | 0.234 | 8.8 | 36,160 | 11 | 76 |
| locate `C11_planner_idle` | 20 | 18 | 0.247 | 0.243 | 8.1 | 35,556 | 13 | 78 |
| review `C0_recheck7` | 20 | 20 | 0.126 | 0.124 | 4.2 | 34,988 | 0 | 30 |
| review `C11_planner_v5` | 20 | 20 | 0.125 | 0.124 | 4.0 | 35,307 | 0 | 33 |
| review `C11_planner_idle` | 20 | 19 | 0.135 | 0.123 | 4.5 | 35,572 | 0 | 30 |

**Correctness.** 116 of 120 answers match the maintainers' patch: every Planner run, 39 of 40 baseline runs (`sphinx-9591` locate once named autodoc instead of the python domain) and 37 of 40 idle runs (`sphinx-9258` three times: both locate reps added napoleon's docstring module to the correct file, and one review rep added a second function; the grading is exact-set). The review task is the first in PrismBench that every run of every condition gets right at four calls and 30 seconds.

## F47. Real reading tasks are not output-heavy either: the agent narrows before it reads, and the catch-up diff is never opened

- **Costs match the fix slice, not the synthetic matrix.** Prism's total effect is +10.7% [−7, +31] on locate and −0.6% [−4, +3] on review; presence +11.6% and +7.0%; decisions −0.8% and −7.1%, every interval including zero. The locate task's variance is subagent-driven (`Explore` subagents in 8, 11 and 13 of 20 runs per cell, the same tilt toward more subagents with the hooks present as in the fix slice), and the review task is the steadiest cell in the benchmark: $0.10–0.21 per run, a 7-point spread in the paired CI.
- **The diff is not read.** The review workspace holds a 3,000–27,000-line catch-up commit, the material the synthetic `diff_review` task is made of, and the agents do not look at it. In 60 review runs the typical path is four calls: read the issue, `git diff HEAD~1 HEAD -- <the file the issue names>` or `git log -p` on that file, answer. Three tool results in 60 exceed 5K tokens, all on `pytest-7521`: the baseline's `git diff` of the one file came to 62K tokens in both reps and Claude Code persisted it natively, showing the agent a preview; one v5 run produced 39K the same way, and the Planner priced it as a diff and left it (natively persisted output is left). That cell's −10.4% [−12, −8] comes from the agent's smaller read, not from a decision. Where the issue names the behaviour closely enough, a real reviewer narrows to one file first; where it does not (sphinx, pylint) the agents grep rather than read the diff. There is no 3,500-line diff in the context for M3 or M1b to save, and the Planner's priced outputs on the review task were six `leave` decisions and nothing else.
- **Locate is a repository search, and the Planner's only material is file reads.** The Planner acted in 10 of 40 runs, all locate, 14 M1b transforms on `Read` outputs of 2–7K tokens, 48,804 tokens kept out and 33,555 bought back in 22 expansions with 44,365 tokens of debt: a net saving of about 400 tokens per acting run, which is nothing at the task's prices. Peak contexts are 33–49K in every cell; nothing approaches the masking trigger.

What this changes: the question "do the synthetic savings survive on real material" now has the same answer from three task kinds on the same repositories (F43, F46, F47): the agent's reading on a real repository is a few files of a few hundred lines, and a task that *offers* a large document or diff does not make the agent read it. The synthetic tasks make the agent read because their answers are inside the large output; the real tasks' answers are found by narrowing. Prism's modules act on what the agent reads, so on these workloads there is nothing for them to act on, and their presence costs a few percent that the intervals cannot distinguish from zero.
