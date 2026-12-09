"""LangGraph retrieval -> plan -> SQL -> policy -> execution -> result graph."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import time
import uuid
from typing import TypedDict
from langgraph.graph import START,END,StateGraph
from app.model import OllamaModel
from app.executor import Executor
from .plan import QueryPlan,ScopeError,PolicyDenied,expected_scope,validate_plan
from .catalog import get_catalog
from .retrieval import Retriever
from .policy import validate_sql

ROOT=Path(__file__).resolve().parents[1]
VARIANTS={"baseline","rag","rag_repair"}


class State(TypedDict,total=False):
    question:str; variant:str; trace_id:str; started:float; status:str; message:str
    plan:dict; rows:list; columns:list; attempts:list; llm_calls:list; retrieval:list
    stages:list; sql:str; error_hint:str; checked:object; execution:dict; scope:dict
    truncated:bool; provenance:dict


class StageFailure(RuntimeError):
    def __init__(self,state,error): self.state=state; self.error=type(error).__name__


class AnalyticsAgent:
    def __init__(self,config_path=None,model=None,retriever=None,executor=None,catalog=None,log_dir=None):
        self.config=json.loads(Path(config_path or ROOT/"config_v2.json").read_text(encoding="utf-8-sig"))
        self.model=model or OllamaModel(self.config)
        self.retriever=retriever
        self.executor=executor or Executor(ROOT/"db_v2.local.json",timeout_ms=self.config["statement_timeout_ms"])
        self.catalog=catalog or get_catalog()
        self.log_dir=Path(log_dir or ROOT/"runs/v2/requests")
        graph=StateGraph(State)
        for name in ("scope","retrieve","plan","draft","validate","execute","render"):
            graph.add_node(name,self._timed(name,getattr(self,"_"+name)))
        graph.add_edge(START,"scope")
        graph.add_conditional_edges("scope",lambda s:END if s.get("status") else "retrieve")
        graph.add_conditional_edges("retrieve",lambda s:END if s.get("status") else "plan")
        graph.add_conditional_edges("plan",lambda s:END if s.get("status") else "draft")
        graph.add_conditional_edges("draft",lambda s:END if s.get("status") else "validate")
        graph.add_conditional_edges("validate",lambda s:END if s.get("status") else "execute" if s["checked"].ok else "draft")
        graph.add_conditional_edges("execute",lambda s:END if s.get("status") else "render" if s["execution"].get("status")=="ok" else "draft")
        graph.add_edge("render",END)
        self.graph=graph.compile()

    def _timed(self,name,fn):
        def run(state):
            start=time.perf_counter()
            try:
                if start-state["started"]>self.config["total_timeout"]: raise TimeoutError()
                result=fn(state)
            except (ScopeError,PolicyDenied) as exc:
                state.update(status="blocked" if isinstance(exc,PolicyDenied) else "clarify",message=str(exc));result=state
            except Exception as exc:
                state["stages"].append({"node":name,"duration_ms":round((time.perf_counter()-start)*1000,2),"error_type":type(exc).__name__})
                raise StageFailure(state,exc) from exc
            result["stages"].append({"node":name,"duration_ms":round((time.perf_counter()-start)*1000,2)})
            return result
        return run

    def _call(self,state,system,prompt,schema):
        remaining=self.config["total_timeout"]-(time.perf_counter()-state["started"])
        if remaining<=0: raise TimeoutError()
        if isinstance(self.model,OllamaModel):
            result,meta=self.model.complete(system,prompt,schema,timeout=min(remaining,self.config["request_timeout"]))
        else: result,meta=self.model.complete(system,prompt,schema)
        state["llm_calls"].append(meta)
        return result

    def _scope(self,state):
        state["scope"]=expected_scope(state["question"],self.catalog)
        return state

    def _retrieve(self,state):
        if state["variant"]!="baseline":
            if self.retriever is None:self.retriever=Retriever(self.config)
            results=[]
            for types,k in ((["metric","schema"],3),(["example"],3),(["entity"],2)):
                results.extend(self.retriever.search(state["question"],top_k=k,mode="hybrid",types=types))
            state["retrieval"]=results
        return state

    def _context(self,state):
        return "\n\n".join(f"[{r['id']}] ({r['type']}) {r['text']}" for r in state["retrieval"])[:12500]

    def _plan(self,state):
        # Explicit business slots are bound deterministically. The model's job
        # is SQL synthesis; the current reference SQL is never in its prompt.
        state["plan"]=QueryPlan.model_validate(state["scope"]).model_dump()
        return state

    def _draft(self,state):
        p=state["plan"]
        prompt=("生成PostgreSQL单条SELECT，返回{sql:string}。允许视图：analytics_v2.rec_daily\n"
            "字段：event_date DATE, split TEXT, category TEXT, subcategory TEXT, impressions BIGINT, clicks BIGINT。"
            "只能用该视图，不允许JOIN/CTE/子查询/任意函数。指标impressions=SUM(impressions),clicks=SUM(clicks),"
            "ctr=SUM(clicks)::numeric / NULLIF(SUM(impressions),0)，不能AVG行CTR。"
            "投影按dimensions与metrics列表顺序，别名用标准指标名，可加COUNT(*) AS source_rows。"
            "WHERE必须event_date >= :start_date AND event_date < :end_date。"
            "各filters非空时用field IN (:field_0,:field_1,...)，其中field是split/category/subcategory。"
            "只按dimensions分组。ORDER BY使用plan.order_by和order，并添加其余dimensions ASC次排序。"
            "LIMIT用plan.limit+1作为截断哨兵。所有值用冒号参数，不要填实际日期。"
            "不要把日期排序与指标排序混淆。\n检索到的训练示例和口径（是历史训练题，不能复制其条件）：\n"+self._context(state)+
            "\n以上示例结束。当前任务的唯一授权计划："+json.dumps(p,ensure_ascii=False)+
            "\n当前执行LIMIT="+str(p["limit"]+1)+"。只投影当前计划metrics与dimensions；filters只包含当前计划非空数组。dimensions=[]时禁止GROUP BY。禁止ROLLUP。不要加任何计划外字段筛选。")
        if state.get("error_hint"):
            prompt+="\n待修复SQL："+state["sql"]+"\n错误类型与授权字段提示："+state["error_hint"]
        parameter_names=["start_date","end_date"]+[f"{field}_{i}" for field,values in p["filters"].items() for i in range(len(values))]
        prompt+="\n当前允许参数名："+json.dumps(parameter_names)+"。筛选只有一个值时仍用带_0的参数名称。"
        prompt+="\n当前唯一分组列："+json.dumps(p["dimensions"])+"。没有分组列时禁止GROUP BY且不要投影原始category/subcategory/event_date。只有filters筛选不等于分组。"
        prompt+="\nORDER BY的主键只有"+p["order_by"]+" "+p["order"].upper()+"；次排序仅可用分组维度，不能加入其他指标。"
        prompt+="\n日期仅写 event_date >= :start_date AND event_date < :end_date；不要在SQL里出现DATE关键字或实际日期，不要写成 :'start_date'。"
        prompt+="\nSELECT必须显式包含这些原始维度列："+json.dumps(p["dimensions"])+"；即使GROUP BY已经包含该列，SELECT也必须列出。不能只SELECT聚合而丢失日期/类别。"
        result=self._call(state,"你是受限只读SQL生成器，按照确认计划独立生成SQL，仅返回JSON。",prompt,
            {"type":"object","properties":{"sql":{"type":"string"}},"required":["sql"],"additionalProperties":False})
        if not isinstance(result.get("sql"),str):raise ValueError("Invalid SQL response")
        state["sql"]=result["sql"]
        state["attempts"].append({"attempt":len(state["attempts"]),"candidate_sql":state["sql"]})
        return state

    def _retry(self,state,repairable):
        return repairable and state["variant"]=="rag_repair" and len(state["attempts"])<2

    def _validate(self,state):
        check=validate_sql(state["sql"],state["plan"],self.catalog)
        state["checked"]=check
        state["attempts"][-1]["validation"]=check.as_dict()
        if not check.ok:
            state["error_hint"]=check.reason
            if not self._retry(state,check.repairable):
                state.update(status="stopped" if check.repairable else "blocked",message=check.reason)
        return state

    def _execute(self,state):
        check=state["checked"]
        out=self.executor.execute(check.sql,check.params)
        state["execution"]=out;state["attempts"][-1]["execution"]=out
        if out.get("status")!="ok":
            state["error_hint"]=out.get("message","执行错误")
            if not self._retry(state,out.get("repairable",False)):
                state.update(status="unavailable",message=out.get("message","数据库暂不可用。"))
        return state

    def _render(self,state):
        out=state["execution"];rows=out["rows"]
        empty=not rows or all(int(r.get("source_rows") or 0)==0 for r in rows)
        limit=state["plan"]["limit"]
        state.update(status="no_data" if empty else "answered",rows=[] if empty else rows[:limit],
            columns=out.get("columns",[]),truncated=out.get("truncated",False) or len(rows)>limit,
            message="该范围无匹配数据。" if empty else "已按确认口径执行。MIND样本CTR是候选标签点击比例，不能直接代表线上生产CTR。")
        state["provenance"]={"dataset":"MIND-small","timezone":"source_logged",
            "source":"https://msnews.github.io/","data_snapshot":self.catalog.get("dataset_snapshot"),
            "retrieved_ids":[r["id"] for r in state["retrieval"]]}
        return state

    def ask(self,question,variant="rag_repair",session_id=None):
        if variant not in VARIANTS:raise ValueError("Unknown ablation variant")
        initial={"question":question,"variant":variant,"trace_id":uuid.uuid4().hex[:16],"started":time.perf_counter(),
            "attempts":[],"llm_calls":[],"retrieval":[],"stages":[],"rows":[],"columns":[]}
        try:state=self.graph.invoke(initial,{"recursion_limit":24})
        except StageFailure as exc:
            state=exc.state;state.update(status="unavailable",message="查询链路暂不可用，请检查本地依赖与运行日志。",error_type=exc.error)
        except Exception as exc:
            state={**initial,"status":"unavailable","message":"查询链路异常。","error_type":type(exc).__name__}
        state["timing_ms"]=round((time.perf_counter()-state.pop("started"))*1000,2)
        state.pop("checked",None);state.pop("scope",None)
        state["mode"]=getattr(self.model,"mode","fixed_branch_fixture")
        state["schema_version"]="analytics_v2.rec_daily.v1"
        self.log_dir.mkdir(parents=True,exist_ok=True)
        (self.log_dir/(state["trace_id"]+".json")).write_text(json.dumps(state,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
        return state

    def close(self):
        if self.retriever is not None and hasattr(self.retriever,"close"):self.retriever.close()
