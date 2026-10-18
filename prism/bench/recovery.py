"""Unattended recovery for long PrismBench matrices.

A full matrix spans several subscription usage windows and hours of wall time, so the runner must
survive the things that interrupt it:

  usage limit      a run ends on HTTP 429 -> sleep until the window resets, re-run it
  near the limit   the last response reported high 5-hour utilization -> wait for the reset
                   *before* starting a run (a run cut off half-way is wasted work)
  weekly limit     7-day window exhausted -> stop cleanly (waiting days is not unattended work)
  transient error  API 5xx/overload, or the harness died before talking to the model -> retry
  stalled run      the machine slept / the harness hung past the cache TTL -> cost is invalid,
                   re-run it
  runner killed    Ctrl-C, crash, reboot -> ``--resume`` re-runs whatever has no record

Limits come from the ``anthropic-ratelimit-unified-*`` response headers the gateway logs.
The plan is saved next to the results so a resume re-runs exactly the same matrix, and a lock
keeps two runners from writing to the same out dir.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

H5 = "anthropic-ratelimit-unified-5h-"
D7 = "anthropic-ratelimit-unified-7d-"
RESET = "anthropic-ratelimit-unified-reset"


class StopMatrix(Exception):
    """The matrix cannot continue unattended (weekly limit, waits exhausted)."""


@dataclass
class RecoveryPolicy:
    wait_on_limit: bool = True
    max_utilization: float = 0.9  # 5-hour window: don't start a run above this
    max_utilization_7d: float = 0.95  # weekly window: stop above this
    max_wait_s: float = 5.5 * 3600  # one wait never exceeds a 5-hour window (+ margin)
    max_waits: int = 12
    default_wait_s: float = 900  # 429 without a usable reset header
    margin_s: float = 90
    retries: int = 2  # transient errors and stalled runs, per run
    backoff_s: float = 60


@dataclass
class Plan:
    """What to run. ``cells`` lets each task have its own conditions."""

    model: str
    reps: int
    harnesses: list[str] = field(default_factory=lambda: ["claude_code"])
    cells: list[dict[str, Any]] = field(default_factory=list)  # {"task": ..., "conditions": [...]}

    @classmethod
    def grid(cls, tasks: list[str], conditions: list[str], reps: int, model: str,
             harnesses: tuple[str, ...] | list[str] = ("claude_code",)) -> Plan:
        return cls(model, reps, list(harnesses), [{"task": t, "conditions": list(conditions)}
                                                  for t in tasks])

    @classmethod
    def load(cls, path: str | Path) -> Plan:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(d["model"], int(d["reps"]), list(d.get("harnesses", ["claude_code"])),
                   list(d["cells"]))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=1), encoding="utf-8")

    def specs(self) -> Iterator[tuple[str, str, str, int, str]]:
        """(task, condition, harness, rep, model). Conditions are interleaved within each
        (task, rep) so time-varying API behavior does not favor one condition."""
        for rep in range(self.reps):
            for cell in self.cells:
                for harness in self.harnesses:
                    for cond in cell["conditions"]:
                        yield cell["task"], cond, harness, rep, self.model


def classify(success: bool, harness_out: dict[str, Any], main_statuses: list[int],
             limit_statuses: list[int], max_gap_s: float, max_gap_allowed: float) -> str | None:
    """Why a run must be re-run, or None if its outcome stands (success or a genuine failure)."""
    api_status = harness_out.get("api_error_status")
    last = main_statuses[-1] if main_statuses else None
    if not success and (api_status == 429 or last == 429 or 429 in limit_statuses):
        return "rate_limited"
    if max_gap_s > max_gap_allowed:
        return "stalled"
    if not success and ((isinstance(api_status, int) and api_status >= 500)
                        or (last is not None and last >= 500)):
        return "api_error"
    if not success and 200 not in main_statuses:
        return "harness_error"
    return None


def _num(h: dict[str, str], key: str) -> float | None:
    try:
        return float(h[key])
    except (KeyError, TypeError, ValueError):
        return None


def limit_wait(headers: dict[str, str] | None, policy: RecoveryPolicy, now: float,
               after_429: bool = False) -> tuple[float, str] | None:
    """Seconds to wait before the next run, and why; None = go. Raises StopMatrix when the
    weekly window is exhausted or the wait would exceed the policy."""
    h = headers or {}
    reset_7d, reset_5h = _num(h, D7 + "reset"), _num(h, H5 + "reset") or _num(h, RESET)
    util_7d, util_5h = _num(h, D7 + "utilization"), _num(h, H5 + "utilization")

    if reset_7d and reset_7d > now and (h.get(D7 + "status") == "rejected"
                                        or (util_7d or 0) >= policy.max_utilization_7d):
        raise StopMatrix(f"weekly usage window at {util_7d or 1:.0%}; it resets at "
                         f"{time.strftime('%a %H:%M', time.localtime(reset_7d))}")
    full = h.get(H5 + "status") == "rejected" or (util_5h or 0) >= policy.max_utilization
    if not (after_429 or full):
        return None
    if reset_5h and reset_5h > now:
        wait, why = reset_5h - now + policy.margin_s, f"5-hour window at {util_5h or 1:.0%}"
    elif after_429:
        retry = _num(h, "retry-after")
        wait, why = (retry or policy.default_wait_s) + policy.margin_s, "usage limit (HTTP 429)"
    else:
        return None  # the window this header described has already reset
    if wait > policy.max_wait_s:
        raise StopMatrix(f"{why}: waiting {wait / 3600:.1f} h exceeds the policy")
    return wait, why


@contextmanager
def runner_lock(out: Path) -> Iterator[None]:
    """Exclusive per-out-dir lock held by the OS: released automatically if the runner dies."""
    out.mkdir(parents=True, exist_ok=True)
    f = open(out / ".runner.lock", "a+")  # noqa: SIM115 - held for the context's lifetime
    try:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise RuntimeError(f"another runner is using {out}") from e
        yield
    finally:
        f.close()


@contextmanager
def keep_awake() -> Iterator[None]:
    """Ask Windows not to idle-sleep while a matrix runs: two pilot/matrix runs stalled for hours
    when the machine slept, and a stalled run must be redone. Lid-close or a manual sleep still
    wins; elsewhere this is a no-op (stall detection still catches it)."""
    kernel32 = None
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED
    try:
        yield
    finally:
        if kernel32 is not None:
            kernel32.SetThreadExecutionState(0x80000000)  # release


def sleep_until(seconds: float, why: str, sleep: Callable[[float], None] = time.sleep,
                now: Callable[[], float] = time.time) -> None:
    until = now() + seconds
    print(f"pausing {seconds / 60:.0f} min ({why}); resuming at "
          f"{time.strftime('%H:%M', time.localtime(until))}", flush=True)
    while (left := until - now()) > 0:  # chunked, so a machine sleep doesn't oversleep the TTL
        sleep(min(left, 300))
