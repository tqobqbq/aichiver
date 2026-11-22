# 主线二代码修改执行方案

> 历史方案。下文记录旧链接模型、单队列和分阶段 Gate 当时的设计与证据。现行页面模型、双队列和自动标注见 [G2](g2-topic-frontier-loop.md) 与[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)。

> 设计真相：[页面价值、链接价值与 adaptive frontier](learning-link-value-and-adaptive-frontier-design.md)。
> 状态：**主要机制、所有模式共用 fast、独立 fetch failure 结算与 operation snapshot 已实施。Production policy 仍为 `mode: disabled`；
> 真实数据、F0、sealed replay 和 Gate A–E 未评估。**
> Runtime/事务以[运行合同](site-ai-package-runtime-contract.md)为准。本文件保留实施状态、证据边界和剩余完成门，
> 不复制旧工作包和命令流水。

## 1. 完成定义

主线二按 Gate 分阶段开放。进入任一非 disabled 模式，必须同时满足以下条件：

1. Design、schema、SDK、Parent learning owner 和 Runtime 合同一致；
2. 真实 train/validation/frozen-test 输入与泄漏分组已建立；
3. F0 证明特征、模型、吞吐和成本具备继续 rollout 的价值；
4. 对应模式的 Runtime、PostgreSQL、单 deque、frame、两次事务提交和 restart evidence 完整；
5. 目标模式对应 Gate 及全部前序 Gate 已通过，missing/undefined evidence 一律失败；不要求后续 Gate 提前通过；
6. 严格 Hash 禁令下的 term mining/benchmark 原值合同与 production 一致，改动后的完整回归已通过；
7. Policy、checkpoint、sweep 和 API 只声称真实可用状态，不把机制测试写成效果通过。

Gate A→shadow、B→training、C→admission、D→active、E→expansion_active。全部 Gate 通过是主线二完整 rollout
的完成条件，不是开放前面阶段能力的共同前提。

当前已有大部分机制；G2 原值迁移与词级流式挖词已实施，并有对应日期的机制回归记录。
[第二轮精简决定](2026-09-24-second-simplification-audit-and-decisions.md)中的词审核 `reviewed_at` 列、
LLM 页面 provider、手动批次和人工接口收窄已实施；operation snapshot 等最新实现和验证边界见[当前状态](current-state-and-architecture-debt.md)。
真实数据和 rollout 证据尚缺，disabled 仍是准确的 production 状态。

## 2. 已实施机制矩阵

| 领域 | 当前实现 | 仍不能声称 |
|---|---|---|
| 模型族 | Page direct、HTML link direct、HTML one-hop expansion 独立 ensemble/calibration/checkpoint | 已训练、已校准或优于 baseline |
| 特征 | Page/link/asset 分流、有界 FeatureVector、可逆原值编码和结构化 schema | 真实数据覆盖、无偏或跨站泛化 |
| 页面标签 | Immutable page X、human 优先、LLM provider 与手动批次、服务端人工元数据、correction/history、abstain 不写行 | 真实 LLM 标签质量足够或 Learning Gate 已通过 |
| 词级挖词 | Unicode 候选、人工词独立计数、有效字素衰减、入池观察量、根事务结算、最新审核 | 短语完整性、真实质量和生产吞吐已验证 |
| Learning owner | AppResources 中唯一 mutable owner；Cell 通过长期 Pipe 只读预测，每 operation 缓存 lineage | 真实负载下的质量与成本合格 |
| Discovery | Target admission、batch prediction、普通准入、独立 fast 概率门、统一 persist | Active 模式收益合格 |
| Fast feedback | 所有模式共用选择与同一 deque 左插；仅训练开启时保留合法学习证据并在 terminal 释放 | 全真实 terminal/长时间负载已证明 |
| URL state | Nullable one-hop score、score version CAS、completed count、独立 suppression | 线上 score 已可信 |
| Sweep | Cursor/start/fixed-tail/threshold/结构化 policy state、soft gate、restart/rollover | Threshold controller 在真实分布稳定 |
| Status/UI | 启动时加载的 policy、checkpoint header 与 durable sweep；页面审核预测读取 live page head | status 证明模型 body 已恢复、实时完整训练 metrics 或在线 reset |
| Rollout evidence | F0、sealed、typed trace 和 dossier 的测量代码 | 真实盲测、external authority 或 Gate 通过 |

## 3. 运行合同入口

算法与数据语义由[设计](learning-link-value-and-adaptive-frontier-design.md)维护；[G2 Frontier](g2-topic-frontier-loop.md)
说明单 deque、safe cursor 与恢复，[Runtime 合同](site-ai-package-runtime-contract.md)定义唯一 owner、Cell 与两次事务。
词统计与 Capture 同事务结算，在线 link 模型反馈在 known COMMIT 后发生，两者不能混为同一个消费入口。
所有模式共用 fast 抓取，不按训练开关增加 fast 分支。训练开启时，快速取得页面结果 Y，与链接特征 X 配对更新并释放 X；
训练关闭或预测不可用时仍 fast 抓取，仅不消费相应训练证据。
标准 GET transport failure 已独立结算并校验 fetch baseline CAS；与 processing failure 原子提交，deferred/grace
仅结算已确认 fetch failure。多次尝试与未知 COMMIT 的边界统一见 Runtime 合同。
这些合同不承诺 exactly-once、全队列容量或进程 RSS 硬上限。

## 4. 实施顺序与偏差

原计划要求先获得真实数据并通过 F0，再修改 production。实际已先完成大部分 schema、SDK、model、owner、Pipe services、
helper、fast/admission、adaptive sweep、UI 和 evidence 机制，policy 始终保持 disabled。

这些代码只能称为 disabled 机制，不是 rollout；不能据此降低 F0 或 Gate 门槛。真实效果不合格时可以删除无价值机制，
不建立兼容层。当前 Runtime 重构的测试只证明新运行合同，不能替代主线二数据评估。

## 5. 原值合同与词级统计

Feature keys、extractor schema、模型/checkpoint 合同、cursor 和 sweep policy 已改为可逆原值、结构化状态或显式标识。
G2 dataset/experiment/sealed/trace/rollout 也已完成原值迁移：freeze 保存输入与实际源码副本，F0 逐字节核对 train/validation，
model/workload 按完整状态重建，trace 使用已有 ID 与结构化 oracle，dossier 返回路径。独立 Dragnet/WPT 报告保留原始输入和
实际选取顺序，抽样只使用整数 seed。具体字段与 gold 边界见[设计第 16 节](learning-link-value-and-adaptive-frontier-design.md#16-验证与上线顺序)。

词统计已经从旧 window/run/fold/history 与摘要方案改为无页面历史的流式统计；旧 mine API/CLI 未保留兼容入口。
Unicode 候选、批准词独立计数、词级观察期、半衰期、根事务原子结算、淘汰和首次晚到标签的已确认取舍，统一见
[分词与纯词统计方案](2026-09-07-term-mining-tokenization-and-streaming-statistics.md)。
当前人工接口只接受 approve/reject；最新审核时间已存入独立 `reviewed_at` 列，不再保存 `review_json`。

严格例外仍仅限 Artifact、URL request-target、Git object、受限审计假名化和无法用数据库 revision/唯一约束表达的真实并发 CAS。
源码或测试存在不构成批准；后续新增用途仍须说明实际不变量，优先使用已有 identity、原始 seed/phase、结构化合同和逐字段内容绑定。
删除旧摘要不代表数据或效果通过，F0、sealed replay 与非 disabled rollout 仍须取得各自真实证据。

完整登记见[当前状态与债务](current-state-and-architecture-debt.md)。

## 6. 机制证据与缺失输入

现有 unit/contract 与历史 PostgreSQL 隔离测试覆盖模型持久化、helper、反馈、safe-prefix 和 adaptive sweep 等机制。
旧 disposable worker、execution gate 或单事务 settlement 的测试结果不能迁移为当前 Runtime 证明；各轮命令和数量也不能相加。
各轮结果统一从[当前状态](current-state-and-architecture-debt.md)进入对应日期记录，不把历史通过数当作当前工作树的新验证。

仍缺少：

- 冻结的真实 train/validation/frozen-test windows、label volume、class balance、site/time split 和 leakage group；
- 真实 F0 throughput、calibration、AUPRC/NDCG/lift/cost 报告；
- 与 runner 不同权限主体的 external gold authority，或可证明的 reveal 时序；
- Production-owned sealed harness 产生的真实 sealed output；
- Active/expansion_active 下完整 PostgreSQL、queue/frame、restart、两次事务提交和真实负载证据；
- 新词召回、噪声、背景频率与实际资源成本证据；

## 7. 剩余执行顺序

### A：真实数据与评估前置

词统计设置已确认，旧窗口/摘要入口已移除，disabled baseline 保留。已有机制回归与局部吞吐测量
不替代代表性语料上的质量和负载验证。
建立真实数据窗口、split、leakage groups 和 label authority，冻结 F0 最小样本量、置信区间与成本门。

### B：F0

F0 只读取 train/validation，不读取 frozen-test。固定 producer/workload 必须重新计算指标，不能接受 caller 注入 metric、
elapsed 或 pass bool。Page/link、one-hop aggregate、admission/urgency simulation 或吞吐/成本任一硬门失败，停止 rollout。

### C：Shadow 与 Training

所有模式先共用 ID scan + fast 抓取。Shadow 只预测与记录指标，不让模型改变普通 admission/sweep。
Training 开启 X/Y 更新，仅使用 completed 且 package known-COMMIT 的合法反馈；
rollback、COMMIT unknown、deferred 或 unavailable 不构成成功/负标签。Deferred 的 discovery 提交语义仍保留。
Checkpoint 必须完整恢复，损坏或缺失部分不能混用；topic-review API 仍只显示 durable facts。

### D：Admission 与 Active Sweep

Admission 只改变新 URL 普通准入，target package admission 仍为前置门。Fast 每 helper 至多一个并共用 persist 和主 deque。
Active gate 只做本轮 soft skip，不改 identity/suppression。Restart 复用兼容的完整 round facts，rollover 在同一事务冻结下一轮。

### E：Expansion Active

只有 direct、page、admission、scheduler 与 frame evidence 全部通过，才把 one-hop expansion 加入最终 value。
必须验证全部 frame terminal 释放、弱样本纠正边界、timeout/restart/rollback/COMMIT unknown，并测量真实负载的内存与成本。
单条 evidence 边界与 soft cache 目标不能替代这些测量，也不恢复总 queue/RSS 硬上限。

## 8. Gate A–E

用户已确认按下表分阶段开放：每个模式须通过对应 Gate 及全部前序 Gate，后续 Gate 未通过时，仅保持对应能力关闭。
F0 基础评估、真实证据与对应阶段验收要求不降低。当前尚缺这些证据，policy 仍保持 `disabled`；
确认分阶段开放和所有模式共用 fast 均不表示已通过 Gate，也不直接启用模型。

| Gate | 允许模式 | 必要证据 |
|---|---|---|
| A | shadow | F0 通过；prediction 无 execution 副作用；overhead 与 unavailable 路径合格 |
| B | training | Known-COMMIT update、checkpoint/restart、label correction、单条 evidence 边界与资源测量合格 |
| C | admission | Offline/online 新 URL 质量、high-recall floor、fast override 与统一 persist 合格 |
| D | active | Urgency soft gate、fixed-tail/restart/rollover、throughput、coverage 与恢复合格 |
| E | expansion_active | One-hop lift、frame terminal matrix、direct/weak correction 与成本合格 |

每个 Gate 使用同一冻结口径。Missing/undefined、单类 metric 或不完整 terminal coverage 一律失败；后一级不能弥补前一级证据缺失。

## 9. 最终完成门

下列清单用于主线二全部阶段收口；各模式能否启用，按第 1、8 节的对应阶段条件判断，不以整张清单完成为前提。

- [x] 三族模型、Parent owner、只读预测、complete helper、单 deque、adaptive sweep 与 durable status 已有机制代码。
- [x] fast 选择和主队列前插不再受训练开关限制，所有模式使用共同抓取路径；学习证据仅在训练开启时消费。
- [x] 标准 GET transport failure 按 fetch baseline CAS 独立保存，operation 同时异常时与 processing failure 原子结算。
- [x] Production policy 保持 disabled，不将 missing checkpoint 显示为已训练。
- [x] G2 benchmark 使用原值/已有 ID，词级流式统计、Capture 原子结算、词库匹配和人工审核已有机制实现。
- [x] 词统计的半衰期、首次晚到标签和首版人工审核边界已确认，详见词统计方案。
- [x] 第二轮精简的词审核 schema 已使用独立 `reviewed_at` 列。
- [x] 第二轮精简的 operation snapshot 缓存完成。
- [x] 第二轮精简阶段 5 的 LLM 页面标注 provider、批量按钮和人工接口简化完成；实际调用质量另行验收。
- [ ] 真实数据、split、leakage groups 和 label authority 已冻结。
- [ ] F0 通过并有可复现报告。
- [ ] External authority 或等价的真实 blind reveal 时序已建立。
- [ ] Gate A–E 逐级通过，具备对应 PostgreSQL、Runtime、资源、恢复和效果证据。
- [ ] 主线二真实负载与产品化验证完成。
- [ ] 正式 policy 变更经 Owner 明确批准，并记录退回条件。

当前真实数据、F0 与 Gate A 的证据仍缺，对外状态是主要机制与公共 fast 路径已实施、policy disabled、rollout 未证明。
后续按已通过的 Gate 和实际 policy 更新状态，尚未通过的阶段继续关闭。
