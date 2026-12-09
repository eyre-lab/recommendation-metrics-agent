"""Auditable metric/schema/entity knowledge and training-only SQL examples.

The data catalog comes from the imported MIND snapshot, never from evaluation
questions or model guesses. Unknown category names are not synthesized.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "data/mind/catalog.json"
DEFAULT_SOURCE = ROOT / "data/mind/source.json"
DEFAULT_TRAIN = ROOT / "eval/v2/train.json"
DEFAULT_DOCUMENTS = ROOT / "data/knowledge/catalog.jsonl"

CATEGORY_ALIASES = {
    "autos": ["汽车", "车辆", "车讯"], "entertainment": ["娱乐", "娱乐新闻"],
    "finance": ["财经", "金融", "经济"], "foodanddrink": ["美食", "饮食", "餐饮"],
    "health": ["健康", "养生"], "kids": ["儿童", "少儿"],
    "lifestyle": ["生活", "生活方式"], "movies": ["电影", "影片"],
    "music": ["音乐", "歌曲"], "news": ["新闻", "时事"],
    "sports": ["体育", "运动"], "travel": ["旅游", "旅行"],
    "tv": ["电视", "电视剧"], "video": ["视频"], "weather": ["天气", "气象"],
    "northamerica": ["北美"], "middleeast": ["中东"], "games": ["游戏"],
}
SUBCATEGORY_ALIASES = {
    "basketball_nba": ["NBA", "美国职业篮球"], "football_nfl": ["NFL", "美式橄榄球"],
    "baseball_mlb": ["MLB", "美国职棒"], "soccer": ["足球"],
    "newsworld": ["国际新闻", "世界新闻"], "newspolitics": ["政治新闻"],
    "newsus": ["美国新闻"], "newscrime": ["犯罪新闻"],
    "newsscienceandtechnology": ["科技新闻", "科学技术"],
    "markets": ["市场", "金融市场"], "personalfinance": ["个人理财"],
    "stock-market": ["股票市场", "股市"], "nutrition": ["营养"],
    "mentalhealth": ["心理健康"], "fitness": ["健身"],
}


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def _values(value):
    if isinstance(value, dict):
        return sorted(str(x) for x in value)
    if isinstance(value, list):
        return sorted(set(str(x.get("name", x.get("value"))) if isinstance(x, dict) else str(x) for x in value))
    return []


def _alias_map(values, translations):
    aliases = {}
    for value in values:
        for alias in [value, value.replace("_", " ").replace("-", " "), *translations.get(value, [])]:
            aliases[alias.lower()] = value
    return aliases


def get_catalog(path=None) -> dict:
    """Return actual imported domains plus fixed business rules.

    Before import, ``ready`` is false and date/entity domains remain empty.
    This makes missing data explicit rather than substituting invented dates.
    """
    catalog_path = Path(path or DEFAULT_CATALOG)
    source_path = catalog_path.with_name("source.json")
    source, native = _read_json(source_path), _read_json(catalog_path)
    merged = {**source, **native}
    categories = _values(merged.get("categories", []))
    mapping = merged.get("category_subcategories", {})
    if not categories and isinstance(mapping, dict):
        categories = sorted(mapping)
    subcategories = _values(merged.get("subcategories", []))
    if not subcategories and isinstance(mapping, dict):
        subcategories = sorted({s for values in mapping.values() for s in _values(values)})
    digest = hashlib.sha256()
    for item in (source_path, catalog_path):
        if item.is_file():
            digest.update(item.name.encode())
            digest.update(item.read_bytes())
    return {
        **merged,
        "ready": bool(merged.get("date_min") and merged.get("date_max") and categories),
        "date_min": merged.get("date_min"), "date_max": merged.get("date_max"),
        "categories": categories, "subcategories": subcategories,
        "category_subcategories": mapping,
        "category_aliases": _alias_map(categories, CATEGORY_ALIASES),
        "subcategory_aliases": _alias_map(subcategories, SUBCATEGORY_ALIASES),
        "schema_version": "mind_rec_daily_v2",
        "dataset_snapshot": digest.hexdigest(),
        "view": "analytics_v2.rec_daily",
        "fields": {
            "event_date": "DATE, date as logged in MIND; source timezone unspecified",
            "split": "TEXT, upstream MIND-small train or dev split",
            "category": "TEXT, news.tsv category",
            "subcategory": "TEXT, news.tsv subcategory",
            "impressions": "BIGINT, count of candidate news-label tokens in behaviors.tsv impressions",
            "clicks": "BIGINT, sum of positive (1) candidate labels",
        },
        "metrics": ["impressions", "clicks", "ctr"],
        "time_basis": "source_logged", "timezone": "source_logged",
        "catalog_path": str(catalog_path),
        "source_path": str(source_path),
    }


def _document(doc_id, kind, title, text, source, **metadata):
    return {"id": doc_id, "type": kind, "title": title, "text": text,
            "source": source, "metadata": {"sample_set": "knowledge", **metadata}}


def load_training_examples(path=None) -> list[dict]:
    """Read only the explicitly supplied train file; reject held-out families."""
    train_path = Path(path or DEFAULT_TRAIN)
    data = _read_json(train_path)
    cases = data if isinstance(data, list) else data.get("cases", data.get("examples", []))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Frozen training examples are missing or empty")
    result = []
    seen = set()
    for case in cases:
        family = str(case.get("family", ""))
        split = case.get("split", case.get("sample_set", "train"))
        if split != "train" or not family.startswith("TRAIN_"):
            raise ValueError("Only frozen TRAIN_ families may enter the retrieval index")
        if case.get("expected_status", "answered") not in {"answered", "no_data"}:
            continue
        case_id = str(case.get("id", case.get("case_id", "")))
        if not case_id or case_id in seen:
            raise ValueError("Training IDs must be nonempty and unique")
        seen.add(case_id)
        question = case.get("question")
        plan = case.get("gold_plan", case.get("gold_spec", case.get("plan", case.get("spec"))))
        sql = case.get("gold_sql", case.get("reference_sql", case.get("sql")))
        if not isinstance(question, str) or not isinstance(plan, dict) or not isinstance(sql, str):
            raise ValueError(f"Training example {case_id} needs question, gold_plan and gold_sql")
        result.append(_document(
            "example:" + case_id, "example", question,
            "训练示例（仅供语义与SQL形状参考，不是当前问题的答案）\n问题：" + question +
            "\n已确认计划：" + json.dumps(plan, ensure_ascii=False, sort_keys=True) +
            "\n参考SQL：\n" + sql,
            str(train_path) + "#" + case_id, sample_set="train", family=family,
            case_id=case_id, gold_plan=plan,
        ))
    return result


def build_documents(catalog_path=None, train_path=None, output_path=None, min_examples=24):
    catalog = get_catalog(catalog_path)
    if not catalog["ready"]:
        raise ValueError("Import the real MIND snapshot and catalog before indexing")
    source = catalog["catalog_path"]
    docs = [
        _document("metric:impressions", "metric", "曝光量 impressions", "曝光、展示、候选曝光量、impressions。SUM(impressions)。MIND behaviors.tsv impressions每个新闻ID-0/1候选标签计一条候选曝光；不是会话数、用户数，也不是全量线上日志。", source),
        _document("metric:clicks", "metric", "点击量 clicks", "点击、点击量、点击次数、clicks。SUM(clicks)，MIND候选标签中label=1的总数，不是历史点击序列长度，也不支持去重用户数。", source),
        _document("metric:ctr", "metric", "点击率 CTR", "CTR、点击率、候选样本点击标签率。SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)。先汇总分子分母，不得AVG每日CTR。曝光为零返回NULL，不适用；没有匹配行返回无数据。MIND-small是抽样研究数据，指标仅为样本内候选点击标签率，不能当作生产线上CTR或位置因果效应。", source),
        _document("schema:view", "schema", "授权聚合视图", "只可查询 analytics_v2.rec_daily(event_date, split, category, subcategory, impressions, clicks)。一行是原数据记录日期×train/dev数据分割×新闻大类×子类别。表内只有聚合指标，不提供用户、新闻正文、设备或个人字段。", source),
        _document("schema:dates", "schema", "时间范围与时区", "event_date为MIND原日志日期，time_basis=source_logged。源数据未声明时区，不能自行当作UTC或Asia/Shanghai转换。用户给出的两个日期默认包含首尾，SQL绑定[start_date,end_date)右开边界。实际日期范围：" + str(catalog["date_min"]) + "至" + str(catalog["date_max"]) + "。数据split范围：" + json.dumps(catalog.get("splits", {}), ensure_ascii=False), source),
        _document("schema:split", "schema", "MIND数据分割", "split=train训练数据、training set；split=dev验证数据、validation set。这里是上游数据集分割字段，和问答评测集train/dev/test是两套不同概念。未过滤split时汇总已导入train与dev；指定训练集或验证集必须绑定相应split参数。", source),
        _document("schema:dimensions", "schema", "统计维度与粒度", "整体不分组；每天、按日、日趋势按event_date分组；各新闻类别、大类、栏目按category分组；子类别、细分类按subcategory分组。可按日期+类别组合。类别参数必须来自当前导入catalog；category与subcategory配对关系也按catalog校验。", source),
        _document("schema:ranking", "schema", "排序与Top N", "Top N、前N名、排名：按明确的指标升序或降序排序并加LIMIT，上限200。多个指标时必须明确排序指标。按日趋势按event_date升序，排名类别按指标排序并用维度列打破并列。LIMIT只限制返回结果，不替代statement_timeout扫描预算。", source),
        _document("schema:execution", "schema", "受限查询与参数", "仅接受授权单个SELECT，日期与split/category/subcategory采用参数绑定。拒绝任意JOIN、CTE、子查询、多语句、DML、未授权表与任意函数。数据库只读角色、只读事务和statement_timeout独立限制执行。检索示例不是执行权限，不允许示例覆盖用户规格。", source),
    ]
    for field, description in catalog["fields"].items():
        docs.append(_document("schema:field:" + field, "schema", field, field + "：" + description, source))
    for category in catalog["categories"]:
        aliases = [alias for alias, value in catalog["category_aliases"].items() if value == category]
        children = _values(catalog["category_subcategories"].get(category, []))
        docs.append(_document("entity:category:" + category, "entity", category,
            "新闻大类 category=" + category + "。同义词：" + "、".join(aliases) +
            "。已导入子类别：" + ", ".join(children) + "。过滤使用category参数，不改变指标口径。",
            source, field="category", value=category, aliases=aliases))
    for subcategory in catalog["subcategories"]:
        aliases = [alias for alias, value in catalog["subcategory_aliases"].items() if value == subcategory]
        parents = [c for c, values in catalog["category_subcategories"].items() if subcategory in _values(values)]
        docs.append(_document("entity:subcategory:" + subcategory, "entity", subcategory,
            "新闻子类别 subcategory=" + subcategory + "。同义词：" + "、".join(aliases) +
            "。所属大类category=" + ", ".join(parents) + "。这是实际数据字段值，不是单篇新闻标题。",
            source, field="subcategory", value=subcategory, categories=parents, aliases=aliases))
    examples = load_training_examples(train_path)
    if len(examples) < min_examples:
        raise ValueError(f"Need at least {min_examples} frozen training examples; found {len(examples)}")
    docs.extend(examples)
    docs.sort(key=lambda d: d["id"])
    if len({d["id"] for d in docs}) != len(docs):
        raise ValueError("Knowledge document IDs must be unique")
    output = Path(output_path or DEFAULT_DOCUMENTS)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes("".join(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n" for d in docs).encode("utf-8"))
    return docs
