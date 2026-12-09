"""Finite relational semantics for the authorized MIND aggregate view.

Unlike the legacy demo, candidates are not compared with a complete SQL string.
We independently recognize aggregates, grouping, conjunctive filters and order.
Equivalent accepted forms are normalized and bound only after those checks.
This is a small SQL language, not an equivalence prover for arbitrary SQL.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

VIEW = "analytics_v2.rec_daily"
COUNTS = {"impressions", "clicks"}
METRICS = COUNTS | {"ctr"}
DIMS = {"event_date", "category", "subcategory"}
FILTERS = {"split", "category", "subcategory"}
COLUMNS = DIMS | FILTERS | COUNTS
ALLOWED = {
    exp.Select, exp.Alias, exp.Column, exp.Identifier, exp.Table, exp.TableAlias,
    exp.From, exp.Where, exp.And, exp.GTE, exp.GT, exp.LT, exp.LTE, exp.EQ,
    exp.Between, exp.In, exp.Placeholder, exp.Sum, exp.Count, exp.Star,
    exp.Cast, exp.DataType, exp.Div, exp.Mul, exp.Nullif, exp.Literal,
    exp.Group, exp.Order, exp.Ordered, exp.Limit, exp.Paren,
}
NUMERIC_TYPES = {"DECIMAL", "DOUBLE", "FLOAT", "BIGDECIMAL"}


@dataclass(frozen=True)
class PolicyResult:
    ok: bool
    reason: str
    error_kind: str = ""
    repairable: bool = False
    sql: str | None = None
    params: dict[str, Any] = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)


def _fail(reason, kind="policy_violation", repairable=False):
    return PolicyResult(False, reason, kind, repairable)


def _date(value):
    if not isinstance(value, str):
        raise ValueError("日期必须为 ISO 字符串")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日期必须采用 YYYY-MM-DD")
    return parsed


def normalize_plan(plan: dict, catalog: dict | None = None) -> dict:
    if not isinstance(plan, dict):
        raise ValueError("分析计划必须为对象")
    metrics = plan.get("metrics")
    if not isinstance(metrics, list) or not metrics or any(x not in METRICS for x in metrics) or len(set(metrics)) != len(metrics):
        raise ValueError("metrics 仅支持不重复的 impressions、clicks、ctr")
    dims = plan.get("dimensions", [])
    if not isinstance(dims, list) or any(x not in DIMS for x in dims) or len(set(dims)) != len(dims):
        raise ValueError("分组仅支持 event_date、category、subcategory")
    if "category" in dims and "subcategory" in dims:
        raise ValueError("一次只支持类别或子类别维度，可与按日分组组合")
    dims = [d for d in ("event_date", "category", "subcategory") if d in dims]
    start, end = _date(plan.get("start_date")), _date(plan.get("end_date"))
    if start >= end:
        raise ValueError("日期采用开始包含、结束不包含的有效区间")
    filters = plan.get("filters", {})
    if not isinstance(filters, dict) or set(filters) - FILTERS:
        raise ValueError("筛选仅支持 split、category、subcategory")
    bound_filters = {}
    for key in sorted(FILTERS):
        values = filters.get(key, [])
        if not isinstance(values, list) or len(values) > 50 or any(not isinstance(v, str) or not v or len(v) > 100 for v in values):
            raise ValueError("筛选值必须为不超过50项的枚举数组")
        if len(set(values)) != len(values):
            raise ValueError("筛选值不得重复")
        allowed = {"train", "dev"} if key == "split" else None
        if catalog:
            items = catalog.get(key + "s", catalog.get(key, None))
            if items is None and key == "category":
                items = catalog.get("categories")
            if items is None and key == "subcategory":
                items = catalog.get("subcategories")
            if isinstance(items, list):
                allowed = {x.get("value", x.get("name")) if isinstance(x, dict) else x for x in items}
        if allowed is not None and not set(values) <= allowed:
            raise ValueError(f"{key} 包含授权目录中不存在的枚举")
        bound_filters[key] = sorted(values)
    order_by = plan.get("order_by") or ("event_date" if "event_date" in dims else metrics[0])
    if order_by not in metrics and not (order_by == "event_date" and order_by in dims):
        raise ValueError("排序仅支持请求指标或已分组的 event_date")
    order = plan.get("order", "asc" if order_by == "event_date" else "desc")
    if order not in {"asc", "desc"}:
        raise ValueError("排序方向仅支持 asc、desc")
    limit = plan.get("limit", 200)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("返回上限必须为1至200")
    return {"metrics": list(metrics), "start_date": start.isoformat(), "end_date": end.isoformat(),
            "dimensions": dims, "filters": bound_filters, "order_by": order_by, "order": order, "limit": limit}


def _unparen(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _numeric_cast(node):
    target = node.args.get("to")
    if not isinstance(target, exp.DataType) or target.expressions:
        return False
    return str(target.this).split(".")[-1] in NUMERIC_TYPES


def _signature(node):
    """Only algebraic identities within the supported aggregate expression set."""
    node = _unparen(node)
    if isinstance(node, exp.Cast) and _numeric_cast(node):
        inner = _signature(node.this)
        if inner and (inner[0] in {"sum", "ctr", "count", "number"} or inner[0] == "column" and inner[1] in COUNTS):
            return inner
        return None
    if isinstance(node, exp.Column):
        return ("column", node.name)
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            value = Decimal(node.this)
            return ("number", value) if value.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(node, exp.Sum):
        value = _signature(node.this)
        if value in {("column", "clicks"), ("column", "impressions")}:
            return ("sum", value[1])
    if isinstance(node, exp.Count):
        if isinstance(node.this, exp.Star) or _signature(node.this) == ("number", Decimal(1)):
            return ("count",)
    if isinstance(node, exp.Mul):
        left, right = _signature(node.this), _signature(node.expression)
        if left == ("number", Decimal(1)):
            return right
        if right == ("number", Decimal(1)):
            return left
    if isinstance(node, exp.Nullif):
        left, right = _signature(node.this), _signature(node.expression)
        if left == ("sum", "impressions") and right == ("number", Decimal(0)):
            return ("safe_denominator",)
    if isinstance(node, exp.Div):
        if _signature(node.this) == ("sum", "clicks") and _signature(node.expression) == ("safe_denominator",):
            return ("ctr",)
    return None


def _name(signature):
    if signature == ("ctr",):
        return "ctr"
    if signature == ("count",):
        return "source_rows"
    if signature and signature[0] in {"sum", "column"}:
        return signature[1]
    return None


def _flatten_and(node):
    node = _unparen(node)
    if isinstance(node, exp.And):
        return _flatten_and(node.this) + _flatten_and(node.expression)
    return [node]


def _bound_value(node, plan):
    node = _unparen(node)
    if isinstance(node, exp.Cast):
        target = node.args.get("to")
        if not isinstance(target, exp.DataType) or str(target.this).split(".")[-1] != "DATE":
            raise ValueError("筛选只允许 DATE 类型转换")
        return _bound_value(node.this, plan)
    if isinstance(node, exp.Literal):
        if not node.is_string:
            raise ValueError("筛选值必须为日期或枚举字符串")
        return node.this
    if isinstance(node, exp.Placeholder):
        if node.name in {"start_date", "end_date"}:
            return plan[node.name]
        for key, values in plan["filters"].items():
            for i, value in enumerate(values):
                if node.name == f"{key}_{i}":
                    return value
        raise ValueError("未知参数名称")
    raise ValueError("筛选值只能是已核验常量或已知命名参数")


def _filter_semantics(where, plan):
    if not where:
        raise ValueError("缺少日期筛选")
    lower, upper = None, None
    observed: dict[str, set] = {}
    for predicate in _flatten_and(where.this):
        predicate = _unparen(predicate)
        if isinstance(predicate, exp.Between):
            if not isinstance(predicate.this, exp.Column) or predicate.this.name != "event_date":
                raise ValueError("BETWEEN 仅用于业务日期")
            lo = _date(_bound_value(predicate.args["low"], plan))
            hi = _date(_bound_value(predicate.args["high"], plan)) + timedelta(days=1)
            lower, upper = max(lower, lo) if lower else lo, min(upper, hi) if upper else hi
            continue
        if isinstance(predicate, exp.In):
            if not isinstance(predicate.this, exp.Column) or predicate.this.name not in FILTERS:
                raise ValueError("IN 仅用于授权枚举筛选")
            key = predicate.this.name
            values = {_bound_value(v, plan) for v in predicate.expressions}
            if not values:
                raise ValueError("IN 枚举不得为空")
            observed[key] = observed[key] & values if key in observed else values
            continue
        if not isinstance(predicate, (exp.GTE, exp.GT, exp.LT, exp.LTE, exp.EQ)):
            raise ValueError("仅支持合取的日期与枚举筛选")
        left, right = _unparen(predicate.this), _unparen(predicate.expression)
        op = type(predicate)
        if isinstance(right, exp.Column) and not isinstance(left, exp.Column):
            left, right = right, left
            op = {exp.GTE: exp.LTE, exp.GT: exp.LT, exp.LT: exp.GT, exp.LTE: exp.GTE, exp.EQ: exp.EQ}[op]
        if not isinstance(left, exp.Column):
            raise ValueError("筛选左侧必须为授权字段")
        value = _bound_value(right, plan)
        if left.name == "event_date":
            value = _date(value)
            if op is exp.EQ:
                lo, hi = value, value + timedelta(days=1)
            elif op in {exp.GTE, exp.GT}:
                lo, hi = value + timedelta(days=op is exp.GT), None
            else:
                lo, hi = None, value + timedelta(days=op is exp.LTE)
            if lo:
                lower = max(lower, lo) if lower else lo
            if hi:
                upper = min(upper, hi) if upper else hi
        elif left.name in FILTERS and op is exp.EQ:
            values = {value}
            observed[left.name] = observed[left.name] & values if left.name in observed else values
        else:
            raise ValueError("枚举只允许等号或 IN；计数不得作为筛选")
    if lower != _date(plan["start_date"]) or upper != _date(plan["end_date"]):
        raise ValueError("SQL 日期窗口与分析计划不一致")
    expected = {k: set(v) for k, v in plan["filters"].items() if v}
    if observed != expected:
        raise ValueError("SQL 枚举筛选与分析计划不一致")


def _normalized_where(plan):
    parts = ["event_date >= :start_date", "event_date < :end_date"]
    params: dict[str, Any] = {"start_date": _date(plan["start_date"]), "end_date": _date(plan["end_date"])}
    for key in sorted(FILTERS):
        if plan["filters"][key]:
            slots = []
            for i, value in enumerate(plan["filters"][key]):
                name = f"{key}_{i}"
                slots.append(":" + name)
                params[name] = value
            parts.append(f"{key} IN ({', '.join(slots)})")
    where = sqlglot.parse_one("SELECT 1 WHERE " + " AND ".join(parts), read="postgres").args["where"]
    return where, params


def validate_sql(candidate: str, plan: dict, catalog: dict | None = None) -> PolicyResult:
    try:
        p = normalize_plan(plan, catalog)
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(str(exc), "invalid_plan")
    if not isinstance(candidate, str) or not candidate.strip():
        return _fail("候选 SQL 为空", "syntax_error", True)
    if len(candidate) > 16000:
        return _fail("SQL 超过长度预算")
    try:
        statements = sqlglot.parse(candidate, read="postgres")
    except (ParseError, TokenError, RecursionError):
        return _fail("SQL 语法无效，请依据授权字段更正单条 SELECT", "syntax_error", True)
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return _fail("只允许一条完整 SELECT")
    tree = normalize_identifiers(statements[0], dialect="postgres")
    for node in tree.walk():
        if type(node) not in ALLOWED:
            return _fail(f"查询结构不在授权语言范围：{type(node).__name__}")
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or tables[0].db != "analytics_v2" or tables[0].name != "rec_daily" or tables[0].catalog:
        return _fail("只允许 analytics_v2.rec_daily 授权视图")
    table = tables[0]
    if table.args.get("alias") and table.args["alias"].args.get("columns"):
        return _fail("不支持关系列重命名")
    alias = table.alias_or_name
    output_aliases = {projection.alias for projection in tree.expressions if projection.alias}
    for column in tree.find_all(exp.Column):
        if column.db or column.catalog or column.table and column.table not in {alias, "rec_daily"}:
            return _fail("列限定符不属于唯一授权关系")
        if column.name not in COLUMNS | output_aliases:
            return _fail("未知字段；授权字段为 event_date、split、category、subcategory、impressions、clicks", "unknown_column", True)
        # A single authorized relation makes qualifier removal unambiguous.
        column.set("table", None)
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            return _fail("星号仅允许用于 COUNT(*)")
    try:
        projections, aliases = {}, {}
        raw_names = []
        for item in tree.expressions:
            expression = item.this if isinstance(item, exp.Alias) else item
            signature = _signature(expression)
            name = _name(signature)
            if signature and signature[0] == "column" and name not in DIMS:
                name = None
            if not name or name in projections:
                raise ValueError("输出包含不支持或重复的维度/聚合表达式")
            if item.alias:
                if item.alias in COLUMNS and item.alias != name:
                    raise ValueError("输出别名不得遮蔽不同的授权字段")
                aliases[item.alias] = name
            projections[name] = expression.copy()
            raw_names.append(name)
        allowed_outputs = set(p["dimensions"]) | set(p["metrics"]) | {"source_rows"}
        if "ctr" in p["metrics"]:
            allowed_outputs |= COUNTS
        if not set(p["dimensions"]) | set(p["metrics"]) <= set(projections) or not set(projections) <= allowed_outputs:
            required=set(p["dimensions"])|set(p["metrics"])
            raise ValueError("SELECT缺少列="+str(sorted(required-set(projections)))+"，多余列="+str(sorted(set(projections)-allowed_outputs))+"；GROUP BY的维度也必须SELECT投影")

        def resolve(node):
            node = _unparen(node)
            if isinstance(node, exp.Literal) and not node.is_string:
                index = int(node.this)
                if 1 <= index <= len(raw_names):
                    return raw_names[index-1]
                raise ValueError("分组/排序位置越界")
            if isinstance(node, exp.Column):
                return aliases.get(node.name, node.name)
            return _name(_signature(node))

        group = tree.args.get("group")
        groups = [resolve(x) for x in group.expressions] if group else []
        if len(groups) != len(set(groups)) or set(groups) != set(p["dimensions"]):
            raise ValueError("GROUP BY 与分析计划维度不一致")
        _filter_semantics(tree.args.get("where"), p)
        order = tree.args.get("order")
        if order and order.expressions:
            primary = order.expressions[0]
            if resolve(primary.this) != p["order_by"] or bool(primary.args.get("desc")) != (p["order"] == "desc"):
                raise ValueError("主排序与分析计划不一致")
            for secondary in order.expressions[1:]:
                if resolve(secondary.this) not in p["dimensions"]:
                    raise ValueError("次排序仅支持已确认维度")
        elif p["dimensions"]:
            raise ValueError("分组查询缺少分析计划要求的排序")
        limit = tree.args.get("limit")
        if limit:
            value = limit.expression
            if not isinstance(value, exp.Literal) or value.is_string or int(value.this) not in {p["limit"], p["limit"]+1}:
                raise ValueError("SQL LIMIT 与分析计划不一致")
    except (ValueError, TypeError, OverflowError) as exc:
        return _fail(str(exc), "semantic_mismatch", True)
    # Retain accepted aggregate expressions; normalize labels/order/filter AST
    # only after independently proving their supported relational semantics.
    names = list(p["dimensions"]) + list(p["metrics"])
    if "ctr" in p["metrics"]:
        for key in ("impressions", "clicks"):
            if key not in names:
                names.append(key)
                if key not in projections:
                    projections[key] = exp.Sum(this=exp.column(key))
    if "source_rows" not in projections:
        projections["source_rows"] = exp.Count(this=exp.Star())
    names.append("source_rows")
    tree.set("expressions", [exp.alias_(projections[n], n, quoted=False) if n not in DIMS else exp.column(n) for n in names])
    table.set("alias", None)
    where, params = _normalized_where(p)
    tree.set("where", where)
    tree.set("group", exp.Group(expressions=[exp.column(d) for d in p["dimensions"]]) if p["dimensions"] else None)
    ordering = [exp.Ordered(this=exp.column(p["order_by"]), desc=p["order"] == "desc", nulls_first=False)]
    ordering += [exp.Ordered(this=exp.column(d), desc=False, nulls_first=False) for d in p["dimensions"] if d != p["order_by"]]
    tree.set("order", exp.Order(expressions=ordering))
    tree.set("limit", exp.Limit(expression=exp.Literal.number(p["limit"]+1)))
    return PolicyResult(True, "授权关系、聚合口径、日期、筛选、粒度和排序均与计划一致", sql=tree.sql(dialect="postgres", comments=False), params=params)
