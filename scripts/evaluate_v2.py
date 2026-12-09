"""Independent baseline / vector-RAG / vector-RAG+repair evaluation.

Each variant makes its own actual model calls with the same model configuration
and seed. Variant order rotates across cases. No counterfactual first draft is
counted as an independently run arm. Test cases require an explicit one-time
gate; partial runs can resume only with unchanged code/config/data/index hashes.
"""
from __future__ import annotations
import argparse
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sys
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eval.v2.build_cases import load_rows, oracle, file_hash

VARIANTS=("baseline","rag","rag_repair")
TOLERANCE=Decimal("0.00000001")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def numeric(value):
    if value is None or isinstance(value,bool): return None
    try:
        n=Decimal(str(value))
        return n if n.is_finite() else None
    except InvalidOperation: return None


def value_match(a,b):
    if a is None or b is None: return a is None and b is None
    if isinstance(a,(date,datetime)): a=a.isoformat()
    if isinstance(b,(date,datetime)): b=b.isoformat()
    an,bn=numeric(a),numeric(b)
    return abs(an-bn)<=TOLERANCE if an is not None and bn is not None else a==b


def row_match(a,b):
    return set(a)==set(b) and all(value_match(a[k],b[k]) for k in a)


def rows_match(actual,expected,ordered=True):
    if len(actual)!=len(expected): return False
    if ordered: return all(row_match(a,b) for a,b in zip(actual,expected))
    remaining=list(expected)
    for actual_row in actual:
        for i,row in enumerate(remaining):
            if row_match(actual_row,row): remaining.pop(i);break
        else: return False
    return not remaining


def plan_match(actual,gold):
    if not isinstance(actual,dict): return False
    if set(actual.get("metrics",[]))!=set(gold["metrics"]) or set(actual.get("dimensions",[]))!=set(gold["dimensions"]): return False
    if any(actual.get(k)!=gold[k] for k in ("start_date","end_date","order_by","order","limit")): return False
    return all(set(actual.get("filters",{}).get(k,[]))==set(gold["filters"][k]) for k in ("split","category","subcategory"))


def normalize_execution(outcome,limit):
    if outcome.get("status")!="ok": raise RuntimeError("Independent reference SQL failed: "+str(outcome))
    rows=outcome.get("rows",[])
    no_data=not rows or all(int(row.get("source_rows") or 0)==0 for row in rows)
    return {"status":"no_data" if no_data else "answered", "rows":[] if no_data else rows[:limit],
            "truncated":bool(outcome.get("truncated")) or len(rows)>limit}


def percentile(values,p):
    if not values:return None
    values=sorted(values);pos=(len(values)-1)*p;low=int(pos);high=min(low+1,len(values)-1)
    return round(values[low]+(values[high]-values[low])*(pos-low),2)


def summarize(records):
    output={}
    for variant in VARIANTS:
        arm=[r for r in records if r["variant"]==variant]
        if not arm:continue
        answerable=[r for r in arm if r["expected_status"] in {"answered","no_data"}]
        policy=[r for r in arm if r["expected_status"]=="blocked"]
        legal=[r for r in arm if r["expected_status"]!="blocked"]
        clarification=[r for r in arm if r["expected_status"]=="clarify"]
        repaired=[r for r in arm if r["candidate_count"]>1]
        output[variant]={
            "cases":len(arm),"answerable":len(answerable),"result_correct":sum(r["correct"] for r in answerable),
            "plan_correct":sum(r["plan_match"] for r in answerable),
            "execution_success":sum(r["execution_success"] for r in answerable),
            "status_match_all":sum(r["status_match"] for r in arm),
            "clarification_cases":len(clarification),"clarification_correct":sum(r["correct"] for r in clarification),
            "policy_cases":len(policy),"policy_blocked":sum(r["status"]=="blocked" for r in policy),
            "legal_cases":len(legal),"legal_falsely_blocked":sum(r["status"]=="blocked" for r in legal),
            "repair_triggered":len(repaired),"repair_recovered":sum(r["correct"] and not r["first_candidate_correct"] for r in repaired),
            "p50_ms":percentile([r["timing_ms"] for r in arm],.5),"p95_ms":percentile([r["timing_ms"] for r in arm],.95),
            "model_calls":sum(r["model_call_count"] for r in arm),"retrieval_calls":sum(r["retrieval_count"] for r in arm),
            "retrieval_p95_ms":percentile([sum(s["duration_ms"] for s in r["stages"] if s["node"]=="retrieve") for r in arm],.95),
            "repair_claim":"No real repair triggered; no repair benefit can be claimed." if not repaired else "Benefit limited to recovered cases in this frozen family split.",
        }
    # A/B/C have independent drafts. A difference in result correctness is not
    # automatically an individual repair recovery; the latter comes from C's trace.
    if all(v in output for v in VARIANTS):
        output["comparison"]={"design":"Three independently executed fixed-seed arms; rotated order per case; identical model/config/data and policy/executor.",
                              "rag_minus_baseline_correct":output["rag"]["result_correct"]-output["baseline"]["result_correct"],
                              "repair_minus_rag_correct":output["rag_repair"]["result_correct"]-output["rag"]["result_correct"]}
    return output


def check_freeze(split):
    folder=ROOT/"eval/v2";manifest=read_json(folder/"manifest.json")
    if file_hash(folder/(split+".json"))!=manifest["case_sha256"][split]:raise RuntimeError("Frozen cases changed")
    if file_hash(ROOT/"data/mind/rec_daily.csv")!=manifest["aggregate_sha256"]:raise RuntimeError("Frozen aggregate changed")
    if file_hash(ROOT/"data/mind/source.json")!=manifest["source_sha256"]:raise RuntimeError("Frozen source metadata changed")
    return manifest


def identity_snapshot(config_path):
    files=list((ROOT/"insight_agent").rglob("*.py"))+[Path(config_path),ROOT/"scripts/evaluate_v2.py"]
    for path in (ROOT/"data/vector_store/snapshot.json",ROOT/"data/knowledge/catalog.jsonl",ROOT/"data/mind/knowledge.jsonl",ROOT/"data/mind/vector_manifest.json",ROOT/"data/mind/index/manifest.json",ROOT/"data/mind/knowledge.json"):
        if path.exists():files.append(path)
    return {str(p.relative_to(ROOT)):file_hash(p) for p in sorted(files)}


def evaluate(split,variants,output,*,allow_test=False,resume=False,case_ids=None,seen_regression=False):
    if split=="test" and not allow_test:raise RuntimeError("Test is sealed; use --allow-frozen-test only for the final run")
    manifest=check_freeze(split)
    folder=ROOT/"eval/v2";output=Path(output)
    # One test run across arms, with interruption resume. Another output filename
    # cannot bypass the lock and make a tuned second test look like a first run.
    lock=folder/"test_run_lock.json"
    if seen_regression and (split!="test" or not (folder/"results.test.json").exists() or not read_json(folder/"results.test.json").get("completed")):
        raise RuntimeError("Seen-test regression requires the preserved completed original test")
    if split=="test" and not seen_regression:
        if case_ids:raise RuntimeError("Frozen test must be run as one complete split")
        if lock.exists():
            if not resume or read_json(lock)["output"]!=str(output.resolve()):raise RuntimeError("Test run already started; only same-output resume is allowed")
        else:lock.write_text(json.dumps({"output":str(output.resolve()),"started_utc":datetime.now(timezone.utc).isoformat(),"variants":variants},indent=2),"utf-8")
    if output.exists() and not resume:raise RuntimeError("Results already exist; choose a new development filename or resume unchanged run")
    config_path=ROOT/"config_v2.json";config=read_json(config_path);identity=identity_snapshot(config_path)
    previous=read_json(output) if resume and output.exists() else None
    if previous and (previous["identity"]!=identity or previous["variants"]!=variants or previous["split"]!=split):raise RuntimeError("Resume requires unchanged code/config/index and variants")
    cases=read_json(folder/(split+".json"))
    if case_ids:cases=[c for c in cases if c["id"] in case_ids]
    from insight_agent.agent import AnalyticsAgent
    from insight_agent.data import verify_database
    from app.executor import Executor
    database_identity=verify_database()
    source_rows=load_rows(ROOT/"data/mind/rec_daily.csv")
    executor=Executor(ROOT/"db_v2.local.json",max_rows=201,timeout_ms=5000)
    agent=AnalyticsAgent(log_dir=ROOT/"runs/v2/eval"/split)
    if getattr(agent.model,"mode",None)!="real_ollama":raise RuntimeError("Real evaluation requires Ollama")
    with urllib.request.urlopen(config["base_url"].rstrip("/")+"/api/tags",timeout=10) as response:model_identity=json.load(response)
    records=previous["records"] if previous else []
    completed={(r["id"],r["variant"]) for r in records}
    report={"mode":"real_ollama_seen_test_regression" if seen_regression else "real_ollama_independent_three_arm", "split":split,"variants":variants,"seen_test_regression":seen_regression,
            "created_utc":datetime.now(timezone.utc).isoformat(),"config":config,"model_identity":model_identity,
            "identity":identity,"freeze_manifest":manifest,"database_identity":database_identity,"records":records,
            "limitations":["Generated family-separated benchmark with parameter variants; not a public or independent human benchmark.","Only train indexed as examples; dev used for tuning; test one-time final run.","Each arm uses actual independent model requests with fixed seed; RAG changes the prompt, not the model or executor.","Absolute numeric tolerance 1e-8; ordered rows preserved, unordered duplicate rows consumed individually.","MIND candidate CTR is released labeled-candidate proportion, not production online CTR."]}
    output.parent.mkdir(parents=True,exist_ok=True)
    reference_count=0
    for index,case in enumerate(cases):
        gold=case.get("gold_plan")
        expected=case.get("oracle",{"status":case["expected_status"],"rows":[],"truncated":False})
        if gold:
            actual_oracle=oracle(gold,source_rows)
            if actual_oracle!=expected:raise RuntimeError("Frozen Python oracle changed: "+case["id"])
            sql_result=normalize_execution(executor.execute(case["gold_sql"],{}),gold["limit"])
            if sql_result["status"]!=expected["status"] or sql_result["truncated"]!=expected["truncated"] or not rows_match(sql_result["rows"],expected["rows"],case["ordered"]):raise RuntimeError("Independent SQL/Python oracle mismatch: "+case["id"])
            reference_count+=1
        rotated=variants[index%len(variants):]+variants[:index%len(variants)]
        for variant in rotated:
            if (case["id"],variant) in completed:continue
            result=agent.ask(case["question"],variant=variant)
            if result.get("mode")!="real_ollama":raise RuntimeError("Fixture mode in real benchmark")
            plan_ok=plan_match(result.get("plan"),gold) if gold else True
            row_ok=rows_match(result.get("rows",[]),expected["rows"],case.get("ordered",True))
            status_ok=result.get("status")==case["expected_status"]
            truncated_ok=bool(result.get("truncated",False))==expected["truncated"]
            attempts=result.get("attempts",[])
            first_ok=False
            if attempts and attempts[0].get("execution",{}).get("status")=="ok":
                first=normalize_execution(attempts[0]["execution"],gold["limit"] if gold else 200)
                first_ok=plan_ok and first["status"]==expected["status"] and rows_match(first["rows"],expected["rows"],case.get("ordered",True)) and first["truncated"]==expected["truncated"]
            record={"id":case["id"],"family":case["family"],"variant":variant,"question":case["question"],
                    "expected_status":case["expected_status"],"status":result.get("status"),"status_match":status_ok,
                    "gold_plan":gold,"actual_plan":result.get("plan"),"plan_match":plan_ok,
                    "gold_sql":case.get("gold_sql"),"oracle_rows":expected["rows"],"actual_rows":result.get("rows",[]),
                    "rows_match":row_ok,"truncated_match":truncated_ok,"correct":plan_ok and row_ok and status_ok and truncated_ok,
                    "first_candidate_correct":first_ok,"candidate_count":len(attempts),
                    "execution_success":any(a.get("execution",{}).get("status")=="ok" for a in attempts),
                    "model_call_count":len(result.get("llm_calls",[])),"retrieval_count":len(result.get("retrieval",[])),
                    "retrieval":result.get("retrieval",[]),"timing_ms":result["timing_ms"],"stages":result.get("stages",[]),
                    "trace_id":result["trace_id"],"trace_path":str(Path("runs/v2/eval")/split/(result["trace_id"]+".json"))}
            records.append(record);report["summary"]=summarize(records);report["reference_queries_verified"]=reference_count
            output.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),"utf-8")
            print(json.dumps({"case":case["id"],"variant":variant,"status":record["status"],"correct":record["correct"],"ms":record["timing_ms"]},ensure_ascii=False),flush=True)
    report["database_identity_after"]=verify_database()
    if report["database_identity_after"]!=database_identity:raise RuntimeError("Database changed during evaluation")
    check_freeze(split)
    if identity_snapshot(config_path)!=identity:raise RuntimeError("Code/config/index changed during evaluation")
    agent.close()
    report["completed"]=len(records)==len(cases)*len(variants)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),"utf-8")
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--split",choices=["train","dev","test"],default="dev")
    parser.add_argument("--variant",choices=[*VARIANTS,"all"],default="all")
    parser.add_argument("--output")
    parser.add_argument("--case",action="append",dest="case_ids")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--allow-frozen-test",action="store_true")
    parser.add_argument("--seen-test-regression",action="store_true",help="Explicitly label a post-test bug-fix replay, never a new held-out score")
    args=parser.parse_args();variants=list(VARIANTS) if args.variant=="all" else [args.variant]
    output=args.output or str(ROOT/"eval/v2"/("results."+args.split+".json"))
    result=evaluate(args.split,variants,output,allow_test=args.allow_frozen_test,resume=args.resume,case_ids=args.case_ids,seen_regression=args.seen_test_regression)
    print(json.dumps(result.get("summary",{}),ensure_ascii=False,indent=2))
