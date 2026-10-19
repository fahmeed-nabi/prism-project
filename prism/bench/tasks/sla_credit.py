"""SLA credit: compute a customer's service credit from three documents (a second doc task).

``docs/`` holds a service-level agreement (credit bands per plan, and what counts as downtime),
September's incident reports and the customer register, each 30-40KB of prose and tables. The
answer combines facts from all three, and each rule changes the result if missed:
  - only incidents in the customer's own region (``eu-west``, not ``eu-west-2``) and on services
    it subscribes to count
  - degraded service counts half; maintenance counts only if announced less than 48 hours ahead
  - an incident that began in August counts only its September minutes
  - the plan's own band table (three look-alike tables), and the credit base excludes add-ons
Unlike ``doc_qa`` (one long handbook), the agent reads several documents and joins them.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

REGIONS = ["us-east", "us-west", "eu-west", "eu-west-2", "ap-south"]
SERVICES = ["Compute", "Storage", "Queue", "DNS", "Database"]
PLANS = ["Standard", "Business", "Enterprise"]
MONTH_START, MONTH_END = datetime(2026, 9, 1), datetime(2026, 10, 1)
MONTH_MINUTES = 30 * 24 * 60
# (uptime below %, credit %) per plan, strictest band last
BANDS = {
    "Standard": [(99.5, 5), (99.0, 10), (95.0, 25)],
    "Business": [(99.9, 5), (99.75, 10), (99.5, 20), (99.0, 30)],
    "Enterprise": [(99.95, 10), (99.9, 20), (99.5, 35), (99.0, 50)],
}
CUSTOMER = {"name": "Nimbus Labs", "plan": "Business", "region": "eu-west",
            "services": ["Compute", "Queue"], "fee": 18450.00, "addon": 2600.00}
FIRSTS = ["Aster", "Brightline", "Copperleaf", "Driftwood", "Evergreen", "Foxglove", "Halcyon",
          "Ironbark", "Kestrel", "Larkspur", "Meadowlark", "Northstar", "Oakridge", "Quarry",
          "Redwood", "Silverline", "Tidewater", "Umber", "Vantage", "Willow"]
SECONDS = ["Analytics", "Health", "Logistics", "Media", "Retail", "Robotics", "Studios",
           "Systems", "Ventures", "Works"]
FILLER = [
    "Requests under this clause must be raised through the support portal within {n} days.",
    ("The provider reviews each request and confirms the outcome in writing within {m} business "
     "days of receiving all supporting information."),
    "Nothing in this clause limits the customer's rights under the master services agreement.",
    ("Measurements are taken by the provider's monitoring system from at least three locations "
     "outside the affected region."),
    "This clause is reviewed annually and changes take effect at the start of the next quarter.",
    ("Where a term is not defined in this agreement, it has the meaning given in the master "
     "services agreement."),
]


def _fmt(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M UTC")


class SLACredit(Task):
    id = "sla_credit"
    kind = "doc"

    def __init__(self, seed: int = 1234):
        self.seed = seed

    # -- the world -----------------------------------------------------------------------------
    def incidents(self) -> list[dict]:
        """The designed incidents that test each rule, plus random ones that never affect the
        customer (another region, or a service it does not use)."""
        d = datetime
        designed = [
            # counts: 38 outage minutes
            {"ref": "INC-2609-14", "region": "eu-west", "service": "Compute", "severity": "outage",
                 "start": d(2026, 9, 9, 13, 2), "minutes": 38},
            # counts half: 70 degraded minutes -> 35
            {"ref": "INC-2609-21", "region": "eu-west", "service": "Queue", "severity": "degraded",
                 "start": d(2026, 9, 14, 7, 40), "minutes": 70},
            # maintenance announced 17 hours ahead: counts in full, 22 minutes
            {"ref": "MNT-2609-30", "region": "eu-west", "service": "Queue", "severity": "maintenance",
                 "start": d(2026, 9, 21, 2, 0), "minutes": 22, "announced": d(2026, 9, 20, 9, 0)},
            # maintenance announced 6 days ahead: excluded
            {"ref": "MNT-2609-05", "region": "eu-west", "service": "Compute", "severity": "maintenance",
                 "start": d(2026, 9, 5, 1, 0), "minutes": 150, "announced": d(2026, 8, 30, 16, 0)},
            # began in August: only its 25 September minutes count
            {"ref": "INC-2608-77", "region": "eu-west", "service": "Compute", "severity": "outage",
                 "start": d(2026, 8, 31, 23, 10), "minutes": 75},
            # a service the customer does not use
            {"ref": "INC-2609-26", "region": "eu-west", "service": "Storage", "severity": "outage",
                 "start": d(2026, 9, 26, 18, 15), "minutes": 140},
            # the look-alike region
            {"ref": "INC-2609-17", "region": "eu-west-2", "service": "Compute", "severity": "outage",
                 "start": d(2026, 9, 11, 4, 30), "minutes": 300},
        ]
        rng = random.Random(self.seed)
        extra = []
        while len(extra) < 33:
            region, service = rng.choice(REGIONS), rng.choice(SERVICES)
            if region == CUSTOMER["region"] and service in CUSTOMER["services"]:
                continue
            sev = rng.choice(["outage", "degraded", "degraded", "maintenance"])
            start = MONTH_START + timedelta(minutes=rng.randrange(MONTH_MINUTES - 600))
            inc = {"ref": f"{'MNT' if sev == 'maintenance' else 'INC'}-2609-{rng.randint(30, 99)}",
                       "region": region, "service": service, "severity": sev, "start": start,
                       "minutes": rng.randint(5, 240)}
            if sev == "maintenance":
                inc["announced"] = start - timedelta(hours=rng.choice([12, 30, 72, 120, 160]))
            extra.append(inc)
        refs: set[str] = set()
        out = []
        for inc in sorted(designed + extra, key=lambda i: i["start"]):
            while inc["ref"] in refs:  # unique references
                inc["ref"] = inc["ref"][:-2] + f"{(int(inc['ref'][-2:]) + 1) % 100:02d}"
            refs.add(inc["ref"])
            out.append(inc)
        return out

    def downtime_minutes(self) -> float:
        total = 0.0
        for inc in self.incidents():
            if inc["region"] != CUSTOMER["region"] or inc["service"] not in CUSTOMER["services"]:
                continue
            start = max(inc["start"], MONTH_START)
            end = min(inc["start"] + timedelta(minutes=inc["minutes"]), MONTH_END)
            minutes = max(0.0, (end - start).total_seconds() / 60)
            if inc["severity"] == "degraded":
                minutes /= 2
            elif inc["severity"] == "maintenance" and inc["start"] - inc["announced"] >= timedelta(hours=48):
                minutes = 0.0
            total += minutes
        return total

    def expected(self) -> float:
        uptime = 100 * (1 - self.downtime_minutes() / MONTH_MINUTES)
        pct = 0
        for below, credit in BANDS[CUSTOMER["plan"]]:
            if uptime < below:
                pct = credit
        return round(CUSTOMER["fee"] * pct / 100, 2)

    @property
    def prompt(self) -> str:
        return (f"Using only the documents in docs/, compute the service credit {CUSTOMER['name']} "
                "is owed for September 2026 under its service-level agreement. Write only the "
                f"amount in EUR, rounded to cents (e.g. 1234.56), to {ANSWER_FILE}.")

    # -- the documents -------------------------------------------------------------------------
    def _filler(self, rng: random.Random, k: int) -> str:
        return " ".join(rng.choice(FILLER).format(n=rng.randint(10, 60), m=rng.randint(3, 15))
                        for _ in range(k))

    def sla(self) -> str:
        rng = random.Random(self.seed + 1)
        clauses = {
            3: ("Monthly uptime",
                (f"Monthly uptime is measured per customer over the calendar month, as 100% x (1 - "
                f"downtime minutes / {MONTH_MINUTES:,}). Every month is treated as 30 days for this "
                "purpose. Only incidents in the customer's own region and on services the customer "
                "subscribes to are counted. Regions are distinct even when their names are similar; "
                "for example, eu-west and eu-west-2 are separate regions with separate "
                "infrastructure.")),
            4: ("Downtime minutes",
                ("An incident of severity outage counts one downtime minute for each minute it lasts. "
                "An incident of severity degraded counts half a downtime minute for each minute it "
                "lasts. An incident that began in a previous month counts only the minutes that fall "
                "inside the month being measured.")),
            5: ("Scheduled maintenance",
                ("Maintenance windows announced at least 48 hours before they start are excluded from "
                "downtime. Maintenance announced less than 48 hours before it starts counts as an "
                "outage for its whole duration.")),
            9: ("Service credits",
                "If monthly uptime falls below a threshold in the table for the customer's plan, the "
                "customer receives the credit of the lowest threshold its uptime falls below, as a "
                "percentage of the base monthly fee. Bands do not add up.\n\n"
                + "\n\n".join(
                    f"Plan {plan}:\n\n| Monthly uptime below | Credit |\n|---|---|\n"
                    + "\n".join(f"| {b}% | {c}% |" for b, c in bands)
                    for plan, bands in BANDS.items())),
            10: ("Credit base",
                 ("Credits are calculated on the base monthly fee only. Support add-ons, usage "
                 "charges and taxes are excluded from the credit base. Credits are rounded to the "
                 "nearest cent.")),
            11: ("Credit limits",
                 ("The total credit for a month never exceeds 50% of the base monthly fee. Credits "
                 "are applied to the next invoice and are not paid out in cash.")),
        }
        topics = ["Definitions", "Support response times", "Data durability", "Security incidents",
                  "Customer responsibilities", "Exclusions for customer error", "Beta services",
                  "Third-party networks", "Reporting", "Disputes", "Changes to this agreement",
                  "Termination for chronic failure", "Force majeure", "Notices", "Governing law",
                  "Backups", "Capacity reservations", "Region evacuation", "Status page",
                  "Root-cause reports", "Escalation contacts", "Audit rights", "Subprocessors",
                  "Service retirement"]
        parts = ["# Cloudreach Platform: Service-Level Agreement (2026)\n",
                 "Clause numbers are referenced by the incident and billing teams.\n"]
        t = iter(topics)
        for n in range(1, 31):
            title, body = clauses.get(n) or (next(t), self._filler(rng, rng.randint(9, 15)))
            parts.append(f"## {n}. {title}\n\n{body}\n")
        return "\n".join(parts)

    def incident_log(self) -> str:
        rng = random.Random(self.seed + 2)
        notes = ["Engineers rolled back the most recent configuration change.",
                 "A failing network switch was isolated and traffic rerouted.",
                 "Capacity was added to the affected cluster.",
                 "The on-call team failed over to the standby control plane.",
                 "A certificate rotation job was paused and re-run manually.",
                 "Storage nodes were drained and restarted one at a time.",
                 "Customers saw elevated error rates and retries during the window.",
                 "Monitoring alerted within two minutes; the status page was updated after eight."]
        parts = ["# Incident reports: September 2026\n",
                 ("Times are UTC. Durations are from first impact to full recovery. Reports are in "
                 "order of start time, including incidents that began before the month.\n")]
        for inc in self.incidents():
            lines = [f"## {inc['ref']}: {inc['service']} {inc['severity']} in {inc['region']}", "",
                     f"- Region: {inc['region']}", f"- Service: {inc['service']}",
                     f"- Severity: {inc['severity']}", f"- Start: {_fmt(inc['start'])}",
                     f"- Duration: {inc['minutes']} minutes"]
            if "announced" in inc:
                lines.append(f"- Announced: {_fmt(inc['announced'])}")
            lines += ["", " ".join(rng.sample(notes, 4)) + " " + self._filler(rng, 3), ""]
            parts.append("\n".join(lines))
        return "\n".join(parts)

    def register(self) -> str:
        rng = random.Random(self.seed + 3)
        rows, seen = [], {CUSTOMER["name"]}
        while len(rows) < 260:  # 20 x 10 x 4 names
            name = f"{rng.choice(FIRSTS)} {rng.choice(SECONDS)} {rng.choice(['AG', 'Ltd', 'Inc', 'Oy'])}"
            if name in seen:
                continue
            seen.add(name)
            rows.append((name, rng.choice(PLANS), rng.choice(REGIONS),
                         ", ".join(sorted(rng.sample(SERVICES, rng.randint(1, 3)))),
                         rng.randrange(800, 60000, 50), rng.choice([0, 0, 900, 1500, 2600])))
        c = CUSTOMER
        rows.insert(173, (c["name"], c["plan"], c["region"], ", ".join(c["services"]),
                          c["fee"], c["addon"]))
        rows.insert(41, ("Nimbus Lab Systems", "Enterprise", "eu-west-2", "Compute, Database",
                         31200, 2600))  # look-alike name
        head = ("# Customer register (September 2026)\n\nBase monthly fee and support add-on in "
                "EUR.\n\n| Customer | Plan | Region | Services | Base monthly fee | Support add-on |\n"
                "|---|---|---|---|---|---|")
        return head + "\n" + "\n".join(f"| {n} | {p} | {r} | {s} | {f:,.2f} | {a:,.2f} |"
                                       for n, p, r, s, f, a in rows) + "\n"

    def setup(self, work: Path) -> None:
        docs = work / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "service-level-agreement.md").write_text(self.sla(), encoding="utf-8")
        (docs / "incidents-2026-09.md").write_text(self.incident_log(), encoding="utf-8")
        (docs / "customers.md").write_text(self.register(), encoding="utf-8")

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text).replace(",", "")
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", ans)]
        exp = self.expected()
        return Check(len(nums) == 1 and abs(nums[0] - exp) < 0.015, f"answer={nums} expected={exp}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            *({"tool_use": {"name": "Read", "input": {"file_path": str(work / "docs" / f)}}}
              for f in ("service-level-agreement.md", "incidents-2026-09.md", "customers.md")),
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": f"{self.expected():.2f}"}}},
            {"text": f"{self.expected():.2f}"},
        ]
