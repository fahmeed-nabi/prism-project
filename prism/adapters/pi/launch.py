"""Build the Pi invocation for a Prism run.

Integration cost (for the report): one TypeScript extension loaded with ``-e`` (no Pi changes);
the extension routes the anthropic provider through the gateway with ``registerProvider``.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

EXTENSION = Path(__file__).with_name("extension") / "prism.ts"
# Pi lives outside the repo (its node_modules is ~20K files): per-user data dir, or the legacy
# repo-local .tools/pi.
_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
LOCAL_BINS = [_DATA / "prism" / "pi" / "node_modules" / ".bin",
              Path(__file__).resolve().parents[3] / ".tools" / "pi" / "node_modules" / ".bin"]


def pi_binary() -> str | None:
    """$PRISM_PI_BIN, else a local install (see LOCAL_BINS), else `pi` on PATH."""
    env = os.environ.get("PRISM_PI_BIN")
    if env:
        return env
    for d in LOCAL_BINS:
        for name in ("pi.cmd", "pi"):
            if (d / name).exists():
                return str(d / name)
    return shutil.which("pi")


def environment(base_url: str, run_id: str, db: str, config_path: str | None = None,
                task: str | None = None, api_key: str | None = None,
                python: str = sys.executable) -> dict[str, str]:
    env = dict(os.environ)
    env.update(PRISM_GATEWAY_URL=f"{base_url.rstrip('/')}/run/{run_id}", PRISM_RUN_ID=run_id,
               PRISM_DB=str(Path(db).resolve()), PRISM_PYTHON=python, PI_OFFLINE="1")
    if config_path:
        env["PRISM_CONFIG"] = str(Path(config_path).resolve())
    if task:
        env["PRISM_TASK"] = task
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
    return env


def translate_step(step: dict) -> dict:
    """Map a scripted Claude Code tool step to Pi's built-in tools (for offline dry runs).
    Pi's default tools are read/bash/edit/write; Grep becomes a bash grep."""
    if "tool_use" not in step:
        return step
    name, inp = step["tool_use"]["name"], dict(step["tool_use"].get("input", {}))
    if name == "Bash":
        return {"tool_use": {"name": "bash", "input": {"command": inp["command"]}}}
    if name == "Read":
        return {"tool_use": {"name": "read", "input": {"path": inp["file_path"]}}}
    if name == "Write":
        return {"tool_use": {"name": "write", "input": {"path": inp["file_path"], "content": inp["content"]}}}
    if name == "Edit":
        return {"tool_use": {"name": "edit", "input": {"path": inp["file_path"], "edits": [
            {"oldText": inp["old_string"], "newText": inp["new_string"]}]}}}
    if name == "Grep":
        return {"tool_use": {"name": "bash", "input": {
            "command": f"grep -rn '{inp['pattern']}' {inp.get('path', '.')}"}}}
    return step


def command(prompt: str, model: str, extension: bool = True, pi_bin: str | None = None) -> list[str]:
    binary = pi_bin or pi_binary()
    if binary is None:
        raise FileNotFoundError("Pi not found: set PRISM_PI_BIN or run: npm install --prefix "
                                '"$LOCALAPPDATA/prism/pi" @mariozechner/pi-coding-agent')
    cmd = [binary, "-p", prompt, "--provider", "anthropic", "--model", model, "--no-session",
           "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-context-files",
           "--offline"]
    if extension:
        cmd += ["-e", str(EXTENSION)]
    return cmd
