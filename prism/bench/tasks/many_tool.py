"""Many-tool task (plan §7.1 task 5): an agent connected to a 100-tool MCP server must find and
use the two relevant tools. Exercises M1a (tool disclosure) and its cache effects."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from prism.bench.tasks.base import ANSWER_FILE, Check, Task
from prism.bench.tasks.toolsuite import TARGET_CUSTOMER, build_data, expected_answer


class ManyTool(Task):
    id = "many_tool"
    kind = "tools"
    harnesses = ("claude_code",)  # Pi has no MCP; a Pi bridge for MCP tools is future work

    @property
    def prompt(self) -> str:
        return (f"Using the business-system tools available to you, find the total amount of all "
                f"unpaid invoices for the customer '{TARGET_CUSTOMER}'. Write only the number, "
                f"rounded to 2 decimals, to {ANSWER_FILE}.")

    def setup(self, work: Path) -> None:
        (work / "README.md").write_text("Workspace for the many-tool task.\n", encoding="utf-8")

    def mcp_servers(self) -> list[dict[str, Any]]:
        return [{"name": "toolsuite", "command": sys.executable,
                 "args": ["-m", "prism.bench.tasks.toolsuite"]}]

    @property
    def key(self) -> float:
        return expected_answer()

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text).replace(",", "")
        nums = re.findall(r"-?\d+(?:\.\d+)?", ans)
        ok = bool(nums) and abs(float(nums[0]) - self.key) < 0.011
        return Check(ok, f"answer={nums[:1]} expected={self.key}")

    def dry_run_policy(self, work: Path):
        """Use whichever surface the harness offers: direct MCP tools (eager), Claude Code's
        native tool search, or Prism's router."""
        cid = next(c["id"] for c in build_data()["customers"] if c["name"] == TARGET_CUSTOMER)
        answer = {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                          "content": f"{self.key:.2f}"}}}

        def policy(body: dict[str, Any]) -> dict[str, Any]:
            names = {t.get("name") for t in body.get("tools", [])}
            turn = sum(1 for m in body.get("messages", []) if m.get("role") == "assistant")
            direct = [
                {"tool_use": {"name": "mcp__toolsuite__crm_list_customers",
                              "input": {"name_contains": "Acme Robotics"}}},
                {"tool_use": {"name": "mcp__toolsuite__billing_list_invoices",
                              "input": {"customer_id": cid, "status": "unpaid"}}},
                answer, {"text": "done"}]
            if "ToolSearch" in names:
                # Claude Code native tool search (offered on every turn): load the schemas first.
                steps = [{"tool_use": {"name": "ToolSearch", "input": {
                    "query": "select:mcp__toolsuite__crm_list_customers,"
                             "mcp__toolsuite__billing_list_invoices", "max_results": 5}}}, *direct]
            elif "mcp__prism_router__prism_tool_search" in names:
                steps = [
                    {"tool_use": {"name": "mcp__prism_router__prism_tool_search",
                                  "input": {"query": "list customers by name"}}},
                    {"tool_use": {"name": "mcp__prism_router__prism_tool_call", "input": {
                        "name": "crm_list_customers", "arguments": {"name_contains": "Acme Robotics"}}}},
                    {"tool_use": {"name": "mcp__prism_router__prism_tool_search",
                                  "input": {"query": "unpaid invoices for a customer"}}},
                    {"tool_use": {"name": "mcp__prism_router__prism_tool_call", "input": {
                        "name": "billing_list_invoices",
                        "arguments": {"customer_id": cid, "status": "unpaid"}}}},
                    answer, {"text": "done"}]
            else:
                steps = direct
            return steps[min(turn, len(steps) - 1)]

        return policy
