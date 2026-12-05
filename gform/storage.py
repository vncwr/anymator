"""Unified SQL storage supporting local SQLite and Turso libSQL HTTP (/v2/pipeline) for Vercel."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

import httpx


def _default_sqlite_path() -> str:
    env_path = os.environ.get("GFORM_DB_PATH", "").strip()
    if env_path:
        return env_path
    if os.environ.get("VERCEL"):
        return "/tmp/gform_automator.db"
    return str(Path(__file__).resolve().parent.parent / "data" / "automator.db")


def _normalize_turso_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://") :]
    return url


def _encode_hrana_arg(val: Any) -> dict[str, Any]:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    return {"type": "text", "value": str(val)}


def _decode_hrana_cell(cell: dict[str, Any]) -> Any:
    ctype = cell.get("type")
    if ctype == "null":
        return None
    val = cell.get("value")
    if ctype == "integer" and val is not None:
        try:
            return int(val)
        except (TypeError, ValueError):
            return val
    if ctype == "float" and val is not None:
        try:
            return float(val)
        except (TypeError, ValueError):
            return val
    return val


class SQLStore:
    """Thread-safe SQL storage backend targeting Turso HTTP when configured, else SQLite."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self.turso_url = _normalize_turso_url(os.environ.get("TURSO_DATABASE_URL", ""))
        self.turso_token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
        self.sqlite_path = _default_sqlite_path()

    @property
    def backend_name(self) -> str:
        if self.turso_url and self.turso_token:
            return "turso"
        return "sqlite_ephemeral" if os.environ.get("VERCEL") else "sqlite"

    @property
    def is_ephemeral_vercel(self) -> bool:
        return bool(os.environ.get("VERCEL")) and self.backend_name != "turso"

    def _sqlite_conn(self) -> sqlite3.Connection:
        db_file = Path(self.sqlite_path)
        db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_file), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def execute_many(self, statements: list[tuple[str, tuple[Any, ...]]]) -> list[list[dict[str, Any]]]:
        """Execute one or more parameterized SQL statements and return list of row-dict lists."""
        if self.turso_url and self.turso_token:
            return self._execute_turso(statements)
        return self._execute_sqlite(statements)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return self.execute_many([(sql, params)])[0]

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.execute_many([(sql, params)])

    def _execute_sqlite(self, statements: list[tuple[str, tuple[Any, ...]]]) -> list[list[dict[str, Any]]]:
        with self._lock:
            conn = self._sqlite_conn()
            try:
                all_rows: list[list[dict[str, Any]]] = []
                with conn:
                    for sql, params in statements:
                        cur = conn.execute(sql, params)
                        if cur.description:
                            cols = [d[0] for d in cur.description]
                            rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                            all_rows.append(rows)
                        else:
                            all_rows.append([])
                return all_rows
            finally:
                conn.close()

    def _execute_turso(self, statements: list[tuple[str, tuple[Any, ...]]]) -> list[list[dict[str, Any]]]:
        pipeline_url = f"{self.turso_url}/v2/pipeline"
        requests_payload: list[dict[str, Any]] = []
        for sql, params in statements:
            requests_payload.append(
                {
                    "type": "execute",
                    "stmt": {
                        "sql": sql,
                        "args": [_encode_hrana_arg(p) for p in params],
                    },
                }
            )
        requests_payload.append({"type": "close"})

        headers = {
            "Authorization": f"Bearer {self.turso_token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(headers=headers, timeout=12.0) as client:
            resp = client.post(pipeline_url, json={"requests": requests_payload})
            if resp.status_code >= 400:
                raise RuntimeError(f"Turso HTTP {resp.status_code}: {resp.text[:240]}")
            data = resp.json()

        results = data.get("results") or []
        all_rows: list[list[dict[str, Any]]] = []
        for idx in range(len(statements)):
            item = results[idx] if idx < len(results) else {}
            if item.get("type") == "error":
                err = item.get("error", {}).get("message", "Turso SQL error")
                raise RuntimeError(f"Turso error: {err}")
            res_obj = item.get("response", {}).get("result", {})
            cols = [c.get("name", "") for c in res_obj.get("cols", [])]
            raw_rows = res_obj.get("rows", [])
            decoded_rows = [
                dict(zip(cols, [_decode_hrana_cell(cell) for cell in row]))
                for row in raw_rows
            ]
            all_rows.append(decoded_rows)
        return all_rows

    def ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
        stmts: list[tuple[str, tuple[Any, ...]]] = [
            (
                """
                CREATE TABLE IF NOT EXISTS access_keys (
                    key_id TEXT PRIMARY KEY,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    max_ips INTEGER NOT NULL DEFAULT 1,
                    bound_ips_json TEXT NOT NULL DEFAULT '[]',
                    max_runs INTEGER NOT NULL DEFAULT 0,
                    runs_used INTEGER NOT NULL DEFAULT 0,
                    requested_ip TEXT NOT NULL DEFAULT '',
                    requested_ua TEXT NOT NULL DEFAULT '',
                    last_ip TEXT NOT NULL DEFAULT '',
                    last_ua TEXT NOT NULL DEFAULT '',
                    admin_note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_used_at REAL
                )
                """,
                (),
            ),
            (
                """
                CREATE TABLE IF NOT EXISTS usage_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_id TEXT NOT NULL,
                    key_prefix TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    client_ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    target_url TEXT NOT NULL DEFAULT '',
                    requested_runs INTEGER NOT NULL DEFAULT 0,
                    succeeded_runs INTEGER NOT NULL DEFAULT 0,
                    failed_runs INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """,
                (),
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_logs(created_at DESC)",
                (),
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_usage_key ON usage_logs(key_id, created_at DESC)",
                (),
            ),
            (
                """
                CREATE TABLE IF NOT EXISTS presence (
                    visitor_id TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL DEFAULT '',
                    key_prefix TEXT NOT NULL DEFAULT '',
                    label TEXT NOT NULL DEFAULT '',
                    client_ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'idle',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL
                )
                """,
                (),
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_presence_seen ON presence(last_seen DESC)",
                (),
            ),
            (
                """
                CREATE TABLE IF NOT EXISTS presence_hourly (
                    hour_bucket INTEGER NOT NULL,
                    visitor_id TEXT NOT NULL,
                    PRIMARY KEY (hour_bucket, visitor_id)
                )
                """,
                (),
            ),
        ]
        self.execute_many(stmts)
        with self._lock:
            self._initialized = True
