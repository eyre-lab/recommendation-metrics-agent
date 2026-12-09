"""A deliberately small PostgreSQL SELECT language for confirmed metric requests.

The model's candidate is never executed directly. A candidate must first pass a
positive AST allowlist and match the metric specification's canonical AST. Only
then do we render the already verified canonical AST using driver placeholders.
This is intentionally stricter than a general purpose text-to-SQL agent.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


SCHEMA_VERSION = "rec_daily.v1"
AUTHORIZED_VIEW = "analytics.rec_daily"
VIEW_COLUMNS = frozenset({"event_date", "surface", "impressions", "clicks"})
OUTPUT_COLUMNS = frozenset({"ctr", "source_rows"})
MAX_CANDIDATE_CHARS = 12000
MAX_ROWS = 200

# Enumerated classes, rather than a blacklist of unsafe function names.
ALLOWED_NODES = frozenset(
    {
        exp.Select, exp.Alias, exp.Column, exp.Identifier, exp.Table, exp.From,
        exp.Where, exp.And, exp.GTE, exp.LT, exp.In, exp.Placeholder,
        exp.Sum, exp.Count, exp.Star, exp.Cast, exp.DataType, exp.Div,
        exp.Nullif, exp.Literal, exp.Group, exp.Order, exp.Ordered,
        exp.Limit, exp.Paren,
    }
)


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    reason: str
    error_kind: str = ""
    repairable: bool = False
    sql: str | None = None
    params: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate the closed metric contract before interpolating identifiers."""
    if not isinstance(spec, dict):
        raise ValueError("指标规格必须是对象")
    metric = spec.get("metric")
    if metric not in {"ctr", "impressions", "clicks"}:
        raise ValueError("仅支持 ctr、impressions、clicks")
    dates = []
    for key in ("start_date", "end_date"):
        value = spec.get(key)
        if not isinstance(value, str):
            raise ValueError("必须确认 ISO 日期起止范围")
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("日期必须采用 YYYY-MM-DD")
        dates.append(parsed)
    if dates[0] >= dates[1]:
        raise ValueError("end_date 必须晚于 start_date，采用半开区间")
    timezone = spec.get("timezone", "Asia/Shanghai")
    if timezone != "Asia/Shanghai":
        raise ValueError("仅支持 Asia/Shanghai 业务日")
    dimensions = spec.get("dimensions", [])
    if not isinstance(dimensions, list) or any(
        not isinstance(x, str) or x not in {"event_date", "surface"}
        for x in dimensions
    ) or len(dimensions) != len(set(dimensions)):
        raise ValueError("dimensions 仅支持 event_date、surface 且不得重复")
    dimensions = [x for x in ("event_date", "surface") if x in dimensions]
    grain = spec.get("grain", "day" if "event_date" in dimensions else "total")
    if grain not in {"total", "day"} or (grain == "day") != ("event_date" in dimensions):
        raise ValueError("grain 与日期分组不一致")
    surfaces = spec.get("surfaces")
    if surfaces is not None:
        if not isinstance(surfaces, list) or len(surfaces) > 20:
            raise ValueError("surfaces 必须为空值或不超过 20 个已确认场景")
        if any(not isinstance(x, str) or not x or len(x) > 100 for x in surfaces):
            raise ValueError("场景名称无效")
        if len(set(surfaces)) != len(surfaces):
            raise ValueError("场景不得重复")
        surfaces = surfaces or None
    order = spec.get("order", "desc")
    if order not in {"asc", "desc"}:
        raise ValueError("order 仅支持 asc、desc")
    limit = spec.get("limit", MAX_ROWS)
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError("limit 必须为 1 至 200 的整数")
    return {
        "metric": metric, "start_date": dates[0].isoformat(),
        "end_date": dates[1].isoformat(), "dimensions": dimensions,
        "grain": grain, "surfaces": surfaces, "timezone": timezone,
        "order": order, "limit": limit,
    }


def canonical_sql(spec: dict[str, Any]) -> str:
    """Return the supported query skeleton, with named value placeholders.

    COUNT(*) distinguishes no matching source rows from a real zero denominator.
    CTR additionally returns its exact numerator and denominator for inspection.
    One additional result row is requested as a truncation sentinel. The executor
    returns at most the requested limit and separately enforces execution time;
    LIMIT does not constrain the database's scan or aggregation work.
    """
    s = normalize_spec(spec)
    dimensions = s["dimensions"]
    projections = list(dimensions)
    if s["metric"] == "ctr":
        projections += [
            "SUM(impressions) AS impressions", "SUM(clicks) AS clicks",
            "SUM(clicks)::numeric / NULLIF(SUM(impressions), 0) AS ctr",
        ]
    else:
        projections.append(f"SUM({s['metric']}) AS {s['metric']}")
    projections.append("COUNT(*) AS source_rows")
    query = (
        "SELECT " + ", ".join(projections)
        + " FROM analytics.rec_daily"
        + " WHERE event_date >= :start_date AND event_date < :end_date"
    )
    if s["surfaces"]:
        slots = ", ".join(f":surface_{i}" for i in range(len(s["surfaces"])))
        query += f" AND surface IN ({slots})"
    if dimensions:
        query += " GROUP BY " + ", ".join(dimensions)
    if "event_date" in dimensions:
        ordering = [f"{x} ASC" for x in dimensions]
    else:
        ordering = [f"{s['metric']} {s['order'].upper()} NULLS LAST"]
        if "surface" in dimensions:
            ordering.append("surface ASC")
    query += " ORDER BY " + ", ".join(ordering)
    return query + f" LIMIT {s['limit'] + 1}"


def _deny(reason: str, kind: str = "policy_violation", repairable: bool = False) -> ValidationResult:
    return ValidationResult(False, reason, kind, repairable)


def _normalized(tree: exp.Expression) -> str:
    # Parentheses and comments do not change this closed query language. No
    # algebraic/optimizer rewriting is used: it could erase relevant differences.
    clean = tree.copy()
    for node in list(clean.find_all(exp.Paren)):
        node.replace(node.this)
    return clean.sql(dialect="postgres", normalize=True, comments=False)


def validate_sql(candidate: str, spec: dict[str, Any]) -> ValidationResult:
    """Validate model SQL and bind values solely from the confirmed spec.

    Unknown authorized-view column names and parser syntax failures are the only
    repairable failures. Policy violations and metric/time/grain changes stop.
    The final equality check also enforces projection aliases, numeric division,
    the exact half-open date window, grouping, ordering and maximum result limit.
    """
    try:
        s = normalize_spec(spec)
        expected = sqlglot.parse_one(canonical_sql(s), read="postgres")
    except (ValueError, TypeError, ParseError) as exc:
        return _deny(str(exc), "invalid_spec")
    if not isinstance(candidate, str) or not candidate.strip():
        return _deny("SQL 为空，请返回完整 SELECT", "syntax_error", True)
    if len(candidate) > MAX_CANDIDATE_CHARS:
        return _deny("SQL 超过长度预算")
    try:
        statements = sqlglot.parse(candidate, read="postgres")
    except (ParseError, TokenError, RecursionError):
        return _deny("SQL 语法无法解析；仅允许授权视图的完整 SELECT", "syntax_error", True)
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return _deny("只允许一个完整 SELECT 语句")
    tree = statements[0]
    nodes = list(tree.walk())
    unsupported = next((type(node).__name__ for node in nodes if type(node) not in ALLOWED_NODES), None)
    if unsupported:
        return _deny(f"查询结构不在允许范围：{unsupported}")
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or any(
        table.name != "rec_daily" or table.db != "analytics" or table.catalog
        for table in tables
    ):
        return _deny("仅授权显式限定的 analytics.rec_daily 视图")
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count) or star.parent.this is not star:
            return _deny("星号仅允许出现在 COUNT(*) 中")
    for column in tree.find_all(exp.Column):
        if column.table or column.db or column.catalog:
            return _deny("当前查询形状不支持列限定符或表别名")
        if column.name.lower() not in VIEW_COLUMNS | OUTPUT_COLUMNS:
            return _deny(
                "未知字段；授权字段为 event_date、surface、impressions、clicks，日期字段为 event_date",
                "unknown_column", True,
            )
    allowed_params = {"start_date", "end_date"} | {
        f"surface_{i}" for i in range(len(s["surfaces"] or []))
    }
    if any(p.name not in allowed_params for p in tree.find_all(exp.Placeholder)):
        return _deny("只允许规格定义的日期和场景参数")
    if _normalized(tree) != _normalized(expected):
        return _deny(
            "候选 SQL 与已确认的指标公式、日期、场景、分组、排序或输出字段不一致",
            "metric_mismatch",
        )
    params: dict[str, Any] = {
        "start_date": date.fromisoformat(s["start_date"]),
        "end_date": date.fromisoformat(s["end_date"]),
    }
    params.update({f"surface_{i}": x for i, x in enumerate(s["surfaces"] or [])})
    # Only this parsed canonical query crosses the executor interface. sqlglot's
    # PostgreSQL generator serializes named placeholders as psycopg %(name)s.
    return ValidationResult(
        True, "AST 与已确认规格一致", sql=expected.sql(dialect="postgres"), params=params,
    )
