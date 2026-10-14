from pathlib import Path

from prism.adapters.claude_code.hook import handle
from prism.core.config import PrismConfig
from prism.core.runtime import Runtime
from prism.core.types import Capability, ToolCall, ToolResult

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules" / "ansi_clean.py"


def noisy_output():
    bars = "\r".join(f"Downloading [{'#' * i}{' ' * (20 - i)}] {i * 5}%" for i in range(21))
    colored = "\n".join(f"\x1b[32mPASSED\x1b[0m test_{i}" for i in range(200))
    return bars + "\n" + colored


def test_example_module_is_under_50_lines():
    assert len(EXAMPLE.read_text(encoding="utf-8").splitlines()) < 50


def test_example_plugin_loads_from_config_and_runs(make_session):
    s = make_session()
    s.config = PrismConfig.from_dict({"prism": {"plugins": [str(EXAMPLE)]},
                                      "modules": {"x_ansi_clean": {}}})
    rt = Runtime.build(s, {Capability.TOOL_OUTPUT_REWRITE}, layer="tool")
    assert [m.name for m in rt.modules] == ["x_ansi_clean"]
    out = rt.on_tool_result(ToolResult(ToolCall("Bash", {"command": "pip install x"}, "c", "shell"),
                                       noisy_output()))
    assert "\x1b[" not in out.text and "\r" not in out.text
    assert out.text.startswith("Downloading [####################] 100%")
    assert s.store.events(s.run_id, "transform")[0]["module"] == "x_ansi_clean"


def test_example_plugin_through_claude_code_adapter(make_session):
    s = make_session()
    s.config = PrismConfig.from_dict({"prism": {"plugins": [str(EXAMPLE)]},
                                      "modules": {"x_ansi_clean": {}}})
    resp = {"stdout": noisy_output(), "stderr": "", "interrupted": False, "isImage": False}
    out = handle({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                  "tool_input": {"command": "pytest"}, "tool_use_id": "t", "tool_response": resp,
                  "cwd": "."}, s)
    assert "\x1b[" not in out["hookSpecificOutput"]["updatedToolOutput"]["stdout"]


def test_plugin_refused_where_capability_missing(make_session):
    s = make_session()
    s.config = PrismConfig.from_dict({"prism": {"plugins": [str(EXAMPLE)]},
                                      "modules": {"x_ansi_clean": {}}})
    rt = Runtime.build(s, {Capability.REQUEST_REWRITE, Capability.TELEMETRY})  # proxy-only
    assert rt.modules == [] and rt.unavailable[0].missing == ["tool_output_rewrite"]
