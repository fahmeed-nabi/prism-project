# Prism: Measuring and Selecting Context and I/O Optimizations for AI Agents
### CS 6501 AI Systems (Fall '26) — Project Plan, Theme 3
*Revision 4 — the proposal was written from this plan. This revision brings back the tweaks from the original proposal ([AI_Systems_Project_Proposal.pdf](AI_Systems_Project_Proposal.pdf)) and the revision made after instructor feedback ([proposal-revised.pdf](proposal-revised.pdf)), so the plan and proposal match*

---

## 0. TL;DR

Existing tools (Headroom, RTK, context-mode, shunt) already compress, offload, and delegate, but each ships its own harness integrations, its own metrics, and its own evaluation. The ecosystem is fragmented: techniques are re-integrated for every harness, and there's no shared layer in which to plug them in, compare them, or combine them. Prism is that shared layer (C1). On top of it, Prism provides three things none of the existing tools do:

1. **PrismBench** — a cost-complete, end-to-end evaluation: task success + real dollars (with cache read/write pricing) + latency + **recovery debt** (the tokens/calls an agent spends undoing an optimization: `expand`, `retrieve`, `recall`, re-reads). Every existing tool reports a compressor-local metric instead.
2. **Tiered Progressive Disclosure for tool outputs (PD-Out)** — progressive disclosure is established for tool *schemas*; Prism applies it to tool *outputs* with measured expansion behavior.
3. **A cache-aware Planner** — one cost model that arbitrates *which* optimization to apply per event, instead of naively stacking tools that each optimize their own local metric and interfere with each other (especially via prompt-cache invalidation).

All of this runs **universally across harnesses** through a two-layer design: a request-layer proxy (any harness with a configurable API base URL) plus thin tool-layer adapters (hooks / extensions / MCP).

---

## 1. Problem Statement

How do we reduce the cost and inefficiency of managing an agent's context and tool I/O without hurting task performance—and without accidentally making other parts of the system more expensive?

Agent harnesses resend growing histories, dump large tool outputs into context, preload tool schemas, and use a frontier model for I/O-heavy grunt work. A crowded ecosystem of optimizations addresses each symptom, but each tool ships its own integrations, metrics, and evaluation. The ecosystem is fragmented: there's no shared layer in which to plug techniques in, compare them, or combine them. Three gaps follow, and each motivates part of Prism's design:

- **No common measurement.** Each optimization is evaluated by its own authors, on its own workload, with a metric local to that optimization. RTK reports reduction in bash output (estimated as bytes/4) and explicitly warns this is not a bill reduction. Headroom's accuracy evidence is single-turn benchmarks (GSM8K, TruthfulQA, SQuAD, BFCL), not agentic task success. Spotify's shunt reports ~90% token savings but no task-success measurement, while acknowledging the worker model missed a thread-safety bug. The problem is not that these tools are weak. Their results can't be compared, and none answers the end-to-end question: did the agent finish the task for less money and time? → *A common framework measures every optimization (third-party, harness-native, or Prism's own) with the same accounting on the same tasks.*
- **Hidden recovery cost.** Reversible compression (Headroom CCR, RTK `recall`, context-mode `ctx_search`, shunt re-reads) shifts cost to later turns. Nobody reports that cost. → *A framework that owns the ref/expand path counts it the same way for every technique.*
- **Prompt-cache cost.** Compaction, masking, and dynamic tool disclosure all rewrite the request prefix; caching rewards a stable prefix. Stacking tools can silently convert token savings into cache misses. → *Only a layer that sees every model request can observe this.*

> **Scope note (from instructor feedback on the proposal):** Prism is a common framework, not a better version of each tool. Problem #1 is framed as "results can't be compared," not "existing tools aren't good enough."

**Problem statement (as in the revised proposal):** Context and I/O optimizations for coding agents are built and evaluated in isolation, tied to particular harnesses and local metrics, so they cannot be reused, compared, or combined consistently, and their hidden recovery and prompt-cache costs go unmeasured.

**Research question (as in the proposal):** *Can we build a reusable, cross-harness system that measures and automatically selects cost-effective context and I/O optimizations for coding agents?*

- **"Measures"** = PrismBench's end-to-end accounting: task success, total cost including cache pricing, latency, and recovery debt (§7).
- **"Automatically selects"** = the Planner's per-event choice of the lowest expected-cost option (§6).

---

## 2. Landscape & Gap Analysis

| Tool | Layer / mechanism | What it optimizes | What it reports | Gap Prism fills |
|---|---|---|---|---|
| **Headroom** | Proxy + library + MCP; content-type router (JSON/AST/text model); CCR reversible store; CacheAligner (flags, never rewrites); live-zone-only compression; `wrap` for ~18 agents | Input tokens (and output via verbosity steering/effort routing) | Token reduction on seeded scenarios; single-turn QA/tool benchmarks | No agentic task-success eval; CCR retrieval cost unmeasured; no arbitration with other tools |
| **RTK** | PreToolUse command rewrite (Bash only; built-in Read/Grep/Glob bypass it); per-command filters; `recall` for failed/truncated output | Bash output size | % bash-output reduction, bytes/4 token estimate | No bill/task impact; no coverage of non-Bash tools |
| **context-mode** | MCP sandbox (`ctx_execute`: only stdout enters context); FTS5/BM25 index; intent-driven filtering >5 KB; PreCompact ≤2 KB state snapshot; hooks on 17 platforms incl. Pi | Tool-output bytes; session continuity | Bytes saved per tool | Savings are byte counts; no success/cost/debt eval |
| **Spotify shunt** | PreToolUse blocks large Reads (fixed 350-line threshold) → cheap worker model | Frontier-model tokens | ~90% token savings on bulk reads | Fixed threshold; quality loss acknowledged but not quantified; 10–30 s delegation latency |
| **spec-PTC** | Overlap tool calls with streaming generation in code-mode harnesses | Latency | ~1–1.2× speedup on RLM workloads | Latency-only; out of Prism's scope (future work) |

**Literature takeaways that shape the design**

- *Simple beats clever for compaction:* observation masking halves cost vs. a raw agent and matches LLM summarization's solve rate on SWE-bench Verified (Lindenbauer et al., 2025) → masking is Prism's compaction baseline, not summarization.
- *Caching is the biggest single lever:* prompt caching cuts agentic API cost 41–80% (Lumer et al., 2026) → every Prism module must be judged by its effect on cache reuse.
- *Compression and caching conflict:* query-aware compression invalidates the cached prefix on every call; cache hit rates are well below the ρ=1 the literature assumes (≈0.83 below a ~3.5k-token tier on Sonnet); a cost model with a crossover threshold predicts when each wins (Song, 2026, CAPC) → foundation for the Planner.
- *Dynamic tool disclosure breaks the prefix:* CacheRouter (Zha et al., 2026) keeps a fixed core tool set and routes long-tail tools through a sub-model channel to preserve cache → Prism's cache-stable tool disclosure variant.
- *Progressive disclosure buys context, not intelligence:* on long documents, one routing level is enough and a second never helps and sometimes hurts; the benefit is harness-dependent (He et al., 2026) → untested for tool outputs; Prism tests it.
- *Per-call cascades are structurally wasteful in agent loops* (Brick, 2026); task-level routing beats request-level (TRACE-Router, 2026) → Prism delegates by task/content class, not per call.
- *Imprecise cache invalidation is actively harmful* (Invalidation Contracts, 2026); stateless vs. stateful tool distinction matters (TVCache, 2026) → Prism keys tool-result caching on workspace state.

---

## 3. Contributions

| # | Contribution | Type | Why it's new |
|---|---|---|---|
| C1 | **Prism library** — harness-agnostic module API, two-layer runtime, capability matrix with graceful degradation | Systems / portfolio | Existing tools each ship their own adapters; Prism is the shared substrate (libCacheSim-style: one algorithm library, one eval framework) that *wraps* them as backends |
| C2 | **PrismBench** — live end-to-end runner with cost-complete accounting and recovery-debt metric | Evaluation / research | First apples-to-apples comparison of these techniques (and the existing tools) on task success + real cost |
| C3 | **PD-Out** — tiered progressive disclosure for tool outputs | New technique | PD is studied for schemas and documents, not tool outputs |
| C4 | **Cache-aware Planner** — myopic per-event arbitration: pick the option with the lowest immediate cost (expected token/cache cost, action cost, expected recovery debt), using measured cache prices and hit rates | New technique / research | Replaces naive stacking; turns "interaction effects" into a mechanism |

---

## 4. The Five Techniques (committed scope) — baseline vs. Prism variant

Each module ships a **baseline** (reproduces known practice, often by wrapping an existing tool) and a **Prism variant** (the novel angle). Both are toggles in PrismBench.

### M1. Progressive Disclosure (schemas + outputs)
- **M1a — Tool schemas.** Baseline: harness-native eager loading / native tool search. Prism variant: **cache-stable disclosure** — fixed core tool set + a single `prism_tool` router that searches (BM25) and invokes long-tail tools, so the main prefix never changes (CacheRouter pattern). Compare against dynamic schema injection that *does* mutate the tool list.
- **M1b — Tool outputs (PD-Out, C3).** Any output above a size threshold is replaced by:
  - **Tier 0:** shape summary — size, schema/keys, headings or file outline, counts, and all error/fatal lines verbatim
  - **Tier 1:** intent-matched excerpts (BM25 over chunks, keyed on the tool call's arguments and the latest user turn)
  - **Tier 2:** raw content via `prism_expand(ref, range|query)`
  - Expansions are **appended**, never rewrite history (cache-safe).
  - Research question: does "one level is enough" hold for tool outputs? Ablate T0-only, T0+T1, T0+T1+T2.

### M2. Cache- and relevance-aware context masking
- Baselines: harness-native auto-compaction; **observation masking** with rolling window M=10 (Lindenbauer et al.).
- Prism variant: **when the context gets too large, hide old tool outputs that are unlikely to be useful anymore.**

```
Agent makes request → gateway intercepts
        ↓
Context ≥ 75% of window?  ── no ──→ forward unchanged
        ↓ yes
Score each old, unmasked tool output for relevance
        ↓
Mask lowest-relevance outputs (largest first) until context ≤ 50%
        ↓
Forward request to LLM
```

  - **When:** the gateway checks context size on every outgoing request. M2 runs only when context reaches **75%** of the window and masks down to **50%**. The gap between the two numbers makes each run a real batch instead of a small rewrite on every request. Set 75% below the harness's native auto-compaction threshold so Prism runs first.
  - **Relevance** — three simple signals, no ML model:
    1. **Superseded?** The same file was read again later, or the same command re-run → the old result is probably stale. Mask it.
    2. **Current working set?** It concerns files being edited, unresolved errors, or failing tests (from the PreCompact state snapshot) → keep it.
    3. **Matches the task?** BM25 score against the latest user turn and open tasks; low score → mask.
  - **What masking looks like:** the output is replaced with a small placeholder; the original is kept in Prism's artifact store.
    ```
    [Previous tool output: giant_log.txt
     50,000 tokens — available via prism_expand(ref_17)]
    ```
  - **Retrieval = recovery debt:** if the agent later needs masked content (calls `prism_expand`, or re-reads the source), the relevant content is **appended** at the end of the context. The tokens and calls this costs are M2's recovery debt, and they directly measure mistakes in the relevance check.
  - **Masking is permanent** (the one rule that protects the cache): once masked, a placeholder is never unmasked or reworded. Masking decisions are recorded in the residency ledger and reproduced byte-for-byte on every later request. Retrieval appends; it never edits history.
  - **Cache effects are measured, not optimized:** M2 doesn't make cache-cost decisions itself. PrismBench logs the cache rebuild each masking run causes, and Section 6.3's cost model is used to analyze those runs (RQ3).
  - **Ablation:** recency window (M=10) vs. relevance-aware masking, at the same 75%/50% trigger.

### M3. Cheaper-model delegation
- Baseline: Spotify-style fixed threshold (large Read → cheap worker, default 350 lines).
- Prism variant: **content-/phase-aware delegation** —
  - Delegate by *task class*, not per call: bulk comprehension reads and pattern-matching boilerplate generation go to the worker; edit-targeted reads, debugging, and safety-critical reasoning never do.
  - Worker runs in a separate context, so the main model's prefix is untouched.
  - Quantify the quality cost shunt acknowledged but didn't measure: rate of worker summaries that lead to a later re-read or a wrong edit.

### M4. Tool-output compression / offloading
- **Wrap one existing backend, don't reimplement:** Headroom `compress()` with its CCR reversible store. Chosen over RTK because it handles every tool's output, not just Bash.
- **Mechanism:** a PostToolUse hook (or Pi `tool_result` event) passes each large tool output to the backend. The agent sees the compressed version plus a ref; the original is kept in Prism's artifact store.
  ```
  [Compressed output of `pytest -x` — 12,400 → 1,100 tokens
   full output: prism_expand(ref_42)]
  ```
- **Simple ref → expand interface:** the agent calls `prism_expand(ref)` to get the original, which is appended to the context. This is the same `prism_expand` tool that M1b and M2 use, so recovery debt is counted the same way in every module.
- **Measure:**
  - **Savings:** tokens removed and the resulting $ change, from gateway telemetry.
  - **Recovery debt:** number of `prism_expand` calls, the tokens they bring back, and re-reads of the original source.
  - **Net:** savings minus debt, and the debt ratio (debt tokens ÷ tokens saved).
- **Floor for comparison:** simple head/tail truncation, which has no expand.

### M5. Tool-result caching
- Baseline: exact-match memoization on (tool, canonical args) with TTL.
- Prism variant: **workspace-state-keyed, delta-aware caching**, designed for coding agents —
  - Key = tool + args + digest of the relevant workspace state (file content hashes / git tree hash), so results are invalidated precisely when a write tool touches the underlying files (avoids the "imprecise invalidation is harmful" failure).
  - Stateful vs. stateless tool classification (TVCache distinction): reads/greps/test runs are cacheable given the state digest; network/side-effecting tools aren't.
  - **Delta-aware return:** if the identical result is still resident in context, return a pointer ("unchanged since turn k"); if the file changed, return a diff instead of the full content.
  - Interaction hook: the pointer is valid **only if** turn k wasn't masked by M2 — the Planner's context-residency ledger enforces this.
  - *Verify during the spike whether either harness already dedupes unchanged re-reads natively; if so, that native behavior is the baseline.*

---

## 5. Architecture — universal across harnesses

### 5.1 Two layers

```
             ┌──────────────────────────── any agent harness ───────────────────────────┐
             │  Claude Code · Pi · (stretch: Codex CLI / OpenCode)                        │
             └───────┬──────────────────────────────────────────────────┬────────────────┘
                     │ model requests (base URL override)               │ tool events
                     ▼                                                  ▼
   ┌─────────────────────────────────────┐        ┌──────────────────────────────────────┐
   │ LAYER A — Prism Gateway (proxy)     │        │ LAYER B — Tool adapters              │
   │ Anthropic + OpenAI-compatible       │        │ • Claude Code: PreToolUse/PostToolUse│
   │ • M2 cache-aligned masking          │        │   hooks (updatedInput /              │
   │ • M1a cache-stable tool list        │        │   updatedToolOutput) + MCP server    │
   │ • cache breakpoint placement        │        │ • Pi: extension events (tool_call,   │
   │ • Planner (sees usage + cache stats)│        │   tool_result, session_before_compact)│
   │ • telemetry: usage, cache r/w, $    │        │ • Generic: MCP-only fallback         │
   └──────────────┬──────────────────────┘        │ • M1b PD-Out, M3, M4, M5             │
                  │                               └──────────────────┬───────────────────┘
                  └────────────────┬─────────────────────────────────┘
                                   ▼
               ┌─────────────────────────────────────────────────────┐
               │ Shared state (SQLite): artifact store (offloaded     │
               │ outputs), result cache, context-residency ledger,    │
               │ event log → PrismBench metrics                       │
               └─────────────────────────────────────────────────────┘
```

**Why this split:** hooks only see individual tool calls; they can't rewrite conversation history. The proxy sees and can rewrite the full request, which is what compaction and cache management need. Claude Code routes through a custom base URL, and PostToolUse hooks can replace any tool's output via `updatedToolOutput` (all tools, not just MCP, since v2.1.121 — **pin a minimum version**). This replaces the earlier Agent-SDK dependency for compaction.

### 5.2 Universality: capability matrix + graceful degradation

| Harness exposes… | Prism modules available |
|---|---|
| Configurable API base URL only | M2, M1a, Planner, full telemetry (enough to run PrismBench) |
| + MCP | + M1b `prism_expand`, M1a `prism_tool` router, M3 delegate tool |
| + pre/post tool hooks (or extension events) | + transparent M1b/M4 output rewriting, M5 short-circuiting, M3 enforced routing |

Each module declares `requires = {…}`; the runtime refuses to load a module whose capabilities an adapter can't provide and logs it — no silent degradation. Feasibility evidence: Headroom's proxy and context-mode's MCP+hooks already reach 15+ harnesses, so these three capabilities are the de facto integration surface. **Universality demo (stretch):** run a third harness in proxy-only mode with zero adapter code.

### 5.3 Module API (the "add a new optimization" story)

```python
class PrismModule(Protocol):
    name: str
    requires: set[Capability]          # REQUEST_REWRITE, TOOL_OUTPUT_REWRITE, TOOL_SHORT_CIRCUIT, MCP_TOOLS
    def on_request(self, req: ModelRequest, s: Session) -> ModelRequest | None: ...
    def on_tool_call(self, call: ToolCall, s: Session) -> Decision | None: ...      # allow / rewrite args / short-circuit
    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None: ...
    def candidate_actions(self, ev: Event, s: Session) -> list[Action]: ...         # consumed by the Planner
```

Adapters implement ~4 translation methods per harness. Deliverable: a documented example adding a new module in <50 lines.

### 5.4 Running example: one module, several harnesses
The agent runs `pytest` and gets 12,400 tokens of output. With M4 enabled:

| Harness | What happens |
|---|---|
| **Claude Code** | PostToolUse hook fires → adapter converts the hook's JSON into a Prism `ToolResult` → M4's `on_tool_result` compresses it → adapter returns it as `updatedToolOutput` |
| **Pi** | `tool_result` extension event fires → Pi adapter builds the same `ToolResult` → the *identical* M4 code runs → adapter returns the modified result |
| **Base-URL-only harness** | No tool events, so the capability check reports M4 as unavailable (not silently skipped); the gateway still runs M2 and records full cost telemetry |

In Claude Code and Pi, the agent sees the same 1,100-token summary ending in `prism_expand(ref_42)`, the gateway logs the same metrics, and M4 is enabled by the same configuration line. Only the adapter translation methods differ.

### 5.5 When a harness already implements a module
- **Declare:** each adapter lists the harness's native features (e.g., Claude Code: auto-compaction, tool search; Pi: compaction).
- **Measure as baseline:** for an overlapping module, the native feature is that harness's baseline. The gateway sees every request regardless of what optimized it, so native and Prism variants get the same accounting.
- **Choose per module:**
  - `defer`: keep the native feature and disable Prism's module.
  - `override`: turn the native feature off where the harness allows it, and run Prism's.
- **If the native feature can't be turned off:** Prism's trigger fires first (e.g., M2's 75% threshold sits below native auto-compaction), and the run is reported as the combination.
- *Verify during the spike which native features each harness lets you disable, and how.*

**Implemented (Oct 2026):** each module takes `native = "combine" | "defer" | "override"` (default `combine`). `defer` skips the module where the adapter declares an overlapping native feature, and logs `module_deferred`. `override` applies the feature's off switch to the harness process (e.g. `ENABLE_TOOL_SEARCH=false`). Features with no off switch are logged, and the run is reported as the combination. `prism capabilities` lists the declared features. The live matrix found Claude Code's native features to be the deciding factor:
- native tool search beat Prism's router (−45% vs. −21%), so `defer` is the right policy for M1a there;
- native large-output offload can't be turned off, and M4 rewrites that replaced its preview were larger than the preview;
- M3 composed well by acting on the agent's read of the natively offloaded file.

See [results/2026-10-18-full-matrix-cc.md](../reports/results/2026-10-18-full-matrix-cc.md) (F12, F19–F22).

### 5.6 Repository layout

```
prism/
├── core/            # module API, capabilities, session, residency ledger, state store
├── gateway/         # Layer A proxy (Anthropic + OpenAI-compatible), telemetry, pricing tables
├── adapters/        # claude_code/ (hooks + MCP), pi/ (extension), mcp_generic/
├── modules/         # m1a_tool_router, m1b_pd_out, m2_masking, m3_delegate, m4_offload (headroom backend), m5_result_cache
├── planner/         # cost model + policy
└── bench/           # tasks/, runner (live runs), metrics, analysis notebooks, dashboard
```

---

## 6. The Cache-Aware Planner (C4, core feature)

### 6.1 Why
Stacking tools naively causes conflicts: masking invalidates cached prefixes, dynamic tool lists bust caches, delegation and offloading both target the same large reads, and result-cache pointers break if the referenced turn was masked.

### 6.2 What it decides
**Events.** An event is an occurrence in the agent's workflow that gives Prism a chance to make a decision (or not): an LLM query, pre- and post-tool executions, and large context detected.

**Myopic policy.** At each event, estimate the immediate cost of each applicable option in the modules' `candidate_actions` and choose the lowest. Doing nothing is always an option. No lookahead, and no estimate of how many turns remain.

| Event | Options the Planner prices |
|---|---|
| Post-tool (large result) | leave / PD-Out (M1b) / compress (M4) / delegate (M3) |
| Pre-tool (repeated call, workspace unchanged) | re-run / return pointer or diff (M5) |
| LLM query | M1a's fixed core tool set + router is always on, so there's no per-request choice |
| Large context detected | M2 masking, applied by its 75%/50% threshold rule (see below) |

**Why M2 is rule-based rather than priced:** masking rewrites history, so its cost is a one-time cache rebuild, while its saving builds up over later turns. A myopic Planner would always price that as a loss and never mask. So at a large-context event, M2 applies its own threshold rule, and the Section 6.3 model is used afterwards to judge whether each masking run paid off (RQ3). Every option the Planner *does* price applies to a new tool output before it enters the context, so none has a rebuild cost.

### 6.3 Immediate cost model (starting point; refine empirically)
For an event whose raw output is *n* tokens, the cost of option *a* is:

```
Cost(a) = E[token/cache cost(a)]          # expected $ for the tokens this option puts through the main model this turn
        + action_cost(a)                  # compression compute, worker-model $, pointer lookup
        + E[recovery debt(a)]             # = P_expand(a) × E[expand tokens] × price per recovered token
```

- **Expected token/cache cost** prices each token by how it will actually be billed: uncached input, cache write, or cache read (from breakpoint placement and measured hit rates), plus any change in **output** tokens the option causes. Not every option causes a cache write, and some (e.g., delegation) change output as well as input costs.

| Option | tokens_added | action_cost | P_expand |
|---|---|---|---|
| Leave | *n* | 0 | 0 |
| PD-Out (M1b) | Tier-0/1 size | BM25 chunking | learned per content type |
| Compress (M4) | compressed size | Headroom call | learned per content type |
| Delegate (M3) | worker summary size | worker-model $ | P(re-read) |
| Cache pointer (M5) | pointer size | lookup | 0 — valid only if the referenced output is still unmasked (residency ledger) |

- *P_expand* and *E[expand tokens]* come from pilot runs. Debt enters as an **expected value** now, not by simulating future turns.
- Latency can be added as a weighted term if needed; start with dollars only.
- Use **measured** cache prices and hit rates ρ from API usage fields, not ρ = 1 (CAPC's key correction).
- **Known bias:** the myopic view counts only this turn's cost of keeping tokens. It ignores that those tokens are re-read (cheaply, from cache) on every later turn. So it slightly under-rewards shrinking outputs and leans toward "leave". If pilot runs show this matters, add a fixed constant *h* (e.g., 5) so each kept token also carries `h · p_read` for later cached re-reads. That's a tuning knob, not a horizon estimate.

**Using the model to analyze M2 (RQ3).** M2 itself triggers on a simple 75%/50% context threshold; the cost model is applied afterwards to each logged masking run. For a run that saves *s* tokens, where the earliest masked message is at position *k* and *T* tokens follow it, the run paid off in dollars if `s · p_read · H_actual > T · (p_write − p_read) + debt_actual`, with *H_actual* the turns that actually remained.

- **Implied threshold:** with Anthropic's pricing (5-minute cache write 1.25× base input, cache read 0.1×), this reduces to `s / T > 11.5 / H`; with the 1-hour cache (write 2×), to `s / T > 19 / H`. With H = 20, a run must remove more than ~58% of the tokens after *k* to pay off. **Prediction:** on a warm cache, few threshold-triggered runs pay off in dollars; runs that land after an idle gap longer than the cache TTL (rebuild already paid) pay off far more often.
- **Limitation:** this counts only dollars, not quality gains from a shorter context (less distraction).
- **Possible extension:** if the analysis shows many runs lose money, a cost-aware trigger (fire on break-even or cold cache instead of a fixed threshold) is a natural Planner policy to test.

### 6.4 Baselines for the Planner
Naive stack (all modules on, default thresholds) vs. Planner vs. best single module. A simple rule-based Planner is a complete result; a learned policy is an optional extension (matches the spec's "recommend configurations" extension).

---

## 7. Evaluation — PrismBench (C2)

### 7.1 Tasks (checkable outcomes, deliberately tool-output-heavy)
1. **Bug fix** — SWE-bench Verified instance(s) with a failing test (success = tests pass)
2. **Log triage** — large service logs; identify root-cause line/component (exact-match answer key)
3. **Repo QA** — large unfamiliar repo; "where/how is X used" (answer key + file/line check)
4. **Structured data analysis** — large JSON/CSV; compute a checkable aggregate
5. **Many-tool task** — agent connected to many MCP tools (tests M1a); checkable end state

### 7.2 Conditions and budget (Moderate tier, as decided)

| ID | Condition |
|---|---|
| C0 | Unmodified harness |
| C1–C5 | Each Prism module alone (M1–M5, Prism variant; M1a and M1b together count as one condition) |
| C6 | Naive stack (all on) |
| C7 | Planner (all on, arbitrated) |

- **Main matrix:** 5 tasks × 8 conditions × 2 harnesses × 2 reps ≈ **160 runs**
- **External reference points (Claude Code only, 1 rep):** Headroom `wrap`, RTK, context-mode × 5 tasks ≈ **15 runs** → total ≈ 175
- **Baseline-variant ablations** (e.g., fixed-threshold vs. adaptive delegation; PD-Out tier ablation; recency masking vs. relevance-aware masking) run on the 1–2 tasks where each module matters most, funded by trimming reps elsewhere if needed
- **Pilot (Oct 19–30):** 3 tasks × 4 conditions × 2 harnesses × 1 rep ≈ 24 runs — measures real per-run cost before committing to the full matrix, plus recovery behavior and cache reuse, which feed the Planner's estimates

### 7.3 Metrics (per run, from gateway telemetry)
- **Task success** (binary, per checker)
- **Total cost ($):** Σ over *all* calls incl. worker models of `uncached_in·p_in + cache_write·p_w + cache_read·p_r + out·p_out`
- **Latency:** wall-clock; per-turn p50/p95
- **Tokens by category:** uncached input, cache write, cache read, output; peak context size
- **Cache hit rate:** cache_read / total input
- **Recovery debt:** count and tokens of `expand` / `retrieve` / `recall` / re-reads of offloaded or delegated content / retries
- **Derived:** net savings vs. C0; **debt ratio** = debt tokens ÷ tokens saved; **reported-vs-real gap** = tool's self-reported savings ÷ measured net $ savings

### 7.4 Methodology
- Live end-to-end runs (changing context changes the agent's next action; replayed traces can't capture that). Traces are recorded for overhead analysis only.
- Paired design: same task state, same model, same harness version per comparison; report per-task deltas with bootstrap CIs.
- Pin harness, model, and tool versions; use API-key billing so every call is visible to the gateway.
- Record full config + initial task state per run for reproducibility.

---

## 8. Research Questions (go deep on 3)

- **RQ1 (headline):** Do compressor-local savings claims survive end-to-end accounting? How large is the reported-vs-real gap, and how much of it is recovery debt vs. lost cache reuse?
- **RQ2:** Does tiered PD-Out beat flat compression at equal success, and is one disclosure tier enough for tool outputs (testing He et al.'s finding in a new setting)?
- **RQ3:** When do masking, compaction, and dynamic tool disclosure cost more in lost cache reuse than they save? Does the measured break-even match the Section 6.3 model? Does relevance-aware selection reduce masking recovery debt compared with a recency window at the same cache cost?
- *RQ4:* Does the Planner beat naive stacking, and which technique pairs conflict?
- *RQ5:* What fraction of each module's benefit survives on adapter-only access (Claude Code) vs. full loop access (Pi)?

---

## 9. Timeline (as in the proposal)

| Dates | Course milestone | Prism work |
|---|---|---|
| Sep 30–Oct 2 | Proposal due | Gateway pass-through spike on Claude Code + Pi; verify cache-usage fields and hook versions; implement state store, telemetry, and baseline (C0) runner |
| Oct 5–16 | — | Implement M1 and simplified M2 masking (incl. byte-stability tests); implement M4 and M5; build the Claude Code adapter |
| Oct 19–30 | **Checkpoint lightning talk** (Oct 26–30) | Build Pi adapter; implement M3; **pilot runs** (~24) to measure recovery behavior, cache reuse, and other Planner inputs |
| Nov 2–20 | — | Implement Planner v1 (Section 6.3 model); run the full PrismBench matrix; run Headroom, RTK, and context-mode reference experiments; portability demo with a third harness (proxy-only) |
| Nov 23–Dec 9 | **Final presentation + report** | Analyze results; live baseline-vs.-Planner comparison of cost, cache reuse, recovery debt, and latency; final report and presentation |

Budget time for your Week 9–14 paper presentation.

---

## 10. Demo & Deliverables

- **Library** with Claude Code + Pi adapters and 5 modules (spec requirement: same optimization toggled/configured through both adapters)
- **"Add a new optimization" walkthrough** (<50-line module)
- **PrismBench** runner + reproducible configs + results dataset
- **Live dashboard:** same task side by side (baseline vs. Planner) with running $, cache-hit rate, and recovery-debt counters
- **Report:** when each technique helps, hurts, or conflicts; reported-vs-real savings gap for existing tools

---

## 11. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Overlap with Headroom/RTK/context-mode reads as "not novel" | Position them as **backends and baselines**, not competitors; novelty = C2–C4 |
| Proxy rewrites accidentally break caching | Deterministic, monotone transforms; unit tests asserting byte-identical prefixes across consecutive requests |
| Provider cache behavior is opaque (ρ < 1, tiers, TTL) | Measure from usage fields; calibrate the Planner on pilot data rather than assuming ρ = 1 |
| Harness updates change hook/extension behavior | Pin versions; record them per run |
| High variance with 2 reps | Paired comparisons + bootstrap CIs; extra reps only on headline comparisons |
| API cost overrun | Pilot first; mid-tier main model + cheap worker; trim conditions before trimming tasks |
| Pi lacks base-URL override | Fall back to Pi extension events for request-level transforms; verify in Week 5 spike |
| PD-Out tiers hurt success | That's a reportable result for RQ2; ablation isolates which tier causes it |

---

## 12. Non-Goals

- Output-token shaping (Headroom already covers it)
- Speculative / async tool execution (spec-PTC, AsyncFC) — latency-focused; listed as future work
- Training-based compressors (e.g., gisting, learned Kompress models)
- Cross-provider gateway routing (that's Theme 6)

---

## 13. References

**Existing systems**
- Headroom — https://github.com/headroomlabs-ai/headroom
- RTK (Rust Token Killer) — https://github.com/rtk-ai/rtk
- context-mode — https://github.com/mksglu/context-mode
- Mazmanov, *Portal by Spotify cut my Claude Code token usage by 90%* (shunt), Spotify Engineering, Sep 2026 — https://engineering.atspotify.com/2026/9/portal-by-spotify-cut-my-claude-code-token-usage-by-90
- Zhang, *Speculative Programmatic Tool Calling*, Aug 2026 — https://alexzhang13.github.io/blog/2026/spec-ptc/
- libCacheSim (design inspiration: shared algorithm library + evaluation framework) — https://github.com/1a1a11a/libCacheSim
- Claude Code hooks reference (`updatedInput`, `updatedToolOutput`) — https://code.claude.com/docs/en/hooks

**Context management & compaction**
- Lindenbauer et al., *The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management*, DL4C @ NeurIPS 2025, arXiv:2508.21433
- Kang et al., *ACON: Optimizing Context Compression for Long-Horizon LLM Agents*, arXiv:2510.00615
- Sun et al., *Scaling Long-Horizon LLM Agent via Context-Folding*, arXiv:2510.11967
- Ma et al., *Leyline: KV Cache Directives for Agentic Inference*, arXiv:2606.01065

**Prompt caching & cache-aware compression**
- Lumer et al., *Don't Break the Cache: An Evaluation of Prompt Caching for Long-Horizon Agentic Tasks*, arXiv:2601.06007
- Song, *Cache-Aware Prompt Compression: A Two-Tier Cost Model for LLM API Caching*, arXiv:2607.15516

**Progressive disclosure & tool discovery**
- He et al., *Is Progressive Disclosure All You Need for Long-Context Agents?*, arXiv:2607.17598
- Zha et al., *CacheRouter: A Dual-Path Tool Routing Architecture with Cache-Preserving Main-Model Isolation*, arXiv:2608.22708
- Fei et al., *MCP-Zero: Active Tool Discovery for Autonomous LLM Agents*, arXiv:2506.01056
- Gan & Sun, *RAG-MCP: Mitigating Prompt Bloat in LLM Tool Selection via Retrieval-Augmented Generation*, arXiv:2505.03275
- *ToolRegistry: A Protocol-Agnostic Tool Management Library for Function-Calling LLMs* (progressive tool disclosure), arXiv:2507.10593

**Delegation & routing**
- Chen et al., *FrugalGPT*; Ong et al., *RouteLLM* (request-level routing/cascades)
- *Brick: Spatial Capability Routing for the Mixture-of-Models Paradigm* (cascade overhead in agentic loops), arXiv:2606.13241
- *TRACE-Router: Task-Consistent and Adaptive Online Routing for Agentic AI*, arXiv:2607.22465

**Tool-result caching**
- Kwon, *Tool Cache Agent: Accelerating LLM Agent Through Intelligent Tool Call Caching* (OpenReview)
- *TVCache: A Stateful Tool-Value Cache for Post-Training LLM Agents* (arXiv, Feb 2026)
- *Invalidation Contracts for Cross-Episode Agent Memory*, arXiv:2609.00243
- *From LLM Inference to Agentic Workloads: Characterization and Implications for Serving Systems*, arXiv:2608.15127

**Speculative/async tool execution (future work)**
- Xu et al., *Conveyor*, arXiv:2406.00059; Hooper et al., *Speculative Interaction Agents*, arXiv:2605.13360; Feng et al., *AsyncFC*, arXiv:2605.15077
