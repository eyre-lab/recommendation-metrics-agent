"""Deterministic control-flow fixtures, never counted as real model scores."""
from copy import deepcopy
from app.agent import MetricsAgent
from app.validator import canonical_sql

QUESTION = "2014-10-21 到 2014-10-22，各渠道的 CTR 是多少？"
INTENT = {"metric": "ctr", "grain": "total", "group_by_surface": True, "surfaces": [], "order": "desc"}
SPEC = {"metric": "ctr", "grain": "total", "dimensions": ["surface"], "surfaces": [],
        "start_date": "2014-10-21", "end_date": "2014-10-23", "timezone": "Asia/Shanghai", "order": "desc", "limit": 200}


class FixedModel:
    mode = "fixed_branch_fixture"
    def __init__(self, outputs): self.outputs = list(outputs); self.calls = 0
    def complete(self, *args):
        self.calls += 1
        return deepcopy(self.outputs.pop(0)), {"fixture": True}


class FixedExecutor:
    def __init__(self, outcome=None):
        self.calls = 0
        self.outcome = outcome or {"status": "ok", "rows": [{"surface": "演示", "impressions": 1000, "clicks": 95, "ctr": .095, "source_rows": 2}], "columns": ["surface", "ctr"], "truncated": False}
    def execute(self, *args): self.calls += 1; return deepcopy(self.outcome)


def agent(tmp_path, outputs, executor=None):
    return MetricsAgent(model=FixedModel(outputs), executor=executor or FixedExecutor(), log_dir=tmp_path)


def test_one_repair_preserves_scope(tmp_path):
    valid = canonical_sql(SPEC)
    a = agent(tmp_path, [INTENT, {"sql": valid.replace("event_date", "event_day")}, {"sql": valid}])
    out = a.ask(QUESTION)
    assert out["status"] == "answered" and len(out["attempts"]) == 2
    assert out["nodes"].count("generate") == 2
    assert a.executor.calls == 1 and a.model.calls == 3
    assert out["metric_spec"] == SPEC
    assert (tmp_path / (out["trace_id"] + ".json")).exists()


def test_second_failure_stops(tmp_path):
    invalid = canonical_sql(SPEC).replace("event_date", "event_day")
    a = agent(tmp_path, [INTENT, {"sql": invalid}, {"sql": invalid}])
    out = a.ask(QUESTION)
    assert out["status"] == "stopped" and len(out["attempts"]) == 2
    assert a.executor.calls == 0


def test_policy_denial_never_repaired(tmp_path):
    a = agent(tmp_path, [INTENT, {"sql": "SELECT * FROM private.users"}])
    assert a.ask(QUESTION)["status"] == "blocked"
    assert a.model.calls == 2 and a.executor.calls == 0


def test_no_repair_baseline(tmp_path):
    a = agent(tmp_path, [INTENT, {"sql": canonical_sql(SPEC).replace("event_date", "event_day")}])
    assert a.ask(QUESTION, repair=False)["status"] == "stopped"
    assert a.model.calls == 2


def test_timeout_not_repaired(tmp_path):
    executor = FixedExecutor({"status": "error", "error_kind": "timeout", "message": "查询超时。", "repairable": False})
    a = agent(tmp_path, [INTENT, {"sql": canonical_sql(SPEC)}], executor)
    assert a.ask(QUESTION)["status"] == "unavailable"
    assert a.model.calls == 2 and executor.calls == 1


def test_empty_aggregate_different_from_zero_denominator(tmp_path):
    empty = {"status": "ok", "rows": [{"ctr": None, "impressions": None, "source_rows": 0}]}
    zero = {"status": "ok", "rows": [{"ctr": None, "impressions": 0, "clicks": 0, "source_rows": 1}]}
    assert agent(tmp_path / "empty", [INTENT, {"sql": canonical_sql(SPEC)}], FixedExecutor(empty)).ask(QUESTION)["status"] == "no_data"
    result = agent(tmp_path / "zero", [INTENT, {"sql": canonical_sql(SPEC)}], FixedExecutor(zero)).ask(QUESTION)
    assert result["status"] == "answered" and result["rows"][0]["ctr"] is None


def test_missing_date_no_model_or_database(tmp_path):
    a = agent(tmp_path, [])
    assert a.ask("各渠道CTR多少")["status"] == "clarify"
    assert a.model.calls == 0 and a.executor.calls == 0
