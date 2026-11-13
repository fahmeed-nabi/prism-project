"""PrismBench live runner (plan §7.4).

For each (task, condition, harness, repetition):
  1. materialize the task's deterministic initial state in a fresh work dir,
  2. register the run (full config, task-state digest, tool/harness/model versions),
  3. launch the harness pointed at the gateway with Prism's adapter attached,
  4. check the outcome and compute metrics from the shared store,
  5. append one JSON record to ``results.jsonl``.

``mock=True`` swaps the upstream for the offline scripted mock: a zero-cost validation of the
whole pipeline (harness, hooks, MCP, gateway, metrics), not an experiment.

Live runs authenticate with ``ANTHROPIC_API_KEY`` when given, otherwise with the harness's own
login (Claude Code's claude.ai subscription). Costs are always priced at API list rates by the
gateway, so subscription runs report API-equivalent dollars. A run that ends on a usage limit
(HTTP 429) is recorded as aborted and re-run after the window resets; see ``recovery`` for the
full list of interruptions the runner survives.
"""

from __future__ import annotations

import json
import platform
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from prism.adapters.base import native_overrides
from prism.adapters.claude_code import launch as cc_launch
from prism.adapters.pi import launch as pi_launch
from prism.bench.conditions import config_for
from prism.bench.metrics import MAX_GAP_S, run_metrics
from prism.bench.mock_llm import MockLLM, script_policy, start_in_thread
from prism.bench.recovery import (
    Plan,
    RecoveryPolicy,
    StopMatrix,
    classify,
    keep_awake,
    limit_wait,
    runner_lock,
    sleep_until,
)
from prism.bench.reference import merge_env, reference_for
from prism.bench.tasks import TASKS, Task
from prism.bench.tasks.base import state_digest
from prism.core.store import Store
from prism.gateway.proxy import Gateway
from prism.modules.m1a_tool_router import router_enabled

HARNESSES = ("claude_code", "pi")
SUBSCRIPTION_PI = ("Pi needs ANTHROPIC_API_KEY for live runs: claude.ai subscription logins may only "
                   "be used from Claude Code and claude.ai. Use --mock for Pi, or set a key.")


@dataclass
class RunSpec:
    task: str
    condition: str
    harness: str = "claude_code"
    rep: int = 0
    model: str = "claude-sonnet-5-5"

    @property
    def run_id(self) -> str:
        return f"{self.task}.{self.condition}.{self.harness}.r{self.rep}.{uuid.uuid4().hex[:6]}"


def _version(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                              check=False).stdout.strip()
    except OSError:
        return "unavailable"


def versions() -> dict[str, str]:
    return {"claude_code": _version(["claude", "--version"]),
            "prism_commit": _version(["git", "rev-parse", "--short", "HEAD"]),
            "python": platform.python_version(), "platform": platform.platform()}


class Bench:
    def __init__(self, out_dir: str | Path, mock: bool = False, api_key: str | None = None,
                 upstream: str = "https://api.anthropic.com", timeout_s: int = 1800,
                 max_turns: int | None = 60):
        self.out = Path(out_dir).resolve()  # harness cwd is the work dir: paths must be absolute
        self.out.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.out / "prism.sqlite")
        self.mock, self.api_key, self.upstream = mock, api_key, upstream
        self.auth = "mock" if mock else ("api_key" if api_key else "subscription")
        self.timeout_s, self.max_turns = timeout_s, max_turns
        self.versions = versions()
        self.sleep, self.now = time.sleep, time.time  # injectable for tests

    def _start_gateway(self, upstream: str) -> tuple[Any, int]:
        gw = Gateway(self.store, upstream=upstream)
        server = gw.serve(port=0)
        start_in_thread(server)
        return server, server.server_port

    def run(self, spec: RunSpec) -> dict[str, Any]:
        if spec.harness == "pi" and self.auth == "subscription":
            raise ValueError(SUBSCRIPTION_PI)
        task: Task = TASKS[spec.task]()
        run_id = spec.run_id
        run_dir = self.out / "runs" / run_id
        work = run_dir / "work"
        work.mkdir(parents=True)
        task.setup(work)
        digest = state_digest(work)
        config = config_for(spec.condition)
        cfg_path = run_dir / "prism.json"
        cfg_path.write_text(json.dumps(config, indent=1), encoding="utf-8")
        meta = {**asdict(spec), "task_state": digest, "mock": self.mock, "auth": self.auth,
                **self.versions}
        self.store.register_run(run_id, config=config, meta=meta)

        mock_server = None
        if self.mock:
            policy = task.dry_run_policy(work)
            if policy is None:
                steps = task.dry_run_steps(work)
                if spec.harness == "pi":
                    steps = [pi_launch.translate_step(st) for st in steps]
                policy = script_policy(steps)
            mock = MockLLM(policy)
            mock_server = mock.serve()
            start_in_thread(mock_server)
            upstream = f"http://127.0.0.1:{mock_server.server_port}"
        else:
            upstream = self.upstream
        ref = reference_for(spec.condition, run_dir)  # an external tool (RQ1), Claude Code only
        if ref is not None:
            if spec.harness != "claude_code":
                raise ValueError(f"{spec.condition} is a Claude Code reference point")
            upstream = ref.start(upstream)  # Headroom's proxy sits between the gateway and the API
        gw_server, port = self._start_gateway(upstream)

        key = "sk-mock" if self.mock else self.api_key
        base = f"http://127.0.0.1:{port}"
        if spec.harness not in task.harnesses:
            raise ValueError(f"task {task.id} does not support harness {spec.harness}")
        overrides, manual = native_overrides(config["modules"], spec.harness)
        for item in manual:  # cannot be switched off: the run reports the combination
            self.store.log_event(run_id, "native_override_unavailable", "", feature=item)
        if config.get("planner", {}).get("enabled") and task.mcp_servers():
            overrides.setdefault("ENABLE_TOOL_SEARCH", "true")  # F12: native beats the router
        task_env = task.environment(work)
        if spec.harness == "claude_code":
            extra = {**config["adapters"].get("claude_code", {}).get("env", {}), **overrides, **task_env}
            env = cc_launch.environment(base, run_id, self.store.path, str(cfg_path),
                                        task=task.prompt, api_key=key,
                                        extra=merge_env(extra, ref.env()) if ref else extra)
            cmd = cc_launch.command(spec.model, env, max_turns=self.max_turns,
                                    servers=task.mcp_servers() + (ref.mcp_servers() if ref else []),
                                    router=router_enabled(config["modules"]),
                                    extra_hooks=ref.hooks() if ref else None,
                                    extra_args=ref.claude_args() if ref else None,
                                    config_dir=run_dir)
            stdin = task.prompt  # over stdin: a long issue text exceeds the Windows command line
        elif spec.harness == "pi":
            env = pi_launch.environment(base, run_id, self.store.path, str(cfg_path),
                                        task=task.prompt, api_key=key)
            env.update(task_env)
            cmd = pi_launch.command(task.prompt, spec.model)
            stdin = None
        else:
            raise ValueError(f"unknown harness {spec.harness!r}; known: {HARNESSES}")
        t0 = time.monotonic()
        timed_out = False
        try:
            p = subprocess.run(cmd, cwd=work, env=env, input=stdin, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=self.timeout_s, check=False)
            stdout, stderr, code = p.stdout, p.stderr, p.returncode
        except subprocess.TimeoutExpired as e:
            stdout, stderr, code, timed_out = (e.stdout or ""), (e.stderr or ""), -1, True
            stdout = stdout.decode() if isinstance(stdout, bytes) else stdout
            stderr = stderr.decode() if isinstance(stderr, bytes) else stderr
        wall = time.monotonic() - t0
        gw_server.shutdown()
        reported = None
        if ref is not None:
            reported = ref.report()  # the tool's own savings account, before its proxy goes away
            ref.stop()
        if mock_server is not None:
            mock_server.shutdown()
        (run_dir / "harness_stdout.json").write_text(stdout, encoding="utf-8")
        (run_dir / "harness_stderr.txt").write_text(stderr, encoding="utf-8")

        if spec.harness == "pi":  # print mode: the final assistant text, no cost report
            harness_out = {"result": stdout.strip()}
        else:
            try:
                harness_out = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
            except json.JSONDecodeError:
                harness_out = {}
        final_text = str(harness_out.get("result", ""))
        check = task.check(work, final_text)
        statuses = [r["status"] for r in self.store.requests(run_id) if r["role"] == "main"]
        limits = [e["data"].get("status") for e in self.store.events(run_id, "ratelimit")]
        metrics = run_metrics(self.store, run_id)
        aborted = classify(check.success, harness_out, statuses, limits,
                           metrics["max_request_gap_s"], MAX_GAP_S)
        record = {
            "run_id": run_id, **asdict(spec), "mock": self.mock, "auth": self.auth,
            "task_state": digest, "aborted": aborted,
            "success": check.success, "check_detail": check.detail,
            "wall_s": round(wall, 2), "exit_code": code, "timed_out": timed_out,
            "harness_reported_cost_usd": harness_out.get("total_cost_usd"),
            "harness_turns": harness_out.get("num_turns"),
            "harness_is_error": harness_out.get("is_error"),
            "metrics": metrics, "config": config, "versions": self.versions,
            "reference": reported,  # RQ1: what the external tool says it saved
        }
        with open(self.out / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        self.store.log_event(run_id, "run_end", "", success=check.success, detail=check.detail,
                             aborted=aborted, wall_s=round(wall, 2), cost_usd=metrics["cost_usd"])
        return record

    def completed(self) -> set[tuple]:
        """(task, condition, harness, rep, model) of finished, non-aborted runs in this out dir.
        A torn last line (runner killed mid-write) is ignored, so that run is re-run."""
        path = self.out / "results.jsonl"
        if not path.exists():
            return set()
        done = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not r.get("aborted"):
                done.add((r["task"], r["condition"], r["harness"], r["rep"], r["model"]))
        return done

    def matrix(self, tasks: list[str], conditions: list[str], reps: int, model: str,
               harnesses: tuple[str, ...] = ("claude_code",), resume: bool = False,
               policy: RecoveryPolicy | None = None) -> list[dict[str, Any]]:
        return self.execute(Plan.grid(tasks, conditions, reps, model, harnesses), resume, policy)

    def execute(self, plan: Plan, resume: bool = False,
                policy: RecoveryPolicy | None = None) -> list[dict[str, Any]]:
        """Run a plan to completion, surviving usage limits and transient failures. The plan is
        saved as ``plan.json`` so ``--resume`` re-runs the same matrix. Returns the records of
        this invocation; stops early only when it cannot continue unattended."""
        policy = policy or RecoveryPolicy()
        records: list[dict[str, Any]] = []
        with runner_lock(self.out), keep_awake():
            plan.save(self.out / "plan.json")
            done = self.completed() if resume else set()
            todo = [s for s in plan.specs() if s not in done]
            print(f"{len(todo)} runs to do ({len(done)} already done) -> {self.out}", flush=True)
            try:
                for i, key in enumerate(todo, 1):
                    records.append(self._run_recovering(RunSpec(*key), policy,
                                                        f"[{i}/{len(todo)}]"))
            except StopMatrix as e:
                print(f"stopped: {e}. Continue later with: prism bench run --resume --out "
                      f"{self.out}", flush=True)
        return records

    def _pace(self, policy: RecoveryPolicy, after_429: bool = False) -> None:
        """Wait (or raise StopMatrix) based on the latest rate-limit headers the gateway saw."""
        if self.mock:
            return
        ev = self.store.last_event("ratelimit")
        wait = limit_wait(ev["data"].get("headers") if ev else None, policy, self.now(), after_429)
        if wait:
            sleep_until(wait[0], wait[1], self.sleep, self.now)

    def _run_recovering(self, spec: RunSpec, policy: RecoveryPolicy, tag: str) -> dict[str, Any]:
        retries = waits = 0
        while True:
            self._pace(policy)
            rec = self.run(spec)
            m = rec["metrics"]
            print(f"{tag} {rec['run_id']}: success={rec['success']} cost=${m['cost_usd']:.4f} "
                  f"calls={m['api_calls']} wall={rec['wall_s']}s"
                  + (f" ABORTED={rec['aborted']}" if rec["aborted"] else ""), flush=True)
            if not rec["aborted"]:
                return rec
            if rec["aborted"] == "rate_limited":
                if not policy.wait_on_limit or waits >= policy.max_waits:
                    raise StopMatrix("usage limit reached")
                waits += 1
                self._pace(policy, after_429=True)
                continue
            retries += 1
            if retries > policy.retries:
                print(f"{tag} giving up on {spec.task}/{spec.condition} rep {spec.rep} after "
                      f"{retries} attempts ({rec['aborted']}); a later --resume retries it",
                      flush=True)
                return rec
            self.sleep(policy.backoff_s * retries)
