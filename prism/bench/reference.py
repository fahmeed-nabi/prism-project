"""External reference points for RQ1 (plan §7.2): Claude Code with a third-party context tool
and no Prism module, the gateway only observing.

Each tool is attached the way its own documentation attaches it to Claude Code, inside the
run's own settings and environment (nothing is written to ``~/.claude``, so the baseline runs
and the user's sessions stay untouched):

  R1_headroom       Headroom's optimization proxy between Prism's gateway and the API: what
                    the harness sends is logged by the gateway, what the API bills comes back
                    through Headroom. Its semantic cache and rate limiter are off so a cached
                    answer never masquerades as a billed call.
  R2_rtk            RTK's PreToolUse hook (``rtk hook claude`` rewrites Bash commands to
                    ``rtk <cmd>``, which runs them and filters the output) plus its RTK.md
                    awareness text appended to the system prompt, as ``rtk init -g`` does
                    through ``~/.claude/CLAUDE.md``.
  R3_context_mode   The context-mode plugin loaded for the session (``--plugin-dir``): its
                    MCP sandbox tools, hooks and routing instructions.

A ``Reference`` records the tool's own savings report around the run (``report``): RTK's
``gain`` ledger and Headroom's savings ledger as deltas, context-mode's per-session stats.
Next to the gateway's measured cost that is the reported-vs-real gap.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REFERENCE: dict[str, str] = {"R1_headroom": "headroom", "R2_rtk": "rtk", "R3_context_mode": "context_mode"}


def ref_dir() -> Path:
    env = os.environ.get("PRISM_REF_DIR")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home(), "prism", "ref")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(port: int, path: str = "/readyz", timeout: float = 240.0,
               proc: subprocess.Popen | None = None) -> None:
    """Poll a local HTTP readiness endpoint (Headroom answers 503 until its startup checks
    pass; the first start also fetches model artifacts, which takes minutes)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"reference proxy exited with {proc.returncode}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, OSError, TimeoutError):
            pass
        time.sleep(1)
    raise RuntimeError(f"reference proxy was not ready on {port} within {timeout}s")


def _delta(after: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    return {k: round(after.get(k, 0) - before.get(k, 0), 6) for k in after
            if isinstance(after.get(k), int | float)}


class Reference:
    """One run's attachment of a reference tool. Subclasses override what they need."""

    tool = ""

    def __init__(self, run_dir: Path):
        self.run_dir = run_dir

    def start(self, upstream: str) -> str:
        """Called before the gateway starts; returns the gateway's upstream URL."""
        return upstream

    def hooks(self) -> dict[str, list[dict[str, Any]]]:
        """Extra Claude Code hook entries, by event."""
        return {}

    def claude_args(self) -> list[str]:
        return []

    def env(self) -> dict[str, str]:
        """Extra environment for the harness; a ``PATH`` value is prepended (``merge_env``)."""
        return {}

    def mcp_servers(self) -> list[dict[str, Any]]:
        """MCP servers to attach next to the task's ({name, command, args})."""
        return []

    def report(self) -> dict[str, Any]:
        """The tool's own account of what it saved during the run."""
        return {}

    def stop(self) -> None:
        pass


def merge_env(base: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """``base`` updated with ``extra``, except that ``extra``'s PATH is prepended to the PATH
    the harness would otherwise get (``base``'s, else the process's): a tool's executable must
    be on the agent's PATH without displacing a task's environment (the SWE-bench venvs)."""
    out = {**base, **{k: v for k, v in extra.items() if k != "PATH"}}
    if extra.get("PATH"):
        out["PATH"] = extra["PATH"] + os.pathsep + base.get("PATH", os.environ.get("PATH", ""))
    return out


class Headroom(Reference):
    tool = "headroom"

    def __init__(self, run_dir: Path, cmd: list[str] | None = None):
        super().__init__(run_dir)
        exe = shutil.which("headroom", path=str(Path(sys.executable).parent)) or shutil.which("headroom")
        if not exe and not cmd:
            raise RuntimeError("headroom is not installed: pip install -e '.[headroom]'")
        self.cmd = cmd or [str(exe)]  # the headroom CLI (a test substitutes a script)
        self.proc: subprocess.Popen | None = None
        self.before: dict[str, Any] = {}
        self.log = run_dir / "headroom.log"

    def savings(self) -> dict[str, Any]:
        p = subprocess.run([*self.cmd, "savings", "--json"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, check=False)
        try:
            return dict(json.loads(p.stdout).get("lifetime") or {})
        except (json.JSONDecodeError, AttributeError):
            return {}

    def start(self, upstream: str) -> str:
        self.before = self.savings()
        port = free_port()
        # the proxy's upstream is the bench's (the API, or the offline mock); its anonymous
        # session-summary upload is off, as is the semantic cache (a cached answer costs nothing
        # upstream and would be counted as a billed call by the gateway in front of it)
        env = {**os.environ, "ANTHROPIC_TARGET_API_URL": upstream, "HEADROOM_BEACON": "off",
               "HEADROOM_TELEMETRY": "off", "DO_NOT_TRACK": "1"}
        self._log = open(self.log, "w", encoding="utf-8")  # noqa: SIM115 - lives as long as the proxy
        self.proc = subprocess.Popen([*self.cmd, "proxy", "--host", "127.0.0.1", "--port", str(port),
                                      "--no-cache", "--no-rate-limit"],
                                     env=env, stdout=self._log, stderr=subprocess.STDOUT)
        try:
            wait_ready(port, proc=self.proc)
        except RuntimeError:
            self.stop()
            raise
        return f"http://127.0.0.1:{port}"

    def report(self) -> dict[str, Any]:
        after = self.savings()
        return {"tool": self.tool, "before": self.before, "after": after, "delta": _delta(after, self.before)}

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "_log", None):
            self._log.close()


def rtk_exe() -> str:
    exe = shutil.which("rtk")
    if exe:
        return exe
    pkgs = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    for p in pkgs.glob("rtk-ai.rtk*/rtk.exe") if pkgs.is_dir() else []:
        return str(p)
    raise RuntimeError("rtk is not installed (winget install rtk-ai.rtk)")


class RTK(Reference):
    tool = "rtk"

    def __init__(self, run_dir: Path):
        super().__init__(run_dir)
        self.exe = rtk_exe()
        self.awareness = ref_dir() / "rtk" / "RTK.md"  # what `rtk init -g` imports from CLAUDE.md
        self.before = self.gain()

    def gain(self) -> dict[str, Any]:
        p = subprocess.run([self.exe, "gain", "-f", "json"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, check=False)
        try:
            return dict(json.loads(p.stdout).get("summary") or {})
        except (json.JSONDecodeError, AttributeError):
            return {}

    def hooks(self) -> dict[str, list[dict[str, Any]]]:
        return {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                              "command": f'"{self.exe}" hook claude'}]}]}

    def env(self) -> dict[str, str]:
        # the hook rewrites commands to ``rtk <cmd>``: the agent's shell must find rtk. (The
        # first batch ran from a shell without it on PATH, and every rewritten command failed.)
        return {"PATH": str(Path(self.exe).parent)}

    def claude_args(self) -> list[str]:
        return ["--append-system-prompt-file", str(self.awareness)] if self.awareness.is_file() else []

    def report(self) -> dict[str, Any]:
        after = self.gain()
        return {"tool": self.tool, "before": self.before, "after": after, "delta": _delta(after, self.before)}


class ContextMode(Reference):
    tool = "context_mode"

    def __init__(self, run_dir: Path):
        super().__init__(run_dir)
        self.plugin = ref_dir() / "context-mode"
        if not (self.plugin / ".claude-plugin" / "plugin.json").is_file():
            raise RuntimeError(f"context-mode plugin not found at {self.plugin}: "
                               "git clone https://github.com/mksglu/context-mode.git there")

    def claude_args(self) -> list[str]:
        return ["--plugin-dir", str(self.plugin)]  # its hooks, skill and routing instructions

    def mcp_servers(self) -> list[dict[str, Any]]:
        # The bench runs Claude Code with --strict-mcp-config (only the servers it names), which
        # also keeps a plugin's MCP server out, so the plugin's server is named explicitly, as
        # its plugin.json declares it, under the name Claude Code gives a plugin's server, so
        # the tools carry the names the plugin's own hooks and routing text use
        # (mcp__plugin_context-mode_context-mode__ctx_*).
        return [{"name": "plugin_context-mode_context-mode", "command": "node",
                 "args": [str(self.plugin / "start.mjs")]}]

    def env(self) -> dict[str, str]:
        # the plugin's MCP server and hooks keep sessions, content and stats under this root
        return {"CONTEXT_MODE_DIR": str(self.run_dir / "context-mode")}

    def report(self) -> dict[str, Any]:
        """The server's own stats file(s) for the run (bytes kept out of context, tokens
        saved as it counts them: kept-out bytes / 4)."""
        sessions = self.run_dir / "context-mode" / "sessions"
        stats = []
        for p in sorted(sessions.glob("stats-*.json")) if sessions.is_dir() else []:
            try:
                stats.append(json.loads(p.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                continue
        keys = ("total_calls", "bytes_returned", "bytes_indexed", "bytes_sandboxed", "cache_hits",
                "cache_bytes_saved", "kept_out", "total_processed", "reduction_pct", "tokens_saved")
        total = {k: sum(s.get(k, 0) for s in stats if isinstance(s.get(k), int | float)) for k in keys}
        return {"tool": self.tool, "plugin": str(self.plugin), "sessions": len(stats), "delta": total,
                "by_tool": [s.get("by_tool") for s in stats]}


def reference_for(condition: str, run_dir: Path) -> Reference | None:
    tool = REFERENCE.get(condition)
    if tool is None:
        return None
    return {"headroom": Headroom, "rtk": RTK, "context_mode": ContextMode}[tool](run_dir)
