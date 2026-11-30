# Prism

A harness-agnostic framework for context and cost optimizations in LLM coding agents, plus **PrismBench**, a cost-complete end-to-end evaluation.

Existing tools (Headroom, RTK, context-mode, shunt) each ship their own harness integrations, metrics, and evaluation. Prism is the shared layer where these techniques can be plugged in, compared, and combined.

## Contributions

| # | Contribution |
|---|---|
| C1 | **Prism library**: harness-agnostic module API, two-layer runtime (gateway + adapters), capability matrix with graceful degradation |
| C2 | **PrismBench**: live end-to-end runner measuring task success, real dollars (incl. cache read/write pricing), latency, and recovery debt |
| C3 | **PD-Out**: tiered progressive disclosure for tool outputs |
| C4 | **Cache-aware Planner**: per-event arbitration between optimizations using measured cache prices and hit rates |

## Layout

```
prism/
├── core/       # module API, capabilities, session, residency ledger, state store
├── gateway/    # Layer A proxy (Anthropic + OpenAI-compatible), telemetry, pricing tables
├── adapters/   # claude_code/ (hooks + MCP), pi/ (extension), mcp_generic/
├── modules/    # M1a tool router, M1b PD-Out, M2 masking, M3 delegate, M4 offload, M5 result cache
├── planner/    # cost model + policy
└── bench/      # tasks, live-run runner, metrics, analysis
docs/           # project plan and proposal
tests/
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev,headroom]"
pytest
```

## Quickstart

```bash
prism capabilities                          # which modules each harness integration supports
prism gateway --config my.toml              # Layer A proxy on :8787 -> api.anthropic.com
prism bench run --mock --tasks log_triage   # offline dry run of the whole pipeline (no spend)
prism bench run --tasks log_triage --conditions C0_baseline,C4_offload --reps 2   # live
prism bench report runs/<dir>
```

A config enables modules identically for every adapter:

```toml
[modules.m4_offload]
variant = "headroom"      # baseline: "truncate"
threshold_tokens = 2000

[modules.m2_masking]
variant = "relevance"     # baseline: "recency"
context_window = 100000
```

## Docs

- [How Prism works](docs/how-prism-works.md): the whole project in one document, from the architecture to the results
- [Giving the demo](docs/demo.md)
- [Adding a module](docs/adding-a-module.md)
- [Project plan](docs/prism-project-plan.md)
- [Proposal (LaTeX)](docs/proposal-revised.tex)
- [Reports, checkpoints, results](reports/README.md)
