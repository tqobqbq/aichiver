# ClueWeb22

## 基本信息

- 类型：研究用 Web crawl corpus / tiered document distribution / IR & retrieval benchmark
- 主线归属：主线 1（归档证据分层）、主线 2（大规模索引边界 & 主题/查询信号）
- 官方主页：<https://lemurproject.org/clueweb22/>
- 论文：Overwijk et al., "ClueWeb22: 10 Billion Web Documents With Visual and Semantic Information"，arXiv:2211.15848 <https://arxiv.org/abs/2211.15848>
- 协作方：CMU Lemur Project + Microsoft Bing
- 最近状态：仍以学术 license 形式分发；不再像 ClueWeb09/12 那样无门槛公开下载

## 为什么纳入

WebArchiver 预期会面对十亿级 URL、千亿次抓取。任何号称"全部存原始 HTML、全部存截图、全部存结构化字段"的存储模型都会在这个量级失败，必须像 ClueWeb22 一样做 tiered storage。本目录已经有 `common-crawl/`、`common-crawl-webgraphs/`、`apache-ozone/`、`seaweedfs/`，但都没有显式回答"哪些页面应该升级到富证据层、哪些只保留低成本基础证据"。ClueWeb22 的 L/A/B 分层模型正好给出这个问题在 10 billion 量级下的工程答案，可以直接映射到 WebArchiver 的 `portable_formats` 与 `artifact lineage`。

## 公开资料里的实现框架细节

- 总规模约 **10 billion 文档**，按"商业搜索引擎的实际文档分布"采样，使语言、域名、内容类型分布不再像 Common Crawl 那样偏 head domain。
- 三个明确的数据 tier：
  - **ClueWeb22-B**：所有 10B 文档都进入 B 层，但只保留较精简的 representation（清洗后文本、metadata、anchor text）。
  - **ClueWeb22-A**：在 B 之上加入 **DOM tree + clean text + 视觉/结构注解 + parsed links**。规模是 200M 量级。
  - **ClueWeb22-L**：在 A 之上加入 **screenshot + extra visual feature + 模型注解**。规模再缩小一个量级。
- 每个 tier 都是 *additive* 的：L 层文档同时存在于 A 和 B；不需要重新下载或重抽。Tier 升级是"挂在 doc id 上的额外 representation"，不是"另存一份"。
- 配套发布 **anchor text dataset**（节点 + 边 + anchor token），让链接图与文档证据强耦合，链接级语义不靠在线 join 重建。
- 发布 **pseudo search log**：每个 doc 配带 generated query 与软相关性 label。该 query log 由商业系统的 click model 推导而来，不是真实用户日志。用途是在 corpus 上做 retrieval/ranker 训练，而不需要再问搜索引擎要 query。
- 数据集中所有派生信号（clean text、DOM tree、screenshot region、visual feature、anchor、generated query）都通过 `clueweb22-id` 锁定回 raw HTML，保持可追溯。
- 法律层面：B 层 metadata 完整、文档原文可索引；A/L 层做 license-aware redistribution。

## 与 WebArchiver 的相同点

- 都把 **原始证据** 与 **派生解释层** 分开：raw HTML 永远是真相，clean text / DOM annotation / screenshot 都是从它派生。
- 都希望让"链接 + 链接上下文 + 主题相关性"成为一个可独立查询的派生层，而不是埋在 HTML body 里临时解析。
- 都明确：不是每一份原始证据都要做最贵的派生（screenshot/embedding/dense vector），应让上层策略决定哪些 doc 升级。
- 都需要在 10B+ 量级保持稳定 doc identity，让派生层、索引层、benchmark 都用同一把 key。

## 与 WebArchiver 的关键差异

- ClueWeb22 是一次性发布的 *研究 corpus*，没有持续 frontier、recrawl、active learning 或 governance。
- ClueWeb22 不区分 capture 时刻，每个 doc 只有一份 representation；WebArchiver 需要 capture 时间维度、replay、revisit dedupe。
- ClueWeb22 不需要保留 raw bytes 的完整 WARC 序列化（响应头、cookie、链路等），它对法律/检索可用度做了大量简化。
- ClueWeb22 的 tier 升级是 corpus 构建阶段一次性决定的；WebArchiver 的 tier 升级应受 frontier 主题命中和脚本治理动态驱动。

## 对本项目的启发

1. `portable_formats` / `capture_manifest` 应明确暴露 **tier readiness**：
   - tier-B：metadata + bounded text + structured link summary（默认开启）。
   - tier-A：DOM/structured fields + cleaned text + link graph row（脚本/路由包要求时开启）。
   - tier-L：screenshot + rendered visual feature + 大模型注解（仅在 topic 命中且预算允许时开启）。
2. tier 升级必须是 **附加**，不能取代或覆盖低 tier 证据；WARC raw response 永远是 anchor。
3. **不要给每个 capture 都生成 screenshot/embedding/dense vector**。这违背"低存储、千亿级"目标。应让 frontier 调度、`topic_score_bucket` 和 generated script 共同决定 tier 升级阈值。
4. 把 **anchor/link summary** 做成 corpus 级派生层而不是临时 join：与 `topic_link_edges` / `discovery_observations` 自然对齐，但应把"链接 + anchor token + DOM context + target tier"以小行体积持久化（参考 ClueWeb22 anchor dataset 的稀疏表达）。
5. tier-A 注解应在 `extraction_schema` 的字段级 confidence/provenance 之上保留一层 **render-evidence**（DOM bounding box 或 region id），方便 AI 抽取结果回溯到原始 DOM 区域，而不是回溯到 HTML 字节范围。
6. ClueWeb22 的 **pseudo search log + soft label** 思路可以反过来用：把本项目 topic review / scorer activation 的 labelled queue 视作"训练/校验语料"，向 generated crawler benchmark 提供 reusable 评测集，避免每次都从头标注。
7. 法律 / license-aware redistribution：当前 WebArchiver 已有 deletion approval / object lock readiness profile；后续 export package 应再补 *redistribution tier policy*，区分 metadata-only export、derived-text export、full-payload export。

## 与已有目录的关系

- 在 `common-crawl/` 旁边补充："Common Crawl 选择把所有内容都做成 WARC/WAT/WET 派生，ClueWeb22 选择把所有内容塞进 B 层但只把少量做成 A/L。"
- 在 `common-crawl-webgraphs/` 旁边补充："ClueWeb22 anchor dataset 把链接与 anchor token 当成独立 corpus 派生层，不依赖在线 graph 计算。"
- 在 `webgraph/` 与 `apache-spark-graphx/` 旁边补充："tier-A 应是离线计算的稀疏证据，不是 frontier hot path 上的 join。"

## 后续可落地的 capacity / contract plan 切片

- 新增 `GET /api/captures/tier-readiness-profile`（read-only）：返回每 capture 当前 tier（B/A/L）证据是否就绪，limitations 包含 `tier_promotion_not_runtime_decision`、`screenshot_optional_per_policy`、`not_replacement_for_capture_manifest`。
- 在 `extraction_schema` 增加 `tier_evidence_source` 字段，标识每个 typed field 是 tier-B/A/L 的派生物。
- frontier 调度层可暴露 `tier_upgrade_budget`，让 generated script / route package 在 topic 命中且 host budget 允许时申请 tier-A/L 渲染，再走 `runtime_capabilities` policy 审计。

不在本研究条目范围：实际下载 ClueWeb22、训练模型、引入新二进制依赖。

## 参考资料

- <https://lemurproject.org/clueweb22/>
- <https://arxiv.org/abs/2211.15848>
- <https://lemurproject.org/clueweb22/Anchor.php>
- <https://lemurproject.org/clueweb22/IR-task.php>
