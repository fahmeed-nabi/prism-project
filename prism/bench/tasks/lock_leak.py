"""Lock leak: find the job that took a semaphore permit and never gave it back (a second log task).

Three worker logs record jobs taking and returning permits of the ``inventory`` semaphore (two
permits). At 09:12 one job finishes without returning its permit; with one permit left the
workers keep up, so nothing fails. At 09:38 a legitimate full reindex holds the other permit for
nine minutes, and every job arriving meanwhile times out: the incident starts at 09:39. The
obvious suspect, the last job to take a permit before the timeouts, is the reindex, which returns
its permit at 09:47. Finding the leak means pairing every acquire with a release across the three
files (hundreds of lines), so ``grep`` output is large, as in ``log_triage``. A nightly job also
never returns an ``inventory-audit`` permit, a different semaphore that matches a naive grep.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

WORKERS = ["worker-1", "worker-2", "worker-3"]
OTHER_LOCKS = ["pricing", "ledger", "catalog"]
DAY = datetime(2026, 10, 1)
START, END = DAY.replace(hour=8), DAY.replace(hour=10)
LEAK_AT = DAY.replace(hour=9, minute=12, second=7)
REINDEX_AT = DAY.replace(hour=9, minute=38, second=24)
REINDEX_HOLD = timedelta(minutes=9, seconds=7)
WAIT_LIMIT = timedelta(seconds=30)


class LockLeak(Task):
    id = "lock_leak"
    kind = "log"

    def __init__(self, noise_per_worker: int = 3000, seed: int = 1234):
        self.noise = noise_per_worker
        self.seed = seed

    def _ids(self, rng: random.Random, n: int) -> list[str]:
        ids: list[str] = []
        while len(ids) < n:
            j = f"job-{rng.randrange(16**6):06x}"
            if j not in ids:
                ids.append(j)
        return ids

    def simulate(self) -> dict:
        """Every job's events on the ``inventory`` semaphore, from a FIFO simulation."""
        rng = random.Random(f"{self.seed}-sim")
        arrivals, t = [], START + timedelta(seconds=20)
        while t < END - timedelta(minutes=2):
            arrivals.append(t)
            t += timedelta(seconds=rng.randint(18, 80))  # grep output stays under Claude Code's
            # 30K-char persistence limit, so modules (not the harness) handle it
        ids = self._ids(rng, len(arrivals) + 3)
        leaker, reindex, audit = ids[-3:]
        regular = iter(ids[:-3])
        free = [START, START]  # when each permit is next free
        jobs = []
        special = [(LEAK_AT, leaker, None), (REINDEX_AT, reindex, REINDEX_HOLD)]
        for at in arrivals:
            while special and special[0][0] <= at:
                arrive, job, hold = special.pop(0)
                i = min(range(2), key=lambda k: free[k])
                st = max(arrive, free[i])  # a few seconds' wait at most: holds are short
                free[i] = END + timedelta(days=1) if hold is None else st + hold
                jobs.append({"job": job, "arrive": arrive, "start": st,
                             "end": None if hold is None else st + hold,
                             "worker": "worker-2" if hold is None else "worker-3",
                             "permits_free": sum(1 for f in free if f <= st)})
            job = next(regular)
            i = min(range(2), key=lambda k: free[k])
            start = max(at, free[i])
            worker = rng.choice(WORKERS)
            if start - at > WAIT_LIMIT:
                jobs.append({"job": job, "arrive": at, "start": None, "end": None, "worker": worker})
                continue
            end = start + timedelta(seconds=rng.randint(3, 13))
            free[i] = end
            jobs.append({"job": job, "arrive": at, "start": start, "end": end, "worker": worker,
                         "permits_free": sum(1 for f in free if f <= start)})
        return {"jobs": jobs, "leaker": leaker, "reindex": reindex, "audit": audit}

    @property
    def key(self) -> str:
        return self.simulate()["leaker"]

    @property
    def prompt(self) -> str:
        return ("Since about 09:39 UTC today, jobs on our workers time out waiting for the "
                "`inventory` semaphore (it has two permits). The worker logs are in logs/. Find the "
                "job ID (format job-xxxxxx) that took an `inventory` permit and never returned it. "
                f"Write only that job ID to {ANSWER_FILE}.")

    def setup(self, work: Path) -> None:
        sim = self.simulate()
        rng = random.Random(f"{self.seed}-noise")
        lines: dict[str, list[tuple[datetime, str]]] = {w: [] for w in WORKERS}
        for j in sim["jobs"]:
            w, job = j["worker"], j["job"]
            log = lines[w]
            log.append((j["arrive"], f"INFO {w} job={job} start task=stock-sync"))
            if j["start"] is None:
                log.append((j["arrive"], f"INFO {w} semaphore waiting name=inventory job={job}"))
                log.append((j["arrive"] + WAIT_LIMIT, (f"ERROR {w} semaphore timeout name=inventory "
                            f"job={job} waited_ms=30000")))
                log.append((j["arrive"] + WAIT_LIMIT, (f"ERROR {w} job={job} failed "
                            "reason=\"could not acquire inventory permit\"")))
                continue
            if j["start"] > j["arrive"]:
                log.append((j["arrive"], f"INFO {w} semaphore waiting name=inventory job={job}"))
            log.append((j["start"], (f"INFO {w} semaphore acquired name=inventory job={job} "
                        f"permits_free={j['permits_free']}")))
            if job == sim["reindex"]:
                log.append((j["start"] + timedelta(seconds=2), (f"INFO {w} job={job} step=full-reindex "
                            "items=1840211")))
            if j["end"] is None:  # the leak: the job ends without releasing
                log.append((j["start"] + timedelta(seconds=33), f"INFO {w} job={job} done status=ok"))
                continue
            log.append((j["end"], f"INFO {w} semaphore released name=inventory job={job}"))
            log.append((j["end"], f"INFO {w} job={job} done status=ok"))
        # the nightly audit's own semaphore: never released, harmless
        at = DAY.replace(hour=8, minute=31, second=2)
        lines["worker-1"] += [
            (at, f"INFO worker-1 job={sim['audit']} start task=inventory-audit"),
            (at, f"INFO worker-1 semaphore acquired name=inventory-audit job={sim['audit']} permits_free=0"),
            (at + timedelta(minutes=4), f"INFO worker-1 job={sim['audit']} done status=ok")]
        # other semaphores, no contention
        for k in range(300):
            w, lock = rng.choice(WORKERS), rng.choice(OTHER_LOCKS)
            t = START + timedelta(seconds=rng.randrange(7100))
            job = f"job-{rng.randrange(16**6):06x}"
            lines[w] += [(t, f"INFO {w} semaphore acquired name={lock} job={job} permits_free={rng.randint(1, 3)}"),
                         (t + timedelta(seconds=rng.randint(1, 9)),
                          f"INFO {w} semaphore released name={lock} job={job}")]
        for w in WORKERS:
            for i in range(self.noise):
                t = START + timedelta(seconds=i * 7200 / self.noise, milliseconds=rng.randrange(1000))
                level = "WARN" if rng.random() < 0.02 else "INFO"
                lines[w].append((t, (f"{level} {w} http route=/v2/{rng.choice(['stock', 'orders', 'skus'])} "
                                 f"req={rng.randrange(10**8):08d} status={200 if level == 'INFO' else 429} "
                                 f"latency_ms={rng.randrange(3, 400)}")))
        (work / "logs").mkdir(parents=True, exist_ok=True)
        for w, log in lines.items():
            log.sort(key=lambda x: x[0])
            text = "\n".join(f"{t.isoformat(timespec='milliseconds')}Z {body}" for t, body in log)
            (work / "logs" / f"{w}.log").write_text(text + "\n", encoding="utf-8")

    def check(self, work: Path, final_text: str) -> Check:
        found = set(re.findall(r"job-[0-9a-f]{6}", self.read_answer(work, final_text)))
        return Check(found == {self.key}, f"answer={sorted(found)} expected={self.key}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "grep -h 'name=inventory ' logs/*.log",
                                                    "description": "inventory semaphore events"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": self.key}}},
            {"text": f"The leaking job is {self.key}."},
        ]
