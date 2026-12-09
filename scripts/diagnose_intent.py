"""Development-only experiments; never counted as full end-to-end evaluation."""
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.model import OllamaModel
from app.spec import INTENT_SCHEMA, intent_hint

config = json.loads((ROOT / "config.json").read_text("utf-8-sig"))
model = OllamaModel(config)
questions = [
    "2021-06-25到2021-07-06各推荐场景的点击率，按点击率降序。",
    "2021-06-25到2021-07-06后排的点击量是多少？",
    "2021-06-25的曝光量是多少？",
    "2021-06-28到2021-06-30按日查看各推荐场景的CTR。",
]
records = []
for variant in ("english_fewshot", "chinese_grain", "bound_schema"):
    for question in questions:
        schema = copy.deepcopy(INTENT_SCHEMA)
        hint = intent_hint(question)
        if variant == "english_fewshot":
            schema["properties"]["grain"]["description"] = "total means aggregate the whole selected period; day means one separate row per date. A date range alone is total."
            prompt = (
                "Extract one metric intent from a Chinese question. Return JSON only.\n"
                "grain=day ONLY if the question explicitly says 每天/每日/按日/趋势; otherwise grain=total. "
                "A single date and a date range are filters, NEVER instructions to group by date.\n"
                "metric: 点击率 or CTR -> ctr; 点击量 -> clicks; 曝光量 -> impressions.\n"
                "group_by_surface=true for 各场景/各推荐场景/各位置/按位置; otherwise false.\n"
                "surfaces contains ONLY explicitly named 前排/中排/后排; 各场景 means [] (not all labels).\n"
                "order is desc unless explicitly 升序.\n"
                'Example: 2020-01-01到2020-01-08各推荐场景点击率 -> {"metric":"ctr","grain":"total","group_by_surface":true,"surfaces":[],"order":"desc"}\n'
                'Example: 2020-01-01后排曝光量 -> {"metric":"impressions","grain":"total","group_by_surface":false,"surfaces":["后排"],"order":"desc"}\n'
                'Example: 2020-01-01到2020-01-08每天点击量 -> {"metric":"clicks","grain":"day","group_by_surface":false,"surfaces":[],"order":"desc"}\n'
                "Question: " + question
            )
        elif variant == "chinese_grain":
            schema["properties"]["grain"]["enum"] = ["整体汇总", "按日分组"]
            schema["properties"]["grain"]["description"] = "没有每天、每日、按日、趋势时必须整体汇总，单个日期和日期范围只用于筛选。"
            prompt = (
                "提取指标意图，返回JSON。grain只有整体汇总/按日分组。日期只是筛选条件，有日期不等于按日分组。"
                "只有明确写每天、每日、按日、趋势才按日分组，否则整体汇总。各场景group_by_surface=true，surfaces=[]。"
                "metric点击率=ctr，点击量=clicks，曝光量=impressions；surfaces只含明确出现的前排/中排/后排。order默认desc，升序asc。"
                "程序解析槽位仅供核对：" + json.dumps({**hint, "grain":"按日分组" if hint["grain"] == "day" else "整体汇总"}, ensure_ascii=False)
                + "\n问题：" + question
            )
        else:
            # Contract-based approach: deterministic supported lexical slots are
            # fixed by application code, rather than entrusted to free decoding.
            for key in ("metric", "grain", "group_by_surface", "order"):
                schema["properties"][key]["enum"] = [hint[key]]
            if not hint["surfaces"]:
                schema["properties"]["surfaces"]["maxItems"] = 0
            else:
                schema["properties"]["surfaces"]["items"]["enum"] = hint["surfaces"]
                schema["properties"]["surfaces"]["minItems"] = len(hint["surfaces"])
                schema["properties"]["surfaces"]["maxItems"] = len(hint["surfaces"])
                schema["properties"]["surfaces"]["uniqueItems"] = True
            prompt = "核对问题并输出已确认的指标槽位JSON，不改变程序按已支持语法确认的槽位。槽位：" + json.dumps(hint, ensure_ascii=False) + "\n问题：" + question
        output, call = model.complete("You are a precise metric intent extractor. Output only JSON matching the supplied schema.", prompt, schema)
        normalized = {**output}
        if variant == "chinese_grain":
            normalized["grain"] = {"整体汇总":"total", "按日分组":"day"}.get(output.get("grain"))
        record = {"variant":variant,"question":question,"expected":hint,"output":output,"matches":normalized == hint,"call":call,"prompt":prompt,"schema":schema}
        records.append(record)
        print(json.dumps({"variant":variant,"question":question,"output":output,"matches":record["matches"]}, ensure_ascii=False), flush=True)
        (ROOT / "eval" / "intent_diagnostics.json").write_text(json.dumps({"mode":"real_ollama_parse_development_experiments","records":records}, ensure_ascii=False, indent=2), "utf-8")
