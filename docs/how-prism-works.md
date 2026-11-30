# How Prism works

Prism is a shared library for the techniques that make LLM coding agents cheaper: compressing tool output, delegating reading to a smaller model, loading tool definitions on demand, masking old context, and reusing tool results. It puts those techniques behind one interface, runs them inside two different agent harnesses (Claude Code and Pi), and measures them with one testbed, **PrismBench**, that prices every model call of every run.

The short version of what we found: on tasks built around one large tool output, Prism's Planner cuts cost by 38% with every answer still correct. On real repositories the same machinery changes nothing measurable, because real agents rarely read anything large. And rewriting old context to save space can double the bill, because it breaks the prompt cache.

This document explains the whole system for someone new to it. The code is in `prism/`; the experiments and their write-ups are in `reports/`.

**Contents**

1. [The problem](#1-the-problem)
2. [The big picture](#2-the-big-picture)
3. [The pieces](#3-the-pieces)
4. [The six modules](#4-the-six-modules)
5. [When the harness already has the feature](#5-when-the-harness-already-has-the-feature)
6. [The Planner](#6-the-planner)
7. [The life of one tool output](#7-the-life-of-one-tool-output)
8. [Adding a module](#8-adding-a-module)
9. [PrismBench, the testbed](#9-prismbench-the-testbed)
10. [What we found](#10-what-we-found)
11. [Running it](#11-running-it)
12. [Repository map](#12-repository-map)
13. [Limits and open work](#13-limits-and-open-work)

---

## 1. The problem

An **agent harness** is the program around the model: it builds the prompt, calls the model, runs the tools the model asks for, and feeds the results back. Every tool result stays in the conversation, and every later model call pays to read it again. A single `git diff` of a large commit can add 25,000 tokens that the agent then re-reads on every turn.

Harnesses and add-on tools already attack this, each in its own way:

| Technique | Acts on | Where it exists today |
|---|---|---|
| Compress or offload a large tool output | a tool result | Headroom; Claude Code saves outputs over 30K characters to a file and shows a preview; Pi cuts at 50 KB |
| Delegate reading to a cheaper model | a tool result | shunt |
| Load tool definitions on demand | the request's tool list | Claude Code's tool search |
| Mask or compact old context | the request's history | Pi's compaction, observation masking |
| Reuse an unchanged tool result | a tool call | rarely built |

Three problems follow. Each technique is wired into one harness, so it can't be moved. Two techniques can't be stacked with any idea of what the combination does. And each tool reports its own savings in its own units, so nothing can be compared. Prism's answer is one interface for the techniques, a thin adapter per harness, and one meter that sees the actual bill.

## 2. The big picture

Prism attaches to a harness at two narrow boundaries and changes nothing inside it.

```
                    tool calls and results                 
                 ┌──────────────────────────► Adapter ──────► Tool-output modules + Planner
                 │   (hooks / extension)                       M1b summarize · M3 delegate
 ┌──────────────┐│                                             M4 offload · M5 reuse
 │ Agent harness ├┤                                                     │
 │ Claude Code  ││                                                     ▼
 │ or Pi        ││   model requests                              ┌──────────┐
 └──────────────┘└──────────────────────────► Gateway ──────────►│  Store   │
                     (base URL)                 │  request modules│ (SQLite) │
                                                │  M1a · M2       └──────────┘
                                                ▼                     ▲
                                           Model API ─────────────────┘
                                                        usage and cost of every call
```

- The **adapter** sees every tool call and every tool result. It can rewrite a result before the model sees it, rewrite a call's arguments, or answer a call without running it.
- The **gateway** is a reverse proxy the harness uses as its API base URL. It sees every model request, can rewrite it, and records the usage and price of every call.
- **Modules** are the techniques. Each declares which of those powers it needs.
- The **Planner** chooses, for each large tool output, which module (if any) should act on it.
- The **store** is one SQLite file per experiment. Everything else reads and writes it: originals of rewritten outputs, decisions, events, and per-call costs.

## 3. The pieces

### 3.1 The gateway (`prism/gateway/`)

The gateway is an Anthropic-compatible reverse proxy. A harness points its API base URL at `http://HOST:PORT/run/<run_id>`, which tells the gateway which run (and so which configuration) a request belongs to. For each model request it:

1. runs the request-layer modules configured for that run (M2 masking; M1a's routing),
2. forwards the request upstream and streams the response back unchanged,
3. records the usage fields (uncached input, cache writes by time-to-live, cache reads, output), the dollar cost at list prices, the latency and the time to first byte.

A request no module touched is forwarded byte for byte. The pricing table (`pricing.py`) knows each model's prices, including that cache writes cost 1.25× input at the 5-minute time-to-live and 2× at the 1-hour one, and that cache reads cost a tenth of input. Calls made by M3's worker model carry a header that marks them, so the worker's cost is part of the run's total.

Because the gateway sees the bill, it is also how Prism measures techniques it didn't build: a third-party tool attached to the harness is metered exactly like a Prism module.

### 3.2 The adapters (`prism/adapters/`)

An adapter is the only harness-specific code. It translates the harness's tool events into Prism's own types (`ToolCall`, `ToolResult`), runs the tool-layer modules, and translates the decision back.

**Claude Code** needs no code changes. The launcher (`claude_code/launch.py`) gives it a settings file with hook entries, one MCP server entry, and a base URL pointing at the gateway.

- Claude Code runs the hook (`claude_code/hook.py`) on every `PreToolUse` and `PostToolUse` event. A rewritten result goes back as `updatedToolOutput` in the tool's own output shape; a short-circuited call becomes a denial whose reason is the cached answer.
- When Claude Code has saved a large output to a file, the hook reads the full output from that file, so modules see the whole thing, not the preview.
- A failed shell command is a tool *failure*, whose output no hook may replace. When tool-output modules are on, the adapter appends an exit-code echo to shell commands so the command succeeds, the hook fires, and the model still sees `[exit code: N]`.
- The hook never fails the agent: any error is logged and the event passes through unchanged.

**Pi** needs one TypeScript extension (`pi/extension/prism.ts`) and no change to Pi. The extension routes Pi's model provider through the gateway, forwards each `tool_call` and `tool_result` event to a small Python bridge (`pi/bridge.py`) that runs the same modules, and registers `prism_expand` as a native Pi tool. Pi's result event also fires for failed calls, so Pi needs no exit-code wrapper.

**Any other harness** that lets you set an API base URL gets the gateway alone: telemetry and the request-layer modules, nothing that needs tool events.

| Harness | Attaches by | Code |
|---|---|---|
| Claude Code | hooks, an MCP server, a base URL | 260 lines of Python |
| Pi | one extension, no Pi changes | 90 lines of TypeScript + 159 of Python |
| Any harness with a base URL | the gateway only | none |

The same configuration enables, disables or configures a module in either harness, and an end-to-end test checks that the model receives byte-identical output through Claude Code and through Pi.

### 3.3 The runtime and capabilities (`prism/core/`)

Every module declares the **capabilities** it needs, and every adapter declares the capabilities its harness exposes:

| Capability | Meaning |
|---|---|
| `request_rewrite` | rewrite the full model request |
| `tool_output_rewrite` | replace a tool's result before the model sees it |
| `tool_input_rewrite` | rewrite a tool's arguments before it runs |
| `tool_short_circuit` | skip running a tool and answer from Prism |
| `agent_tools` | give the agent extra tools, such as `prism_expand` |
| `telemetry` | observe the usage and cache fields of every model call |

When a run starts, the runtime (`runtime.py`) loads each configured module against the adapter's capabilities. A module the harness can't support is **refused and reported by name**, never silently skipped. `prism capabilities` prints the whole module-by-harness matrix: Claude Code and Pi support all six modules; a base-URL-only harness supports M2.

Without the Planner, tool-layer modules run in configuration order and the first module that claims an output rewrites it. With the Planner on, the output-rewriting modules (M1b, M3, M4) don't race: the Planner prices each one and picks.

### 3.4 The store (`prism/core/store.py`)

One SQLite file per experiment directory, shared by the gateway (threads) and the per-event hook processes (WAL mode, one connection per thread). Its tables:

| Table | Holds |
|---|---|
| `runs` | each run's configuration and metadata |
| `artifacts` | the original of every output a module rewrote, keyed by a reference id |
| `events` | tool calls and results, Planner decisions, transforms, expansions, re-reads, masking passes |
| `requests` | one row per model call: tokens by kind, cost, latency, role (main or worker) |
| `result_cache` | M5's cached tool results |
| `ledger` | the residency ledger: what is masked, what a pointer refers to, which files were edited |

Every metric in the reports is computed from this store, which is why native features, third-party tools and Prism's own modules are all accounted for the same way.

### 3.5 Recovering originals: `prism_expand` and recovery debt

Whenever a module shortens or hides an output (M1b, M2, M3, M4), the original goes into the store and the agent sees a reference such as `ref_ab12cd34ef`. The agent can call one tool, `prism_expand(ref, lines?, query?)`, to get the original back, a line range of it, or the sections most relevant to a query.

Getting it back costs tokens and turns. Prism calls that **recovery debt** and counts it for every module the same way: every expansion is logged, and so is every re-read (the agent running the same read or command again instead of expanding). A module that saves 14,000 tokens and causes 20,000 tokens of re-reads has lost money, and the debt metric shows it.

## 4. The six modules

Each module ships a baseline variant (the simple version from prior work) and a Prism variant, so the testbed can compare them.

| Module | What it does | Variants | Needs |
|---|---|---|---|
| **M1a** tool router | Replaces many MCP servers with one router exposing `prism_tool_search` and `prism_tool_call`, so the tool list (the first block of the cached prompt) never changes; schemas arrive as search results | eager loading or the harness's native tool search (baselines); the router | agent tools |
| **M1b** PD-Out | Replaces a large output with tiers: tier 0 a shape summary plus every error line verbatim; tier 1 excerpts matched to the task by BM25; tier 2 the raw content through `prism_expand` | `max_tier` 0, 1 or 2 | output rewrite |
| **M2** masking | When the request passes 75% of a context budget, hides old tool outputs until it is under 50%; masks are permanent, so each pass costs at most one cache rebuild | recency (oldest first); relevance (superseded outputs first, then lowest BM25 relevance; never the working set) | request rewrite |
| **M3** delegate | A cheap worker model (Haiku) reads a large output in a separate context; the main model sees the worker's report plus a reference to the original | lines (anything over N lines, shunt's rule); task class (documents, logs, data and search results over 3,000 tokens; never code being edited, test output, or failed calls) | output rewrite |
| **M4** offload | Compresses an output and appends a reference to the stored original | truncate (head and tail, unrecoverable); dedupe (fold near-duplicate lines, keep errors); headroom (Headroom's own compressor) | output rewrite |
| **M5** result cache | Reuses a tool result when the call repeats | exact (same tool and arguments, with a time-to-live); workspace (keyed on a digest of the files the call depends on: a pointer if the earlier output is still in context, a diff if the file changed) | output rewrite; optional short-circuit |

M5's workspace variant is how Prism handles **cache invalidation**: a cached read is keyed on the file's content digest, a cached search on the tracked tree, so a changed file never returns a stale result. M2 never masks an output that an M5 pointer refers to.

## 5. When the harness already has the feature

Several modules overlap something a harness does natively. The adapter profiles (`adapters/base.py`) declare those overlaps:

| Harness | Native feature | Overlaps |
|---|---|---|
| Claude Code | auto-compaction (can be turned off) | M2 |
| Claude Code | tool search for MCP schemas (can be turned off) | M1a |
| Claude Code | saves outputs over 30K characters to a file, shows a ~2 KB preview (always on) | M4 |
| Claude Code | truncates failed-command output (always on) | M1b |
| Claude Code | subagents (can be turned off) | M3 |
| Pi | compaction (can be turned off) | M2 |
| Pi | truncates built-in tool output at 50 KB or 2,000 lines (always on) | M4 |

For each overlap a module's policy is **combine** (run both), **defer** (let the native feature do it), or **override** (turn the native feature off and run the module). We measured where it matters: Claude Code's native tool search saved 45% on a 100-tool task against the router's 21%, so the default is to defer. The Planner also treats "the harness already saved this to a file" as an option with its own price (see below).

## 6. The Planner

The Planner (`prism/planner/`) decides, for each large tool output, what to do with it: **leave** it, **delegate** it (M3), **summarize** it (M1b) or **offload** it (M4). It prices every option and applies the cheapest:

```
Cost(option) = keep(tokens that enter the context)        one cache write now, a cache read on every later call
             + action cost                                  the worker model's dollars and latency (M3)
             + P(expand) × (keep(tokens read back)          expected recovery debt
                            + extra calls × one more turn)
```

Prices come from the run itself: the gateway's telemetry says which model and cache time-to-live the run is using. Sizes, expansion rates and worker costs come from **priors** measured on earlier runs (`prism planner calibrate`). "Leave" knows about native offloading: if Claude Code already replaced the output with a preview, leaving it costs the preview plus the measured chance that the agent reads the file back.

The Planner went through five versions, each fixing what live runs showed was wrong:

| Version | Condition | What it added | Why |
|---|---|---|---|
| v1 | `C7_planner` | the token-accounting model above, priors from 237 runs | first version |
| v2 | `C8_planner_v2` | read-backs of saved outputs priced as their own class; uncertainty-priced recovery; a 5% margin over leave | v1 delegated a read-back the agent then re-read |
| v3 | `C9_planner_v3` | "leave" is charged for the re-reads it gets anyway | delegation was overcharged; documents left alone are re-read 40% of the time |
| v4 | `C10_planner_v4` | a diff class; recovery priced as a share of the output; a turn priced at what the run's turns really cost | v3 summarized a 25K-token diff and the agent paged through the original |
| v5 | `C11_planner_v5` | **outcome priors**: where a module's end-to-end effect on a content class has been measured, that measurement prices the option | the parts can't see turns the agent adds or saves |

v5 is the version in the results. Every decision is logged with its inputs, so `prism planner replay` can price the same decisions again under other priors (for example, priors calibrated without the task being tested, to check that they transfer).

There is also a control, `C11_planner_idle`. It prices and logs every decision exactly like v5 but never applies one. Paired against the baseline it measures the cost of Prism's mere presence (hooks, gateway, the extra tool); paired against v5 it measures the cost of the decisions.

## 7. The life of one tool output

Here is what happened in the recorded demo run, on a task that hides one behavior change inside a 3,500-line commit. (The demo replays this run; see [docs/demo.md](demo.md).)

1. **The agent asks for the diff.** Claude Code runs `git diff HEAD~1 HEAD`. The output is 25,662 tokens, so Claude Code saves it to a file and gives the model a ~2 KB preview.
2. **The hook sees the result.** The adapter reads the full output from the saved file and hands it to the runtime as a `ToolResult`.
3. **The Planner prices it.** Content class: diff, already persisted natively. Leave $0.212, offload $0.230, summarize $0.233. It **leaves** it. The decision is logged as a `plan` event.
4. **The agent reads the saved file back** (14,585 tokens). This is a read-back, its own content class. Delegate −$0.026, leave $0.144. The Planner **delegates**.
5. **M3 runs.** The original goes into the store under a new reference. Haiku reads the 14,585 tokens with the task in hand and reports back in 542 tokens. The worker's call goes through the gateway, which prices it ($0.010). The hook returns the report plus the reference as the tool's output.
6. **The agent reads further** (11,081 tokens): delegated again, 748 tokens back.
7. **The agent narrows** with a few small `git show` calls, which are too small to price, and writes its answer.
8. **The runner checks the answer** (correct) and computes the run's metrics from the store.

Against a same-time run of the unmodified harness on the same task, which read 15K and then 11K tokens straight into its context: $0.31 against $0.54, 43% cheaper, peak context 42K against 85K tokens. It took longer, 180 against 72 seconds, because each worker read sits on the critical path.

## 8. Adding a module

A new technique is one class. It subclasses `PrismModule`, declares the capabilities it needs, overrides the hooks it uses (such as `on_tool_result` or `on_request`), and registers itself with `@register`. The runtime then loads it in any harness whose adapter provides those capabilities, and the testbed measures it like everything else.

The walkthrough in [docs/adding-a-module.md](adding-a-module.md) builds `examples/modules/ansi_clean.py`, a 39-line module that strips ANSI color codes and progress-bar redraws from shell output, and shows it running through Claude Code, Pi and the gateway from the same config.

## 9. PrismBench, the testbed

Changing an agent's context changes what it does next, so recorded traces can't measure a technique's effect on a whole task. PrismBench runs everything **live and end to end**.

### Tasks

Every task has a deterministic starting state and an outcome that can be checked.

| Group | Tasks | Checked by |
|---|---|---|
| 8 synthetic, output-heavy | `doc_qa` (40K-token handbook), `sla_credit` (three contracts), `diff_review` (3,500-line diff), `api_changes` (two release tags), `log_triage` and `lock_leak` (large logs), `suite_fix` (200 KB test report), `bug_fix` (failing suite) | exact answer, or tests pass |
| 3 synthetic controls | `data_analysis`, `repo_qa`, `many_tool` (100 MCP tools) | exact answer |
| 28 real bug fixes | SWE-bench Verified instances from pytest, pylint, sphinx, requests, flask and seaborn, rebuilt as local virtual environments | the instance's own fail-to-pass and pass-to-pass tests |
| 20 real reading tasks | on 10 of those repositories: *locate* (name the files the fix changes) and *review* (find the fix inside a real 3,000 to 27,000-line catch-up commit) | the maintainers' patch |

The synthetic tasks are deliberately built around one large output; the real ones are not.

### Conditions

A **condition** is one Prism configuration (`prism/bench/conditions.py`). The main ones:

- `C0_baseline` and `C0_recheck*`: the unmodified harness. A recheck is a fresh baseline run alongside a later batch.
- `C1_pdout` through `C5_cache`: one module each. `C6_stack`: every module at once.
- `C7_planner` to `C11_planner_v5`: the Planner versions. `C11_planner_idle`: the control.
- `A_*`: variant ablations. `N_cc_toolsearch`: Claude Code's native tool search.
- `R1_headroom`, `R2_rtk`, `R3_context_mode`: the third-party tools attached as shipped, with Prism only observing.

### How a run works (`prism/bench/runner.py`)

For each task, condition, harness and repetition, the runner:

1. builds the task's starting state in a fresh work directory,
2. registers the run with its full configuration, a digest of the task state, and the harness, model and code versions,
3. launches the harness pointed at the gateway with the adapter attached,
4. checks the outcome and computes the metrics from the store,
5. appends one JSON record to `results.jsonl`.

Conditions are interleaved within each task and repetition, so time-varying API behavior doesn't favor one of them. A batch is described by a plan file in `plans/`.

### Surviving long batches (`prism/bench/recovery.py`)

A batch can run for days on a subscription. The runner waits out usage limits using the API's rate-limit headers, stops cleanly at the weekly limit, retries transient API errors and harness crashes, and re-runs **stalled** runs: a run with a long silent gap may have lost its prompt cache, which makes its cost meaningless. `--resume` continues any interrupted batch from where it stopped.

### What is measured (`prism/bench/metrics.py`)

Task success; total cost over every model call, the worker's included; tokens by kind (uncached input, cache writes, cache reads, output); cache hit rate; peak context; model calls and tool calls; wall time and latency; tokens Prism saved locally; recovery debt (expansions and re-reads); subagent use; hook overhead.

### How results are compared (`prism/bench/report.py`)

Each Prism run is paired with the baseline run of the same task and repetition. The effect is the **paired ratio of means**, mean(Prism cost − baseline cost) / mean(baseline cost), with a **bootstrap 95% confidence interval**. An effect counts as significant only when its interval excludes zero.

## 10. What we found

All numbers are API-equivalent cost changes against a same-time baseline, from 1,154 live runs (about $404 at list prices) on Claude Code with Sonnet 4.6. Each finding links to its results page in `reports/results/`.

**Each technique wins on one kind of output and loses on another** (full matrix, 5 repetitions):

| Output | Helps | Hurts or does nothing |
|---|---|---|
| 40K-token handbook | delegate −62% | offload +24% |
| 3,500-line diff | delegate −57% | all modules stacked +3% |
| data-heavy test output | summarize −43% | delegate, offload ±5% |
| large logs | offload −21% | summarize, delegate: not significant |
| 100 tool definitions | native tool search −45% | Prism's router −21% |

Stacking every module cancels delegation on the diff: summarizing claims the output first. So no fixed configuration wins everywhere, which is what the Planner is for.

**The Planner picks per output.** Planner v5 saves on all eight output-heavy tasks, six significantly: **−38% [−46, −29]** pooled, every Prism run correct. The best single module per task, known only in hindsight, averaged −44% on the five original tasks.

**Savings a tool reports are not savings on the bill.** On the same eight tasks:

| Tool | Its own ledger claims | Measured |
|---|---|---|
| Headroom | 6.2× the measured saving | −24% |
| RTK | 1/50 of the measured saving | −18% |
| context-mode | 4.6× the measured saving | −16% |
| Prism Planner v5 | (the gateway meters it) | −38% |

Ledgers count tokens they touched and price them as fresh input, though most would have been cache reads at a tenth of the price, and they miss follow-up reads.

**On real repositories, nothing moves.**

| Workload | Planner v5 vs. baseline | Share of tool outputs over 5,000 tokens |
|---|---|---|
| 8 synthetic tasks | −38% [−46, −29] | 20% |
| 28 real bug fixes | +3% [−14, +25] | 0.4% |
| locate the fix (10 issues) | +11% [−7, +31] | 1% |
| find the fix in a real commit (10 issues) | −1% [−4, +3] | 3% |

Real agents grep and read a few hundred lines; they never opened the 27,000-line commits. With nothing large in the context, the modules have nothing to act on. The idle control splits the fix-slice result into presence (+7%) and decisions (−3%), both within the noise.

**Rewriting old context fights the prompt cache.** M2 masking on the two real fixes whose contexts grew long enough to trigger it: cache reads −37%, but cache writes +520% and cost **+97%**. Each masking pass rewrites old messages, so the cache misses everything after the system prompt and the whole conversation is written again at the 1-hour price. Tool outputs were only a fifth to a third of those contexts, so masking never reached its target and fired again on nearly every request. A pass pays only when it removes more than `(write price − read price) / (read price × turns left)` of the context. Modules that act before an output enters the history never pay this.

**Defaults these results suggest:** delegate documents and read-backs of saved outputs; summarize data-heavy test output; offload large logs; leave outputs the harness already saved; defer to native tool search; don't rewrite history under a caching harness.

## 11. Running it

Setup and tests (183 tests; the end-to-end ones need the `claude` CLI and Pi):

```bash
python -m venv .venv
.venv\Scripts\activate              # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev,headroom]"
pytest
```

Everyday commands:

```bash
prism capabilities                                     # module × harness matrix, with native overlaps
prism gateway --config my.toml                         # the proxy on :8787 in front of api.anthropic.com
prism bench run --mock --tasks log_triage              # offline dry run of the whole pipeline, no spend
prism bench run --tasks log_triage --conditions C0_baseline,C4_offload --reps 2   # live
prism bench run --plan plans/<plan>.json --out runs/<dir>                         # a planned batch
prism bench run --resume --out runs/<dir>              # continue an interrupted batch
prism bench report runs/<dir> --baseline C0_recheck7   # paired deltas with intervals
prism planner calibrate ...                            # measure the Planner's priors from runs
prism planner replay ...                               # re-price logged decisions under other priors
prism bench swe fetch|validate|list                    # build and check the SWE-bench tasks
prism demo replay|live|export ...                      # the side-by-side demo (docs/demo.md)
```

A configuration enables modules the same way for every adapter:

```toml
[modules.m3_delegate]
variant = "task_class"

[modules.m2_masking]
variant = "relevance"
context_window = 100000
```

Live runs use `ANTHROPIC_API_KEY` if it is set, and otherwise Claude Code's own login. Costs are always priced at API list rates by the gateway. Pi has no subscription login, so it runs live only with an API key.

## 12. Repository map

```
prism/
├── core/        module API, capabilities, runtime, session, store, prism_expand, workspace digests
├── gateway/     the proxy, usage extraction, pricing
├── adapters/    claude_code/ (hooks + launcher), pi/ (extension + bridge), mcp_generic/ (MCP server, router)
├── modules/     m1a_tool_router, m1b_pd_out, m2_masking, m3_delegate, m4_offload, m5_result_cache
├── planner/     cost model, priors, replay
├── bench/       runner, recovery, metrics, report, conditions, tasks/ (synthetic + SWE-bench)
└── demo/        the side-by-side demo page and its standalone export
plans/           batch plans (which tasks × conditions × reps)
reports/         checkpoints, results pages (findings F1–F48), TODO
examples/        the 39-line example module
docs/            this document, the demo guide, the add-a-module walkthrough, the project plan
tests/           183 tests
```

Rough sizes, in non-blank lines: core 780, gateway 370, the six modules 770, Planner 740, bench runner and analysis 1,290, tasks 2,570.

## 13. Limits and open work

- **One model.** Every live run used Sonnet 4.6. Prices and agent behavior differ by model.
- **Pi is verified offline only.** The same modules run through Pi and produce byte-identical model input, but Pi needs a paid API key for live runs, and the project ran on a subscription.
- **The synthetic tasks favor optimization.** They were built around one large output. On real repositories the effect is zero within ±15%, so the synthetic savings are an upper bound on what these techniques do for everyday coding.
- **Subscription caching.** Subscription traffic writes the prompt cache at the 1-hour price, which makes context rewriting (M2) costlier than it would be on an API key's 5-minute cache.
- **Not done:** a proxy-only third harness as a live demo; tier and variant ablations; a masking module that only fires when it can pay for its rebuild; a stall rule that reads the cache time-to-live from the run instead of assuming five minutes.

**Where to read more:** the [project plan](prism-project-plan.md); the [reports index](../reports/README.md), which lists every checkpoint and results page; the [TODO](../reports/TODO.md); the [demo guide](demo.md); and the [add-a-module walkthrough](adding-a-module.md).
