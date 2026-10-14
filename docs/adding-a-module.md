# Adding a new optimization to Prism

A Prism module is one Python class. It declares the capabilities it needs and overrides the hooks it uses. Prism handles everything else:
- running it in every harness that can provide those capabilities (Claude Code hooks, the Pi extension, the gateway),
- refusing it with a logged reason where a harness can't,
- metering its effect in PrismBench.

This walkthrough adds [`examples/modules/ansi_clean.py`](../examples/modules/ansi_clean.py) (39 lines). It strips ANSI color codes and carriage-return progress-bar redraws from shell output.

## 1. Pick the hook and the capability

| You want to… | Hook | Capability to declare |
|---|---|---|
| change what a tool returns to the model | `on_tool_result(res, s) -> ToolResult \| None` | `TOOL_OUTPUT_REWRITE` |
| change a tool's arguments before it runs | `on_tool_call(call, s) -> Decision.rewrite(args)` | `TOOL_INPUT_REWRITE` |
| answer without running the tool | `on_tool_call(call, s) -> Decision.short_circuit(text)` | `TOOL_SHORT_CIRCUIT` |
| rewrite the whole model request (history, tools, cache breakpoints) | `on_request(req, s) -> ModelRequest \| None` | `REQUEST_REWRITE` (runs in the gateway) |

Return `None` for "no change". `ToolCall.kind` is normalized across harnesses (`shell`, `read`, `search`, `write`, `mcp`, `other`), so `if res.call.kind == "shell"` works the same for Claude Code's `Bash` and Pi's `bash`.

## 2. Write the class

```python
@register
class AnsiClean(PrismModule):
    name = "x_ansi_clean"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    defaults = {"min_saving": 0.05}            # every key is configurable; unknown keys are rejected

    def on_tool_result(self, res, s):
        if res.call.kind != "shell":
            return None
        text = ...                             # transform
        s.log("transform", self.name, tool=res.call.tool, call_id=res.call.call_id,
              tokens_before=..., tokens_after=...)   # PrismBench counts this as local savings
        return ToolResult(res.call, text, res.is_error, res.raw, res.meta)
```

Conventions the shared accounting relies on:
- **Log a `transform` event** with `tokens_before` / `tokens_after`. `prism bench report` then reports the module's claimed savings next to the measured end-to-end cost.
- **If you drop information, keep the original recoverable.** Store it with `s.store.put_artifact(make_ref(...), s.run_id, self.name, source_key(res.call), original)` and mention `prism_expand(ref="…")` in your output. Expansions and re-reads of that content are then counted as *your module's* recovery debt (see `prism/modules/m4_offload.py`).
- **Never edit history in place from `on_request`** unless the edit is permanent and byte-stable (see `prism/modules/m2_masking.py`). Otherwise every request rewrites the cached prefix.

## 3. Enable it

Third-party modules load by file path (or dotted import path) from the config. No Prism code changes are needed:

```toml
[prism]
plugins = ["/abs/path/to/examples/modules/ansi_clean.py"]

[modules.x_ansi_clean]
min_saving = 0.05
```

The same file works through every adapter: Claude Code hooks, the Pi bridge, and the gateway all build their runtime from this config. Check where it can run:

```bash
prism capabilities x_ansi_clean      # after the plugin is importable
```

## 4. Measure it

Add a condition to `prism/bench/conditions.py` (or pass a config) and run it against the baseline:

```bash
prism bench run --tasks bug_fix --conditions C0_wrap,<your condition> --reps 2
prism bench report runs/<dir>
```

The test `tests/test_plugins.py::test_example_plugin_loads_from_config_and_runs` exercises this path end to end in-process.
