# RQ1 reference conditions: Headroom, RTK and context-mode as shipped

**Date:** 2026-10-29. **Status:** built, verified offline and with one live run each; the batch ran Oct 30–31, results and findings F44–F45 in [2026-10-31-rq1-reference-batch.md](2026-10-31-rq1-reference-batch.md). Two attachment details changed after the first batch (Oct 31): RTK's directory is prepended to the agent's PATH (the rewritten `rtk <cmd>` must resolve in the agent's shell), and context-mode's MCP server is named in the run's MCP config (`--strict-mcp-config` keeps a plugin's own server out).

RQ1 asks whether the savings a context tool reports for itself survive end-to-end accounting. Prism's own modules were answered in F19; the external reference points the plan names (§7.2: Headroom `wrap`, RTK, context-mode) were still missing. Three conditions now attach each tool to Claude Code the way its own documentation does, run no Prism module, and record two numbers per run: what the gateway measured the run to cost, and what the tool says it saved.

## How each tool is attached

Nothing is written to `~/.claude` or the user's shell: every attachment lives in the run's own settings, flags and environment, so the baseline runs and the user's sessions are untouched.

| condition | tool | attachment | its own savings report |
|---|---|---|---|
| `R1_headroom` | Headroom 0.42.0 (`headroom-ai[proxy]`) | `headroom proxy` started per run on a free port, between Prism's gateway and the API (`ANTHROPIC_TARGET_API_URL` = the bench's upstream). The gateway in front of it logs what the harness sends; what Headroom forwards is what the API bills, and the usage in the API's response passes back through both. Semantic cache and rate limiter off (`--no-cache --no-rate-limit`): a cached answer costs nothing upstream and the gateway would have counted it as a billed call. Its anonymous session-summary upload is off. | `headroom savings --json`, lifetime counters, delta around the run |
| `R2_rtk` | RTK 1.1.0 (winget) | The PreToolUse hook `rtk hook claude` on `Bash`, appended after Prism's own hook entries in the run's `--settings`; the RTK.md awareness text that `rtk init -g` would import from `~/.claude/CLAUDE.md` is passed as `--append-system-prompt-file` instead. The hook rewrites Bash commands to `rtk <cmd>` (`cat` → `rtk read`, `pytest` → `rtk pytest`), which runs them and filters the output. | `rtk gain -f json`, lifetime summary, delta around the run |
| `R3_context_mode` | context-mode 1.0.169 (plugin, cloned) | `--plugin-dir` with the plugin clone: its MCP server (`ctx_execute`, `ctx_batch_execute`, `ctx_search`, …), six hooks (PreToolUse routing on Bash/Read/Grep/WebFetch/Agent, PostToolUse capture, SessionStart routing instructions, PreCompact, Stop, UserPromptSubmit) and skill. `CONTEXT_MODE_DIR` points at the run directory so its sessions, content and stats stay with the run. | the server's per-session `stats-*.json` (bytes kept out of context, tokens saved as it counts them) |

Two Headroom facts matter for the measurement: its proxy answers `/readyz` with 503 until its startup checks pass (about 14 s warm, minutes on the first start while it fetches its model artifacts), so the runner waits on readiness, not on the port; and it injects its own retrieval tool and compression markers into the conversation (CCR), which is the tool as shipped and stays on.

`rtk init` is never run: on Windows it ignores a redirected home and writes `RTK.md` plus an `@RTK.md` import into the real `~/.claude/CLAUDE.md`, which every Claude Code session on the machine would then read. (It did, once, for about a minute on Oct 29; no benchmark run started inside that window.)

## Verification

- Offline: `prism bench run --mock --tasks log_triage --conditions C0_baseline,R1_headroom,R2_rtk,R3_context_mode` passes all four; Headroom's proxy forwards to the mock upstream and reports 5.9% saved on the scripted run.
- Live, one run each on `log_triage` (Oct 29, 15:20–15:25):

| condition | measured cost | calls | peak context | the tool's own report |
|---|---|---|---|---|
| `R1_headroom` | $0.220 | 6 | 26,572 | 91,931 of 244,602 tokens saved (23.1%), **$0.276** at list price; "effective" $0.163 |
| `R2_rtk` | $0.267 | 5 | 35,481 | nothing: the agent used Read, Glob and Grep, never Bash, so the hook never fired |
| `R3_context_mode` | $0.286 | 7 | 34,327 | nothing: the tools and routing instructions were loaded (the agent invoked the plugin's skill and a subagent) but no `ctx_*` call was made |

The baseline for this task costs $0.25–0.30 per run in earlier batches, so the preview of RQ1 is already visible: Headroom's ledger values its savings on this run at $0.28 at list price, more than the whole run cost end to end ($0.22). Its token count is taken before compression and priced as fresh input; most of those tokens would have been cache reads at a tenth of the price. The batch measures this properly, paired against a same-time baseline.

RTK and context-mode only act when the agent uses the surfaces they hook. RTK needs shell commands (the SWE-bench tasks, where the agent runs pytest, are where it can show), context-mode needs the agent to route big outputs through its sandbox. On a task the agent solves with the harness's own Read and Grep, both are inert, and that is itself an RQ1 result to report with the batch: the claimed savings presuppose a workflow.

## The batch

[plans/rq1-reference-cc.json](../../plans/rq1-reference-cc.json): the eight output-heavy synthetic tasks plus two SWE-bench instances where the agent runs tests (`pytest-7432`, `requests-5414`), each × {C0_recheck6, R1_headroom, R2_rtk, R3_context_mode} × 2 reps = 80 runs, about $25 and 3 hours. `C0_recheck6` is the same-time baseline. Report with `prism bench report runs/rq1 --baseline C0_recheck6`; each record's `reference` field holds the tool's own report for the reported-vs-real gap.
