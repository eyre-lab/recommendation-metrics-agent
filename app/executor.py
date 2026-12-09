"""PostgreSQL reader boundary. SQL must first pass app.validator validation."""
from __future__ import annotations

import json
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]


def json_value(value: Any):
    if isinstance(value, Decimal):
        # PostgreSQL SUM(bigint) returns numeric/Decimal. Preserve integer
        # counts exactly, including values above IEEE-754's 2**53 boundary.
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


class Executor:
    def __init__(self, config_path=None, *, fixture=False, max_rows=200, max_bytes=100000, timeout_ms=3000):
        self.config_path = Path(config_path) if config_path else ROOT / "db.local.json"
        self.config = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        self.connection = dict(self.config["fixture_reader" if fixture else "reader"])
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.timeout_ms = timeout_ms

    def execute(self, sql: str, params=None):
        begin = time.perf_counter()
        try:
            # Every call obtains a new connection and transaction. Never reuse failed state.
            with psycopg.connect(**self.connection, connect_timeout=5, row_factory=dict_row) as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute("SET TRANSACTION READ ONLY")
                        cur.execute("SET LOCAL search_path = pg_catalog")
                        cur.execute("SELECT set_config('statement_timeout', %s, true)", (str(self.timeout_ms),))
                        cur.execute("SET LOCAL lock_timeout = '1000ms'")
                        # A named/server cursor fetches at most max_rows+1 rows; aggregate work
                        # is bounded separately by statement_timeout, not by the result limit.
                    with conn.cursor(name="metric_rows") as cur:
                        cur.execute(sql, params)
                        fetched = cur.fetchmany(self.max_rows + 1)
                        columns = [c.name for c in cur.description] if cur.description else []
                        truncated = len(fetched) > self.max_rows
                        rows, used = [], 2
                        for row in fetched[:self.max_rows]:
                            converted = {k: json_value(v) for k, v in row.items()}
                            size = len(json.dumps(converted, ensure_ascii=False).encode("utf-8")) + 2
                            if used + size > self.max_bytes:
                                truncated = True
                                break
                            rows.append(converted)
                            used += size
                return {"status": "ok", "columns": columns, "rows": rows, "row_count": len(rows),
                        "truncated": truncated, "duration_ms": round((time.perf_counter() - begin) * 1000, 3)}
        except psycopg.Error as exc:
            code = exc.sqlstate or "connection"
            kinds = {"57014": "timeout", "42501": "permission_denied", "25006": "read_only",
                     "42703": "unknown_column", "42601": "syntax_error", "55P03": "lock_timeout"}
            kind = kinds.get(code, "database_unavailable" if code == "connection" else "database_error")
            messages = {
                "timeout": "查询超过执行时间预算，已停止。",
                "permission_denied": "查询超出数据库授权范围，已停止。",
                "read_only": "只读事务拒绝写入操作。",
                "unknown_column": "仅可使用 event_date、surface、impressions、clicks 授权字段。",
                "syntax_error": "PostgreSQL 查询语法无效；仅支持授权视图的单条 SELECT。",
                "lock_timeout": "等待数据库锁超过预算，已停止。",
            }
            # Return sanitized classified messages, never the underlying server error detail.
            return {"status": "error", "error_kind": kind, "sqlstate": code,
                    "repairable": kind in {"unknown_column", "syntax_error"},
                    "message": messages.get(kind, "数据库暂不可用或执行失败。"),
                    "duration_ms": round((time.perf_counter() - begin) * 1000, 3)}

    def health(self):
        return self.execute("SELECT current_user AS role, current_setting('transaction_read_only') AS read_only, COUNT(*) AS aggregate_rows FROM analytics.rec_daily")
