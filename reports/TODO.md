# Prism: Project TODO

Status of every work item against the plan ([docs/prism-project-plan.md](../docs/prism-project-plan.md)) and the course milestones. Findings F1–F17 are in [checkpoints/](checkpoints/) and [results/](results/).

Legend: `[x]` done · `[ ]` open · `[~]` partly done or changed scope. **(spec)** marks a course-spec deliverable.

## Milestones

| Milestone | Date | Status |
|---|---|---|
| Proposal | Sep 30 – Oct 2 | done |
| **Checkpoint lightning talk** | Oct 26 – 30 | slides drafted |
| **Final presentation + report** | Nov 23 – Dec 9 | not started |
| Paper presentation (course) | Weeks 9–14 | check date |

## 1. Library and architecture

- [x] Core: module interface with declared capabilities, registry, runtime chaining, refusal + logging of unsupported modules
- [x] Shared SQLite store: runs, artifacts, events, requests, result cache, residency ledger
- [x] Gateway (Layer A): reverse proxy with SSE relay, per-run routing, request-layer modules, cost telemetry with 5m/1h cache-write split, worker-call tagging
- [x] Pricing table: model-specific cache-read rates, 1h-TTL writes, Haiku 5.5 tiered pricing
- [x] `prism_expand` recovery tool (MCP server); recovery debt accounting (expands, re-reads, native re-reads)
- [x] **(spec)** Claude Code adapter: hooks + MCP + exit-code wrapper for failed commands
- [x] **(spec)** Pi adapter: TypeScript extension + Python bridge running the same modules
- [x] **(spec)** Same optimization through both adapters: byte-identical model-visible output (e2e test)
- [x] **(spec)** "Add a new optimization" example: 39-line plugin module + [walkthrough](../docs/adding-a-module.md) + config loading
- [x] Capability matrix (`prism capabilities`)
- [x] Live runs on the claude.ai subscription login (no API key); Pi stays offline (subscription OAuth is Claude Code-only)
- [ ] Third harness, proxy-only, as a portability demo (plan §9, Nov)
- [ ] M1a on Pi: bridge MCP servers into `pi.registerTool` (optional; low priority after F12)
- [ ] Split Claude Code subagent traffic from main-agent traffic in telemetry (F16)

## 2. Modules (baseline vs. Prism variant)

- [x] M1a cache-stable tool router (+ many-tool MCP suite)
- [x] M1b PD-Out tiered disclosure (tiers 0/1/2)
- [x] M2 masking: 75%/50% trigger, recency vs. relevance (BM25), mask-run logging for break-even analysis
- [x] M3 delegation: `lines` vs. `task_class`; worker via API key or `claude -p` (subscription)
- [x] M4 offload: truncate / dedupe / Headroom backend
- [x] M5 result cache: exact vs. workspace-aware (pointer / diff / stale-safe)
- [x] **Planner v1 (C7)** (`prism/planner/`): §6.3 myopic cost model (keep tokens + action cost + expected recovery debt), priors per (module, content class) measured from 237 live runs (`prism planner calibrate`), prices and cache TTL from the run's telemetry, native-aware "leave" (reproduces the matrix routing rules), native tool search on MCP tasks. Every decision logged as a `plan` event
- [x] **Planner analysis** ([results](results/2026-10-19-planner-v1.md), F24–F28): significant savings on all five output-heavy tasks, but on average a tie with the naive stack (−33% vs. −31%; hindsight best −44%); decision audit of all 44 decisions; LOTO over all of them (v1 16/44, v2 25/44 with every change → leave)
- [x] **Fix the debt term (F25, confirmed out of sample by F29)**: leaving an output is never charged for re-reads, so delegation is overcharged (C7 trails M3 alone by 21–26 points on doc_qa and diff_review, and leaves every `sla_credit` document alone where M3 saves 34%). Done 2026-10-27 ([results](results/2026-10-27-planner-v3-replay.md), F32–F33): tool-call targets and source keys backfilled for all 423 runs from the Claude Code transcripts (`prism bench backfill-targets`); `calibrate` measures leave's own re-read rate per class (documents left alone are re-read 40% of the time, delegated ones 29%); **Planner v3 (C9)** = v2 + `leave_debt` on `priors_v3.json`. Replay: every `sla_credit` document now delegated, in sample and LOTO
- [x] **C9 live** vs. a same-time baseline on the eight output-heavy tasks: 80/80 runs, all correct, $21.26, Oct 27 ([results](results/2026-10-27-planner-v3-live.md), F35–F37). Five of eight tasks significant savings; `doc_qa` −61% and `sla_credit` −39% (the F25 fix, live); `diff_review` **+38%** from one decision, M1b on the natively persisted diff, which the agent paged through with 8–13 expansions
- [x] **Planner v4 (C10)** = v3 + a `diff` content class + recovery priced as a share of the output (`relative_expand`) + one more turn priced at what the run's turns cost (`measured_turn`: telemetry says $0.035–0.05, the formula said $0.0135). Replay: the persisted diff goes to leave; so does C7's read-back delegation (a measured saving the token accounting can't resolve, F37)
- [x] **Planner v5 (C11)** = v4 + outcome priors ([results](results/2026-10-27-planner-v5-replay.md), F38–F39): `calibrate` measures, per (module, class), the paired change in run cost against the baseline per token rewritten, over all 503 runs (M3 on documents −$5.7/MTok ± 0.3; M3 on the diff read-back −$13; M1b/M4 on documents +$1.4/+$3.4; M1b on diffs ≈ 0); where measured on ≥ 3 runs it prices the option instead of the token accounting. Replay makes every live-verified decision at once, and the document effect transfers out of sample
- [x] **C11 + C10 live** vs. a same-time baseline: 100/100 runs, every Prism run correct, $24.99, Oct 27–28 ([results](results/2026-10-28-planner-v5-live.md), F40–F41). **v5 saves on every task**, six of eight significant, −36% on average: `diff_review` **−37%** (the persisted diff left, the read-backs delegated), `doc_qa` −64%, `lock_leak` −53%, `sla_credit` −37%. v4 is the predicted fail-safe (`diff_review` −0.5%)
- [ ] Size-aware outcome priors (per class and size band) if the log decisions matter: M4's effect on logs is washed out by `lock_leak`'s large logs (F38)
- [x] **Real benchmarks**: the Planner tested on real workloads, not only PrismBench's synthetic tasks. SWE-bench Verified slice built and validated (Oct 29, F42), piloted (Oct 29, F43), run in full with the idle control (Nov 13–15, F46), and real reading tasks on the same repositories run (Nov 12–13, F47). Answer: on real repositories the agents read a few files of a few hundred lines, 99% of tool results are under 5K tokens, and Prism's total effect, its presence and its decisions are all zero within ±15%; the synthetic −36% is a property of tasks whose answers are inside a large output. Calibrating the outcome priors on real runs would have nothing to calibrate on
- [x] **Price correctness (F30)**: M1b/M4/stack answered wrong in 3 of 15 `sla_credit` runs (baseline and M3: 0 of 10). Done 2026-10-27 (F34): `calibrate` measures a per-(module, class) and per-leave wrong-answer rate over runs (from `results.jsonl` / `run_end`) and the mean cost of a run; the Planner's `failure_usd` option charges each option its rate times that price, at measured means (an upper bound on 0/20 runs prices every module out of small outputs). Off in C9. In replay it changes no document decision and acts only on four small search outputs, on one wrong answer each
- [x] Report: a "Planner decisions" column (the choices behind each cell, from the store's `plan` events); a Planner cell without any says **none** (F27)
- [x] **Decision replay** (`prism planner replay`): prices logged decisions again under other priors, including leave-one-task-out (LOTO). v1 holds 19/19 in-sample but only 7/19 out of sample, and 8 of the 12 changes act on borrowed beliefs (e.g. M1b on docs, the worst option on doc_qa): each content class was measured on essentially one task
- [x] **Planner v2 (C8)**, all options off by default so C7 stays v1:
  - read-backs of persisted outputs priced as their own class, detected the same way in both adapters (fixes M3 delegating the diff read-back on diff_review, which the agent then re-read)
  - `pessimism`: recovery priced at a Wilson upper bound, and unmeasured classes priced as a full read-back, so without evidence the Planner leaves the output alone
  - `tie_margin` 5%: near-ties stay unchanged
  - replay: 17/19 in-sample (both changes are M3 on a read-back → leave); 11/19 LOTO with every change → leave (no borrowed-belief actions)
- [x] A second task per content class, so savings can transfer out of sample (LOTO fell back to leave on log, doc and read-back outputs): `lock_leak` (log), `sla_credit` (doc, three documents), `api_changes` (diff); answers and decoys verified in tests
- [x] Report: subagent use per cell and deltas among runs without subagents (repo_qa's cost is bimodal on the agent's own choice to spawn one); `--baseline C0_recheck`
- [x] New tasks with C0, C1, C3, C4, C6, C7, C8: 105/105 runs, Oct 19–20 ([results](results/2026-10-21-new-tasks.md), F29–F31). Neither Planner saves significantly out of sample; M3 alone does on two of three tasks
- [~] C8 + a same-time baseline on the original tasks: superseded by C9 (v3 includes v2's options)
- [ ] Per-class native priors (tool args are logged now; native read-back is measured on shell output only)

## 3. PrismBench

- [x] Runner: deterministic task state, run registry, per-run config, results.jsonl
- [x] Offline mock upstream with prefix-cache emulation (pipeline checks only; tool search modeled wrongly, F12)
- [x] Metrics: cost, tokens by category, cache hit, peak context, latency, local savings, `transform_saved_vs_native`, recovery debt, worker cost, hook overhead, max request gap
- [x] Report: per-cell summary, paired Δ vs. C0, bootstrap CIs; drops aborted and stalled runs
- [x] Tasks: `log_triage`, `data_analysis`, `repo_qa`, `bug_fix`, `many_tool`
- [x] Validity fixes: `log_triage` second plausible cause; stalled-run detection (F17)
- [x] Usage-limit stop + `--resume`
- [x] **Unattended recovery** (`prism/bench/recovery.py`), verified by unit tests and a hard-kill + resume test:
  - waits out usage limits using the API's rate-limit headers, and paces before a run near the limit
  - stops cleanly at the weekly limit
  - retries transient API errors, harness crashes and stalled runs
  - saves `plan.json` with the results so a resume re-runs the same matrix; torn results lines are tolerated; one runner per out dir (lock)
- [x] **Large-output tasks** (F11/F14): `suite_fix` (~200KB test report), `doc_qa` (143KB handbook), `diff_review` (3,500-line refactor diff)
- [x] Full-matrix plan: [plans/full-matrix-cc.json](../plans/full-matrix-cc.json), 210 runs
- [x] **SWE-bench Verified task source** (plan §7.1): `swe_<instance_id>` tasks from the dataset, per-instance `uv` environments following the harness's constants, single-commit checkouts, harness-identical grading; `prism bench swe fetch|validate|list`; 28 instances from pytest, pylint, sphinx, requests, flask and seaborn validated on this machine, 4 platform-bound ones dropped ([results](results/2026-10-29-swe-bench-tasks.md), F42)
- [x] **SWE-bench live pilot**: 40 runs, $17.47, Oct 29 ([results](results/2026-10-29-swe-pilot.md), F43). 8 of 10 instances solved by every run of both conditions; the Planner averages **+55%** (+15% without one runaway): the real outputs are small (peak context 33–45K), the Planner priced nothing in half the cells, and cells with no decision still differed (more calls, more subagents) in ways two reps cannot attribute. Eight runs regraded after a checker fix (`prism bench swe regrade`)
- [x] **Idle control** `C11_planner_idle` (Oct 31): Planner v5 prices and logs every output, applies none; everything else a C11 run carries. Paired, idle − C0 is the cost of Prism's presence and C11 − idle the cost of its decisions (F43)
- [x] **SWE-bench full validated slice**: [plans/swe-slice-cc.json](../plans/swe-slice-cc.json), 252 valid runs, $133.98, Nov 13–15 ([results](results/2026-11-15-swe-slice.md), F46). Paired over 84 (instance, rep) pairs the Planner is +3.4% [−14, +25], the idle control +6.6% [−10, +31] and the decisions −3.1% [−16, +11]; solve rates 71/74/70%; the pilot's +55% was two-rep variance. 99% of tool results are under 5K tokens; the Planner priced 42 outputs and acted in 26 of 84 runs for a net of ~400 tokens per run. Presence effects are real per instance (six cells significant in both Prism conditions, four up, two down, none explained by a decision) and cancel across the slice
- [x] Runner: the prompt goes to Claude over stdin and the settings/MCP config by file (a 25K-character issue text crossed Windows' 32K command-line limit and killed the slice at run 22; `375a992`)
- [x] **Masking on the long-context instances**: [plans/swe-mask-cc.json](../plans/swe-mask-cc.json), `C2_masking` vs a same-time baseline on `requests-6028` and `pylint-7080`, 12 valid runs, $42.22, Nov 15–16 ([results](results/2026-11-16-swe-mask.md), F48). M2 fired in 4 of 6 runs and C2 cost **+97% [−40, +438]** (3.6× on the four runs where it fired): each pass rebuilds the whole conversation after the system prompt (Claude Code's breakpoints), 43–68K tokens at the 1-hour write price, and because tool outputs are only a fifth to a third of the context the 50K target is unreachable and the trigger re-fires on nearly every request (62 passes, median 530 tokens saved each). Cache reads −37%, peak −20%, 1-hour writes +520% [+43, +1606]
- [ ] M2 for a history-caching harness: pass only when the achievable saving clears F10's `19/H` of the context, and stop re-arming for each newly aged output once the pool is exhausted (F48)
- [ ] Stall rule: take the cache TTL from the run's usage fields (`cache_write_1h` vs `cache_write_5m`) instead of the fixed 300 s; four valid baseline runs were discarded in the masking batch with their caches intact (F48)
- [x] **Reading tasks on SWE-bench repositories** (Oct 31): `swe_locate_<id>` (where does the fix belong; `repo_qa`) and `swe_review_<id>` (which function in a real 3–27K-line catch-up commit is the fix; `diff`), ground truth from the maintainers' patch, `prism bench swe targets` ([results](results/2026-10-31-swe-reading-tasks.md))
- [x] **Reading batch**: [plans/swe-reading-cc.json](../plans/swe-reading-cc.json), 120 valid runs, $21.95, Nov 12–13 ([results](results/2026-11-13-swe-reading.md), F47). 116/120 correct (every Planner run); locate +10.7% [−7, +31], review −0.6% [−4, +3], presence +12%/+7%, decisions −1%/−7%. The agents never open the 3–27K-line catch-up diff: they narrow to the file the issue names and diff that; peak contexts 33–49K
- [ ] SWE-bench: django (its own test runner and parser) and sympy (`bin/test`) would broaden the slice most
- [x] **Full matrix** on Claude Code: 210 runs, 5 reps, 210/210 succeeded, $53.66 API-equivalent, Oct 16–18 ([results](results/2026-10-18-full-matrix-cc.md), F18–F23). Pi only if an API key is added
- [x] Keep the machine awake during a matrix (two runs stalled through sleep)
- [x] Report: paired ratio-of-means deltas with bootstrap CIs
- [x] Planner (C7) runs with a same-time C0_recheck baseline: 80/80 succeeded, $17.26, Oct 18–19
- [x] Masking (C2) runs on long-context tasks: done on the two SWE instances whose contexts cross the trigger (F48); no synthetic task reaches it
- [ ] Ablations on the tasks where each module matters (PD-Out tiers, recency vs. relevance, `lines` vs. `task_class`, exact vs. workspace cache, truncate/dedupe vs. Headroom)
- [x] **Reference conditions built**: `R1_headroom` (Headroom's proxy behind the gateway), `R2_rtk` (its hook and awareness text in the run's settings), `R3_context_mode` (the plugin per session), each recording the tool's own savings report next to the measured cost; mock and one live run each pass ([results](results/2026-10-29-rq1-reference-conditions.md))
- [x] **Reference batch run**: [plans/rq1-reference-cc.json](../plans/rq1-reference-cc.json), 80/80 runs, $25.89, Oct 30. The R1 and C0 cells hold; the R2 and R3 cells measured broken attachments (rtk missing from the agent's PATH, so every rewritten command failed; `--strict-mcp-config` kept context-mode's MCP server out) and were rerun after the fix ([plans/rq1-reference-rerun-cc.json](../plans/rq1-reference-rerun-cc.json), 40 runs, Oct 31)
- [x] **RQ1 answered** ([results](results/2026-10-31-rq1-reference-batch.md), F44–F45): Headroom −17%, RTK −14%, context-mode −12% end to end over 20 paired runs each (−16 to −24% on the synthetic tasks, +7 to +16% on the two SWE instances) against the Planner's −36%; Headroom's ledger claims 6.2× the measured saving, context-mode's 4.6×, RTK's a fiftieth of it; a tool's instructions without its tools save about as much as the tool

## 4. Experiments done

- [x] Offline dry runs: Claude Code (28 runs), Pi (20 runs), M1a probe
- [x] Live calibration run (F10, F11)
- [x] Live pilot: 27 runs, 22/22 valid succeeded, $4.41 API-equivalent (F12–F17)

## 5. Research questions (plan §8)

- [~] RQ1: local savings claims vs. end-to-end accounting. Prism's own modules answered (F19); the Headroom/RTK/context-mode reference runs remain
- [~] RQ2: tiered PD-Out vs. flat compression at equal success. PD-Out beats Headroom on data-heavy files and failing tests, loses on prose (F18); the tier ablations remain
- [x] RQ3: when do masking / tool disclosure cost more in cache than they save. Tool disclosure: the pilot (F12). Masking: on the only real instances that trigger it, always (F48): a history rewrite costs a full rebuild under Claude Code's breakpoints, and a pass must save `19/H` of the context at the 1-hour write price to pay; the passes saved 0.7%
- [~] RQ4: Planner vs. naive stack; conflicting pairs. Conflict found: M1b preempts M3 on diffs (F20); Planner runs remain
- [~] RQ5: adapter-only (Claude Code) vs. full loop access (Pi). Mechanism shown offline (F9); a live comparison needs Pi on an API key

## 6. Deliverables and writing

- [x] Checkpoint write-ups: [foundation](checkpoints/2026-10-13-foundation.md), [second harness](checkpoints/2026-10-13-second-harness.md)
- [x] Results pages: dry runs, M1a probe, calibration, pilot
- [x] **Checkpoint talk slides** (Oct 26–30): 8-slide, 5-minute deck with speaker notes; proposal feedback mapped ([checkpoints/2026-10-18-checkpoint-talk.md](checkpoints/2026-10-18-checkpoint-talk.md))
- [x] Checkpoint talk and demo given (week of Oct 26)
- [x] Live dashboard / checkpoint demo (`prism demo live|replay`): one task with and without Prism side by side, with running cost, peak context, tool calls, Planner decisions and priced options, a cost chart and the outcome; replay of recorded runs as the fallback
- [x] Demo replay runs recorded (`runs/demo-recorded`: 3 pairs on `diff_review`, all correct, −27% / −41% / −52%); benchmark view (key 2) with all runs and the module × harness map; [runbook and script](checkpoints/2026-10-21-demo.md); layout checked at 1600×900 and 1280×720
- [x] Demo rehearsed and given with the replay
- [ ] Final report
- [x] **Final demo** ([runbook](checkpoints/2026-11-30-final-demo.md)): Planner v5 replay at 3× (rep 0, the median pair, −43%), view 2 on v5, a third view "Real code" computed from the slice, reading and masking batches; standalone `dist/prism-demo-final.html`
- [ ] Final presentation slides (≤10 slides, 9 minutes including the demo)
- [ ] Results dataset release (configs + results.jsonl + task digests)

## 7. Housekeeping

- [x] Pi moved out of the OneDrive-synced repo (`%LOCALAPPDATA%\prism\pi`)
- [ ] Optionally move `.venv/` out of OneDrive too
- [x] Versions recorded per run (Claude Code 2.1.274, Sonnet 4.6, prism commit)
- [ ] Optionally clean up the ~280 per-run Claude Code transcript folders in `~/.claude/projects`
