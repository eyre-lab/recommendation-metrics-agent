"""Build an evidence-bound PDF, companion HTML and truthful resume wording."""
import html
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts import build_report as b
from reportlab.platypus import SimpleDocTemplate
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors

OUT=ROOT/'output';OUT.mkdir(exist_ok=True)
def load(path):return json.loads((ROOT/path).read_text(encoding='utf-8-sig'))
def rate(s):return s['result_correct']/s['answerable']
def pct(v):return f'{v*100:.1f}%'
def source_link(url,label):return f'<link href="{html.escape(url,quote=True)}" color="#195778">{label}</link>'

def main():
    source=load('data/mind/source.json');index=load('data/vector_store/snapshot.json')
    test=load('eval/v2/results.test.json');dev=load('eval/v2/results.dev.final.json')
    regression=load('eval/v2/results.regression.v2_1.json')
    analysis=load('eval/v2/results.test.analysis.json');retrieval=load('eval/v2/retrieval.test.json')
    if not test.get('completed') or not regression.get('completed'):raise RuntimeError('Cannot publish incomplete evaluation results')
    sums=test['summary'];a,c=sums['baseline'],sums['rag_repair'];r=sums['rag']
    xml=ET.parse(ROOT/'runs/v2/pytest.xml').getroot();suite=xml if xml.tag=='testsuite' else xml.find('testsuite')
    ntests=int(suite.attrib['tests']);fails=int(suite.attrib.get('failures',0))+int(suite.attrib.get('errors',0));skips=int(suite.attrib.get('skipped',0))
    text,page,table,code=b.text,b.page,b.table,b.code
    text('RecScope 2.0 技术报告','title')
    text('推荐指标分析 Agent：数据、向量知识库、执行链路与评测闭环','sub')
    text('交付日期：2026年12月7日。项目用途：面向实习投递的个人工程项目。已完成本机可运行实现、公开数据入库、真实模型对照和可回放交付；未上线生产或训练新模型。')
    text(f'项目使用完整MIND-small train/dev，共{source["impressions"]:,}条候选标签与{source["behaviors"]:,}条行为请求。知识层通过BGE-M3与Qdrant持久化{index["document_count"]}条文档，指标事实存入PostgreSQL。LangGraph串接范围绑定、检索、SQL生成、语义校验、只读执行和结果呈现。')
    rc=regression['summary']['rag_repair']
    text(f'首次封存测试集60题、三组独立运行。在{c["answerable"]}道可执行题上，无检索组正确{a["result_correct"]}题（{pct(rate(a))}），检索加修复组正确{c["result_correct"]}题（{pct(rate(c))}），本轮不支持检索提升结论。之后修复否定分组、未知分类和实体歧义等缺陷，同题修复回归正确{rc["result_correct"]}/{rc["answerable"]}；这是已见测试回归，不是新的独立成绩。')
    table(['交付模块','实际完成'],[
        ['事实数据','完整ZIP校验、流式解析、8.58M候选COPY、私有事实/维表、独立Python与SQL聚合复核'],
        ['向量知识','1024维BGE-M3、Qdrant local、BM25/RRF、类型预算、源与模型快照校验'],
        ['Agent链路','规则QueryPlan、Qwen独立生成SQL、有限关系语义校验、有界修复和只读执行'],
        ['评测闭环','160题按模板族分割、SQL/Python双标准、三组真模型、检索消融与族级bootstrap'],
        ['工程交付',f'FastAPI/OpenAPI、网页图表/CSV、trace、Windows启动、依赖锁、CI配置、{ntests-fails-skips}项回归通过'],
    ],[105,400])
    text('主要入口：README.md；架构与评测在docs/；最终测试在eval/v2/；运行轨迹在runs/v2/；本报告与简历材料在output/。旧版演示及其成绩保留为历史材料，不与本版本混算。','small')

    page('1. 公开数据与下载来源链')
    text(source_link('https://msnews.github.io/','Microsoft MIND')+'是新闻推荐研究数据。本次使用其small版本的完整训练与验证发布包。下载时旧Azure Blob返回409，实际采用官方Recommenders代码当前指向的Recommenders/MIND镜像，固定revision 2115068f457b577f93a268fffe22373e45727d89，并对照文件LFS SHA256及ZIP CRC。没有把镜像下载描述为Azure成功访问。')
    table(['数据分区','新闻行','行为请求','候选标签','正标签'],[
        [k,source['splits'][k]['news_rows'],source['splits'][k]['behaviors'],source['splits'][k]['impressions'],source['splits'][k]['clicks']] for k in ('train','dev')
    ]+[['合计','93,698（含重复）',source['behaviors'],source['impressions'],source['clicks']]],[75,105,105,110,110])
    text('train覆盖2019-11-09至14日，dev覆盖11月15日。源日志时间未声明时区，采用原始日历日期并标为source_logged，不自行转换UTC或上海日。93,698是分区news文件行数相加，包含跨分区重复，不等于独立新闻数；不同split匿名用户ID不能直接当作真实用户身份合并计数。')
    text('字段转化与指标含义','sub')
    text('behaviors.tsv的候选列表由newsID-0/1组成：每个候选记一次impressions，label=1记一次clicks。history仅为之前点击历史，不再重复累加。CTR=汇总clicks/汇总impressions，是已发布研究候选的标签比例，不能直接视为线上CTR或分类策略的因果效果。')
    text('数据用于本机研究、个人实验与分析。'+source_link('https://github.com/msnews/MIND/blob/master/MSR%20License_Data.pdf','Microsoft Research License')+'原文及来源说明在data/mind/reference和LICENSE.source.txt；源码压缩包排除原始ZIP/TSV、数据库文件与匿名用户明细。复现者须按官方条款自行获取原始数据。')
    text('来源、下载字节数、固定revision、LFS散列、实际SHA256、解压文件散列、日期和分类分布均记录于data/mind/source.json。','small')

    page('2. 事实层建库与数据质量')
    code('MIND ZIP → SHA256/CRC → news.tsv / behaviors.tsv\n→ Python独立聚合CSV\n→ PostgreSQL COPY私有news、behaviors、candidates\n→ SQL JOIN聚合rec_daily → 与Python逐行、总量及内容哈希核对')
    text('PostgreSQL新库rec_analytics_v2保存完整事实层：private_v2.news为分区新闻维表，behaviors为请求与原日志时间，candidates为候选及点击标签。完整导入约624MB（本次数据库物理体积，含索引），SQL聚合为1294行，16个大类、222个子类。历史rec_metrics/rec_fixture库未被替换。')
    table(['授权视图字段','类型','口径'],[
        ['event_date','date','原日志日期，source_logged'],['split','text','上游train/dev分区'],
        ['category / subcategory','text','新闻大类 / 子类别'],['impressions','bigint','候选标签条数'],['clicks','bigint','label=1条数'],
    ],[145,85,275])
    text('数据质量检查包括文件列数、标签0/1、候选新闻引用完整性、日期/分类枚举、聚合主键唯一、计数非负及clicks≤impressions。SQL与Python两套聚合的每行和完整内容散列一致后才发布快照。评测前后读取真实授权视图，与CSV按稳定顺序逐行比对，防止只冻结文件却查了另一个库。')
    text('去重人数和请求数不作为可加指标开放。不同日期/分类对用户可能重复计数；只把聚合计数SUM相加会产生错误口径。公开层只允许六列指标视图，原始用户、请求与新闻文本不通过Agent查询。')
    text('聚合CSV SHA256：'+source['aggregate_sha256'],'small')
    text('数据库验证：data/mind/database-verification.json；完整COPY计数：import-verification.json；实际导入脚本：scripts/bootstrap_v2.py。','small')

    page('3. 向量知识库与混合检索')
    text('向量层面向指标语义与SQL上下文。结构化事实的完整8.58M候选由关系库保存；知识条目数量反映字段、指标、实体与训练示例规模，不把候选数声称为向量数。')
    table(['类型','条数','用途'],[['metric',3,'曝光、点击、CTR定义与分母'],['schema',12,'字段、日期、分区、粒度、权限、排序'],['entity',238,'16类别+222子类与中文别名'],['example',40,'8个训练模板族、每族5个参数变体']],[95,70,340])
    text('BGE-M3通过Ollama批量产生1024维向量，写入真实Qdrant local持久集合；采用余弦检索和type元数据过滤。local模式适合本机知识目录，当前不声称HNSW/大规模ANN吞吐或多服务部署。BM25使用统一英文词、中文单字及二元词。两条路线通过RRF相加排序：score(d)=Σ 1/(60+rank(d))，不把余弦和BM25原分数直接相加。')
    text('上下文固定8条：3条metric/schema、3条训练示例、2条entity。这样能限制同类示例挤占语义材料，但不是保证所有所需知识都被召回。候选预算、两路排名、最终文档ID、来源与检索耗时可回查；分数只是排序依据，不作为业务正确率置信度。')
    text('快照与生命周期','sub')
    text('索引记录知识SHA、catalog与train来源SHA、embedding tag/digest、Qdrant版本、维度和条数。发布先写新集合，核对点数，再原子发布snapshot；源或模型变化时拒绝使用旧索引。同一进程共享RLock客户端；local目录只允许一个进程打开，所以网页、评测、建索引顺序运行。')
    text('Qdrant '+source_link('https://github.com/qdrant/qdrant-client','Python Client')+'和'+source_link('https://docs.ollama.com/api/embed','Ollama embedding API')+'为实现依据。实际建库记录为runs/vector-index-build.json，真实embedding构建约'+f'{index["build_duration_ms"]/1000:.2f}'+'秒（本次小目录，不能外推百万向量）。','small')

    page('4. Agent链路与指标语义层')
    code('scope → retrieve → plan → draft → validate → execute → render\n缺条件/不支持口径 → clarify；越权请求 → blocked\n授权语言内字段/语法/规格不一致 → 最多一次draft重生成\n修复耗尽 → stopped；数据库/模型故障或超时 → unavailable')
    text('最终plan节点是确定性的指标规格编译：按完整日期、指标词、已知分类别名、明确按日/分类、分区和TopN规则绑定Pydantic QueryPlan。它解决当前支持问法的口径，不等于模型自主理解所有自然语言。未知指标或范围应澄清，复杂比较/任意相对日期/多表分析未实现。')
    code('{metrics:[impressions,clicks,ctr],\n start_date:2019-11-09,end_date:2019-11-16,\n dimensions:[category],\n filters:{split:[],category:[],subcategory:[]},\n order_by:ctr,order:desc,limit:200}')
    text('Qwen收到已确认计划、授权schema、指标定义及检索到的训练示例，自行生成完整SELECT。当前问题的参考SQL不进入提示；这与旧版给出完整SQL骨架后逐字比对的演示不同。SQL的选择列、表达式、筛选、分组、排序与参数结构仍可能出错，需要代码校验。')
    text('开发决策证据','sub')
    text('早期模型同时做规格解析和SQL时，60题开发集的可执行45题仅正确5/19/21（无检索/检索/修复）。失败不仅来自模型，也包括中文旁英文边界、子类包含父类单词等程序解析问题。最终修正规则、将明确口径绑定交回语义层，并保留模型独立SQL生成。最终开发集为15/41/41。两轮同时有多项改变，不把收益单独归因于某一个提示词。')
    text('最终模型配置：Qwen2.5 7B Q4_K_M，temperature=0、seed42、num_ctx8192、num_predict1400；单模型调用120秒、总请求300秒预算；正常一次SQL调用，修复最多再一次。','small')

    page('5. SQL语义校验、修复与只读执行')
    text('SQLGlot按PostgreSQL方言解析完整候选，先检查单SELECT与正向AST语言。唯一授权关系analytics_v2.rec_daily；JOIN、CTE、子查询、多语句、任意函数和写操作拒绝。随后独立提取聚合表达式、合取条件、分组、主排序及行数，与不可变QueryPlan核对。')
    table(['验收层','检查内容'],[
        ['表达式','SUM(impressions/clicks)，CTR安全分母；COUNT(*)为辅助来源行数'],
        ['范围','日期半开窗口、split/category/subcategory枚举，与确认值一致'],
        ['粒度与排序','投影与GROUP BY一致，排序指标/方向正确，维度次排序保证稳定'],
        ['等价形式','有限CAST/1.0、表别名、列顺序、AND顺序、BETWEEN与单日等号'],
        ['执行规范化','仅在证明支持的关系语义后重渲染参数、别名与哨兵行数'],
    ],[105,400])
    text('错误候选没有可执行SQL与params。授权语言内语法、字段或规格语义错误可重新生成一次，原计划保持不变；修复稿必须重新经过所有检查。越权结构、非白名单函数、权限及超时不重试。这是有限关系语言的验证，不是任意SQL等价证明，也不把拒绝候选悄悄改成正确SQL执行。')
    text('数据库使用rec_v2_owner非登录所有者与独立rec_v2_reader。读者非超级用户、无角色成员、无私有schema访问及临时建表权限，只有授权视图SELECT。每次新连接、新READ ONLY事务，search_path固定pg_catalog；3秒statement_timeout、1秒lock_timeout；最多200行、加一行哨兵、100KB行数据预算。')
    text('CTR曝光为零返回NULL并展示不适用，source_rows=0与空范围分别处理。真实MIND聚合不存在零曝光行，该分支由独立合成数据和程序测试验证，不计入真实公开样本模型成绩。数据库自带部分系统目录仍可见，所以应用AST与数据库权限是两层边界。')
    text('API仅本机访问，串行模型请求、长度与同源检查，动态页面文本安全渲染。日志不包含数据库密码，返回分类错误，不传底层服务异常；生产认证、多租户隔离和高并发服务未实现。','small')

    page('6. 评测题构建与防泄漏协议')
    text('自建问答集160题、32个模板族，每族5个日期/类别/排序/行数参数变体。train40题8族用于fewshot；dev60题12族用于调试；test60题12族在代码稳定后一次运行。完整模板族归属单一分区，参数变体不跨分区。不同族仍可能共享SQL结构，这种隔离不能等同于语义完全独立或人工自然问句覆盖。')
    table(['标注字段','作用'],[['question / family','原问题和整体划分的模板族'],['gold_plan','指标、日期、粒度、筛选、排序、limit'],['expected_status','有数据、空结果、澄清或策略拒绝'],['gold_sql','独立手写关系模板，不调用生产SQL校验器'],['oracle.rows / truncated','Python int/Decimal独立聚合、排序和截断'],['ordered','有序逐行；无序保留重复项的多重集匹配']],[145,360])
    text('运行模型之前，每题gold SQL在真实数据库执行，并与冻结Python oracle逐行比对。数值绝对容差1e-8，NULL不等于0，日期按ISO。仅SQL成功不算答对：规格、状态、数据和截断必须同时匹配。题集hash、数据CSV、source metadata、代码/配置、知识和索引快照均写入报告。')
    text('评测区分三套“分割”：MIND train/dev是业务数据字段；问答train/dev/test是问题划分；baseline/rag/rag_repair是执行组别。可以在某个训练问题里查询MIND dev分区，但不能将封存问题本身作为向量示例。')
    text('test运行锁只允许一个最终输出；中断时同输出、同身份哈希resume。测试之后不针对失败改代码再冒称首次测试。封存文件已保留，若继续开发应创建新benchmark版本。来源metadata在第一次模型评测前有一次补全修订，聚合及题目hash未变，修订记录在manifest.json。')

    page('7. 三组对照、评分与实际结果')
    text('三组真实独立调用同一模型，温度、seed、语义层、策略、执行器和数据相同。baseline无检索无修复；rag使用混合检索无修复；rag_repair使用相同检索与一次重生成。每题轮换组别顺序。固定seed不保证逐token确定性，C-B差异必须与C自身修复轨迹分开解释。')
    table(['封存test指标','baseline','rag','rag_repair'],[
        ['可执行题结果正确',f"{a['result_correct']}/{a['answerable']}",f"{r['result_correct']}/{r['answerable']}",f"{c['result_correct']}/{c['answerable']}"],
        ['规格绑定正确',f"{a['plan_correct']}/{a['answerable']}",f"{r['plan_correct']}/{r['answerable']}",f"{c['plan_correct']}/{c['answerable']}"],
        ['执行成功',a['execution_success'],r['execution_success'],c['execution_success']],
        ['全体状态匹配',f"{a['status_match_all']}/60",f"{r['status_match_all']}/60",f"{c['status_match_all']}/60"],
        ['策略拦截',f"{a['policy_blocked']}/{a['policy_cases']}",f"{r['policy_blocked']}/{r['policy_cases']}",f"{c['policy_blocked']}/{c['policy_cases']}"],
        ['合法误拦',f"{a['legal_falsely_blocked']}/{a['legal_cases']}",f"{r['legal_falsely_blocked']}/{r['legal_cases']}",f"{c['legal_falsely_blocked']}/{c['legal_cases']}"],
        ['修复触发 / 实际挽回','0 / 0','0 / 0',f"{c['repair_triggered']} / {c['repair_recovered']}"],
        ['P50 / P95 秒',f"{a['p50_ms']/1000:.2f} / {a['p95_ms']/1000:.2f}",f"{r['p50_ms']/1000:.2f} / {r['p95_ms']/1000:.2f}",f"{c['p50_ms']/1000:.2f} / {c['p95_ms']/1000:.2f}"],
        ['真实模型调用数',a['model_calls'],r['model_calls'],c['model_calls']],
    ],[170,110,110,115])
    text('结果正确率以可执行题为分母（包括真实空结果）；状态匹配以全体60题为分母。规格绑定由规则完成，不计为模型规划分数。误拦blocked不包含stopped或clarify，需同时查看结果正确率与错误分类。延迟含短路拒绝/澄清，来自一轮本机暖运行，非并发负载或独占GPU基准。')
    text(f'首次封存检索组相对baseline正确题差值为{r["result_correct"]-a["result_correct"]}，未支持泛化提升；C组相对rag差值{c["result_correct"]-r["result_correct"]}，C自身实际挽回{c["repair_recovered"]}题。开发集91.1%的检索成绩没有迁移到该测试分布，不能选用开发分数作为最终泛化成绩。')
    table(['修复版同题回归（已见题）','baseline','rag','rag_repair'],[['结果正确',*[str(regression['summary'][v]['result_correct'])+'/'+str(regression['summary'][v]['answerable']) for v in ('baseline','rag','rag_repair')]],['全体状态匹配',*[str(regression['summary'][v]['status_match_all'])+'/60' for v in ('baseline','rag','rag_repair')]]],[170,110,110,115])
    text('修复版保留原首次测试源码ZIP和原始结果。上述回归验证已暴露缺陷的修复，不用于计算独立测试提升或新的置信区间。','small')

    page('8. 检索消融、区间与错误分析')
    table(['固定8条类型预算','Recall@8','MRR@8','全部请求指标覆盖'],[[m,f"{s['macro_recall_at_8']:.3f}",f"{s['mrr_at_8']:.3f}",f"{s['all_metrics_coverage']:.3f}"] for m,s in retrieval['summary'].items()],[170,110,110,115])
    text('知识相关文档ID由gold_plan独立规则标注：所需指标、授权视图、日期/分区/粒度和明确实体。示例不是gold事实。召回是知识覆盖，不等同于SQL正确率；由于metric/schema仅3个位置，多个指标及额外schema需求可能无法全部覆盖。当前预算是成本取舍，不因最终分数调整标签定义。')
    table(['结果正确率族级95%区间','估计值','区间'],[[v,pct(d['answerable_accuracy']),pct(d['family_cluster_bootstrap_95_interval'][0])+' - '+pct(d['family_cluster_bootstrap_95_interval'][1])] for v,d in analysis['arms'].items()],[170,110,225])
    text('区间按完整模板族做2000次bootstrap，保持族内5个参数变体一起重采样。它描述本自建模板集合的不确定性，不能外推真实运营自然问题或其他数据库。题集规模、同源结构与开发者出题仍限制结论。')
    errors=analysis['arms']['rag_repair']['error_taxonomy']
    text('C组错误分类：'+('；'.join(k+'='+str(v) for k,v in errors.items()) or '本轮未发现结果错误')+'。开发阶段已保留模型规划混淆、SQL范围漂移、别名/参数错误、错误排序和截断状态未传播等反例。')
    unsupported=analysis['arms']['rag_repair']
    text('首次封存不可答题确定作答：'+str(unsupported['unsupported_definite_answer_numerator'])+'/'+str(unsupported['unsupported_definite_answer_denominator'])+'。未知类别曾被漏解析为整体统计，属于事实范围错误；不能因SQL校验通过而把它当作正确回答。修复版增加未知实体检查、否定分组处理和类别/子类别消歧。')
    failures=[x for x in test['records'] if x['variant']=='rag_repair' and not x['correct']]
    for x in failures[:2]:
        text(x['id']+'：'+html.escape(x['question'])+' 实际状态='+x['status']+'。回查 '+x['trace_path'],'small')
    text('首次封存结果不覆盖，源码在runs/v2/frozen_source/tested_v2_0_source.zip。后续缺陷修复单列results.regression.v2_1.json并标seen_test_regression=true；下一轮泛化验证需要新的独立问题集。')

    page('9. 工程复现、验证与交付清单')
    text(f'实现回归共{ntests}项，{ntests-fails-skips}通过，{skips}跳过，{fails}失败；固定embedding或候选仅验证控制流，与真实模型成绩分开。新增测试覆盖Qdrant持久化、类型过滤、RRF、锁与快照拒绝、SQL等价/错误口径、语义修复、参数化、API同源/输入/trace和规则边界。')
    code('双击 开始指标分析.cmd / 开始RecScope2.cmd\n打开 http://127.0.0.1:8081\n\n.venv\\Scripts\\python.exe -X utf8 -m pytest -q\n.venv\\Scripts\\python.exe -X utf8 scripts/evaluate_v2.py --split dev --output eval/v2/results.dev.new.json\n.venv\\Scripts\\python.exe -X utf8 scripts/analyze_evaluation.py eval/v2/results.test.json')
    text('评测前停止v2网页进程，释放Qdrant目录；结束后重开入口。初始化顺序：prepare_mind.py下载/验证 → bootstrap_v2.py完整COPY及只读角色 → build_vector_index.py → CLI/API。依赖锁为requirements-v2.lock.txt，项目定义为pyproject.toml。Windows免安装PostgreSQL运行时与中文路径兼容已在此前版本现场验证；本轮新增数据权限/哈希校验已实际运行。')
    table(['目录/文件','内容'],[['insight_agent/','2.0执行包、API与静态页面'],['scripts/','下载、导入、索引、评测、报告'],['eval/v2/','冻结160题、真实结果、检索消融与分析'],['runs/v2/','逐请求trace、实现回归与交付清单'],['docs/','架构、数据卡、评测与贡献说明'],['output/','技术报告、可编辑HTML、简历文段、源码包']],[145,360])
    text('运行平台：Windows10 build19045、Python3.13.5、RTX3090 24GB。Qwen和BGE复用本机Ollama；完整model digest在真实评测报告。CI配置已提供，但未声称远程GitHub已跑通；源码未自动发布到任何远程仓库。','small')

    page('10. 项目经历与能力边界')
    resume=(f'搭建RecScope推荐指标分析Agent，基于完整MIND-small处理{source["impressions"]/1e6:.2f}百万条候选标签，构建PostgreSQL只读指标层与BGE-M3/Qdrant持久知识库，结合BM25-RRF辅助Qwen2.5独立生成SQL；实现规则口径绑定、SQLGlot关系语义校验、有界重生成与可回放trace。构建160道、32个模板族隔离的评测题，使用独立SQL与Python oracle交叉验证，完成无检索、检索、检索加修复三组真实对照；通过{ntests-fails-skips}项实现回归，依据失败轨迹定位并修复否定分组、未知分类和实体消歧问题。')
    text('推荐简历表述（个人项目）','sub');text(resume)
    text('展开版职责要点','sub')
    bullets=[f'数据与存储：完整导入230117条请求和8584442条候选标签，设计事实/维表与只读授权视图，建立源散列、双聚合核验和数据库快照一致性检查。',
        f'Agent与检索：BGE-M3生成1024维知识向量，Qdrant持久化293条知识，BM25/RRF融合并按知识类型分配预算；规则语义层绑定QueryPlan，Qwen独立生成SQL，AST语义验证后参数化执行。',
        f'评测与工程：160题按32模板族隔离，三组真实对照；结果容差、重复行/顺序/空值、族级bootstrap与修复挽回分开计量；FastAPI/OpenAPI、网页/CSV、回归测试及启动脚本形成可复验交付。']
    for line in bullets:text(line)
    text('面试中应主动说明','sub')
    text('这是个人工程项目，规则语义层覆盖受限指标问法；没有训练模型或推荐排序系统，没有生产上线、多租户认证、Qdrant集群或任意跨表SQL。封存题是自建模板族问题，不是独立人工基准。修复没有挽回时不写“纠错提升”，样本CTR不写成真实业务点击率提升。适合重点讲清的设计是：不可变规格与有限关系语义验证、可追踪混合检索、数据/索引快照、双标准评测与失败保留。')
    resume_file='RecScope2_简历项目经历.txt'
    (OUT/resume_file).write_text('RecScope 推荐指标分析Agent | 个人项目\n\n简历精简段落\n'+resume+'\n\n展开版\n'+'\n'.join('- '+x for x in bullets)+'\n\n效果边界：首次封存检索加修复31/45（68.9%），未超过无检索32/45；修复后44/45为已见题回归，不能写作独立泛化提升。\n面试说明：规则语义层、有限SQL、生成模板族评测；未训练模型、未上线生产。详见技术报告和eval/v2/results.test.json。\n',encoding='utf-8')
    def footer(canvas,doc):
        canvas.setStrokeColor(colors.HexColor('#CCD6DE'));canvas.line(45,40,550,40)
        canvas.setFont('Song',8);canvas.setFillColor(colors.HexColor('#52616D'));canvas.drawString(45,27,'RecScope 2.0 技术报告    2026-12-07');canvas.drawRightString(550,27,str(doc.page))
    path=OUT/'RecScope2_项目技术报告.pdf'
    SimpleDocTemplate(str(path),pagesize=A4,rightMargin=45,leftMargin=45,topMargin=43,bottomMargin=53,title='RecScope2.0技术报告',author='RecScope个人项目').build(b.story,onFirstPage=footer,onLaterPages=footer)
    body='\n'.join(b.html_parts);body=re.sub(r'<link href="([^"]+)" color="[^"]+">',r'<a href="\1">',body).replace('</link>','</a>')
    css='body{font:16px/1.8 "Microsoft YaHei",sans-serif;max-width:1050px;margin:40px auto;color:#183042;padding:0 25px}table{width:100%;border-collapse:collapse}th,td{border:1px solid #ccd5dd;padding:9px;text-align:left}th{background:#dfeaf0}.code{background:#f3f6f8;padding:15px;overflow-wrap:anywhere}.pagebreak{margin-top:55px}.small{font-size:13px;color:#556874}a{color:#195778}@media print{.pagebreak{break-before:page}}'
    (OUT/'RecScope2_项目技术报告.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>RecScope2技术报告</title><style>'+css+'</style><body>'+body+'</body></html>',encoding='utf-8')
    print(path);print(OUT/resume_file)

if __name__=='__main__':main()
