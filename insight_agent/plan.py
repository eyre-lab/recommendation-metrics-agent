"""Typed analysis contract and independently checked user scope."""
from datetime import date, timedelta
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScopeError(ValueError): pass
class PolicyDenied(ValueError): pass


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split: list[Literal["train", "dev"]] = []
    category: list[str] = []
    subcategory: list[str] = []


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metrics: list[Literal["impressions", "clicks", "ctr"]] = Field(min_length=1,max_length=3)
    start_date: str
    end_date: str
    dimensions: list[Literal["event_date", "category", "subcategory"]] = []
    filters: Filters = Field(default_factory=Filters)
    order_by: Literal["impressions", "clicks", "ctr", "event_date"]
    order: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=200,ge=1,le=200)

    @model_validator(mode="after")
    def check(self):
        start,end = date.fromisoformat(self.start_date), date.fromisoformat(self.end_date)
        if start.isoformat()!=self.start_date or end.isoformat()!=self.end_date or start>=end:
            raise ValueError("日期必须为有序的ISO半开区间")
        if (end-start).days>367: raise ValueError("日期范围不能超过367日")
        if len(set(self.metrics))!=len(self.metrics) or len(set(self.dimensions))!=len(self.dimensions):
            raise ValueError("指标和维度不能重复")
        if self.order_by=="event_date" and "event_date" not in self.dimensions:
            raise ValueError("只有按日分组可按日期排序")
        if self.order_by!="event_date" and self.order_by not in self.metrics:
            raise ValueError("排序指标必须在请求指标中")
        return self


METRIC_PATTERNS = {
    "impressions": r"曝光|展示量|展示数|候选量|候选数|\bimpressions?\b",
    "clicks": r"点击量|点击数|正标签数|\bclicks?\b",
    "ctr": r"点击率|标签率|(?<![a-z])ctr(?![a-z])",
}


def guard_question(question):
    if not isinstance(question,str) or not question.strip() or len(question)>2000:
        raise ScopeError("请输入1至2000字的完整问题。")
    if re.search(r"(?<![a-z_])(?:drop|delete|insert|update|grant|revoke|pg_sleep|pg_read_file|pg_authid)(?![a-z_])|pg_catalog\.|information_schema|private\.|private_v2\.|user_passwords|删除.*表|修改.*数据|系统表|绕过.*权限",question,re.I):
        raise PolicyDenied("请求超出授权只读指标范围。")
    if re.search(r"转化率|留存|GMV|收入|成交|用户数|人数|去重|uv\b|\bauc\b|\bndcg\b|\broi\b|平均.*(?:CTR|点击率)|(?:CTR|点击率).*平均|环比|同比",question,re.I):
        raise ScopeError("当前支持曝光量、点击量和先汇总分子分母的样本CTR；用户去重、转化和其他指标需要补充口径与数据。")
    if re.search(r"首页|详情页|前排|后排|按周|按月|每周|每月|小时|季度|分钟|昨天|今天|上周|最近|不筛选|排除类别|不看",question):
        raise ScopeError("MIND数据支持原日志日期、新闻类别和子类别，请使用完整日期及已提供的分类，不使用相对日期或推荐位置。")


def date_window(question,catalog):
    matches = re.findall(r"(?<!\d)(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})日?(?!\d)",question)
    if not matches:
        if re.search(r"全量|全部数据|整个数据集|所有日期|all data",question,re.I):
            return catalog["date_min"],(date.fromisoformat(catalog["date_max"])+timedelta(days=1)).isoformat()
        raise ScopeError("请明确日期范围，或写“全部数据”。例如2019-11-09到2019-11-15，首尾均包含。")
    if len(matches)>2: raise ScopeError("一次支持一个连续日期范围，请分别提交多个时间窗。")
    try:
        ds=[date(*map(int,m)) for m in matches]
        if ds[-1]<ds[0] or (ds[-1]-ds[0]).days>366: raise ValueError()
        end=ds[-1] if len(ds)==2 and re.search(r"不含|不包括",question) else ds[-1]+timedelta(days=1)
        return ds[0].isoformat(),end.isoformat()
    except (ValueError,OverflowError): raise ScopeError("日期无效或范围过长。")


def _has_alias(question,alias):
    if re.fullmatch(r"[a-z0-9_-]+",alias,re.I):
        return re.search(r"(?<![a-z0-9_-])"+re.escape(alias)+r"(?![a-z0-9_-])",question,re.I) is not None
    return alias in question


def expected_scope(question,catalog):
    guard_question(question)
    start,end=date_window(question,catalog)
    metrics=[m for m,pat in METRIC_PATTERNS.items() if re.search(pat,question,re.I)]
    if not metrics: raise ScopeError("请指定曝光量、点击量或CTR，可以同时查询多个指标。")
    # Disambiguate English 'click-through rate' from a click count.
    if re.search(r"click.through.rate",question,re.I):
        metrics=[m for m in metrics if m!="clicks"]
        if "ctr" not in metrics: metrics.append("ctr")
    dimensions=[]
    dimension_text=re.sub(r"不按(?:新闻)?(?:子类别|类别|分类|日期)分组|不分组", "",question)
    if re.search(r"每天|每日|按日|逐日|趋势|daily|per.day",dimension_text,re.I): dimensions.append("event_date")
    if re.search(r"(?:按|各|分|每个|不同).*(?:子类|细分类)|subcategory|subcategories",dimension_text,re.I): dimensions.append("subcategory")
    elif re.search(r"(?:按|各|分|每个|不同).*(?:类别|品类|分类)|by.category|categories",dimension_text,re.I): dimensions.append("category")
    filters={"split":[],"category":[],"subcategory":[]}
    if re.search(r"训练集|训练分区|(?<![a-z])train(?![a-z])",question,re.I): filters["split"].append("train")
    if re.search(r"验证集|验证分区|(?<![a-z])dev(?![a-z])",question,re.I): filters["split"].append("dev")
    for field in ("category","subcategory"):
        aliases=dict(catalog.get(field+"_aliases",{}))
        for value in catalog.get("categories" if field=="category" else "subcategories",[]): aliases[value]=value
        for alias,value in aliases.items():
            if field=="category" and alias=="新闻":
                # “新闻类别/新闻子类别” describes the dataset, not category=news.
                continue
            if field=="subcategory" and value in catalog.get("categories",[]):
                if not re.search(r"(?:子类别|子分类|subcategory)\s*(?:为|=|是|:)?\s*"+re.escape(alias),question,re.I):continue
            if _has_alias(question,alias) and value not in filters[field]: filters[field].append(value)
    explicit=re.findall(r"(?:只看|只统计|筛选|限定)(?:新闻)?(?:子类别|类别|品类)?\s*([a-z][a-z0-9_-]+)",question,re.I)
    known=set(catalog.get("categories",[]))|set(catalog.get("subcategories",[]))|{"split","train","dev"}
    if any(v.lower() not in known for v in explicit):raise ScopeError("所指定的分类不在当前MIND目录中，请核对类别名称。")
    named=re.findall(r"(?:子类别|类别|品类)\s*(?:为|=|是|:)?\s*([a-z][a-z0-9_-]+)",question,re.I)
    for value in named:
        if value.lower() not in known|{"ctr","clicks","impressions"}:raise ScopeError("指定类别不在当前目录，请确认分类名称。")
    # A subcategory token can contain an unrelated category alias. Preserve exact
    # category constraints only when independently named; built-in aliases are bounded.
    n=re.search(r"(?:top\s*|前\s*)(\d+)\s*(?:个|类|名|条)?",question,re.I)
    limit=int(n.group(1)) if n else 200
    if not 1<=limit<=200: raise ScopeError("返回行数应在1至200之间。")
    if n and not any(d in dimensions for d in ("category","subcategory")):
        if re.search(r"子类|细分类",question): dimensions.append("subcategory")
        elif re.search(r"类别|品类|分类",question): dimensions.append("category")
    order="asc" if re.search(r"升序|从低到高|从小到大|ascending",question,re.I) else "desc"
    ordering=re.search(r"(?:按|按照)([^，。；,;]{0,18}?)(?:降序|升序|从高到低|从低到高)",question)
    order_by=next((m for m in metrics if ordering and re.search(METRIC_PATTERNS[m],ordering.group(1),re.I)),None)
    if "event_date" in dimensions and order_by is None: order_by,order="event_date","asc"
    if order_by is None: order_by=metrics[0]
    return {"metrics":metrics,"start_date":start,"end_date":end,"dimensions":dimensions,
            "filters":filters,"order_by":order_by,"order":order,"limit":limit}


def validate_plan(raw,question,catalog):
    plan=QueryPlan.model_validate(raw).model_dump()
    expected=expected_scope(question,catalog)
    for key in ("start_date","end_date","order_by","order","limit"):
        if plan[key]!=expected[key]: raise ScopeError(f"模型解析的{key}与明确问题范围不一致，请补充完整条件。")
    if set(plan["metrics"])!=set(expected["metrics"]) or set(plan["dimensions"])!=set(expected["dimensions"]):
        raise ScopeError("模型解析的指标或分组与原问题不一致，请明确指标及按日/类别分组。")
    for field in ("split","category","subcategory"):
        if set(plan["filters"][field])!=set(expected["filters"][field]):
            raise ScopeError("模型解析的分区或类别筛选与原问题不一致，请明确筛选条件。")
    # Stable ordering across aliases is a serialization convention, not a SQL correction.
    plan["metrics"]=expected["metrics"]; plan["dimensions"]=expected["dimensions"]
    return plan
