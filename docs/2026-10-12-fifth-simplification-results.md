# 第五轮精简实施与收益验证（2026-10-12）

用户在[审计](2026-10-11-fifth-simplification-audit.md)后授权修改和验证。本次以修改前工作树快照
`/tmp/aichiver-fifth-baseline` 为对照，保留已有未提交改动；没有使用 Git HEAD 中的旧架构作为基线。
依赖使用系统环境，无虚拟环境，无极限负载压测。

## 已实施的精简

| 审计项 | 实际改动 |
| --- | --- |
| S01 | 删除 tokenizer 自生成 occurrence、容器及内部参数的构造验证；保留 Unicode、长度限制、顺序和惰性消费。挖词不再预先重复规范化词表。 |
| S02 | 每次 ensemble 预测/更新只对每个不同特征解码一次，所有成员共享 channel 分组；删除静态 extractor schema 的构造自证，payload 只做独立副本投影。 |
| S03 | 残差统计入口验证一次后直接聚合；mask 重叠检测改为单向游标，segment 通过有序边界二分定位，取消逐 segment 全表扫描和重复验证。 |
| S04–S05 | 删除无消费者的 forbidden terms 包装、discovered HTML 的 source score 参数、词法死函数、asset 字节估算分支和评分明细容器；保留原评分公式与真实类型成本。 |
| S06 | 权重及阈值检查集中到 HTTP 更新入口；内部 policy 直接计分与解析已保存阈值，删除重复类型、范围和 singleton id 自证。 |
| S07–S08 | 审核载荷、DOM evidence、SDK 返回值、Playwright 和应用资源使用确定类型；删除回放重复参数检查及查询结果自证，保留 URL 绑定与真实 graph 完整性检查。 |
| S09–S10 | 删除发布成功后的重复 SELECT；条件归档只算一次响应摘要，最新 Capture 与关联 graph 合并为一条 SQL。 |
| S11 | AppResources 注入共享 storage，审核 API 与模型重建共用 TopicReviewService。 |
| S12–S13 | codec 已验证配置直接读取；前端按 API 类型渲染；复用 tag 匹配函数；frontier 状态直接读取长度，省去复制/排序。 |

同步调整测试与本地实验调用，删除只维护已移除内部机制的测试；补充残差空区间/相邻 mask、
GET/POST 最新 graph 单查询、正文摘要单次计算以及审核 storage 注入的验证。

本次 `src` 从 44,860 行降至 44,407 行（净减 453 行，312 → 311 个 Python 文件），
前端净减 3 行；合计净减 **456 行生产代码**。`tests` 净减 237 行，包含新增回归用例。
新增收益探针和结果文件单独保留，不计入生产代码减量；行数只说明维护规模变化。

## 同机对照测量

[探针](../benchmarks/simplification_hot_paths.py)在两个独立 Python 进程顺序运行修改前/后的源码，
每项重复 5 轮取中位数，计数探针单独执行，不混入计时。完整输出和计数保存在
[结果 JSON](../benchmarks/results/2026-10-12-simplification-hot-paths.json)。

| 操作与输入 | 修改前 | 修改后 | 耗时下降 | 重复工作变化 |
| --- | ---: | ---: | ---: | --- |
| 504 字符分词，完整消费 occurrences，每轮 200 次 | 947.75 μs | 717.81 μs | 24.26% | `_normalize`：201 → 1 次 |
| 12 个特征、3 个成员、32 次预训练后的预测，每轮 1,000 次 | 128.32 μs | 47.27 μs | 63.16% | `decode_feature_key`：84 → 12 次 |
| 2 条 residual 的统计，每轮 5,000 次 | 3.98 μs | 1.84 μs | 53.81% | `validate_residual`：6 → 1 次 |

三项均比较完整返回值，结果一致。另以固定随机种子 `20261011` 对 1,200 个长度不超过 8 字符的
residual/mask 案例与修改前实现做差分：878 个返回值、322 个异常及其消息一致，包含零宽区间。
这些是有界算法检查与局部函数测量，不代表生产语料、数据库延迟或整体爬取吞吐。

重跑函数探针（历史快照位于本机临时目录）：

```bash
rtk proxy env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/tmp/aichiver-fifth-baseline/src timeout 30s python3 benchmarks/simplification_hot_paths.py --output /tmp/aichiver-fifth-before.json
rtk proxy env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src timeout 30s python3 benchmarks/simplification_hot_paths.py --output /tmp/aichiver-fifth-after.json
```

数据库收益通过 PostgreSQL 的真实执行验证：GET/POST 最新 Capture 均仅发出 **1 条 SQL**，
同时仍选中正确 URL/请求正文对应的最新记录并加载完整 graph；修改前 writer 先查 ID 再查 graph，为 2 条。
已存在 Capture 且响应正文变化时，摘要函数调用 **2 → 1 次**，归档读回正文一致。
发布成功后少一次数据库读回是调用链的直接删除，异常确认分支及其回归保留；未宣称数据库时延百分比。

## 回归验证

- PostgreSQL 定向集成：**159 passed**。覆盖 Artifact 去重、Capture 冲突与事务、条件归档、GET/POST 回放、学习审核/挖词、发布及应用组装；每项使用独立临时数据库，不修改应用数据。
- 前端：**66 passed**，TypeScript 与 Vite 生产构建通过，构建输出写入 `/tmp/aichiver-fifth-frontend-build`。
- Python 单元/合同完整回归：**2,726 passed**，169.41 秒，覆盖 `tests/unit` 与 `tests/contract`。

初轮 1,598 项定向单测通过后，清除了一个只要求 Playwright 属性探测的旧测试。
字节码缓存测试需要正常写入 `.pyc`，最终 Python 回归不使用 `PYTHONDONTWRITEBYTECODE`。
测试批次存在重叠，不把各轮数量相加作为总覆盖数。

Python 完整回归命令：

```bash
rtk proxy env -u PYTHONDONTWRITEBYTECODE PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 timeout 240s python3 -m pytest -o addopts='' --import-mode=importlib -q --tb=short -p no:cacheprovider tests/unit tests/contract
```

补充修复了实验冻结输入工具的既有导入错误：删除 `round_inputs.py` 对不存在的
`TARGET_SELECTION_PROMPT_PROFILE` 的引用，以及冻结输入和启动报告中的失效版本标签。
Discovery 仍复用本轮绑定的 Prompt callable，模型、源码、数据与 notes baseline 的冻结流程继续由行为测试验证。
同步更新实验测试中已移除的 authoring 参数、claim lease 字段、数据库查询和宿主资源组装接口。

冻结输入与实验服务器测试 **12 passed**；连同实验 HTTP 驱动、正式 authoring service、应用生命周期及资源组装的
相关回归合计 **82 passed**（1.80 秒，包含前述 12 项）。两模块独立导入通过，没有调用真实模型或启动实际实验。

```bash
rtk proxy env PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 timeout 90s python3 -m pytest -o addopts='' --import-mode=importlib -q --tb=short -p no:cacheprovider local_experiments/site_ai/test_round_inputs.py local_experiments/site_ai/test_server.py local_experiments/site_ai/pixiv/test_run_round.py tests/unit/authoring/test_service.py tests/unit/test_app.py tests/unit/packages/test_resources.py
```

## 仍保留的机制和待决定项

- C01：模型各层锁未删除；独立模型、checkpoint 与 runtime 的共享所有权需另行统一证明。
- C02：保留 staged update 和数值溢出原子失败语义；FTRL/ensemble 的状态构造检查同时用于 checkpoint 恢复，未一并删除。
- C03：保留 Artifact key 锁后的 UNIQUE 冲突恢复；是否允许 SQL 绕过 managed writer 属于写入合同选择，未擅改。
- C04：候选 raw template 与 codec 两侧认证、重复编译流程仍保留。
- C05：仅实现 frontier 状态计数优化；workflow 轮询、Cell 淘汰扫描及 cancellation 唤醒未扩大改造。
- C06：保留可逆特征表示。两个各一行的 frontier/periodic 错误文本裁剪函数未为去重另建公共层。

Learning、Template Tree、G2、deep schema、独立 apex blacklist、Cells/FIFO/LRU 及其既定需求均保留。
外部输入、损坏 checkpoint、Capture/URL 关联、事务回滚、取消清理和 COMMIT 不确定确认仍有实际职责。
