# Checkpoint 2026-10-13: Foundation

**Scope:** plan windows Sep 30 – Oct 2 and Oct 5 – 16.
**State:** `main` after merging `feat/cc-failed-tool-output`. 69 tests pass, including three end-to-end tests that drive the real Claude Code binary.

## 1. What was built

| Component | Plan section | What it does | Code |
|---|---|---|---|
| Module API + runtime | §5.3 | `PrismModule` with declared `requires` capabilities and hooks (`on_request`, `on_tool_call`, `on_tool_result`). The runtime refuses a module whose capabilities an adapter can't provide, and logs the refusal (no silent degradation). | `prism/core/` |
| Shared state | §5.1 | SQLite (WAL) store: artifact store, append-only residency ledger, result cache, event log, request log | `prism/core/store.py` |
| `prism_expand` | §4 | The single recovery path (full / line range / BM25 query) shared by M1b, M2, and M4. Every expansion is logged as recovery debt. | `prism/core/expand.py` |
| Gateway (Layer A) | §5.1 | Anthropic-compatible proxy. Per-run routing via `ANTHROPIC_BASE_URL=http://host/run/<run_id>`; request-layer modules; byte-identical pass-through when untouched; SSE relay; usage logged by category (uncached, 5m/1h cache write, cache read, output) and priced per model | `prism/gateway/` |
| M1b PD-Out | §4 M1b | Tier 0 shape summary + verbatim error lines; Tier 1 BM25 excerpts; Tier 2 `prism_expand`. `max_tier` ablates the tiers for RQ2. | `prism/modules/m1b_pd_out.py` |
| M2 masking | §4 M2 | 75%/50% trigger. Recency (M=10) vs. relevance (superseded → low BM25 → largest first) variants. Masks are permanent ledger entries re-applied byte-for-byte; working-set reads and M5 pointer targets are protected. | `prism/modules/m2_masking.py` |
| M4 offload | §4 M4 | `truncate` (floor), `dedupe` (dependency-free), and `headroom` (wraps Headroom `compress()`) | `prism/modules/m4_offload.py` |
| M5 result cache | §4 M5 | `exact` TTL memo (baseline; serves stale output) vs. `workspace` (file/tree-digest key, pointer when still resident, diff when a file changed); optional short-circuit | `prism/modules/m5_result_cache.py` |
| Claude Code adapter | §5.4 | PreToolUse/PostToolUse command hook + stdio MCP server (`mcp__prism__prism_expand`) + launcher | `prism/adapters/claude_code/`, `prism/adapters/mcp_generic/` |
| Capability profiles | §5.2, §5.5 | Claude Code / Pi / proxy-only capability sets, native-feature overlaps, fidelity notes; `prism capabilities` prints the matrix | `prism/adapters/base.py` |
| PrismBench | §7 | 4 seeded tasks (log triage, data analysis, repo QA, bug fix); conditions C0/C1/C2/C4/C5/C6 + ablations; runner; metrics; report with paired deltas and bootstrap CIs | `prism/bench/` |
| Offline mock upstream | — | Scripted Anthropic-compatible server that emulates the prefix prompt cache. Used for tests and zero-cost dry runs of the whole pipeline. | `prism/bench/mock_llm.py` |

**Capability matrix** (`prism capabilities`):

```
                 claude_code   pi            proxy_only
m1b_pd_out       ok            ok            no: tool_output_rewrite
m2_masking       ok            ok            ok
m4_offload       ok            ok            no: tool_output_rewrite
m5_result_cache  ok            ok            no: tool_output_rewrite
```

**Integration cost of the Claude Code adapter:** 177 non-comment lines (hook 129, launcher 48). It needs zero changes to Claude Code: one settings object with two hook entries, one MCP server entry, and `ANTHROPIC_BASE_URL`.

## 2. What was verified (spike results)

All verified on Claude Code **2.1.274** against the offline mock. No API spend.

1. **The two-layer design works end to end on the real binary.** In `test_e2e_claude_code_hook_gateway_mcp`, the PostToolUse hook rewrote a 3,000-line `Read` result via `updatedToolOutput`. The model received the compressed text with a ref, called `mcp__prism__prism_expand` with a query, and the MCP server returned the matching section. The gateway priced all three calls. This is the plan's §5.4 running example.
2. **Built-in tool output shapes**, which the hooks docs don't specify and which `updatedToolOutput` must match:
   - Bash `{stdout, stderr, interrupted, isImage, noOutputExpected[, persistedOutputPath, persistedOutputSize]}`
   - Read `{type, file: {filePath, content, numLines, startLine, totalLines}}`
   - Grep `{mode, numFiles, filenames, content, numLines, totalLines}`
   - Glob `{filenames, durationMs, numFiles, truncated, …}`
3. **A PreToolUse hook cannot return a tool result.** It can only allow, deny with a reason, ask, or rewrite input. Prism's `TOOL_SHORT_CIRCUIT` on Claude Code therefore maps to deny+reason, and the model sees the cached answer as a tool *error*. This is recorded as a fidelity caveat on the capability. Pi's `tool_call` handler has the same limitation (`{block, reason}`).
4. **Pi** (`@mariozechner/pi-coding-agent` 0.73.1, from its docs; not yet installed) exposes everything the Pi adapter needs:
   - `tool_call` (mutate args / block), `tool_result` (patch content), `context` (replace messages before each LLM call, so M2 can run without the proxy), `before_provider_request`
   - `pi.registerTool` (Pi has no MCP)
   - `pi.registerProvider(name, {baseUrl})`, which resolves plan risk "Pi lacks base-URL override"

## 3. Findings so far

### F1: Claude Code already ships a native tool-output offload, so C0 is not "unoptimized"

Bash output above ~30K characters is saved by Claude Code to `~/.claude/projects/…/tool-results/<id>`, and the model sees a ~2KB `<persisted-output>` preview plus the path. `Read` refuses files over 256KB outright. On the log-triage workload, a 413KB `cat` became a 2,303-character preview natively. Prism's `dedupe` compression of the full output was 13,177 characters.

Implications:
- **Adapter correctness.** The hook payload's `stdout` is truncated to 30K and carries `persistedOutputPath`. A naive `updatedToolOutput` that keeps that field is *silently discarded*: Claude Code renders its own preview instead. The adapter now reads the full output from disk and drops the persisted fields when it rewrites. A naive integration would have measured M4 as having no effect at all.
- **Evaluation.** Prism's output modules must beat this native baseline, not raw output. The native preview is smaller, so any advantage has to come from *what* is kept (relevant lines vs. the first 2KB), shown by task success and recovery debt rather than token counts. This is the plan's §5.5 "harness already implements a module" case.
- **Native recovery debt is now measured.** Reads of `tool-results/` files are logged as `native_expand`, so the C0 baseline's recovery cost gets the same accounting as Prism's `prism_expand`.

### F2: Model-specific cache-read pricing moves the masking break-even (RQ3)

Cache reads are not uniformly 0.1× base input. They are 0.05× on Claude Opus 5.5 and 0.025× on Claude Fable 5.1 (0.1× on Sonnet 5.5). Plugging these into the plan's §6.3 condition `s/T > (p_write − p_read) / (p_read · H)` with 5-minute writes (1.25×):

| Model | p_read | Break-even | With H = 20 remaining turns |
|---|---|---|---|
| Sonnet 5.5 | 0.1× | s/T > 11.5 / H | s/T > 0.58 |
| Opus 5.5 | 0.05× | s/T > 24 / H | s/T > 1.2, **impossible** (s ≤ T) |
| Fable 5.1 | 0.025× | s/T > 49 / H | s/T > 2.45, impossible |

**Prediction to test in the pilot:** on Opus 5.5 with a warm cache, a threshold-triggered masking run cannot pay for itself in dollars unless more than ~24 turns remain. Masking is only dollar-positive after an idle gap longer than the cache TTL. The cheaper the cache read, the worse history rewriting looks, which strengthens the case for append-only designs (PD-Out, M5 pointers) over masking. Sonnet 5.5 stays at the plan's original numbers, which makes the model choice for the pilot an experimental variable in its own right.

### F3: On Claude Code, failed tool calls are out of reach of every output optimization

A Bash command that exits non-zero is a tool *failure* in Claude Code. That includes a failing test run (the biggest output in bug fixing) and `grep` with no match. PostToolUse does not fire for failures, and the `PostToolUseFailure` event can only add context; it cannot replace the error text. The first dry run showed this directly: in `bug_fix`, the failing `unittest` run produced no `tool_result` event at all.

Workaround (RTK-style command rewriting): when tool-output modules are active, the adapter's PreToolUse appends `__prism_rc=$?; echo "[exit code: $__prism_rc]"` to Bash commands. The shell then succeeds, PostToolUse fires, and the model still sees the real exit code, which is kept outside of what modules may compress. This is verified end to end on the real binary (`test_e2e_failing_command_output_is_rewritable_via_wrapper`).

The wrapper changes what the agent observes: a successful result ending in `[exit code: 1]` instead of an error flag. So PrismBench adds a **`C0_wrap`** condition (wrapper on, no modules) to separate the wrapper's behavioral effect from the modules'. This is a concrete adapter-fidelity difference for RQ5: Pi's `tool_result` handler receives `isError` results and can patch them directly, so no wrapper is needed there.

### F4: Error-keeping compressors make "find the error" tasks too easy

Both Headroom and Prism's `dedupe` kept a single injected ERROR line out of 3,000 log lines, at any position (71K → ~200 and ~100 tokens). A task whose answer sits on an error line can't show recovery debt. So `log_triage` puts the root cause on an **INFO** config-change line, while the ERROR lines are only symptoms.

### F5: Engineering details that would have corrupted measurements

- The workspace digest originally hashed Prism's own SQLite/WAL files. They change on every logged event, so M5 could never hit. Fixed: the digest skips state files.
- Telemetry rows were written after the response finished, so a client could see a response before its usage row existed. Fixed: rows are written before the final SSE chunk.
- The bench output directory was relative while the harness runs with `cwd=<run>/work`, so absolute paths handed to the agent resolved inside the work dir. Fixed: the output dir is resolved to an absolute path.
- Under the prefix-cache emulator, a masking run costs exactly one rebuild, and reuse resumes on the next request (test `test_m2_one_rebuild_then_cache_reads_resume`). Consecutive requests stay byte-stable after masking (`test_m2_masks_are_byte_stable_across_requests`).

## 4. Offline dry run (pipeline validation, not an experiment)

4 tasks × 7 conditions (C0, C0_wrap, C1, C2, C4, C5, C6) on real Claude Code against the offline mock: **28/28 runs completed with zero adapter errors.** Median hook overhead was 26 ms per tool event (p95 38 ms). Details and caveats are in [results/2026-10-13-dryrun-mock.md](../results/2026-10-13-dryrun-mock.md). The trajectories are scripted, so these runs validate plumbing, not effects. Three observations go into the pilot:

- `C0_wrap` alone is 6% cheaper than C0 on bug_fix, because the wrapper lets Claude Code's native persistence apply to failing test output (F1 × F3).
- Prism's summaries of the full output are larger than Claude Code's 2KB native preview, so any win must come from content quality, not size.
- Claude Code's self-reported cost is exactly 2.5× the gateway's cost in every run, which matches pricing `claude-sonnet-5-5` at Opus 5 rates. To be confirmed on live runs (RQ1).

## 5. Next steps (Oct 14 – 30, toward the checkpoint talk)

1. **Pilot (needs approval):** ~24 live runs (3 tasks × 4 conditions × Claude Code × 1 rep) to measure real per-run cost, recovery behavior, and cache hit rates before committing to the full matrix. Needs `ANTHROPIC_API_KEY` and a budget decision.
2. **Pi adapter:** install Pi; a TypeScript extension (`tool_call`, `tool_result`, `context`, `registerTool("prism_expand")`) forwarding to a Prism sidecar; `registerProvider` baseUrl → gateway.
3. **M3 delegation:** task-class routing to a cheaper worker (Claude Haiku 5.5), with worker calls logged under the same run.
4. **M1a cache-stable tool router** and the many-tool task.
5. **Checkpoint talk:** architecture, F1–F4, pilot numbers.
