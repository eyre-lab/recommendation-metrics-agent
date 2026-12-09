from datetime import date

import pytest

from insight_agent.policy import validate_sql


@pytest.fixture
def plan():
    return {"metrics":["ctr"], "start_date":"2019-11-11", "end_date":"2019-11-16",
            "dimensions":["category"], "filters":{"split":["train"],"category":[],"subcategory":[]},
            "order_by":"ctr", "order":"desc", "limit":20}


def query(expression="SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)"):
    return f"SELECT category, {expression} AS ctr FROM analytics_v2.rec_daily WHERE event_date >= :start_date AND event_date < :end_date AND split = :split_0 GROUP BY category ORDER BY ctr DESC LIMIT 20"


@pytest.mark.parametrize("expression", [
    "SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)",
    "CAST(SUM(clicks) AS DECIMAL) / NULLIF(SUM(impressions),0)",
    "SUM(CAST(clicks AS numeric)) / NULLIF(SUM(impressions),0)",
    "1.0 * SUM(clicks) / NULLIF(SUM(impressions),0)",
    "SUM(clicks) * 1.000 / NULLIF(SUM(impressions),0)",
    "CAST(SUM(clicks) / NULLIF(SUM(impressions),0) AS double precision)",
])
def test_equivalent_numeric_aggregate_expressions_are_accepted(plan, expression):
    check = validate_sql(query(expression), plan)
    assert check.ok, check.reason
    assert "COUNT(*) AS source_rows" in check.sql
    assert "LIMIT 21" in check.sql
    assert "%(start_date)s" in check.sql


def test_alias_projection_order_filter_order_and_literal_dates_are_semantically_bound(plan):
    sql = """SELECT CAST(SUM(r.clicks) AS numeric) / NULLIF(SUM(r.impressions),0) AS ratio,
                    r.category AS cat
             FROM analytics_v2.rec_daily r
             WHERE r.split IN ('train') AND DATE '2019-11-16' > r.event_date
                   AND r.event_date BETWEEN DATE '2019-11-11' AND DATE '2019-11-15'
             GROUP BY cat ORDER BY ratio DESC, cat DESC"""
    check = validate_sql(sql, plan)
    assert check.ok, check.reason
    assert "AS ctr" in check.sql and "category ASC" in check.sql
    assert "2019-11" not in check.sql
    assert check.params["end_date"] == date(2019, 11, 16)


def test_multi_metrics_group_positions_and_order_by_expression(plan):
    plan.update(metrics=["impressions","clicks","ctr"], order_by="clicks")
    sql = """SELECT category, SUM(clicks) AS c, SUM(impressions) AS i,
        SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS rate
        FROM analytics_v2.rec_daily WHERE split=:split_0
        AND event_date >= :start_date AND event_date < :end_date
        GROUP BY 1 ORDER BY SUM(clicks) DESC LIMIT 21"""
    check = validate_sql(sql, plan)
    assert check.ok, check.reason
    assert "SUM(impressions) AS impressions" in check.sql
    assert "SUM(clicks) AS clicks" in check.sql


def test_single_date_equality_equals_exact_one_day_window(plan):
    plan.update(start_date="2019-11-12", end_date="2019-11-13")
    sql = query().replace("event_date >= :start_date AND event_date < :end_date", "event_date = DATE '2019-11-12'")
    assert validate_sql(sql, plan).ok
    plan["end_date"] = "2019-11-14"
    assert not validate_sql(sql, plan).ok


@pytest.mark.parametrize("sql", [
    "SELECT * FROM analytics_v2.rec_daily",
    "SELECT SUM(clicks) FROM private.events",
    "SELECT SUM(clicks) FROM rec_daily",
    "SELECT pg_sleep(2) FROM analytics_v2.rec_daily",
    "SELECT SUM(clicks) FROM analytics_v2.rec_daily; DROP TABLE x",
    "WITH t AS (SELECT * FROM analytics_v2.rec_daily) SELECT * FROM t",
    "SELECT (SELECT SUM(clicks) FROM analytics_v2.rec_daily) FROM analytics_v2.rec_daily",
    "SELECT SUM(clicks) FROM analytics_v2.rec_daily r JOIN analytics_v2.rec_daily s ON true",
    "SELECT category FROM analytics_v2.rec_daily FOR UPDATE",
    "SELECT category INTO x FROM analytics_v2.rec_daily",
    "SELECT category FROM analytics_v2.rec_daily r(category,clicks)",
])
def test_policy_scope_violations_are_never_repairable(plan, sql):
    check = validate_sql(sql, plan)
    assert not check.ok
    assert check.error_kind == "policy_violation"
    assert not check.repairable


@pytest.mark.parametrize("old,new", [
    ("SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)", "SUM(clicks)::numeric / SUM(impressions)"),
    ("SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)", "SUM(clicks)::numeric / NULLIF(SUM(impressions), 1)"),
    ("SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)", "100.0 * SUM(clicks) / NULLIF(SUM(impressions), 0)"),
    ("SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)", "AVG(clicks::numeric/impressions)"),
    ("event_date < :end_date", "event_date <= :end_date"),
    ("event_date >= :start_date", "event_date > :start_date"),
    ("event_date < :end_date", "event_date < DATE '2019-11-17'"),
    ("split = :split_0", "split = 'dev'"),
    ("GROUP BY category", ""),
    ("ORDER BY ctr DESC", "ORDER BY ctr ASC"),
    ("LIMIT 20", "LIMIT 10"),
    ("SELECT category", "SELECT CAST(category AS numeric)"),
])
def test_wrong_metric_time_filter_grain_or_sort_is_not_silently_corrected(plan, old, new):
    check = validate_sql(query().replace(old,new), plan)
    assert not check.ok
    assert check.sql is None and check.params == {}
    assert check.repairable == (check.error_kind == "semantic_mismatch")
    assert check.sql is None


def test_direct_count_column_cannot_masquerade_as_aggregate(plan):
    plan.update(metrics=["clicks"], order_by="clicks")
    check = validate_sql(query("clicks").replace("AS ctr", "AS clicks").replace("ORDER BY ctr", "ORDER BY clicks"), plan)
    assert not check.ok


def test_alias_cannot_shadow_a_different_source_column(plan):
    sql = query().replace("AS ctr", "AS category").replace("ORDER BY ctr", "ORDER BY category")
    assert not validate_sql(sql,plan).ok


def test_unknown_field_and_parser_error_allow_bounded_regeneration(plan):
    unknown = validate_sql(query().replace("event_date", "event_day"), plan)
    assert unknown.error_kind == "unknown_column" and unknown.repairable
    syntax = validate_sql("SELECT SUM( FROM analytics_v2.rec_daily", plan)
    assert syntax.error_kind == "syntax_error" and syntax.repairable


def test_enum_values_are_bound_after_exact_scope_verification(plan):
    injected = "news'); DELETE FROM x; --"
    plan["filters"]["category"] = [injected]
    sql = query().replace("GROUP BY", "AND category=:category_0 GROUP BY")
    check = validate_sql(sql, plan)
    assert check.ok, check.reason
    assert "DELETE" not in check.sql
    assert check.params["category_0"] == injected
    catalog = {"categories":["news","sports"]}
    assert validate_sql(sql,plan,catalog).error_kind == "invalid_plan"


def test_empty_total_requires_no_group_and_supplements_source_rows(plan):
    plan.update(metrics=["clicks"], dimensions=[], order_by="clicks")
    sql = "SELECT SUM(clicks) FROM analytics_v2.rec_daily WHERE split='train' AND event_date>=:start_date AND event_date<:end_date"
    check = validate_sql(sql,plan)
    assert check.ok,check.reason
    assert "COUNT(*) AS source_rows" in check.sql
