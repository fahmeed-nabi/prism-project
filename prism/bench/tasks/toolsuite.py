"""A synthetic many-tool MCP server for the M1a experiments (plan §7.1 task 5).

100 tools across 10 business domains, each with a realistic multi-sentence description and a
parameter schema (~25K tokens of schemas in total), backed by deterministic data. Only two tools
matter for the many_tool task; the rest are the long tail that eager loading puts in every prompt.

Run: ``python -m prism.bench.tasks.toolsuite``
"""

from __future__ import annotations

import json
import random
from typing import Any

from prism.adapters.mcp_generic.jsonrpc import RPCError, serve_stdio

SEED = 1234
DOMAINS = {
    "crm": ("customer accounts, contacts and lifecycle", ["customers", "contacts", "accounts", "leads", "segments"]),
    "billing": ("invoices, payments, credit notes and dunning", ["invoices", "payments", "credit_notes", "subscriptions", "refunds"]),
    "inventory": ("stock levels, warehouses and reorder points", ["stock_levels", "warehouses", "reorders", "transfers", "lots"]),
    "shipping": ("shipments, carriers, labels and tracking", ["shipments", "carriers", "labels", "tracking_events", "returns"]),
    "hr": ("employees, payroll runs, leave and org structure", ["employees", "payroll_runs", "leave_requests", "departments", "reviews"]),
    "analytics": ("dashboards, metrics, funnels and cohorts", ["metrics", "dashboards", "funnels", "cohorts", "exports"]),
    "support": ("tickets, SLAs, macros and satisfaction", ["tickets", "slas", "macros", "csat_scores", "escalations"]),
    "marketing": ("campaigns, audiences, emails and attribution", ["campaigns", "audiences", "emails", "attributions", "promotions"]),
    "auth": ("users, roles, sessions and API keys", ["users", "roles", "sessions", "api_keys", "audit_logs"]),
    "catalog": ("products, prices, categories and bundles", ["products", "prices", "categories", "bundles", "variants"]),
}
VERBS = [("list", "List {noun} with optional filters and pagination"),
         ("get", "Fetch a single record from {noun} by its identifier")]
TARGET_CUSTOMER = "Acme Robotics GmbH"


def _schema(rng: random.Random, domain: str, noun: str, verb: str) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if verb == "get":
        props["id"] = {"type": "string", "description": f"Identifier of the {noun[:-1]} record"}
    else:
        props["limit"] = {"type": "integer", "description": "Maximum number of records to return (1-500)"}
        props["cursor"] = {"type": "string", "description": "Opaque pagination cursor from a previous call"}
        for extra in rng.sample(["status", "created_after", "created_before", "owner_id", "region",
                                 "tag", "sort", "include_archived", "currency", "query"], 3):
            props[extra] = {"type": "string", "description": f"Filter {noun} by {extra.replace('_', ' ')}"}
    return {"type": "object", "properties": props, "required": ["id"] if verb == "get" else []}


def build_tools() -> list[dict[str, Any]]:
    rng = random.Random(SEED)
    tools = []
    for domain, (about, nouns) in DOMAINS.items():
        for noun in nouns:
            for verb, tmpl in VERBS:
                desc = (f"{tmpl.format(noun=noun.replace('_', ' '))} in the {domain} system "
                        f"({about}). Results are JSON objects; timestamps are ISO-8601 UTC and "
                        f"monetary amounts are decimal strings in the record's currency. "
                        f"Requires the {domain}:read scope.")
                tools.append({"name": f"{domain}_{verb}_{noun}", "description": desc,
                              "inputSchema": _schema(rng, domain, noun, verb)})
    # The two tools the task actually needs get precise parameters.
    for t in tools:
        if t["name"] == "crm_list_customers":
            t["inputSchema"]["properties"]["name_contains"] = {
                "type": "string", "description": "Case-insensitive substring match on the customer's legal name"}
        if t["name"] == "billing_list_invoices":
            t["inputSchema"]["properties"]["customer_id"] = {
                "type": "string", "description": "Only invoices billed to this customer id"}
            t["inputSchema"]["properties"]["status"] = {
                "type": "string", "description": "One of: paid, unpaid, void"}
    return tools


def build_data() -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(SEED + 1)
    names = [f"{rng.choice(['Nordic', 'Blue', 'Acme', 'Vertex', 'Delta', 'Orion'])} "
             f"{rng.choice(['Robotics', 'Foods', 'Logistics', 'Labs', 'Textiles'])} "
             f"{rng.choice(['GmbH', 'Inc', 'Ltd', 'SA', 'AB'])}" for _ in range(200)]
    # Exactly one target; random collisions become a near-miss distractor ("... AG").
    names = [n.replace("GmbH", "AG") if n == TARGET_CUSTOMER else n for n in names]
    names[57] = TARGET_CUSTOMER
    names[58] = "Acme Robotics AG"
    customers = [{"id": f"cus_{i:04d}", "name": n, "region": rng.choice(["EU", "US", "APAC"])}
                 for i, n in enumerate(names)]
    invoices = [{"id": f"inv_{i:05d}", "customer_id": f"cus_{rng.randrange(200):04d}",
                 "amount": f"{rng.uniform(50, 5000):.2f}", "currency": "EUR",
                 "status": rng.choice(["paid", "paid", "unpaid", "void"])} for i in range(3000)]
    return {"customers": customers, "invoices": invoices}


def expected_answer() -> float:
    data = build_data()
    cid = next(c["id"] for c in data["customers"] if c["name"] == TARGET_CUSTOMER)
    return round(sum(float(i["amount"]) for i in data["invoices"]
                     if i["customer_id"] == cid and i["status"] == "unpaid"), 2)


def call_tool(name: str, args: dict[str, Any], data: dict[str, list[dict[str, Any]]]) -> Any:
    if name == "crm_list_customers":
        q = str(args.get("name_contains", "")).lower()
        return [c for c in data["customers"] if q in c["name"].lower()][: int(args.get("limit", 50))]
    if name == "billing_list_invoices":
        rows = [i for i in data["invoices"]
                if (not args.get("customer_id") or i["customer_id"] == args["customer_id"])
                and (not args.get("status") or i["status"] == args["status"])]
        return rows[: int(args.get("limit", 500))]
    domain, verb, noun = name.split("_", 2)
    rng = random.Random(name + json.dumps(args, sort_keys=True))
    if verb == "get":
        return {"id": args.get("id", "x"), "domain": domain, "kind": noun, "status": "active"}
    return [{"id": f"{noun[:3]}_{rng.randrange(10**5):05d}", "domain": domain, "status": "active"}
            for _ in range(5)]


def main() -> None:
    tools = build_tools()
    names = {t["name"] for t in tools}
    data = build_data()

    def handler(method: str, params: dict[str, Any]) -> Any:
        if method == "tools/list":
            return {"tools": tools}
        if method == "tools/call":
            name = params.get("name", "")
            if name not in names:
                raise RPCError(-32602, f"unknown tool {name}")
            out = call_tool(name, params.get("arguments") or {}, data)
            return {"content": [{"type": "text", "text": json.dumps(out)}], "isError": False}
        raise RPCError(-32601, f"method not found: {method}")

    serve_stdio(handler, {"name": "toolsuite", "version": "0.1.0"})


if __name__ == "__main__":
    main()
