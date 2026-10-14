# Live pilot, 2026-10-13/14

> **Pilot, n = 1–2 per cell.** Its purpose is to validate the live pipeline, find measurement problems, and size the full matrix. Single-run cost differences below are mostly trajectory noise (see F15). Only the many-tool result is structural.

**Setup:**
- 5 tasks, Claude Code 2.1.274, Claude Sonnet 4.6, auth through the claude.ai Pro login.
- The gateway prices every call at API list rates, so all dollar figures are **API-equivalent**.
- 27 live runs in total (calibration + pilot + re-runs): **$4.41 API-equivalent, ~13 minutes of agent time.** No usage-limit stops.

```
prism bench run --out runs/pilot-20261013 --tasks <task> --conditions <conds>
prism bench run --out runs/pilot-20261014-logtriage --tasks log_triage --conditions C0_baseline,C3_delegate,C4_offload --reps 2
```

**Excluded runs (4):**
- 3 `log_triage` runs from the first pass: the task had a second plausible cause, which is fixed and re-run (F17).
- 1 run where the machine slept for 9 hours mid-run, so the cache expired (F17).

Full table: [2026-10-14-pilot-live.table.md](2026-10-14-pilot-live.table.md). Raw records: `runs/pilot-*/results.recomputed.jsonl` (gitignored).

## Results

**Quality: 22/22 valid runs succeeded.** No condition lost correctness. That includes the cheaper-model worker (M3), which made 2 live calls to Claude Haiku 5.5 through the subscription login.

| Task | What the live agent did | Prism transforms | Cost by condition (API-eq.) |
|---|---|---|---|
| `many_tool` | 2 MCP tools out of 100 | — (tool surface) | eager $0.352 · **native tool search $0.193 (−45%)** · Prism router $0.292 (−17%) |
| `bug_fix` | ran the failing test, fixed the off-by-one | 1 per run (the failing test output) | C0 $0.138 · C0_wrap $0.133 · C1 $0.106 · C4 $0.141 · C6 $0.101 |
| `log_triage` | `grep` for config reloads and errors | 0–2 per run | C0 $0.117 / $0.154 · C3 $0.115 / $0.123 · C4 $0.120 |
| `data_analysis` | computed the answer in Python | **none** | all five conditions $0.104–0.112 |
| `repo_qa` | `grep` + reads; spawned a Claude Code subagent in some runs | **none** | $0.096–0.166 |

## Findings

### F12: Live, Claude Code's native tool search beats Prism's router (this revises F6)

The mock predicted the router would be cheapest, because loading tool schemas mid-session would break the cached prefix. Live, that doesn't happen: cache reads grow steadily call after call under native tool search (23.2K → 24.1K → 24.2K → 24.6K), so the cached prefix is never invalidated. The mock's cache emulation modeled tool search wrongly, and F6's ranking was an artifact of that.

| | First-call prefix | Cost | vs. eager |
|---|---|---|---|
| Eager (128 schemas) | 48.7K | $0.352 | — |
| Prism router (M1a) | 31.9K | $0.292 | −17% |
| Native tool search | 23.2K | $0.193 | −45% |

The router saves the 100 MCP schemas but keeps Claude Code's built-in tools eager. Native tool search defers both.

**Consequences:**
- On Claude Code, M1a is dominated by a native feature. The Planner should not enable it there when native tool search is available.
- M1a remains relevant for harnesses without native tool search (Pi, proxy-only).
- The mock is now known to be wrong about tool search. Mock results stay pipeline checks only.

### F13: In short tasks, the first cache write dominates cost

On `many_tool` eager, the first call cost $0.294 of the run's $0.352 (84%): a 48.7K-token prefix written to the 1-hour cache at 2× input price. Later calls read it at 0.1×. For tasks of about 5 calls, run cost scales with prefix size, and prefix size is set by the harness's system prompt and tool list.

The subscription's 1-hour TTL (F10) makes that first write 60% more expensive than the API key's default 5-minute TTL. For RQ2 this means the largest lever on Claude Code is what goes into the prefix, not what the tools return.

### F14: Live agents rarely produce outputs worth compressing

Tool-layer modules fired in **5 of 15** valid runs that had them enabled. They never fired in `data_analysis` or `repo_qa`, where the agent computed answers with scripts or targeted `grep`, so outputs stayed under the modules' thresholds.

This confirms F11 across five tasks. Large outputs are the exception for a capable agent, so output-side modules act on a long tail. The full matrix needs tasks where large outputs can't be avoided (next steps).

### F15: The noise floor is large, so n = 1 cost differences mean nothing

Conditions in which **no Prism module fired** still differ in cost:

| Task | Runs with zero transforms | Cost spread |
|---|---|---|
| `data_analysis` | 5 | $0.104–0.112 (±4%) |
| `log_triage` | C0 × 2 | $0.117 / $0.154 (±14%) |
| `repo_qa` | 4 | $0.096–0.166 (±27%) |

In `repo_qa` the spread comes from whether the agent spawned a subagent (F16). Its "−42%" for C6 in the table is entirely noise, since no module fired.

**Consequences for the full matrix:**
- ≥5 repetitions per cell.
- Paired bootstrap CIs (already in `prism bench report`).
- Attribute effects with per-transform accounting (local savings, `transform_saved_vs_native`), not raw cost deltas alone.

### F16: Two native behaviors that interact with Prism

- **Subagents use a different cache TTL.** In some `repo_qa` runs Claude Code spawned a subagent: a fresh context on the same model, with 5-minute cache writes while the main thread used 1-hour. This is Claude Code's native analogue of M3 delegation. The gateway currently counts it as main-agent traffic, and the metrics should split it out.
- **The exit-code wrapper changes native offloading.** In `bug_fix`, the failing test run's output reached the model in full under C0 (failed commands aren't offloaded). Under the wrapper the command "succeeds", so Claude Code persisted the output and showed a ~2KB preview. Measured against that preview, Prism's M1b/M4 summaries were *larger* (`transform_saved_vs_native` −1.0K to −1.5K tokens). Measured against unwrapped C0, they were smaller.

  The new `transform_saved_vs_native` metric reports the preview-relative number. `local_tokens_saved` had overstated savings on persisted outputs.

### F17: Validity issues found and fixed

- **`log_triage` had two plausible causes.** A random config change (`api http.timeout_ms 41 -> 4`) landed five minutes before the onset, and 2 of 3 first-pass runs named it. One of the two failures had no Prism transform at all. The generator now keeps unrelated deploys out of [onset − 30 min, onset + 5 min], with a regression test. After the fix, 6/6 re-runs succeeded.
- **A run stalled through a 9-hour sleep.** The OAuth token and the 1-hour cache both expired. Claude Code refreshed the token (one 401) and rewrote the 37.8K-token prefix ($0.23 of the run's $0.36). Runs now record `max_request_gap_s`, and the report drops runs above 300 s.

## Implications for the full matrix (Nov 2–20)

1. **Tasks:** add tasks with unavoidable large outputs. Candidates:
   - a test suite whose failures are needed for the fix,
   - a long design document that `grep` alone can't answer,
   - a large diff review.

   Keep `data_analysis` / `repo_qa` as "efficient agent" controls.
2. **Repetitions:** ≥5 per cell. At ~$0.10–0.35 per run, a 5-task × 6-condition × 5-rep matrix on Claude Code is ~150 runs, roughly $25 API-equivalent. On Pro, expect it to span several usage windows (`--resume`).
3. **Conditions:**
   - drop M1a-alone on Claude Code in favor of `N_cc_toolsearch`,
   - add router + native tool search for built-ins,
   - add a C0_wrap-relative comparison for output modules.
4. **Metrics:** split subagent traffic from main traffic. Report `transform_saved_vs_native` next to local savings.
5. **Planner v1:** encode F12 (skip M1a when the harness has native tool search), F13 (prefix first), and F10 (read the TTL from usage).
