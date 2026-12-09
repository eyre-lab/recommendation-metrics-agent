"""Reproduce handbook arithmetic against the separate PostgreSQL fixture DB."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.executor import Executor


def main():
    runner = Executor(fixture=True)
    shared = "FROM analytics.rec_daily WHERE event_date >= %(start)s AND event_date < %(end)s"
    definitions = [
        ("handbook_weighted", "SELECT surface,SUM(impressions) AS impressions,SUM(clicks) AS clicks,SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS ctr,AVG(clicks::numeric/NULLIF(impressions,0)) AS daily_ctr_mean " + shared + " GROUP BY surface ORDER BY surface", {"start":"2026-10-01","end":"2026-10-03"}),
        ("zero_denominator", "SELECT COUNT(*) AS source_row_count,SUM(impressions) AS impressions,SUM(clicks) AS clicks,SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS ctr " + shared, {"start":"2026-10-03","end":"2026-10-04"}),
        ("empty_range", "SELECT COUNT(*) AS source_row_count,SUM(impressions) AS impressions,SUM(clicks) AS clicks,SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS ctr " + shared, {"start":"2027-01-01","end":"2027-01-02"}),
        ("cross_month_half_open", "SELECT event_date,surface,impressions,clicks " + shared + " ORDER BY event_date,surface", {"start":"2026-09-30","end":"2026-10-01"}),
        ("large_integer_precision", "SELECT SUM(9007199254740993::bigint) AS large_count " + shared, {"start":"2026-10-03","end":"2026-10-04"}),
    ]
    records = {name: {"sql": query,"params":params,"outcome":runner.execute(query,params)} for name,query,params in definitions}
    handbook = {r["surface"]:r for r in records["handbook_weighted"]["outcome"]["rows"]}
    zero = records["zero_denominator"]["outcome"]["rows"][0]
    empty = records["empty_range"]["outcome"]["rows"][0]
    cross = records["cross_month_half_open"]["outcome"]["rows"]
    assertions = {
        "home_weighted_95_div_1000": handbook["首页"]["ctr"] == 0.095,
        "home_daily_mean_is_0075": handbook["首页"]["daily_ctr_mean"] == 0.075,
        "detail_weighted_40_div_500": handbook["详情页"]["ctr"] == 0.08,
        "zero_has_source_rows_and_null_ctr": zero["source_row_count"] == 1 and zero["impressions"] == 0 and zero["ctr"] is None,
        "empty_has_no_source_rows_and_null_sums": empty["source_row_count"] == 0 and empty["impressions"] is None and empty["clicks"] is None and empty["ctr"] is None,
        "cross_month_excludes_october_first": cross == [{"event_date":"2026-09-30","surface":"跨月","impressions":10,"clicks":2}],
        "sum_bigint_above_2power53_stays_exact": records["large_integer_precision"]["outcome"]["rows"][0]["large_count"] == 9007199254740993 and isinstance(records["large_integer_precision"]["outcome"]["rows"][0]["large_count"],int),
    }
    report = {"mode":"real_postgresql_synthetic_fixture", "database":"rec_fixture", "public_data_mixed":False,
              "passed":all(assertions.values()),"assertions":assertions,"cases":records,
              "note":"These synthetic cases validate arithmetic and database behavior; they are not Qwen model effectiveness results."}
    dest = ROOT / "runs/metric-fixture-verification.json"
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"passed":report["passed"],"assertions":assertions},ensure_ascii=False,indent=2))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
