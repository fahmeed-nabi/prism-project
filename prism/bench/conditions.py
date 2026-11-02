"""Experimental conditions (plan §7.2): one Prism config per condition.

The same dict configures every adapter, which is the "same optimization through both harnesses"
requirement: only the harness launcher differs between a Claude Code and a Pi run.
"""

from __future__ import annotations

from typing import Any

# M2's trigger is relative to a context budget, not the model's full window: 1M-token windows
# would never trigger on these tasks. 100K sits below Claude Code's native auto-compaction.
MASK_WINDOW = 100_000

M1B = {"m1b_pd_out": {"max_tier": 2}}
M2 = {"m2_masking": {"variant": "relevance", "context_window": MASK_WINDOW}}
M4 = {"m4_offload": {"variant": "headroom"}}
M5 = {"m5_result_cache": {"variant": "workspace"}}
M3 = {"m3_delegate": {"variant": "task_class"}}
M1A = {"m1a_tool_router": {"top_k": 5}}

CONDITIONS: dict[str, dict[str, Any]] = {
    "C0_baseline": {},
    # Baseline + the Claude Code Bash exit-code wrapper only: isolates the wrapper's own effect
    # (failures become successful results ending in "[exit code: N]") from the modules'.
    "C0_wrap": {},
    "C1_pdout": M1B,  # M1b; on the many_tool task M1 = M1a (see C1a_router)
    "C1a_router": M1A,
    "C2_masking": M2,
    "C3_delegate": M3,
    "C4_offload": M4,
    "C5_cache": M5,
    # Naive stack: everything on, config order = dispatch order. M5 first so pointers win on
    # repeats; M3 claims data/log/doc outputs, M1b the rest, before M4 sees them (first
    # claimant wins).
    "C6_stack": {**M1A, **M5, **M3, **M1B, **M4, **M2},
    # Planner v1: the same output modules, one priced choice per output. M5 is left out (never
    # significant, F23), and tasks with MCP tools use native tool search instead of M1a (F12).
    "C7_planner": {**M3, **M1B, **M4},
    # Planner v2: read-backs of persisted outputs priced apart, uncertainty-priced recovery
    # (unmeasured classes are left alone) and a margin over leave. Same modules as C7.
    "C8_planner_v2": {**M3, **M1B, **M4},
    # Planner v3: v2 plus leaving an output alone priced for its own measured re-reads (F25), on
    # priors recalibrated with the new tasks' runs. Same modules as C7.
    "C9_planner_v3": {**M3, **M1B, **M4},
    # Planner v4: v3 with a diff content class, recovery priced as a share of the output and a
    # turn priced at what the run's turns cost (F36: C9 summarized the natively persisted git
    # diff on "other"'s size-blind numbers and a turn price a third of the real one, and the
    # agent paged through the original). Same modules as C7.
    "C10_planner_v4": {**M3, **M1B, **M4},
    # Planner v5: v4 plus outcome priors (F37): where a module's end-to-end effect on a content
    # class has been measured (paired cost against the baseline, per token rewritten), that
    # measurement prices the option instead of the token accounting. Same modules as C7.
    "C11_planner_v5": {**M3, **M1B, **M4},
    # Control: Planner v5 priced and logged but never applied. Everything else a C11 run carries
    # (the hooks' work per tool event, the modules loaded, the Bash exit-code wrapper, the
    # prism_expand tool) with none of the rewrites, so C11_idle - C0 is the cost of Prism's
    # presence and C11 - C11_idle the cost of its decisions (F43).
    "C11_planner_idle": {**M3, **M1B, **M4},
    # The unmodified harness again, run alongside a later condition: measures drift since the
    # original C0 runs (model, API, cache behavior) so later conditions get a same-time baseline.
    "C0_recheck": {},
    "C0_recheck2": {},  # the same, alongside C8 (a week after C0_recheck)
    "C0_recheck3": {},  # alongside C9
    "C0_recheck5": {},  # alongside C10 and C11 (one batch), and the SWE-bench pilot
    "C0_recheck6": {},  # alongside the RQ1 reference tools (R1-R3)
    "C0_recheck7": {},  # alongside C11 and C11_planner_idle on the SWE-bench slice and reading tasks
    # Baseline-variant ablations (run on the tasks where each module matters most).
    "A_m4_truncate": {"m4_offload": {"variant": "truncate"}},
    "A_m4_dedupe": {"m4_offload": {"variant": "dedupe"}},
    "A_m2_recency": {"m2_masking": {"variant": "recency", "context_window": MASK_WINDOW}},
    "A_m1b_tier0": {"m1b_pd_out": {"max_tier": 0}},
    "A_m1b_tier1": {"m1b_pd_out": {"max_tier": 1}},
    "A_m5_exact": {"m5_result_cache": {"variant": "exact"}},
    "A_m3_lines": {"m3_delegate": {"variant": "lines"}},
    # Harness-native reference points (plan §5.5): the native feature is that harness's baseline.
    # Claude Code tool search defers MCP and most built-in tool schemas behind ToolSearch.
    "N_cc_toolsearch": {},
    # External reference points (plan §7.2, RQ1): Claude Code with a third-party context tool
    # and no Prism module; the gateway only observes and the tool's own savings report is
    # recorded next to the measured cost (bench/reference.py).
    "R1_headroom": {},
    "R2_rtk": {},
    "R3_context_mode": {},
}


ADAPTER_OPTIONS: dict[str, dict[str, Any]] = {
    "C0_wrap": {"claude_code": {"wrap_bash": True}},
    "N_cc_toolsearch": {"claude_code": {"env": {"ENABLE_TOOL_SEARCH": "true"}}},
}


PLANNER: dict[str, dict[str, Any]] = {
    "C7_planner": {"enabled": True},
    "C8_planner_v2": {"enabled": True, "priors": "priors_v2.json", "readback": True,
                      "pessimism": 1.0, "tie_margin": 0.05},
    "C9_planner_v3": {"enabled": True, "priors": "priors_v3.json", "readback": True,
                      "pessimism": 1.0, "tie_margin": 0.05, "leave_debt": True},
    "C10_planner_v4": {"enabled": True, "priors": "priors_v4.json", "readback": True,
                       "pessimism": 1.0, "tie_margin": 0.05, "leave_debt": True,
                       "relative_expand": True, "measured_turn": True},
    "C11_planner_v5": {"enabled": True, "priors": "priors_v5.json", "readback": True,
                       "pessimism": 1.0, "tie_margin": 0.05, "leave_debt": True,
                       "relative_expand": True, "measured_turn": True, "outcome_priors": True},
}
PLANNER["C11_planner_idle"] = {**PLANNER["C11_planner_v5"], "idle": True}

# The baseline a condition's runs are paired with: the same-time one where there is one. Used
# by the outcome priors (a run's effect is its cost minus its baseline's, same task and rep).
BASELINE_OF: dict[str, str] = {
    "C7_planner": "C0_recheck", "C9_planner_v3": "C0_recheck3", "C10_planner_v4": "C0_recheck5",
    "C11_planner_v5": "C0_recheck5",
    "R1_headroom": "C0_recheck6", "R2_rtk": "C0_recheck6", "R3_context_mode": "C0_recheck6",
    "C11_planner_idle": "C0_recheck7",
}


def baseline_of(condition: str, available: set[str] | None = None) -> str:
    """The condition's same-time baseline. With ``available`` (the conditions a batch holds),
    a mapped baseline the batch does not have falls back to the batch's own recheck (the
    highest-numbered ``C0_recheck*`` present), so a condition run again next to a later
    recheck (C11 on the SWE-bench slice, next to C0_recheck7) still pairs."""
    base = BASELINE_OF.get(condition, "C0_baseline")
    if available is None or base in available:
        return base
    rechecks = sorted((c for c in available if c.startswith("C0_recheck")),
                      key=lambda c: int(c.removeprefix("C0_recheck") or 1))
    return rechecks[-1] if rechecks else "C0_baseline"


def config_for(condition: str) -> dict[str, Any]:
    if condition not in CONDITIONS:
        raise KeyError(f"unknown condition {condition!r}; known: {sorted(CONDITIONS)}")
    return {"prism": {"name": condition}, "modules": CONDITIONS[condition],
            "adapters": ADAPTER_OPTIONS.get(condition, {}),
            "planner": PLANNER.get(condition, {})}
