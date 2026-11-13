"""Build the Claude Code invocation for a Prism run: hook settings, MCP config, environment.

Integration cost (for the report): Claude Code needs no code changes — a settings object with two
hook entries, one MCP server entry, and ANTHROPIC_BASE_URL pointing at the gateway.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def hook_command(python: str = sys.executable) -> str:
    return f'"{python}" -m prism.adapters.claude_code.hook'


def settings(python: str = sys.executable, hooks: bool = True,
             extra_hooks: dict[str, list[dict]] | None = None) -> dict:
    """Prism's hooks, plus ``extra_hooks`` (event -> entries) a reference tool brings along."""
    out: dict = {}
    if hooks:
        entry = [{"matcher": "*", "hooks": [{"type": "command", "command": hook_command(python),
                                              "timeout": 120}]}]  # M3 worker calls run inside
        out["hooks"] = {"PreToolUse": list(entry), "PostToolUse": list(entry),
                        "PostToolUseFailure": list(entry)}
    for event, entries in (extra_hooks or {}).items():
        out.setdefault("hooks", {}).setdefault(event, []).extend(entries)
    return out


def mcp_config(env: dict[str, str], python: str = sys.executable,
               servers: list[dict] | None = None, router: bool = False) -> dict:
    """Prism's own server (prism_expand) plus the task's MCP servers: attached directly (eager
    baseline), or behind Prism's cache-stable router when M1a is enabled."""
    keys = ("PRISM_RUN_ID", "PRISM_DB", "PRISM_CONFIG", "PRISM_TASK")
    penv = {k: env[k] for k in keys if k in env}
    out = {"prism": {"command": python, "args": ["-m", "prism.adapters.mcp_generic.server"],
                     "env": penv}}
    servers = servers or []
    if router and servers:
        out["prism_router"] = {"command": python, "args": ["-m", "prism.adapters.mcp_generic.router"],
                               "env": {**penv, "PRISM_ROUTER_SERVERS": json.dumps(servers)}}
    else:
        for srv in servers:
            out[srv["name"]] = {"command": srv["command"], "args": list(srv.get("args", []))}
    return {"mcpServers": out}


def environment(base_url: str, run_id: str, db: str, config_path: str | None = None,
                task: str | None = None, api_key: str | None = None,
                extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the harness process. Nested-session variables from a parent Claude Code
    are dropped so the child behaves like a fresh CLI session."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT", "CLAUDE_PID",
                                "CLAUDE_EFFORT", "ANTHROPIC_BASE_URL"))}
    env.update(ANTHROPIC_BASE_URL=f"{base_url.rstrip('/')}/run/{run_id}", PRISM_RUN_ID=run_id,
               PRISM_DB=str(Path(db).resolve()), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1")
    if config_path:
        env["PRISM_CONFIG"] = str(Path(config_path).resolve())
    if task:
        env["PRISM_TASK"] = task
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
    env.update(extra or {})
    return env


def command(model: str, env: dict[str, str], hooks: bool = True,
            mcp: bool = True, max_turns: int | None = None, claude_bin: str = "claude",
            servers: list[dict] | None = None, router: bool = False,
            extra_hooks: dict[str, list[dict]] | None = None,
            extra_args: list[str] | None = None, config_dir: Path | None = None) -> list[str]:
    """The print-mode invocation. The prompt is not on the command line: it goes over stdin
    (``subprocess.run(cmd, input=prompt)``), because a SWE-bench issue can run to 25K characters
    and Windows caps a command line at 32K. With ``config_dir`` the settings and MCP config are
    written there as files and passed by path, for the same reason (the MCP config carries the
    task text); without it they are inlined as JSON."""
    cmd = [claude_bin, "-p", "--output-format", "json", "--model", model,
           "--permission-mode", "bypassPermissions", "--setting-sources", "project,local",
           "--strict-mcp-config"]
    blobs = {"--settings": settings(hooks=hooks, extra_hooks=extra_hooks)}
    if mcp:
        blobs["--mcp-config"] = mcp_config(env, servers=servers, router=router)
    for flag, blob in blobs.items():
        if config_dir is None:
            cmd += [flag, json.dumps(blob)]
        else:
            path = Path(config_dir) / f"claude-{flag.strip('-')}.json"
            path.write_text(json.dumps(blob, indent=1), encoding="utf-8")
            cmd += [flag, str(path)]
    if max_turns:
        cmd += ["--max-turns", str(max_turns)]
    cmd += list(extra_args or [])
    return cmd
