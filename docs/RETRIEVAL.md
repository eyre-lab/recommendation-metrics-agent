# MIND 指标知识检索

当前模块把指标口径、授权模式、类别实体和冻结训练题存入真实的 Qdrant 本地持久数据库。原始新闻和行为日志用于 PostgreSQL 聚合，不把新闻全文向量化。检索只给模型提供解释与候选示例；SQL 权限和最终口径仍由计划校验与数据库执行边界决定。

## 知识与实体来源

`insight_agent/catalog.py` 读取实际导入后的 `data/mind/source.json` 和 `data/mind/catalog.json`，输出可审计的 `data/knowledge/catalog.jsonl`。文档类型为 `metric`、`schema`、`entity`、`example`。每条含稳定 ID、正文、来源位置和元数据。类别及其子类别来自实际新闻元数据；中文同义词是项目维护的映射，未把未知类别猜成已支持类别。

MIND 的候选标签口径与完整线上曝光日志不同。这里的 impressions 是候选新闻标签数，clicks 是正标签数，CTR 是 `SUM(clicks)::numeric / NULLIF(SUM(impressions),0)`，仅表示当前样本内候选点击标签率。日期按原日志记录取日；源资料没有声明时区，统一标为 `source_logged`，不能自动当作上海业务日。[MIND 官方介绍](https://msnews.github.io/)

检索示例仅从 `eval/v2/train.json` 读取。构建器要求例子属于 `TRAIN_` family 和 `split=train`；拒绝 `dev.json`、`test.json` 来源与其他分割标签。问答评测的 train/dev/test 和数据库字段 split=train/dev 是两套不同划分：查询上游 dev 数据的训练题仍可能是合法 fewshot，但 held-out 问题本身不进入索引。实际例子数、family 数及来源哈希保存在索引快照中，不把模板参数变体声称为新 family。

## 稠密、词法与融合

真实 embedding 通过本机 Ollama 的 `bge-m3:567m-fp16` 批量生成，`truncate=false`；输入过长直接失败，不静默截断。使用 `/api/tags` 的模型 digest 固定向量身份，并把维度、批次调用与耗时写入构建记录。[Ollama embedding API](https://docs.ollama.com/api/embed)

向量写入 `data/vector_store` 下 Qdrant local 持久集合，以余弦相似度检索。`type` 元数据过滤在 Qdrant 检索前应用。词法支路使用 BM25Okapi，语料和查询统一转为英文小写词、中文单字及二元词；不直接比较 BM25 与余弦分数。融合使用 RRF：每条支路中第 r 名贡献 `1/(60+r)`，相加后排序，ID 决定同分次序。每路候选预算为 `min(120,max(20,4×top_k))`。[Qdrant Python 客户端](https://github.com/qdrant/qdrant-client/blob/master/qdrant_client/qdrant_client.py)，[rank-bm25](https://github.com/dorianbrown/rank_bm25)

接口支持 `mode='dense'`、`'bm25'`、`'hybrid'` 三种消融，`types=['metric','schema','example','entity']` 可按节点筛选。返回 `id/type/text/score/source`，额外返回两路排名。`last_search` 记录候选预算、命中 ID、快照、耗时与 embedding 缓存命中；分数用于排序，不能当作业务口径正确性的置信度。

## 构建、生命周期与一致性

在数据导入和训练题冻结后运行：

```powershell
.\.venv\Scripts\python.exe scripts/build_vector_index.py --batch-size 16
```

构建新版本集合后核对点数，再原子发布快照；旧集合保留用于审计。`snapshot.json` 包含知识 SHA、源文件 SHA、模型 digest、Qdrant 版本、文档类型数量及训练 family。读取时校验源文件与知识快照；改动知识或模型后须重建，不能继续用旧向量回答。

Qdrant local 是适用于本机小型知识目录的持久模式。它对同目录加跨进程锁，不提供多个进程同时读写的服务端部署能力。当前进程中的 Retriever 共享一个客户端，所有客户端操作由 RLock 串行保护；关闭最后一个 Retriever 才释放目录。评测、构建与网页服务应顺序运行。需并行多服务时应迁移到独立 Qdrant server。[Qdrant local 实现及适用规模](https://github.com/qdrant/qdrant-client/blob/master/qdrant_client/local/qdrant_local.py)

```python
from insight_agent.retrieval import Retriever

with Retriever(config) as retriever:
    documents = retriever.search("体育类候选点击率怎么算？", top_k=6,
                                 mode="hybrid", types=["metric", "entity"])
    trace = retriever.last_search
```

## 验证口径

`tests_v2/test_retrieval.py` 用真实本地 Qdrant 存储和明确标注的固定 embedding 验证持久化、元数据过滤、融合、同进程并发、目录生命周期、防泄漏及快照拒绝；这些是实现回归，不是 BGE 效果成绩。真实 embedding 构建证据单列于 `runs/vector-index-build.json`。问题检索召回及最终 SQL 正确率应由冻结评测脚本另行统计，不能用“成功建库”替代效果评估。
