"""Document-level retrieval coverage from independent plan-to-knowledge labels."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from insight_agent.retrieval import Retriever

def relevant(plan):
    ids={"schema:view","schema:dates"}|{"metric:"+m for m in plan["metrics"]}
    if plan["dimensions"]:ids.add("schema:dimensions")
    if plan["limit"]<200:ids.add("schema:ranking")
    if plan["filters"]["split"]:ids.add("schema:split")
    for field in ("category","subcategory"):
        ids|={"entity:"+field+":"+v for v in plan["filters"][field]}
    return ids

def run(split):
    cases=json.loads((ROOT/f"eval/v2/{split}.json").read_text(encoding="utf-8"))
    r=Retriever();records=[]
    try:
        for case in cases:
            if not case.get("gold_plan"):continue
            gold=relevant(case["gold_plan"])
            for mode in ("bm25","dense","hybrid"):
                hits=[]
                for types,k in ((["metric","schema"],3),(["example"],3),(["entity"],2)):
                    hits.extend(r.search(case["question"],top_k=k,mode=mode,types=types))
                ids=[h["id"] for h in hits];positions=[i+1 for i,v in enumerate(ids) if v in gold]
                records.append({"id":case["id"],"family":case["family"],"mode":mode,"gold_ids":sorted(gold),"retrieved_ids":ids,
                    "recall_at_8":len(set(ids)&gold)/len(gold),"reciprocal_rank":1/min(positions) if positions else 0,
                    "all_requested_metrics_retrieved":all("metric:"+m in ids for m in case["gold_plan"]["metrics"])})
        return {"split":split,"snapshot":r.snapshot,"label_rule":"Metric definitions and required schema/entity docs from gold plan; examples are not gold evidence.",
                "budget":"3 metric/schema + 3 train example + 2 entity, same budget for all routes", "records":records,
                "summary":{mode:{"questions":len(rs),"macro_recall_at_8":sum(x['recall_at_8'] for x in rs)/len(rs),
                                "mrr_at_8":sum(x['reciprocal_rank'] for x in rs)/len(rs),
                                "all_metrics_coverage":sum(x['all_requested_metrics_retrieved'] for x in rs)/len(rs)}
                           for mode,rs in ((m,[x for x in records if x['mode']==m]) for m in ('bm25','dense','hybrid'))}}
    finally:r.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--split',choices=['dev','test'],default='test');args=p.parse_args()
    if args.split=='test' and not (ROOT/'eval/v2/test_run_lock.json').exists():raise RuntimeError('Run the final sealed test before inspecting test retrieval scores')
    result=run(args.split);out=ROOT/f'eval/v2/retrieval.{args.split}.json';out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result['summary'],indent=2))
