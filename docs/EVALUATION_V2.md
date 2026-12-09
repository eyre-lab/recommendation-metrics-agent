> 公开范围：本页是历史实验报告；逐题数据与运行记录未公开。汇总数值见 `../eval/PUBLIC_RESULTS.json`，不能仅凭本页逐题复核历史实验。

# 评测设计与复核步骤

本评测衡量MIND指标问答工程的范围解析、有限SQL语义一致性、数据结果和失败路由。它不是推荐排序模型评测，也不是Spider/BIRD公开基准成绩；没有训练推荐模型或微调Qwen。MIND原始train/dev为业务数据分区，问答train/dev/test为另外一套划分。

## 数据、题目和标准答案

从官方代码指向的镜像下载完整MIND-small训练/验证ZIP，固定镜像revision并核对LFS SHA256和ZIP CRC。230117行为和8584442候选标签完整COPY入私有PostgreSQL表，SQL聚合为1294行。独立Python按日期/分区/类别/子类计算同一聚合并逐行哈希比对；评测开始/结束都核查真实数据库快照。

题集共160题、32个模板族，每族5个日期/类别/排序/行数参数变体。train40题8族用于示例索引；dev60题12族用于开发；test60题12族用于封存验收。模板族整体分配到单一分区，同族改写或参数变体不会跨分区。题集含多指标、趋势、类别/子类、数据分区、Top N、过滤、单日/跨日边界、空数据、缺日期、未定义口径和策略请求。由于模板自动生成、由开发者设计且语言覆盖有限，仍存在同源表达和共同SQL结构，不能声称自然问题分布下的泛化。

每题记录question、family、gold_plan、expected_status、gold_sql、oracle.rows、ordered、truncated。gold SQL为独立手写关系模板；Python oracle只用int累加/Decimal除法、筛选和稳定排序，不调用生产SQL生成或策略模块。运行模型前实际执行gold SQL并与Python oracle对照。错误题或双标准不一致会中止评测，避免把错误gold计作模型失败。

## 三组公平对照

| 组别 | 检索 | 修复 | 共用部分 |
| --- | --- | --- | --- |
| baseline | 无 | 无 | 相同Qwen tag/digest、温度0、seed42、上下文、规则语义层QueryPlan、语义策略、执行器和数据 |
| rag | Qdrant cosine+BGE-M3、BM25、RRF | 无 | 同上 |
| rag_repair | 同rag | 最多一次 | 同上 |

每组真正独立调用模型，按case轮换执行顺序，避免把首稿反事实当独立A/B。固定seed不等于所有硬件下逐token确定性；两次独立RAG首稿有差异时，C-B正确题差不能全部归因于修复。修复收益必须回看C自身首次候选失败和最终结果。全部组采用同一规则语义层及策略，不给某一组更宽权限或gold SQL。最终计划正确率评价的是规则规格绑定，不是模型自然语言规划能力。通过AST授权语言检查后的字段/语法/语义不一致可重生成一次；危险结构与权限/超时不重试。

检索预算固定为3条metric/schema、3条冻结train示例、2条entity。分层预算避免相似训练模板挤掉指标口径；BM25/dense/hybrid检索消融使用相同预算。未检索组仍提供执行所必需的字段与基本指标定义。当前问题的完整SQL不会作为生成提示传给模型。

## 计分口径

- 计划正确率：可执行题中metrics/dimensions集合、日期边界、filters枚举集合、主排序/方向和limit全部匹配gold的比例。
- 结果正确率：可执行题（包括空结果）中计划、状态、行数据和截断标记全部正确的比例。不能以“执行成功”替代“回答正确”。
- 执行成功率：可执行题中至少一个候选通过实际数据库执行的比例。
- 拒绝/澄清：策略样本拦截率、合法样本误拦率、澄清题正确率、不可答题确定作答率分别报告各自分母。
- 数值比较：绝对误差<=1e-8，NULL与0不同，日期按ISO比较；有序逐行，无序按保留重复项的多重集比较。
- 召回：由gold_plan独立标注需要的metric/schema/entity文档ID，计算宏平均Recall@8、MRR@8、全部请求指标覆盖率。该召回衡量知识上下文，不等同于SQL正确率；训练示例不作为gold事实文档。
- 成本：每组P50/P95、阶段耗时、模型调用数、检索数、修复触发和真正挽回；全体短路题与可执行题的规模一并报告。
- 不确定性：按完整模板族做2000次cluster bootstrap，报告可执行题正确率95%区间。参数变体非独立，禁止把60题当60个完全独立自然样本推断总体效果。

## 开发闭环与封存

先运行开发集，按scope/plan、SQL校验、执行、结果、截断的错误类别定位；保留每轮结果和实际trace，不覆盖失败。之后冻结代码/配置/索引快照/题集哈希，test一次运行所有组。test_run_lock.json阻止换文件名重跑；中断可在同输出、同哈希下resume。若查看测试失败后再改模型提示，必须新建版本并保留原始成绩，不可把后续调优运行称为独立首次测试。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_v2.py --split dev --output eval/v2/results.dev.new.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_v2.py --split test --allow-frozen-test --output eval/v2/results.test.json
.\.venv\Scripts\python.exe -X utf8 scripts/analyze_evaluation.py eval/v2/results.test.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_retrieval.py --split test
```

执行评测前停止v2网页服务，评测结束再启动；本地Qdrant目录只能由一个进程打开。程序分支测试使用固定候选，与真实模型成绩分开。真实数据不含零曝光聚合，零分母必须用独立合成fixture验证，不能计为公开数据上的真实模型问题。
