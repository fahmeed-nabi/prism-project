# Full matrix, Claude Code, 2026-10-16 to 10-18

**Setup:**
- 8 tasks, 5 repetitions per cell, **210 live runs**.
- Claude Code 2.1.274, Claude Sonnet 4.6, authenticated with the claude.ai Pro login.
- Costs are **API-equivalent**: the gateway prices every call at API list rates.
- Plan: [plans/full-matrix-cc.json](../../plans/full-matrix-cc.json). Full table: [2026-10-18-full-matrix-cc.table.md](2026-10-18-full-matrix-cc.table.md).
- Δ is the paired ratio of means vs. C0 (same task, same rep) with a 95% bootstrap CI. **Bold** = the CI excludes 0.

```
prism bench run --plan plans/full-matrix-cc.json --out runs/full-cc --resume \
  --max-utilization 0.8 --max-weekly-utilization 0.8
prism bench report runs/full-cc
```

**Execution:**
- 54 hours of calendar time; 3.1 hours of agent time (53 s median per run).
- $53.66 API-equivalent in total.
- The weekly usage window went from 23% to 61%.
- 12 automatic pauses at the 5-hour window and no usage-limit errors.
- **2 runs stalled** when the machine slept (9 h and 14 h). Both were detected, excluded and re-run automatically; keep-awake is now in the runner.
- Prism's adapter overhead: median 43 ms per tool event.

## Headline results

**Correctness: 210/210 runs succeeded.** No Prism condition cost a task at n = 5 per cell. With this n, failure rates below ~10% per cell would go undetected.

| Task | What helps (cost vs. C0) | What hurts or does nothing |
|---|---|---|
| `doc_qa` (143KB handbook) | **M3 delegation −62% [−66, −59]**; stack −64% | **M4 offload +24% [+5, +48]**; M1b +8% (n.s.) |
| `diff_review` (3.5K-line diff) | **M3 delegation −57% [−70, −43]** | M1b −7%, M4 +6%, **stack +3%** (all n.s.) |
| `suite_fix` (3 bugs, data-heavy tests) | **M1b PD-Out −43% [−64, −28]**; stack −41% | M3, M4, M5, wrapper: ±5% (n.s.) |
| `bug_fix` (failing suite) | **Exit-code wrapper alone −33% [−37, −29]**; M1b a further −8% [−12, −4] vs. the wrapper | **M4 +36% [+20, +52] vs. the wrapper** |
| `log_triage` (grep-able logs) | **M4 offload −21% [−32, −8]**; stack −22% | M1b, M3: n.s. |
| `many_tool` (100 MCP tools) | **Native tool search −45% [−45, −44]**; **Prism router −21% [−22, −19]** | — |
| `data_analysis`, `repo_qa` (controls) | — | Stack ±6% (n.s.); no module ever fired |
| any task | — | **M5 result cache: never significant** (identical repeated calls are rare) |

## Findings

### F18: No single module is best. Each one wins on one kind of content and loses on another

The three output modules each have one task where they clearly pay off:

- **Delegation (M3)** wins on documents and diffs. These are large reads where a cheap model can find what matters.
  - The worker's cost is 10% of the run total.
  - The run keeps the main model's context at ~35K tokens instead of 67–77K.
  - M3 never fires on code or test output, by design.
- **PD-Out (M1b)** wins on data-heavy files. In `suite_fix`, the 9.2K-token test file is mostly literal test cases; M1b summarized it to ~1K, and the agent fixed all three bugs without asking for it back.
  - On prose (`doc_qa`) it backfires: recovery debt (30.7K) exceeded the tokens it saved (20.0K).
- **Offload (M4, Headroom backend)** wins on `grep`/log output and loses on documents. On `doc_qa` it compressed handbook reads the agent needed verbatim; the agent expanded them back and spent 3 extra calls.
  - On `suite_fix` it never fired, because Headroom passes source code through unchanged.

This is the strongest argument for the Planner: the right module depends on *what the output is*, and a fixed configuration that's good on one task is significantly bad on another.

### F19 (RQ1): Local savings claims don't predict end-to-end cost

| Cell | Tokens "saved" (local) | Saved vs. native preview | Recovery debt | Cost vs. baseline |
|---|---|---|---|---|
| `doc_qa` M3 | 34.0K | 34.0K | 11.9K | **−62%** |
| `doc_qa` M1b | 20.0K | 20.0K | 30.7K | +8% |
| `doc_qa` M4 | 14.3K | 14.3K | 11.7K | **+24%** |
| `diff_review` stack | 33.6K | 0.3K | 11.8K | +3% |
| `diff_review` M4 | 0.2K | **−24.9K** | 10.9K | +6% |
| `bug_fix` M4 (vs. wrapper) | 9.4K | **−1.5K** | 1.1K | **+36%** |

The table shows three effects:
- **Local accounting overstates savings in two ways.** It ignores recovery debt (`doc_qa` M1b and M4). It also counts savings against the full output when Claude Code would only have shown a ~2KB preview (`diff_review` stack: 33.6K "saved", 0.3K real).
- **Prism can make context bigger.** Against the native preview, M4's Headroom summaries were *larger* than what Claude Code shows on its own.
- **Only rows with positive savings vs. the native preview *and* a low debt ratio reduced cost.**

The pilot's `transform_saved_vs_native` metric was necessary to see this.

### F20 (RQ4): Naive stacking can cancel the best module

The full stack keeps the winning module's gain only when that module is the only one that fires:
- `doc_qa`: M3, −64%
- `suite_fix`: M1b, −41%
- `log_triage`: M4, −22%

On `diff_review` the stack lost delegation's −57% entirely (+3%):
- **Under M3 alone,** Claude Code persisted the large `git diff`, the agent read the persisted file, and M3 delegated that read to the worker.
- **In the stack,** M1b claimed the `git diff` output first and replaced the native preview with its summary. The agent never read the persisted file, so M3 never saw it, and the agent paged the whole diff back through `prism_expand` (7 calls of 300 lines each).

Module order and first-claimant routing decide the outcome. The conflict is specific to a pair of modules and to a harness's native behavior, which is what RQ4 asks about.

### F21: The exit-code wrapper is itself a large intervention on failing-test tasks

On `bug_fix` the wrapper alone cut cost by 33%:
- **Without it,** the failing test output stays inline (Claude Code doesn't offload failed commands).
- **With it,** the command "succeeds", and Claude Code persists the output and shows a preview.

Conditions with tool-layer modules turn the wrapper on, so their `bug_fix` gains are mostly the wrapper's. Against C0_wrap:
- M1b adds a significant −8% [−12, −4].
- M4 is significantly worse, +36% [+20, +52].
- The stack is neutral.

On the other tasks the wrapper has no significant effect. **For output modules on Claude Code, C0_wrap is the fair baseline whenever commands fail.**

### F22: Claude Code's own policies decide what reaches Prism

Two more native behaviors surfaced:
- **Failed commands are truncated by Claude Code.** In `suite_fix`, a ~200KB failing report reached the model as ~1.1K tokens. The agent then reasoned from the sources, so the "large test report" never needed compression.
- **Native offload plus Prism compose well when Prism acts on the recovery read.** M3's `diff_review` gains came from delegating the agent's read of Claude Code's persisted tool-results file, not from rewriting the original output.

Together with F12 (native tool search beats the router), the pattern is consistent. On Claude Code, Prism adds most where it works *with* a native mechanism and least where it replaces one.

### F23: Some modules never fire on an efficient agent

- **Controls:** on `data_analysis` and `repo_qa`, no module fired in 20 stack runs (cost ±6%, n.s.), so the overhead of an idle Prism is negligible.
- **M5:** the result cache never produced a significant effect. Identical repeated tool calls are rare for Sonnet 4.6 on these tasks.
- **M2:** masking was not run. Live contexts peak at 35–80K, below its trigger.

## What this means for the Planner (v1)

The data gives concrete routing rules. Each targets a significant effect above:

1. **Route by content class.**
   - Large document or diff reads → M3 delegation.
   - Data-heavy files (literal tables, test cases, JSON) → M1b.
   - `grep`/log output → M4.
   - Source code → leave alone.
2. **Don't rewrite an output the harness already persisted.** Leave Claude Code's preview in place and act on the agent's recovery read instead (F20, F22). This also removes the M1b-preempts-M3 conflict.
3. **Never let M4 replace a native preview with something larger** (F19). Check `saved_vs_native > 0` before rewriting.
4. **Prefer native tool search over the router** on Claude Code (F12). Keep the router for harnesses without it.
5. **Drop M5 by default** (F23). Treat the wrapper as a module with its own measured effect (F21).

Expected result for Planner (C7) vs. the naive stack (C6): it should match the best single module on every task. Predicted largest gains are on `diff_review` (−57% vs. the stack's +3%) and on `bug_fix` vs. the wrapper baseline.

## Limits

- **One harness, one model.** Pi needs an API key for live runs, so RQ5 stays offline-only (F9).
- **Small n.** n = 5 per cell detects large effects (most significant CIs are 15–30 points wide); small effects and rare failures are not resolved.
- **Synthetic tasks.** They were designed to force large outputs. Real repositories (e.g. SWE-bench Verified) remain on the TODO list.
