# Checkpoint lightning talk (Oct 26–30)

**Deck:** [Prism: checkpoint talk](https://claude.ai/artifact/2EAHQX4mHRccZMoTi78A4t). It is private until shared from the deck's Share menu. Speaker notes are on each slide.

**Format:** 15 talks in 75 minutes, so about 5 minutes: 8 slides at about 35–40 s each.

| # | Slide | Time | Part |
|---|---|---|---|
| 1 | Prism (title) | 0:20 | Intro |
| 2 | The problem: optimizations built in isolation | 0:45 | Problem |
| 3 | Architecture: two integration points | 0:45 | What Prism solves |
| 4 | Running example: one module, any harness | 0:40 | What Prism solves |
| 5 | When the harness already does it | 0:40 | What Prism solves |
| 6 | Work so far: built and running | 0:35 | Work so far |
| 7 | First results: no optimization wins everywhere | 0:45 | Work so far |
| 8 | Next: the Planner | 0:30 | Work so far |

## Proposal feedback and where it is addressed

| Feedback | Proposal (revised) | Since then | In the talk |
|---|---|---|---|
| A running example of how the system is generic across harnesses | §2 "Running example" (pytest output → M4 in Claude Code, Pi, a base-URL-only harness) | It's an end-to-end test now: the same config through real Claude Code and real Pi gives the model byte-identical output (`tests/test_pi_adapter.py`) | Slide 4 |
| What if a module is already implemented in the target harness? | §2 "When a harness already implements a module" (native feature = baseline; defer / override) | **Implemented:** per-module `native = combine \| defer \| override`; Claude Code declares tool search, auto-compaction, large-output offload, failed-output truncation and subagents. **Measured:** native tool search −45% vs. Prism's router −21% → defer; delegation combined with native offload −57% (plan §5.5, [full matrix](../results/2026-10-18-full-matrix-cc.md)) | Slide 5 |
| Add a design architecture graph | Figure 1 (TikZ) | Unchanged design; updated with the live components (shared store, PrismBench) | Slide 3 |
| Problem #1 reads as "existing optimizations aren't good enough", which may be outside Prism's scope | §1 reframed: "results can't be compared", not "tools are weak"; scope note in plan §1 | The full matrix supports this framing. The finding is about comparability (each module wins on one content type and loses on another; local savings ≠ cost), not a better compressor | Slide 2 (and slide 7) |
