"""Replay explicitly fixed model candidates against the real PostgreSQL reader."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.agent import MetricsAgent
from app.validator import canonical_sql


class FixedCandidates:
    mode = "fixed_branch_fixture"
    def __init__(self, candidates): self.candidates = iter(candidates)
    def complete(self, *args): return next(self.candidates), {"fixture": True, "not_real_inference": True}


def main():
    intent = {"metric": "ctr", "grain": "total", "group_by_surface": True, "surfaces": [], "order": "desc"}
    spec = {"metric": "ctr", "start_date": "2021-06-25", "end_date": "2021-07-07",
            "dimensions": ["surface"], "grain": "total", "surfaces": [], "order": "desc", "limit": 200}
    valid = canonical_sql(spec)
    invalid = valid.replace("event_date", "event_day")
    definitions = {
        "normal": [intent, {"sql": valid}],
        "unknown_column_recovered": [intent, {"sql": invalid}, {"sql": valid}],
        "second_failure_stops": [intent, {"sql": invalid}, {"sql": invalid}],
        "unauthorized_view_blocked": [intent, {"sql": "SELECT * FROM private.users"}],
    }
    results = {}
    for name, outputs in definitions.items():
        result = MetricsAgent(model=FixedCandidates(outputs), log_dir=ROOT / "runs/fixtures").ask(
            "2021-06-25到2021-07-06各推荐位置的CTR是多少？")
        results[name] = result
        print(name, result["status"], len(result["attempts"]))
    (ROOT / "eval/results.fixtures.json").write_text(json.dumps({
        "mode": "fixed_branch_fixture", "note": "固定模型候选，实际PostgreSQL执行；不计入真实模型效果。",
        "results": results}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__": main()
