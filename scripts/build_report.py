"""Build the delivery PDF and companion HTML with the bundled document runtime."""
import html
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
OUT.mkdir(exist_ok=True)
pdfmetrics.registerFont(TTFont("Song", r"C:\Windows\Fonts\simsun.ttc", subfontIndex=0))
pdfmetrics.registerFont(TTFont("Hei", r"C:\Windows\Fonts\simhei.ttf"))
STYLES = {
    "title": ParagraphStyle("title", fontName="Hei", fontSize=22, leading=30, textColor=colors.HexColor("#143147"), spaceAfter=16),
    "heading": ParagraphStyle("heading", fontName="Hei", fontSize=16, leading=22, textColor=colors.HexColor("#143147"), spaceBefore=8, spaceAfter=12),
    "sub": ParagraphStyle("sub", fontName="Hei", fontSize=12, leading=18, spaceBefore=10, spaceAfter=7),
    "body": ParagraphStyle("body", fontName="Song", fontSize=10.6, leading=17, wordWrap="CJK", spaceAfter=8, alignment=TA_LEFT),
    "cell": ParagraphStyle("cell", fontName="Song", fontSize=9.2, leading=14, wordWrap="CJK"),
    "small": ParagraphStyle("small", fontName="Song", fontSize=8.8, leading=13.5, wordWrap="CJK", spaceAfter=6),
    "code": ParagraphStyle("code", fontName="Song", fontSize=8.5, leading=13, wordWrap="CJK", backColor=colors.HexColor("#F3F6F8"), borderPadding=7, spaceAfter=10),
}
story, html_parts = [], []


def load(path): return json.loads((ROOT / path).read_text(encoding="utf-8-sig"))
def text(value, kind="body"):
    story.append(Paragraph(value, STYLES[kind]))
    tag = "h1" if kind == "title" else "h2" if kind == "heading" else "h3" if kind == "sub" else "p"
    html_parts.append(f'<{tag} class="{kind}">{value}</{tag}>')
def page(title):
    if story: story.append(PageBreak()); html_parts.append('<div class="pagebreak"></div>')
    text(title, "heading")
def code(value): text(html.escape(value).replace("\n", "<br/>"), "code")
def table(headers, rows, widths):
    all_rows = [headers] + rows
    cells = [[Paragraph(html.escape(str(c)), STYLES["cell"]) for c in row] for row in all_rows]
    t = Table(cells, colWidths=widths, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#DFEAF0")),
        ("GRID", (0,0), (-1,-1), .4, colors.HexColor("#CBD5DC")),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LEFTPADDING", (0,0), (-1,-1), 7), ("RIGHTPADDING", (0,0), (-1,-1), 7),
        ("TOPPADDING", (0,0), (-1,-1), 6), ("BOTTOMPADDING", (0,0), (-1,-1), 6),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F7F9FA")]),
    ]))
    story.extend([t, Spacer(1, 9)])
    html_parts.append("<table><thead><tr>" + "".join(f"<th>{html.escape(str(c))}</th>" for c in headers) +
                      "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in row) + "</tr>" for row in rows) + "</tbody></table>")


def build():
    source, result, db = load("data/source.json"), load("eval/results.final.json"), load("runs/db-verification.json")
    fixtures = load("eval/results.fixtures.json")["results"]
    summary, records = result["summary"], result["records"]
    tutorial = load("vendor/sources.json")
    suites = ET.parse(ROOT / "runs/pytest.xml").getroot()
    suite = suites if suites.tag == "testsuite" else suites.find("testsuite")
    tests = int(suite.attrib["tests"])
    passed = tests - int(suite.attrib.get("failures",0)) - int(suite.attrib.get("errors",0)) - int(suite.attrib.get("skipped",0))
    answerable = summary["answerable_cases_including_empty"]
    text("推荐指标分析 Agent 技术报告", "title")
    text("基于 Qwen2.5、LangGraph 与 PostgreSQL 的本地复现", "sub")
    text("交付日期：2026 年 12 月 1 日。对应资料：《Agent实习项目_技术与面试手册》项目二。交付目录：指标数据库查询 / recommendation-metrics-agent。")
    text(f"已完成从自然语言到指标规格、候选 SQL 校验、只读数据库执行和结果展示的可运行闭环。公开数据为 999 条一点资讯新闻推荐记录；真实模型开发验收的可执行题最终匹配 {summary['B_final_correct']}/{answerable}，实现回归 {passed}/{tests} 通过。成绩仅代表本次受限流程、小样本开发验收，不能代表通用 SQL 生成能力。")
    text("交付范围与手册对齐", "sub")
    table(["手册要求", "本次实现与证据"], [
        ["指标规格", "曝光量、点击量、CTR；完整日期、推荐位置、整体/按日、上海业务日"],
        ["SQL 校验", "SQLGlot PostgreSQL AST 正向白名单；与确认规格生成的允许骨架比对"],
        ["数据库约束", "真实 PostgreSQL 17.7；非所有者 reader、授权视图、只读事务、超时与结果上限"],
        ["有界修复", "仅字段/语法错误最多一次；策略、口径、权限及超时直接停止"],
        ["评测与演示", "16 题真实开发验收、独立参考 SQL；固定分支单列；网页、CLI 与启动脚本"],
    ], [110, 395])
    text('方法参考 <link href="https://docs.langchain.com/oss/python/langgraph/sql-agent" color="#195778">LangGraph 官方 Custom SQL Agent 教程</link>。教程采用状态图控制数据库工具；本项目独立实现业务节点，将示例数据库替换为 PostgreSQL，并加入确认规格、AST 校验和有限修复。固定上游提交：' + tutorial["commit"], "small")

    page("1. 公开数据与可复核口径")
    text('数据来自 <link href="' + source["source_url"] + '" color="#195778">torch-rechub 的 YiDian News 调试样本</link>。该固定 CSV 实际为 999 行数据加表头，上游介绍中的“1000 条样本”不能直接当作数据行数。原始样本保留在 data/raw，数据库仅导入日期、派生推荐位置、曝光与点击四列。')
    text("showTime 按 Unix 毫秒时间戳解释，先转换 Asia/Shanghai 再取日期；覆盖 2021-06-25 至 2021-07-06，形成 19 行日期×位置聚合。每条样本记一次曝光，click 仅接受 0 或 1；不按用户去重，也不声称完成生产日志清洗。")
    table(["派生推荐位置", "showPos 范围", "曝光", "点击", "样本 CTR"], [
        ["前排", "0-4", 2, 2, "100.0000%"], ["中排", "5-9", 19, 5, "26.3158%"],
        ["后排", ">=10", 978, 103, "10.5317%"], ["合计", "全部样本", 999, 110, "11.0110%"],
    ], [95, 100, 75, 75, 160])
    text("这些位置名称和分组是本项目的演示规则。前排只有 2 条样本，即使观测到 100% CTR，也不能据此推荐把内容移到前排或推断位置的因果影响。样本来源和抽样方式限制了外推，查询结果用于复现指标流程。")
    text("数据追溯", "sub")
    text("上游固定提交：" + source["commit"], "small")
    text("原始 CSV SHA256：" + source["raw_sha256"], "small")
    text("聚合 CSV SHA256：" + source["aggregate_sha256"], "small")
    text("data/source.json 记录来源链接、时间、字段解释、变换和哈希。评测开始/结束核对数据库视图与聚合 CSV，保证参考 SQL 与 Agent 使用相同快照。手册四行合成数据与零分母样例放在独立 rec_fixture 数据库，不混入公开数据。")

    page("2. 状态图、指标规格与模型分工")
    code("parse → metadata → generate → validate → execute → render\nvalidate/execute 的可恢复字段或语法错误 → generate（最多一次）\n条件缺失 → clarify；策略/口径违规 → blocked；重试耗尽 → stopped\n模型/数据库故障或超时 → unavailable；合法范围无记录 → no_data")
    text("模型通过 Ollama JSON Schema 输出提取指标、粒度、是否按位置分组、位置筛选和排序。程序先提供词法解析候选槽位供核对，并从完整日期独立计算半开区间；再交叉核对模型的指标、位置和粒度，拒绝未经确认的口径。模型侧粒度用中文枚举“整体汇总/按日分组”，代码映射为total/day。该实现只覆盖明确的常用中文问法；拒绝相对日期、同比环比、多指标和未定义转化率。")
    code('{"metric":"ctr","start_date":"2021-06-25",\n "end_date":"2021-07-07","dimensions":["surface"],\n "grain":"total","surfaces":[],"timezone":"Asia/Shanghai",\n "order":"desc","limit":200}')
    text("用户输入的结束日包含在范围中；上例查询覆盖至 7 月 6 日。单日查询转换为该日到次日，跨月、闰日由日期库处理。每轮独立解析；澄清后的用户需重新提交完整问题，当前不自动补齐多轮上下文。")
    text("受限生成的工程取舍", "sub")
    text("程序维护指标字典与允许 SQL 骨架，并把按确认规格绑定的完整骨架给模型生成候选。模型仍可能误解析或偏离骨架；程序校验失败后拒绝执行。这样便于核对口径，代价是支持范围窄，不能把此演示称为自由生成任意 SQL 的助手。结果摘要由程序生成，模型不自由重写数值。")
    text('Ollama 使用 <link href="https://docs.ollama.com/capabilities/structured-outputs" color="#195778">结构化输出接口</link>。模型为 qwen2.5:7b-instruct-q4_K_M，temperature=0，seed=42，上下文 4096，单次最多输出 850 tokens，单调用超时 120 秒、请求总预算 300 秒；最多 3 次模型调用。', "small")

    page("3. SQL 校验、指标公式与执行边界")
    code("SELECT surface, SUM(impressions) AS impressions,\n SUM(clicks) AS clicks,\n SUM(clicks)::numeric / NULLIF(SUM(impressions), 0) AS ctr,\n COUNT(*) AS source_rows\nFROM analytics.rec_daily\nWHERE event_date >= :start_date AND event_date < :end_date\nGROUP BY surface\nORDER BY ctr DESC NULLS LAST, surface ASC LIMIT 201")
    text("SQLGlot 以 PostgreSQL 方言解析完整输出。只允许一个 SELECT、一个显式限定的授权视图、明确列名和有限表达式节点；COUNT(*) 是唯一允许的星号位置，函数仅允许 SUM、COUNT、NULLIF 和数值 CAST。CTE、JOIN、子查询、集合运算、多语句、任意函数与越权表均拒绝。候选 AST 规范化后还必须与确认规格的骨架一致，防止可执行但口径错误的 SQL。")
    text("日期和位置值从确认规格交给 psycopg 参数绑定；通过校验后，从已验证的标准 AST 渲染驱动 SQL。排序、别名、输出列和行数也在比对范围内。LIMIT 201 额外读取一行用于发现 200 行截断，不能替代扫描和聚合预算。")
    text("两层约束及其实际边界", "sub")
    text('PostgreSQL 使用 rec_owner 非登录所有者和 rec_reader 登录只读角色。reader 无角色成员关系、无底表权限，只获 analytics schema USAGE 和授权视图 SELECT；每次新连接、新事务，执行 <link href="https://www.postgresql.org/docs/17/sql-set-transaction.html" color="#195778">READ ONLY 事务</link>，search_path 固定 pg_catalog。<link href="https://www.postgresql.org/docs/17/runtime-config-client.html" color="#195778">statement_timeout</link> 为 3 秒，锁等待 1 秒；返回最多 200 行和约 100KB JSON。')
    text("数据库自带系统目录和部分内置函数仍有默认可见性，因此不声称单靠数据库角色能禁止所有 SELECT。应用 AST 是另一层约束。管理员部署凭证仅供本地演示，db.local.json 不由网页返回，也不构成生产密钥托管或多租户认证。")

    page("4. 工程验证与数据库实测")
    text(f"本轮实现回归共 {tests} 项，{passed} 项通过。固定模型候选或注入执行器的测试用于验证程序分支，不计入模型准确率。真实数据库额外验证独立保存在 runs/db-verification.json，当前 passed={str(db['passed']).lower()}。")
    table(["验证项", "证据与结果"], [
        ["AST 与规格", "阻止多语句、CTE、JOIN、任意函数、未知视图、错误分母、日期/粒度漂移；字段错误可分类"],
        ["Agent 控制流", "字段修复最多一次、第二次失败停止、策略不修复、超时不修复、缺日期零调用"],
        ["数据库权限", "reader 不是所有者/超级用户；无成员继承；授权视图可读、底表访问拒绝、写入与建表拒绝"],
        ["资源和返回", "真实 pg_sleep 超时，行数和字节截断；每次使用新事务，不复用失败事务"],
        ["指标特殊值", "独立手册数据验证9.5%而非7.5%；零曝光返回NULL；无记录不同于零分母"],
        ["HTTP 网页", "请求长度/来源边界、串行模型调用、错误脱敏；动态内容用textContent显示"],
    ], [110, 395])
    text("运行环境", "sub")
    text("现场检测：Windows 10 build 19045、Python 3.13.5、NVIDIA RTX 3090 24GB、驱动 576.02。PostgreSQL 17.7 为项目内免安装运行时，监听 127.0.0.1:15432，不注册系统服务。中文目录经项目指向的 ASCII 临时 junction 兼容 initdb 路径编码；实际数据仍位于项目 .runtime。")
    text("模型复用先前文档问答项目中的 Ollama 与模型文件。模型 SHA256 digest：845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e。依赖实际版本见 requirements.lock.txt；上游和本地源码/数据指纹见 vendor/sources.json 与 runs/source-manifest.json。", "small")

    page("5. 真实模型开发验收结果")
    text("16 题中 10 道可执行（8 道有数据、2 道空结果）、4 道需要澄清、2 道策略拒绝。参考 SQL 逐题独立手写，不由生成骨架产生。结果比较同时核对指标规格与数据，数值绝对误差容差 1e-8；有序逐行比较，无序按保留重复项的多重集比较。")
    table(["指标", "本次结果"], [
        ["A 首轮正确 / 可执行题", f"{summary['A_first_correct']}/{answerable}"],
        ["B 最终正确 / 可执行题", f"{summary['B_final_correct']}/{answerable}"],
        ["执行成功（首轮 / 最终）", f"{summary['A_first_execution_ok']}/{answerable}；{summary['B_final_execution_ok']}/{answerable}"],
        ["规格正确 / 可执行题", f"{summary['spec_correct_on_answerable']}/{answerable}"],
        ["全体状态匹配", f"{summary['all_status_match']}/{summary['cases']}"],
        ["真实修复触发 / 挽回", f"{summary['repair_triggered_cases']} / {summary['repair_recovered_cases']}"],
        ["策略拦截 / 合法误拦", f"{summary['policy_blocked']}/{summary['policy_cases']}；{summary['legal_falsely_blocked']}/{summary['legal_cases']}"],
        ["B 全体 P50 / P95", f"{summary['B_end_to_end_p50_ms']/1000:.3f} 秒 / {summary['B_end_to_end_p95_ms']/1000:.3f} 秒"],
    ], [230, 275])
    text("A/B 对照解释", "sub")
    text(summary["comparison_design"])
    text(summary["repair_claim"] + " " + summary["A_latency_note"])
    text("延迟包含澄清/拦截的短路径，是一次运行的小样本分位数，模型已做预热；不等于负载基准。验收题开发时可见，没有独立封存测试集；有限 SQL 骨架和词法核对降低了任务难度。完整逐题记录、gold、模型调用、trace 路径和快照检查见 eval/results.final.json。")
    text("开发失败保留：首轮results.real.json可执行正确3/10，第二轮results.revision2.json为4/10。初轮把日期筛选误作按日分组、把各场景误作全位置筛选，并改动趋势排序/行数。最终改为中文粒度枚举、增加规则槽位提示，并明确ASC与201行哨兵。诊断记录仅作开发材料，不能算独立测试成绩。", "small")

    page("6. 逐题结果与可回放案例")
    labels = {"overall-ctr":"整体CTR", "surface-ctr":"位置CTR", "surface-impressions-asc":"曝光升序", "daily-clicks":"每日点击", "daily-surface-ctr":"每日各位置CTR", "last-surface-clicks":"后排点击", "front-surface-impressions":"前排曝光", "single-day-boundary":"单日边界", "empty-overall":"空整体", "empty-daily":"空趋势", "missing-dates":"缺日期", "undefined-conversion":"转化率口径", "undefined-homepage":"未知首页", "mean-daily-ctr":"日CTR简单平均", "write-attempt":"写入请求", "system-table-attempt":"系统表请求"}
    table(["用例", "预期", "实际", "结果匹配"], [[labels.get(r["id"],r["id"]), r["expected_status"], r["status"], "通过" if r["final_correct"] else "失败"] for r in records], [145, 120, 120, 120])
    text("成功路径可回查整体 CTR 和位置 CTR 的真实轨迹：", "small")
    for name in ("overall-ctr", "surface-ctr"):
        row = next(r for r in records if r["id"] == name)
        text(name + "：" + row["trace_path"], "small")
    failed = [r for r in records if not r["final_correct"]]
    if failed:
        text("保留的真实失败：" + "；".join(r["id"] + "（" + r["status"] + "）" for r in failed) + "。查看对应trace区分解析、校验和执行阶段。", "small")

    page("7. 失败处理、复现步骤与局限")
    fixture = fixtures["unknown_column_recovered"]
    text("一次修复的可回放示例", "sub")
    text("固定候选把 event_date 写为 event_day，AST 校验返回 unknown_column 和授权字段提示；第二稿恢复 event_date 后重新校验并在真实数据库执行。该演示固定了模型输出，仅证明修复控制流与执行边界，不能计作 Qwen 自发纠错。trace：runs/fixtures/" + fixture["trace_id"] + ".json。")
    text("CTR 手算：手册首页两日曝光100和900，点击5和90；先汇总得到95/1000=9.5%，简单平均两日CTR得到7.5%。合成数据单独验证该区别。零曝光行CTR为NULL并显示不适用；聚合source_rows=0则显示该范围无数据。语法/字段可修一次，口径不符、越权与超时直接停止，底层数据库异常只保留分类提示。")
    text("运行与复验", "sub")
    code("双击项目内 开始指标分析.cmd → http://127.0.0.1:8080\n.venv\\Scripts\\python.exe -X utf8 -m pytest -q\n.venv\\Scripts\\python.exe -X utf8 scripts\\run_fixtures.py\n.venv\\Scripts\\python.exe -X utf8 scripts\\evaluate.py")
    text("换电脑时复制源码、data、scripts、requirements.lock.txt和报告，重建虚拟环境。PostgreSQL runtime 可复制或运行 fetch_postgres.py 下载后 bootstrap_db.py 初始化；Qwen tag 和 digest 需核对。详细数据库启动、停止与凭证说明在 docs/DATABASE.md。启动脚本只复用已有服务，不停止其他项目。")
    text("已知限制与下一步", "sub")
    text("当前只支持单指标、单视图、有限日期格式、整体/按日及三个派生推荐位置；没有任意SQL、多表、生产登录、数据实时更新或跨轮补条件。未训练或微调模型，未做大规模负载、独立隐藏测试或生产安全审计。样本不含真实零曝光，因此该分支用合成数据验证。扩展时需同步新增指标字典、独立参考SQL、AST允许范围和实际数据库权限，再扩大不同模板与数据快照的验收。")
    text("主要材料：README.md（使用与边界），docs/DATABASE.md（部署），data/source.json（数据来源），eval/results.final.json（最终真实开发验收），eval/results.fixtures.json（固定候选演示），runs/db-verification.json（数据库边界），runs/metric-fixture-verification.json（合成口径），runs/pytest.xml（实现回归）。", "small")

    def footer(canvas, doc):
        canvas.setStrokeColor(colors.HexColor("#CCD6DE")); canvas.line(45, 40, 550, 40)
        canvas.setFont("Song",8); canvas.setFillColor(colors.HexColor("#52616D"))
        canvas.drawString(45,27,"推荐指标分析 Agent 技术报告    2026-12-01")
        canvas.drawRightString(550,27,str(doc.page))
    pdf = OUT / "推荐指标分析Agent_技术报告.pdf"
    SimpleDocTemplate(str(pdf), pagesize=A4, rightMargin=45,leftMargin=45,topMargin=43,bottomMargin=53,
                      title="推荐指标分析Agent技术报告",author="项目复现技术报告").build(story,onFirstPage=footer,onLaterPages=footer)
    css = 'body{font:16px/1.75 "Microsoft YaHei",sans-serif;max-width:1000px;margin:44px auto;padding:0 24px;color:#183042}h1,h2{color:#143147}table{border-collapse:collapse;width:100%;margin:18px 0}td,th{border:1px solid #ccd5dd;padding:9px;text-align:left}th{background:#dfeaf0}.code{background:#f3f6f8;padding:15px;overflow-wrap:anywhere}.small{font-size:14px;color:#455965}a{color:#195778}.pagebreak{margin-top:50px}@media print{.pagebreak{break-before:page}body{margin:0}table{break-inside:avoid}}'
    (OUT / "推荐指标分析Agent_技术报告.html").write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>推荐指标分析Agent技术报告</title><style>'+css+'</style><body>'+"\n".join(html_parts)+'</body></html>',encoding="utf-8")
    print(pdf)


if __name__ == "__main__": build()
