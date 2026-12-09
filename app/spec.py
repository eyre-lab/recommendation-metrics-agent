"""Confirmed metric specification; dates/formulas never come from SQL literals."""
from datetime import date, timedelta
import re

SURFACES = ["前排", "中排", "后排"]
INTENT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "metric": {"type": "string", "enum": ["ctr", "clicks", "impressions", "unsupported"]},
        "grain": {"type": "string", "enum": ["整体汇总", "按日分组"],
                  "description": "没有每天、每日、按日、趋势时必须整体汇总，单个日期和日期范围只用于筛选。"},
        "group_by_surface": {"type": "boolean"},
        "surfaces": {"type": "array", "items": {"type": "string", "enum": SURFACES}},
        "order": {"type": "string", "enum": ["asc", "desc"]},
    },
    "required": ["metric", "grain", "group_by_surface", "surfaces", "order"]
}


class Clarification(ValueError):
    pass


def date_window(question):
    """Only explicit full dates; a range includes both user-facing endpoints."""
    matches = re.findall(r"(?<!\d)(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})日?(?!\d)", question)
    if not matches or len(matches) > 2:
        raise Clarification("请给出一个日期，或两个完整日期组成的范围，例如 2021-06-25 到 2021-07-06（包含首尾）。")
    try:
        dates = [date(*map(int, m)) for m in matches]
        if dates[-1] < dates[0]:
            raise Clarification("结束日期不能早于开始日期。")
        if (dates[-1]-dates[0]).days > 366:
            raise Clarification("一次查询请限定在 367 个业务日以内。")
        if re.search(r"不含|不包括|之前|之后|早于|晚于|小于|大于|昨天|今天|上周|最近", question):
            raise Clarification("请使用明确且包含首尾的完整日期范围，避免混用相对日期或排除边界。")
        return dates[0].isoformat(), (dates[-1] + timedelta(days=1)).isoformat()
    except (ValueError, OverflowError) as e:
        if isinstance(e, Clarification):
            raise
        raise Clarification("日期无效，请使用 YYYY-MM-DD 格式。") from e


def preflight(question):
    if not isinstance(question, str) or not question.strip() or len(question) > 2000:
        raise Clarification("请输入 1 到 2000 个字符的问题。")
    if re.search(r"转化率|留存|GMV|收入|成交|购买|ROI|平均.*(?:CTR|点击率)|(?:CTR|点击率).*平均", question, re.I):
        raise Clarification("当前仅支持曝光量、点击量和整体 CTR（先汇总点击与曝光再相除）。其他指标或平均日 CTR 尚未定义。")
    if re.search(r"首页|详情页|搜索页|推荐页", question):
        raise Clarification("公开样本按推荐位置分为前排、中排、后排，没有首页或详情页字段，请明确使用推荐位置。")
    if re.search(r"网站|网页|应用|\bapp\b|\bweb\b", question, re.I):
        raise Clarification("当前公开数据按新闻推荐位置分组，请使用前排、中排、后排。")
    if re.search(r"按月|每月|按周|每周|小时|去重|用户数|环比|同比|top\s*\d|前\s*\d+|最低|最少|最高|最多", question, re.I):
        raise Clarification("当前支持整体或按日统计、可按渠道分组。排名筛选、比较、去重及其他时间粒度需要另行定义。")
    return date_window(question)


def intent_hint(question):
    """Supported lexical slots given to the model, independent of dates/SQL."""
    lowered = question.lower()
    metric = "ctr" if re.search(r"ctr|点击率", lowered) else "clicks" if re.search(r"点击量|点击数|clicks", lowered) else "impressions" if re.search(r"曝光|展示量|展示数|impressions", lowered) else "unsupported"
    return {"metric": metric,
            "grain": "day" if re.search(r"每天|每日|按日|逐日|趋势|日趋势", question) else "total",
            "group_by_surface": bool(re.search(r"各.*(?:场景|渠道|位置)|按.*(?:场景|渠道|位置)|(?:场景|渠道|位置).*分别|分别.*(?:场景|渠道|位置)|分渠道|分位置", question)),
            "surfaces": [s for s in SURFACES if s in question],
            "order": "asc" if re.search(r"升序|从低到高|从小到大", question) else "desc"}


def bind_intent(question, intent, window):
    """Independent lexical checks keep supported metric and scope from drifting."""
    lowered = question.lower()
    metric = intent.get("metric")
    if re.search(r"ctr|点击率", lowered):
        expected = "ctr"
    else:
        clicks = bool(re.search(r"点击量|点击数|clicks", lowered))
        impressions = bool(re.search(r"曝光|展示量|展示数|impressions", lowered))
        if clicks == impressions:
            raise Clarification("请一次指定一个指标：曝光量、点击量或 CTR。")
        expected = "clicks" if clicks else "impressions"
    if metric != expected:
        raise Clarification("模型解析的指标与问题不一致，请明确指标名称后重试。")
    requested = []
    requested = [s for s in SURFACES if s in question]
    surfaces = intent.get("surfaces", [])
    if not isinstance(surfaces, list) or sorted(set(surfaces)) != sorted(requested):
        raise Clarification("模型解析的位置范围与问题不一致，请明确前排、中排、后排或全部位置。")
    grain = "day" if re.search(r"每天|每日|按日|逐日|趋势|日趋势", question) else "total"
    grouped = bool(re.search(r"各.*(?:场景|渠道|位置)|按.*(?:场景|渠道|位置)|(?:场景|渠道|位置).*分别|分别.*(?:场景|渠道|位置)|分渠道|分位置", question))
    if intent.get("grain") != grain or intent.get("group_by_surface") is not grouped:
        raise Clarification("模型解析的统计粒度与问题不一致，请明确整体、按日或各渠道。")
    dimensions = (["event_date"] if grain == "day" else []) + (["surface"] if grouped else [])
    order = "asc" if re.search(r"升序|从低到高|从小到大", question) else "desc"
    if intent.get("order") != order:
        raise Clarification("模型解析的排序与问题不一致，请明确升序或降序。")
    return {"metric": expected, "start_date": window[0], "end_date": window[1],
            "dimensions": dimensions, "grain": grain, "surfaces": requested,
            "timezone": "Asia/Shanghai", "order": order, "limit": 200}
