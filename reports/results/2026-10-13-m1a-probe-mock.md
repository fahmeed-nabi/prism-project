# M1a tool-disclosure probe, 2026-10-13 (offline mock)

> **Superseded by live data.** The live pilot ([F12](2026-10-14-pilot-live.md#f12-live-claude-codes-native-tool-search-beats-prisms-router-this-revises-f6)) found that native tool search does *not* break the real prompt cache. The mock's emulation of it was wrong. Live: native tool search −45%, router −17% vs. eager.

> **Pipeline validation with emulated caching, not an experiment.** The upstream is Prism's mock, which emulates Anthropic's prefix cache (writes at `cache_control` breakpoints, reads of the longest previously written prefix). Trajectories are scripted, and token counts are estimates (~4 chars/token). Live runs decide the real effect.

**Setup:** task `many_tool` (100-tool MCP server, ~14K tokens of schemas; the answer needs 2 tools), Claude Code 2.1.274, priced at Claude Sonnet 5.5 rates.

```
prism bench run --mock --tasks many_tool --conditions C0_baseline,N_cc_toolsearch,C1a_router
```

| Condition | Tool surface the model sees | API calls | Peak context | Total input | Cache hit | Cost |
|---|---|---|---|---|---|---|
| C0_baseline | 128 schemas (28 built-ins + 100 MCP), eager | 4 | 44,955 | 178,498 | 75% | $0.1405 |
| N_cc_toolsearch | 14 schemas + `ToolSearch`; searched schemas injected | 5 | 23,999 | 117,319 | 60% | $0.1327 |
| C1a_router | Built-ins + `prism_tool_search` / `prism_tool_call`, never changes | 6 | 30,841 | 178,192 | 83% | $0.1089 |

## What it shows

- **Claude Code does not defer MCP schemas by default at this scale.** 100 tools (~14K tokens) were sent eagerly on every request. Native tool search engaged only with `ENABLE_TOOL_SEARCH=true`, and then it also deferred most *built-in* tools and Prism's own `prism_expand`, which the agent must then search for before using.
- **Fewest tokens ≠ lowest cost (emulated).** Native tool search sent 34% fewer input tokens than eager loading but had the lowest cache-hit rate: schemas loaded mid-session change the tool list, and the tool list is the first block of the cached prefix. The router sent as many tokens as eager loading, but its prefix never changed, giving the highest hit rate and the lowest cost (−22% vs. C0). This is the CacheRouter (Zha et al., 2026) prediction. The pilot must confirm it against real cache behavior.
- The router cost two extra calls (one search per needed tool). On real models that's added latency and output tokens. It is the price of the stable prefix, and RQ3 should report it.
