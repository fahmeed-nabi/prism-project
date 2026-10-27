"""Shared state (plan §5.1): artifact store, result cache, residency ledger, event log, request log.

One SQLite file per experiment directory. The gateway (threads) and per-call hook processes write
to it concurrently, so it runs in WAL mode with a generous busy timeout and one connection per
thread.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from prism.core.text import estimate_tokens

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, created REAL, config TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    ref TEXT PRIMARY KEY, run_id TEXT, module TEXT, source TEXT, content TEXT,
    tokens INTEGER, created REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, kind TEXT, module TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, kind);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, role TEXT, model TEXT,
    path TEXT, status INTEGER, latency_ms REAL, ttft_ms REAL,
    input_tokens INTEGER, cache_write_5m INTEGER, cache_write_1h INTEGER, cache_read INTEGER,
    output_tokens INTEGER, cost_usd REAL, est_tokens_in INTEGER, est_tokens_out INTEGER,
    stop_reason TEXT, modules TEXT
);
CREATE INDEX IF NOT EXISTS requests_run ON requests(run_id);
CREATE TABLE IF NOT EXISTS result_cache (
    key TEXT PRIMARY KEY, run_id TEXT, tool TEXT, args TEXT, state TEXT, output TEXT,
    call_id TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS ledger (
    run_id TEXT, ns TEXT, key TEXT, value TEXT, seq INTEGER, PRIMARY KEY (run_id, ns, key)
);
"""


def make_ref(*parts: str) -> str:
    """Deterministic artifact reference: same inputs -> same ref (keeps rewrites byte-stable)."""
    return "ref_" + hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:10]


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # -- runs -------------------------------------------------------------------------------
    def register_run(self, run_id: str, config: dict | None = None, meta: dict | None = None) -> None:
        self._conn().execute(
            "INSERT OR REPLACE INTO runs VALUES (?,?,?,?)",
            (run_id, time.time(), json.dumps(config or {}), json.dumps(meta or {})),
        )

    def run_info(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn().execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        return {"run_id": row["run_id"], "created": row["created"],
                "config": json.loads(row["config"]), "meta": json.loads(row["meta"])}

    # -- artifacts --------------------------------------------------------------------------
    def put_artifact(self, ref: str, run_id: str, module: str, source: str, content: str) -> str:
        self._conn().execute(
            "INSERT OR IGNORE INTO artifacts VALUES (?,?,?,?,?,?,?)",
            (ref, run_id, module, source, content, estimate_tokens(content), time.time()),
        )
        return ref

    def get_artifact(self, ref: str) -> dict[str, Any] | None:
        row = self._conn().execute("SELECT * FROM artifacts WHERE ref=?", (ref,)).fetchone()
        return dict(row) if row else None

    def artifacts_for_source(self, run_id: str, source: str) -> list[dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM artifacts WHERE run_id=? AND source=?", (run_id, source)
        ).fetchall()
        return [dict(r) for r in rows]

    # -- events -----------------------------------------------------------------------------
    def log_event(self, run_id: str, kind: str, module: str = "", **data: Any) -> None:
        self._conn().execute(
            "INSERT INTO events (run_id, ts, kind, module, data) VALUES (?,?,?,?,?)",
            (run_id, time.time(), kind, module, json.dumps(data, default=str)),
        )

    def events(self, run_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM events WHERE run_id=?"
        args: tuple = (run_id,)
        if kind:
            q += " AND kind=?"
            args += (kind,)
        rows = self._conn().execute(q + " ORDER BY id", args).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def update_event(self, event_id: int, data: dict[str, Any]) -> None:
        """Replace an event's data (backfilling fields that were not logged at the time)."""
        self._conn().execute("UPDATE events SET data=? WHERE id=?",
                             (json.dumps(data, default=str), event_id))

    def last_event(self, kind: str) -> dict[str, Any] | None:
        """Most recent event of a kind across all runs (e.g. the latest rate-limit headers)."""
        row = self._conn().execute(
            "SELECT * FROM events WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
        return {**dict(row), "data": json.loads(row["data"])} if row else None

    # -- requests (gateway telemetry) -------------------------------------------------------
    def log_request(self, run_id: str, **f: Any) -> None:
        cols = ["ts", "role", "model", "path", "status", "latency_ms", "ttft_ms", "input_tokens",
                "cache_write_5m", "cache_write_1h", "cache_read", "output_tokens", "cost_usd",
                "est_tokens_in", "est_tokens_out", "stop_reason", "modules"]
        f.setdefault("ts", time.time())
        if isinstance(f.get("modules"), (list, dict)):
            f["modules"] = json.dumps(f["modules"])
        self._conn().execute(
            f"INSERT INTO requests (run_id, {', '.join(cols)}) VALUES (?{', ?' * len(cols)})",
            (run_id, *[f.get(c) for c in cols]),
        )

    def requests(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM requests WHERE run_id=? ORDER BY id", (run_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # -- result cache (M5) ------------------------------------------------------------------
    def cache_get(self, key: str) -> dict[str, Any] | None:
        row = self._conn().execute("SELECT * FROM result_cache WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def cache_put(self, key: str, run_id: str, tool: str, args: dict, state: str, output: str,
                  call_id: str) -> None:
        self._conn().execute(
            "INSERT OR REPLACE INTO result_cache VALUES (?,?,?,?,?,?,?,?)",
            (key, run_id, tool, json.dumps(args, sort_keys=True), state, output, call_id, time.time()),
        )

    # -- residency ledger -------------------------------------------------------------------
    def ledger_put(self, run_id: str, ns: str, key: str, value: Any) -> None:
        c = self._conn()
        seq = c.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM ledger WHERE run_id=? AND ns=?", (run_id, ns)
        ).fetchone()[0]
        c.execute(
            "INSERT OR IGNORE INTO ledger VALUES (?,?,?,?,?)",
            (run_id, ns, key, json.dumps(value), seq),
        )

    def ledger_get(self, run_id: str, ns: str, key: str) -> Any:
        row = self._conn().execute(
            "SELECT value FROM ledger WHERE run_id=? AND ns=? AND key=?", (run_id, ns, key)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def ledger_all(self, run_id: str, ns: str) -> dict[str, Any]:
        rows = self._conn().execute(
            "SELECT key, value FROM ledger WHERE run_id=? AND ns=? ORDER BY seq", (run_id, ns)
        ).fetchall()
        return {r[0]: json.loads(r[1]) for r in rows}
