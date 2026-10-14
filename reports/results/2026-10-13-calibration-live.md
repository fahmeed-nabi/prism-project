# Live calibration run, 2026-10-13

> **One live run, n = 1.** Its purpose is to check the live pipeline and size the pilot. It is not an effect estimate.

**Setup:** `log_triage` × `C0_baseline` × Claude Code 2.1.274 × Claude Sonnet 4.6. Auth: the claude.ai Pro login (no API key). The gateway prices every call at API list rates, so all dollar figures are **API-equivalent**: what the same traffic would cost on an API key.

```
prism bench run --tasks log_triage --conditions C0_baseline --out runs/calib-20261013
```

| Metric | Value |
|---|---|
| Outcome | **success** (root cause `d-9d6e23` found) |
| Wall time | 53 s (6 API calls, 6 Bash calls) |
| API-equivalent cost | $0.386 (gateway) / $0.386 (Claude Code's own report) |
| Input tokens | 246K total: 47.6K cache writes (all 1-hour TTL), 198K cache reads, 8 uncached |
| Cache hit rate | 81% |
| Peak context | 47.6K tokens |
| Largest tool output | ~3.6K tokens |
| Prism hook overhead | median 28 ms per event |
| Adapter errors / gateway errors | 0 / 0 |

## What it shows

1. **The live path works on a subscription.** Claude Code's claude.ai OAuth token passes through the gateway unchanged. Hooks, MCP, telemetry and the checker behaved as they did in the mock runs.
2. **Subscription traffic writes cache at the 1-hour TTL.** All cache writes were billed at the 1-hour rate (2× input price). With an API key, Claude Code's default is the 5-minute TTL (1.25×). This changes the masking break-even (finding F10 below).
3. **Claude Code and the gateway report the same cost.** Claude Code's own `total_cost_usd` matched the gateway's to the cent on Sonnet 4.6. The 2.5× gap seen in the mock runs (part 1) was specific to `claude-sonnet-5-5`, which Claude Code appears to price at another model's rates. Gateway pricing stays the source of truth.
4. **The live agent never dumped the 400KB log.** It ran six targeted shell commands, and the largest output was ~3.6K tokens. The scripted trajectories had `cat`'d the whole file. Cost was dominated by Claude Code's fixed prefix (system prompt + tool schemas, most of the 47.6K peak), not by tool outputs. On this task, Prism's output modules (M1b, M3, M4) will have little to act on. That is finding F11, and it shapes the pilot (below).

## F10: Subscription caching moves the masking break-even

Masking (M2) pays off when `s/T > (p_write − p_read)/(p_read · H)`, where:
- `s` is the tokens the masking pass removes,
- `T` is the context size,
- `H` is the number of turns remaining,
- `p_write` and `p_read` are the cache-write and cache-read prices relative to base input.

| Auth | Write TTL | p_write | Break-even on Sonnet (p_read = 0.1) |
|---|---|---|---|
| API key (Claude Code default) | 5 min | 1.25 | s/T > 11.5 / H |
| claude.ai subscription | 1 hour | 2.0 | s/T > 19 / H |

On a subscription, masking has to remove a larger share of the context, or more turns must remain, to pay off. (The pilot found one exception: Claude Code's subagents write at the 5-minute TTL even on a subscription; see F16.) The Planner (§6) should read the TTL off the gateway's usage fields rather than assume one.

## F11: Live agents avoid huge outputs; the harness prefix dominates

Sonnet 4.6 explored the log with `grep` / `wc` / `sed -n`-style commands instead of reading it whole. If this holds across tasks:
- **Output modules mostly act on the long tail.** M1b, M3 and M4 matter on the occasional large output, not on every call.
- **The biggest lever for Claude Code is the fixed prefix.** That means prefix stability (M1a) and caching, not output compression.
- **Task design matters.** For RQ2 the tasks need outputs that agents can't avoid reading: failing test suites, large diffs, data the answer depends on. Otherwise the pilot measures only overhead.

## Pilot sizing

- **Per run:** ~$0.39 API-equivalent and ~1 minute for a task this size. Larger tasks (`bug_fix`, `many_tool`) will cost more.
- **The proposed ~24-run pilot:** roughly $10–15 API-equivalent.
- **On Pro:** the binding constraint is the usage window, not dollars. The runner stops on the first HTTP 429, and `prism bench run --resume --out <dir>` continues after the window resets.
