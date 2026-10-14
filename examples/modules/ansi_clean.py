"""Example third-party Prism module: strip terminal noise from shell output.

ANSI color codes and carriage-return progress bars (pip, npm, test runners) cost tokens and carry
no information for the model. Enable it from any Prism config:

    [prism]
    plugins = ["/abs/path/to/examples/modules/ansi_clean.py"]

    [modules.x_ansi_clean]
    min_saving = 0.05
"""

import re

from prism.core.module import PrismModule, register
from prism.core.text import estimate_tokens
from prism.core.types import Capability, ToolResult

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@register
class AnsiClean(PrismModule):
    name = "x_ansi_clean"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    defaults = {"min_saving": 0.05}  # skip rewrites that save less than 5%

    def on_tool_result(self, res: ToolResult, s) -> ToolResult | None:
        if res.call.kind != "shell":
            return None
        text = ANSI.sub("", res.text)
        # Keep only the final state of each carriage-return-redrawn line.
        text = "\n".join(line.rsplit("\r", 1)[-1] for line in text.split("\n"))
        before, after = estimate_tokens(res.text), estimate_tokens(text)
        if before == 0 or (before - after) / before < self.min_saving:
            return None
        s.log("transform", self.name, tool=res.call.tool, call_id=res.call.call_id,
              tokens_before=before, tokens_after=after)
        return ToolResult(res.call, text, res.is_error, res.raw, res.meta)
