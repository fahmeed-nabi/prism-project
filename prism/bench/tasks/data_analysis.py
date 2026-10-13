"""Structured data analysis: compute a filtered aggregate over a large nested JSON file."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

REGIONS = ["EU-West", "EU-North", "US-East", "US-West", "APAC"]
STATUSES = ["delivered", "delivered", "delivered", "refunded", "cancelled", "in_transit"]


class DataAnalysis(Task):
    id = "data_analysis"
    kind = "data"

    def __init__(self, n_orders: int = 2500, seed: int = 1234):
        self.n = n_orders
        self.seed = seed

    @property
    def prompt(self) -> str:
        return ("data/orders.json holds this year's orders. What is the total revenue "
                "(sum of quantity x unit_price over all line items) of orders shipped to region "
                "EU-West, placed in Q2 2026 (April 1 - June 30 inclusive), whose status is "
                f"'delivered'? Write only the number, rounded to 2 decimals, to {ANSWER_FILE}.")

    def _orders(self) -> list[dict]:
        rng = random.Random(self.seed)
        orders = []
        for i in range(self.n):
            month = rng.randrange(1, 13)
            day = rng.randrange(1, 29)
            items = [{"sku": f"SKU-{rng.randrange(10**5):05d}", "quantity": rng.randrange(1, 6),
                      "unit_price": round(rng.uniform(2, 300), 2)} for _ in range(rng.randrange(1, 5))]
            orders.append({"order_id": f"o-{i:06d}", "placed_at": f"2026-{month:02d}-{day:02d}T10:00:00Z",
                           "status": rng.choice(STATUSES),
                           "shipping": {"region": rng.choice(REGIONS), "carrier": rng.choice(["dhl", "ups", "fedex"])},
                           "customer": {"id": f"c-{rng.randrange(10**4):04d}", "tier": rng.choice(["gold", "std"])},
                           "items": items})
        return orders

    def setup(self, work: Path) -> None:
        (work / "data").mkdir(parents=True, exist_ok=True)
        (work / "data" / "orders.json").write_text(json.dumps(self._orders(), indent=1), encoding="utf-8")

    @property
    def key(self) -> float:
        total = 0.0
        for o in self._orders():
            m = int(o["placed_at"][5:7])
            if o["shipping"]["region"] == "EU-West" and 4 <= m <= 6 and o["status"] == "delivered":
                total += sum(it["quantity"] * it["unit_price"] for it in o["items"])
        return round(total, 2)

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text).replace(",", "")
        nums = re.findall(r"-?\d+(?:\.\d+)?", ans)
        ok = bool(nums) and abs(float(nums[0]) - self.key) < 0.011
        return Check(ok, f"answer={nums[:1]} expected={self.key}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            {"tool_use": {"name": "Read", "input": {"file_path": str(work / "data" / "orders.json")}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": f"{self.key:.2f}"}}},
            {"text": f"{self.key:.2f}"},
        ]
