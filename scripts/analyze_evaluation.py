"""Audit failures and estimate uncertainty by resampling whole template families."""
import argparse
from collections import Counter,defaultdict
import json
from pathlib import Path
import random
import statistics

ROOT=Path(__file__).resolve().parents[1]

def percentile(values,p):
    values=sorted(values)
    if not values:return None
    index=(len(values)-1)*p;i=int(index);j=min(i+1,len(values)-1)
    return values[i]+(values[j]-values[i])*(index-i)

def analyze(path):
    report=json.loads(Path(path).read_text(encoding="utf-8"));records=report["records"]
    variants=list(dict.fromkeys(r["variant"] for r in records));output={}
    for variant in variants:
        arm=[r for r in records if r["variant"]==variant]
        answerable=[r for r in arm if r["expected_status"] in {"answered","no_data"}]
        groups=defaultdict(list)
        for r in answerable:groups[r["family"]].append(int(r["correct"]))
        rng=random.Random(42);families=sorted(groups);samples=[]
        for _ in range(2000):
            values=[v for family in rng.choices(families,k=len(families)) for v in groups[family]]
            samples.append(statistics.mean(values))
        errors=Counter();examples=defaultdict(list)
        for r in arm:
            if r["correct"]:continue
            if r["expected_status"] not in {"answered","no_data"}:kind="scope_or_policy_routing"
            elif not r["plan_match"]:kind="plan_mismatch_or_clarification"
            elif not r["execution_success"]:kind="sql_validation_or_execution"
            elif not r["rows_match"]:kind="result_mismatch"
            else:kind="truncation_or_status"
            errors[kind]+=1;examples[kind].append({"id":r["id"],"trace":r["trace_path"]})
        impossible=[r for r in arm if r["expected_status"] in {"clarify","blocked"}]
        output[variant]={"answerable_accuracy":sum(r["correct"] for r in answerable)/len(answerable),
            "family_cluster_bootstrap_95_interval":[percentile(samples,.025),percentile(samples,.975)],
            "resampling_unit":"whole template family, retaining its five parameter variants", "resamples":2000,
            "answerable_families":len(families),"answerable_questions":len(answerable),
            "unsupported_definite_answer_numerator":sum(r["status"] in {"answered","no_data"} for r in impossible),
            "unsupported_definite_answer_denominator":len(impossible),
            "error_taxonomy":dict(errors),"failure_examples":dict(examples),
            "per_family":{f:{"n":len(rs),"correct":sum(r["correct"] for r in rs)} for f,rs in
                          ((f,[r for r in arm if r["family"]==f]) for f in sorted({r["family"] for r in arm}))}}
    return {"source":str(path),"split":report["split"],"arms":output,
            "limitations":"Intervals describe variability of this generated family set; they do not establish general NL2SQL accuracy or human-query coverage."}

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("input");p.add_argument("--output");args=p.parse_args()
    result=analyze(args.input);out=Path(args.output or str(args.input).replace('.json','.analysis.json'))
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({v:{k:d[k] for k in ('answerable_accuracy','family_cluster_bootstrap_95_interval','error_taxonomy')} for v,d in result['arms'].items()},ensure_ascii=False,indent=2))
