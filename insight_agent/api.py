"""Loopback API, OpenAPI schema, serialized model access and audit traces."""
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import threading
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT=Path(__file__).resolve().parents[1]
STATIC=Path(__file__).with_name("static")


class Question(BaseModel):
    question:str=Field(min_length=1,max_length=2000)


def create_app(agent=None):
    lock=threading.Lock()
    holder={"agent":agent}
    @asynccontextmanager
    async def lifespan(app):
        yield
        if holder["agent"] is not None:holder["agent"].close()
    app=FastAPI(title="RecScope 推荐指标分析",version="2.0.0",lifespan=lifespan,
                description="MIND样本指标查询，检索增强规划、SQL语义校验和只读执行。")

    @app.middleware("http")
    async def local_boundary(request:Request,call_next):
        origin=request.headers.get("origin")
        host=request.headers.get("host","").split(":")[0]
        if host not in {"127.0.0.1","localhost","testserver"}:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail":"仅支持本机访问"},status_code=403)
        if origin and origin not in {"http://"+request.headers.get("host","")}:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail":"仅接受同源查询"},status_code=403)
        try:size=int(request.headers.get("content-length","0") or 0)
        except ValueError:size=16385
        if size>16384:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail":"请求超过16KB"},status_code=413)
        response=await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Content-Security-Policy"]="default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'"
        return response

    @app.get("/")
    def index():return FileResponse(STATIC/"index.html")

    @app.get("/api/v2/health")
    def health():
        return {"service":"recscope-v2","status":"ready" if (ROOT/"data/vector_store/snapshot.json").exists() and (ROOT/"db_v2.local.json").exists() else "needs_setup",
                "version":"2.0.0","vector_index":(ROOT/"data/vector_store/snapshot.json").exists()}

    @app.get("/api/v2/catalog")
    def catalog():
        from .catalog import get_catalog
        c=get_catalog();source=json.loads((ROOT/"data/mind/source.json").read_text(encoding="utf-8"))
        snapshot=json.loads((ROOT/"data/vector_store/snapshot.json").read_text(encoding="utf-8"))
        return {"date_min":c["date_min"],"date_max":c["date_max"],"categories":c["categories"],
                "aliases":c["category_aliases"],"metrics":["impressions","clicks","ctr"],
                "impressions":source["impressions"],"clicks":source["clicks"],"behaviors":source["behaviors"],
                "aggregate_rows":source["aggregate_rows"],"knowledge_documents":snapshot["document_count"],
                "source":"https://msnews.github.io/","time_basis":"source_logged","data_snapshot":c["dataset_snapshot"]}

    @app.post("/api/v2/query")
    def query(body:Question):
        if not lock.acquire(blocking=False):raise HTTPException(429,"已有分析正在执行，请稍后重试。")
        try:
            if holder["agent"] is None:
                from .agent import AnalyticsAgent
                holder["agent"]=AnalyticsAgent()
            return holder["agent"].ask(body.question.strip())
        except Exception:
            raise HTTPException(503,"分析服务暂不可用，请检查本地数据、模型与索引。")
        finally:lock.release()

    @app.get("/api/v2/traces/{trace_id}")
    def trace(trace_id:str):
        if not re.fullmatch(r"[a-f0-9]{16}",trace_id):raise HTTPException(400,"无效轨迹编号")
        file=ROOT/"runs/v2/requests"/(trace_id+".json")
        if not file.is_file():raise HTTPException(404,"轨迹不存在")
        return json.loads(file.read_text(encoding="utf-8"))

    @app.get("/api/v2/evaluation")
    def evaluation():
        path=ROOT/"eval/PUBLIC_RESULTS.json"
        return {"available":path.exists(),"summary":json.loads(path.read_text(encoding="utf-8")).get("reports",{}).get("first_test",{}).get("summary",{}) if path.exists() else {}}

    app.mount("/static",StaticFiles(directory=STATIC),name="static")
    return app


app=create_app()
