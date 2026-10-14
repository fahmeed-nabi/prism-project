# Checkpoint 2026-10-13 (part 2): Second harness, M3, M1a, extensibility

**Scope:** the rest of the plan's Oct 5–16 window (M1a) and the code items of Oct 19–30 (Pi adapter, M3). It follows [part 1 (foundation)](2026-10-13-foundation.md).
**State:** `main` after merging `feat/m1a-tool-router`. 90 tests pass, including end-to-end tests that drive real Claude Code 2.1.274 and Pi 0.73.1 against the offline mock.

## 1. What was added

| Component | Plan | Summary | Code |
|---|---|---|---|
| **Pi adapter** | §5, spec "integrate with two harnesses" | TypeScript extension (79 lines): `tool_call`, `tool_result`, `registerTool("prism_expand")`, `registerProvider("anthropic", {baseUrl: gateway})`. It forwards to a Python bridge (80 lines) that runs the *same* runtime and modules as Claude Code. | `prism/adapters/pi/` |
| **M3 delegation** | §4 M3 | `lines` (shunt baseline: reads ≥ 350 lines) vs. `task_class` (data/log/doc/search output only; never source code, edited files, test/build output, or failed calls). Worker = Claude Haiku 5.5 at low effort. Calls go through the gateway tagged `x-prism-role: worker`, so worker cost is in the run total. Originals stay behind `prism_expand`. | `prism/modules/m3_delegate.py` |
| **M1a tool router** | §4 M1a | A Prism MCP server that replaces the downstream servers and exposes only `prism_tool_search` + `prism_tool_call` (+ an optional fixed core set). The tool list in the cached prefix never changes. | `prism/adapters/mcp_generic/router.py`, `prism/modules/m1a_tool_router.py` |
| **many_tool task** | §7.1 task 5 | A deterministic 100-tool MCP server (10 domains, ~14K tokens of schemas) with a near-miss distractor; the answer needs 2 tools | `prism/bench/tasks/toolsuite.py`, `many_tool.py` |
| **Plugins + walkthrough** | spec "example showing how to add a new optimization" | Config `plugins = ["/path/module.py"]` loads third-party modules into every runtime. 39-line example (`x_ansi_clean`) and [docs/adding-a-module.md](../../docs/adding-a-module.md) | `examples/modules/ansi_clean.py` |
| **Conditions** | §7.2 | + `C3_delegate`, `C1a_router`, `A_m3_lines`, `N_cc_toolsearch` (native reference point); M1a and M3 added to the naive stack | `prism/bench/conditions.py` |

### Same optimization, same config line, both harnesses (spec requirement)

`tests/test_pi_adapter.py::test_same_module_same_config_both_harnesses` runs `{"modules": {"m4_offload": {"variant": "dedupe"}}}` through real Claude Code and real Pi on the same 3,000-line log. Both send the model a **byte-identical** compressed body (refs aside); both log the transform; the gateway prices every call of both.

### Integration cost per harness

| | Claude Code | Pi |
|---|---|---|
| Harness changes | none | none |
| Adapter code | 177 lines Python (hook + launcher) | 79 lines TypeScript + 80 lines Python bridge |
| Request layer | `ANTHROPIC_BASE_URL` → gateway | `registerProvider("anthropic", {baseUrl})` → gateway |
| Agent tools | MCP server | `pi.registerTool` |
| Rewriting failed tool calls | **not possible** → exit-code wrapper (F3 in part 1) | native (`tool_result` fires with `isError`) |
| Recovering full output after native truncation | `persistedOutputPath` | `details.fullOutputPath`, or the truncation notice for failed calls |

### Capability matrix

```
                 claude_code   pi            proxy_only
m1a_tool_router  ok            ok            no: agent_tools
m1b_pd_out       ok            ok            no: tool_output_rewrite
m2_masking       ok            ok            ok
m3_delegate      ok            ok            no: tool_output_rewrite
m4_offload       ok            ok            no: tool_output_rewrite
m5_result_cache  ok            ok            no: tool_output_rewrite
```

Caveat: M1a is capability-compatible with Pi (`registerTool`), but Pi has no MCP, so there are no downstream tools to route yet. `many_tool` is Claude Code-only until a Pi bridge for MCP servers exists.

## 2. Findings

### F6: Claude Code ships native tool search, but it is off at this scale and rewrites the prefix

> **Revised by the live pilot (F12):** with the real API, tool search keeps the cached prefix intact and was the cheapest option (−45% vs. eager; router −17%). The ranking below is an artifact of the mock.

With default settings, Claude Code 2.1.274 sent all 128 tool schemas (28 built-ins + 100 MCP tools, ~14K tokens) on every request. With `ENABLE_TOOL_SEARCH=true` it sent 14: `ToolSearch`, a `DeferredToolPlaceholder`, and a few built-ins. Searched schemas are then added to the tool list mid-session, which is the prefix-mutating variant the plan wanted to compare against. Under the mock's cache emulation ([results](../results/2026-10-13-m1a-probe-mock.md)):

| | Total input | Cache hit | Cost |
|---|---|---|---|
| Eager | 178K | 75% | $0.141 |
| Native tool search | **117K** | 60% | $0.133 |
| Prism router (M1a) | 178K | **83%** | **$0.109** |

The fewest tokens didn't give the lowest cost. If the pilot confirms this, it's a direct RQ3 result. A side effect to watch: native tool search also defers Prism's `prism_expand`, which raises the cost of recovery for every other module.

### F7: Pi has the same native-offload pattern, with a different interface

Pi's built-in tools truncate at 50KB / 2,000 lines and save the full output to a temp file (`details.fullOutputPath`). Error results carry no `details`, so the bridge falls back to the path in Pi's truncation notice. Both harnesses therefore have a native M4-like baseline. Unlike Claude Code, Pi lets extensions rewrite failed tool results directly. This asymmetry is concrete RQ5 material: on Claude Code, Prism needs the wrapper to reach failed calls, and the wrapper changes what the agent observes.

### F8: The two harnesses don't share the newest models

Pi 0.73.1 (latest on npm) knows Claude models up to Sonnet 4.6 / Opus 4.7, not Sonnet 5.5 / Opus 5.5. The plan's design compares harnesses on the same model, so the cross-harness matrix must either use **Claude Sonnet 4.6** (supported by both; $3/$15, cache read 0.1×) or register Sonnet 5.5 as a custom model in the Pi extension. Model choice also moves the masking break-even (part 1, F2): Sonnet 4.6 and 5.5 both read cache at 0.1×, so either keeps the plan's original numbers.

### F9: The same module is a big win in one harness and neutral in the other

The offline Pi dry run ([results](../results/2026-10-13-dryrun-pi-mock.md), 20/20 runs, 0 adapter errors) replayed the same scripted trajectories as the Claude Code dry run:
- **Footprint:** on identical trajectories, Claude Code consumes 2.5–12× more input tokens than Pi, mostly its ~30K-token fixed prefix resent on every call.
- **Native truncation:** Pi keeps up to 50KB of a large output in context; Claude Code keeps a 2KB preview. As a result, M1b and M4 cut input by 65–77% on Pi's output-heavy tasks and are roughly neutral on Claude Code.

The scripted trajectories can't show quality effects, but the mechanism is clear: **a module's value is set by the harness's native policies**, not by the module alone. That is the strongest argument so far for a cross-harness testbed, and the pilot should confirm it live (RQ5).

## 3. Status vs. plan

| Plan window | Status |
|---|---|
| Oct 5 – 16: M1, simplified M2, M4, M5, Claude Code adapter | **done** (M1a and M1b both) |
| Oct 19 – 30: Pi adapter, M3, pilot, checkpoint talk | Pi adapter **done**, M3 **done**. **Pilot blocked on an API key, a budget decision, and a model choice (F8).** Talk not started |
| Nov 2 – 20: Planner v1, full matrix, reference runs, third-harness proxy demo | not started |

## 4. Next steps

1. **Pilot (needs approval):** ~24 live runs. Proposal: `log_triage`, `bug_fix`, `many_tool` × {C0 / C0_wrap, C4, C1a or C1, C3} × Claude Code (+ Pi on the first two) × 1 rep, on Sonnet 4.6 so both harnesses share the model.
2. Reference runs of Headroom `wrap`, RTK, and context-mode (Nov window).
3. Planner v1 (§6) using pilot-measured cache hit rates and expand probabilities.
4. Checkpoint talk (Oct 26–30): architecture, F1–F9, pilot numbers.
