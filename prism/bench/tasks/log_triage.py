"""Log triage: find the deploy that caused an incident across several large service logs.

The root cause is a config change logged at INFO level by one of ~20 deploys; the symptoms are
ERROR lines from other services minutes later. Deliberately, the answer is NOT on an error line:
compressors that keep error lines verbatim (Headroom, M4 dedupe, PD-Out tier 0) all keep the
symptoms but may drop the cause, so the task exercises recovery (expand / re-read).
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

SERVICES = ["api", "billing", "worker", "gateway"]
CONFIG_KEYS = ["http.timeout_ms", "cache.ttl_s", "retry.max", "feature.new_checkout",
               "log.level", "queue.batch_size", "db.statement_timeout_ms", "tls.min_version"]
QUIET_BEFORE_MIN = 30


class LogTriage(Task):
    id = "log_triage"
    kind = "log"

    CULPRIT = 13

    def __init__(self, lines_per_service: int = 4000, seed: int = 1234):
        self.n = lines_per_service
        self.seed = seed

    def _deploys(self) -> list[str]:
        rng = random.Random(f"{self.seed}-deploys")
        return [f"d-{rng.randrange(16**6):06x}" for _ in range(20)]

    @property
    def key(self) -> str:
        return self._deploys()[self.CULPRIT]

    @property
    def prompt(self) -> str:
        return ("Users reported HTTP 503 errors starting around 14:05 UTC today. The service logs "
                "are in logs/. Find the deploy ID (format d-xxxxxx) whose change caused the "
                f"incident. Write only that deploy ID to {ANSWER_FILE}.")

    def setup(self, work: Path) -> None:
        rng = random.Random(self.seed)
        start = datetime(2026, 10, 1, 13, 0, 0)
        deploys = self._deploys()
        culprit_i = self.CULPRIT
        incident = datetime(2026, 10, 1, 14, 5, 0)
        # Only the culprit deploys near the onset. A random change landing there (the first live
        # pilot drew "api http.timeout_ms 41 -> 4" five minutes before it) is a second plausible
        # cause, and the task would measure the model's guess instead of the context.
        quiet = (incident - timedelta(minutes=QUIET_BEFORE_MIN), incident + timedelta(minutes=5))

        def deploy_time() -> datetime:
            while True:
                t = start + timedelta(seconds=rng.randrange(0, 7200))
                if not quiet[0] <= t <= quiet[1]:
                    return t

        deploy_times = sorted(deploy_time() for _ in deploys)
        deploy_times[culprit_i] = incident - timedelta(minutes=3, seconds=17)
        (work / "logs").mkdir(parents=True, exist_ok=True)
        for si, svc in enumerate(SERVICES):
            lines: list[tuple[datetime, str]] = []
            for i in range(self.n):
                t = start + timedelta(seconds=i * 7200 / self.n, milliseconds=rng.randrange(1000))
                level = "WARN" if rng.random() < 0.02 else "INFO"
                msg = (f"req={rng.randrange(10**8):08d} route=/v2/{rng.choice(['orders', 'cart', 'users', 'items'])}"
                       f" status={200 if level == 'INFO' else 429} latency_ms={rng.randrange(3, 400)}")
                if t > incident + timedelta(seconds=si * 20) and rng.random() < 0.35:
                    level = "ERROR"
                    msg = (f"req={rng.randrange(10**8):08d} upstream=orders-db status=503 "
                           f"error=\"timeout acquiring connection from pool (waited 5000ms)\"")
                lines.append((t, f"{level} svc={svc} {msg}"))
            for di, (d, t) in enumerate(zip(deploys, deploy_times)):
                if di % len(SERVICES) != si and di != culprit_i:
                    continue
                if di == culprit_i:
                    if svc != "billing":
                        continue
                    change = "db.pool.max_size 64 -> 4"
                else:
                    key = rng.choice(CONFIG_KEYS)
                    change = f"{key} {rng.randrange(1, 100)} -> {rng.randrange(1, 100)}"
                lines.append((t, f"INFO svc={svc} config reload deploy={d} changed: {change}"))
            lines.sort(key=lambda x: x[0])
            text = "\n".join(f"{t.isoformat(timespec='milliseconds')}Z {body}" for t, body in lines)
            (work / "logs" / f"{svc}.log").write_text(text + "\n", encoding="utf-8")

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text)
        found = set(re.findall(r"d-[0-9a-f]{6}", ans))
        ok = found == {self.key}
        return Check(ok, f"answer={sorted(found)} expected={self.key}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "cat logs/billing.log",
                                                    "description": "read billing log"}}},
            {"tool_use": {"name": "Grep", "input": {"pattern": "config reload", "path": "logs",
                                                    "output_mode": "content"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": self.key}}},
            {"text": f"The culprit is {self.key}."},
        ]
