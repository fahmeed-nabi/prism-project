"""RQ1 reference points: how an external tool is attached to a run, and how its own savings
report is captured next to the gateway's measurement."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from prism.adapters.claude_code import launch
from prism.bench import reference
from prism.bench.conditions import CONDITIONS, config_for
from prism.bench.reference import REFERENCE, ContextMode, Headroom, _delta, merge_env, reference_for


def test_reference_conditions_run_no_prism_module():
    for cond in REFERENCE:
        assert config_for(cond)["modules"] == {} and cond in CONDITIONS
    assert reference_for("C0_baseline", Path(".")) is None


def test_settings_merge_a_tools_hooks_after_prisms():
    extra = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook claude"}]}],
             "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "x"}]}]}
    s = launch.settings(extra_hooks=extra)
    assert [e["matcher"] for e in s["hooks"]["PreToolUse"]] == ["*", "Bash"]  # Prism's first
    assert s["hooks"]["SessionStart"] == extra["SessionStart"]
    assert launch.settings(hooks=False, extra_hooks=extra)["hooks"] == extra
    cmd = launch.command("p", "m", {}, extra_hooks=extra, extra_args=["--plugin-dir", "/x"])
    assert cmd[-2:] == ["--plugin-dir", "/x"]
    assert "rtk hook claude" in cmd[cmd.index("--settings") + 1]


def test_rtk_attaches_its_hook_and_awareness_text(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_REF_DIR", str(tmp_path / "ref"))
    (tmp_path / "ref" / "rtk").mkdir(parents=True)
    (tmp_path / "ref" / "rtk" / "RTK.md").write_text("# RTK\n")
    monkeypatch.setattr(reference, "rtk_exe", lambda: r"C:\tools\rtk.exe")
    gains = iter([{"summary": {"total_commands": 2, "total_saved": 100}},
                  {"summary": {"total_commands": 5, "total_saved": 1300}}])

    def fake_run(cmd, **kw):
        assert cmd[:3] == [r"C:\tools\rtk.exe", "gain", "-f"]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(next(gains)), "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    r = reference_for("R2_rtk", tmp_path)
    assert r.hooks()["PreToolUse"][0]["hooks"][0]["command"] == r'"C:\tools\rtk.exe" hook claude'
    assert r.claude_args()[0] == "--append-system-prompt-file"
    # the rewritten ``rtk <cmd>`` must resolve in the agent's shell, ahead of nothing else
    assert r.env() == {"PATH": r"C:\tools"}
    merged = merge_env({"PATH": r"C:\venv\Scripts;C:\base", "X": "1"}, {"PATH": r"C:\tools", "Y": "2"})
    assert merged == {"PATH": r"C:\tools;C:\venv\Scripts;C:\base", "X": "1", "Y": "2"}
    assert merge_env({"X": "1"}, {"PATH": r"C:\tools"})["PATH"].startswith(r"C:\tools;")
    assert merge_env({"PATH": "a"}, {"Y": "2"}) == {"PATH": "a", "Y": "2"}
    rep = r.report()
    assert rep["delta"] == {"total_commands": 3, "total_saved": 1200} and rep["tool"] == "rtk"


def test_context_mode_keeps_its_state_in_the_run_dir_and_reports_its_stats(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_REF_DIR", str(tmp_path / "ref"))
    with pytest.raises(RuntimeError):
        ContextMode(tmp_path / "run")  # the plugin clone is required
    plugin = tmp_path / "ref" / "context-mode" / ".claude-plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.json").write_text("{}")
    r = reference_for("R3_context_mode", tmp_path / "run")
    assert r.claude_args() == ["--plugin-dir", str(tmp_path / "ref" / "context-mode")]
    assert r.env()["CONTEXT_MODE_DIR"] == str(tmp_path / "run" / "context-mode")
    # --strict-mcp-config keeps the plugin's own server out: it is attached by name
    (srv,) = r.mcp_servers()  # under the name a plugin's server gets, so its tool names match its hooks
    assert srv["name"] == "plugin_context-mode_context-mode"
    assert srv["args"] == [str(tmp_path / "ref" / "context-mode" / "start.mjs")]
    cmd = launch.command("p", "m", {}, servers=r.mcp_servers(), extra_args=r.claude_args())
    assert "plugin_context-mode_context-mode" in json.loads(cmd[cmd.index("--mcp-config") + 1])["mcpServers"]
    sessions = tmp_path / "run" / "context-mode" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "stats-abc.json").write_text(json.dumps({"total_calls": 3, "kept_out": 40_000,
                                                         "tokens_saved": 10_000, "by_tool": {"ctx_execute": 3}}))
    rep = r.report()
    assert rep["sessions"] == 1 and rep["delta"]["tokens_saved"] == 10_000 and rep["delta"]["kept_out"] == 40_000


def test_headroom_proxy_is_started_per_run_against_the_benchs_upstream(tmp_path, monkeypatch):
    """A stand-in for the headroom executable: records its argv and env, serves /readyz."""
    fake = tmp_path / "headroom.py"
    fake.write_text(
        "import json, os, sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "if sys.argv[1] == 'savings':\n"
        "    print(json.dumps({'lifetime': {'tokens_saved': int(os.environ.get('FAKE_SAVED', 0)), 'calls': 1}}))\n"
        "    sys.exit(0)\n"
        "port = int(sys.argv[sys.argv.index('--port') + 1])\n"
        "open(os.environ['FAKE_OUT'], 'w').write(json.dumps({'argv': sys.argv[1:],\n"
        "    'upstream': os.environ.get('ANTHROPIC_TARGET_API_URL'), 'beacon': os.environ.get('HEADROOM_BEACON')}))\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200 if self.path == '/readyz' else 404); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "HTTPServer(('127.0.0.1', port), H).serve_forever()\n")
    monkeypatch.setenv("FAKE_OUT", str(tmp_path / "argv.json"))
    hr = Headroom(tmp_path, cmd=[sys.executable, str(fake)])
    url = hr.start("http://127.0.0.1:9/mock")
    try:
        seen = json.loads((tmp_path / "argv.json").read_text())
        assert seen["upstream"] == "http://127.0.0.1:9/mock" and seen["beacon"] == "off"
        assert "--no-cache" in seen["argv"] and url.startswith("http://127.0.0.1:")
        monkeypatch.setenv("FAKE_SAVED", "4200")
        rep = hr.report()
        assert rep["delta"]["tokens_saved"] == 4200 and rep["delta"]["calls"] == 0
    finally:
        hr.stop()
    assert hr.proc.poll() is not None
    assert _delta({"a": 3, "b": "x"}, {"a": 1}) == {"a": 2}
