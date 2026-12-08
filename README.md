# Prism

A harness-agnostic library for context and I/O optimizations in LLM coding agents, plus **PrismBench**, a live end-to-end testbed that prices every model call.

Coding agents pay for every token of context on every model call, and tool outputs (diffs, logs, documents, test reports) make up most of it. Tools such as Headroom, RTK, context-mode and shunt shrink that context, but each ships its own integration for one harness and reports its own savings, so none can be moved, combined or compared. Prism runs these techniques as modules behind one interface, in Claude Code and Pi from one configuration, and measures all of them with the same meter: the bill.

## Results in brief

From 1,154 live Claude Code runs (Sonnet 4.6, $404 at API list prices), each paired with a same-time baseline of the unmodified harness, with 95% bootstrap confidence intervals:

- **Each technique wins on one kind of output and loses on another.** Delegation saves 62% on a large document; offloading the same document costs 24% more. Turning every module on at once can cancel the winner.
- **The Planner picks per output.** Planner v5 cuts cost by 38% [−46, −29] on eight output-heavy tasks, with every answer correct.
- **Self-reported savings are unreliable.** Headroom's, RTK's and context-mode's own ledgers misstate what they save by 4.6× to about 50×, in both directions.
- **Real repositories leave little to save.** On SWE-bench Verified no technique has a significant effect: under 4% of real tool outputs are large, against 20% on the synthetic tasks.
- **Rewriting old context breaks the prompt cache.** Masking cut cache reads by 37% but raised cost by 97%, because every pass rebuilds the cache.

The full write-up is [docs/how-prism-works.md](docs/how-prism-works.md); every finding (F1–F48) has a results page under [reports/](reports/README.md).

## What's here

| Part | What it is |
|---|---|
| **Prism library** | A module API with explicit capability declarations; a gateway (reverse proxy at the harness's API base URL) for model requests; per-harness adapters for tool events; six modules; recoverable originals through one agent tool, `prism_expand` |
| **Planner** | Prices leaving, delegating, summarizing and offloading each large tool output, from priors measured on earlier runs, and applies the cheapest (versions v1–v5) |
| **PrismBench** | Live runs of tasks with checkable outcomes, same-time paired baselines, bootstrap CIs, cost by token kind (cache reads and writes included), recovery debt, and resumable multi-day batches |
| **Demo** | `prism demo`: one task side by side with and without Prism, the benchmark across tasks, and the real-repository results, on a web page or as one standalone HTML file |

A module the harness cannot support is refused by name, never silently skipped; `prism capabilities` prints the module × harness matrix.

### Modules

| Module | What it does | Compared against |
|---|---|---|
| M1a router | One stable router tool replaces many MCP servers, so the cached tool list never changes | every server attached directly; the harness's own tool search |
| M1b PD-Out | Tiered disclosure of a tool output: a shape summary plus every error line, excerpts, the raw output on request | fewer tiers (ablations) |
| M2 masking | Above 75% of a context budget, hides old tool outputs until under 50% | recency order |
| M3 delegate | A cheaper worker model reads a large output and reports back | shunt's line-count rule |
| M4 offload | Compresses an output (truncate, dedupe or Headroom) and keeps a reference to the original | truncate |
| M5 cache | Reuses a repeated tool result, keyed exactly or on a workspace digest | exact key |

## Layout

```
prism/
├── core/       # module API, capabilities, runtime, session, store, prism_expand, workspace digests
├── gateway/    # Anthropic-compatible reverse proxy, usage extraction, pricing
├── adapters/   # claude_code/ (hooks, launcher), pi/ (extension, bridge), mcp_generic/
├── modules/    # m1a_tool_router .. m5_result_cache
├── planner/    # cost model, priors (v1–v5), replay
├── bench/      # runner, recovery, metrics, report, conditions, tasks/ (synthetic and SWE-bench)
└── demo/       # side-by-side demo page and standalone export
plans/          # the batch plans behind the results (task × condition × repetitions)
reports/        # checkpoints and results pages (F1–F48)
docs/           # how Prism works, giving the demo, adding a module, project plan, proposal
examples/       # a complete 39-line module
tests/          # 183 tests, all offline
```

## Setup

Requires Python 3.11 or later.

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev,headroom]"
pytest                         # runs offline against a scripted mock upstream
```

Live runs also need:

- **Claude Code**, installed and logged in (the results used version 2.1.274).
- **Pi** (optional), installed with `npm install --prefix "$LOCALAPPDATA/prism/pi" @mariozechner/pi-coding-agent`, or pointed to with `PRISM_PI_BIN`. Pi calls the API directly, so it needs `ANTHROPIC_API_KEY`.
- **SWE-bench tasks** (optional): `prism bench swe fetch` downloads instances and `prism bench swe validate` checks that each one's tests fail before the fix and pass after it on your machine.

## Quickstart

```bash
prism capabilities                            # which modules each harness supports

# the whole pipeline against a scripted mock upstream: Claude Code runs, nothing is spent
prism bench run --mock --tasks log_triage --conditions C0_baseline,C11_planner_v5 --reps 1 --out runs/mock
prism bench report runs/mock --baseline C0_baseline

# live: one task, baseline vs. Planner v5, two repetitions
prism bench run --tasks doc_qa --conditions C0_baseline,C11_planner_v5 --reps 2 --out runs/try
prism bench report runs/try --baseline C0_baseline

# reproduce a batch from the results: plans/ holds every plan
prism bench run --plan plans/planner-v5-cc.json --out runs/planner-v5
prism bench run --resume --out runs/planner-v5   # continue after an interruption
prism bench report runs/planner-v5 --baseline C0_recheck5

prism planner calibrate | replay ...           # measure priors; re-price logged decisions
prism gateway --config my.toml                # the proxy alone, at http://127.0.0.1:8787/run/<run_id>
```

Every condition (module combinations, Planner versions, the idle control, the third-party tools) is defined in [prism/bench/conditions.py](prism/bench/conditions.py). Each results page names the plan and command that produced it. [docs/demo.md](docs/demo.md) gives the demo commands.

A config enables modules identically for every adapter:

```toml
[modules.m4_offload]
variant = "headroom"      # baseline: "truncate"
threshold_tokens = 2000

[modules.m2_masking]
variant = "relevance"     # baseline: "recency"
context_window = 100000
```

## Adding a module

A new technique subclasses `PrismModule`, declares the capabilities it needs, overrides the hooks it uses (`on_request`, `on_tool_call`, `on_tool_result`) and registers itself. The runtime then loads it in any harness that supports those capabilities, and PrismBench measures it like any other module. See [docs/adding-a-module.md](docs/adding-a-module.md) and the 39-line example in [examples/modules/ansi_clean.py](examples/modules/ansi_clean.py).

## Docs

- [How Prism works](docs/how-prism-works.md): the whole project in one document, from the architecture to the results
- [Giving the demo](docs/demo.md)
- [Adding a module](docs/adding-a-module.md)
- [Project plan](docs/prism-project-plan.md)
- [Proposal (LaTeX)](docs/proposal-revised.tex)
- [Reports, checkpoints, results](reports/README.md)
