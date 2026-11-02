# RQ1: what Headroom, RTK and context-mode report, and what the runs cost

**Date:** 2026-10-30/31. **Runs:** 80 valid (10 tasks × {C0_recheck6, R1_headroom, R2_rtk, R3_context_mode} × 2 reps), Claude Code, Sonnet 4.6, subscription login. **Spend:** $37.63 API-equivalent over two batches: [plans/rq1-reference-cc.json](../../plans/rq1-reference-cc.json) (80 runs, $25.89, Oct 30) and [plans/rq1-reference-rerun-cc.json](../../plans/rq1-reference-rerun-cc.json) (40 runs, $11.74, Oct 31: the R2 and R3 cells again, see "What the first batch measured"). **Raw results:** `runs/rq1/` and `runs/rq1b/`; the combined table is `runs/rq1-all/report.md`. **Conditions:** [2026-10-29-rq1-reference-conditions.md](2026-10-29-rq1-reference-conditions.md).

RQ1 asks whether the savings a context tool reports for itself survive end-to-end accounting. Each reference run records two numbers: what the gateway measured the run to cost, paired with a same-time baseline run of the unmodified harness on the same task and rep, and what the tool's own ledger says it saved during that run (Headroom's `savings`, RTK's `gain`, context-mode's per-session stats). The tasks are the eight output-heavy synthetic ones plus two SWE-bench instances where the agent runs tests.

## Results

Paired ratio of means against `C0_recheck6`, bootstrap 95% CI, **bold** when the CI excludes 0 (`prism bench report runs/rq1-all --baseline C0_recheck6`):

| task | C0 $ | R1 Headroom | R2 RTK | R3 context-mode |
|---|---|---|---|---|
| `api_changes` | 0.416 | **−64% [−79, −50]** | −21% [−45, +4] | **−46% [−55, −37]** |
| `diff_review` | 0.573 | **−30% [−34, −26]** | **−35% [−35, −34]** | **−42% [−48, −36]** |
| `suite_fix` | 0.353 | +4% [−3, +11] | **−41% [−41, −40]** | **−14% [−26, −2]** |
| `lock_leak` | 0.352 | **−29% [−43, −16]** | −9% [−34, +16] | −16% [−43, +11] |
| `log_triage` | 0.204 | **−24% [−33, −15]** | **−17% [−28, −6]** | −4% [−12, +4] |
| `bug_fix` | 0.200 | **−20% [−23, −17]** | **−9% [−12, −5]** | **+30% [+20, +40]** |
| `doc_qa` | 0.369 | **−7% [−10, −4]** | **+2% [+0, +4]** | **+6% [+6, +6]** |
| `sla_credit` | 0.355 | −7% [−18, +3] (1 wrong) | −0% [−5, +5] | +3% [−5, +12] |
| `swe_psf__requests-5414` | 0.373 | +28% [−57, +112] | +6% [−14, +27] (1 wrong) | **−7% [−14, −0]** |
| `swe_pytest-dev__pytest-7432` | 0.175 | −8% [−31, +14] | **+13% [+9, +18]** | **+37% [+24, +49]** |
| **all 20 runs** | 6.74 | **−17.3%** | **−13.5%** | **−12.3%** |
| synthetic (16 runs) | 5.64 | −23.9% | −17.8% | −16.0% |
| SWE-bench (4 runs) | 1.10 | +16.2% | +8.5% | +6.8% |
| correct answers | 20/20 | 19/20 | 19/20 | 20/20 |
| mean peak context | 54,760 | 34,686 | 45,871 | 54,537 |

For scale, Prism's Planner v5 on the same eight synthetic tasks against its own same-time baseline was **−36%** (F40, Oct 28, 5 reps), and on the ten-instance SWE pilot **+55%** (F43).

## What each tool reported

| tool | its ledger over the 20 runs | the ledger priced | measured saving | ratio |
|---|---|---|---|---|
| Headroom | 2,426,217 of 6,985,783 input tokens "saved" (34.7%); `cost_usd` $7.28 at list price, `cost_effective_usd` $3.61 | $7.28 / $3.61 | $1.17 | **6.2× / 3.1×** over |
| RTK | 74 commands filtered, 22,251 characters saved (of 46,794 in; 5 runs with no shell command at all) | ≈ $0.02 (5.6K tokens at the input price) | $0.91 | **≈ 50×** under |
| context-mode | 49 `ctx_*` calls in 17 sessions, 5.1 MB "kept out of context", 1,276,147 "tokens saved" | ≈ $3.83 (at the input price) | $0.83 | **4.6×** over |

## F44. None of the three ledgers measures what the tool changed, and all three tools save less than the Planner on the tasks built for them

- **Headroom counts tokens it did not send and prices them as fresh input.** Its 2.4M "saved" tokens are the difference between what the harness sent and what it forwarded, summed over calls; most of those tokens would have been cache reads at a tenth of the price, which is why the list-price claim is six times the measured saving and even its own discounted "effective" figure is three times. The saving itself is real and the largest of the three on the synthetic tasks (−24%): peak context drops from 55K to 35K tokens and cache reads from 5.0M to 3.3M. It also costs a wrong answer (`sla_credit`: 922.5 for 1,845.0, the volume discount lost in the compressed handbook) and one runaway (`requests-5414` r1: 26 calls, +152%).
- **RTK's ledger sees the filter, not the effect.** 22K characters filtered across 74 commands is worth two cents; the measured saving is $0.91. `suite_fix` is the clearest case: 47 characters saved on the ledger, **−41%** on the run, peak context 39K against 60K, because the awareness text (RTK.md, what `rtk init` writes into `CLAUDE.md`) changes what the agent runs, not what the filter returns. On the SWE instances, where the agent runs pytest and RTK filters it, cost goes up (+13% on `pytest-7432`, significant) and one run breaks eight passing tests.
- **context-mode's "tokens saved" is bytes the sandbox held divided by four.** `lock_leak` r1 claims 754K tokens saved on a run that cost 13% *more* than the baseline; the two `doc_qa` runs, where the agent read the handbook with its own Read tool and never called a `ctx_*` tool, cost 6% more for the plugin's hooks and instructions alone. Where the agent does route through the sandbox (`api_changes`, `diff_review`) the saving is real and large (−46%, −42%).
- **All three are inert or negative on the real bug fixes** (+7% to +16% over the two instances), as the Planner was on its pilot (F43): the outputs a real fix reads are small, and each tool's fixed cost (instructions, hooks, a proxy's own retrieval tool) is paid regardless.

What this answers for RQ1: a tool's self-reported savings is a count of bytes or tokens it touched, priced at the wrong rate; it is neither an upper nor a lower bound on the run's cost. The measurement the plan asked for (paired runs through a gateway that sees the bill) is the only one that gives the sign, and on these tasks it gives −12% to −24% for the three tools against −36% for the Planner.

## F45. What the first batch measured: a tool's hooks and instructions without the tool

The first batch ran two of the three attachments broken. The runner's shell had no `rtk` on PATH, so every command RTK's hook rewrote to `rtk <cmd>` failed (`api_changes` r0: 44 Bash calls, 35 rewritten, +117%, the agent eventually found `git -C` forms the hook does not rewrite), and `--strict-mcp-config`, which keeps the user's own MCP servers out of a run, also kept the plugin's server out, so context-mode ran with its six hooks, its skill and its SessionStart routing instructions and no `ctx_*` tool. Both are fixed (the tool's directory is prepended to the agent's PATH; the plugin's server is named in the run's MCP config as its `plugin.json` declares it), verified live, and the cells rerun.

The broken cells are still informative. context-mode without its tools came out **−15.5%** on the synthetic tasks (2 reps, instructions and hooks only); with its tools, −16.0%. RTK with every rewrite failing came out +8%, i.e. the filter failing cost about as much as the filter working saves. On two reps neither difference is significant, but together with the ledger numbers above they say where these tools' savings come from: from telling the agent what to do, more than from what they do to its tool output. That is the same mechanism as Prism's awareness-free design does *not* use, and a cheap control for any future tool: run its prompt text alone.

## Method notes

- The R2 and R3 cells are from the next day's batch, paired against the Oct 30 baseline; the R1 cells and the baseline are same-time. Drift over a day is within the noise seen between `C0_recheck` runs a week apart in earlier batches.
- Headroom's proxy injects its own retrieval tool and compression markers; the agent never called the tool in these runs. Its semantic cache and rate limiter were off, so every call it answered was billed upstream.
- RTK's ledger is global (`~/.local/share/rtk`-equivalent under `%LOCALAPPDATA%\rtk`), read before and after each run; its `avg_savings_pct` can go negative when a filtered output is longer than the raw one (`diff_review` r0: −22%).
- context-mode's stats are its own `stats-<session>.json` files under the run's `CONTEXT_MODE_DIR`; three runs produced no session file (the agent never called a tool of the plugin).
- In the rerun the plugin's server was attached under the name `context-mode`, so its tools were `mcp__context-mode__ctx_*` while the plugin's routing text names them `mcp__plugin_context-mode_context-mode__ctx_*` (the prefix Claude Code gives a plugin's own server). The agent used the tools anyway (49 calls, no `ToolSearch` and no failed call in the 20 runs), so the cells stand; the attachment now uses the plugin-style name, verified to give exactly the plugin's tool names, for any later batch.
