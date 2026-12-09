# RecScope：可校验的推荐指标问答 Agent

用自然语言查询推荐曝光、点击和 CTR，并展示 **指标口径、检索证据、SQL、校验过程和数据库结果**。这是基于公开研究数据的个人工程项目，重点是让模型生成的 SQL 可检查、可限制、可复核。

例如：“2019-11-09 到 2019-11-15，各新闻类别的曝光量、点击量和 CTR，按 CTR 降序。”

技术栈：Python · LangGraph · Qwen2.5 · BGE-M3 · PostgreSQL · Qdrant · SQLGlot · FastAPI。

## 两分钟看懂

分析人员常问同一组指标，但日期边界、分类筛选、CTR 加权方式和排序要求容易在 SQL 生成时丢失。本项目将这些约束落成结构化计划，再验证模型 SQL 是否满足计划。数值由数据库计算，网页按结构化结果展示。

主要实现包括：

- **指标语义层**：按明确日期、指标词、分类同义词、维度和 Top N 规则生成 `QueryPlan`；未知口径先澄清。
- **检索增强生成**：为指标、schema、实体和冻结训练示例建立 BGE-M3/Qdrant + BM25 检索，用 RRF 融合并分配类型预算。
- **有限 SQL 语义校验**：用 SQLGlot 检查表、投影、聚合公式、过滤、分组、排序和参数，接受授权范围内的部分等价写法。
- **数据库执行边界**：独立只读角色、授权视图、只读事务、超时、参数绑定和结果预算；可恢复错误最多重生成一次。
- **可复核评测**：模板族隔离、独立 SQL/Python oracle、三组真实调用、首次封存结果和后续回归分开保存。

第三方框架和模型提供基础能力；业务计划、查询策略、执行编排、数据核验、评测与界面在本仓库实现。参考来源见 [vendor/sources.json](vendor/sources.json)。面试阅读路径见 [面试导读](docs/INTERVIEW_GUIDE.md)。

## 查询链路

```mermaid
flowchart LR
    Q[用户问题] --> P[规则语义层 QueryPlan]
    Q --> R[Qdrant + BM25 + RRF]
    K[指标 / schema / 实体 / 训练示例] --> R
    P --> S[Qwen 生成 SQL]
    R --> S
    S --> V{SQLGlot 授权与语义校验}
    V -->|通过| E[PostgreSQL 只读执行]
    V -->|可恢复错误 且剩余一次| S
    V -->|越权或危险结构| B[停止]
    E --> O[表格 / 图表 / CSV / trace]
    E -->|可恢复错误 且剩余一次| S
```

当前计划由规则绑定，**不代表模型能自主理解任意自然语言**。Qwen 根据计划独立生成 SQL，不接收当前题的完整参考 SQL。校验是有限 SELECT 语言的语义检查，不是通用 SQL 等价证明。

只允许查询 `analytics_v2.rec_daily`，拒绝任意 JOIN、CTE、子查询、多语句、DML、未授权表和任意函数。执行器每次建立新只读事务，设置 3 秒超时、最多 200 行与额外一行截断哨兵、100 KB 行数据预算；修复稿必须重新经过全部校验。[架构说明](docs/ARCHITECTURE_V2.md)

## 数据与检索规模

数据来自 **Microsoft MIND-small 的完整 train/dev 发布分区**。原工程核验并导入 230,117 条请求、8,584,442 个候选标签，其中 347,727 个正标签，聚合为 1,294 行日期 × 数据分区 × 大类 × 子类指标，覆盖 16 大类、222 子类。

知识库包含 293 条文档：3 条指标、12 条 schema、238 条分类实体、40 条训练示例。BGE-M3 生成 1,024 维向量，Qdrant 余弦检索与 BM25 通过 RRF（k=60）融合；上下文预算为 3 条指标/schema、3 条示例、2 条实体。事实指标在 PostgreSQL 中计算，向量库保存知识与示例。[检索设计](docs/RETRIEVAL.md)

MIND 原始数据受其研究许可约束，不随仓库发布；复现者须自行阅读上游许可并获取数据。仓库保留数据准备代码、来源说明和合成测试样例，真实聚合快照在本机重新生成，代码 MIT 不授予数据使用权。源日志时区未声明，按 `source_logged` 解释；候选点击标签比例不能直接代表生产 CTR。[数据卡](docs/DATA_CARD.md)

## 真实评测结果与限制

问答集共 160 题、32 个模板族：train 40 题、dev 60 题、test 60 题；同族 5 个参数变体整体划分，索引仅含 train 题。test 中可执行题为 45 题，另有 15 题用于澄清与策略边界。

| 运行性质 | 无检索、无修复 | 检索、无修复 | 检索、一次修复 |
| --- | ---: | ---: | ---: |
| 首次封存：可执行题结果正确数 | 32/45（71.1%） | 31/45（68.9%） | 31/45（68.9%） |
| 查看失败并修复后的已见题回归 | 39/45（86.7%） | 44/45（97.8%） | 44/45（97.8%） |

**首次封存没有支持 RAG 泛化提升的结论。后续成绩是已见测试题上的修复回归，不能当作新的独立测试成绩。** 修复后全部 60 题的计划/状态/结果等综合正确数分别为 54、59、59。三组均独立调用模型，检索组之间的差异也不能直接全部归因于修复。

可审阅 [历史汇总数值](eval/PUBLIC_RESULTS.json)、[评测口径](docs/EVALUATION_V2.md)和[公开范围](PUBLICATION.md)。逐题问题、SQL 回应、分析明细及运行日志仅在本机留存，未随仓库公开；读者不能仅凭汇总逐题审计原始实验。

这些是开发者设计的模板题，不代表真实用户问题分布，也不是 Spider/BIRD 或推荐排序成绩。项目没有训练/微调模型，没有生产上线、多租户认证或分布式检索验证。历史 manifest 的 `catalog_sha256` 实际沿用 `source_sha256`，并非 catalog 文件指纹；`check_freeze` 核对的是正确的来源文件哈希。本次保留历史哈希并披露该元数据命名缺陷。

## 快速开始（Windows PowerShell）

先进入克隆后的仓库根目录。需要 Python 3.11+；原完整环境验证为 Windows 10、Python 3.13.5、RTX 3090 24 GB。完整流程会下载研究数据、PostgreSQL 运行文件和两个模型；模型、数据库和缓存均不在仓库中。跨平台完整启动尚未验证。

### 1. 离线回归与代码阅读

安装 Python 依赖需要网络；安装完成后的单元回归不需要 Ollama、数据库或 MIND 原始数据。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-v2.lock.txt
.\.venv\Scripts\python.exe -m pytest tests tests_v2 -q
```

### 2. 准备本地模型

从 [Ollama 官网](https://ollama.com/download) 安装 Ollama，确保 `ollama` 在 PATH 中并启动本地服务；若安装程序已启动服务，无需再运行 `ollama serve`。

```powershell
ollama serve
# 在另一个 PowerShell 窗口执行
ollama pull qwen2.5:7b-instruct-q4_K_M
ollama pull bge-m3:567m-fp16
ollama list
```

地址与 tag 位于 [config_v2.json](config_v2.json)。启动器优先复用该地址的服务；默认本地服务未运行时，从 PATH 启动 Ollama，或用 `-OllamaPath 'D:\Apps\Ollama\ollama.exe'`（也支持环境变量 `RECSCOPE_OLLAMA_EXE`）指定程序。使用 Ollama 默认模型目录，或自行设置 `OLLAMA_MODELS`，不依赖其他项目目录。

### 3. 获取数据、建库与建索引

先阅读 [MIND 许可来源说明](data/mind/LICENSE.source.txt) 与上游许可，再自行运行下载脚本：

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/prepare_mind.py
.\.venv\Scripts\python.exe -X utf8 scripts/fetch_postgres.py
.\.venv\Scripts\python.exe -X utf8 scripts/bootstrap_v2.py
# 首次运行：从本机研究数据生成模板题与训练示例；不覆盖既有题集
.\.venv\Scripts\python.exe -X utf8 eval/v2/build_cases.py
.\.venv\Scripts\python.exe -X utf8 scripts/build_vector_index.py
```

脚本核对固定来源 ZIP 的 SHA256/CRC，导入完整原始数据并比较 SQL 与 Python 聚合。数据库凭据在本机生成于 `db*.local.json`，数据与二进制位于 `.runtime/`。下载后 `source.json` 会记录新的本机获取信息；历史评测代表原运行快照，不能据此声称新运行与历史结果逐字节相同。

### 4. 启动与提问

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_v2.ps1
# 或双击 开始RecScope2.cmd
.\.venv\Scripts\python.exe -X utf8 -m insight_agent.cli ask '2019-11-09到2019-11-15，每天的点击量'
```

访问 **http://127.0.0.1:8081**。可试“2019-11-09到2019-11-15，只看体育的整体点击率”。网页展示计划、证据、SQL、修复过程和阶段耗时；API 文档位于 `/static/api.html`，OpenAPI 位于 `/openapi.json`。请求记录保存在忽略的 `runs/` 中。

运行真实评测前先停止网页进程；Qdrant local 同一目录只能由一个进程打开。开发集使用新输出文件，避免覆盖发布证据：

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_v2.py --split dev --output eval/v2/results.dev.local.json
```

Windows 数据库启动采用项目内运行文件与 ASCII 临时目录联接以兼容中文路径，不注册系统服务。历史 1.x 代码见 [旧版说明](docs/LEGACY_README.md)，首页和默认启动器以 2.0 为准。

## 代码导航

| 想检查什么 | 入口 |
| --- | --- |
| 计划绑定、澄清与范围 | [insight_agent/plan.py](insight_agent/plan.py) |
| LangGraph、SQL 生成与一次修复 | [insight_agent/agent.py](insight_agent/agent.py) |
| 指标知识与训练示例防泄漏 | [insight_agent/catalog.py](insight_agent/catalog.py) |
| Qdrant、BM25、RRF 与失效检测 | [insight_agent/retrieval.py](insight_agent/retrieval.py) |
| SQL AST 授权与关系语义 | [insight_agent/policy.py](insight_agent/policy.py) |
| 只读事务、超时与结果预算 | [app/executor.py](app/executor.py) |
| 数据快照、建库与权限核验 | [insight_agent/data.py](insight_agent/data.py)、[scripts/bootstrap_v2.py](scripts/bootstrap_v2.py) |
| 真实评测与独立 oracle | [scripts/evaluate_v2.py](scripts/evaluate_v2.py)、[eval/v2/build_cases.py](eval/v2/build_cases.py) |
| 无模型离线回归 | [tests/](tests/)、[tests_v2/](tests_v2/) |

CI 运行无模型/数据库回归；远程状态以本仓库 Actions 页面为准。`scripts/package_release.py` 从干净、已提交的 Git HEAD 生成源码 ZIP 并核对清单，使 ZIP 与提交内容一致。贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)，自有代码许可见 [LICENSE](LICENSE)。
