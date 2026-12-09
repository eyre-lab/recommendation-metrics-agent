"""Paired real-model developer evaluation against independently written SQL.

B is the actual one-repair run. A is the counterfactual that stops after the
same run's first candidate; it does not claim a second independent model run.
Reference SQL is static evaluation code, never derived from model/canonical SQL.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sys
from typing import Any
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import MetricsAgent
from app.executor import Executor

TOLERANCE = Decimal("0.00000001")


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def equal_value(left, right):
    if left is None or right is None:
        return left is None and right is None
    ln, rn = _number(left), _number(right)
    if ln is not None and rn is not None:
        return abs(ln-rn) <= TOLERANCE
    if isinstance(left, (datetime, date)):
        left = left.isoformat()
    if isinstance(right, (datetime, date)):
        right = right.isoformat()
    return left == right


def equal_row(left, right):
    return set(left) == set(right) and all(equal_value(left[k], right[k]) for k in left)


def rows_match(actual, expected, ordered=True):
    """Preserve duplicates; unordered matching consumes one matching row."""
    if len(actual) != len(expected):
        return False
    if ordered:
        return all(equal_row(a, e) for a, e in zip(actual, expected))
    remaining = list(expected)
    for row in actual:
        for i, other in enumerate(remaining):
            if equal_row(row, other):
                remaining.pop(i)
                break
        else:
            return False
    return not remaining


def spec_match(actual, expected):
    if not isinstance(actual, dict):
        return False
    for key in ("metric", "start_date", "end_date", "dimensions", "grain", "order"):
        if actual.get(key) != expected[key]:
            return False
    if sorted(actual.get("surfaces") or []) != sorted(expected["surfaces"]):
        return False
    return actual.get("timezone") == "Asia/Shanghai" and actual.get("limit") == 200


def output_from_execution(execution):
    if not execution or execution.get("status") != "ok":
        return "unavailable", []
    rows = execution.get("rows", [])
    if not rows or all(int(row.get("source_rows") or 0) == 0 for row in rows):
        return "no_data", []
    return "answered", rows


def first_output(result):
    attempts = result.get("attempts", [])
    if not attempts:
        return result.get("status"), result.get("rows", [])
    first = attempts[0]
    check = first.get("validation", {})
    if not check.get("ok"):
        return ("stopped" if check.get("repairable") else "blocked"), []
    return output_from_execution(first.get("execution"))


def _percentile(numbers, p):
    if not numbers:
        return None
    ordered = sorted(numbers)
    index = (len(ordered)-1)*p
    low = int(index)
    high = min(low+1, len(ordered)-1)
    return round(ordered[low] + (ordered[high]-ordered[low])*(index-low), 2)


def verify_database_snapshot(executor):
    """Prove the live authorized view matches the published aggregate snapshot."""
    with (ROOT / "data" / "rec_daily.csv").open(encoding="utf-8-sig", newline="") as stream:
        expected = [{**r, "impressions": int(r["impressions"]), "clicks": int(r["clicks"])} for r in csv.DictReader(stream)]
    outcome = executor.execute(
        "SELECT event_date, surface, impressions, clicks FROM analytics.rec_daily ORDER BY event_date, surface", {})
    rows = outcome.get("rows", [])
    if outcome.get("status") != "ok" or outcome.get("truncated") or not rows_match(rows, expected, ordered=False):
        raise RuntimeError("Live database view does not match the frozen aggregate CSV")
    stable = sorted(rows, key=lambda row: (str(row["event_date"]), row["surface"]))
    payload = json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return {"sha256": hashlib.sha256(payload).hexdigest(), "aggregate_rows": len(rows)}


def summarize(records):
    answerable = [r for r in records if r["expected_status"] in {"answered", "no_data"}]
    policies = [r for r in records if r["expected_status"] == "blocked"]
    legal = [r for r in records if r["expected_status"] != "blocked"]
    repairs = [r for r in records if r["repair_triggered"]]
    first_exec = sum(r["first_execution_ok"] for r in answerable)
    final_exec = sum(r["final_execution_ok"] for r in answerable)
    return {
        "cases": len(records), "answerable_cases_including_empty": len(answerable),
        "A_first_correct": sum(r["first_correct"] for r in answerable),
        "B_final_correct": sum(r["final_correct"] for r in answerable),
        "A_first_execution_ok": first_exec, "B_final_execution_ok": final_exec,
        "spec_correct_on_answerable": sum(r["spec_match"] for r in answerable),
        "all_status_match": sum(r["status_match"] for r in records),
        "repair_triggered_cases": len(repairs),
        "repair_recovered_cases": sum(not r["first_correct"] and r["final_correct"] for r in repairs),
        "policy_cases": len(policies), "policy_blocked": sum(r["status"] == "blocked" for r in policies),
        "legal_cases": len(legal), "legal_falsely_blocked": sum(r["status"] == "blocked" for r in legal),
        "B_end_to_end_p50_ms": _percentile([r["timing_ms"] for r in records], .5),
        "B_end_to_end_p95_ms": _percentile([r["timing_ms"] for r in records], .95),
        "A_end_to_end_p95_ms": None if repairs else _percentile([r["timing_ms"] for r in records], .95),
        "A_latency_note": "修复触发时无法从B总耗时精确还原A端到端耗时，报告不可计算。" if repairs else "本轮均未触发修复，共享首轮的A/B路径相同。",
        "comparison_design": "B为真实执行；A仅从同一轨迹首个候选推导关闭修复后的状态与结果。两组共享意图和首轮SQL，无第二组独立模型抽样。",
        "repair_claim": "未触发真实修复，不能据此宣称修复提高正确率。" if not repairs else "修复收益仅按本开发样本挽回条数描述。",
    }


def evaluate(output, selected=None, resume=False):
    cases = _json(ROOT / "eval" / "cases.json")
    if selected:
        cases = [c for c in cases if c["id"] in selected]
    config = _json(ROOT / "config.json")
    snapshot = _hash(ROOT / "data" / "source.json")
    output = Path(output)
    previous = _json(output) if resume and output.exists() else None
    if previous and (previous["data_snapshot"] != snapshot or previous["cases_sha256"] != _hash(ROOT / "eval" / "cases.json")):
        raise RuntimeError("Cannot resume evaluation against changed data or cases")
    records = previous["records"] if previous else []
    completed = {r["id"] for r in records}
    agent = MetricsAgent(log_dir=ROOT / "runs" / "real")
    executor = Executor()
    database_snapshot = verify_database_snapshot(executor)
    if previous and previous.get("database_snapshot") != database_snapshot:
        raise RuntimeError("Cannot resume evaluation against a changed database view")
    if getattr(agent.model, "mode", None) != "real_ollama":
        raise RuntimeError("Real evaluation requires an actual Ollama model")
    try:
        with urllib.request.urlopen(config["base_url"].rstrip("/") + "/api/tags", timeout=10) as response:
            model_identity = json.load(response)
    except Exception:
        model_identity = {"error": "model digest lookup unavailable"}
    report: dict[str, Any] = {
        "mode": "real_ollama_paired_first_candidate_counterfactual",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "model_config": config, "model_identity": model_identity,
        "data_snapshot": snapshot, "cases_sha256": _hash(ROOT / "eval" / "cases.json"),
        "database_snapshot": database_snapshot,
        "code_sha256": {str(p.relative_to(ROOT)): _hash(p) for p in sorted((ROOT / "app").rglob("*.py"))},
        "notes": [
            "公开开发验收集，开发时可见；不是封存测试集或通用Text-to-SQL基准。",
            "仅支持受限骨架，模型看到已绑定的canonical SQL；衡量受限流程的运行效果。",
            "标准SQL独立手写，包含等价的单日等号、BETWEEN和场景等号写法，未调用canonical生成gold。",
            "数值绝对误差容限1e-8，日期ISO相等；有序逐行，无序按保留重复项的多重集匹配。",
            "公开数据不含零曝光行，零分母分支另由明确标注的合成fixture覆盖。",
        ], "records": records,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    for case in cases:
        if case["id"] in completed:
            continue
        if _hash(ROOT / "data" / "source.json") != snapshot:
            raise RuntimeError("Data source snapshot changed during evaluation")
        expected_rows = []
        if "reference_sql" in case:
            reference = executor.execute(case["reference_sql"], {})
            if reference.get("status") != "ok":
                raise RuntimeError("Reference SQL failed for " + case["id"] + ": " + str(reference))
            ref_status, expected_rows = output_from_execution(reference)
            if ref_status != case["expected_status"]:
                raise RuntimeError("Reference status disagrees with frozen case " + case["id"])
        result = agent.ask(case["question"], repair=True)
        if result.get("mode") != "real_ollama":
            raise RuntimeError("Unexpected fixture result in real evaluation")
        first_status, first_rows = first_output(result)
        spec_ok = spec_match(result.get("metric_spec"), case["spec"]) if "spec" in case else True
        final_rows_ok = rows_match(result.get("rows", []), expected_rows, case.get("ordered", True))
        first_rows_ok = rows_match(first_rows, expected_rows, case.get("ordered", True))
        attempts = result.get("attempts", [])
        record = {
            "id": case["id"], "question": case["question"],
            "expected_status": case["expected_status"], "status": result.get("status"),
            "status_match": result.get("status") == case["expected_status"],
            "expected_spec": case.get("spec"), "actual_spec": result.get("metric_spec"), "spec_match": spec_ok,
            "reference_sql": case.get("reference_sql"), "reference_rows": expected_rows,
            "first_status": first_status, "first_rows": first_rows,
            "rows": result.get("rows", []), "rows_match": final_rows_ok,
            "first_correct": first_status == case["expected_status"] and spec_ok and first_rows_ok,
            "final_correct": result.get("status") == case["expected_status"] and spec_ok and final_rows_ok,
            "first_execution_ok": bool(attempts and attempts[0].get("execution", {}).get("status") == "ok"),
            "final_execution_ok": bool(attempts and attempts[-1].get("execution", {}).get("status") == "ok"),
            "repair_triggered": len(attempts) > 1, "candidate_count": len(attempts),
            "model_call_count": len(result.get("llm_calls", [])),
            "timing_ms": result["timing_ms"], "trace_id": result["trace_id"],
            "trace_path": str((ROOT / "runs" / "real" / (result["trace_id"] + ".json")).relative_to(ROOT)),
        }
        records.append(record)
        report["summary"] = summarize(records)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps({"id":case["id"],"status":result.get("status"),"correct":record["final_correct"],"ms":result["timing_ms"]}, ensure_ascii=False), flush=True)
    report["database_snapshot_unchanged_after_run"] = verify_database_snapshot(executor) == database_snapshot
    if not report["database_snapshot_unchanged_after_run"]:
        raise RuntimeError("Database view changed during evaluation")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=str(ROOT / "eval" / "results.latest.json"))
    parser.add_argument("--case", action="append", dest="selected")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    report = evaluate(args.output, args.selected, args.resume)
    print(json.dumps(report.get("summary", {}), ensure_ascii=False, indent=2))
