# MIND-small 数据卡

本项目以 [MIND 官方介绍](https://msnews.github.io/)和官方 Recommenders 下载代码为来源链。旧 Azure Blob 在本次访问返回409，实际下载使用官方代码指向的 `Recommenders/MIND` 镜像，固定revision `2115068f457b577f93a268fffe22373e45727d89`，逐文件对照LFS SHA256并验证ZIP CRC。来源和原文快照保存在 `data/mind/reference/`，完整清单见 `data/mind/source.json`。

| 分区 | 原news行 | behaviors请求 | 候选标签 | 正标签 |
| --- | ---: | ---: | ---: | ---: |
| train | 51,282 | 156,965 | 5,843,444 | 236,344 |
| dev | 42,416 | 73,152 | 2,740,998 | 111,383 |
| 合计 | 93,698（含跨分区重复新闻） | 230,117 | 8,584,442 | 347,727 |

train日期为2019-11-09至14日，dev为2019-11-15，源日志未声明时区，统一按原日期取日并标为`source_logged`，不任意转上海或UTC。按日期、分区、新闻类别与子类别得到1294行，16个大类、222个子类。全量COPY后数据库约624MB（当次导入记录），该体积含表和索引，不能当作原始压缩数据大小。

behaviors中的impressions列是newsID-0/1列表，每个候选计一次曝光、1计点击；历史点击序列不再累加。该样本标签比例是研究候选分布，不能直接代表完整线上CTR。CTR始终先汇总分子分母，非平均每日CTR。

私有层完整保存news、behaviors和candidates，授权视图只包含event_date、split、category、subcategory、impressions、clicks。请求/用户去重指标未开放，因为跨日跨类别简单SUM并不等于去重人数。不同split的匿名用户ID字符串不能直接按并集声称真实去重用户数。

数据质量包含ZIP散列/CRC、文件列数、标签0/1、候选新闻引用完整性、日期/分类枚举、重复聚合主键、非负计数及clicks<=impressions；SQL聚合与独立Python聚合逐行对照。数据原始分布高度不均衡，类别CTR不构成推荐策略或位置的因果结论。

Microsoft Research License限定研究、教学和个人实验等用途，不授权再分发原始数据。许可原文PDF与说明在`data/mind/reference/MSR_License_Data.pdf`和`data/mind/LICENSE.source.txt`。源码压缩包不包含原始ZIP/TSV、数据库或用户标识字段，复现者应自行按官方条款获取。

```powershell
# 下载固定发布版本并重建Python聚合与数据快照
.\.venv\Scripts\python.exe -X utf8 scripts/prepare_mind.py
# 首次完整COPY入库；后续只验证并复用，刷新须显式--refresh
.\.venv\Scripts\python.exe -X utf8 scripts/bootstrap_v2.py
```
