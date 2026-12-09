# 推荐指标分析 Agent

按 `../相关文档/Agent实习项目_技术与面试手册.docx` 项目二复现的本地原型。使用现有 Ollama Qwen2.5 7B、LangGraph、SQLGlot 和真实 PostgreSQL。支持曝光量、点击量、CTR，按推荐位置汇总或按日趋势；网页、CLI、逐请求日志均已提供。

## 直接运行

本机双击 **开始指标分析.cmd**。脚本会启动项目内 PostgreSQL，复用已有 Qwen2.5 服务，打开 `http://127.0.0.1:8080`。第一次模型推理可能较慢。也可在项目目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

命令行单问与连续输入：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.cli ask '2021-06-25到2021-07-06各推荐位置的CTR是多少？'
.\.venv\Scripts\python.exe -X utf8 -m app.cli chat
```

每轮独立解析。收到澄清后，请重新提交包含完整日期、指标和推荐位置的完整问题。支持单个完整日期或包含首尾的双日期范围，格式 `YYYY-MM-DD` 或 `YYYY年M月D日`；程序转换为半开区间。单次最多 367 个业务日，最多返回 200 行，额外读取 1 行判断截断。

示例：

- `2021-06-25到2021-07-06各推荐位置的CTR是多少？`
- `2021-06-25到2021-07-06每天的点击量是多少？`
- `2021-06-25到2021-07-06后排的曝光量是多少？`
- `2021-06-28到2021-06-30按日查看各推荐场景的CTR。`
- `各推荐位置的转化率是多少？`：澄清口径与日期。
- `2030-01-01到2030-01-02的点击率是多少？`：该范围无数据。

## 公开数据与口径

数据是 [torch-rechub 的一点资讯新闻推荐调试样本](https://github.com/datawhalechina/torch-rechub/blob/6e87f4d59a13a313dc38808df678ed24533430e1/examples/matching/data/yidian_news/yidian_news_sampled.csv)，固定提交 `6e87f4d59a13a313dc38808df678ed24533430e1`。CSV 实际有 999 条展示记录、110 个 click=1；时间戳以 Unix 毫秒解释，转为 Asia/Shanghai 后覆盖 2021-06-25 至 2021-07-06，聚合为 19 行。上游数据集介绍、原始及聚合 SHA256、下载时刻和转换规则见 `data/source.json`。

本项目派生推荐位置：showPos 0-4 为前排，5-9 为中排，>=10 为后排。它们是演示分组，不是上游给出的业务场景名称。前排仅 2 条，中排 19 条，后排 978 条，不能由样本 CTR 推断推荐位置的因果效果或真实平台指标。不对原样本去重；每行按一次展示计数。数据库只导入日、位置、曝光量和点击量。

CTR 固定为 `SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)`，不平均每日 CTR。曝光为零返回 NULL，页面显示“不适用”；`COUNT(*) AS source_rows` 用于区分无数据。手册四行合成数据放在独立 fixture 数据库，不与公开数据混合。

## 状态与执行边界

```mermaid
flowchart LR
  P[解析意图并绑定口径] --> M[授权元数据]
  M --> G[模型生成候选SQL]
  G --> V[AST白名单与规格比对]
  V -->|合法| E[只读角色和事务执行]
  E --> R[确定性表格摘要]
  V -->|字段或语法错误且剩一次| G
  E -->|可分类字段或语法错误且剩一次| G
  P -->|条件缺失| C[clarify]
  V -->|策略或口径不符| B[blocked]
  E -->|超时或权限错误| U[unavailable]
```

这是**受限 SQL 原型**：模型解析意图、生成候选；日期、支持的指标、粒度、位置和排序由程序交叉核对。程序将按规格绑定的完整允许 SQL 骨架给模型；模型候选通过 AST 白名单并与该骨架规范化相等后才能执行。它衡量受限流程的运行行为，不能当作任意 Text-to-SQL 能力成绩。

只允许 `analytics.rec_daily(event_date,surface,impressions,clicks)` 的一个 SELECT；拒绝 CTE、JOIN、子查询、多语句及非白名单函数。参数值来自确认规格，由 psycopg 绑定。校验通过后重新从已验证 AST 渲染驱动 SQL，不执行模型原字符串。

数据库有专用非所有者 reader，只授予授权视图 SELECT，底表在独立 schema。每次新连接、新只读事务，search_path 固定为 pg_catalog，业务视图显式限定。statement_timeout=3000ms，lock_timeout=1000ms；应用最多 200 行和约 100KB 结果 JSON。超时与权限错误不修复。PostgreSQL 自带系统目录/公开内置函数仍有可见项，应用 AST 是额外的查询边界；本地演示管理员凭证放在 db.local.json，不属于生产密钥隔离方案。

状态包括 `answered`、`no_data`、`clarify`、`blocked`、`stopped`、`unavailable`。日志含问题、口径、初稿/修复稿、验证结果、执行结果、调用计数、耗时和 trace_id。每次最多 1 次意图模型调用和 2 次 SQL 模型调用。

## 验证与结果

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\python.exe -X utf8 scripts\run_fixtures.py
.\.venv\Scripts\python.exe -X utf8 scripts\evaluate.py
.\.venv\Scripts\python.exe -X utf8 scripts\freeze_sources.py
```

最终真实模型评测为 `eval/results.final.json`：10 道可执行题（含空结果）规格与数据均匹配，16 道题状态全部匹配，热运行全体 P95 为 1.228 秒。实现回归为 80 项通过。当前未触发真实模型修复，不能据此声称修复提高准确率。

首轮 `eval/results.real.json` 为 3/10，第二轮 `eval/results.revision2.json` 为 4/10，失败记录和各轮代码哈希均保留。主要失败是模型把日期范围误作按日分组，以及改写排序/行数。最终改用中文“整体汇总/按日分组”粒度枚举、程序候选槽位提示，并明确日期ASC和201行截断哨兵；这几项同时变动，不能单独归因于某个因素。

逐条真实日志在 `runs/real/`，固定候选分支为 `eval/results.fixtures.json` 和 `runs/fixtures/`，数据库角色、只读、超时验证在 `runs/db-verification.json`，合成手算与零分母验证在 `runs/metric-fixture-verification.json`。技术报告在 `output/推荐指标分析Agent_技术报告.pdf`，另有同内容 HTML。

开发验收集共 16 题，其中 10 道可执行（含 2 道空数据）、4 道澄清、2 道策略拒绝。gold SQL 独立手写；同时比较确认规格与结果，数值容差 1e-8，有序逐行、无序保留重复项。B 为真实的一次修复运行，A 从同一轨迹首个候选推导关闭修复后的结果，共享意图和初稿。固定候选的修复通过不计入真实模型成绩。公开开发题不是封存测试集。

重新运行评测默认写入 `eval/results.latest.json`，保留初轮、第二轮与最终交付结果；可用 `--output` 指定其他记录文件。

## 换电脑复现

Python 3.13 可用；在项目目录创建 `.venv`，按 `requirements.lock.txt` 安装。Ollama 运行 `qwen2.5:7b-instruct-q4_K_M`，默认端口 11434；模型由先前 RAG 项目提供，启动脚本能自动查找相邻项目。本目录不重复存放 4.7GB 模型。换电脑可自行安装 Ollama 并下载同一 tag，对照报告 digest。

项目内 PostgreSQL 位于 `.runtime/pgsql`，本地端口 15432。完整部署和停止方法见 `docs/DATABASE.md`；启动时不需要系统管理员权限。复制代码、数据、报告、requirements 与 scripts，重新创建虚拟环境；若未复制 PostgreSQL runtime，先运行 `scripts/fetch_postgres.py` 再 `scripts/bootstrap_db.py`。Windows 可下载官方 ZIP，下载来源/文件校验记录由该脚本保存。

## 上游与工程改动

参考 [LangGraph Custom SQL Agent](https://docs.langchain.com/oss/python/langgraph/sql-agent) 的状态图思路，固定教程提交及原文见 `vendor/sources.json`、`vendor/sql-agent.mdx`，上游许可在 `vendor/LICENSE`。应用节点独立实现，没有复制整个 DB-GPT 或宣称训练新模型。

本项目实现：指标规格、日期与位置约束、AST 正向白名单及口径比对、参数绑定、PostgreSQL 专用角色与只读执行、一次修复分类、真实数据导入与快照、公开开发题配对评测、本地网页与启动入口。源码和数据指纹在 `runs/source-manifest.json`。

当前不支持任意指标/SQL、多表、留存/转化/GMV、同比环比、任意相对日期、跨轮自动补条件或生产账户认证；没有训练或微调 Qwen。增加指标需同时更新规格、SQL骨架、校验规则和独立参考用例。
