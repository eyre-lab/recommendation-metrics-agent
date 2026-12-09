# 数据库与公共数据复现说明

本项目在本机运行 PostgreSQL 17.7，数据库仅监听 `127.0.0.1:15432`。二进制、数据文件和日志均位于项目 `.runtime/`，没有注册 Windows 服务，没有安装系统组件，也没有连接已有业务数据库。

## 公共推荐样本与业务口径

数据取自 [torch-rechub 的 YiDian News 调试样本](https://github.com/datawhalechina/torch-rechub/blob/6e87f4d59a13a313dc38808df678ed24533430e1/examples/matching/data/yidian_news/yidian_news_sampled.csv)。上游提交固定为 `6e87f4d59a13a313dc38808df678ed24533430e1`，来自 GitHub 下载 ZIP 的提交注释。原始文件保存在 `data/raw/yidian_news_sampled.csv`，摘要、下载链接、转换规则和实际统计保存在 `data/source.json`。上游说明的快照保存在 `data/upstream-matching-README.md`。

原始 CSV 实际包含 999 条数据记录和一行表头，其中 110 条 `click=1`。`showTime` 按 Unix 毫秒时间戳解释，转为 Asia/Shanghai 业务日后覆盖 2021-06-25 至 2021-07-06。每条曝光记录计为一次曝光，点击量为二值 `click` 求和。本项目保留样本中所有记录，没有额外去重，不声称完成生产级日志清洗。

`surface` 是本项目为演示派生的位置分组：`showPos` 0–4 为前排，5–9 为中排，10 及以上为后排。这些组名并非上游业务场景名。前排只有 2 次曝光、2 次点击，中排 19 次曝光、5 次点击，后排 978 次曝光、103 次点击，样本严重不均衡。分组 CTR 不能用来推断位置的因果效果或真实生产表现。

日聚合结果位于 `data/rec_daily.csv`，共 19 行；公开数据库不导入用户 ID、设备、地域、年龄或性别列，仅保留下表四列。

| 字段 | PostgreSQL 类型 | 口径 |
| --- | --- | --- |
| event_date | date | Asia/Shanghai 业务日期 |
| surface | text | 前排、中排、后排三个派生位置组 |
| impressions | bigint | 该日该组的样本曝光记录数 |
| clicks | bigint | 该日该组的 click 求和 |

CTR 始终按 `SUM(clicks)::numeric / NULLIF(SUM(impressions), 0)` 计算。不得对每日 CTR 简单平均。日期过滤采用 `[start_date, end_date)` 半开区间；例如用户查询至 2021-07-06（含当天），执行上界为 2021-07-07。

## 两个独立数据库

| 数据库 | 来源与用途 | 授权查询对象 |
| --- | --- | --- |
| rec_metrics | 999 条公开新闻曝光记录形成的 19 行聚合 | analytics.rec_daily |
| rec_fixture | 手册四行合成数据，另加零分母与跨月边界两行 | analytics.rec_daily |

合成数据单独保存在 `data/fixtures/rec_daily.synthetic.csv`，不会混入公开样本指标或真实模型评测。两个数据库中的底表均为 `private_data.rec_daily`，视图字段和名称一致，便于复用执行器。`Executor(fixture=True)` 才连接合成数据库。

## 授权与执行器

数据库对象所有者为不允许登录的 `rec_owner`。应用使用独立 `rec_reader` 登录，非对象所有者，具有 `NOSUPERUSER`、`NOCREATEDB`、`NOCREATEROLE`、`NOINHERIT`，实际角色成员关系数为零。读者只有数据库 CONNECT、analytics schema 的 USAGE，以及 `analytics.rec_daily` 的 SELECT；底表、建表、临时表及视图写入均未授权。PUBLIC 对目标数据库和业务 schema 的默认权限已撤销。[PostgreSQL 权限文档](https://www.postgresql.org/docs/17/sql-grant.html)说明对象授权与角色继承会叠加，因此验证同时检查直接权限与成员关系。

模型 SQL 先经过 `app.validator` 的 AST 与指标规格校验，再交给 `app.executor.Executor.execute(sql, params)`。执行器只使用读者连接，每次调用建立独立连接与新事务，设置只读事务、`search_path=pg_catalog`、3 秒 statement_timeout 和 1 秒 lock_timeout，日期/场景值经驱动参数绑定。成功返回 `status=ok`、`columns`、字典列表 `rows`、`row_count`、`truncated`；失败返回 `status=error`、分类 `error_kind`、`repairable`、脱敏 `message`。[超时与 search_path 的 PostgreSQL 定义](https://www.postgresql.org/docs/17/runtime-config-client.html)是执行策略依据。

默认最多返回 200 行和 100,000 字节的行数据。校验器的 SQL LIMIT 为 201，执行器用服务器游标最多提取 201 行作为截断哨兵。结果超限时返回 `truncated=true`；扫描和聚合成本另由执行超时限制，LIMIT 本身不限制扫描。字节预算针对 JSON 行数据，不包含外层响应、模型日志或元数据。

底层错误详情不返回网页或模型。未知字段与语法错误可分类为可修复；权限不足、超时、只读拒绝、锁超时均停止。再次尝试建立新事务，不复用失败事务状态。所有查询还必须通过应用 SQL 白名单；PostgreSQL 的读者角色不是对任意系统元数据 SELECT 的全面屏蔽层。

## 启动与重建

在项目目录执行下列命令启动或复用已有数据库。双击 `开始指标分析.cmd` 也会调用此初始化入口后启动网页。

```powershell
.\.venv\Scripts\python.exe scripts/bootstrap_db.py
```

默认启动不会重写已有数据表，不会重新下载数据，不会重写公共 `source.json`，只检查连接并验证边界。若同一份原始样本重新运行转换脚本，原始 SHA256 一致时保留首次 `acquired_at_utc`。

```powershell
# 从已经保留的公开 CSV 重建本地聚合文件和元数据
.\.venv\Scripts\python.exe scripts/import_data.py

# 从固定上游提交重新下载 CSV 后重建聚合
.\.venv\Scripts\python.exe scripts/import_data.py --download

# 明确刷新本项目两个数据库的演示表，再做边界验证
.\.venv\Scripts\python.exe scripts/bootstrap_db.py --refresh
```

`--refresh` 会清空并重新导入这两个演示数据库的 `private_data.rec_daily`，不作用于其他数据库。运行实验时先固定快照，再启动评测。Python 环境依赖见 `requirements.lock.txt`；若搬到另一台电脑，需要重建 `.venv` 并重新准备 PostgreSQL 二进制。

若尚无本地 PostgreSQL 运行文件，可执行 `scripts/fetch_postgres.py`。脚本从 [EDB 官方二进制站点](https://www.enterprisedb.com/download-postgresql-binaries)的固定 17.7 ZIP 按 HTTP Range 提取 bin、share 和运行库，减少不相关组件下载。每个文件核对 ZIP CRC32 并记录 SHA256 到 `.runtime/postgres-binaries.json`。记录自身散列不等于独立签名认证。

`db.local.json` 保存本地演示管理员和读者连接信息，网页不返回该文件。它用于本机演示，不是生产凭证管理方案。需要停库时，可在项目目录运行下列 Python 命令，使用已创建的 ASCII 路径。

```powershell
.\.venv\Scripts\python.exe -c "from scripts.bootstrap_db import run, PGDATA; run('pg_ctl','stop','-D',PGDATA,'-m','fast','-w')"
```

停止后再次运行 `bootstrap_db.py` 即可重启，无需管理员安装。本机普通账户曾在独立 15433 端口的冒烟集群上完成初始化、启动、停止、再次启动、再次停止，全部返回码为 0；令牌为 Medium Mandatory Level，管理员组为 deny-only，未使用提升管理员令牌。该检查不操作公开数据库；原运行证据位于本机 `runs/windows-runtime-verification.json`，不随公开源码发布。

## 已处理的 Windows 兼容问题

EDB `initdb` 在中文项目目录中把 ANSI 路径写入 UTF-8 初始化 SQL，首次出现 `invalid byte sequence for encoding UTF8`。启动脚本在当前 TEMP 下建立名称为 `rec-metrics-pg-<项目路径摘要>` 的 ASCII NTFS 目录联接，指向本项目 `.runtime`，并通过 ASCII 路径调用 PostgreSQL。物理数据仍在项目内；若 TEMP 联接消失，下次启动会重新建立。

`initdb` 默认收紧 Windows ACL；脚本仅对本项目 `.runtime/pgdata` 恢复父目录权限继承，确保桌面账户可读取其演示数据。`pg_ctl start` 在 Windows 上可能让服务子进程继承管道句柄，导致 Python `capture_output` 长时间等待，因此启动输出改写文件。不同账号的 `pg_ctl status` 还可能因不能读取对方进程而误报未启动，当前改为带超时的 SQL 健康探测，并核对 `SHOW data_directory` 确属本项目集群。

受限 Codex 沙箱的 Windows 令牌不能再创建 PostgreSQL 所需的受限子进程，首次服务启动改由桌面普通用户进程执行。这是本次代理环境的启动限制；用户在普通 PowerShell 或双击入口运行时不需要 UAC 管理员安装。

## 可复核证据

`runs/db-verification.json` 记录公开视图总曝光 999、点击 110，以及真实读者角色、成员关系、底表拒绝、超时、行数截断、字节截断和写入/建表拒绝。`runs/metric-fixture-verification.json` 单独记录真实 PostgreSQL 合成数据校验：首页加权 CTR 为 9.5%，每日 CTR 均值为 7.5%，详情页 CTR 为 8%；同时区分零分母的有行 NULL 和空范围的无行 NULL，并验证跨月半开边界。两份记录都不是 Qwen 准确率成绩。

可单独重放合成指标检查：

```powershell
.\.venv\Scripts\python.exe scripts/verify_metric_fixtures.py
```
