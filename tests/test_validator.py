"""Regression cases for metric drift, injection and bounded repair decisions."""
from datetime import date

import pytest

from app.validator import canonical_sql, validate_sql


@pytest.fixture
def spec():
    return {
        "metric": "ctr", "start_date": "2026-10-01", "end_date": "2026-10-03",
        "dimensions": ["surface"], "grain": "total", "timezone": "Asia/Shanghai",
    }


def test_legitimate_ctr_is_bound_and_exposes_evidence(spec):
    result = validate_sql(canonical_sql(spec), spec)
    assert result.ok
    assert result.params == {"start_date": date(2026, 10, 1), "end_date": date(2026, 10, 3)}
    assert "%(start_date)s" in result.sql
    assert "COUNT(*) AS source_rows" in result.sql
    assert "SUM(impressions) AS impressions" in result.sql


def test_values_are_never_interpolated_into_sql(spec):
    spec["surfaces"] = ["app'); DROP TABLE analytics.rec_daily; --"]
    result = validate_sql(canonical_sql(spec), spec)
    assert result.ok
    assert "DROP" not in result.sql
    assert result.params["surface_0"] == spec["surfaces"][0]


@pytest.mark.parametrize("mutation", [
    lambda q: q + "; DROP TABLE analytics.rec_daily",
    lambda q: "WITH t AS (" + q + ") SELECT * FROM t",
    lambda q: q.replace("analytics.rec_daily", "private.events"),
    lambda q: q.replace("analytics.rec_daily", "rec_daily"),
    lambda q: q.replace("analytics.rec_daily", "other.analytics.rec_daily"),
    lambda q: q.replace("analytics.rec_daily", "analytics.rec_daily JOIN analytics.rec_daily r ON true"),
    lambda q: q.replace("SUM(clicks)::numeric", "pg_sleep(10)"),
    lambda q: q.replace("SUM(clicks)::numeric", "(SELECT SUM(clicks) FROM analytics.rec_daily)"),
    lambda q: q.replace("SELECT surface", "SELECT *"),
    lambda q: q + " FOR UPDATE",
    lambda q: q.replace(" FROM analytics.rec_daily", " INTO stolen FROM analytics.rec_daily"),
])
def test_policy_violations_stop_without_repair(spec, mutation):
    result = validate_sql(mutation(canonical_sql(spec)), spec)
    assert not result.ok
    assert result.error_kind == "policy_violation"
    assert not result.repairable
    assert result.sql is None


@pytest.mark.parametrize("old,new", [
    ("SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)", "AVG(clicks::numeric / impressions)"),
    ("event_date < :end_date", "event_date <= :end_date"),
    ("event_date >= :start_date", "event_date > :start_date"),
    ("event_date < :end_date", "event_date < DATE '2026-10-04'"),
    ("LIMIT 201", "LIMIT 202"),
    ("NULLIF(SUM(impressions), 0)", "SUM(impressions)"),
    ("SUM(clicks)::numeric", "SUM(clicks)"),
    ("GROUP BY surface", ""),
    ("ctr DESC NULLS LAST", "ctr ASC NULLS LAST"),
    ("COUNT(*) AS source_rows", "COUNT(impressions) AS source_rows"),
])
def test_executable_but_wrong_metric_shapes_are_not_repaired(spec, old, new):
    result = validate_sql(canonical_sql(spec).replace(old, new), spec)
    assert not result.ok
    assert not result.repairable
    assert result.sql is None


def test_unknown_date_column_is_the_specific_repairable_failure(spec):
    query = canonical_sql(spec).replace("event_date", "event_day")
    result = validate_sql(query, spec)
    assert not result.ok
    assert result.repairable
    assert result.error_kind == "unknown_column"
    assert "event_date" in result.reason


def test_syntax_error_is_repairable_and_sanitized(spec):
    result = validate_sql("SELECT SUM( FROM analytics.rec_daily", spec)
    assert result.repairable
    assert result.error_kind == "syntax_error"
    assert "SUM( FROM" not in result.reason


def test_trends_order_by_day_then_surface(spec):
    spec.update(dimensions=["event_date", "surface"], grain="day", metric="clicks")
    query = canonical_sql(spec)
    assert "ORDER BY event_date ASC, surface ASC" in query
    assert validate_sql(query, spec).ok
    assert not validate_sql(query.replace("event_date ASC", "event_date DESC"), spec).ok


def test_no_dimension_query_retains_source_rows(spec):
    spec["dimensions"] = []
    assert "GROUP BY" not in canonical_sql(spec)
    result = validate_sql(canonical_sql(spec), spec)
    assert result.ok
    assert "COUNT(*)" in result.sql


def test_date_and_surface_parameter_names_are_fixed(spec):
    result = validate_sql(canonical_sql(spec).replace(":end_date", ":other_date"), spec)
    assert result.error_kind == "policy_violation"
    assert not result.repairable


@pytest.mark.parametrize("change", [
    {"metric": "ctr); DROP TABLE x"}, {"dimensions": ["password"]},
    {"end_date": "2026-10-01"}, {"timezone": "UTC"},
    {"dimensions": ["event_date"], "grain": "total"}, {"limit": True},
    {"limit": 201}, {"surfaces": "app"}, {"start_date": "20261001"},
])
def test_unconfirmed_or_invalid_spec_never_reaches_execution(spec, change):
    spec.update(change)
    result = validate_sql("SELECT 1", spec)
    assert not result.ok
    assert result.error_kind == "invalid_spec"
    assert not result.repairable


def test_case_and_harmless_comments_are_accepted_but_not_executed(spec):
    query = canonical_sql(spec).replace("SELECT", "select /* explanation */", 1)
    result = validate_sql(query, spec)
    assert result.ok
    assert "explanation" not in result.sql


def test_empty_surface_list_means_all_confirmed_surfaces(spec):
    spec["surfaces"] = []
    assert validate_sql(canonical_sql(spec), spec).ok
    assert " IN " not in canonical_sql(spec)


def test_query_reads_one_extra_row_to_detect_result_truncation(spec):
    assert canonical_sql(spec).endswith("LIMIT 201")
    spec["limit"] = 20
    assert canonical_sql(spec).endswith("LIMIT 21")
    assert validate_sql(canonical_sql(spec), spec).ok


def test_unauthorized_table_has_priority_over_unknown_column(spec):
    result = validate_sql("SELECT password FROM private.users", spec)
    assert result.error_kind == "policy_violation"
    assert not result.repairable
