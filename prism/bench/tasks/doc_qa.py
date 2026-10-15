"""Document QA: price one shipment from a long tariff handbook (pilot finding F14).

A ~150KB handbook (about 40K tokens) states the rules in prose spread over numbered sections that
refer to each other by number, not by repeated keywords. Pricing the shipment needs:
  - the customer's account code (Appendix B, a 300-row registry)
  - what the code means, including a migration rule that lowers the tier (section 12)
  - the ground rate table, not the air table next to it (section 31)
  - the volume discount and the tier it excludes (section 52)
  - the peak-season surcharge (section 47), whose period is defined elsewhere (section 9)
Neighbouring sections hold look-alike rules for air freight, other zones and loyalty programs,
so ``grep`` finds candidates but the agent has to read the surrounding text to choose.
The answer is a checkable number.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

TIERS = ["Platinum", "Gold", "Silver", "Bronze"]  # best -> worst
CODES = {"PX": "Platinum", "GL": "Gold", "SV": "Silver", "BZ": "Bronze"}
ZONES = list("ABCDEFGH")
TOPICS = ["packaging standards", "claims handling", "hazardous goods", "customs documentation",
          "pallet dimensions", "delivery windows", "proof of delivery", "insurance cover",
          "temperature control", "returns processing", "dock scheduling", "invoicing cycles",
          "credit terms", "data retention", "driver conduct", "load securing", "liability limits",
          "address corrections", "redelivery attempts", "weekend service", "oversize freight",
          "cross-docking", "warehouse access", "label formats", "carrier substitution"]
FILLER = [
    ("Shipments must be presented in a condition suitable for carriage, and the carrier may refuse "
    "any consignment that does not meet the requirements of this section."),
    ("Where this handbook and a signed service agreement conflict, the service agreement prevails "
    "only for the clauses it names explicitly."),
    "Requests under this section are acknowledged within {n} business days and resolved within {m}.",
    ("The operations desk records each exception with its reference number, the depot code and the "
    "time the exception was raised."),
    ("Charges described in this section are invoiced separately and are not subject to discounts "
    "defined elsewhere in this handbook."),
    ("A revised version of this procedure takes effect on the first day of the quarter after it is "
    "published, and earlier versions remain valid for shipments booked before that date."),
    ("Depots may apply stricter local rules, which are posted at the dock and take precedence for "
    "handling but never for pricing."),
    ("Failure to follow this section may delay the shipment by up to {n} days; the carrier does not "
    "compensate delays caused by incomplete information from the shipper."),
]


class DocQA(Task):
    id = "doc_qa"
    kind = "doc"
    CUSTOMER_ROW = 211

    def __init__(self, seed: int = 1234):
        self.seed = seed

    # -- the world -----------------------------------------------------------------------------
    def _world(self) -> dict:
        rng = random.Random(self.seed)
        ground = {t: {z: round(0.42 + 0.11 * i + 0.07 * j + rng.random() * 0.05, 3)
                      for j, z in enumerate(ZONES)} for i, t in enumerate(TIERS)}
        air = {t: {z: round(r * 3.4 + rng.random() * 0.2, 3) for z, r in zones.items()}
               for t, zones in ground.items()}
        firsts = ["Orbital", "Harbor", "Summit", "Cobalt", "Pioneer", "Granite", "Lumen", "Atlas",
                  "Beacon", "Cedar", "Delta", "Ember", "Falcon", "Juniper", "Keystone", "Northwind"]
        seconds = ["Freight", "Foods", "Textiles", "Robotics", "Pharma", "Furniture", "Paper",
                   "Ceramics", "Outfitters", "Instruments", "Plastics", "Beverages"]
        suffixes = ["GmbH", "Ltd", "Inc", "SA", "AB", "BV"]
        rows, seen = [], set()
        while len(rows) < 300:  # 16 x 12 x 6 names; none resembles the target customer
            name = f"{rng.choice(firsts)} {rng.choice(seconds)} {rng.choice(suffixes)}"
            if name in seen or name.startswith("Orbital Freight"):
                continue
            seen.add(name)
            code = rng.choice(list(CODES)) + f"{rng.randint(1, 9)}" + rng.choice(["", "", "", "M"])
            rows.append((name, f"AC-{rng.randint(10000, 99999)}", code))
        rows[self.CUSTOMER_ROW] = ("Orbital Freight", "AC-48213", "GL7M")  # Gold, migrated
        return {"ground": ground, "air": air, "rows": rows}

    @property
    def question(self) -> dict:
        return {"customer": "Orbital Freight", "kg": 1240, "zone": "F", "month": "December",
                "mode": "ground"}

    def expected(self) -> float:
        w, q = self._world(), self.question
        code = next(c for n, _, c in w["rows"] if n == q["customer"])
        tier = CODES[code[:2]]
        if code.endswith("M"):  # section 12: migrated accounts bill one tier lower
            tier = TIERS[min(TIERS.index(tier) + 1, len(TIERS) - 1)]
        base = q["kg"] * w["ground"][tier][q["zone"]]
        if q["kg"] > 1000 and tier != "Bronze":  # section 52
            base *= 0.93
        if q["month"] in ("November", "December"):  # sections 9 and 47
            base *= 1.18
        return round(base, 2)

    @property
    def prompt(self) -> str:
        q = self.question
        return (f"Using only handbook/tariff-handbook.md, compute what {q['customer']} is charged "
                f"for a {q['mode']} shipment of {q['kg']:,} kg to Zone {q['zone']}, booked and "
                f"shipped in {q['month']} 2026. Apply every rule in the handbook that affects "
                f"this shipment. Write only the amount in EUR, rounded to cents (e.g. 1234.56), "
                f"to {ANSWER_FILE}.")

    # -- the handbook --------------------------------------------------------------------------
    def _filler(self, rng: random.Random, topic: str, n: int) -> str:
        sents = [rng.choice(FILLER).format(n=rng.randint(2, 9), m=rng.randint(10, 30))
                 for _ in range(n)]
        return f"This section sets out the rules for {topic}. " + " ".join(sents)

    def _table(self, rates: dict) -> str:
        head = "| Tier | " + " | ".join(f"Zone {z}" for z in ZONES) + " |"
        sep = "|---|" + "---|" * len(ZONES)
        rows = [f"| {t} | " + " | ".join(f"{r:.3f}" for r in rates[t].values()) + " |" for t in TIERS]
        return "\n".join([head, sep, *rows])

    def handbook(self) -> str:
        w = self._world()
        rng = random.Random(self.seed + 7)
        special = {
            9: ("Seasons and calendars",
                ("For the purposes of every surcharge in this handbook, the peak period is the "
                "months of November and December. In Zones G and H only, the first fifteen days "
                "of January also belong to the peak period. Public holidays do not extend it.")),
            12: ("Account codes",
                 ("Every account carries a code of two letters, a digit and an optional suffix. "
                 "The letters give the contract tier: PX is Platinum, GL is Gold, SV is Silver and "
                 "BZ is Bronze. The digit is the account's region and has no effect on price. "
                 "Accounts migrated from the legacy billing platform carry the suffix M; until "
                 "their contracts are re-signed, they are billed at the tier one level below the "
                 "tier their letters indicate (a Bronze account cannot go lower).")),
            30: ("Air freight rates",
                 "Air shipments are charged per kilogram at the rates below, in EUR, by tier and "
                 "destination zone. These rates apply to air freight only.\n\n"
                 + self._table(w["air"])),
            31: ("Ground freight rates",
                 "Ground shipments are charged per kilogram at the rates below, in EUR, by tier and "
                 "destination zone. The product of weight and rate is the base charge.\n\n"
                 + self._table(w["ground"])),
            46: ("Fuel surcharge",
                 ("A fuel surcharge of 9% of the base charge applies to air shipments. Ground "
                 "shipments are exempt from the fuel surcharge.")),
            47: ("Peak-season surcharge",
                 ("Ground shipments shipped during the peak period (see section 9) carry a surcharge "
                 "of 18% of the base charge, after any volume discount. Air shipments in the peak "
                 "period carry 25% instead.")),
            51: ("Loyalty programme",
                 ("Accounts with ten or more years of continuous service receive a 4% loyalty credit "
                 "on their annual statement. The credit is never applied to individual shipments.")),
            52: ("Volume discount",
                 ("A single ground shipment above 1,000 kg receives a 7% discount on its base "
                 "charge, applied before any surcharge. Bronze-tier accounts are not eligible. "
                 "The discount does not combine with promotional rates.")),
            53: ("Promotional rates",
                 ("Promotional rates are offered only by written quotation and are marked PROMO on "
                 "the booking. No promotion is active for bookings made in 2026.")),
        }
        parts = ["# Meridian Logistics: Tariff and Operations Handbook (2026 edition)\n",
                 "Section numbers are stable across editions; cross-references use them.\n"]
        topics = iter(rng.sample(TOPICS * 3, len(TOPICS) * 3))
        for n in range(1, 61):
            if n in special:
                title, body = special[n]
            else:
                topic = next(topics)
                title, body = topic.capitalize(), self._filler(rng, topic, rng.randint(14, 24))
            parts.append(f"## {n}. {title}\n\n{body}\n")
        parts.append("## Appendix B. Account registry\n\n| Customer | Account | Code |\n|---|---|---|")
        parts += [f"| {n} | {a} | {c} |" for n, a, c in w["rows"]]
        return "\n".join(parts) + "\n"

    def setup(self, work: Path) -> None:
        (work / "handbook").mkdir(parents=True, exist_ok=True)
        (work / "handbook" / "tariff-handbook.md").write_text(self.handbook(), encoding="utf-8")

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text).replace(",", "")
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", ans)]
        exp = self.expected()
        ok = len(nums) == 1 and abs(nums[0] - exp) < 0.015
        return Check(ok, f"answer={nums} expected={exp}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        path = str(work / "handbook" / "tariff-handbook.md")
        return [
            {"tool_use": {"name": "Read", "input": {"file_path": path}}},
            {"tool_use": {"name": "Grep", "input": {"pattern": "Orbital Freight", "path": path,
                                                    "output_mode": "content"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": f"{self.expected():.2f}"}}},
            {"text": f"{self.expected():.2f}"},
        ]
