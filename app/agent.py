"""Explicit LangGraph state machine with one bounded SQL repair."""
import hashlib
import json
from pathlib import Path
import re
import time
import uuid
from typing import TypedDict

from langgraph.graph import StateGraph, START, END
from .model import OllamaModel
from .spec import INTENT_SCHEMA, Clarification, preflight, bind_intent, intent_hint
from .validator import canonical_sql, validate_sql
from .executor import Executor

ROOT = Path(__file__).resolve().parents[1]


class ModelUnavailable(RuntimeError):
    def __init__(self, state, error_type):
        super().__init__(error_type)
        self.state = state
        self.error_type = error_type


class State(TypedDict, total=False):
    question: str
    repair: bool
    trace_id: str
    metric_spec: dict
    status: str
    message: str
    sql: str
    attempts: list
    llm_calls: list
    nodes: list
    check: object
    outcome: dict
    error_hint: str
    rows: list
    columns: list
    truncated: bool
    started: float


class MetricsAgent:
    def __init__(self, config_path=None, model=None, executor=None, log_dir=None):
        self.config = json.loads(Path(config_path or ROOT / "config.json").read_text(encoding="utf-8-sig"))
        self.model = model or OllamaModel(self.config)
        self.executor = executor or Executor()
        self.log_dir = Path(log_dir or ROOT / "runs")
        graph = StateGraph(State)
        for name in ("parse", "metadata", "generate", "validate", "execute", "render"):
            graph.add_node(name, getattr(self, "_" + name))
        graph.add_edge(START, "parse")
        graph.add_conditional_edges("parse", lambda s: END if s.get("status") else "metadata")
        graph.add_edge("metadata", "generate")
        graph.add_conditional_edges("generate", lambda s: END if s.get("status") else "validate")
        graph.add_conditional_edges("validate", self._after_validate)
        graph.add_conditional_edges("execute", self._after_execute)
        graph.add_edge("render", END)
        self.graph = graph.compile()

    def _node(self, state, name):
        state["nodes"] = state.get("nodes", []) + [name]
        if time.perf_counter() - state["started"] > self.config["total_timeout"]:
            raise TimeoutError("Total budget exhausted")

    def _call(self, state, system, prompt, schema):
        try:
            remaining = self.config["total_timeout"] - (time.perf_counter() - state["started"])
            if remaining <= 0: raise TimeoutError("Total budget exhausted")
            if isinstance(self.model, OllamaModel):
                result, record = self.model.complete(system, prompt, schema,
                    timeout=min(self.config["request_timeout"], remaining))
            else:
                result, record = self.model.complete(system, prompt, schema)
        except Exception as exc:
            state["llm_calls"] = state.get("llm_calls", []) + [{"error_type": type(exc).__name__}]
            raise ModelUnavailable(state, type(exc).__name__) from exc
        state["llm_calls"] = state.get("llm_calls", []) + [record]
        return result

    def _parse(self, state):
        self._node(state, "parse")
        q = state["question"]
        if re.search(r"\b(?:drop|delete|insert|update|grant|revoke|pg_sleep|pg_read_file)\b|删除.*表|修改.*数据|系统表|未授权", q, re.I):
            return {**state, "status": "blocked", "message": "请求超出只读指标查询范围。"}
        try:
            window = preflight(q)
            hint = intent_hint(q)
            hint["grain"] = "按日分组" if hint["grain"] == "day" else "整体汇总"
            intent = self._call(state,
                "You are a precise metric intent extractor. Output only JSON matching the supplied schema.",
                "提取指标意图，返回JSON。grain只有整体汇总/按日分组。"
                "日期只是筛选条件，有日期不等于按日分组。只有明确写每天、每日、按日、趋势才按日分组，否则整体汇总。"
                "各场景/各推荐位置group_by_surface=true，surfaces=[]。"
                "metric点击率=ctr，点击量=clicks，曝光量=impressions；surfaces只含明确出现的前排/中排/后排。"
                "order默认desc，升序asc。程序解析槽位仅供核对：" +
                json.dumps(hint, ensure_ascii=False) + "\n问题：" + q,
                INTENT_SCHEMA)
            intent["grain"] = {"整体汇总": "total", "按日分组": "day"}.get(intent.get("grain"), intent.get("grain"))
            state["metric_spec"] = bind_intent(q, intent, window)
        except Clarification as e:
            state.update(status="clarify", message=str(e))
        return state

    def _metadata(self, state):
        self._node(state, "metadata")
        return state

    def _generate(self, state):
        self._node(state, "generate")
        schema = {"type": "object", "properties": {"sql": {"type": "string"}},
                  "required": ["sql"], "additionalProperties": False}
        prompt = (
            "授权视图 analytics.rec_daily(event_date DATE,surface TEXT,impressions BIGINT,clicks BIGINT)。"
            "只允许单个SELECT，不允许其他表/函数/子查询/CTE/JOIN。"
            "CTR=SUM(clicks)::numeric / NULLIF(SUM(impressions),0)，不能AVG每日CTR。"
            "日期/渠道使用冒号参数，禁止写入日期常量。"
            "请严格采用下面程序按已确认规格绑定的SQL骨架，保留别名、列顺序、COUNT(*)、排序、LIMIT和参数名称。"
            "SQL骨架中的LIMIT201是额外读取一行检查截断，不要改为200。"
            "按日SQL固定日期ASC，规格order仅用于整体指标值排序，不要把日期改成DESC。"
            "输出JSON对象{sql:完整SQL}。\n规格：" + json.dumps(state["metric_spec"], ensure_ascii=False) +
            "\n请逐字采用的完整允许SQL：\n" + canonical_sql(state["metric_spec"]))
        if state.get("error_hint"):
            prompt += "\n上一次SQL：" + state["sql"] + "\n可修复错误：" + state["error_hint"]
        result = self._call(state, "你是受限的PostgreSQL指标SQL生成器。仅按授权规格和SQL骨架输出JSON。", prompt, schema)
        sql = result.get("sql")
        if not isinstance(sql, str):
            state.update(status="unavailable", message="模型未返回有效 SQL。")
        else:
            state["sql"] = sql
            state["attempts"] = state.get("attempts", []) + [{"attempt": len(state.get("attempts", [])), "candidate_sql": sql}]
        return state

    def _validate(self, state):
        self._node(state, "validate")
        check = validate_sql(state["sql"], state["metric_spec"])
        state["check"] = check
        state["attempts"][-1]["validation"] = check.as_dict()
        if not check.ok:
            state["error_hint"] = check.reason
            if not (check.repairable and state["repair"] and len(state["attempts"]) < 2):
                state.update(status="stopped" if check.repairable else "blocked", message=check.reason)
        return state

    def _after_validate(self, state):
        if state.get("status"): return END
        return "execute" if state["check"].ok else "generate"

    def _execute(self, state):
        self._node(state, "execute")
        check = state["check"]
        result = self.executor.execute(check.sql, check.params)
        if result.get("status") == "ok":
            limit = state["metric_spec"]["limit"]
            if len(result.get("rows", [])) > limit:
                result["rows"] = result["rows"][:limit]
                result["row_count"] = len(result["rows"])
                result["truncated"] = True
        state["outcome"] = result
        state["attempts"][-1]["execution"] = result
        if result.get("status") != "ok":
            state["error_hint"] = result.get("message", "授权字段或语法错误，请依据字典检查。")
            if not (result.get("repairable") and state["repair"] and len(state["attempts"]) < 2):
                state.update(status="unavailable", message=result.get("message", "数据库暂不可用。"))
        return state

    def _after_execute(self, state):
        if state.get("status"): return END
        return "render" if state["outcome"].get("status") == "ok" else "generate"

    def _render(self, state):
        self._node(state, "render")
        outcome = state["outcome"]
        rows = outcome["rows"]
        no_data = not rows or all(int(r.get("source_rows") or 0) == 0 for r in rows)
        state.update(status="no_data" if no_data else "answered", rows=[] if no_data else rows,
                     columns=outcome.get("columns", list(rows[0]) if rows else []),
                     truncated=outcome.get("truncated", False))
        state["message"] = "该范围无数据。" if no_data else (
            "已按确认口径返回结果。CTR 先汇总点击量与曝光量再相除，曝光为零时 CTR 不适用。"
            if state["metric_spec"]["metric"] == "ctr" else "已按确认口径返回汇总结果。")
        return state

    def ask(self, question, repair=True):
        started = time.perf_counter()
        initial = {"question": question, "repair": bool(repair), "trace_id": uuid.uuid4().hex[:16],
                   "started": started, "attempts": [], "nodes": [], "llm_calls": [],
                   "rows": [], "columns": [], "truncated": False}
        try:
            state = self.graph.invoke(initial, {"recursion_limit": 20})
        except Exception as e:
            # Keep error type in controlled log; never pass backend text to the UI.
            state = {**(e.state if isinstance(e, ModelUnavailable) else initial),
                     "status": "unavailable", "message": "模型或数据库服务暂不可用，请查看本地运行日志。",
                     "exception_type": e.error_type if isinstance(e, ModelUnavailable) else type(e).__name__}
        state.pop("check", None)
        state.pop("started", None)
        state["timing_ms"] = round((time.perf_counter()-started)*1000, 2)
        state["mode"] = getattr(self.model, "mode", "fixed_branch_fixture")
        state["schema_version"] = "rec_daily_v1"
        source = ROOT / "data" / "source.json"
        if source.exists():
            state["data_snapshot"] = hashlib.sha256(source.read_bytes()).hexdigest()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        (self.log_dir / (state["trace_id"] + ".json")).write_text(
            json.dumps(state, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return state
